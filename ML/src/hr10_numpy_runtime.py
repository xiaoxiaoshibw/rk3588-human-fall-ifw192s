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
    SkeletonSequenceFeatureStepper,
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
    xp = np.zeros((c_in, h + 2, w_in + 2), dtype=np.float32)
    xp[:, 1:-1, 1:-1] = x
    cols = np.empty((c_in * 9, h_out * w_out), dtype=np.float32)
    row_c = 0
    for dy in range(3):
        ys = slice(dy, dy + h_out * 2, 2)
        for dx in range(3):
            xs = slice(dx, dx + w_out * 2, 2)
            cols[row_c : row_c + c_in] = xp[:, ys, xs].reshape(c_in, -1)
            row_c += c_in
    w_mat = np.transpose(w, (0, 2, 3, 1)).reshape(c_out, 9 * c_in)
    out = w_mat @ cols + b[:, None]
    return out.reshape(c_out, h_out, w_out)


def _dwconv2d_3x3_s2_p1_prepacked(x, w_slices, b_col3):
    """Exact depthwise 2D conv (k=3, stride=2, pad=1, groups=C) with pre-packed slices + in-place ReLU."""
    c, h, w_in = x.shape
    h_out = (h + 1) // 2
    w_out = (w_in + 1) // 2
    xp = np.zeros((c, h + 2, w_in + 2), dtype=np.float32)
    xp[:, 1:-1, 1:-1] = x
    out = np.empty((c, h_out, w_out), dtype=np.float32)
    out[:] = b_col3
    idx = 0
    for dy in range(3):
        ys = slice(dy, dy + h_out * 2, 2)
        for dx in range(3):
            xs = slice(dx, dx + w_out * 2, 2)
            out += w_slices[idx] * xp[:, ys, xs]
            idx += 1
    np.maximum(out, np.float32(0.0), out=out)
    return out


def _conv2d_1x1(x, w, b):
    """Exact 1x1 pointwise 2D conv on x: (C_in, H, W)."""
    c_in, h, w_in = x.shape
    c_out = w.shape[0]
    w_mat = w.reshape(c_out, c_in)
    out = w_mat @ x.reshape(c_in, h * w_in) + b[:, None]
    return out.reshape(c_out, h, w_in)


def _conv2d_1x1_relu_prepacked(x, w_mat, b_col):
    c_in, h, w_in = x.shape
    out = w_mat @ x.reshape(c_in, h * w_in)
    out += b_col
    np.maximum(out, np.float32(0.0), out=out)
    return out.reshape(w_mat.shape[0], h, w_in)


def _matvec_f32(w, x):
    """Single-threaded SIMD float32 matrix-vector product (avoids OpenBLAS small-SGEMV thread-pool wake)."""
    return np.einsum("ij,j->i", w, x)


def _gru_step(x, h_prev, w_ih, b_ih, w_hh, b_hh):
    """Exact single-step PyTorch-compatible GRU cell (r, z, n gate ordering)."""
    h_dim = h_prev.shape[0]
    gi = _matvec_f32(w_ih, x)
    gi += b_ih
    gh = _matvec_f32(w_hh, h_prev)
    gh += b_hh
    r = _sigmoid(gi[:h_dim] + gh[:h_dim])
    z = _sigmoid(gi[h_dim : 2 * h_dim] + gh[h_dim : 2 * h_dim])
    n = np.tanh(gi[2 * h_dim :] + r * gh[2 * h_dim :]).astype(np.float32)
    return ((np.float32(1.0) - z) * n + z * h_prev).astype(np.float32)


def _pack_dw(w, b):
    slices = tuple(
        np.ascontiguousarray(w[:, 0, dy, dx][:, None, None], dtype=np.float32)
        for dy in range(3)
        for dx in range(3)
    )
    return slices, np.ascontiguousarray(b[:, None, None], dtype=np.float32)


def _pack_pw(w, b):
    c_out, c_in = w.shape[0], w.shape[1]
    return (
        np.ascontiguousarray(w.reshape(c_out, c_in), dtype=np.float32),
        np.ascontiguousarray(b[:, None], dtype=np.float32),
    )


