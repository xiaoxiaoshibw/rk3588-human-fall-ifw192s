# -*- coding: utf-8 -*-
"""HR-10 Pure Python 3.8.10 + NumPy 1.17.4 Inference Runtime (Zero Torch/Sklearn/ONNX Deps).

Implements:
  - NumpyLiteSkeletonNetS2: bit-accurate (~1e-6) pure-NumPy inference for folded BN+Conv
    2D depthwise-separable CNN + causal GRU SKEL15 pose & visibility estimator.
  - NumpyLiteSTGCN: bit-accurate (~1e-6) pure-NumPy inference for Lite-STGCN action /
    posture / fall-event temporal graph classifiers.
  - HR10ShadowPipeline: complete causal per-track shadow pipeline combining
    S2 pose + SkeletonMemoryBank + Lite-STGCN posture/action/fall + latch, emitting
    :8896-compatible `t.skeleton_3d` (28 vertices / 14 bones) and `t.semantic_label`.

Hard boundaries: confirmed_enabled=False, semantic_truth='UNKNOWN', read-only shadow only.
"""
from collections import deque
import hashlib
import json
import math
from pathlib import Path
import numpy as np

from hr10_skel15 import (
    ACTION9_CLASSES,
    SKEL15_NUM_JOINTS,
    joints_to_skeleton_3d,
)
from hr10_skeleton_memory import SkeletonMemoryBank
from hr10_pose_s2_net import (
    GRID_CH,
    GRID_H,
    GRID_W,
    SUMMARY_DIM,
    extract_s2_frame_features,
    local_body_to_world,
)
from hr10_action_models import (
    ACTION_WINDOW_T,
    GLOB_FEAT_DIM,
    NODE_FEAT_DIM,
    build_causal_windows,
    extract_skeleton_sequence_features,
)

POSTURE4_CLASSES = ("none", "upright", "sit_squat_bend", "low_on_floor")


