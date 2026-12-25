"""Pure-physics Macro-Body Pose estimator for single-view IFW192S 3D human voxels.

Instead of hallucinating occluded thin limbs (wrists/elbows/ankles) from a single
LiDAR viewpoint, this module estimates ONLY high-confidence directly observable
3D physical quantities from each locked track's world-frame human voxel cloud:

  1. 3-Part Measured Anchors (`head_xyz`, `torso_xyz`, `base_xyz`) partitioned
     along the temporally-oriented principal body axis (seamless from 0 deg
     upright through 45 deg bend to 90 deg flat lying).
  2. 3D PCA Oriented Body Ellipsoid (`axis_vec`, `tilt_deg`, `tilt_vel_dps`,
     `ellipsoid_radii`, `ellipsoid_quat`, `elongation`, `planarity`, `sphericity`)
     with anti-180-deg flip tracking.
  3. Individual Standing Height Memory (`locked_height_m`, `height_locked`,
     `height_ratio`, `torso_ratio`, `span_ratio`, `floor_contact_ratio`) with
     FOV-edge truncation protection.
  4. Zero-training interpretable physical posture classification (`upright`,
     `bend_forward`, `sit_squat`, `lying_low`) and angular-collapse score.

Hard boundaries:
  - Strictly read-only sidecar: NEVER modifies C++17 fall_state / fall_reason.
  - confirmed_enabled=False, semantic_truth='UNKNOWN', rk3588_board_latency_ms='UNKNOWN'.
  - Pure Python 3.8.10+ stdlib + NumPy 1.17.4+ (zero torch/sklearn/scipy).
"""
import base64
from collections import deque
import math
import threading
import time

import numpy as np

MACRO_POSTURE_LABELS = ("upright", "bend_forward", "sit_squat", "lying_low", "unknown")


def map_macro_posture_to_3class(posture_label):
    """Map 4-class (+ unknown) physical macro posture into unified 3-class display posture."""
    if posture_label == "lying_low":
        return "low_on_floor"
    if posture_label in ("bend_forward", "sit_squat"):
        return "sit_squat_bend"
    if posture_label == "upright":
        return "upright"
    return None


def _horiz_pca_spans(d, cov):
    """Rotation-invariant 2D horizontal (XY) PCA major/minor 90% spans perpendicular to gravity +Z."""
    cxx = float(cov[0, 0])
    cxy = float(cov[0, 1])
    cyy = float(cov[1, 1])
    diff = cxx - cyy
    disc = math.hypot(diff, 2.0 * cxy)
    lam1 = max(1e-6, 0.5 * (cxx + cyy + disc))
    if disc < 1e-10:
        ux, uy = 1.0, 0.0
    elif abs(cxy) >= 1e-10:
        if cxx >= cyy:
            vx, vy = lam1 - cyy, cxy
        else:
            vx, vy = cxy, lam1 - cxx
        vn = math.hypot(vx, vy)
        if vn > 1e-10:
            ux, uy = vx / vn, vy / vn
        else:
            ux, uy = 1.0, 0.0
    else:
        ux, uy = (1.0, 0.0) if cxx >= cyy else (0.0, 1.0)

    p_maj = np.sort(d[:, 0] * ux + d[:, 1] * uy)
    p_min = np.sort(-d[:, 0] * uy + d[:, 1] * ux)
    n = len(p_maj)
    i05 = int(0.05 * (n - 1))
    i95 = int(0.95 * (n - 1))
    h_maj_span = max(0.0, float(p_maj[i95] - p_maj[i05]))
    h_min_span = max(0.0, float(p_min[i95] - p_min[i05]))
    return h_maj_span, h_min_span


def _border_contact_flags(box_rc):
    """Return (touch_lr, touch_top, touch_bot) for IFW192S 256x192 active range-image bounds."""
    if box_rc is None or len(box_rc) < 4:
        return False, False, False
    c0, r0, c1, r1 = int(box_rc[0]), int(box_rc[1]), int(box_rc[2]), int(box_rc[3])
    # Active IFW192S columns begin around col 8..10; margin <=12 / >=247 catches active FOV edge
    touch_lr = (c0 <= 12) or (c1 >= 247)
    touch_top = r0 <= 4
    touch_bot = r1 >= 187
    return touch_lr, touch_top, touch_bot


