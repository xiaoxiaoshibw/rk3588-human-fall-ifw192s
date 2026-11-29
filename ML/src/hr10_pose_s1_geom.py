# -*- coding: utf-8 -*-
"""HR-10 Phase 1.2 Route S1: Pure Geometric Kinematics + SkeletonMemoryBank Estimator.

Zero neural networks. Pure Python 3.8.10 + NumPy 1.17.4 compatible.
Causally infers SKEL15 3D joints from single-frame + previous-frame foreground
point clouds / 5 cm voxels in world-leveled coordinates (floor z = 0) via:
  1. Individual stature/bone-length lock from SkeletonMemoryBank.
  2. Multi-hypothesis grounded prototype evaluation + warm-start continuity
     against point-to-bone capsule energy (prevents local minima on rapid falls).
  3. Continuous FK parameter refinement (root, yaw, torso pitch/roll, hip/knee flex).
  4. Voronoi point-to-bone partitioning & local limb-cluster IK pull.
  5. SkeletonMemoryBank hard bone-length lock, anti-180 flip & temporal filtering.
"""
import math
import numpy as np

from hr10_skel15 import (
    JOINT_GROUND_CLEARANCE_M,
    POSE_PROTOTYPE_SPECS,
    SKEL15_BONES,
    SKEL15_NUM_BONES,
    SKEL15_NUM_JOINTS,
    fk_from_pose_params,
)
from hr10_skeleton_memory import SkeletonMemoryBank, _wrap_angle


# Approximate capsule radii per bone for surface distance evaluation (meters)
_BONE_RADII = np.array([
    0.15,  # 0: pelvis -> chest (wide torso)
    0.10,  # 1: chest -> head
    0.09,  # 2: chest -> l_shoulder
    0.05,  # 3: l_shoulder -> l_elbow
    0.04,  # 4: l_elbow -> l_wrist
    0.09,  # 5: chest -> r_shoulder
    0.05,  # 6: r_shoulder -> r_elbow
    0.04,  # 7: r_elbow -> r_wrist
    0.10,  # 8: pelvis -> l_hip
    0.08,  # 9: l_hip -> l_knee
    0.06,  # 10: l_knee -> l_ankle
    0.10,  # 11: pelvis -> r_hip
    0.08,  # 12: r_hip -> r_knee
    0.06,  # 13: r_knee -> r_ankle
], dtype=np.float64)

_BONE_P = np.array([b[0] for b in SKEL15_BONES], dtype=np.int32)
_BONE_C = np.array([b[1] for b in SKEL15_BONES], dtype=np.int32)


def _point_to_segments_dist(pts, joints):
    """Vectorized Euclidean distance from P points to 14 bone segments -> (P, 14)."""
    a = joints[_BONE_P]  # (14, 3)
    b = joints[_BONE_C]  # (14, 3)
    ab = b - a           # (14, 3)
    ab2 = np.maximum(np.sum(ab * ab, axis=1), 1e-8)  # (14,)
    ap = pts[:, None, :] - a[None, :, :]             # (P, 14, 3)
    t = np.sum(ap * ab[None, :, :], axis=2) / ab2[None, :]
    t = np.clip(t, 0.0, 1.0)
    proj = a[None, :, :] + t[:, :, None] * ab[None, :, :]
    diff = pts[:, None, :] - proj
    return np.sqrt(np.sum(diff * diff, axis=2) + 1e-12)