class NumpyLiteSkeletonNetS2:
    """Pure NumPy 1.17 / Python 3.8 runtime for LiteSkeletonNetS2 (BN-folded, pre-packed)."""

    def __init__(self, manifest_path):
        self.manifest, self.w, self.manifest_sha256 = _verify_manifest_and_load_npz(manifest_path)
        self.hidden_dim = int(self.manifest["hidden_dim"])
        self.in_ch = int(self.manifest.get("in_ch", GRID_CH))
        self.summary_dim = int(self.manifest.get("summary_dim", SUMMARY_DIM))

        w = self.w
        stem_w = w["stem_w"]
        c_out, c_in = stem_w.shape[0], stem_w.shape[1]
        self._stem_w_mat = np.ascontiguousarray(
            np.transpose(stem_w, (0, 2, 3, 1)).reshape(c_out, 9 * c_in), dtype=np.float32
        )
        self._stem_b_col = np.ascontiguousarray(w["stem_b"][:, None], dtype=np.float32)
        self._ds1_dw = _pack_dw(w["ds1_dw_w"], w["ds1_dw_b"])
        self._ds1_pw = _pack_pw(w["ds1_pw_w"], w["ds1_pw_b"])
        self._ds2_dw = _pack_dw(w["ds2_dw_w"], w["ds2_dw_b"])
        self._ds2_pw = _pack_pw(w["ds2_pw_w"], w["ds2_pw_b"])
        self._ds3_dw = _pack_dw(w["ds3_dw_w"], w["ds3_dw_b"])
        self._ds3_pw = _pack_pw(w["ds3_pw_w"], w["ds3_pw_b"])
        self._sp_pw = _pack_pw(w["sp_w"], w["sp_b"])
        self._fuse_w = np.ascontiguousarray(w["fuse_w"], dtype=np.float32)
        self._fuse_b = np.ascontiguousarray(w["fuse_b"], dtype=np.float32)
        self._gru_w_ih = np.ascontiguousarray(w["gru_w_ih"], dtype=np.float32)
        self._gru_b_ih = np.ascontiguousarray(w["gru_b_ih"], dtype=np.float32)
        self._gru_w_hh = np.ascontiguousarray(w["gru_w_hh"], dtype=np.float32)
        self._gru_b_hh = np.ascontiguousarray(w["gru_b_hh"], dtype=np.float32)
        self._joint_w = np.ascontiguousarray(w["joint_w"], dtype=np.float32)
        self._joint_b = np.ascontiguousarray(w["joint_b"], dtype=np.float32)
        self._vis_w = np.ascontiguousarray(w["vis_w"], dtype=np.float32)
        self._vis_b = np.ascontiguousarray(w["vis_b"], dtype=np.float32)

    def step(self, x_map, x_sum, h_prev=None):
        """Run one causal frame: x_map (7,48,48), x_sum (18,), h_prev (96,) -> (j_loc, vis, h_next)."""
        xm = np.asarray(x_map, dtype=np.float32)
        xs = np.asarray(x_sum, dtype=np.float32).reshape(-1)
        hp = np.zeros(self.hidden_dim, dtype=np.float32) if h_prev is None else np.asarray(h_prev, dtype=np.float32).reshape(-1)

        c_in, h_in, w_in = xm.shape
        h_out = (h_in + 1) // 2
        w_out = (w_in + 1) // 2
        xp = np.zeros((c_in, h_in + 2, w_in + 2), dtype=np.float32)
        xp[:, 1:-1, 1:-1] = xm
        cols = np.empty((c_in * 9, h_out * w_out), dtype=np.float32)
        row_c = 0
        for dy in range(3):
            ys = slice(dy, dy + h_out * 2, 2)
            for dx in range(3):
                xs_sl = slice(dx, dx + w_out * 2, 2)
                cols[row_c : row_c + c_in] = xp[:, ys, xs_sl].reshape(c_in, -1)
                row_c += c_in
        h = self._stem_w_mat @ cols
        h += self._stem_b_col
        np.maximum(h, np.float32(0.0), out=h)
        h = h.reshape(self._stem_w_mat.shape[0], h_out, w_out)

        h = _dwconv2d_3x3_s2_p1_prepacked(h, self._ds1_dw[0], self._ds1_dw[1])
        h = _conv2d_1x1_relu_prepacked(h, self._ds1_pw[0], self._ds1_pw[1])
        h = _dwconv2d_3x3_s2_p1_prepacked(h, self._ds2_dw[0], self._ds2_dw[1])
        h = _conv2d_1x1_relu_prepacked(h, self._ds2_pw[0], self._ds2_pw[1])
        h = _dwconv2d_3x3_s2_p1_prepacked(h, self._ds3_dw[0], self._ds3_dw[1])
        h = _conv2d_1x1_relu_prepacked(h, self._ds3_pw[0], self._ds3_pw[1])
        h = _conv2d_1x1_relu_prepacked(h, self._sp_pw[0], self._sp_pw[1])

        flat = np.concatenate((h.reshape(-1), xs), axis=0)
        emb = _matvec_f32(self._fuse_w, flat)
        emb += self._fuse_b
        np.maximum(emb, np.float32(0.0), out=emb)
        h_next = _gru_step(emb, hp, self._gru_w_ih, self._gru_b_ih, self._gru_w_hh, self._gru_b_hh)

        j_loc = (_matvec_f32(self._joint_w, h_next) + self._joint_b).reshape(SKEL15_NUM_JOINTS, 3)
        vis_logits = _matvec_f32(self._vis_w, h_next) + self._vis_b
        vis_prob = _sigmoid(vis_logits)
        return j_loc.astype(np.float32), vis_prob.astype(np.float32), h_next


