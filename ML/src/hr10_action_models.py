# -*- coding: utf-8 -*-
"""HR-10 Phase 2: Position-Invariant Skeleton Sequence Features & Lite-STGCN / GRU / MLP Models.

Feature extraction is pure Python 3.8.10 + NumPy 1.17.4 compatible and strictly excludes
all room-absolute (x, y) coordinates. Models are compact (~20-30K params) and designed
for exact pure-NumPy Python 3.8 and static-shape RKNN-friendly ONNX export.
"""
import math
import numpy as np

from hr10_skel15 import (
    SKEL15_NUM_JOINTS,
    build_normalized_adjacency,
    compute_pose_kinematics,
)

NODE_FEAT_DIM = 11
GLOB_FEAT_DIM = 24
ACTION_WINDOW_T = 16


def _body_yaw_from_joints(joints, prev_yaw=None):
    """Estimate body-local horizontal heading from shoulders/hips (position-invariant)."""
    j = np.asarray(joints, dtype=np.float64)
    sh = j[3, :2] - j[6, :2]  # r_shoulder -> l_shoulder
    hp = j[9, :2] - j[12, :2] # r_hip -> l_hip
    lat = 0.65 * sh + 0.35 * hp
    n = float(np.hypot(lat[0], lat[1]))
    if n < 0.08:
        return float(prev_yaw) if prev_yaw is not None else 0.0
    # Forward = cross(left, +Z) = (lat_y, -lat_x)
    yaw = math.atan2(float(-lat[0]), float(lat[1]))
    if prev_yaw is not None:
        # Unwrap smoothly
        diff = (yaw - prev_yaw + math.pi) % (2.0 * math.pi) - math.pi
        if abs(diff) > 0.65 * math.pi:
            yaw = (yaw + math.pi + math.pi) % (2.0 * math.pi) - math.pi
    return yaw