def _capsule_fit_energy(pts, joints, prev_joints=None, yaw_cand=0.0, prev_yaw=None):
    """Bidirectional capsule surface fit + top/bottom envelope + temporal continuity."""
    d_pb = _point_to_segments_dist(pts, joints)  # (P, 14)
    # Surface residual: zero inside capsule radius, linear outside
    surf_d = np.maximum(0.0, d_pb - _BONE_RADII[None, :])
    min_p2s = np.min(surf_d, axis=1)
    # Robust Huber-like point-to-skeleton loss (ignores stray noise voxels)
    e_p2s = float(np.mean(np.minimum(min_p2s, 0.45)))

    # Joint-to-point support loss (core torso/head/knees should sit inside observed cloud;
    # discount ankles when clipped near ground z < 0.18 m)
    d_pj = np.linalg.norm(pts[:, None, :] - joints[None, :, :], axis=2)  # (P, 15)
    min_j2p = np.min(d_pj, axis=0)  # (15,)
    j_weights = np.array([
        1.4, 1.8, 1.9,      # pelvis, chest, head
        0.9, 0.5, 0.35,     # l arm
        0.9, 0.5, 0.35,     # r arm
        0.9, 0.85, 0.35,    # l leg
        0.9, 0.85, 0.35,    # r leg
    ], dtype=np.float64)
    # If point cloud is ground-clipped above 0.14 m, don't penalize ankles resting near z=0.07 m
    z_p05 = float(np.percentile(pts[:, 2], 5))
    if z_p05 > 0.14:
        j_weights[11] *= 0.25
        j_weights[14] *= 0.25
    e_j2p = float(np.sum(j_weights * np.minimum(min_j2p, 0.55)) / np.sum(j_weights))

    # Height & XY envelope alignment (prevents upright template matching a fallen cloud or vice versa)
    p_z95 = float(np.percentile(pts[:, 2], 95))
    j_top = float(np.max(joints[:, 2])) + 0.08
    e_env = 0.70 * abs(j_top - p_z95)
    # Also match centroid height
    e_cz = 0.50 * abs(float(np.mean(joints[:3, 2])) - float(np.percentile(pts[:, 2], 62)))

    # Temporal continuity prior (breaks single-view ambiguities & 180-deg flip)
    e_temp = 0.0
    if prev_joints is not None:
        disp = np.linalg.norm(joints - prev_joints, axis=1)
        e_temp = 0.18 * float(np.mean(np.minimum(disp, 0.80)))
    if prev_yaw is not None:
        e_temp += 0.04 * abs(_wrap_angle(yaw_cand - prev_yaw)) / math.pi

    return e_p2s + 0.85 * e_j2p + e_env + e_cz + e_temp


def _estimate_principal_xy_angle(pts):
    """Return horizontal major-axis angle in radians and anisotropy ratio."""
    xy = pts[:, :2] - np.mean(pts[:, :2], axis=0, keepdims=True)
    if len(xy) < 6:
        return 0.0, 1.0
    cov = (xy.T @ xy) / max(1, len(xy) - 1)
    eigvals, eigvecs = np.linalg.eigh(cov)
    # eigvals ascending: eigvecs[:, 1] is major horizontal axis
    v_maj = eigvecs[:, 1]
    aniso = math.sqrt(max(float(eigvals[1]), 1e-8) / max(float(eigvals[0]), 1e-8))
    return math.atan2(float(v_maj[1]), float(v_maj[0])), aniso


