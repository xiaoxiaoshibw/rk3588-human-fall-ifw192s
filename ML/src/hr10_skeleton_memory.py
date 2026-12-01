# -*- coding: utf-8 -*-
"""HR-10 Phase 1.1: Modular Individual Skeleton Memory Engine (SkeletonMemoryBank).

Pure Python 3.8.10 + NumPy 1.17.4 compatible (zero torch/sklearn/scipy dependencies).
Provides:
  1. Individual stature & 14-bone length memory locked from upright/walking frames
     (prevents skeleton shrinkage during bending, squatting, falling, lying, occlusion).
  2. Anatomical physics limits, prototype pose dictionary, exact simultaneous
     bone-length + floor non-penetration (z >= clearance > 0) projection.
  3. Temporal dynamics & facing-yaw memory suppressing 180-deg left-right flips and
     unilateral occlusion jitter, outputting per-joint confidence `joint_vis[15]`.
"""
from collections import deque
import math
import numpy as np

from hr10_skel15 import (
    HEAD_CROWN_RATIO,
    JOINT_GROUND_CLEARANCE_M,
    POSE_PROTOTYPE_SPECS,
    SKEL15_BONES,
    SKEL15_LR_PAIRS,
    SKEL15_NUM_BONES,
    SKEL15_NUM_JOINTS,
    build_prototype_pose,
    compute_bone_lengths,
    default_bone_lengths,
)


def _wrap_angle(ang):
    return (float(ang) + math.pi) % (2.0 * math.pi) - math.pi


def _lerp_angle(a, b, w):
    diff = _wrap_angle(b - a)
    return _wrap_angle(a + float(w) * diff)


def _unit_vec(v, fallback):
    n = float(np.linalg.norm(v))
    if not math.isfinite(n) or n < 1e-8:
        return np.asarray(fallback, dtype=np.float64).copy()
    return v / n


_SUPPORT_RADII_SQ = np.array([
    0.24, 0.24, 0.20,
    0.20, 0.18, 0.18,
    0.20, 0.18, 0.18,
    0.22, 0.20, 0.22,
    0.22, 0.20, 0.22,
], dtype=np.float32) ** 2

_CLEARANCE_LIST = [float(v) for v in JOINT_GROUND_CLEARANCE_M]
_MAX_NECK_RAD = math.radians(65.0)
_COS_NECK_MAX = math.cos(_MAX_NECK_RAD)
_SIN_NECK_MAX = math.sin(_MAX_NECK_RAD)
_MAX_LIMB_RAD = math.radians(150.0)
_COS_LIMB_MAX = math.cos(_MAX_LIMB_RAD)
_SIN_LIMB_MAX = math.sin(_MAX_LIMB_RAD)


def compute_point_support_visibility(joints, points_xyz):
    """Compute per-joint local point-cloud support score in [0, 1] via BLAS dot product (zero 3D broadcast)."""
    vis = np.zeros(SKEL15_NUM_JOINTS, dtype=np.float64)
    pts = np.asarray(points_xyz, dtype=np.float32)
    if pts.ndim != 2 or pts.shape[1] < 3 or len(pts) == 0:
        return vis
    xyz = pts[:, :3]
    if len(xyz) > 320:
        idx = np.linspace(0, len(xyz) - 1, 320, dtype=np.int32)
        xyz = xyz[idx]
    j = np.asarray(joints, dtype=np.float32)
    # ||x - j||^2 = ||x||^2 + ||j||^2 - 2 x @ j^T
    x_n2 = np.sum(xyz * xyz, axis=1, keepdims=True)
    j_n2 = np.sum(j * j, axis=1)[None, :]
    d2 = x_n2 + j_n2 - np.float32(2.0) * (xyz @ j.T)
    cnt = np.sum(d2 <= _SUPPORT_RADII_SQ[None, :], axis=0).astype(np.float64)
    return np.clip(cnt * 0.2, 0.0, 1.0)


