# -*- coding: utf-8 -*-
"""HR-09 v2 pure-NumPy runtime (Python 3.8.10 + NumPy 1.17.4 compatible).

Zero sklearn / torch / joblib / ROS dependencies at inference time.
Provides:
  1. extract_rf51_numpy(xyz_i): exact 51-dim permutation-invariant feature vector
     matching pc_apps/human_ml/frame_feature.py::extract_features.
  2. NumpyDecisionForest: vectorized pure-NumPy inference for exported
     scikit-learn RandomForestClassifier (binary or multi-class).
  3. NumpyTemporalGRU: pure-NumPy masked single-layer GRU cell matching
     PyTorch nn.GRU (r, z, n gate order).
  4. compute_causal_window_features(...): 24-dim second-based causal trajectory
     feature extractor for fall-vs-lying/ADL discrimination.
  5. HR09ShadowPipeline: multi-track causal semantic posture + fall-event
     candidate sidecar (confirmed_enabled=False, semantic_truth='UNKNOWN').
"""
from collections import deque
import hashlib
import json
import math
from pathlib import Path

import numpy as np

RF51_DIM = 51
RF51_NAMES = [
    "n_pts", "min_pts", "max_pts", "i_mean", "i_std",
    "x_p10", "x_p50", "x_p90", "y_p10", "y_p50", "y_p90",
    "z_p10", "z_p50", "z_p90",
    "zb_03", "zb_036", "zb_069", "zb_0912", "zb_1215",
    "zb_1518", "zb_1822", "zb_2226", "zb_26up",
    "cx", "cy", "cz", "cov_xx", "cov_xy", "cov_xz",
    "cov_yy", "cov_yz", "cov_zz",
    "pca_ev0", "pca_ev1", "pca_ev2", "pca_r01", "pca_r12",
    "pca_axis0_z", "pca_axis1_z", "pca_axis2_z",
    "r_xy_spread", "z_range", "z_tilt_log",
    "upright_score", "i_p10", "i_p50", "i_p90",
    "pca_r02", "pca_shape_spread",
    "n_pts_ratio_near", "z_max",
]

POSTURE4_CLASSES = ("none", "upright", "sit_squat_bend", "low_on_floor")

TEMPORAL_FEAT_NAMES = (
    "cur_centroid_h",
    "cur_top_h",
    "cur_bot_h",
    "cur_vspan",
    "cur_horiz",
    "cur_aspect",
    "cur_inclination_deg",
    "cur_p_low",
    "cur_p_upright",
    "cur_p_sit_squat",
    "anchor_top_h_3s",
    "drop_top_from_anchor_3s",
    "drop_top_1_0s",
    "drop_top_2_0s",
    "min_top_vel_2_5s",
    "min_centroid_vel_2_5s",
    "min_top_acc_2_5s",
    "max_brake_acc_2_5s",
    "mean_descent_rate_to_cur",
    "descent_duration_s",
    "low_hold_s",
    "p_low_mean_0_6s",
    "aspect_drop_from_anchor",
    "had_upright_before_low",
)