def _rotmat_to_quat_xyzw(R):
    """Convert a right-handed 3x3 rotation matrix to unit quaternion [qx, qy, qz, qw]."""
    m00, m01, m02 = float(R[0, 0]), float(R[0, 1]), float(R[0, 2])
    m10, m11, m12 = float(R[1, 0]), float(R[1, 1]), float(R[1, 2])
    m20, m21, m22 = float(R[2, 0]), float(R[2, 1]), float(R[2, 2])
    tr = m00 + m11 + m22
    if tr > 0.0:
        s = math.sqrt(tr + 1.0) * 2.0
        qw = 0.25 * s
        qx = (m21 - m12) / s
        qy = (m02 - m20) / s
        qz = (m10 - m01) / s
    elif m00 > m11 and m00 > m22:
        s = math.sqrt(max(1e-12, 1.0 + m00 - m11 - m22)) * 2.0
        qw = (m21 - m12) / s
        qx = 0.25 * s
        qy = (m01 + m10) / s
        qz = (m02 + m20) / s
    elif m11 > m22:
        s = math.sqrt(max(1e-12, 1.0 + m11 - m00 - m22)) * 2.0
        qw = (m02 - m20) / s
        qx = (m01 + m10) / s
        qy = 0.25 * s
        qz = (m12 + m21) / s
    else:
        s = math.sqrt(max(1e-12, 1.0 + m22 - m00 - m11)) * 2.0
        qw = (m10 - m01) / s
        qx = (m02 + m20) / s
        qy = (m12 + m21) / s
        qz = 0.25 * s
    norm = math.sqrt(qx * qx + qy * qy + qz * qz + qw * qw)
    if norm < 1e-12:
        return [0.0, 0.0, 0.0, 1.0]
    inv = 1.0 / norm
    return [qx * inv, qy * inv, qz * inv, qw * inv]


def _is_fov_edge_truncated(box_rc, vox_count, prev_vox_count):
    """Detect IFW192S 256x192 FOV-border clipping so partial exits never corrupt height memory."""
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


def _unit_vec(v, fallback):
    n = float(math.sqrt(float(v[0]) * float(v[0]) + float(v[1]) * float(v[1]) + float(v[2]) * float(v[2])))
    if n < 1e-9 or not math.isfinite(n):
        return np.array(fallback, dtype=np.float64)
    return v / n


class _MacroTrackState:
    """Per-track causal state for height memory, anti-flip axis tracking, and kinematics."""

    def __init__(self, default_height_m=1.70):
        self.default_height_m = float(default_height_m)
        self.upright_heights = deque(maxlen=32)
        self.higher_upright_buf = deque(maxlen=6)
        self.locked_height_m = float(default_height_m)
        self.height_locked = False
        self.max_seen_z95 = 0.0
        self.prev_stamp_s = None
        self.prev_vox_count = None
        self.prev_v1 = None
        self.prev_v2 = None
        self.prev_head = None
        self.prev_torso = None
        self.prev_base = None
        self.prev_tilt_deg = None
        # Reliable full-body observation memory for progressive truncation detection (P0)
        self.full_vox_hist = deque(maxlen=16)
        self.full_extent_hist = deque(maxlen=16)
        # Causal history of (stamp_s, tilt_deg, z95, floor_ratio) over ~2.5 s
        self.hist = deque(maxlen=30)

    def reset_temporal(self):
        self.prev_stamp_s = None
        self.prev_vox_count = None
        self.prev_v1 = None
        self.prev_v2 = None
        self.prev_head = None
        self.prev_torso = None
        self.prev_base = None
        self.prev_tilt_deg = None
        self.higher_upright_buf.clear()
        self.hist.clear()

    def reset_identity(self):
        """Full reset on long disappearance / potential track ID reuse."""
        self.reset_temporal()
        self.upright_heights.clear()
        self.locked_height_m = float(self.default_height_m)
        self.height_locked = False
        self.max_seen_z95 = 0.0
        self.full_vox_hist.clear()
        self.full_extent_hist.clear()