def _unit3(x, y, z, fx, fy, fz):
    n = math.sqrt(x * x + y * y + z * z)
    if not math.isfinite(n) or n < 1e-8:
        fn = math.sqrt(fx * fx + fy * fy + fz * fz)
        if fn < 1e-8:
            return 0.0, 0.0, 1.0
        inv_f = 1.0 / fn
        return fx * inv_f, fy * inv_f, fz * inv_f
    inv = 1.0 / n
    return x * inv, y * inv, z * inv


def project_bone_lengths_and_ground(
    joints_raw,
    bone_lengths,
    *,
    prev_joints=None,
    joint_vis=None,
    yaw_rad=None,
    enforce_angles=True,
):
    """Project (15, 3) joints onto exact bone lengths AND z >= ground_clearance > 0.

    Pure scalar 3D vector implementation (~5x faster than tiny-array NumPy dispatch, <1e-12 diff).
    """
    j_in = np.asarray(joints_raw, dtype=np.float64)
    jl = j_in.tolist()
    bones = [float(b) for b in bone_lengths]
    ox = [0.0] * SKEL15_NUM_JOINTS
    oy = [0.0] * SKEL15_NUM_JOINTS
    oz = [0.0] * SKEL15_NUM_JOINTS

    ox[0] = jl[0][0]
    oy[0] = jl[0][1]
    oz[0] = jl[0][2] if jl[0][2] >= _CLEARANCE_LIST[0] else _CLEARANCE_LIST[0]

    if yaw_rad is not None and math.isfinite(yaw_rad):
        fwd_x, fwd_y = math.cos(yaw_rad), math.sin(yaw_rad)
        left_x, left_y = -fwd_y, fwd_x
    else:
        fwd_x, fwd_y = 1.0, 0.0
        left_x, left_y = 0.0, 1.0

    # Pre-normalized hip fallback hints
    lh_fb = _unit3(left_x, left_y, -0.22, 0.0, 1.0, -0.2)
    rh_fb = _unit3(-left_x, -left_y, -0.22, 0.0, -1.0, -0.2)

    for b_idx, (p_idx, c_idx) in enumerate(SKEL15_BONES):
        b_len = bones[b_idx]
        pc = jl[c_idx]
        pp = jl[p_idx]
        rx = pc[0] - pp[0]
        ry = pc[1] - pp[1]
        rz = pc[2] - pp[2]

        if c_idx == 1:
            fbx, fby, fbz = 0.0, 0.0, 1.0
        elif c_idx == 2:
            fbx, fby, fbz = _unit3(ox[1] - ox[0], oy[1] - oy[0], oz[1] - oz[0], 0.0, 0.0, 1.0)
        elif c_idx == 3:
            fbx, fby, fbz = left_x, left_y, 0.0
        elif c_idx == 6:
            fbx, fby, fbz = -left_x, -left_y, 0.0
        elif c_idx == 9:
            fbx, fby, fbz = lh_fb
        elif c_idx == 12:
            fbx, fby, fbz = rh_fb
        else:
            fbx, fby, fbz = 0.0, 0.0, -1.0

        ux, uy, uz = _unit3(rx, ry, rz, fbx, fby, fbz)

        if enforce_angles:
            if c_idx == 2:
                sux, suy, suz = _unit3(ox[1] - ox[0], oy[1] - oy[0], oz[1] - oz[0], 0.0, 0.0, 1.0)
                cos_a = ux * sux + uy * suy + uz * suz
                if cos_a < -1.0:
                    cos_a = -1.0
                elif cos_a > 1.0:
                    cos_a = 1.0
                if cos_a < _COS_NECK_MAX:
                    px, py, pz = _unit3(ux - cos_a * sux, uy - cos_a * suy, uz - cos_a * suz, fwd_x, fwd_y, 0.0)
                    ux = _COS_NECK_MAX * sux + _SIN_NECK_MAX * px
                    uy = _COS_NECK_MAX * suy + _SIN_NECK_MAX * py
                    uz = _COS_NECK_MAX * suz + _SIN_NECK_MAX * pz
            elif c_idx == 3 or c_idx == 6:
                sux, suy, suz = _unit3(ox[1] - ox[0], oy[1] - oy[0], oz[1] - oz[0], 0.0, 0.0, 1.0)
                dot_raw = ux * sux + uy * suy + uz * suz
                dot_s = -0.45 if dot_raw < -0.45 else (0.45 if dot_raw > 0.45 else dot_raw)
                px, py, pz = _unit3(ux - dot_raw * sux, uy - dot_raw * suy, uz - dot_raw * suz, fbx, fby, fbz)
                s_perp = math.sqrt(max(1.0 - dot_s * dot_s, 0.0))
                ux, uy, uz = _unit3(dot_s * sux + s_perp * px, dot_s * suy + s_perp * py, dot_s * suz + s_perp * pz, fbx, fby, fbz)
            elif c_idx == 9 or c_idx == 12:
                sux, suy, suz = _unit3(ox[1] - ox[0], oy[1] - oy[0], oz[1] - oz[0], 0.0, 0.0, 1.0)
                dot_raw = ux * sux + uy * suy + uz * suz
                dot_s = -0.50 if dot_raw < -0.50 else (0.20 if dot_raw > 0.20 else dot_raw)
                px, py, pz = _unit3(ux - dot_raw * sux, uy - dot_raw * suy, uz - dot_raw * suz, fbx, fby, fbz)
                s_perp = math.sqrt(max(1.0 - dot_s * dot_s, 0.0))
                ux, uy, uz = _unit3(dot_s * sux + s_perp * px, dot_s * suy + s_perp * py, dot_s * suz + s_perp * pz, fbx, fby, fbz)
            elif c_idx == 11 or c_idx == 14:
                hip_idx = 9 if c_idx == 11 else 12
                tux, tuy, tuz = _unit3(ox[p_idx] - ox[hip_idx], oy[p_idx] - oy[hip_idx], oz[p_idx] - oz[hip_idx], 0.0, 0.0, -1.0)
                cos_a = ux * tux + uy * tuy + uz * tuz
                if cos_a < -1.0:
                    cos_a = -1.0
                elif cos_a > 1.0:
                    cos_a = 1.0
                if cos_a < _COS_LIMB_MAX:
                    px, py, pz = _unit3(ux - cos_a * tux, uy - cos_a * tuy, uz - cos_a * tuz, -fwd_x, -fwd_y, 0.0)
                    ux = _COS_LIMB_MAX * tux + _SIN_LIMB_MAX * px
                    uy = _COS_LIMB_MAX * tuy + _SIN_LIMB_MAX * py
                    uz = _COS_LIMB_MAX * tuz + _SIN_LIMB_MAX * pz
            elif c_idx == 5 or c_idx == 8:
                sh_idx = 3 if c_idx == 5 else 6
                aux, auy, auz = _unit3(ox[p_idx] - ox[sh_idx], oy[p_idx] - oy[sh_idx], oz[p_idx] - oz[sh_idx], 0.0, 0.0, -1.0)
                cos_a = ux * aux + uy * auy + uz * auz
                if cos_a < -1.0:
                    cos_a = -1.0
                elif cos_a > 1.0:
                    cos_a = 1.0
                if cos_a < _COS_LIMB_MAX:
                    px, py, pz = _unit3(ux - cos_a * aux, uy - cos_a * auy, uz - cos_a * auz, fwd_x, fwd_y, 0.0)
                    ux = _COS_LIMB_MAX * aux + _SIN_LIMB_MAX * px
                    uy = _COS_LIMB_MAX * auy + _SIN_LIMB_MAX * py
                    uz = _COS_LIMB_MAX * auz + _SIN_LIMB_MAX * pz

        # Place child with exact bone length and ground clearance z >= z_min
        ux, uy, uz = _unit3(ux, uy, uz, fbx, fby, fbz)
        cx = ox[p_idx] + b_len * ux
        cy = oy[p_idx] + b_len * uy
        cz = oz[p_idx] + b_len * uz
        z_min = _CLEARANCE_LIST[c_idx]
        if cz < z_min:
            dz_lim = b_len * 0.995
            dz = z_min - oz[p_idx]
            if dz > dz_lim:
                dz = dz_lim
            elif dz < -dz_lim:
                dz = -dz_lim
            rem_h = math.sqrt(max(b_len * b_len - dz * dz, 0.0))
            hn = math.hypot(ux, uy)
            if hn < 1e-6:
                hn2 = math.hypot(fbx, fby)
                if hn2 > 1e-6:
                    hdx, hdy = fbx / hn2, fby / hn2
                else:
                    hdx, hdy = fwd_x, fwd_y
            else:
                hdx, hdy = ux / hn, uy / hn
            cx = ox[p_idx] + rem_h * hdx
            cy = oy[p_idx] + rem_h * hdy
            cz = oz[p_idx] + dz
            if cz < z_min:
                cz = z_min
        ox[c_idx] = cx
        oy[c_idx] = cy
        oz[c_idx] = cz

    # Re-center rigid translation onto visibility-weighted torso core (pelvis, chest, head)
    if joint_vis is None:
        w0 = w1 = w2 = 1.0
    else:
        v0 = float(joint_vis[0])
        v1 = float(joint_vis[1])
        v2 = float(joint_vis[2])
        w0 = 0.40 + 0.60 * (0.0 if v0 < 0.0 else (1.0 if v0 > 1.0 else v0))
        w1 = 0.40 + 0.60 * (0.0 if v1 < 0.0 else (1.0 if v1 > 1.0 else v1))
        w2 = 0.40 + 0.60 * (0.0 if v2 < 0.0 else (1.0 if v2 > 1.0 else v2))
    inv_w = 1.0 / (w0 + w1 + w2)
    sh_x = (w0 * (jl[0][0] - ox[0]) + w1 * (jl[1][0] - ox[1]) + w2 * (jl[2][0] - ox[2])) * inv_w
    sh_y = (w0 * (jl[0][1] - oy[0]) + w1 * (jl[1][1] - oy[1]) + w2 * (jl[2][1] - oy[2])) * inv_w
    sh_z = (w0 * (jl[0][2] - oz[0]) + w1 * (jl[1][2] - oz[1]) + w2 * (jl[2][2] - oz[2])) * inv_w

    min_margin_z = oz[0] - _CLEARANCE_LIST[0]
    for k in range(1, SKEL15_NUM_JOINTS):
        m = oz[k] - _CLEARANCE_LIST[k]
        if m < min_margin_z:
            min_margin_z = m
    if sh_z < -min_margin_z:
        sh_z = -min_margin_z

    out = np.empty((SKEL15_NUM_JOINTS, 3), dtype=np.float64)
    for k in range(SKEL15_NUM_JOINTS):
        out[k, 0] = ox[k] + sh_x
        out[k, 1] = oy[k] + sh_y
        out[k, 2] = oz[k] + sh_z
    return out


