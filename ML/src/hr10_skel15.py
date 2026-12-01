# -*- coding: utf-8 -*-
"""HR-10 Unified 15-Joint Skeleton Topology Contract (SKEL15).

Python 3.8.10+ and NumPy 1.17.4+ compatible (stdlib + NumPy only).
Directly compatible with firmware/esp32s3_human/web/vendor/human_s3_3d.js
line 643 (`t.skeleton_3d`: list of 28 [x, y, z] endpoints = 14 bone segments
in world-leveled coordinates with floor at z = 0).

Topology note (honest specification):
SKEL15 preserves all 12 bilateral limb joints (l/r shoulder, elbow, wrist,
hip, knee, ankle) plus 3 midline joints (pelvis, chest, head) = 15 joints and
14 tree bone segments (28 vertices). The anatomical `spine_mid` landmark is
defined deterministically as the torso midpoint `0.5 * (pelvis + chest)` for
capsule discretization and kinematic reporting without breaking the 15-joint /
14-bone (28-vertex) wire contract.
"""
import math
import numpy as np

SKEL15_JOINT_NAMES = (
    "pelvis",      # 0 (root)
    "chest",       # 1 (thorax / neck base)
    "head",        # 2 (head center)
    "l_shoulder",  # 3
    "l_elbow",     # 4
    "l_wrist",     # 5
    "r_shoulder",  # 6
    "r_elbow",     # 7
    "r_wrist",     # 8
    "l_hip",       # 9
    "l_knee",      # 10
    "l_ankle",     # 11
    "r_hip",       # 12
    "r_knee",      # 13
    "r_ankle",     # 14
)

SKEL15_NUM_JOINTS = len(SKEL15_JOINT_NAMES)  # 15
SKEL15_JOINT_TO_IDX = {name: i for i, name in enumerate(SKEL15_JOINT_NAMES)}

# Topological order (parent < child): 14 standard bones -> 28 vertices for t.skeleton_3d
SKEL15_BONES = (
    (0, 1),    # 0: pelvis -> chest (spine)
    (1, 2),    # 1: chest -> head
    (1, 3),    # 2: chest -> l_shoulder
    (3, 4),    # 3: l_shoulder -> l_elbow
    (4, 5),    # 4: l_elbow -> l_wrist
    (1, 6),    # 5: chest -> r_shoulder
    (6, 7),    # 6: r_shoulder -> r_elbow
    (7, 8),    # 7: r_elbow -> r_wrist
    (0, 9),    # 8: pelvis -> l_hip
    (9, 10),   # 9: l_hip -> l_knee
    (10, 11),  # 10: l_knee -> l_ankle
    (0, 12),   # 11: pelvis -> r_hip
    (12, 13),  # 12: r_hip -> r_knee
    (13, 14),  # 13: r_knee -> r_ankle
)

SKEL15_NUM_BONES = len(SKEL15_BONES)  # 14
SKEL15_PARENTS = (-1, 0, 1, 1, 3, 4, 1, 6, 7, 0, 9, 10, 0, 12, 13)

# Symmetric left-right joint index pairs
SKEL15_LR_PAIRS = (
    (3, 6),   # shoulder
    (4, 7),   # elbow
    (5, 8),   # wrist
    (9, 12),  # hip
    (10, 13), # knee
    (11, 14), # ankle
)

# Joint groups for stratified error reporting
TORSO_HEAD_INDICES = (0, 1, 2)
ARM_INDICES = (3, 4, 5, 6, 7, 8)
LEG_INDICES = (9, 10, 11, 12, 13, 14)
LIMB_INDICES = ARM_INDICES + LEG_INDICES

# Anthropometric bone length ratios relative to standing height H (Drillis & Contini)
# Vertical standing stack: ankle_z(0.045) + shin(0.246) + thigh(0.245) + hip_dz(0.015)
#   + spine(0.268) + neck_head(0.125) + head_crown(0.056) = 1.000 * H
ANKLE_HEIGHT_RATIO = 0.045
HEAD_CROWN_RATIO = 0.056