class STGCNIncrementalState:
    """Exact sliding-window causal cache for NumpyLiteSTGCN (T=16)."""

    __slots__ = (
        "t_len",
        "valid",
        "b1_sp",
        "b1_res",
        "b2_sp",
        "b2_res",
        "h2_v",
        "xg_t",
        "hg",
    )

    def __init__(self, t_len=ACTION_WINDOW_T):
        self.t_len = int(t_len)
        self.valid = False
        self.b1_sp = None
        self.b1_res = None
        self.b2_sp = None
        self.b2_res = None
        self.h2_v = None
        self.xg_t = None
        self.hg = None

    def invalidate(self):
        self.valid = False


class NumpyLiteSTGCN:
    """Pure NumPy 1.17 / Python 3.8 runtime for LiteSTGCNActionNet (BN-folded, exact incremental)."""

    def __init__(self, manifest_path):
        self.manifest, self.w, self.manifest_sha256 = _verify_manifest_and_load_npz(manifest_path)
        self.classes = tuple(self.manifest["classes"])
        self.num_classes = len(self.classes)

        w = self.w
        self._b1 = self._pack_block(w, "b1")
        self._b2 = self._pack_block(w, "b2")
        gw = w["glob_w"]
        self._glob_w0 = np.ascontiguousarray(gw[:, :, 0], dtype=np.float32)
        self._glob_w1 = np.ascontiguousarray(gw[:, :, 1], dtype=np.float32)
        self._glob_w2 = np.ascontiguousarray(gw[:, :, 2], dtype=np.float32)
        self._glob_b = np.ascontiguousarray(w["glob_b"][:, None], dtype=np.float32)
        self._fc1_w = np.ascontiguousarray(w["fc1_w"], dtype=np.float32)
        self._fc1_b = np.ascontiguousarray(w["fc1_b"], dtype=np.float32)
        self._fc2_w = np.ascontiguousarray(w["fc2_w"], dtype=np.float32)
        self._fc2_b = np.ascontiguousarray(w["fc2_b"], dtype=np.float32)

    @staticmethod
    def _pack_block(w, prefix):
        has_res = (prefix + "_res_w") in w
        res_w, res_b = _pack_pw(w[prefix + "_res_w"], w[prefix + "_res_b"]) if has_res else (None, None)
        sp_w, sp_b = _pack_pw(w[prefix + "_sp_w"], w[prefix + "_sp_b"])
        a_hat = np.ascontiguousarray(w[prefix + "_a_hat"], dtype=np.float32)
        tc_w = w[prefix + "_tc_w"]
        tc_w0 = np.ascontiguousarray(tc_w[:, :, 0, 0], dtype=np.float32)
        tc_w1 = np.ascontiguousarray(tc_w[:, :, 1, 0], dtype=np.float32)
        tc_w2 = np.ascontiguousarray(tc_w[:, :, 2, 0], dtype=np.float32)
        tc_b = np.ascontiguousarray(w[prefix + "_tc_b"][:, None], dtype=np.float32)
        return {
            "has_res": has_res,
            "res_w": res_w,
            "res_b": res_b,
            "sp_w": sp_w,
            "sp_b": sp_b,
            "a_hat": a_hat,
            "tc_w0": tc_w0,
            "tc_w1": tc_w1,
            "tc_w2": tc_w2,
            "tc_b": tc_b,
            "c_out": int(sp_w.shape[0]),
        }

    @staticmethod
    def _run_block_full(x, blk):
        # x: (C_in, T, 15)
        c_in, t_len, v_len = x.shape
        tv = t_len * v_len
        c_out = blk["c_out"]
        if blk["has_res"]:
            res = (blk["res_w"] @ x.reshape(c_in, tv) + blk["res_b"]).reshape(c_out, t_len, v_len)
        else:
            res = x
        xg = np.matmul(x, blk["a_hat"])
        sp = blk["sp_w"] @ xg.reshape(c_in, tv)
        sp += blk["sp_b"]
        np.maximum(sp, np.float32(0.0), out=sp)
        sp = sp.reshape(c_out, t_len, v_len)

        out = blk["tc_w2"] @ sp.reshape(c_out, tv)
        out += blk["tc_b"]
        out = out.reshape(c_out, t_len, v_len)
        out += res
        if t_len >= 2:
            out[:, 1:, :] += (blk["tc_w1"] @ sp[:, :-1, :].reshape(c_out, (t_len - 1) * v_len)).reshape(
                c_out, t_len - 1, v_len
            )
        if t_len >= 3:
            out[:, 2:, :] += (blk["tc_w0"] @ sp[:, :-2, :].reshape(c_out, (t_len - 2) * v_len)).reshape(
                c_out, t_len - 2, v_len
            )
        np.maximum(out, np.float32(0.0), out=out)
        return out, sp, res

    def _finish_head(self, h2_v, hg):
        g_mean = np.mean(h2_v, axis=1)
        g_last = h2_v[:, -1]
        k_mean = np.mean(hg, axis=1)
        k_last = hg[:, -1]
        feat = np.concatenate((g_mean, g_last, k_mean, k_last), axis=0)
        z = _matvec_f32(self._fc1_w, feat)
        z += self._fc1_b
        np.maximum(z, np.float32(0.0), out=z)
        logits = _matvec_f32(self._fc2_w, z) + self._fc2_b
        return _softmax(logits)

    def predict_probs(self, x_node_win, x_glob_win, inc_state=None, save_state=False):
        """Predict class probabilities for one causal window: (T,15,11), (T,24) -> (C,).

        If `inc_state` is provided and `save_state=True`, initializes `inc_state` for
        subsequent exact O(1)-amortized `predict_probs_incremental` calls.
        """
        xn = np.asarray(x_node_win, dtype=np.float32)
        xg = np.asarray(x_glob_win, dtype=np.float32)
        x = np.ascontiguousarray(np.transpose(xn, (2, 0, 1)))  # (11, T, 15)
        h1, b1_sp, b1_res = self._run_block_full(x, self._b1)
        h2, b2_sp, b2_res = self._run_block_full(h1, self._b2)
        h2_v = np.mean(h2, axis=2)  # (48, T)

        xg_t = np.ascontiguousarray(np.transpose(xg, (1, 0)))  # (24, T)
        t_len = xg_t.shape[1]
        hg = self._glob_w2 @ xg_t
        hg += self._glob_b
        if t_len >= 2:
            hg[:, 1:] += self._glob_w1 @ xg_t[:, :-1]
        if t_len >= 3:
            hg[:, 2:] += self._glob_w0 @ xg_t[:, :-2]
        np.maximum(hg, np.float32(0.0), out=hg)

        if inc_state is not None and save_state and t_len >= 6:
            inc_state.t_len = int(t_len)
            inc_state.b1_sp = b1_sp
            inc_state.b1_res = b1_res if self._b1["has_res"] else b1_res.copy()
            inc_state.b2_sp = b2_sp
            inc_state.b2_res = b2_res if self._b2["has_res"] else b2_res.copy()
            inc_state.h2_v = h2_v
            inc_state.xg_t = xg_t
            inc_state.hg = hg
            inc_state.valid = True

        return self._finish_head(h2_v, hg)

    def predict_probs_incremental(self, x_node_step, x_glob_step, inc_state):
        """Exact shift-by-1 causal update matching `predict_probs` on the shifted T-frame window."""
        t_len = inc_state.t_len
        b1 = self._b1
        b2 = self._b2
        c1 = b1["c_out"]
        c2 = b2["c_out"]

        x_last = np.ascontiguousarray(np.asarray(x_node_step, dtype=np.float32).T)  # (11, 15)
        g_last_in = np.asarray(x_glob_step, dtype=np.float32).reshape(-1)          # (24,)

        # --- Block 1: shift spatial/res buffers by 1, compute only newest slice t = T-1 ---
        b1_sp = inc_state.b1_sp
        b1_res = inc_state.b1_res
        b1_sp[:, :-1, :] = b1_sp[:, 1:, :]
        b1_res[:, :-1, :] = b1_res[:, 1:, :]

        if b1["has_res"]:
            b1_res[:, -1, :] = b1["res_w"] @ x_last + b1["res_b"]
        else:
            b1_res[:, -1, :] = x_last
        sp1_last = b1["sp_w"] @ (x_last @ b1["a_hat"])
        sp1_last += b1["sp_b"]
        np.maximum(sp1_last, np.float32(0.0), out=sp1_last)
        b1_sp[:, -1, :] = sp1_last

        # Recompute ONLY b1_out at t in (0, 1, T-1) — slices 2..T-2 are algebraically identical to prev 3..T-1
        s1_01l = np.concatenate((b1_sp[:, 0, :], b1_sp[:, 1, :], b1_sp[:, t_len - 1, :]), axis=1)
        o1 = b1["tc_w2"] @ s1_01l
        o1 += b1["tc_b"]
        o1[:, 0:15] += b1_res[:, 0, :]
        o1[:, 15:30] += b1_res[:, 1, :]
        o1[:, 30:45] += b1_res[:, t_len - 1, :]
        s1_w1 = np.concatenate((b1_sp[:, 0, :], b1_sp[:, t_len - 2, :]), axis=1)
        o1[:, 15:45] += b1["tc_w1"] @ s1_w1
        o1[:, 30:45] += b1["tc_w0"] @ b1_sp[:, t_len - 3, :]
        np.maximum(o1, np.float32(0.0), out=o1)

        # --- Block 2: shift unchanged 3..T-1 -> 2..T-2, recompute spatial/res for (0, 1, T-1) ---
        b2_sp = inc_state.b2_sp
        b2_res = inc_state.b2_res
        b2_sp[:, 2 : t_len - 1, :] = b2_sp[:, 3:t_len, :]
        b2_res[:, 2 : t_len - 1, :] = b2_res[:, 3:t_len, :]

        if b2["has_res"]:
            r2_01l = b2["res_w"] @ o1 + b2["res_b"]
        else:
            r2_01l = o1
        b2_res[:, 0, :] = r2_01l[:, 0:15]
        b2_res[:, 1, :] = r2_01l[:, 15:30]
        b2_res[:, t_len - 1, :] = r2_01l[:, 30:45]

        xg2 = np.matmul(o1.reshape(c1, 3, 15), b2["a_hat"]).reshape(c1, 45)
        sp2_01l = b2["sp_w"] @ xg2
        sp2_01l += b2["sp_b"]
        np.maximum(sp2_01l, np.float32(0.0), out=sp2_01l)
        b2_sp[:, 0, :] = sp2_01l[:, 0:15]
        b2_sp[:, 1, :] = sp2_01l[:, 15:30]
        b2_sp[:, t_len - 1, :] = sp2_01l[:, 30:45]

        # Recompute ONLY b2_out at t in (0, 1, 2, 3, T-1) — slices 4..T-2 match prev 5..T-1
        h2_v = inc_state.h2_v
        h2_v[:, 4 : t_len - 1] = h2_v[:, 5:t_len]

        s2_w2 = np.concatenate(
            (b2_sp[:, 0, :], b2_sp[:, 1, :], b2_sp[:, 2, :], b2_sp[:, 3, :], b2_sp[:, t_len - 1, :]),
            axis=1,
        )
        o2 = b2["tc_w2"] @ s2_w2
        o2 += b2["tc_b"]
        o2[:, 0:15] += b2_res[:, 0, :]
        o2[:, 15:30] += b2_res[:, 1, :]
        o2[:, 30:45] += b2_res[:, 2, :]
        o2[:, 45:60] += b2_res[:, 3, :]
        o2[:, 60:75] += b2_res[:, t_len - 1, :]
        s2_w1 = np.concatenate(
            (b2_sp[:, 0, :], b2_sp[:, 1, :], b2_sp[:, 2, :], b2_sp[:, t_len - 2, :]),
            axis=1,
        )
        o2[:, 15:75] += b2["tc_w1"] @ s2_w1
        s2_w0 = np.concatenate(
            (b2_sp[:, 0, :], b2_sp[:, 1, :], b2_sp[:, t_len - 3, :]),
            axis=1,
        )
        o2[:, 30:75] += b2["tc_w0"] @ s2_w0
        np.maximum(o2, np.float32(0.0), out=o2)

        o2_mean = np.mean(o2.reshape(c2, 5, 15), axis=2)  # (C2, 5)
        h2_v[:, 0] = o2_mean[:, 0]
        h2_v[:, 1] = o2_mean[:, 1]
        h2_v[:, 2] = o2_mean[:, 2]
        h2_v[:, 3] = o2_mean[:, 3]
        h2_v[:, t_len - 1] = o2_mean[:, 4]

        # --- Global conv: shift 3..T-1 -> 2..T-2, recompute (0, 1, T-1) ---
        xg_t = inc_state.xg_t
        hg = inc_state.hg
        xg_t[:, :-1] = xg_t[:, 1:]
        xg_t[:, -1] = g_last_in
        hg[:, 2 : t_len - 1] = hg[:, 3:t_len]

        g_01l = np.stack((xg_t[:, 0], xg_t[:, 1], xg_t[:, t_len - 1]), axis=1)  # (24, 3)
        og = self._glob_w2 @ g_01l
        og += self._glob_b
        g_w1 = np.stack((xg_t[:, 0], xg_t[:, t_len - 2]), axis=1)  # (24, 2)
        og[:, 1:3] += self._glob_w1 @ g_w1
        og[:, 2] += _matvec_f32(self._glob_w0, xg_t[:, t_len - 3])
        np.maximum(og, np.float32(0.0), out=og)
        hg[:, 0] = og[:, 0]
        hg[:, 1] = og[:, 1]
        hg[:, t_len - 1] = og[:, 2]

        return self._finish_head(h2_v, hg)


