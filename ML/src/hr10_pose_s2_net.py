# -*- coding: utf-8 -*-
"""HR-10 Phase 1.2 Route S2: Lightweight 2D Depth-Height-Delta CNN + Causal GRU Pose Estimator.

Feature extraction (local 48x48x7 sensor-centric projection + 18-dim body summary) is pure
Python 3.8 + NumPy 1.17 compatible and strictly position-invariant (no room absolute x/y).
Training uses compact PyTorch CPU (~92K params); inference runs equivalently in PyTorch,
pure Python 3.8 + NumPy 1.17 (Phase 4), or static-shape ONNX.
"""
import math
import numpy as np

from hr10_skel15 import SKEL15_NUM_JOINTS

GRID_H = 48
GRID_W = 48
GRID_CH = 7
SUMMARY_DIM = 18

# Spatial window in sensor-centric body frame:
# lateral s_lat in [-1.15, +1.15] m, world height z in [0.0, 2.25] m
LAT_HALF_M = 1.15
Z_MAX_M = 2.25


def sensor_centric_frame(points_xyz):
    """Compute canonical sensor-centric horizontal frame (cx, cy, u_r, u_lat).

    u_r points radially away from radar origin (0, 0) through body center (cx, cy).
    u_lat is orthogonal to u_r pointing left (+90 deg CCW in world XY).
    """
    pts = np.asarray(points_xyz, dtype=np.float32)
    cx = float(np.median(pts[:, 0]))
    cy = float(np.median(pts[:, 1]))
    r = math.hypot(cx, cy)
    if r < 1e-4:
        u_r = np.array([1.0, 0.0], dtype=np.float32)
    else:
        u_r = np.array([cx / r, cy / r], dtype=np.float32)
    u_lat = np.array([-u_r[1], u_r[0]], dtype=np.float32)
    return cx, cy, u_r, u_lat


def world_to_local_body(pts_xyz, cx, cy, u_r, u_lat):
    """Map world (N, 3) -> sensor-centric local (s_lat, s_depth, z_world)."""
    dx = pts_xyz[:, 0] - cx
    dy = pts_xyz[:, 1] - cy
    s_lat = dx * u_lat[0] + dy * u_lat[1]
    s_depth = dx * u_r[0] + dy * u_r[1]
    z = pts_xyz[:, 2]
    return np.stack((s_lat, s_depth, z), axis=-1).astype(np.float32)


def local_body_to_world(local_pts, cx, cy, u_r, u_lat):
    """Inverse map sensor-centric local (..., 3) -> world (x, y, z)."""
    s_lat = local_pts[..., 0]
    s_depth = local_pts[..., 1]
    z = local_pts[..., 2]
    x = cx + s_depth * u_r[0] + s_lat * u_lat[0]
    y = cy + s_depth * u_r[1] + s_lat * u_lat[1]
    return np.stack((x, y, z), axis=-1).astype(np.float64)


def _fast_quantiles(arr_1d, fracs):
    """Exact linear-interpolation quantiles matching np.percentile (1 sort instead of N dispatch calls)."""
    s = np.sort(arr_1d)
    n = len(s)
    if n == 1:
        v = float(s[0])
        return [v for _ in fracs]
    nm1 = float(n - 1)
    out = []
    for f in fracs:
        pos = f * nm1
        lo = int(pos)
        hi = lo + 1 if lo + 1 < n else lo
        w = pos - lo
        out.append(float(s[lo]) + w * (float(s[hi]) - float(s[lo])))
    return out