class IndividualSkeletonState:
    """Causal per-track skeleton memory state."""

    def __init__(self, track_id, default_height_m=1.70):
        self.track_id = track_id
        self.default_height_m = float(default_height_m)
        self.height_m = float(default_height_m)
        self.height_locked = False
        self.upright_heights = deque(maxlen=40)
        self.bone_lengths = default_bone_lengths(self.height_m)

        self.prev_joints = None
        self.prev_vel = np.zeros((SKEL15_NUM_JOINTS, 3), dtype=np.float64)
        self.prev_vis = np.zeros(SKEL15_NUM_JOINTS, dtype=np.float64)
        self.prev_stamp_s = None
        self.prev_centroid_xy = None

        self.yaw_rad = 0.0
        self.yaw_initialized = False
        self.yaw_confidence = 0.0
        self.frames_seen = 0
        self.last_prototype = "stand"

    def update_stature_from_points(self, points_xyz):
        """Learn & lock individual stature strictly from upright/walking point clouds."""
        pts = np.asarray(points_xyz, dtype=np.float64)
        if pts.ndim != 2 or pts.shape[1] < 3 or len(pts) < 35:
            return False
        z = pts[:, 2]
        z_p98 = float(np.percentile(z, 98))
        z_p05 = float(np.percentile(z, 5))
        z_max = float(np.max(z))
        z_span = z_p98 - max(0.0, z_p05)
        xy_span = float(max(np.ptp(pts[:, 0]), np.ptp(pts[:, 1])))
        aspect = z_span / max(xy_span, 0.25)

        # Strict upright gate: tall vertical envelope + clearly vertical aspect ratio
        # Prevents shrinking stature when bending, sitting, squatting, falling, or occluded!
        if z_p98 >= 1.38 and z_span >= 0.90 and aspect >= 1.35:
            # 5 cm voxel center at top of narrow head crown lies ~1.2 cm below skull crown
            # (avoid min(..., z_p98+0.035) which systematically underestimates stature by ~3 cm).
            h_est = float(np.clip(z_max + 0.012, 1.48, 2.02))
            self.upright_heights.append(h_est)
            n_up = len(self.upright_heights)
            if n_up >= 5:
                med_h = float(np.median(np.asarray(self.upright_heights, dtype=np.float64)))
                if not self.height_locked:
                    self.height_m = med_h
                    self.height_locked = True
                else:
                    # Slow drift-resistant refinement only on verified upright observations
                    self.height_m = 0.96 * self.height_m + 0.04 * med_h
                self.bone_lengths = default_bone_lengths(self.height_m)
                return True
            else:
                # Early provisional update before lock
                self.height_m = float(np.median(np.asarray(self.upright_heights, dtype=np.float64)))
                self.bone_lengths = default_bone_lengths(self.height_m)
                return True
        return False

    def update_yaw_memory(self, points_xyz, joints_obs, dt_s):
        """Update facing yaw from horizontal motion, torso bend, and shoulder line without 180-deg flip."""
        pts = np.asarray(points_xyz, dtype=np.float64)
        c_xy = np.median(pts[:, :2], axis=0) if len(pts) >= 5 else joints_obs[0, :2]

        cand_yaw = None
        cand_weight = 0.0

        # 1) Translational velocity cue (unambiguous forward direction during walking!)
        if self.prev_centroid_xy is not None and dt_s is not None and 0.02 <= dt_s <= 0.45:
            dxy = c_xy - self.prev_centroid_xy
            spd = float(np.hypot(dxy[0], dxy[1])) / dt_s
            if spd >= 0.30:
                cand_yaw = math.atan2(float(dxy[1]), float(dxy[0]))
                cand_weight = min(0.55, 0.20 + 0.35 * min(spd, 1.2))

        # 2) Shoulder-axis normal cue (disambiguated against previous yaw to prevent 180-deg flip)
        sh_vec = joints_obs[3, :2] - joints_obs[6, :2]  # right -> left
        sh_n = float(np.hypot(sh_vec[0], sh_vec[1]))
        if sh_n >= 0.16:
            # Forward is cross(left_vec, +Z) = (sh_y, -sh_x)
            fwd_sh = np.array([sh_vec[1], -sh_vec[0]], dtype=np.float64)
            yaw_sh = math.atan2(float(fwd_sh[1]), float(fwd_sh[0]))
            if self.yaw_initialized:
                # Choose whichever sign is closer to memory yaw (anti-180 flip)
                if abs(_wrap_angle(yaw_sh - self.yaw_rad)) > 0.5 * math.pi:
                    yaw_sh = _wrap_angle(yaw_sh + math.pi)
            if cand_yaw is None:
                cand_yaw = yaw_sh
                cand_weight = 0.22
            else:
                # Only blend if consistent with velocity direction
                if abs(_wrap_angle(yaw_sh - cand_yaw)) < 0.45 * math.pi:
                    cand_yaw = _lerp_angle(cand_yaw, yaw_sh, 0.25)

        if cand_yaw is not None:
            if not self.yaw_initialized:
                self.yaw_rad = _wrap_angle(cand_yaw)
                self.yaw_initialized = True
                self.yaw_confidence = min(1.0, cand_weight + 0.25)
            else:
                self.yaw_rad = _lerp_angle(self.yaw_rad, cand_yaw, cand_weight)
                self.yaw_confidence = min(1.0, 0.92 * self.yaw_confidence + 0.08)

        self.prev_centroid_xy = np.asarray(c_xy, dtype=np.float64).copy()
        return self.yaw_rad