class _TrackCausalState:
    """Per-track causal sliding history for HR10ShadowPipeline."""

    def __init__(self, hidden_dim, win_t=ACTION_WINDOW_T):
        self.win_t = int(win_t)
        self.h_pose = np.zeros(hidden_dim, dtype=np.float32)
        self.prev_map5 = None
        self.prev_stats = None
        self.prev_stamp_s = None
        self.prev_vox_count = None
        self.seq_stepper = SkeletonSequenceFeatureStepper(fps=9.6)
        self.node_buf = deque(maxlen=self.win_t)
        self.glob_buf = deque(maxlen=self.win_t)
        self.p4_inc = STGCNIncrementalState(self.win_t)
        self.a9_inc = STGCNIncrementalState(self.win_t)
        self.fall_inc = STGCNIncrementalState(self.win_t)
        # Fall event latch state (fixed HR-09 protocol: high=0.55, low=0.20, pos=0.25s, rel=0.50s)
        self.pos_since = None
        self.neg_since = None
        self.fall_active = False
        self.event_counter = 0

    def invalidate_stgcn(self):
        self.p4_inc.invalidate()
        self.a9_inc.invalidate()
        self.fall_inc.invalidate()

    def reset_temporal(self):
        self.h_pose[:] = 0.0
        self.prev_map5 = None
        self.prev_stats = None
        self.prev_stamp_s = None
        self.prev_vox_count = None
        self.seq_stepper.reset()
        self.node_buf.clear()
        self.glob_buf.clear()
        self.invalidate_stgcn()
        self.pos_since = None
        self.neg_since = None