class MacroBodyEstimator:
    """Bounded multi-track pure-physics macro-body pose estimator (Python 3.8 + NumPy)."""

    def __init__(
        self,
        max_tracks=24,
        max_gap_s=0.65,
        default_height_m=1.70,
        *,
        enable_p0_low_trunc=True,
        enable_p1_height_norm=True,
        id_reuse_gap_s=3.0,
    ):
        self.max_tracks = max(4, int(max_tracks))
        self.max_gap_s = float(max_gap_s)
        self.default_height_m = float(default_height_m)
        self.enable_p0_low_trunc = bool(enable_p0_low_trunc)
        self.enable_p1_height_norm = bool(enable_p1_height_norm)
        self.id_reuse_gap_s = float(id_reuse_gap_s)
        self._tracks = {}
        self._order = deque()

    def reset(self):
        self._tracks.clear()
        self._order.clear()

    def drop_track(self, track_id):
        key = str(track_id)
        self._tracks.pop(key, None)

    def prune_missing(self, active_ids):
        keep = set(str(tid) for tid in active_ids)
        for key in list(self._tracks.keys()):
            if key not in keep:
                self._tracks.pop(key, None)
        if len(self._order) > self.max_tracks * 2:
            self._order = deque(k for k in self._order if k in self._tracks)

    def _get_state(self, track_id):
        key = str(track_id)
        st = self._tracks.get(key)
        if st is None:
            while len(self._tracks) >= self.max_tracks and self._order:
                old = self._order.popleft()
                self._tracks.pop(old, None)
            st = _MacroTrackState(default_height_m=self.default_height_m)
            self._tracks[key] = st
            self._order.append(key)
        return st

    def step_track(self, track_id, xyz, stamp_s, *, box_rc=None, track_height_m=None):
        """Estimate macro-body anchors, principal axis, 3D ellipsoid, and physical posture."""
        arr = np.asarray(xyz, dtype=np.float64)
        if arr.ndim != 2 or arr.shape[1] < 3 or arr.shape[0] < 10:
            return None
        pts = arr[:, :3]
        if not np.isfinite(pts).all():
            pts = pts[np.isfinite(pts).all(axis=1)]
            if pts.shape[0] < 10:
                return None

        n = int(pts.shape[0])
        ts = float(stamp_s)
        st = self._get_state(track_id)

        dt = None
        if st.prev_stamp_s is not None:
            dt = ts - st.prev_stamp_s
            if dt <= 1e-4 or dt > self.max_gap_s:
                if (self.enable_p0_low_trunc or self.enable_p1_height_norm) and (dt <= 1e-4 or dt > self.id_reuse_gap_s):
                    st.reset_identity()
                else:
                    st.reset_temporal()
                dt = None

        # 1. Vertical distribution metrics (single sort on z)
        zs = np.sort(pts[:, 2])
        z05 = float(zs[int(0.05 * (n - 1))])
        z50 = float(zs[int(0.50 * (n - 1))])
        z95 = float(zs[int(0.95 * (n - 1))])
        z_max = float(zs[-1])
        vspan = max(0.0, z95 - z05)
        # Guard against un-leveled frames (before ground plane offset converges, z05 < -0.25 m)
        unleveled = z05 < -0.25
        eff_z95 = vspan if unleveled else z95
        eff_cz = (float(pts[:, 2].mean()) - z05) if unleveled else float(pts[:, 2].mean())
        floor_cnt = int(np.searchsorted(zs, (z05 + 0.25) if unleveled else 0.25, side="right"))
        floor_ratio = float(floor_cnt) / float(n)

        x_span = float(pts[:, 0].max() - pts[:, 0].min())
        y_span = float(pts[:, 1].max() - pts[:, 1].min())
        horiz_span = max(x_span, y_span)

        # 2. 3D PCA covariance -> principal axis + oriented ellipsoid
        center = pts.mean(axis=0)
        d = pts - center
        cov = (d.T @ d) * (1.0 / float(n))
        evals, evecs = np.linalg.eigh(cov)
        l1 = max(float(evals[2]), 1e-5)
        l2 = max(float(evals[1]), 1e-5)
        l3 = max(float(evals[0]), 1e-5)
        v1 = evecs[:, 2].copy()
        v2 = evecs[:, 1].copy()

        # Rotation-invariant horizontal (XY) PCA major/minor 90% spread perpendicular to gravity +Z
        h_maj_span, h_min_span = _horiz_pca_spans(d, cov)
        hv_ratio = h_maj_span / max(vspan, 0.12)
        body_extent = max(vspan, h_maj_span)

        # Shape ratios (dimensionless, invariant to room position & yaw)
        elongation = max(0.0, min(1.0, (l1 - l2) / l1))
        planarity = max(0.0, min(1.0, (l2 - l3) / l1))
        sphericity = max(0.0, min(1.0, l3 / l1))
        axis_conf = max(0.0, min(1.0, elongation * 2.5))

        # Observability & progressive partial-loss truncation guard (P0)
        observability_ok = True
        observability_reason = "ok"
        if self.enable_p0_low_trunc:
            touch_lr, touch_top, touch_bot = _border_contact_flags(box_rc)
            touch_any = touch_lr or touch_top or touch_bot
            ref_vox = float(np.median(np.fromiter(st.full_vox_hist, dtype=np.float64))) if st.full_vox_hist else None
            ref_ext = float(np.median(np.fromiter(st.full_extent_hist, dtype=np.float64))) if st.full_extent_hist else None

            fov_truncated = False
            if n < 35 and touch_any:
                fov_truncated = True
                observability_ok = False
                observability_reason = "fov_sparse_fragment"
            elif touch_top and body_extent < 0.85:
                fov_truncated = True
                observability_ok = False
                observability_reason = "fov_top_clipped"
            elif ref_vox is not None and ref_vox >= 180.0:
                vox_ratio = float(n) / ref_vox
                ext_ratio = body_extent / max(ref_ext if ref_ext is not None else 1.20, 0.90)
                if body_extent < 0.74 and (
                    (vox_ratio <= 0.52 and touch_any)
                    or (vox_ratio <= 0.40 and ext_ratio <= 0.52)
                ):
                    fov_truncated = True
                    observability_ok = False
                    observability_reason = "fov_progressive_loss" if touch_any else "severe_occlusion_fragment"

            # Update reliable full-body baseline ONLY on complete, non-clipped observations
            if observability_ok and n >= 160 and body_extent >= 0.85 and not touch_top:
                st.full_vox_hist.append(float(n))
                st.full_extent_hist.append(float(body_extent))
        else:
            fov_truncated = _is_fov_edge_truncated(box_rc, n, st.prev_vox_count)

        # Anti-180-deg flip orientation of principal axis v1 (always base -> head)
        if abs(float(v1[2])) >= 0.30:
            if v1[2] < 0.0:
                v1 = -v1
        elif st.prev_v1 is not None:
            if float(np.dot(v1, st.prev_v1)) < 0.0:
                v1 = -v1
        else:
            # First horizontal frame without prior: orient toward the slightly higher-z end
            proj_init = d @ v1
            pos_mask = proj_init >= 0.0
            if pos_mask.any() and (~pos_mask).any():
                if float(pts[pos_mask, 2].mean()) < float(pts[~pos_mask, 2].mean()):
                    v1 = -v1
            elif v1[2] < 0.0:
                v1 = -v1

        # Raw tilt angle from vertical (0 deg = upright, 90 deg = flat horizontal)
        raw_tilt_deg = math.degrees(math.acos(max(0.0, min(1.0, abs(float(v1[2]))))))

        # Adaptive EMA smoothing of principal axis (fast response on collapse, calm on noise)
        if st.prev_v1 is not None:
            ang_step = math.degrees(math.acos(max(-1.0, min(1.0, float(np.dot(v1, st.prev_v1))))))
            if ang_step >= 12.0 and axis_conf >= 0.35:
                alpha_axis = 0.78
            elif axis_conf >= 0.45:
                alpha_axis = 0.58
            else:
                alpha_axis = 0.30
            v1_s = _unit_vec(alpha_axis * v1 + (1.0 - alpha_axis) * st.prev_v1, v1)
            # Re-check upright sign consistency after blending
            if abs(float(v1_s[2])) >= 0.35 and v1_s[2] < 0.0:
                v1_s = -v1_s
        else:
            v1_s = _unit_vec(v1, (0.0, 0.0, 1.0))

        # Orthogonalize v2 against smoothed v1_s and enforce temporal sign continuity
        v2_orth = v2 - float(np.dot(v2, v1_s)) * v1_s
        if float(np.dot(v2_orth, v2_orth)) < 1e-8:
            ref = np.array([1.0, 0.0, 0.0]) if abs(float(v1_s[0])) < 0.8 else np.array([0.0, 1.0, 0.0])
            v2_orth = np.cross(v1_s, ref)
        v2_s = _unit_vec(v2_orth, (1.0, 0.0, 0.0))
        if st.prev_v2 is not None:
            if float(np.dot(v2_s, st.prev_v2)) < 0.0:
                v2_s = -v2_s
            v2_blend = 0.50 * v2_s + 0.50 * st.prev_v2
            v2_blend = v2_blend - float(np.dot(v2_blend, v1_s)) * v1_s
            if float(np.dot(v2_blend, v2_blend)) > 1e-8:
                v2_s = _unit_vec(v2_blend, v2_s)

        # Build right-handed world basis R = [v2_s (X), v1_s (Y=principal), v3_s (Z)]
        # Using det([v2, v1, v3]) = +1 so local Y is always the body's main spine axis.
        v3_s = _unit_vec(np.cross(v2_s, v1_s), (0.0, 0.0, 1.0))
        R = np.column_stack((v2_s, v1_s, v3_s))
        if float(np.linalg.det(R)) < 0.0:
            v3_s = -v3_s
            R = np.column_stack((v2_s, v1_s, v3_s))
        ellipsoid_quat = _rotmat_to_quat_xyzw(R)

        # Ellipsoid semi-axes corresponding to [r_x (v2), r_y (v1=principal), r_z (v3)]
        r1 = max(0.14, min(1.05, 1.85 * math.sqrt(l1)))
        r2 = max(0.09, min(0.55, 1.85 * math.sqrt(l2)))
        r3 = max(0.07, min(0.45, 1.85 * math.sqrt(l3)))
        ellipsoid_radii = [round(r2, 4), round(r1, 4), round(r3, 4)]

        tilt_deg = math.degrees(math.acos(max(0.0, min(1.0, abs(float(v1_s[2]))))))

        # 3. 3-Part Measured Anchors along temporally-oriented principal axis v1_s
        proj = d @ v1_s
        p_ord = np.argsort(proj)
        k_head = max(3, int(round(0.15 * n)))
        k_base = max(3, int(round(0.20 * n)))
        t_lo = int(0.30 * n)
        t_hi = max(t_lo + 3, int(0.75 * n))
        t_hi = min(n, t_hi)

        head_raw = pts[p_ord[-k_head:]].mean(axis=0)
        torso_raw = pts[p_ord[t_lo:t_hi]].mean(axis=0)
        base_raw = pts[p_ord[:k_base]].mean(axis=0)

        if st.prev_head is not None and st.prev_torso is not None and st.prev_base is not None:
            disp = float(np.linalg.norm(torso_raw - st.prev_torso))
            a_pos = 0.72 if disp >= 0.08 else 0.50
            head_xyz = a_pos * head_raw + (1.0 - a_pos) * st.prev_head
            torso_xyz = a_pos * torso_raw + (1.0 - a_pos) * st.prev_torso
            base_xyz = a_pos * base_raw + (1.0 - a_pos) * st.prev_base
        else:
            head_xyz, torso_xyz, base_xyz = head_raw, torso_raw, base_raw

        # 4. Individual Standing Height Memory (P1: non-shrinking, outlier-resistant, sit-start safe)
        eff_z50 = (z50 - z05) if unleveled else z50
        z50_over_z95 = eff_z50 / max(eff_z95, 0.10)
        cz_over_z95 = eff_cz / max(eff_z95, 0.10)
        # Scale-invariant vertical mass distribution: seated/squatting concentrates mass in thighs/hips (lower z50/z95)
        mass_low_sit = (z50_over_z95 < 0.50) or (z50_over_z95 < 0.525 and hv_ratio > 0.36)

        if self.enable_p1_height_norm:
            # Eligible ONLY on reliably leveled, non-truncated, vertically elongated standing frames
            upright_sample_ok = (
                observability_ok
                and (not fov_truncated)
                and (not unleveled)
                and (not mass_low_sit)
                and (z05 <= 0.45)
                and (n >= 80)
                and (tilt_deg <= 18.0)
                and (raw_tilt_deg <= 22.0)
                and (elongation >= 0.72)
                and (hv_ratio <= 0.54)
                and (vspan >= 0.85)
                and (1.15 <= eff_z95 <= 2.20)
            )
            if upright_sample_ok:
                if st.height_locked:
                    # Compatible standing samples maintain robust median; lower crouch samples (<0.92*H0)
                    # are rejected so prolonged sitting/squatting never shrinks locked_height_m.
                    if 0.92 * st.locked_height_m <= eff_z95 <= 1.08 * st.locked_height_m:
                        st.upright_heights.append(eff_z95)
                        st.locked_height_m = float(np.median(np.fromiter(st.upright_heights, dtype=np.float64)))
                        st.higher_upright_buf.clear()
                    elif eff_z95 > 1.08 * st.locked_height_m:
                        # Sustained taller standing (e.g., sit-start -> stand-up): need 3 frames if locked low (<1.50m),
                        # or 6 frames if already at adult standing height (prevents brief arm-raise inflation).
                        req_up = 3 if st.locked_height_m < 1.50 else 6
                        st.higher_upright_buf.append(eff_z95)
                        if len(st.higher_upright_buf) >= req_up:
                            st.upright_heights.clear()
                            st.upright_heights.extend(st.higher_upright_buf)
                            st.locked_height_m = float(np.median(np.fromiter(st.upright_heights, dtype=np.float64)))
                            st.higher_upright_buf.clear()
                    else:
                        st.higher_upright_buf.clear()
                else:
                    if st.upright_heights:
                        cur_ref = float(np.median(np.fromiter(st.upright_heights, dtype=np.float64)))
                        if eff_z95 > 1.12 * cur_ref:
                            st.higher_upright_buf.append(eff_z95)
                            if len(st.higher_upright_buf) >= 3:
                                st.upright_heights.clear()
                                st.upright_heights.extend(st.higher_upright_buf)
                                st.locked_height_m = float(np.median(np.fromiter(st.upright_heights, dtype=np.float64)))
                                st.higher_upright_buf.clear()
                        elif eff_z95 >= 0.90 * cur_ref:
                            st.upright_heights.append(eff_z95)
                            st.locked_height_m = float(np.median(np.fromiter(st.upright_heights, dtype=np.float64)))
                            st.higher_upright_buf.clear()
                        else:
                            st.higher_upright_buf.clear()
                    else:
                        st.upright_heights.append(eff_z95)
                        st.locked_height_m = float(eff_z95)

                    if len(st.upright_heights) >= 4:
                        st.locked_height_m = float(np.median(np.fromiter(st.upright_heights, dtype=np.float64)))
                        st.height_locked = True
            else:
                st.higher_upright_buf.clear()
        else:
            eff_h_obs = max(eff_z95, float(track_height_m) if track_height_m is not None else 0.0)
            if not fov_truncated and eff_h_obs > st.max_seen_z95 and eff_h_obs <= 2.20:
                st.max_seen_z95 = eff_h_obs
            if not fov_truncated and tilt_deg <= 24.0 and eff_z95 >= 1.15 and (unleveled or z05 <= 0.45) and n >= 40:
                st.upright_heights.append(eff_z95)
                if len(st.upright_heights) >= 4:
                    st.locked_height_m = float(np.median(np.fromiter(st.upright_heights, dtype=np.float64)))
                    st.height_locked = True
                else:
                    st.locked_height_m = max(st.default_height_m, st.max_seen_z95)
            elif not st.height_locked and st.max_seen_z95 >= 1.25:
                st.locked_height_m = st.max_seen_z95

        h_ref = max(1.15, float(st.locked_height_m)) if self.enable_p1_height_norm else max(1.20, float(st.locked_height_m))
        height_ratio = max(0.0, min(1.5, eff_z95 / h_ref))
        eff_torso_z = (float(torso_xyz[2]) - z05) if unleveled else float(torso_xyz[2])
        torso_ratio = max(0.0, min(1.5, eff_torso_z / h_ref))
        cz_ratio = max(0.0, min(1.5, eff_cz / h_ref))
        span_ratio = max(0.0, min(2.0, (h_maj_span if self.enable_p0_low_trunc else horiz_span) / h_ref))

        # 5. Causal angular velocity & collapse signature (shield history from truncated frames in P0)
        if dt is not None and st.prev_tilt_deg is not None and observability_ok:
            tilt_vel_dps = max(-360.0, min(360.0, (tilt_deg - st.prev_tilt_deg) / dt))
        else:
            tilt_vel_dps = 0.0

        if observability_ok:
            st.hist.append((ts, tilt_deg, eff_z95, floor_ratio))
            while len(st.hist) > 1 and (ts - st.hist[0][0]) > 2.2:
                st.hist.popleft()

        min_tilt_15 = tilt_deg
        max_z95_15 = eff_z95
        peak_tilt_vel_dps = max(0.0, tilt_vel_dps)
        prev_h = None
        for h_item in st.hist:
            if (ts - h_item[0]) <= 1.6:
                if h_item[1] < min_tilt_15:
                    min_tilt_15 = h_item[1]
                if h_item[2] > max_z95_15:
                    max_z95_15 = h_item[2]
                if prev_h is not None:
                    hdt = h_item[0] - prev_h[0]
                    if hdt > 1e-3:
                        vel = (h_item[1] - prev_h[1]) / hdt
                        if vel > peak_tilt_vel_dps:
                            peak_tilt_vel_dps = min(360.0, vel)
                prev_h = h_item
        tilt_delta_15 = max(0.0, tilt_deg - min_tilt_15)
        drop_15 = max(0.0, max_z95_15 - eff_z95)

        # 6. Zero-training interpretable physical posture label (read-only diagnostic)
        if self.enable_p0_low_trunc and not observability_ok:
            is_lying = False
            posture = "unknown"
        else:
            if self.enable_p0_low_trunc:
                # Separate "near ground" from "horizontally extended lying body" (yaw-invariant)
                h_ref_lie = float(st.locked_height_m) if st.height_locked else 1.50
                min_lying_hspan = max(0.76, 0.46 * h_ref_lie)
                horiz_body_extended = (h_maj_span >= min_lying_hspan) and (hv_ratio >= 1.50)
                near_floor = (vspan <= 0.74) and (eff_z95 <= 0.68) and (
                    (floor_ratio >= 0.34) or (eff_z95 <= 0.46 and eff_cz <= 0.25)
                )
                is_lying = near_floor and horiz_body_extended and (
                    (tilt_deg >= 58.0 and elongation >= 0.36)
                    or (eff_z95 <= 0.48 and floor_ratio >= 0.45 and tilt_deg >= 50.0 and hv_ratio >= 1.75)
                )
            else:
                is_lying = (vspan <= 0.78) and (
                    (eff_z95 <= 0.54 and floor_ratio >= 0.36)
                    or (tilt_deg >= 60.0 and eff_z95 <= 0.68 and floor_ratio >= 0.30 and elongation >= 0.30)
                    or (height_ratio <= 0.36 and floor_ratio >= 0.34)
                )

            if is_lying:
                posture = "lying_low"
            elif (
                (tilt_deg >= 24.0 and elongation >= 0.24)
                if self.enable_p0_low_trunc
                else (24.0 <= tilt_deg < 66.0 and elongation >= 0.24)
            ):
                if self.enable_p0_low_trunc and (eff_z95 < 0.65 or tilt_deg >= 66.0):
                    posture = "sit_squat"
                else:
                    posture = "bend_forward"
            elif self.enable_p1_height_norm:
                # Scale-normalized sit/squat vs upright (zero hardcoded eff_cz < 0.80 / eff_z95 < 1.32 veto)
                # Uses dimensionless vertical mass distribution (z50/z95) + shape (hv, elongation) + relative height.
                # When leveled and legs are occluded behind furniture (z05 > 0.45m), floor-to-crown height
                # (eff_z95 - 0.15) reflects true standing height rather than only visible upper-body vspan.
                eff_vert_for_shape = max(vspan, eff_z95 - 0.15) if (not unleveled and z05 > 0.45) else vspan
                shape_hv = h_maj_span / max(eff_vert_for_shape, 0.12)
                # A ramrod-straight slender vertical column (hv<=0.36, elo>=0.86, z50/z95>=0.56, vspan>=1.0m)
                # is upright even if crown z95 dips slightly near upper FOV edge (height_ratio ~0.75-0.80).
                slender_vertical_upright = (
                    (not mass_low_sit)
                    and (tilt_deg <= 12.0)
                    and (shape_hv <= 0.36)
                    and (elongation >= 0.86)
                    and (z50_over_z95 >= 0.56)
                    and (vspan >= 1.00)
                )
                if st.height_locked:
                    is_sit_squat = (
                        (height_ratio < 0.74)
                        or (height_ratio < 0.81 and not slender_vertical_upright)
                        or (
                            height_ratio < 0.86
                            and (mass_low_sit or shape_hv > 0.52 or elongation < 0.72 or torso_ratio < 0.48)
                        )
                        or (mass_low_sit and (height_ratio < 0.92 or shape_hv > 0.42))
                        or (shape_hv > 0.58 and elongation < 0.74)
                    )
                else:
                    # Before standing height is measured, judge by scale-free vertical slenderness & mass ratio
                    tall_upright_span = (not mass_low_sit) and (eff_vert_for_shape >= 1.25) and (eff_z95 >= 1.48) and (shape_hv <= 0.56)
                    is_sit_squat = (
                        (eff_z95 < 1.15)
                        or mass_low_sit
                        or (shape_hv > 0.54)
                        or (elongation < 0.72 and not tall_upright_span)
                        or (eff_vert_for_shape < 0.88 and eff_z95 < 1.30)
                    )
                posture = "sit_squat" if is_sit_squat else "upright"
            elif height_ratio < 0.84 or eff_z95 < 1.32 or eff_cz < 0.80 or (elongation < 0.76 and eff_z95 < 1.48):
                posture = "sit_squat"
            else:
                posture = "upright"

        # Interpretable physical collapse score in [0, 1] (suppressed on FOV truncation / unobservable)
        if fov_truncated or not observability_ok:
            collapse_score = 0.0
        else:
            eff_hr_for_score = height_ratio if (st.height_locked or not self.enable_p1_height_norm) else min(1.0, eff_z95 / 1.50)
            low_term = 1.0 if is_lying else max(0.0, min(1.0, (0.70 - eff_hr_for_score) / 0.35))
            tilt_term = max(0.0, min(1.0, (tilt_deg - 25.0) / 50.0))
            dyn_term = max(
                0.0,
                min(1.0, max(tilt_delta_15 / 45.0, drop_15 / 0.75, peak_tilt_vel_dps / 95.0)),
            )
            collapse_score = round(
                max(0.0, min(1.0, 0.45 * low_term + 0.30 * tilt_term + 0.25 * dyn_term)),
                3,
            )

        # Commit causal state (shield smooth axis/tilt from truncated fragments in P0)
        st.prev_stamp_s = ts
        st.prev_vox_count = n
        if observability_ok or not self.enable_p0_low_trunc:
            st.prev_v1 = v1_s
            st.prev_v2 = v2_s
            st.prev_head = head_xyz
            st.prev_torso = torso_xyz
            st.prev_base = base_xyz
            st.prev_tilt_deg = tilt_deg

        return {
            "center_xyz": [round(float(center[0]), 4), round(float(center[1]), 4), round(float(center[2]), 4)],
            "head_xyz": [round(float(head_xyz[0]), 4), round(float(head_xyz[1]), 4), round(float(head_xyz[2]), 4)],
            "torso_xyz": [round(float(torso_xyz[0]), 4), round(float(torso_xyz[1]), 4), round(float(torso_xyz[2]), 4)],
            "base_xyz": [round(float(base_xyz[0]), 4), round(float(base_xyz[1]), 4), round(float(base_xyz[2]), 4)],
            "axis_vec": [round(float(v1_s[0]), 4), round(float(v1_s[1]), 4), round(float(v1_s[2]), 4)],
            "axis2_vec": [round(float(v2_s[0]), 4), round(float(v2_s[1]), 4), round(float(v2_s[2]), 4)],
            "axis3_vec": [round(float(v3_s[0]), 4), round(float(v3_s[1]), 4), round(float(v3_s[2]), 4)],
            "ellipsoid_radii": ellipsoid_radii,
            "ellipsoid_quat": [round(q, 5) for q in ellipsoid_quat],
            "tilt_deg": round(tilt_deg, 2),
            "raw_tilt_deg": round(raw_tilt_deg, 2),
            "tilt_vel_dps": round(tilt_vel_dps, 1),
            "peak_tilt_vel_dps": round(peak_tilt_vel_dps, 1),
            "tilt_delta_1_5s": round(tilt_delta_15, 1),
            "elongation": round(elongation, 3),
            "planarity": round(planarity, 3),
            "sphericity": round(sphericity, 3),
            "axis_confidence": round(axis_conf, 3),
            "z05_m": round(z05, 3),
            "z50_m": round(z50, 3),
            "z95_m": round(z95, 3),
            "z_max_m": round(z_max, 3),
            "horiz_span_m": round(horiz_span, 3),
            "horiz_major_span_m": round(h_maj_span, 3),
            "horiz_minor_span_m": round(h_min_span, 3),
            "hv_aspect_ratio": round(hv_ratio, 3),
            "floor_contact_ratio": round(floor_ratio, 3),
            "locked_height_m": round(float(st.locked_height_m), 3),
            "height_locked": bool(st.height_locked),
            "height_ratio": round(height_ratio, 3),
            "torso_ratio": round(torso_ratio, 3),
            "span_ratio": round(span_ratio, 3),
            "fov_truncated": bool(fov_truncated),
            "observability_ok": bool(observability_ok),
            "observability_reason": observability_reason,
            "posture_label": posture,
            "posture_3class": map_macro_posture_to_3class(posture),
            "collapse_score": collapse_score,
            "voxel_count": n,
        }