BONE_LENGTH_RATIOS = np.array([
    0.268,  # 0: pelvis -> chest
    0.125,  # 1: chest -> head
    0.112,  # 2: chest -> l_shoulder
    0.172,  # 3: l_shoulder -> l_elbow
    0.155,  # 4: l_elbow -> l_wrist
    0.112,  # 5: chest -> r_shoulder
    0.172,  # 6: r_shoulder -> r_elbow
    0.155,  # 7: r_elbow -> r_wrist
    0.064,  # 8: pelvis -> l_hip
    0.245,  # 9: l_hip -> l_knee
    0.246,  # 10: l_knee -> l_ankle
    0.064,  # 11: pelvis -> r_hip
    0.245,  # 12: r_hip -> r_knee
    0.246,  # 13: r_knee -> r_ankle
], dtype=np.float64)

# Per-joint minimum ground clearance (meters) to prevent floor penetration
JOINT_GROUND_CLEARANCE_M = np.array([
    0.10,  # 0: pelvis
    0.11,  # 1: chest
    0.10,  # 2: head
    0.08,  # 3: l_shoulder
    0.06,  # 4: l_elbow
    0.05,  # 5: l_wrist
    0.08,  # 6: r_shoulder
    0.06,  # 7: r_elbow
    0.05,  # 8: r_wrist
    0.09,  # 9: l_hip
    0.07,  # 10: l_knee
    0.07,  # 11: l_ankle (sole + malleolus height)
    0.09,  # 12: r_hip
    0.07,  # 13: r_knee
    0.07,  # 14: r_ankle
], dtype=np.float64)

# 9-class synthetic action taxonomy (Phase 0 & Phase 2)
ACTION9_CLASSES = (
    "stand",
    "walk",
    "sit",
    "squat",
    "bend_tie_shoe",
    "lying_controlled",
    "fall_backward",
    "fall_forward",
    "fall_slow",
)
ACTION9_TO_ID = {name: i for i, name in enumerate(ACTION9_CLASSES)}

# Mapping from 9 synthetic actions to HR-09 4-class posture labels
ACTION9_TO_POSTURE4 = {
    "stand": "upright",
    "walk": "upright",
    "sit": "sit_squat_bend",
    "squat": "sit_squat_bend",
    "bend_tie_shoe": "sit_squat_bend",
    "lying_controlled": "low_on_floor",
    "fall_backward": "low_on_floor",
    "fall_forward": "low_on_floor",
    "fall_slow": "low_on_floor",
}

# Anatomical joint-angle limits (degrees) for plausibility enforcement
ANATOMICAL_ANGLE_LIMITS_DEG = {
    "knee_flexion": (0.0, 150.0),     # 0=straight, 150=deep squat
    "elbow_flexion": (0.0, 150.0),    # 0=straight, 150=fully bent
    "neck_bend": (0.0, 65.0),         # deviation of chest->head from pelvis->chest
    "hip_flexion": (-30.0, 145.0),    # extension(-30) to deep flexion(145)
}


def default_bone_lengths(height_m=1.70, proportion_jitter=None):
    """Return 14 anatomical bone lengths (meters) for standing stature `height_m`."""
    h = float(np.clip(height_m, 1.30, 2.15))
    bones = BONE_LENGTH_RATIOS * h
    if proportion_jitter is not None:
        j = np.asarray(proportion_jitter, dtype=np.float64).reshape(SKEL15_NUM_BONES)
        bones = bones * np.clip(j, 0.85, 1.15)
        # Keep bilateral symmetry in bone lengths
        for l_bi, r_bi in ((2, 5), (3, 6), (4, 7), (8, 11), (9, 12), (10, 13)):
            avg = 0.5 * (bones[l_bi] + bones[r_bi])
            bones[l_bi] = avg
            bones[r_bi] = avg
    return bones


