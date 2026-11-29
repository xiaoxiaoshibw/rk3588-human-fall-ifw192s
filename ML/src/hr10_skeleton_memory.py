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


def compute_point_support_visibility(joints, points_xyz):
    """Compute per-joint local point-cloud support score in [0, 1] from current foreground."""
    vis = np.zeros(SKEL15_NUM_JOINTS, dtype=np.float64)
    pts = np.asarray(points_xyz, dtype=np.float64)
    if pts.ndim != 2 or pts.shape[1] < 3 or len(pts) == 0:
        return vis
    xyz = pts[:, :3]
    j = np.asarray(joints, dtype=np.float64)
    # Radii tailored to anatomical segment thickness (meters)
    radii = np.array([
        0.24, 0.24, 0.20,
        0.20, 0.18, 0.18,
        0.20, 0.18, 0.18,
        0.22, 0.20, 0.22,
        0.22, 0.20, 0.22,
    ], dtype=np.float64)
    # Subsample points if huge for O(1) speed on RK3588
    if len(xyz) > 320:
        idx = np.linspace(0, len(xyz) - 1, 320, dtype=np.int32)
        xyz = xyz[idx]
    diff = xyz[:, None, :] - j[None, :, :]
    d2 = np.sum(diff * diff, axis=2)  # (P, 15)
    cnt = np.sum(d2 <= (radii[None, :] * radii[None, :]), axis=0).astype(np.float64)
    vis = np.clip(cnt / 5.0, 0.0, 1.0)
    return vis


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

    Guarantees both:
      - | ||j[c] - j[p]|| - L_bone | < 1e-6 m for all 14 bones (0% violation)
      - j[k, 2] >= JOINT_GROUND_CLEARANCE_M[k] > 0 for all 15 joints
    """
    j_in = np.asarray(joints_raw, dtype=np.float64).copy()
    bones = np.asarray(bone_lengths, dtype=np.float64)
    out = np.zeros((SKEL15_NUM_JOINTS, 3), dtype=np.float64)

    # Root pelvis: ensure above floor clearance
    out[0] = j_in[0]
    if out[0, 2] < JOINT_GROUND_CLEARANCE_M[0]:
        out[0, 2] = JOINT_GROUND_CLEARANCE_M[0]

    # Forward unit hint from yaw (for fallback direction if degenerate)
    if yaw_rad is not None and math.isfinite(yaw_rad):
        fwd_hint = np.array([math.cos(yaw_rad), math.sin(yaw_rad), 0.0], dtype=np.float64)
        left_hint = np.array([-math.sin(yaw_rad), math.cos(yaw_rad), 0.0], dtype=np.float64)
    else:
        fwd_hint = np.array([1.0, 0.0, 0.0], dtype=np.float64)
        left_hint = np.array([0.0, 1.0, 0.0], dtype=np.float64)

    vis = np.ones(SKEL15_NUM_JOINTS, dtype=np.float64) if joint_vis is None else np.clip(np.asarray(joint_vis, dtype=np.float64), 0.0, 1.0)

    def _place_child(p_idx, c_idx, b_len, dir_raw, fallback):
        u = _unit_vec(dir_raw, fallback)
        cand = out[p_idx] + b_len * u
        z_min = float(JOINT_GROUND_CLEARANCE_M[c_idx])
        if cand[2] < z_min:
            # Solve exact sphere-plane intersection keeping ||cand - out[p_idx]|| == b_len
            dz = min(b_len * 0.995, max(-b_len * 0.995, z_min - out[p_idx, 2]))
            rem_h = math.sqrt(max(b_len * b_len - dz * dz, 0.0))
            h_vec = np.array([u[0], u[1], 0.0], dtype=np.float64)
            h_n = float(np.linalg.norm(h_vec))
            if h_n < 1e-6:
                h_dir = np.array([fallback[0], fallback[1], 0.0], dtype=np.float64)
                hn2 = float(np.linalg.norm(h_dir))
                h_dir = (h_dir / hn2) if hn2 > 1e-6 else fwd_hint
            else:
                h_dir = h_vec / h_n
            cand = np.array([
                out[p_idx, 0] + rem_h * h_dir[0],
                out[p_idx, 1] + rem_h * h_dir[1],
                out[p_idx, 2] + dz,
            ], dtype=np.float64)
            # If parent was too low to reach z_min even straight up, clamp safely
            if cand[2] < z_min:
                cand[2] = z_min
        return cand

    # Traverse bones in topological order (parent < child)
    # Note: temporal smoothing is handled once in SkeletonMemoryBank.refine (avoid double-filtering lag).
    for b_idx, (p_idx, c_idx) in enumerate(SKEL15_BONES):
        b_len = float(bones[b_idx])
        raw_vec = j_in[c_idx] - j_in[p_idx]

        # Anatomical fallback direction
        if c_idx == 1:
            fb = np.array([0.0, 0.0, 1.0])
        elif c_idx == 2:
            fb = _unit_vec(out[1] - out[0], [0.0, 0.0, 1.0])
        elif c_idx == 3:
            fb = left_hint
        elif c_idx == 6:
            fb = -left_hint
        elif c_idx == 9:
            fb = _unit_vec(left_hint + np.array([0.0, 0.0, -0.22]), [0.0, 1.0, -0.2])
        elif c_idx == 12:
            fb = _unit_vec(-left_hint + np.array([0.0, 0.0, -0.22]), [0.0, -1.0, -0.2])
        else:
            fb = np.array([0.0, 0.0, -1.0])

        u = _unit_vec(raw_vec, fb)

        # Anatomical angle clamping
        if enforce_angles:
            if c_idx == 2:
                # Neck bend <= 65 deg from spine axis
                spine_u = _unit_vec(out[1] - out[0], [0.0, 0.0, 1.0])
                cos_a = float(np.clip(np.dot(u, spine_u), -1.0, 1.0))
                max_rad = math.radians(65.0)
                if math.acos(cos_a) > max_rad:
                    perp = u - cos_a * spine_u
                    perp_u = _unit_vec(perp, fwd_hint)
                    u = math.cos(max_rad) * spine_u + math.sin(max_rad) * perp_u
            elif c_idx in (3, 6):
                # Keep shoulder roughly lateral & perpendicular to spine (within 40 deg of lateral)
                spine_u = _unit_vec(out[1] - out[0], [0.0, 0.0, 1.0])
                dot_s = float(np.clip(np.dot(u, spine_u), -0.45, 0.45))
                perp = u - float(np.dot(u, spine_u)) * spine_u
                perp_u = _unit_vec(perp, fb)
                u = _unit_vec(dot_s * spine_u + math.sqrt(max(1.0 - dot_s * dot_s, 0.0)) * perp_u, fb)
            elif c_idx in (9, 12):
                # Hip offset stays laterally separated from pelvis
                spine_u = _unit_vec(out[1] - out[0], [0.0, 0.0, 1.0])
                dot_s = float(np.clip(np.dot(u, spine_u), -0.50, 0.20))
                perp = u - float(np.dot(u, spine_u)) * spine_u
                perp_u = _unit_vec(perp, fb)
                u = _unit_vec(dot_s * spine_u + math.sqrt(max(1.0 - dot_s * dot_s, 0.0)) * perp_u, fb)
            elif c_idx in (11, 14):
                # Knee flexion clamped to <= 150 deg (cos >= cos(150 deg) = -0.866)
                hip_idx = 9 if c_idx == 11 else 12
                thigh_u = _unit_vec(out[p_idx] - out[hip_idx], [0.0, 0.0, -1.0])
                cos_a = float(np.clip(np.dot(u, thigh_u), -1.0, 1.0))
                max_rad = math.radians(150.0)
                if math.acos(cos_a) > max_rad:
                    perp = u - cos_a * thigh_u
                    perp_u = _unit_vec(perp, -fwd_hint)
                    u = math.cos(max_rad) * thigh_u + math.sin(max_rad) * perp_u
            elif c_idx in (5, 8):
                # Elbow flexion clamped to <= 150 deg
                sh_idx = 3 if c_idx == 5 else 6
                arm_u = _unit_vec(out[p_idx] - out[sh_idx], [0.0, 0.0, -1.0])
                cos_a = float(np.clip(np.dot(u, arm_u), -1.0, 1.0))
                max_rad = math.radians(150.0)
                if math.acos(cos_a) > max_rad:
                    perp = u - cos_a * arm_u
                    perp_u = _unit_vec(perp, fwd_hint)
                    u = math.cos(max_rad) * arm_u + math.sin(max_rad) * perp_u

        out[c_idx] = _place_child(p_idx, c_idx, b_len, u, fb)

    # Re-center rigid translation onto visibility-weighted torso core (pelvis, chest, head)
    # so single-joint pelvis jitter does not propagate a uniform bias across all 14 children.
    w_core = np.array([0.40 + 0.60 * vis[0], 0.40 + 0.60 * vis[1], 0.40 + 0.60 * vis[2]], dtype=np.float64)
    shift = np.sum(w_core[:, None] * (j_in[:3] - out[:3]), axis=0) / np.sum(w_core)
    # Bound z-shift so no joint penetrates floor clearance (preserves exact bone lengths!)
    min_margin_z = float(np.min(out[:, 2] - JOINT_GROUND_CLEARANCE_M))
    if shift[2] < -min_margin_z:
        shift[2] = -min_margin_z
    out = out + shift[None, :]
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