def extract_s2_frame_features(
    points_xyz,
    *,
    prev_map5=None,
    prev_stats=None,
    height_hint_m=1.70,
    include_deltas=True,
):
    """Build causal 48x48x7 local feature map & 18-dim position-invariant summary.

    Channels of `feat_map (7, 48, 48)`:
      0: occupancy density (clipped count / 3.0)
      1: min relative depth s_depth (clipped [-1, 1])
      2: mean relative depth s_depth (clipped [-1, 1])
      3: normalized height z / Z_MAX_M where occupied
      4: normalized lateral offset s_lat / LAT_HALF_M where occupied
      5: causal inter-frame height-map delta (ch3_t - ch3_{t-1})
      6: causal inter-frame min-depth delta  (ch1_t - ch1_{t-1})
    """
    pts = np.asarray(points_xyz, dtype=np.float32)
    if pts.ndim != 2 or pts.shape[1] < 3 or len(pts) < 3:
        zero_map = np.zeros((GRID_CH, GRID_H, GRID_W), dtype=np.float32)
        zero_sum = np.zeros(SUMMARY_DIM, dtype=np.float32)
        return zero_map, zero_sum, None, None, (0.0, 0.0, np.array([1.0, 0.0], np.float32), np.array([0.0, 1.0], np.float32))

    xyz = pts[:, :3]
    if not np.isfinite(xyz).all():
        xyz = xyz[np.isfinite(xyz).all(axis=1)]
        if len(xyz) < 3:
            zero_map = np.zeros((GRID_CH, GRID_H, GRID_W), dtype=np.float32)
            zero_sum = np.zeros(SUMMARY_DIM, dtype=np.float32)
            return zero_map, zero_sum, None, None, (0.0, 0.0, np.array([1.0, 0.0], np.float32), np.array([0.0, 1.0], np.float32))

    cx, cy, u_r, u_lat = sensor_centric_frame(xyz)
    dx = xyz[:, 0] - np.float32(cx)
    dy = xyz[:, 1] - np.float32(cy)
    s_lat = dx * u_lat[0] + dy * u_lat[1]
    s_dep = dx * u_r[0] + dy * u_r[1]
    z = xyz[:, 2]

    # Project onto 48x48 (row=0 -> top Z_MAX_M, row=47 -> floor 0.0; col=0 -> -LAT_HALF_M, col=47 -> +LAT_HALF_M)
    col = np.floor((s_lat + np.float32(LAT_HALF_M)) * np.float32(GRID_W / (2.0 * LAT_HALF_M))).astype(np.int32)
    row = np.floor((np.float32(1.0) - z * np.float32(1.0 / Z_MAX_M)) * np.float32(GRID_H)).astype(np.int32)
    valid = (col >= 0) & (col < GRID_W) & (row >= 0) & (row < GRID_H)

    map5 = np.zeros((5, GRID_H, GRID_W), dtype=np.float32)
    if np.any(valid):
        flat = row[valid] * GRID_W + col[valid]
        n_cells = GRID_H * GRID_W

        cnt = np.bincount(flat, minlength=n_cells).astype(np.float32)
        occ_mask = cnt > 0.0
        dep_cl = np.clip(s_dep[valid], np.float32(-1.0), np.float32(1.0))
        z_cl = np.clip(z[valid] * np.float32(1.0 / Z_MAX_M), np.float32(0.0), np.float32(1.0))
        lat_cl = np.clip(s_lat[valid] * np.float32(1.0 / LAT_HALF_M), np.float32(-1.0), np.float32(1.0))

        sum_dep = np.bincount(flat, weights=dep_cl, minlength=n_cells).astype(np.float32)
        sum_z = np.bincount(flat, weights=z_cl, minlength=n_cells).astype(np.float32)
        sum_lat = np.bincount(flat, weights=lat_cl, minlength=n_cells).astype(np.float32)

        min_dep = np.full(n_cells, np.float32(2.0), dtype=np.float32)
        np.minimum.at(min_dep, flat, dep_cl)
        min_dep = np.where(occ_mask, min_dep, np.float32(0.0))

        inv_cnt = np.where(occ_mask, np.float32(1.0) / np.maximum(cnt, np.float32(1.0)), np.float32(0.0))
        map5[0] = np.clip(cnt * np.float32(1.0 / 3.0), np.float32(0.0), np.float32(1.0)).reshape(GRID_H, GRID_W)
        map5[1] = min_dep.reshape(GRID_H, GRID_W)
        map5[2] = (sum_dep * inv_cnt).reshape(GRID_H, GRID_W)
        map5[3] = (sum_z * inv_cnt).reshape(GRID_H, GRID_W)
        map5[4] = (sum_lat * inv_cnt).reshape(GRID_H, GRID_W)

    feat_map = np.empty((GRID_CH, GRID_H, GRID_W), dtype=np.float32)
    feat_map[:5] = map5
    if include_deltas and prev_map5 is not None:
        feat_map[5] = np.clip(map5[3] - prev_map5[3], np.float32(-1.0), np.float32(1.0))
        feat_map[6] = np.clip(map5[1] - prev_map5[1], np.float32(-1.0), np.float32(1.0))
    else:
        feat_map[5:] = np.float32(0.0)

    # Compact 18-dim position-invariant body geometry + inter-frame body change summary
    z_q0, z_q1, z_q2, z_q3, z_q4 = _fast_quantiles(z, (0.05, 0.25, 0.50, 0.75, 0.95))
    l05, l95 = _fast_quantiles(s_lat, (0.05, 0.95))
    d05, d95 = _fast_quantiles(s_dep, (0.05, 0.95))
    lat_span = l95 - l05
    dep_span = d95 - d05
    z_span = z_q4 - z_q0
    aspect = z_span / max(max(lat_span, dep_span), 0.18)

    upper = z >= z_q2
    lower = ~upper
    if np.any(upper) and np.any(lower):
        lean_dep = float(np.mean(s_dep[upper])) - float(np.mean(s_dep[lower]))
        lean_lat = float(np.mean(s_lat[upper])) - float(np.mean(s_lat[lower]))
    else:
        lean_dep = 0.0
        lean_lat = 0.0

    # Local PCA eigenvalues & verticality (direct 3x3 covariance without stack copy)
    n_pts = len(z)
    cl = s_lat - np.float32(np.mean(s_lat))
    cd = s_dep - np.float32(np.mean(s_dep))
    cz = z - np.float32(np.mean(z))
    inv_nm1 = 1.0 / max(1, n_pts - 1)
    c00 = float(np.dot(cl, cl)) * inv_nm1
    c01 = float(np.dot(cl, cd)) * inv_nm1
    c02 = float(np.dot(cl, cz)) * inv_nm1
    c11 = float(np.dot(cd, cd)) * inv_nm1
    c12 = float(np.dot(cd, cz)) * inv_nm1
    c22 = float(np.dot(cz, cz)) * inv_nm1
    cov = np.array([[c00, c01, c02], [c01, c11, c12], [c02, c12, c22]], dtype=np.float64)
    eigvals, eigvecs = np.linalg.eigh(cov)
    ev1 = max(float(eigvals[1]), 1e-8)
    ev2 = max(float(eigvals[2]), 1e-8)
    pca_vert = abs(float(eigvecs[2, 2]))
    pca_lin = (ev2 - ev1) / max(ev2, 1e-6)

    cur_stats = np.array([z_q4, z_q2, cx, cy, lean_dep], dtype=np.float32)

    if include_deltas and prev_stats is not None:
        dz95 = max(-1.0, min(1.0, z_q4 - float(prev_stats[0])))
        dz50 = max(-1.0, min(1.0, z_q2 - float(prev_stats[1])))
        dx_m = cx - float(prev_stats[2])
        dy_m = cy - float(prev_stats[3])
        dr_step = max(-0.6, min(0.6, dx_m * float(u_r[0]) + dy_m * float(u_r[1])))
        dlat_step = max(-0.6, min(0.6, dx_m * float(u_lat[0]) + dy_m * float(u_lat[1])))
    else:
        dz95 = dz50 = dr_step = dlat_step = 0.0

    summary = np.array([
        z_q0 / 2.2,
        z_q1 / 2.2,
        z_q2 / 2.2,
        z_q3 / 2.2,
        z_q4 / 2.2,
        max(0.0, min(1.5, lat_span * 0.5)),
        max(0.0, min(1.5, dep_span * 0.5)),
        max(0.0, min(2.0, aspect * 0.25)),
        max(-1.0, min(1.0, lean_dep)),
        max(-1.0, min(1.0, lean_lat)),
        pca_vert,
        pca_lin,
        math.log1p(float(n_pts)) / 7.0,
        float(height_hint_m) * 0.5,
        dz95,
        dz50,
        dr_step,
        dlat_step,
    ], dtype=np.float32)

    return feat_map, summary, map5, cur_stats, (cx, cy, u_r, u_lat)