def spine_mid_from_joints(joints):
    """Virtual `spine_mid` landmark = 0.5 * (pelvis + chest)."""
    j = np.asarray(joints, dtype=np.float64)
    return 0.5 * (j[..., 0, :] + j[..., 1, :])


def compute_bone_lengths(joints):
    """Compute the 14 bone segment lengths for (..., 15, 3) joint coordinates."""
    j = np.asarray(joints, dtype=np.float64)
    p_idx = [b[0] for b in SKEL15_BONES]
    c_idx = [b[1] for b in SKEL15_BONES]
    diff = j[..., c_idx, :] - j[..., p_idx, :]
    return np.linalg.norm(diff, axis=-1)


def bone_length_violation_stats(joints, ref_bones, rel_tol=0.05):
    """Measure relative bone-length errors and violation rate against `ref_bones`."""
    cur = compute_bone_lengths(joints)
    ref = np.asarray(ref_bones, dtype=np.float64)
    rel_err = np.abs(cur - ref) / np.maximum(ref, 1e-6)
    return {
        "mean_rel_err": float(np.mean(rel_err)),
        "max_rel_err": float(np.max(rel_err)),
        "violation_rate": float(np.mean(rel_err > float(rel_tol))),
    }


def joints_to_skeleton_3d(joints, precision=4):
    """Convert (15, 3) world-leveled joints to 28-vertex t.skeleton_3d list for :8896 WebUI.

    Returns 28 endpoints [[x, y, z], ...] forming 14 THREE.LineSegments pairs.
    """
    j = np.asarray(joints, dtype=np.float64)
    if j.shape != (SKEL15_NUM_JOINTS, 3):
        raise ValueError("expected joints shape (15, 3), got {}".format(j.shape))
    if not np.isfinite(j).all():
        raise ValueError("joints contain NaN or Inf")
    out = []
    for p_idx, c_idx in SKEL15_BONES:
        p = j[p_idx]
        c = j[c_idx]
        out.append([round(float(p[0]), precision), round(float(p[1]), precision), round(float(p[2]), precision)])
        out.append([round(float(c[0]), precision), round(float(c[1]), precision), round(float(c[2]), precision)])
    return out


def validate_skeleton_3d(skel_3d):
    """Verify compatibility with firmware/esp32s3_human/web/vendor/human_s3_3d.js line 643."""
    if not isinstance(skel_3d, list) or len(skel_3d) != 2 * SKEL15_NUM_BONES:
        return False, "expected list of 28 [x, y, z] vertices"
    for idx, pt in enumerate(skel_3d):
        if not isinstance(pt, (list, tuple)) or len(pt) != 3:
            return False, "vertex {} is not length-3".format(idx)
        for v in pt:
            if not isinstance(v, (int, float)) or not math.isfinite(float(v)):
                return False, "vertex {} contains non-finite value".format(idx)
    return True, "ok"


def build_normalized_adjacency():
    """Return symmetric normalized graph adjacency A_hat (15, 15) for Lite-STGCN."""
    adj = np.eye(SKEL15_NUM_JOINTS, dtype=np.float32)
    for p, c in SKEL15_BONES:
        adj[p, c] = 1.0
        adj[c, p] = 1.0
    deg = np.sum(adj, axis=1)
    d_inv_sqrt = np.power(np.maximum(deg, 1e-6), -0.5)
    return (d_inv_sqrt[:, None] * adj * d_inv_sqrt[None, :]).astype(np.float32)


def _rot_z(yaw):
    c, s = math.cos(yaw), math.sin(yaw)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)


def _rot_y(pitch):
    # Positive pitch tilts +Z forward toward +X
    c, s = math.cos(pitch), math.sin(pitch)
    return np.array([[c, 0.0, s], [0.0, 1.0, 0.0], [-s, 0.0, c]], dtype=np.float64)