class GeometricSkeletonEstimatorS1:
    """Route S1: Pure geometric kinematics + SkeletonMemoryBank causal SKEL15 estimator."""

    def __init__(self, memory_bank=None, default_height_m=1.70):
        self.memory = memory_bank if memory_bank is not None else SkeletonMemoryBank(default_height_m=default_height_m)
        self._last_params = {}  # track_id -> dict of FK params + yaw

    def reset(self):
        self.memory.reset()
        self._last_params.clear()

    def _subsample(self, points_xyz, max_pts=110):
        pts = np.asarray(points_xyz, dtype=np.float64)
        if pts.ndim != 2 or pts.shape[1] < 3 or len(pts) == 0:
            return np.empty((0, 3), dtype=np.float64)
        xyz = pts[:, :3]
        finite = np.isfinite(xyz).all(axis=1)
        xyz = xyz[finite]
        if len(xyz) > max_pts:
            idx = np.linspace(0, len(xyz) - 1, max_pts, dtype=np.int32)
            xyz = xyz[idx]
        return xyz

    def step_track(self, track_id, points_xyz, stamp_s, *, observed=True):
        """Causally estimate SKEL15 joints from current foreground point cloud / voxels."""
        key = str(track_id)
        if not observed or points_xyz is None:
            self._last_params.pop(key, None)
            return self.memory.refine(key, None, np.empty((0, 3)), stamp_s, observed=False)

        pts = self._subsample(points_xyz, max_pts=110)
        if len(pts) < 10:
            self._last_params.pop(key, None)
            return self.memory.refine(key, None, pts, stamp_s, observed=False)

        st = self.memory.get_state(key)
        st.update_stature_from_points(pts)
        bones = st.bone_lengths
        h_mem = st.height_m

        # Basic cloud geometry
        c_xy = np.median(pts[:, :2], axis=0)
        z_p95 = float(np.percentile(pts[:, 2], 95))
        z_p50 = float(np.percentile(pts[:, 2], 50))
        z_ratio = z_p95 / max(h_mem, 1.2)
        maj_ang, aniso = _estimate_principal_xy_angle(pts)

        # Build candidate yaw set: previous yaw, motion yaw, principal horizontal axes
        base_yaw = st.yaw_rad if st.yaw_initialized else maj_ang
        yaw_cands = [base_yaw, _wrap_angle(base_yaw + math.pi)]
        if aniso > 1.35:
            # Body elongated horizontally (bending/lying): add both ends of major axis & perpendiculars
            for da in (0.0, math.pi, 0.5 * math.pi, -0.5 * math.pi):
                yaw_cands.append(_wrap_angle(maj_ang + da))
        else:
            yaw_cands.append(_wrap_angle(base_yaw + 0.5 * math.pi))
            yaw_cands.append(_wrap_angle(base_yaw - 0.5 * math.pi))

        # Deduplicate close yaw candidates (within 22 deg)
        uniq_yaws = []
        for yw in yaw_cands:
            if all(abs(_wrap_angle(yw - u)) > 0.38 for u in uniq_yaws):
                uniq_yaws.append(yw)

        # Select relevant prototype subset by height ratio (fast & prevents wild local minima)
        if z_ratio >= 0.80:
            proto_names = ("stand", "walk", "bend")
        elif z_ratio >= 0.45:
            proto_names = ("bend", "squat", "sit", "stand")
        else:
            proto_names = ("lying_supine", "lying_prone", "lying_side", "squat", "bend")

        prev_j = st.prev_joints
        prev_yaw = st.yaw_rad if st.yaw_initialized else None

        # Evaluate hypotheses: warm-start previous params + grounded prototypes
        best_e = 1e9
        best_params = None
        best_yaw = base_yaw
        best_root = np.array([c_xy[0], c_xy[1], max(0.15, z_p50)], dtype=np.float64)
        best_joints = None

        # (a) Warm-start from previous frame's FK state translated to current cloud XY
        if key in self._last_params:
            lp = dict(self._last_params[key]["params"])
            ly = float(self._last_params[key]["yaw"])
            r0 = np.array([c_xy[0], c_xy[1], max(0.12, z_p50)], dtype=np.float64)
            j_ws = fk_from_pose_params(r0, ly, bones, ground_snap=True, **lp)
            # Align XY centroid of skeleton to cloud XY centroid
            shift_xy = c_xy - np.mean(j_ws[:, :2], axis=0)
            r0[0] += shift_xy[0]
            r0[1] += shift_xy[1]
            j_ws[:, 0] += shift_xy[0]
            j_ws[:, 1] += shift_xy[1]
            e_ws = _capsule_fit_energy(pts, j_ws, prev_j, ly, prev_yaw)
            best_e, best_params, best_yaw, best_root, best_joints = e_ws, lp, ly, r0, j_ws

        # (b) Multi-hypothesis prototype search
        for pname in proto_names:
            spec = POSE_PROTOTYPE_SPECS[pname]
            for yw in uniq_yaws:
                r0 = np.array([c_xy[0], c_xy[1], max(0.12, z_p50)], dtype=np.float64)
                j_c = fk_from_pose_params(r0, yw, bones, ground_snap=True, **spec)
                # Center skeleton horizontal mass onto observed cloud XY
                shift_xy = c_xy - np.mean(j_c[:, :2], axis=0)
                r0[0] += shift_xy[0]
                r0[1] += shift_xy[1]
                j_c[:, 0] += shift_xy[0]
                j_c[:, 1] += shift_xy[1]
                e = _capsule_fit_energy(pts, j_c, prev_j, yw, prev_yaw)
                if e < best_e:
                    best_e = e
                    best_params = dict(spec)
                    best_yaw = yw
                    best_root = r0
                    best_joints = j_c

        # (c) Continuous coordinate-descent FK refinement over key body DOFs
        #     (torso_pitch, torso_roll, yaw, knee/hip coupled crouch, root_xy shift)
        def _eval_state(params_d, yw_val, root_val):
            j_try = fk_from_pose_params(root_val, yw_val, bones, ground_snap=True, **params_d)
            return _capsule_fit_energy(pts, j_try, prev_j, yw_val, prev_yaw), j_try

        for step_scale in (1.0, 0.45):
            # 1. Refine yaw
            for dy in (-0.32 * step_scale, 0.32 * step_scale):
                yw_t = _wrap_angle(best_yaw + dy)
                e_t, j_t = _eval_state(best_params, yw_t, best_root)
                if e_t < best_e:
                    best_e, best_yaw, best_joints = e_t, yw_t, j_t
            # 2. Refine torso_pitch (bending / falling forward-backward)
            for dp in (-0.28 * step_scale, 0.28 * step_scale):
                p_t = dict(best_params)
                p_t["torso_pitch"] = float(np.clip(p_t["torso_pitch"] + dp, -1.65, 1.65))
                if abs(p_t["pelvis_pitch"]) > 0.6:
                    p_t["pelvis_pitch"] = float(np.clip(p_t["pelvis_pitch"] + dp * 0.85, -1.60, 1.60))
                e_t, j_t = _eval_state(p_t, best_yaw, best_root)
                if e_t < best_e:
                    best_e, best_params, best_joints = e_t, p_t, j_t
            # 3. Refine torso_roll (side leaning / side lying)
            for dr in (-0.28 * step_scale, 0.28 * step_scale):
                p_t = dict(best_params)
                p_t["torso_roll"] = float(np.clip(p_t["torso_roll"] + dr, -1.60, 1.60))
                if abs(p_t["pelvis_roll"]) > 0.6:
                    p_t["pelvis_roll"] = float(np.clip(p_t["pelvis_roll"] + dr * 0.85, -1.58, 1.58))
                e_t, j_t = _eval_state(p_t, best_yaw, best_root)
                if e_t < best_e:
                    best_e, best_params, best_joints = e_t, p_t, j_t
            # 4. Refine coupled leg crouch (hip_pitch + knee_flex)
            for dk in (-0.32 * step_scale, 0.32 * step_scale):
                p_t = dict(best_params)
                p_t["l_knee_flex"] = float(np.clip(p_t["l_knee_flex"] + dk, 0.02, 2.35))
                p_t["r_knee_flex"] = float(np.clip(p_t["r_knee_flex"] + dk, 0.02, 2.35))
                p_t["l_hip_pitch"] = float(np.clip(p_t["l_hip_pitch"] + 0.65 * dk, -0.35, 1.75))
                p_t["r_hip_pitch"] = float(np.clip(p_t["r_hip_pitch"] + 0.65 * dk, -0.35, 1.75))
                e_t, j_t = _eval_state(p_t, best_yaw, best_root)
                if e_t < best_e:
                    best_e, best_params, best_joints = e_t, p_t, j_t
            # 5. Refine root horizontal XY
            for axis in (0, 1):
                for ds in (-0.09 * step_scale, 0.09 * step_scale):
                    r_t = best_root.copy()
                    r_t[axis] += ds
                    e_t, j_t = _eval_state(best_params, best_yaw, r_t)
                    if e_t < best_e:
                        best_e, best_root, best_joints = e_t, r_t, j_t

        # (d) Local Voronoi point-cloud IK pull (lets arms/head/knees follow actual observed points)
        j_ik = best_joints.copy()
        d_pj = np.linalg.norm(pts[:, None, :] - j_ik[None, :, :], axis=2)  # (P, 15)
        nearest_j = np.argmin(d_pj, axis=1)
        min_d = d_pj[np.arange(len(pts)), nearest_j]
        raw_vis = np.zeros(SKEL15_NUM_JOINTS, dtype=np.float64)

        for ji in range(SKEL15_NUM_JOINTS):
            rad = 0.24 if ji in (0, 1, 2) else 0.20
            mask_j = (nearest_j == ji) & (min_d <= rad)
            cnt = int(np.sum(mask_j))
            raw_vis[ji] = min(1.0, cnt / 5.0)
            if cnt >= 3:
                cluster_mean = np.mean(pts[mask_j], axis=0)
                # Gentle pull toward local observed points (stronger on torso/head, bounded on limbs)
                pull = 0.35 if ji in (0, 1, 2) else 0.25
                j_ik[ji] = (1.0 - pull) * j_ik[ji] + pull * cluster_mean

        self._last_params[key] = {"params": best_params, "yaw": best_yaw}

        # (e) Final SkeletonMemoryBank enforcement (hard bone lock + floor non-penetration + temporal filter)
        out = self.memory.refine(
            key,
            j_ik,
            pts,
            stamp_s,
            raw_vis=raw_vis,
            observed=True,
            enable_bone_lock=True,
            enable_temporal_filter=True,
            enable_flip_guard=True,
        )
        return out