def build_torch_s2_model():
    """Lazily define PyTorch S2 model class (so pure-NumPy runtime never imports torch)."""
    import torch
    from torch import nn

    class DepthwiseSeparableBlock(nn.Module):
        def __init__(self, in_ch, out_ch, stride=2):
            super().__init__()
            self.dw = nn.Conv2d(in_ch, in_ch, kernel_size=3, stride=stride, padding=1, groups=in_ch, bias=False)
            self.bn1 = nn.BatchNorm2d(in_ch)
            self.pw = nn.Conv2d(in_ch, out_ch, kernel_size=1, stride=1, padding=0, bias=False)
            self.bn2 = nn.BatchNorm2d(out_ch)
            self.relu = nn.ReLU(inplace=True)

        def forward(self, x):
            x = self.relu(self.bn1(self.dw(x)))
            x = self.relu(self.bn2(self.pw(x)))
            return x

    class LiteSkeletonNetS2(nn.Module):
        """Lightweight 2D Depthwise-Separable CNN + Causal GRU (~92K params, RKNN-friendly).

        Input per frame:
          - feat_map: (B, T, 7, 48, 48)
          - summary : (B, T, 18)
        Output per frame:
          - local_joints: (B, T, 15, 3)  in sensor-centric (s_lat, s_depth, z_world)
          - vis_logits  : (B, T, 15)     per-joint visibility logits
          - h_next      : (1, B, 96)     causal GRU hidden state
        """

        def __init__(self, in_ch=GRID_CH, summary_dim=SUMMARY_DIM, hidden_dim=96):
            super().__init__()
            self.in_ch = in_ch
            self.summary_dim = summary_dim
            self.hidden_dim = hidden_dim

            self.stem_conv = nn.Conv2d(in_ch, 24, kernel_size=3, stride=2, padding=1, bias=False)
            self.stem_bn = nn.BatchNorm2d(24)
            self.relu = nn.ReLU(inplace=True)

            self.ds1 = DepthwiseSeparableBlock(24, 48, stride=2)   # 24 -> 12
            self.ds2 = DepthwiseSeparableBlock(48, 64, stride=2)   # 12 -> 6
            self.ds3 = DepthwiseSeparableBlock(64, 96, stride=2)   # 6 -> 3

            # Spatial layout-preserving 1x1 projection: (96, 3, 3) -> (16, 3, 3) -> 144
            self.spatial_conv = nn.Conv2d(96, 16, kernel_size=1, stride=1, padding=0, bias=False)
            self.spatial_bn = nn.BatchNorm2d(16)

            self.fuse_fc = nn.Linear(16 * 3 * 3 + summary_dim, hidden_dim)
            self.gru = nn.GRU(hidden_dim, hidden_dim, num_layers=1, batch_first=True)
            self.joint_head = nn.Linear(hidden_dim, SKEL15_NUM_JOINTS * 3)
            self.vis_head = nn.Linear(hidden_dim, SKEL15_NUM_JOINTS)

        def encode_frame(self, x_map, x_sum):
            # x_map: (N, 7, 48, 48), x_sum: (N, 18)
            h = self.relu(self.stem_bn(self.stem_conv(x_map)))
            h = self.ds1(h)
            h = self.ds2(h)
            h = self.ds3(h)
            h = self.relu(self.spatial_bn(self.spatial_conv(h)))
            flat = h.reshape(h.shape[0], -1)
            emb = self.relu(self.fuse_fc(torch.cat((flat, x_sum), dim=-1)))
            return emb

        def forward(self, x_map_seq, x_sum_seq, h0=None):
            # x_map_seq: (B, T, 7, 48, 48), x_sum_seq: (B, T, 18)
            B, T = x_map_seq.shape[0], x_map_seq.shape[1]
            emb = self.encode_frame(
                x_map_seq.reshape(B * T, self.in_ch, GRID_H, GRID_W),
                x_sum_seq.reshape(B * T, self.summary_dim),
            ).reshape(B, T, self.hidden_dim)
            gru_out, h_n = self.gru(emb, h0)
            joints = self.joint_head(gru_out).reshape(B, T, SKEL15_NUM_JOINTS, 3)
            vis_logits = self.vis_head(gru_out)
            return joints, vis_logits, h_n

        def forward_step(self, x_map, x_sum, h_prev):
            """Static-shape single-frame causal inference (for ONNX & RKNN export)."""
            # x_map: (1, 7, 48, 48), x_sum: (1, 18), h_prev: (1, 96)
            emb = self.encode_frame(x_map, x_sum).unsqueeze(1)  # (1, 1, 96)
            gru_out, h_n = self.gru(emb, h_prev.unsqueeze(0))   # h_n: (1, 1, 96)
            out_feat = gru_out.squeeze(1)                       # (1, 96)
            joints = self.joint_head(out_feat).reshape(1, SKEL15_NUM_JOINTS, 3)
            vis_prob = torch.sigmoid(self.vis_head(out_feat))
            return joints, vis_prob, h_n.squeeze(0)

    return LiteSkeletonNetS2