class MacroBodySidecar:
    """Thread-safe read-only Macro-Body Pose sidecar for RK3588 :8896 perception pipeline."""

    def __init__(
        self,
        *,
        enabled=True,
        max_tracks=24,
        max_gap_s=0.65,
        default_height_m=1.70,
        enable_p0_low_trunc=True,
        enable_p1_height_norm=True,
    ):
        self._lock = threading.Lock()
        self._enabled = bool(enabled)
        self._estimator = MacroBodyEstimator(
            max_tracks=max_tracks,
            max_gap_s=max_gap_s,
            default_height_m=default_height_m,
            enable_p0_low_trunc=enable_p0_low_trunc,
            enable_p1_height_norm=enable_p1_height_norm,
        )
        self._last_ms = 0.0
        self._last_active_bodies = 0

    @property
    def available(self):
        return True

    @property
    def enabled(self):
        with self._lock:
            return self._enabled

    def set_enabled(self, enabled):
        with self._lock:
            self._enabled = bool(enabled)
            self._estimator.reset()
            self._last_ms = 0.0
            self._last_active_bodies = 0
            return self._enabled

    def reset(self):
        with self._lock:
            self._estimator.reset()
            self._last_ms = 0.0
            self._last_active_bodies = 0

    def status_summary(self):
        with self._lock:
            return self._status_locked()

    def _status_locked(self):
        return {
            "available": True,
            "enabled": self._enabled,
            "macro_ms": self._last_ms,
            "active_bodies": self._last_active_bodies,
            "confirmed_enabled": False,
            "semantic_truth": "UNKNOWN",
            "note": "纯物理 3 锚点 + 躯干主轴倾角 + 3D 朝向椭球（零训练、只读、不改写 C++17 规则链）",
        }

    def annotate_tracks(self, tracks, stamp_s, *, decoded_voxels=None):
        """Attach `macro_body` physical representation to each locked track in-place."""
        with self._lock:
            if not self._enabled:
                self._last_ms = 0.0
                self._last_active_bodies = 0
                return self._status_locked()

            t0 = time.perf_counter()
            alive_ids = set(str(tr.get("id")) for tr in tracks if tr.get("id") is not None)
            active_cnt = 0
            ts = float(stamp_s)

            for tr in tracks:
                tid = str(tr.get("id"))
                xyz = decoded_voxels.get(tid) if decoded_voxels is not None else None
                if xyz is None:
                    b64 = tr.get("voxels_ijk_b64")
                    vcnt = int(tr.get("voxel_count", 0) or 0)
                    if not b64 or vcnt < 10:
                        continue
                    try:
                        raw = base64.b64decode(b64)
                        if len(raw) < 60:
                            continue
                        ijk = np.frombuffer(raw, dtype="<i2").reshape(-1, 3)
                        vs = float(tr.get("voxel_size_m", 0.05) or 0.05)
                        xyz = (ijk.astype(np.float32) + np.float32(0.5)) * np.float32(vs)
                    except Exception:
                        continue
                if len(xyz) < 10:
                    continue
                try:
                    mb = self._estimator.step_track(
                        tid,
                        xyz,
                        ts,
                        box_rc=tr.get("box"),
                        track_height_m=tr.get("height_m"),
                    )
                    if mb is None:
                        continue
                    tr["macro_body"] = mb
                    tr["macro_tilt_deg"] = mb["tilt_deg"]
                    tr["macro_tilt_vel_dps"] = mb["tilt_vel_dps"]
                    tr["macro_posture_label"] = mb["posture_label"]
                    tr["macro_height_ratio"] = mb["height_ratio"]
                    tr["macro_floor_ratio"] = mb["floor_contact_ratio"]
                    tr["macro_collapse_score"] = mb["collapse_score"]
                    active_cnt += 1
                except Exception:
                    # Physical sidecar must never break primary C++17 tracking output
                    continue

            self._estimator.prune_missing(alive_ids)
            self._last_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            self._last_active_bodies = active_cnt
            return self._status_locked()