def _rot_x(roll):
    # Positive roll tilts +Z toward -Y (right side)
    c, s = math.cos(roll), math.sin(roll)
    return np.array([[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]], dtype=np.float64)


def _unit(v, fallback):
    n = float(np.linalg.norm(v))
    if not math.isfinite(n) or n < 1e-8:
        return np.asarray(fallback, dtype=np.float64).copy()
    return v / n


def fk_from_pose_params(
    root_xyz,
    yaw_rad,
    bone_lengths,
    *,
    torso_pitch=0.0,
    torso_roll=0.0,
    head_pitch=0.0,
    l_hip_pitch=0.0,
    l_hip_abduct=0.04,
    l_knee_flex=0.05,
    r_hip_pitch=0.0,
    r_hip_abduct=0.04,
    r_knee_flex=0.05,
    l_sh_pitch=0.08,
    l_sh_abduct=0.14,
    l_elbow_flex=0.18,
    r_sh_pitch=0.08,
    r_sh_abduct=0.14,
    r_elbow_flex=0.18,
    pelvis_pitch=0.0,
    pelvis_roll=0.0,
    ground_snap=False,
):
    """Exact Forward Kinematics producing 15 joints with exact `bone_lengths`.

    Body local frame before world yaw: +X forward, +Y left, +Z up.
    - `torso_pitch > 0`: lean forward; `< 0`: lean backward.
    - `torso_roll > 0`: lean right (-Y); `< 0`: lean left (+Y).
    - `hip_pitch > 0`: thigh swings forward (+X) & up.
    - `knee_flex > 0`: shin bends backward relative to thigh.
    - `sh_pitch > 0`: upper arm swings forward (+X); `sh_abduct > 0`: arm raises outward.
    - `elbow_flex > 0`: forearm bends forward/upward relative to upper arm.
    """
    b = np.asarray(bone_lengths, dtype=np.float64)
    j_loc = np.zeros((SKEL15_NUM_JOINTS, 3), dtype=np.float64)

    # Pelvis orientation (used for hip line and lying rotations)
    r_pelvis = _rot_y(pelvis_pitch) @ _rot_x(pelvis_roll)
    r_torso = _rot_y(torso_pitch) @ _rot_x(torso_roll)

    # 0: pelvis at local origin
    j_loc[0] = 0.0
    # 1: chest
    spine_dir = r_torso @ np.array([0.0, 0.0, 1.0])
    j_loc[1] = j_loc[0] + b[0] * spine_dir
    # 2: head
    r_head = _rot_y(torso_pitch + head_pitch) @ _rot_x(torso_roll)
    j_loc[2] = j_loc[1] + b[1] * (r_head @ np.array([0.0, 0.0, 1.0]))

    # Shoulders along torso left/right axis
    left_torso = r_torso @ np.array([0.0, 1.0, 0.0])
    j_loc[3] = j_loc[1] + b[2] * left_torso
    j_loc[6] = j_loc[1] - b[5] * left_torso

    # Arms attached cleanly in torso frame: sh_p=0 hangs along -torso_up (toward hips).
    # Positive sh_p swings arm forward (+X_torso); sh_a abducts outward (+Y_torso/-Y_torso).
    def _arm(sh_pos, b_upper, b_fore, side_sign, sh_p, sh_a, el_f):
        r_u = r_torso @ _rot_y(-sh_p) @ _rot_x(side_sign * sh_a)
        u_dir = r_u @ np.array([0.0, 0.0, -1.0])
        elbow = sh_pos + b_upper * u_dir
        # Forearm flexes forward (+X in arm plane)
        r_f = r_u @ _rot_y(-el_f)
        f_dir = r_f @ np.array([0.0, 0.0, -1.0])
        wrist = elbow + b_fore * f_dir
        return elbow, wrist

    j_loc[4], j_loc[5] = _arm(j_loc[3], b[3], b[4], +1.0, l_sh_pitch, l_sh_abduct, l_elbow_flex)
    j_loc[7], j_loc[8] = _arm(j_loc[6], b[6], b[7], -1.0, r_sh_pitch, r_sh_abduct, r_elbow_flex)

    # Hips along pelvis left/right axis
    left_pelvis = r_pelvis @ np.array([0.0, 1.0, 0.0])
    down_pelvis = r_pelvis @ np.array([0.0, 0.0, -1.0])
    hip_vec_l = _unit(left_pelvis + 0.22 * down_pelvis, [0.0, 1.0, -0.2])
    hip_vec_r = _unit(-left_pelvis + 0.22 * down_pelvis, [0.0, -1.0, -0.2])
    j_loc[9] = j_loc[0] + b[8] * hip_vec_l
    j_loc[12] = j_loc[0] + b[11] * hip_vec_r

    # Legs: default leg hangs along -Z in pelvis frame
    def _leg(hip_pos, b_thigh, b_shin, side_sign, h_p, h_a, k_f):
        # Positive hip pitch swings thigh forward (+X) -> rotate around Y by -h_p
        r_th = r_pelvis @ _rot_y(-h_p) @ _rot_x(side_sign * h_a)
        th_dir = r_th @ np.array([0.0, 0.0, -1.0])
        knee = hip_pos + b_thigh * th_dir
        # Positive knee flex bends shin backward (-X) -> rotate around Y by +k_f
        r_sh = r_th @ _rot_y(k_f)
        sh_dir = r_sh @ np.array([0.0, 0.0, -1.0])
        ankle = knee + b_shin * sh_dir
        return knee, ankle

    j_loc[10], j_loc[11] = _leg(j_loc[9], b[9], b[10], +1.0, l_hip_pitch, l_hip_abduct, l_knee_flex)
    j_loc[13], j_loc[14] = _leg(j_loc[12], b[12], b[13], -1.0, r_hip_pitch, r_hip_abduct, r_knee_flex)

    # Rotate by world yaw and translate
    r_yaw = _rot_z(yaw_rad)
    j_world = (j_loc @ r_yaw.T) + np.asarray(root_xyz, dtype=np.float64).reshape(1, 3)

    if ground_snap:
        # Align skeleton onto floor z=0 so lowest joint rests exactly on its physical clearance
        penetration = JOINT_GROUND_CLEARANCE_M - j_world[:, 2]
        shift_z = float(np.max(penetration))
        j_world[:, 2] += shift_z
    return j_world