def extract_skeleton_sequence_features(joints_seq, vis_seq, valid_mask=None, heights=None, fps=9.6):
    """Convert causal (T, 15, 3) world skeletons into position- and heading-invariant tensors.

    Returns
    -------
    node_seq : (T, 15, 11) float32  per-joint features for Lite-STGCN
    glob_seq : (T, 24)     float32  global biomechanical features
    """
    J = np.asarray(joints_seq, dtype=np.float64)
    V = np.asarray(vis_seq, dtype=np.float64)
    T = J.shape[0]
    if valid_mask is None:
        vm = np.ones(T, dtype=np.bool_)
    else:
        vm = np.asarray(valid_mask, dtype=np.bool_)

    dt = 1.0 / float(fps)
    node_seq = np.zeros((T, SKEL15_NUM_JOINTS, NODE_FEAT_DIM), dtype=np.float32)
    glob_seq = np.zeros((T, GLOB_FEAT_DIM), dtype=np.float32)

    prev_j = None
    prev_vel = None
    prev_yaw = None
    prev_kin = None

    for t in range(T):
        if not vm[t] or not np.isfinite(J[t]).all():
            prev_j = None
            prev_vel = None
            prev_kin = None
            continue

        jt = J[t]
        vt = np.clip(V[t], 0.0, 1.0)
        if heights is not None:
            h_norm = float(np.clip(heights[t], 1.35, 2.10))
        else:
            # Derive scale from bone sum (pelvis->chest + chest->head + thigh + shin)
            b_sp = float(np.linalg.norm(jt[1] - jt[0]))
            b_hd = float(np.linalg.norm(jt[2] - jt[1]))
            b_th = 0.5 * (float(np.linalg.norm(jt[10] - jt[9])) + float(np.linalg.norm(jt[13] - jt[12])))
            b_sh = 0.5 * (float(np.linalg.norm(jt[11] - jt[10])) + float(np.linalg.norm(jt[14] - jt[13])))
            h_norm = float(np.clip((b_sp + b_hd + b_th + b_sh) / 0.884, 1.40, 2.05))

        yaw = _body_yaw_from_joints(jt, prev_yaw=prev_yaw)
        cy, sy = math.cos(-yaw), math.sin(-yaw)

        # Rotate pelvis-centered coordinates into heading-invariant body frame (ZERO room x/y!)
        rel = jt - jt[0:1, :]
        bx = (cy * rel[:, 0] - sy * rel[:, 1]) / h_norm
        by = (sy * rel[:, 0] + cy * rel[:, 1]) / h_norm
        bz = rel[:, 2] / h_norm
        z_abs_norm = jt[:, 2] / h_norm

        if prev_j is not None:
            vel_w = (jt - prev_j) / dt
            # Rotation-invariant vector-norm velocity clip (never axis-clip in world XY!)
            v_norms = np.linalg.norm(vel_w, axis=1)
            scale_v = np.where(v_norms > 4.5, 4.5 / np.maximum(v_norms, 1e-6), 1.0)
            vel_w = vel_w * scale_v[:, None]
            vbx = (cy * vel_w[:, 0] - sy * vel_w[:, 1]) / 2.0
            vby = (sy * vel_w[:, 0] + cy * vel_w[:, 1]) / 2.0
            vbz = vel_w[:, 2] / 2.0
            vspd = np.linalg.norm(vel_w, axis=1) / 2.0
            if prev_vel is not None:
                acc_z = np.clip((vel_w[:, 2] - prev_vel[:, 2]) / dt, -18.0, 18.0) / 8.0
            else:
                acc_z = np.zeros(SKEL15_NUM_JOINTS, dtype=np.float64)
            prev_vel = vel_w
        else:
            vbx = np.zeros(SKEL15_NUM_JOINTS, dtype=np.float64)
            vby = np.zeros(SKEL15_NUM_JOINTS, dtype=np.float64)
            vbz = np.zeros(SKEL15_NUM_JOINTS, dtype=np.float64)
            vspd = np.zeros(SKEL15_NUM_JOINTS, dtype=np.float64)
            acc_z = np.zeros(SKEL15_NUM_JOINTS, dtype=np.float64)
            prev_vel = None

        node_seq[t, :, 0] = bx
        node_seq[t, :, 1] = by
        node_seq[t, :, 2] = bz
        node_seq[t, :, 3] = z_abs_norm
        node_seq[t, :, 4] = vbx
        node_seq[t, :, 5] = vby
        node_seq[t, :, 6] = vbz
        node_seq[t, :, 7] = acc_z
        node_seq[t, :, 8] = vspd
        node_seq[t, :, 9] = vt
        node_seq[t, :, 10] = (jt[:, 2] - jt[0, 2]) / h_norm

        kin = compute_pose_kinematics(jt)
        if prev_kin is not None:
            v_head_z = float(np.clip((kin["head_z_m"] - prev_kin["head_z_m"]) / dt, -4.5, 4.5)) / 2.0
            v_pel_z = float(np.clip((kin["pelvis_z_m"] - prev_kin["pelvis_z_m"]) / dt, -4.5, 4.5)) / 2.0
            d_tilt = float(np.clip(math.radians(kin["torso_tilt_deg"] - prev_kin["torso_tilt_deg"]) / dt, -5.0, 5.0)) / 3.0
        else:
            v_head_z = v_pel_z = d_tilt = 0.0

        glob_seq[t] = np.array([
            math.radians(kin["torso_tilt_deg"]) / math.pi,
            math.radians(kin["l_hip_flex_deg"]) / math.pi,
            math.radians(kin["r_hip_flex_deg"]) / math.pi,
            math.radians(kin["l_knee_flex_deg"]) / math.pi,
            math.radians(kin["r_knee_flex_deg"]) / math.pi,
            math.radians(kin["l_elbow_flex_deg"]) / math.pi,
            math.radians(kin["r_elbow_flex_deg"]) / math.pi,
            kin["head_z_m"] / h_norm,
            kin["chest_z_m"] / h_norm,
            kin["pelvis_z_m"] / h_norm,
            kin["knee_z_m"] / h_norm,
            kin["ankle_z_m"] / h_norm,
            kin["wrist_z_m"] / h_norm,
            kin["head_pelvis_dz_m"] / h_norm,
            kin["chest_pelvis_dz_m"] / h_norm,
            kin["xy_span_m"] / h_norm,
            kin["z_span_m"] / h_norm,
            min(kin["aspect_z_xy"], 4.0) / 4.0,
            float(np.mean(vt)),
            float(np.mean(vt[:3])),
            float(np.mean(vt[9:])),
            v_head_z,
            v_pel_z,
            d_tilt,
        ], dtype=np.float32)

        prev_j = jt.copy()
        prev_yaw = yaw
        prev_kin = kin

    return node_seq, glob_seq