def sha256_file(path):
    h = hashlib.sha256()
    with open(str(path), "rb") as fp:
        for chunk in iter(lambda: fp.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _verify_manifest_and_load_npz(manifest_path):
    mp = Path(manifest_path)
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    npz_path = mp.parent / manifest["weights_file"]
    if not npz_path.is_file():
        raise FileNotFoundError("missing weights file: {}".format(npz_path))
    actual_sha = sha256_file(npz_path)
    expected_sha = manifest.get("weights_sha256")
    if expected_sha and actual_sha != expected_sha:
        raise ValueError(
            "weights SHA256 mismatch for {}: expected {}, got {}".format(
                npz_path.name, expected_sha, actual_sha
            )
        )
    with np.load(str(npz_path), allow_pickle=False) as d:
        weights = {k: d[k].astype(np.float32, copy=True) for k in d.files}
    return manifest, weights, sha256_file(mp)


def _relu(x):
    return np.maximum(x, np.float32(0.0))


def _sigmoid(x):
    xc = np.clip(x, np.float32(-40.0), np.float32(40.0))
    return (np.float32(1.0) / (np.float32(1.0) + np.exp(-xc))).astype(np.float32)


def _softmax(x):
    m = np.max(x, axis=-1, keepdims=True)
    e = np.exp(x - m)
    return (e / np.maximum(np.sum(e, axis=-1, keepdims=True), np.float32(1e-12))).astype(np.float32)


def _conv2d_3x3_s2_p1(x, w, b):
    """Exact 2D conv (k=3, stride=2, pad=1) on single tensor x: (C_in, H, W)."""
    c_in, h, w_in = x.shape
    c_out = w.shape[0]
    h_out = (h + 1) // 2
    w_out = (w_in + 1) // 2
    xp = np.pad(x, ((0, 0), (1, 1), (1, 1)), mode="constant", constant_values=np.float32(0.0))
    cols = np.empty((c_in * 9, h_out * w_out), dtype=np.float32)
    row_c = 0
    for dy in range(3):
        ys = slice(dy, dy + h_out * 2, 2)
        for dx in range(3):
            xs = slice(dx, dx + w_out * 2, 2)
            # Order matches w.reshape(c_out, c_in, 9) -> transpose? Wait: keep (c_in, dy, dx) layout!
            cols[row_c : row_c + c_in] = xp[:, ys, xs].reshape(c_in, -1)
            row_c += c_in
    # Reorder w from (c_out, c_in, 3, 3) -> (c_out, 3, 3, c_in) -> (c_out, 9*c_in)
    w_mat = np.transpose(w, (0, 2, 3, 1)).reshape(c_out, 9 * c_in)
    out = w_mat @ cols + b[:, None]
    return out.reshape(c_out, h_out, w_out)


def _dwconv2d_3x3_s2_p1(x, w, b):
    """Exact depthwise 2D conv (k=3, stride=2, pad=1, groups=C) on x: (C, H, W)."""
    c, h, w_in = x.shape
    h_out = (h + 1) // 2
    w_out = (w_in + 1) // 2
    xp = np.pad(x, ((0, 0), (1, 1), (1, 1)), mode="constant", constant_values=np.float32(0.0))
    out = np.broadcast_to(b[:, None, None], (c, h_out, w_out)).copy()
    for dy in range(3):
        ys = slice(dy, dy + h_out * 2, 2)
        for dx in range(3):
            xs = slice(dx, dx + w_out * 2, 2)
            out += w[:, 0, dy, dx][:, None, None] * xp[:, ys, xs]
    return out


def _conv2d_1x1(x, w, b):
    """Exact 1x1 pointwise 2D conv on x: (C_in, H, W)."""
    c_in, h, w_in = x.shape
    c_out = w.shape[0]
    w_mat = w.reshape(c_out, c_in)
    out = w_mat @ x.reshape(c_in, h * w_in) + b[:, None]
    return out.reshape(c_out, h, w_in)


def _gru_step(x, h_prev, w_ih, b_ih, w_hh, b_hh):
    """Exact single-step PyTorch-compatible GRU cell (r, z, n gate ordering)."""
    h_dim = h_prev.shape[0]
    gi = w_ih @ x + b_ih
    gh = w_hh @ h_prev + b_hh
    r = _sigmoid(gi[:h_dim] + gh[:h_dim])
    z = _sigmoid(gi[h_dim : 2 * h_dim] + gh[h_dim : 2 * h_dim])
    n = np.tanh(gi[2 * h_dim :] + r * gh[2 * h_dim :]).astype(np.float32)
    return ((np.float32(1.0) - z) * n + z * h_prev).astype(np.float32)


class NumpyLiteSkeletonNetS2:
    """Pure NumPy 1.17 / Python 3.8 runtime for LiteSkeletonNetS2 (BN-folded)."""

    def __init__(self, manifest_path):
        self.manifest, self.w, self.manifest_sha256 = _verify_manifest_and_load_npz(manifest_path)
        self.hidden_dim = int(self.manifest["hidden_dim"])
        self.in_ch = int(self.manifest.get("in_ch", GRID_CH))
        self.summary_dim = int(self.manifest.get("summary_dim", SUMMARY_DIM))

    def step(self, x_map, x_sum, h_prev=None):
        """Run one causal frame: x_map (7,48,48), x_sum (18,), h_prev (96,) -> (j_loc, vis, h_next)."""
        w = self.w
        xm = np.asarray(x_map, dtype=np.float32)
        xs = np.asarray(x_sum, dtype=np.float32).reshape(-1)
        hp = np.zeros(self.hidden_dim, dtype=np.float32) if h_prev is None else np.asarray(h_prev, dtype=np.float32).reshape(-1)

        h = _relu(_conv2d_3x3_s2_p1(xm, w["stem_w"], w["stem_b"]))
        h = _relu(_dwconv2d_3x3_s2_p1(h, w["ds1_dw_w"], w["ds1_dw_b"]))
        h = _relu(_conv2d_1x1(h, w["ds1_pw_w"], w["ds1_pw_b"]))
        h = _relu(_dwconv2d_3x3_s2_p1(h, w["ds2_dw_w"], w["ds2_dw_b"]))
        h = _relu(_conv2d_1x1(h, w["ds2_pw_w"], w["ds2_pw_b"]))
        h = _relu(_dwconv2d_3x3_s2_p1(h, w["ds3_dw_w"], w["ds3_dw_b"]))
        h = _relu(_conv2d_1x1(h, w["ds3_pw_w"], w["ds3_pw_b"]))
        h = _relu(_conv2d_1x1(h, w["sp_w"], w["sp_b"]))

        flat = np.concatenate((h.reshape(-1), xs), axis=0)
        emb = _relu(w["fuse_w"] @ flat + w["fuse_b"])
        h_next = _gru_step(emb, hp, w["gru_w_ih"], w["gru_b_ih"], w["gru_w_hh"], w["gru_b_hh"])

        j_loc = (w["joint_w"] @ h_next + w["joint_b"]).reshape(SKEL15_NUM_JOINTS, 3)
        vis_logits = w["vis_w"] @ h_next + w["vis_b"]
        vis_prob = _sigmoid(vis_logits)
        return j_loc.astype(np.float32), vis_prob.astype(np.float32), h_next


class NumpyLiteSTGCN:
    """Pure NumPy 1.17 / Python 3.8 runtime for LiteSTGCNActionNet (BN-folded)."""

    def __init__(self, manifest_path):
        self.manifest, self.w, self.manifest_sha256 = _verify_manifest_and_load_npz(manifest_path)
        self.classes = tuple(self.manifest["classes"])
        self.num_classes = len(self.classes)

    def _stgcn_block(self, x, prefix):
        # x: (C_in, T, 15)
        w = self.w
        if (prefix + "_res_w") in w:
            res = _conv2d_1x1(x, w[prefix + "_res_w"], w[prefix + "_res_b"])
        else:
            res = x
        # Spatial graph propagation: (C_in, T, 15) @ (15, 15)
        xg = np.matmul(x, w[prefix + "_a_hat"])
        h = _relu(_conv2d_1x1(xg, w[prefix + "_sp_w"], w[prefix + "_sp_b"]))
        # Causal left-pad along T (pad 2 zeros before t=0), then (3, 1) temporal conv
        c_out, t_len, v_len = h.shape
        hp = np.pad(h, ((0, 0), (2, 0), (0, 0)), mode="constant", constant_values=np.float32(0.0))
        tw = w[prefix + "_tc_w"]  # (C_out, C_out, 3, 1)
        tb = w[prefix + "_tc_b"]  # (C_out,)
        out = np.broadcast_to(tb[:, None, None], (c_out, t_len, v_len)).copy()
        for k in range(3):
            wk = tw[:, :, k, 0]  # (C_out, C_out)
            hk = hp[:, k : k + t_len, :].reshape(c_out, t_len * v_len)
            out += (wk @ hk).reshape(c_out, t_len, v_len)
        return _relu(out + res)

    def predict_probs(self, x_node_win, x_glob_win):
        """Predict class probabilities for one causal window: (T,15,11), (T,24) -> (C,)."""
        w = self.w
        xn = np.asarray(x_node_win, dtype=np.float32)
        xg = np.asarray(x_glob_win, dtype=np.float32)
        # (T, 15, 11) -> (11, T, 15)
        x = np.transpose(xn, (2, 0, 1)).copy()
        h = self._stgcn_block(self._stgcn_block(x, "b1"), "b2")  # (48, T, 15)
        h_v = np.mean(h, axis=2)                                 # (48, T)
        g_mean = np.mean(h_v, axis=1)
        g_last = h_v[:, -1]

        # Global kinematic causal 1D conv (k=3, left-pad 2)
        xg_t = np.transpose(xg, (1, 0)).copy()  # (24, T)
        t_len = xg_t.shape[1]
        xg_p = np.pad(xg_t, ((0, 0), (2, 0)), mode="constant", constant_values=np.float32(0.0))
        gw = w["glob_w"]  # (32, 24, 3)
        gb = w["glob_b"]  # (32,)
        hg = np.broadcast_to(gb[:, None], (gw.shape[0], t_len)).copy()
        for k in range(3):
            hg += gw[:, :, k] @ xg_p[:, k : k + t_len]
        hg = _relu(hg)
        k_mean = np.mean(hg, axis=1)
        k_last = hg[:, -1]

        feat = np.concatenate((g_mean, g_last, k_mean, k_last), axis=0)
        z = _relu(w["fc1_w"] @ feat + w["fc1_b"])
        logits = w["fc2_w"] @ z + w["fc2_b"]
        return _softmax(logits)


class _TrackCausalState:
    """Per-track causal sliding history for HR10ShadowPipeline."""

    def __init__(self, hidden_dim, win_t=ACTION_WINDOW_T):
        self.h_pose = np.zeros(hidden_dim, dtype=np.float32)
        self.prev_map5 = None
        self.prev_stats = None
        self.prev_stamp_s = None
        self.joints_buf = deque(maxlen=win_t + 4)
        self.vis_buf = deque(maxlen=win_t + 4)
        self.heights_buf = deque(maxlen=win_t + 4)
        # Fall event latch state (fixed HR-09 protocol: high=0.55, low=0.20, pos=0.25s, rel=0.50s)
        self.pos_since = None
        self.neg_since = None
        self.fall_active = False
        self.event_counter = 0

    def reset_temporal(self):
        self.h_pose[:] = 0.0
        self.prev_map5 = None
        self.prev_stats = None
        self.prev_stamp_s = None
        self.joints_buf.clear()
        self.vis_buf.clear()
        self.heights_buf.clear()
        self.pos_since = None
        self.neg_since = None


class HR10ShadowPipeline:
    """Complete pure-NumPy Python 3.8 causal shadow pipeline (S2 + SkeletonMemoryBank + Lite-STGCN).

    Zero external ML dependencies. Never modifies primary tracker state.
    Produces :8896-compatible `skeleton_3d` (28 vertices / 14 bones) and `semantic_label`.
    """

    def __init__(
        self,
        pose_manifest_path,
        posture4_manifest_path,
        *,
        action9_manifest_path=None,
        fall_manifest_path=None,
        max_tracks=24,
        max_gap_s=0.55,
        default_height_m=1.72,
    ):
        self.pose_net = NumpyLiteSkeletonNetS2(pose_manifest_path)
        self.posture4_net = NumpyLiteSTGCN(posture4_manifest_path)
        self.action9_net = NumpyLiteSTGCN(action9_manifest_path) if action9_manifest_path else None
        self.fall_net = NumpyLiteSTGCN(fall_manifest_path) if fall_manifest_path else None
        self.memory = SkeletonMemoryBank(max_tracks=max_tracks, max_gap_s=max_gap_s, default_height_m=default_height_m)
        self.max_tracks = int(max_tracks)
        self.max_gap_s = float(max_gap_s)
        self._tracks = {}
        self._order = deque()

    def reset(self):
        self.memory.reset()
        self._tracks.clear()
        self._order.clear()

    def _get_track(self, track_id):
        key = str(track_id)
        st = self._tracks.get(key)
        if st is None:
            while len(self._tracks) >= self.max_tracks and self._order:
                old = self._order.popleft()
                self._tracks.pop(old, None)
            st = _TrackCausalState(self.pose_net.hidden_dim)
            self._tracks[key] = st
            self._order.append(key)
        return st

    def step_track(self, track_id, points_xyz, stamp_s, *, observed=True, voxel_size_m=0.05, run_classifiers=True):
        """Run one causal shadow step for a locked track. Returns None on empty/unobserved."""
        key = str(track_id)
        ts = self._get_track(key)
        t_now = float(stamp_s)

        if not observed or points_xyz is None or not math.isfinite(t_now):
            ts.reset_temporal()
            self.memory.refine(key, None, np.empty((0, 3)), t_now if math.isfinite(t_now) else 0.0, observed=False)
            return None

        pts = np.asarray(points_xyz, dtype=np.float32)
        if pts.ndim != 2 or pts.shape[1] < 3 or len(pts) < 10:
            ts.reset_temporal()
            self.memory.refine(key, None, np.empty((0, 3)), t_now, observed=False)
            return None

        xyz = pts[:, :3]
        finite = np.isfinite(xyz).all(axis=1)
        xyz = xyz[finite]
        if len(xyz) < 10:
            ts.reset_temporal()
            self.memory.refine(key, None, np.empty((0, 3)), t_now, observed=False)
            return None

        # Detect time gap / non-monotonic stamp -> reset causal buffers (zero ghosting)
        if ts.prev_stamp_s is not None:
            dt_s = t_now - ts.prev_stamp_s
            if dt_s <= 0.0 or dt_s > self.max_gap_s:
                ts.reset_temporal()
        ts.prev_stamp_s = t_now

        # 0.05 m uniform voxelization matching training & :8896 C++17 human_voxel_size_m=0.05
        if voxel_size_m is not None and voxel_size_m > 0.0:
            ijk = np.floor(xyz / np.float32(voxel_size_m)).astype(np.int32)
            uniq_ijk = np.unique(ijk, axis=0)
            vox_xyz = (uniq_ijk.astype(np.float32) + np.float32(0.5)) * np.float32(voxel_size_m)
            if len(vox_xyz) > 400:
                idx = np.linspace(0, len(vox_xyz) - 1, 400, dtype=np.int32)
                vox_xyz = vox_xyz[idx]
        else:
            vox_xyz = xyz

        # Update causal stature memory prior to S2 feature extraction
        mem_st = self.memory.get_state(key)
        mem_st.update_stature_from_points(vox_xyz)

        fmap, fsum, map5, stats, (cx, cy, u_r, u_lat) = extract_s2_frame_features(
            vox_xyz,
            prev_map5=ts.prev_map5,
            prev_stats=ts.prev_stats,
            height_hint_m=mem_st.height_m,
            include_deltas=True,
        )
        ts.prev_map5 = map5
        ts.prev_stats = stats

        # Pure-NumPy S2 forward step
        j_loc, vis_pred, ts.h_pose = self.pose_net.step(fmap, fsum, ts.h_pose)
        j_world_raw = local_body_to_world(j_loc, cx, cy, u_r, u_lat)

        # SkeletonMemoryBank enforcement (locked bone lengths, floor non-penetration, anti-flip, temporal filter)
        mem_out = self.memory.refine(
            key,
            j_world_raw,
            vox_xyz,
            t_now,
            raw_vis=vis_pred,
            observed=True,
            enable_bone_lock=True,
            enable_temporal_filter=True,
            enable_flip_guard=True,
        )
        if mem_out is None:
            return None

        j_final = mem_out["joints_3d"]
        vis_final = mem_out["joint_vis"]
        h_final = float(mem_out["height_m"])

        ts.joints_buf.append(j_final.astype(np.float32))
        ts.vis_buf.append(vis_final.astype(np.float32))
        ts.heights_buf.append(h_final)

        if not run_classifiers:
            return {
                "joints_3d": j_final,
                "joint_vis": vis_final,
                "skeleton_3d": joints_to_skeleton_3d(j_final, precision=4),
                "height_m": round(h_final, 3),
                "height_locked": bool(mem_out["height_locked"]),
                "yaw_rad": round(float(mem_out["yaw_rad"]), 4),
                "semantic_label": None,
                "semantic_confidence": None,
                "posture_probs": None,
                "action9_label": None,
                "action9_probs": None,
                "fall_event_prob": None,
                "fall_candidate_state": "posture_only",
                "new_event": None,
                "confirmed_enabled": False,
                "semantic_truth": "UNKNOWN",
            }

        # Extract position-invariant skeleton window for Lite-STGCN
        j_arr = np.stack(list(ts.joints_buf), axis=0)
        v_arr = np.stack(list(ts.vis_buf), axis=0)
        h_arr = np.asarray(list(ts.heights_buf), dtype=np.float32)
        vm = np.ones(len(j_arr), dtype=np.bool_)
        n_seq, g_seq = extract_skeleton_sequence_features(j_arr, v_arr, vm, h_arr, fps=9.6)
        w_n, w_g = build_causal_windows(n_seq, g_seq, vm, win_t=ACTION_WINDOW_T)
        win_node = w_n[-1]
        win_glob = w_g[-1]

        # 4-class posture prediction
        p4 = self.posture4_net.predict_probs(win_node, win_glob)
        p4_idx = int(np.argmax(p4))
        sem_label = self.posture4_net.classes[p4_idx]
        sem_conf = float(p4[p4_idx])
        posture_probs = {cls: round(float(p4[i]), 4) for i, cls in enumerate(self.posture4_net.classes)}

        # Optional 9-class synthetic action hint
        action9_label = None
        action9_probs = None
        if self.action9_net is not None:
            p9 = self.action9_net.predict_probs(win_node, win_glob)
            action9_label = self.action9_net.classes[int(np.argmax(p9))]
            action9_probs = {cls: round(float(p9[i]), 4) for i, cls in enumerate(self.action9_net.classes)}

        # Optional causal fall event probability & fixed latch (confirmed_enabled=False)
        fall_prob = None
        fall_state = "posture_only"
        new_event = None
        if self.fall_net is not None:
            pf = self.fall_net.predict_probs(win_node, win_glob)
            fall_prob = float(pf[1])
            if fall_prob >= 0.55:
                if ts.pos_since is None:
                    ts.pos_since = t_now
                ts.neg_since = None
                if (t_now - ts.pos_since + 1e-9 >= 0.25) and not ts.fall_active:
                    ts.fall_active = True
                    ts.event_counter += 1
                    new_event = {
                        "event_id": "{}_hr10_ev{}".format(key, ts.event_counter),
                        "t_s": round(t_now, 4),
                        "prob": round(fall_prob, 4),
                        "confirmed_enabled": False,
                    }
            else:
                ts.pos_since = None
                if fall_prob <= 0.20:
                    if ts.neg_since is None:
                        ts.neg_since = t_now
                    if t_now - ts.neg_since + 1e-9 >= 0.50:
                        ts.fall_active = False
                else:
                    ts.neg_since = None
            fall_state = "fall_candidate_active" if ts.fall_active else ("uncertain" if fall_prob >= 0.30 else "nonfall_candidate")

        return {
            "joints_3d": j_final,
            "joint_vis": vis_final,
            "skeleton_3d": joints_to_skeleton_3d(j_final, precision=4),
            "height_m": round(h_final, 3),
            "height_locked": bool(mem_out["height_locked"]),
            "yaw_rad": round(float(mem_out["yaw_rad"]), 4),
            "semantic_label": sem_label,
            "semantic_confidence": round(sem_conf, 4),
            "posture_probs": posture_probs,
            "action9_label": action9_label,
            "action9_probs": action9_probs,
            "fall_event_prob": round(fall_prob, 4) if fall_prob is not None else None,
            "fall_candidate_state": fall_state,
            "new_event": new_event,
            "confirmed_enabled": False,
            "semantic_truth": "UNKNOWN",
        }