def compute_pose_kinematics(joints):
    """Extract position-invariant anatomical angles & heights from (15, 3) joints.

    Uses pure scalar float math (10x faster than small-vector NumPy dispatch, <1e-13 diff).
    """
    j = np.asarray(joints, dtype=np.float64).tolist()
    j0, j1, j2 = j[0], j[1], j[2]
    j3, j4, j5 = j[3], j[4], j[5]
    j6, j7, j8 = j[6], j[7], j[8]
    j9, j10, j11 = j[9], j[10], j[11]
    j12, j13, j14 = j[12], j[13], j[14]

    sx = j1[0] - j0[0]
    sy = j1[1] - j0[1]
    sz = j1[2] - j0[2]
    spine_n = math.sqrt(sx * sx + sy * sy + sz * sz)
    if spine_n < 1e-6:
        spine_n = 1e-6
    cos_sp = sz / spine_n
    if cos_sp > 1.0:
        cos_sp = 1.0
    elif cos_sp < -1.0:
        cos_sp = -1.0
    # Torso tilt from vertical +Z (0 deg = upright, 90 deg = horizontal)
    torso_tilt_deg = math.degrees(math.acos(cos_sp))

    def _flex_deg(a, b, c):
        v1x = b[0] - a[0]
        v1y = b[1] - a[1]
        v1z = b[2] - a[2]
        v2x = c[0] - b[0]
        v2y = c[1] - b[1]
        v2z = c[2] - b[2]
        n1 = math.sqrt(v1x * v1x + v1y * v1y + v1z * v1z)
        n2 = math.sqrt(v2x * v2x + v2y * v2y + v2z * v2z)
        if n1 < 1e-6:
            n1 = 1e-6
        if n2 < 1e-6:
            n2 = 1e-6
        ca = (v1x * v2x + v1y * v2y + v1z * v2z) / (n1 * n2)
        if ca > 1.0:
            ca = 1.0
        elif ca < -1.0:
            ca = -1.0
        return math.degrees(math.acos(ca))

    l_hip_flex = _flex_deg(j1, j9, j10)
    r_hip_flex = _flex_deg(j1, j12, j13)
    l_knee_flex = _flex_deg(j9, j10, j11)
    r_knee_flex = _flex_deg(j12, j13, j14)
    l_elbow_flex = _flex_deg(j3, j4, j5)
    r_elbow_flex = _flex_deg(j6, j7, j8)

    head_z = float(j2[2])
    chest_z = float(j1[2])
    pelvis_z = float(j0[2])
    ankle_z = 0.5 * (j11[2] + j14[2])
    knee_z = 0.5 * (j10[2] + j13[2])
    wrist_z = 0.5 * (j5[2] + j8[2])

    # Rotation-invariant horizontal Euclidean diameter & vertical span of 15 joints
    max_d2 = 0.0
    z_min = j0[2]
    z_max = j0[2]
    for a_i in range(15):
        pa = j[a_i]
        za = pa[2]
        if za < z_min:
            z_min = za
        if za > z_max:
            z_max = za
        xa = pa[0]
        ya = pa[1]
        for b_i in range(a_i + 1, 15):
            pb = j[b_i]
            dx = xa - pb[0]
            dy = ya - pb[1]
            d2 = dx * dx + dy * dy
            if d2 > max_d2:
                max_d2 = d2
    xy_span = math.sqrt(max_d2)
    z_span = z_max - z_min

    return {
        "torso_tilt_deg": torso_tilt_deg,
        "l_hip_flex_deg": l_hip_flex,
        "r_hip_flex_deg": r_hip_flex,
        "l_knee_flex_deg": l_knee_flex,
        "r_knee_flex_deg": r_knee_flex,
        "l_elbow_flex_deg": l_elbow_flex,
        "r_elbow_flex_deg": r_elbow_flex,
        "head_z_m": head_z,
        "chest_z_m": chest_z,
        "pelvis_z_m": pelvis_z,
        "knee_z_m": knee_z,
        "ankle_z_m": ankle_z,
        "wrist_z_m": wrist_z,
        "head_pelvis_dz_m": head_z - pelvis_z,
        "chest_pelvis_dz_m": chest_z - pelvis_z,
        "xy_span_m": xy_span,
        "z_span_m": z_span,
        "aspect_z_xy": z_span / max(xy_span, 0.15),
    }