def build_causal_windows(node_seq, glob_seq, valid_mask, win_t=ACTION_WINDOW_T):
    """Build causal sliding windows ending at each valid frame t: [t-W+1 .. t] (zero future)."""
    T = node_seq.shape[0]
    W = int(win_t)
    w_node = np.zeros((T, W, SKEL15_NUM_JOINTS, NODE_FEAT_DIM), dtype=np.float32)
    w_glob = np.zeros((T, W, GLOB_FEAT_DIM), dtype=np.float32)

    seg_start = 0
    for t in range(T):
        if not valid_mask[t]:
            seg_start = t + 1
            continue
        s = max(seg_start, t - W + 1)
        seg_n = node_seq[s : t + 1]
        seg_g = glob_seq[s : t + 1]
        k = len(seg_n)
        if k < W:
            # Left-pad with first valid frame in current contiguous segment (strictly causal)
            w_node[t, : W - k] = seg_n[0:1]
            w_glob[t, : W - k] = seg_g[0:1]
            w_node[t, W - k :] = seg_n
            w_glob[t, W - k :] = seg_g
        else:
            w_node[t] = seg_n
            w_glob[t] = seg_g
    return w_node, w_glob


def build_torch_action_models():
    """Lazily construct PyTorch Lite-STGCN, SkeletonGRU, and SkeletonMLP classes."""
    import torch
    from torch import nn

    A_HAT_NP = build_normalized_adjacency()  # (15, 15)

    class LiteSTGCNBlock(nn.Module):
        """Spatial Graph Conv (fixed A_hat + 1x1 conv) + Causal Temporal Conv (k=3, left-pad 2)."""

        def __init__(self, in_ch, out_ch):
            super().__init__()
            self.register_buffer("a_hat", torch.from_numpy(A_HAT_NP))  # (15, 15)
            self.spatial_conv = nn.Conv2d(in_ch, out_ch, kernel_size=1, bias=False)
            self.bn1 = nn.BatchNorm2d(out_ch)
            # Causal temporal conv along T axis (padding handled explicitly via left-pad)
            self.temp_conv = nn.Conv2d(out_ch, out_ch, kernel_size=(3, 1), stride=1, padding=0, bias=False)
            self.bn2 = nn.BatchNorm2d(out_ch)
            self.res_conv = nn.Conv2d(in_ch, out_ch, kernel_size=1, bias=False) if in_ch != out_ch else None
            self.res_bn = nn.BatchNorm2d(out_ch) if in_ch != out_ch else None
            self.relu = nn.ReLU(inplace=True)

        def forward(self, x):
            # x: (B, C, T, V=15)
            res = self.res_bn(self.res_conv(x)) if self.res_conv is not None else x
            # Spatial graph propagation: (B, C, T, 15) @ (15, 15)
            xg = torch.matmul(x, self.a_hat)
            h = self.relu(self.bn1(self.spatial_conv(xg)))
            # Strictly causal left-pad along T (2 zero steps before t=0)
            h_pad = nn.functional.pad(h, (0, 0, 2, 0))
            h = self.bn2(self.temp_conv(h_pad))
            return self.relu(h + res)

    class LiteSTGCNActionNet(nn.Module):
        """Compact RKNN-friendly Spatial-Temporal GCN (~28K params) for SKEL15 action classification."""

        def __init__(self, num_classes=9, node_dim=NODE_FEAT_DIM, glob_dim=GLOB_FEAT_DIM):
            super().__init__()
            self.num_classes = num_classes
            self.b1 = LiteSTGCNBlock(node_dim, 32)
            self.b2 = LiteSTGCNBlock(32, 48)
            self.glob_conv = nn.Conv1d(glob_dim, 32, kernel_size=3, padding=0, bias=False)
            self.glob_bn = nn.BatchNorm1d(32)
            self.relu = nn.ReLU(inplace=True)
            # Feature concat: graph temporal mean (48) + graph last step (48) + glob mean (32) + glob last (32) = 160
            self.head_fc1 = nn.Linear(160, 64)
            self.drop = nn.Dropout(0.15)
            self.head_fc2 = nn.Linear(64, num_classes)

        def forward(self, x_node_win, x_glob_win):
            # x_node_win: (B, T, 15, 11), x_glob_win: (B, T, 24)
            x = x_node_win.permute(0, 3, 1, 2).contiguous()  # (B, 11, T, 15)
            h = self.b2(self.b1(x))                          # (B, 48, T, 15)
            h_v = h.mean(dim=-1)                             # (B, 48, T)
            g_mean = h_v.mean(dim=-1)                        # (B, 48)
            g_last = h_v[:, :, -1]                           # (B, 48)

            xg = x_glob_win.permute(0, 2, 1).contiguous()    # (B, 24, T)
            xg_pad = nn.functional.pad(xg, (2, 0))           # causal pad
            hg = self.relu(self.glob_bn(self.glob_conv(xg_pad)))  # (B, 32, T)
            k_mean = hg.mean(dim=-1)                         # (B, 32)
            k_last = hg[:, :, -1]                            # (B, 32)

            feat = torch.cat((g_mean, g_last, k_mean, k_last), dim=-1)  # (B, 160)
            z = self.relu(self.head_fc1(feat))
            return self.head_fc2(self.drop(z))

        def extract_embedding(self, x_node_win, x_glob_win):
            x = x_node_win.permute(0, 3, 1, 2).contiguous()
            h = self.b2(self.b1(x)).mean(dim=-1)
            xg = nn.functional.pad(x_glob_win.permute(0, 2, 1).contiguous(), (2, 0))
            hg = self.relu(self.glob_bn(self.glob_conv(xg)))
            feat = torch.cat((h.mean(dim=-1), h[:, :, -1], hg.mean(dim=-1), hg[:, :, -1]), dim=-1)
            return self.relu(self.head_fc1(feat))

    class SkeletonGRUActionNet(nn.Module):
        """Lightweight Skeleton GRU baseline (~24K params)."""

        def __init__(self, num_classes=9, node_dim=NODE_FEAT_DIM, glob_dim=GLOB_FEAT_DIM, hidden=48):
            super().__init__()
            # Compact frame vector: 15*4 (bx,by,bz,z_abs) + 24 glob = 84
            self.in_proj = nn.Linear(SKEL15_NUM_JOINTS * 4 + glob_dim, hidden)
            self.relu = nn.ReLU(inplace=True)
            self.gru = nn.GRU(hidden, hidden, num_layers=1, batch_first=True)
            self.head = nn.Linear(hidden, num_classes)

        def forward(self, x_node_win, x_glob_win):
            B, T = x_node_win.shape[0], x_node_win.shape[1]
            j4 = x_node_win[:, :, :, :4].reshape(B, T, -1)
            x = self.relu(self.in_proj(torch.cat((j4, x_glob_win), dim=-1)))
            out, _ = self.gru(x)
            return self.head(out[:, -1])

    class SkeletonMLPActionNet(nn.Module):
        """Compact Skeleton MLP baseline operating on current-frame + window stats (~18K params)."""

        def __init__(self, num_classes=9, glob_dim=GLOB_FEAT_DIM):
            super().__init__()
            in_dim = SKEL15_NUM_JOINTS * 4 + glob_dim * 3
            self.net = nn.Sequential(
                nn.Linear(in_dim, 64),
                nn.ReLU(inplace=True),
                nn.Dropout(0.15),
                nn.Linear(64, 48),
                nn.ReLU(inplace=True),
                nn.Linear(48, num_classes),
            )

        def forward(self, x_node_win, x_glob_win):
            B = x_node_win.shape[0]
            j_last = x_node_win[:, -1, :, :4].reshape(B, -1)
            g_last = x_glob_win[:, -1]
            g_mean = x_glob_win.mean(dim=1)
            g_delta = x_glob_win[:, -1] - x_glob_win[:, 0]
            return self.net(torch.cat((j_last, g_last, g_mean, g_delta), dim=-1))

    return LiteSTGCNActionNet, SkeletonGRUActionNet, SkeletonMLPActionNet