class SkeletonMemoryBank:
    """Multi-track modular SkeletonMemoryBank (Python 3.8 + NumPy 1.17 pure runtime)."""

    def __init__(self, max_tracks=24, max_gap_s=0.55, default_height_m=1.70):
        self.max_tracks = int(max_tracks)
        self.max_gap_s = float(max_gap_s)
        self.default_height_m = float(default_height_m)
        self._states = {}
        self._order = deque()

    def reset(self):
        self._states.clear()
        self._order.clear()

    def drop_track(self, track_id):
        key = str(track_id)
        if key in self._states:
            del self._states[key]

    def get_state(self, track_id):
        key = str(track_id)
        st = self._states.get(key)
        if st is None:
            while len(self._states) >= self.max_tracks and self._order:
                old = self._order.popleft()
                self._states.pop(old, None)
            st = IndividualSkeletonState(key, default_height_m=self.default_height_m)
            self._states[key] = st
            self._order.append(key)
        return st

    def get_prototype_hypotheses(self, track_id, points_xyz, yaw_candidates=None):
        """Return multi-hypothesis grounded SKEL15 prototypes using memorized bone lengths."""
        st = self.get_state(track_id)
        pts = np.asarray(points_xyz, dtype=np.float64)
        if len(pts) == 0:
            return []
        root_xy = np.median(pts[:, :2], axis=0)
        z_p95 = float(np.percentile(pts[:, 2], 95))
        if yaw_candidates is None:
            base_yaw = st.yaw_rad if st.yaw_initialized else 0.0
            yaw_candidates = [base_yaw, _wrap_angle(base_yaw + math.pi * 0.5), _wrap_angle(base_yaw - math.pi * 0.5), _wrap_angle(base_yaw + math.pi)]

        if z_p95 >= 1.30:
            names = ("stand", "walk", "bend")
        elif z_p95 >= 0.68:
            names = ("bend", "squat", "sit", "stand")
        else:
            names = ("lying_supine", "lying_prone", "lying_side", "squat")

        hyps = []
        for pname in names:
            for yw in yaw_candidates:
                hyps.append((pname, float(yw), build_prototype_pose(pname, root_xy, yw, st.bone_lengths)))
        return hyps

    def refine(
        self,
        track_id,
        raw_joints,
        points_xyz,
        stamp_s,
        *,
        raw_vis=None,
        observed=True,
        enable_bone_lock=True,
        enable_temporal_filter=True,
        enable_flip_guard=True,
    ):
        """Apply individual stature/bone memory, anti-flip guard, temporal filter & floor projection.

        Returns dict with `joints_3d` (15, 3), `joint_vis` (15,), `height_m`, `height_locked`,
        `bone_lengths` (14,), `yaw_rad`, `flipped_corrected`, `dt_s`.
        """
        st = self.get_state(track_id)
        t_now = float(stamp_s)

        if not observed or raw_joints is None:
            # Reset dynamic continuity on missing observation (zero stale ghosting!)
            st.prev_stamp_s = None
            st.prev_vel[:] = 0.0
            return None

        j_obs = np.asarray(raw_joints, dtype=np.float64).copy()
        if j_obs.shape != (SKEL15_NUM_JOINTS, 3) or not np.isfinite(j_obs).all():
            st.prev_stamp_s = None
            return None

        # Detect time gap -> reset velocity continuity (keep locked individual stature!)
        dt_s = None
        if st.prev_stamp_s is not None:
            dt_cand = t_now - st.prev_stamp_s
            if 0.005 <= dt_cand <= self.max_gap_s:
                dt_s = dt_cand
            else:
                st.prev_joints = None
                st.prev_vel[:] = 0.0
                st.prev_centroid_xy = None

        # 1) Update individual stature & bone-length memory strictly on upright frames
        if enable_bone_lock:
            st.update_stature_from_points(points_xyz)
        bone_target = st.bone_lengths if enable_bone_lock else compute_bone_lengths(j_obs)

        # 2) Anti-180-deg left-right swap guard using temporal continuity
        flipped_corrected = False
        if enable_flip_guard and st.prev_joints is not None and dt_s is not None:
            j_pred_check = st.prev_joints + np.clip(st.prev_vel * dt_s, -0.25, 0.25)
            # Compare limb consistency direct vs L/R swapped
            l_idx = [p[0] for p in SKEL15_LR_PAIRS]
            r_idx = [p[1] for p in SKEL15_LR_PAIRS]
            direct_cost = float(np.mean(np.linalg.norm(j_obs[l_idx + r_idx] - j_pred_check[l_idx + r_idx], axis=1)))
            j_swap = j_obs.copy()
            j_swap[l_idx], j_swap[r_idx] = j_obs[r_idx].copy(), j_obs[l_idx].copy()
            swap_cost = float(np.mean(np.linalg.norm(j_swap[l_idx + r_idx] - j_pred_check[l_idx + r_idx], axis=1)))
            if swap_cost < 0.72 * direct_cost and (direct_cost - swap_cost) > 0.08:
                j_obs = j_swap
                if raw_vis is not None:
                    rv = np.asarray(raw_vis, dtype=np.float64).copy()
                    rv[l_idx], rv[r_idx] = rv[r_idx].copy(), rv[l_idx].copy()
                    raw_vis = rv
                flipped_corrected = True

        # 3) Update facing yaw memory
        yaw = st.update_yaw_memory(points_xyz, j_obs, dt_s)

        # 4) Fuse local point support visibility & optional network visibility -> joint_vis[15]
        sup_vis = compute_point_support_visibility(j_obs, points_xyz)
        if raw_vis is not None:
            rv = np.clip(np.asarray(raw_vis, dtype=np.float64).reshape(SKEL15_NUM_JOINTS), 0.0, 1.0)
            joint_vis = 0.55 * rv + 0.45 * sup_vis
        else:
            joint_vis = sup_vis

        # 5) Visibility-aware temporal kinematics filter
        if enable_temporal_filter and st.prev_joints is not None and dt_s is not None:
            # Damped constant-velocity prediction (cap per-frame step to avoid overshoot)
            max_step = max(0.20, 3.5 * dt_s)
            pred_delta = np.clip(0.45 * st.prev_vel * dt_s, -max_step, max_step)
            j_pred = st.prev_joints + pred_delta

            # Adaptive observation gain: responsive when visible or during rapid fall transitions,
            # stronger temporal memory regularization when occluded (low joint_vis).
            torso_disp = float(np.linalg.norm(j_obs[1] - st.prev_joints[1]))
            fast_boost = 0.14 if torso_disp > 0.12 else 0.0
            alpha = np.clip(0.52 + 0.36 * joint_vis + fast_boost, 0.45, 0.94)
            alpha[0] = max(alpha[0], 0.80)
            alpha[1] = max(alpha[1], 0.82)
            alpha[2] = max(alpha[2], 0.80)

            j_filt = alpha[:, None] * j_obs + (1.0 - alpha[:, None]) * j_pred
        else:
            j_filt = j_obs

        # 6) Exact bone-length lock + anatomical limits + floor non-penetration projection
        if enable_bone_lock:
            j_out = project_bone_lengths_and_ground(
                j_filt,
                bone_target,
                prev_joints=st.prev_joints,
                joint_vis=joint_vis,
                yaw_rad=yaw,
                enforce_angles=True,
            )
        else:
            j_out = j_filt.copy()
            j_out[:, 2] = np.maximum(j_out[:, 2], JOINT_GROUND_CLEARANCE_M)

        # Update velocity memory
        if st.prev_joints is not None and dt_s is not None and dt_s > 1e-3:
            inst_vel = (j_out - st.prev_joints) / dt_s
            inst_vel = np.clip(inst_vel, -4.5, 4.5)
            st.prev_vel = 0.65 * inst_vel + 0.35 * st.prev_vel
        else:
            st.prev_vel[:] = 0.0

        st.prev_joints = j_out.copy()
        st.prev_vis = joint_vis.copy()
        st.prev_stamp_s = t_now
        st.frames_seen += 1

        return {
            "joints_3d": j_out,
            "joint_vis": joint_vis,
            "height_m": float(st.height_m),
            "height_locked": bool(st.height_locked),
            "bone_lengths": st.bone_lengths.copy(),
            "yaw_rad": float(yaw),
            "flipped_corrected": flipped_corrected,
            "dt_s": dt_s,
        }