# Canonical posture prototype dictionary (for SkeletonMemoryBank multi-hypothesis init)
POSE_PROTOTYPE_SPECS = {
    "stand": dict(
        torso_pitch=0.04, torso_roll=0.0, head_pitch=0.0,
        l_hip_pitch=0.03, r_hip_pitch=0.03, l_knee_flex=0.06, r_knee_flex=0.06,
        l_sh_pitch=0.06, r_sh_pitch=0.06, l_sh_abduct=0.14, r_sh_abduct=0.14,
        l_elbow_flex=0.20, r_elbow_flex=0.20, pelvis_pitch=0.0, pelvis_roll=0.0,
    ),
    "walk": dict(
        torso_pitch=0.08, torso_roll=0.0, head_pitch=-0.02,
        l_hip_pitch=0.35, r_hip_pitch=-0.22, l_knee_flex=0.22, r_knee_flex=0.32,
        l_sh_pitch=-0.25, r_sh_pitch=0.32, l_sh_abduct=0.14, r_sh_abduct=0.14,
        l_elbow_flex=0.35, r_elbow_flex=0.42, pelvis_pitch=0.02, pelvis_roll=0.0,
    ),
    "bend": dict(
        torso_pitch=1.22, torso_roll=0.0, head_pitch=-0.25,
        l_hip_pitch=0.25, r_hip_pitch=0.20, l_knee_flex=0.38, r_knee_flex=0.35,
        l_sh_pitch=0.95, r_sh_pitch=0.95, l_sh_abduct=0.10, r_sh_abduct=0.10,
        l_elbow_flex=0.25, r_elbow_flex=0.25, pelvis_pitch=0.15, pelvis_roll=0.0,
    ),
    "squat": dict(
        torso_pitch=0.52, torso_roll=0.0, head_pitch=-0.15,
        l_hip_pitch=1.55, r_hip_pitch=1.55, l_knee_flex=2.15, r_knee_flex=2.15,
        l_sh_pitch=0.55, r_sh_pitch=0.55, l_sh_abduct=0.18, r_sh_abduct=0.18,
        l_elbow_flex=0.65, r_elbow_flex=0.65, pelvis_pitch=0.15, pelvis_roll=0.0,
    ),
    "sit": dict(
        torso_pitch=0.12, torso_roll=0.0, head_pitch=0.0,
        l_hip_pitch=1.45, r_hip_pitch=1.45, l_knee_flex=1.50, r_knee_flex=1.50,
        l_sh_pitch=0.40, r_sh_pitch=0.40, l_sh_abduct=0.16, r_sh_abduct=0.16,
        l_elbow_flex=0.85, r_elbow_flex=0.85, pelvis_pitch=0.05, pelvis_roll=0.0,
    ),
    "lying_supine": dict(
        torso_pitch=-1.52, torso_roll=0.0, head_pitch=0.08,
        l_hip_pitch=0.10, r_hip_pitch=0.14, l_knee_flex=0.20, r_knee_flex=0.24,
        l_sh_pitch=0.08, r_sh_pitch=0.08, l_sh_abduct=0.36, r_sh_abduct=0.36,
        l_elbow_flex=0.22, r_elbow_flex=0.22, pelvis_pitch=-1.50, pelvis_roll=0.0,
    ),
    "lying_prone": dict(
        torso_pitch=1.52, torso_roll=0.0, head_pitch=-0.10,
        l_hip_pitch=-0.05, r_hip_pitch=-0.08, l_knee_flex=0.18, r_knee_flex=0.16,
        l_sh_pitch=-0.08, r_sh_pitch=-0.08, l_sh_abduct=0.42, r_sh_abduct=0.42,
        l_elbow_flex=0.20, r_elbow_flex=0.20, pelvis_pitch=1.50, pelvis_roll=0.0,
    ),
    "lying_side": dict(
        torso_pitch=0.05, torso_roll=1.48, head_pitch=0.0,
        l_hip_pitch=0.45, r_hip_pitch=0.35, l_knee_flex=0.72, r_knee_flex=0.62,
        l_sh_pitch=0.32, r_sh_pitch=0.22, l_sh_abduct=0.20, r_sh_abduct=0.14,
        l_elbow_flex=0.55, r_elbow_flex=0.45, pelvis_pitch=0.05, pelvis_roll=1.48,
    ),
}


def build_prototype_pose(name, root_xy, yaw_rad, bone_lengths):
    """Instantiate a grounded SKEL15 prototype pose at horizontal `root_xy` and `yaw_rad`."""
    spec = POSE_PROTOTYPE_SPECS[name]
    root = np.array([float(root_xy[0]), float(root_xy[1]), 0.90], dtype=np.float64)
    return fk_from_pose_params(root, yaw_rad, bone_lengths, ground_snap=True, **spec)