def _is_fov_edge_truncated(box_rc, vox_count, prev_vox_count):
    """Detect sensor FOV-border clipping (256x192 IFW192S grid) to suppress false exit fall latches."""
    if box_rc is None or len(box_rc) < 4:
        return False
    c0, r0, c1, r1 = int(box_rc[0]), int(box_rc[1]), int(box_rc[2]), int(box_rc[3])
    touch_lr = (c0 <= 4) or (c1 >= 251)
    touch_top = r0 <= 2
    touch_bot = r1 >= 189
    if not (touch_lr or touch_top or touch_bot):
        return False
    if vox_count < 35:
        return True
    if touch_top:
        return True
    if touch_lr and prev_vox_count is not None and prev_vox_count >= 45 and vox_count < int(0.55 * prev_vox_count):
        return True
    return False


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

    def _run_stgcn(self, net, inc_state, node_step, glob_step, win_node, win_glob, full_window_ready):
        if full_window_ready and inc_state.valid:
            return net.predict_probs_incremental(node_step, glob_step, inc_state)
        return net.predict_probs(win_node, win_glob, inc_state=inc_state, save_state=full_window_ready)

    def step_track(
        self,
        track_id,
        points_xyz,
        stamp_s,
        *,
        observed=True,
        voxel_size_m=0.05,
        run_classifiers=True,
        box_rc=None,
        enable_fov_exit_guard=True,
    ):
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
        if not np.isfinite(xyz).all():
            xyz = xyz[np.isfinite(xyz).all(axis=1)]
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

        vox_count = int(len(vox_xyz))
        fov_truncated = bool(
            enable_fov_exit_guard and _is_fov_edge_truncated(box_rc, vox_count, ts.prev_vox_count)
        )
        ts.prev_vox_count = vox_count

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

        # O(1) incremental position-invariant skeleton feature step
        node_step, glob_step = ts.seq_stepper.step(j_final, vis_final, height_m=h_final)
        ts.node_buf.append(node_step)
        ts.glob_buf.append(glob_step)

        if not run_classifiers:
            ts.invalidate_stgcn()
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
                "fov_edge_truncated": fov_truncated,
                "new_event": None,
                "confirmed_enabled": False,
                "semantic_truth": "UNKNOWN",
            }

        # Build causal window ONLY during warmup (<16 frames) or right after invalidation
        n_buf = len(ts.node_buf)
        win_t = ts.win_t
        full_window_ready = n_buf == win_t
        need_full = (not full_window_ready) or (not ts.p4_inc.valid)
        win_node = None
        win_glob = None
        if need_full:
            if full_window_ready:
                win_node = np.stack(list(ts.node_buf), axis=0)
                win_glob = np.stack(list(ts.glob_buf), axis=0)
            else:
                pad_k = win_t - n_buf
                win_node = np.empty((win_t, SKEL15_NUM_JOINTS, NODE_FEAT_DIM), dtype=np.float32)
                win_glob = np.empty((win_t, GLOB_FEAT_DIM), dtype=np.float32)
                win_node[:pad_k] = ts.node_buf[0]
                win_glob[:pad_k] = ts.glob_buf[0]
                for idx_i, (nf, gf) in enumerate(zip(ts.node_buf, ts.glob_buf)):
                    win_node[pad_k + idx_i] = nf
                    win_glob[pad_k + idx_i] = gf

        # 4-class posture prediction (exact incremental when window is full & warm)
        p4 = self._run_stgcn(self.posture4_net, ts.p4_inc, node_step, glob_step, win_node, win_glob, full_window_ready)
        p4_idx = int(np.argmax(p4))
        sem_label = self.posture4_net.classes[p4_idx]
        sem_conf = float(p4[p4_idx])
        posture_probs = {cls: round(float(p4[i]), 4) for i, cls in enumerate(self.posture4_net.classes)}

        # Optional 9-class synthetic action hint
        action9_label = None
        action9_probs = None
        if self.action9_net is not None:
            p9 = self._run_stgcn(self.action9_net, ts.a9_inc, node_step, glob_step, win_node, win_glob, full_window_ready)
            action9_label = self.action9_net.classes[int(np.argmax(p9))]
            action9_probs = {cls: round(float(p9[i]), 4) for i, cls in enumerate(self.action9_net.classes)}

        # Optional causal fall event probability & fixed latch (confirmed_enabled=False)
        fall_prob = None
        fall_state = "posture_only"
        new_event = None
        if self.fall_net is not None:
            pf = self._run_stgcn(self.fall_net, ts.fall_inc, node_step, glob_step, win_node, win_glob, full_window_ready)
            fall_prob = float(pf[1])
            if fov_truncated and not ts.fall_active:
                # Suppress new fall latch onset while person cluster is clipped by sensor FOV edge
                ts.pos_since = None
                fall_state = "fov_truncated"
            else:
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
            "fov_edge_truncated": fov_truncated,
            "new_event": new_event,
            "confirmed_enabled": False,
            "semantic_truth": "UNKNOWN",
        }