def sha256_file(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _sigmoid(x):
    x = np.asarray(x, dtype=np.float64)
    exp = np.exp(-np.abs(x))
    return np.where(x >= 0.0, 1.0 / (1.0 + exp), exp / (1.0 + exp))


_Z_BIN_EDGES = np.array([-1.0, 0.3, 0.6, 0.9, 1.2, 1.5, 1.8, 2.2, 2.6, 1e9], dtype=np.float64)


def _sorted_pct(s_arr, p):
    """Exact linear-interpolation percentile on a pre-sorted 1D float64 array."""
    n = s_arr.shape[0]
    pos = (p * 0.01) * (n - 1)
    lo = int(pos)
    hi = lo + 1 if lo + 1 < n else lo
    frac = pos - lo
    return float(s_arr[lo] + frac * (s_arr[hi] - s_arr[lo]))


def extract_rf51_numpy(xyz_i):
    """Exact pure-NumPy match to pc_apps/human_ml/frame_feature.py::extract_features."""
    arr = np.asarray(xyz_i, dtype=np.float32)
    out = np.zeros(RF51_DIM, dtype=np.float32)
    if arr.ndim != 2 or arr.shape[1] < 3:
        return out
    n = int(arr.shape[0])
    if n < 10:
        return out
    xyz = arr[:, :3]
    has_i = arr.shape[1] >= 4
    i_v = arr[:, 3] if has_i else None

    if has_i:
        if not np.isfinite(xyz).all() or not np.isfinite(i_v).all():
            keep = np.isfinite(xyz).all(axis=1) & np.isfinite(i_v)
            xyz = xyz[keep]
            i_v = i_v[keep]
            n = int(xyz.shape[0])
            if n < 10:
                return out
    else:
        if not np.isfinite(xyz).all():
            keep = np.isfinite(xyz).all(axis=1)
            xyz = xyz[keep]
            n = int(xyz.shape[0])
            if n < 10:
                return out

    out[0] = float(n)
    out[1] = 10.0
    out[2] = float(max(n, 2000))
    if has_i:
        out[3] = float(i_v.mean())
        out[4] = float(math.log10(float(i_v.std()) + 1.0))

    xyz64 = xyz.astype(np.float64)
    xs = np.sort(xyz64[:, 0])
    ys = np.sort(xyz64[:, 1])
    zs = np.sort(xyz64[:, 2])

    out[5] = _sorted_pct(xs, 10.0)
    out[6] = _sorted_pct(xs, 50.0)
    out[7] = _sorted_pct(xs, 90.0)
    out[8] = _sorted_pct(ys, 10.0)
    out[9] = _sorted_pct(ys, 50.0)
    out[10] = _sorted_pct(ys, 90.0)
    zp10 = _sorted_pct(zs, 10.0)
    zp50 = _sorted_pct(zs, 50.0)
    zp90 = _sorted_pct(zs, 90.0)
    out[11] = zp10
    out[12] = zp50
    out[13] = zp90

    inv_n = 1.0 / float(n)
    b_idx = np.searchsorted(zs, _Z_BIN_EDGES, side="left")
    for k in range(9):
        out[14 + k] = float(b_idx[k + 1] - b_idx[k]) * inv_n

    c64 = xyz64.mean(axis=0)
    out[23] = float(c64[0])
    out[24] = float(c64[1])
    out[25] = float(c64[2])
    if n > 3:
        d = xyz64 - c64
        cov = (d.T @ d) / float(n - 1)
    else:
        cov = np.zeros((3, 3), dtype=np.float64)
    out[26] = float(cov[0, 0])
    out[27] = float(cov[0, 1])
    out[28] = float(cov[0, 2])
    out[29] = float(cov[1, 1])
    out[30] = float(cov[1, 2])
    out[31] = float(cov[2, 2])

    ev = np.zeros(3, dtype=np.float64)
    try:
        w, V = np.linalg.eigh(cov)
        # Preserve exact column ordering of pc_apps/human_ml/frame_feature.py
        ev = w[::-1]
        out[32] = float(ev[0])
        out[33] = float(ev[1])
        out[34] = float(ev[2])
        out[35] = float(ev[0] / max(float(ev[1]), 1e-9))
        out[36] = float(ev[1] / max(float(ev[2]), 1e-9))
        out[37] = float(abs(V[2, 0]))
        out[38] = float(abs(V[2, 1]))
        out[39] = float(abs(V[2, 2]))
        out[40] = float(ev[0] / max(float(ev[2]), 1e-9))
    except np.linalg.LinAlgError:
        pass

    r = np.hypot(xyz[:, 0], xyz[:, 1])
    out[41] = float(np.std(r))
    z_range = zp90 - zp10
    out[42] = float(z_range)
    if out[42] > 0.01:
        out[43] = float(math.log10(abs(float(out[42]))))
    up_cnt = int(b_idx[7] - int(np.searchsorted(zs, 1.2, side="right")))
    mid_cnt = int(b_idx[4] - int(np.searchsorted(zs, 0.4, side="left")))
    if mid_cnt > 0:
        out[44] = float(up_cnt) / float(max(mid_cnt, 1))
    if has_i:
        is64 = np.sort(i_v.astype(np.float64))
        out[45] = _sorted_pct(is64, 10.0)
        out[46] = _sorted_pct(is64, 50.0)
        out[47] = _sorted_pct(is64, 90.0)
    out[48] = float(np.count_nonzero(r < 3.0)) * inv_n
    out[49] = float(zp90)
    out[50] = float(ev[0] + ev[1] + ev[2])
    return out


class NumpyDecisionForest:
    """Pure-NumPy packed RandomForest classifier (binary or multi-class)."""

    def __init__(self, npz_path):
        with np.load(npz_path, allow_pickle=False) as d:
            self.feature = np.asarray(d["feature"], dtype=np.int32)
            self.threshold = np.asarray(d["threshold"], dtype=np.float64)
            self.children_left = np.asarray(d["children_left"], dtype=np.int32)
            self.children_right = np.asarray(d["children_right"], dtype=np.int32)
            self.value = np.asarray(d["value"], dtype=np.float64)
            self.offsets = np.asarray(d["offsets"], dtype=np.int32)
            self.classes = np.asarray(d["classes"], dtype=np.int64)
            self.n_features = int(np.asarray(d["n_features"]).reshape(-1)[0])
        if (
            self.offsets.ndim != 1
            or len(self.offsets) < 2
            or self.value.ndim != 2
            or self.value.shape[1] != len(self.classes)
            or self.n_features < 1
        ):
            raise ValueError("Invalid packed NumpyDecisionForest archive")
        self.n_trees = int(len(self.offsets) - 1)
        self.n_classes = int(len(self.classes))
        # Pre-extract Python lists for ultra-fast O(depth) single-sample real-time inference
        self._feat_list = self.feature.tolist()
        self._thr_list = self.threshold.tolist()
        self._left_list = self.children_left.tolist()
        self._right_list = self.children_right.tolist()
        self._offs_list = self.offsets.tolist()
        totals = np.maximum(self.value.sum(axis=1, keepdims=True), 1e-12)
        self._leaf_prob_list = (self.value / totals).tolist()

    def predict_proba(self, X):
        arr = np.asarray(X, dtype=np.float32)
        if np.iscomplexobj(arr):
            raise ValueError("Complex features unsupported")
        if arr.ndim == 1:
            arr = arr.reshape(1, -1)
        if arr.ndim != 2 or arr.shape[1] != self.n_features:
            raise ValueError("Expected feature shape (N, %d), got %s" % (self.n_features, arr.shape))
        if not np.isfinite(arr).all():
            raise ValueError("Non-finite features passed to NumpyDecisionForest")

        # Fast scalar path for single-sample streaming (zero per-depth NumPy dispatch overhead)
        n = int(arr.shape[0])
        if n == 1:
            row = arr[0].tolist()
            feat_l = self._feat_list
            thr_l = self._thr_list
            left_l = self._left_list
            right_l = self._right_list
            offs_l = self._offs_list
            lprob_l = self._leaf_prob_list
            nc = self.n_classes
            acc = [0.0] * nc
            for ti in range(self.n_trees):
                base = offs_l[ti]
                node = base
                while True:
                    fi = feat_l[node]
                    if fi < 0:
                        break
                    if row[fi] <= thr_l[node]:
                        node = base + left_l[node]
                    else:
                        node = base + right_l[node]
                lp = lprob_l[node]
                for c in range(nc):
                    acc[c] += lp[c]
            inv = 1.0 / float(self.n_trees)
            return np.asarray([[v * inv for v in acc]], dtype=np.float64)

        # Batch vectorized path for offline multi-row evaluation
        probs = np.zeros((n, self.n_classes), dtype=np.float64)
        feat = self.feature
        thr = self.threshold
        left = self.children_left
        right = self.children_right
        val = self.value
        offs = self.offsets

        for ti in range(self.n_trees):
            base = int(offs[ti])
            nodes = np.full(n, base, dtype=np.int32)
            while True:
                f_idx = feat[nodes]
                active = f_idx >= 0
                if not np.any(active):
                    break
                act_rows = np.nonzero(active)[0]
                act_nodes = nodes[act_rows]
                act_f = f_idx[act_rows]
                go_left = arr[act_rows, act_f] <= thr[act_nodes]
                nodes[act_rows] = base + np.where(go_left, left[act_nodes], right[act_nodes])
            leaf_v = val[nodes]
            totals = leaf_v.sum(axis=1, keepdims=True)
            probs += np.divide(leaf_v, np.maximum(totals, 1e-12))

        probs /= float(self.n_trees)
        return probs


class NumpyTemporalGRU:
    """Pure-NumPy single-layer masked GRU (PyTorch r, z, n gate order)."""

    def __init__(self, npz_path):
        with np.load(npz_path, allow_pickle=False) as d:
            self.mean = np.asarray(d["mean"], dtype=np.float64)
            self.scale = np.asarray(d["scale"], dtype=np.float64)
            self.weight_ih = np.asarray(d["weight_ih"], dtype=np.float64)
            self.weight_hh = np.asarray(d["weight_hh"], dtype=np.float64)
            self.bias_ih = np.asarray(d["bias_ih"], dtype=np.float64)
            self.bias_hh = np.asarray(d["bias_hh"], dtype=np.float64)
            self.head_weight = np.asarray(d["head_weight"], dtype=np.float64)
            self.head_bias = np.asarray(d["head_bias"], dtype=np.float64)
        self.raw_dim = int(self.mean.shape[0])
        self.input_dim = int(self.weight_ih.shape[1])
        self.hidden_size = int(self.weight_hh.shape[1])
        if (
            self.input_dim != 2 * self.raw_dim
            or self.scale.shape != (self.raw_dim,)
            or np.any(self.scale <= 0.0)
            or not np.isfinite(self.mean).all()
            or not np.isfinite(self.scale).all()
        ):
            raise ValueError("Invalid NumpyTemporalGRU archive")

    def encode(self, raw_vec):
        v = np.asarray(raw_vec, dtype=np.float64)
        if v.shape[-1] != self.raw_dim or np.iscomplexobj(v) or np.isinf(v).any():
            raise ValueError("Invalid GRU raw feature vector")
        mask = np.isfinite(v)
        normed = np.zeros(v.shape, dtype=np.float64)
        normed[mask] = ((np.where(mask, v, self.mean) - self.mean) / self.scale)[mask]
        return np.concatenate((normed, mask.astype(np.float64)), axis=-1)

    def step(self, raw_vec, hidden=None):
        x = self.encode(raw_vec)
        h = np.zeros(self.hidden_size, dtype=np.float64) if hidden is None else np.asarray(hidden, dtype=np.float64)
        if x.shape != (self.input_dim,) or h.shape != (self.hidden_size,) or not np.isfinite(h).all():
            raise ValueError("Invalid GRU step shapes")
        ir, iz, inn = np.split(self.weight_ih @ x + self.bias_ih, 3)
        hr, hz, hn = np.split(self.weight_hh @ h + self.bias_hh, 3)
        r = _sigmoid(ir + hr)
        z = _sigmoid(iz + hz)
        n_cand = np.tanh(inn + r * hn)
        out_h = (1.0 - z) * n_cand + z * h
        logit = float((self.head_weight @ out_h + self.head_bias)[0])
        prob = float(_sigmoid(logit))
        return prob, out_h


def pack_sklearn_forest(clf, out_npz):
    """Export fitted scikit-learn RandomForestClassifier to packed pure-NumPy .npz."""
    feats, thrs, lefts, rights, vals = [], [], [], [], []
    offsets = [0]
    for est in clf.estimators_:
        t = est.tree_
        feats.append(t.feature.astype(np.int32))
        thrs.append(t.threshold.astype(np.float64))
        lefts.append(t.children_left.astype(np.int32))
        rights.append(t.children_right.astype(np.int32))
        vals.append(t.value.reshape(t.value.shape[0], -1).astype(np.float64))
        offsets.append(offsets[-1] + int(t.node_count))
    np.savez_compressed(
        out_npz,
        feature=np.concatenate(feats),
        threshold=np.concatenate(thrs),
        children_left=np.concatenate(lefts),
        children_right=np.concatenate(rights),
        value=np.vstack(vals),
        offsets=np.asarray(offsets, dtype=np.int32),
        classes=np.asarray(clf.classes_, dtype=np.int64),
        n_features=np.asarray([int(clf.n_features_in_)], dtype=np.int32),
    )
    return sha256_file(out_npz)


def extract_frame_kinematics(pts_lev, prev_state=None, dt_s=None):
    """Pure-NumPy frame geometry & instantaneous kinematics on leveled target points (N, 3)."""
    p = np.asarray(pts_lev, dtype=np.float64)
    if p.ndim != 2 or p.shape[1] < 3 or len(p) < 10 or not np.isfinite(p[:, :3]).all():
        return None
    xyz = p[:, :3]
    z = xyz[:, 2]
    n = int(xyz.shape[0])
    zs = np.sort(z)
    c = xyz.mean(axis=0)
    centroid_h = float(c[2])
    top_h = _sorted_pct(zs, 95.0)
    bot_h = _sorted_pct(zs, 5.0)
    vspan = float(zs[-1] - zs[0])
    x_col = xyz[:, 0]
    y_col = xyz[:, 1]
    hx = float(x_col.max() - x_col.min())
    hy = float(y_col.max() - y_col.min())
    horiz = hx if hx >= hy else hy
    aspect = vspan / (horiz if horiz > 0.10 else 0.10)

    centred = xyz - c
    cov = (centred.T @ centred) / float(n)
    vals, vecs = np.linalg.eigh(cov)
    axis_valid = bool(vals[-1] > 1e-12 and vals[-1] >= 1.2 * max(float(vals[-2]), 1e-12))
    if axis_valid:
        cos_z = min(1.0, abs(float(vecs[2, -1])))
        inclination = math.degrees(math.acos(cos_z))
    else:
        inclination = 45.0

    vel_c = 0.0
    vel_t = 0.0
    acc_t = 0.0
    if prev_state is not None and dt_s is not None and math.isfinite(dt_s) and 0.01 < dt_s <= 0.5:
        vel_c = (centroid_h - prev_state["centroid_h"]) / dt_s
        vel_t = (top_h - prev_state["top_h"]) / dt_s
        if prev_state.get("has_vel"):
            acc_t = (vel_t - prev_state["vel_t"]) / dt_s
        has_vel = True
    else:
        has_vel = False

    return {
        "centroid_h": centroid_h,
        "top_h": top_h,
        "bot_h": bot_h,
        "vspan": vspan,
        "horiz": horiz,
        "aspect": aspect,
        "inclination": inclination,
        "axis_valid": 1.0 if axis_valid else 0.0,
        "vel_c": vel_c,
        "vel_t": vel_t,
        "acc_t": acc_t,
        "log_pts": math.log1p(float(len(xyz))),
        "has_vel": has_vel,
    }


def compute_causal_window_features(history):
    """Build 24-dim causal second-based trajectory vector from trailing track history.

    history: sequence of dicts ordered by increasing timestamp `t`, covering up to ~3.5 s.
    """
    if not history:
        return np.zeros(len(TEMPORAL_FEAT_NAMES), dtype=np.float32)
    cur = history[-1]
    t_now = cur["t"]

    # Anchor within trailing 3.5 s
    win_35 = [h for h in history if t_now - h["t"] <= 3.5 + 1e-9]
    win_25 = [h for h in win_35 if t_now - h["t"] <= 2.5 + 1e-9]
    win_06 = [h for h in win_25 if t_now - h["t"] <= 0.6 + 1e-9]

    anchor_rec = max(win_35, key=lambda h: h["top_h"])
    anchor_top_h = float(anchor_rec["top_h"])
    anchor_aspect = float(anchor_rec["aspect"])
    drop_anchor = max(0.0, anchor_top_h - float(cur["top_h"]))

    # Height drop over trailing 1.0 s and 2.0 s
    h_1s = [h["top_h"] for h in win_25 if 0.7 <= (t_now - h["t"]) <= 1.25]
    h_2s = [h["top_h"] for h in win_25 if 1.6 <= (t_now - h["t"]) <= 2.4]
    drop_1s = max(0.0, (max(h_1s) - cur["top_h"])) if h_1s else 0.0
    drop_2s = max(0.0, (max(h_2s) - cur["top_h"])) if h_2s else 0.0

    # Velocity & acceleration extrema in trailing 2.5 s
    vels_t = [h["vel_t"] for h in win_25 if h.get("has_vel")]
    vels_c = [h["vel_c"] for h in win_25 if h.get("has_vel")]
    accs_t = [h["acc_t"] for h in win_25 if h.get("has_vel")]
    min_vt = float(min(vels_t)) if vels_t else 0.0
    min_vc = float(min(vels_c)) if vels_c else 0.0
    min_at = float(min(accs_t)) if accs_t else 0.0
    max_at = float(max(accs_t)) if accs_t else 0.0

    # Descent duration from peak anchor to first reaching low (<= 0.65 m) or current frame
    low_recs = [h for h in win_35 if h["t"] >= anchor_rec["t"] and (h["top_h"] <= 0.65 or h["p_low"] >= 0.5)]
    if low_recs and anchor_top_h >= 1.15:
        first_low_t = low_recs[0]["t"]
        descent_dur = max(0.05, float(first_low_t - anchor_rec["t"]))
        mean_desc_rate = max(0.0, (anchor_top_h - low_recs[0]["top_h"])) / descent_dur
    elif drop_anchor > 0.25:
        descent_dur = max(0.05, float(t_now - anchor_rec["t"]))
        mean_desc_rate = drop_anchor / descent_dur
    else:
        descent_dur = 0.0
        mean_desc_rate = 0.0

    # Continuous low hold duration up to t_now
    low_start = None
    for h in reversed(history):
        if h["top_h"] <= 0.72 or h["p_low"] >= 0.5:
            low_start = h["t"]
        else:
            break
    low_hold_s = float(t_now - low_start) if low_start is not None else 0.0

    p_low_mean_06 = float(np.mean([h["p_low"] for h in win_06])) if win_06 else float(cur["p_low"])
    aspect_drop = max(0.0, anchor_aspect - float(cur["aspect"]))
    had_upright_before = 1.0 if (anchor_top_h >= 1.25 and anchor_rec["t"] < t_now - 0.15) else 0.0

    vec = np.asarray(
        [
            cur["centroid_h"],
            cur["top_h"],
            cur["bot_h"],
            cur["vspan"],
            cur["horiz"],
            cur["aspect"],
            cur["inclination"],
            cur["p_low"],
            cur["p_upright"],
            cur["p_sit_squat"],
            anchor_top_h,
            drop_anchor,
            drop_1s,
            drop_2s,
            min_vt,
            min_vc,
            min_at,
            max_at,
            mean_desc_rate,
            descent_dur,
            low_hold_s,
            p_low_mean_06,
            aspect_drop,
            had_upright_before,
        ],
        dtype=np.float32,
    )
    return vec


class _TrackTemporalState:
    __slots__ = (
        "calibration",
        "last_t",
        "prev_kin",
        "history",
        "gru_hidden",
        "pos_since",
        "neg_since",
        "active_event_id",
        "event_counter",
    )

    def __init__(self, calibration):
        self.calibration = calibration
        self.last_t = None
        self.prev_kin = None
        self.history = deque()
        self.gru_hidden = None
        self.pos_since = None
        self.neg_since = None
        self.active_event_id = None
        self.event_counter = 0

    def clear_gap(self):
        self.prev_kin = None
        self.history.clear()
        self.gru_hidden = None
        self.pos_since = None
        self.neg_since = None


class HR09ShadowPipeline:
    """Offline/shadow pure-NumPy HR-09 v2 semantic posture + fall-event scorer.

    Strictly read-only sidecar: never emits confirmed alarms (confirmed_enabled=False).
    """

    def __init__(self, posture_manifest_path, temporal_manifest_path=None, max_tracks=32):
        p_path = Path(posture_manifest_path)
        self.posture_manifest = json.loads(p_path.read_text(encoding="utf-8"))
        self.posture_manifest_sha = sha256_file(p_path)
        p_weights = p_path.parent / self.posture_manifest["model"]
        if sha256_file(p_weights) != self.posture_manifest["model_sha256"]:
            raise ValueError("HR-09 posture model SHA mismatch")
        self.posture_model = NumpyDecisionForest(p_weights)
        self.posture_classes = list(self.posture_manifest["class_names"])

        self.temporal_manifest = None
        self.temporal_manifest_sha = None
        self.temporal_kind = None
        self.temporal_model = None
        self.episode_cfg = dict(high=0.55, low=0.20, positive_s=0.25, release_s=0.50, max_gap_s=0.50)

        if temporal_manifest_path is not None:
            t_path = Path(temporal_manifest_path)
            self.temporal_manifest = json.loads(t_path.read_text(encoding="utf-8"))
            self.temporal_manifest_sha = sha256_file(t_path)
            t_weights = t_path.parent / self.temporal_manifest["model"]
            if sha256_file(t_weights) != self.temporal_manifest["model_sha256"]:
                raise ValueError("HR-09 temporal model SHA mismatch")
            self.temporal_kind = self.temporal_manifest["model_format"]
            if self.temporal_kind == "numpy_forest_v2":
                self.temporal_model = NumpyDecisionForest(t_weights)
            elif self.temporal_kind == "numpy_gru_v2":
                self.temporal_model = NumpyTemporalGRU(t_weights)
            else:
                raise ValueError("Unsupported temporal model format: %s" % self.temporal_kind)
            if "episode" in self.temporal_manifest:
                self.episode_cfg.update(self.temporal_manifest["episode"])

        self.max_tracks = int(max_tracks)
        self._tracks = {}

    def reset(self):
        self._tracks.clear()

    def _evict_stale(self, now_t):
        stale = [
            tid for tid, st in self._tracks.items()
            if st.last_t is not None and (now_t - st.last_t > 10.0 or now_t < st.last_t)
        ]
        for tid in stale:
            del self._tracks[tid]
        while len(self._tracks) > self.max_tracks:
            oldest = min(self._tracks.items(), key=lambda kv: kv[1].last_t or -1e18)[0]
            del self._tracks[oldest]

    def step_track(self, track_id, points_lev_xyz_i, timestamp_s, calibration_sha="default", observed=True):
        if not isinstance(timestamp_s, (int, float, np.integer, np.floating)) or isinstance(timestamp_s, bool) or not math.isfinite(float(timestamp_s)):
            return self._unknown(track_id, "invalid_time")
        t = float(timestamp_s)
        self._evict_stale(t)

        key = str(track_id)
        st = self._tracks.get(key)
        if st is None or st.calibration != calibration_sha:
            st = _TrackTemporalState(calibration_sha)
            self._tracks[key] = st

        dt_s = None if st.last_t is None else (t - st.last_t)
        st.last_t = t
        max_gap = float(self.episode_cfg["max_gap_s"])
        if dt_s is not None and (dt_s <= 0.0 or dt_s > max_gap):
            st.clear_gap()
            dt_s = None

        if not observed or points_lev_xyz_i is None:
            st.clear_gap()
            return self._unknown(key, "not_observed", active_event_id=st.active_event_id)

        pts = np.asarray(points_lev_xyz_i, dtype=np.float32)
        if pts.ndim != 2 or pts.shape[0] < 10 or pts.shape[1] < 3 or np.iscomplexobj(pts):
            st.clear_gap()
            return self._unknown(key, "insufficient_points", active_event_id=st.active_event_id)

        fv51 = extract_rf51_numpy(pts)
        p_vec = self.posture_model.predict_proba(fv51.reshape(1, -1))[0]
        p_map = {self.posture_classes[i]: round(float(p_vec[i]), 4) for i in range(len(self.posture_classes))}
        top_idx = int(np.argmax(p_vec))
        sem_label = self.posture_classes[top_idx]
        sem_conf = float(p_vec[top_idx])

        kin = extract_frame_kinematics(pts[:, :3], prev_state=st.prev_kin, dt_s=dt_s)
        if kin is None:
            st.clear_gap()
            return self._unknown(key, "invalid_kinematics", active_event_id=st.active_event_id)

        p_low = float(p_map.get("low_on_floor", p_map.get("fall_low", 0.0)))
        p_up = float(p_map.get("upright", 0.0))
        p_sit = float(p_map.get("sit_squat_bend", 0.0))

        rec = dict(kin, t=t, p_low=p_low, p_upright=p_up, p_sit_squat=p_sit)
        st.prev_kin = kin
        st.history.append(rec)
        while st.history and (t - st.history[0]["t"] > 4.0):
            st.history.popleft()

        fall_prob = None
        new_event = None
        cand_state = "posture_only"

        if self.temporal_model is not None:
            if self.temporal_kind == "numpy_forest_v2":
                tvec = compute_causal_window_features(st.history)
                fall_prob = float(self.temporal_model.predict_proba(tvec.reshape(1, -1))[0, 1])
            else:
                raw_gru = np.asarray(
                    [
                        kin["centroid_h"],
                        kin["top_h"],
                        kin["bot_h"],
                        kin["vspan"],
                        kin["horiz"],
                        kin["aspect"],
                        kin["inclination"],
                        kin["axis_valid"],
                        kin["vel_c"] if kin["has_vel"] else np.nan,
                        kin["vel_t"] if kin["has_vel"] else np.nan,
                        kin["acc_t"] if kin["has_vel"] else np.nan,
                        kin["log_pts"],
                        dt_s if dt_s is not None else np.nan,
                        p_low,
                    ],
                    dtype=np.float64,
                )
                fall_prob, st.gru_hidden = self.temporal_model.step(raw_gru, st.gru_hidden)

            hi = float(self.episode_cfg["high"])
            lo = float(self.episode_cfg["low"])
            pos_s = float(self.episode_cfg["positive_s"])
            rel_s = float(self.episode_cfg["release_s"])

            if fall_prob >= hi:
                if st.pos_since is None:
                    st.pos_since = t
                st.neg_since = None
                if (t - st.pos_since + 1e-9 >= pos_s) and st.active_event_id is None:
                    st.event_counter += 1
                    st.active_event_id = "hr09:%s:%d" % (key, st.event_counter)
                    new_event = {
                        "event_id": st.active_event_id,
                        "kind": "hr09_ml_fall_candidate",
                        "source_stamp_s": t,
                        "fall_probability": round(fall_prob, 4),
                        "physically_verified": False,
                    }
            else:
                st.pos_since = None
                if fall_prob <= lo:
                    if st.neg_since is None:
                        st.neg_since = t
                    if t - st.neg_since + 1e-9 >= rel_s:
                        st.active_event_id = None
                else:
                    st.neg_since = None

            cand_state = (
                "fall_candidate_active"
                if st.active_event_id is not None
                else ("nonfall_candidate" if fall_prob <= lo else "uncertain")
            )

        return {
            "track_id": key,
            "semantic_label": sem_label,
            "semantic_confidence": round(sem_conf, 4),
            "posture_probs": p_map,
            "fall_event_prob": round(fall_prob, 4) if fall_prob is not None else None,
            "fall_candidate_state": cand_state,
            "event_id": st.active_event_id,
            "new_event": new_event,
            "confirmed_enabled": False,
            "semantic_truth": "UNKNOWN",
        }

    def _unknown(self, track_id, reason, active_event_id=None):
        return {
            "track_id": str(track_id),
            "semantic_label": "unknown",
            "semantic_confidence": 0.0,
            "posture_probs": {},
            "fall_event_prob": None,
            "fall_candidate_state": "unknown",
            "reason": reason,
            "event_id": active_event_id,
            "new_event": None,
            "confirmed_enabled": False,
            "semantic_truth": "UNKNOWN",
        }
