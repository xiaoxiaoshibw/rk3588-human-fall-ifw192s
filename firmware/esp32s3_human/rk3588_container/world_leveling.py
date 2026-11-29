"""Pure NumPy ground leveling and optional ROS1 IMU gravity estimator (no rospy).

Aligned with src/human_fall_detection/core/silent_ground_refiner.py and
firmware/esp32s3_human/human_tracker.cpp so static environment voxels,
human 3D voxels, and tracking share one ground-leveled world coordinate frame
where the converged floor lies at z = 0.

Python 3.8.10+ and NumPy 1.17.4+ compatible.
Semantic honesty: physical_ground_truth='UNKNOWN', imu_extrinsics_verified=False.
"""
import hashlib
import json
import math
import struct
import threading

import numpy as np

STAGE_GRAVITY_ONLY = "gravity_only"
STAGE_FOOT_ANCHORED = "foot_anchored"
STAGE_REFINED_PLANE = "refined_plane"

DEFAULT_GRAVITY_SETTINGS = {
    "mount_pitch_deg": 26.0,
    "mount_roll_deg": 0.0,
    "imu_axis_signs": (1.0, 1.0, 1.0),
    "imu_norm_min_m_s2": 8.5,
    "imu_norm_max_m_s2": 11.0,
    "imu_max_gyro_rad_s": 0.15,
    "imu_min_up_z": 0.30,
    "imu_min_samples": 10,
    "imu_ema_alpha_init": 0.10,
    "imu_ema_alpha_steady": 0.01,
    "imu_commit_angle_deg": 1.5,
}

DEFAULT_REFINER_SETTINGS = {
    "check_interval_converging": 5,
    "check_interval_steady": 25,
    "min_range_m": 0.50,
    "max_range_m": 7.50,
    "max_sample_points": 2000,
    "hist_bin_m": 0.03,
    "band_half_width_m": 0.12,
    "min_sensor_height_m": 0.45,
    "max_sensor_height_m": 3.50,
    "min_band_points": 160,
    "min_inliers": 200,
    "inlier_threshold_m": 0.035,
    "max_rms_m": 0.025,
    "max_p95_m": 0.045,
    "min_span_major_m": 0.80,
    "min_span_minor_m": 0.45,
    "below_plane_margin_m": 0.15,
    "max_below_fraction": 0.03,
    "max_tilt_diff_nominal_deg": 12.0,
    "max_tilt_diff_imu_deg": 8.0,
    "ransac_iters": 48,
    "consensus_window": 3,
    "consensus_angle_deg": 1.5,
    "consensus_offset_m": 0.03,
    "shift_angle_deg": 2.5,
    "shift_offset_m": 0.04,
    "shift_confirm_count": 5,
    "foot_min_samples": 10,
    "foot_min_travel_m": 0.20,
    "foot_fallback_min_samples": 20,
    "foot_max_history": 80,
    "foot_consistency_tol_m": 0.18,
    "nominal_display_offset_m": 0.0,
}


def parse_ros1_imu(raw):
    """Parse a serialized ROS1 sensor_msgs/Imu payload without rospy."""
    if not isinstance(raw, (bytes, bytearray, memoryview)):
        raise ValueError("Imu payload must be bytes-like")
    total_len = len(raw)
    if total_len < 16 + 296 or total_len > 65536:
        raise ValueError("Invalid ROS1 Imu payload size: {}".format(total_len))
    seq, secs, nsecs, fid_len = struct.unpack_from("<IIII", raw, 0)
    if nsecs >= 1_000_000_000 or fid_len > 4096:
        raise ValueError("Invalid ROS1 Imu header")
    off = 16 + fid_len
    if off + 296 != total_len:
        raise ValueError("ROS1 Imu payload length mismatch")
    frame_id = bytes(raw[16:off]).decode("utf-8", errors="replace")
    # Skip orientation (4 * f64 = 32 B) + orientation_covariance (9 * f64 = 72 B) = 104 B
    gx, gy, gz = struct.unpack_from("<ddd", raw, off + 104)
    # Skip angular_velocity (24 B) + angular_velocity_covariance (72 B) = 96 B -> off + 200
    ax, ay, az = struct.unpack_from("<ddd", raw, off + 200)
    return {
        "seq": int(seq),
        "stamp_s": float(secs) + float(nsecs) * 1e-9,
        "frame_id": frame_id,
        "ax": float(ax),
        "ay": float(ay),
        "az": float(az),
        "gx": float(gx),
        "gy": float(gy),
        "gz": float(gz),
    }


def gravity_up_from_pitch_roll(pitch_deg, roll_deg):
    """Construct world-up unit vector in sensor frame (+X fwd, +Y left, +Z up; pitch down > 0)."""
    p = math.radians(float(pitch_deg))
    r = math.radians(float(roll_deg))
    cp = math.cos(p)
    vec = np.array([-math.sin(p), -cp * math.sin(r), cp * math.cos(r)], dtype=np.float64)
    norm = float(np.linalg.norm(vec))
    if not math.isfinite(norm) or norm < 1e-9:
        return np.array([0.0, 0.0, 1.0], dtype=np.float64)
    return vec / norm


def _unit_vec(v):
    arr = np.asarray(v, dtype=np.float64).reshape(3)
    norm = float(np.linalg.norm(arr))
    if not np.isfinite(arr).all() or not math.isfinite(norm) or norm < 1e-9:
        raise ValueError("vector must be finite and non-zero")
    return arr / norm


def _angle_deg(a, b):
    dot = float(np.clip(np.dot(a, b), -1.0, 1.0))
    return math.degrees(math.acos(dot))


def horizontal_basis(up):
    """Construct orthonormal world basis (u_axis, v_axis, up) matching HumanTracker::rebuild_basis."""
    g = _unit_vec(up)
    ref = np.array([1.0, 0.0, 0.0], dtype=np.float64) if abs(float(g[0])) < 0.8 else np.array([0.0, 1.0, 0.0], dtype=np.float64)
    v_axis = _unit_vec(np.cross(g, ref))
    u_axis = _unit_vec(np.cross(v_axis, g))
    return u_axis, v_axis, g


def _plane_sha(normal, offset_m, stage, source):
    payload = {
        "normal": [round(float(x), 6) for x in normal],
        "offset_m": None if offset_m is None else round(float(offset_m), 6),
        "stage": str(stage),
        "source": str(source),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


class GravityUpEstimator:
    """Thread-safe gravity direction estimator: nominal angle at f0, smooth IMU commit when stationary."""

    def __init__(self, mount_pitch_deg=26.0, mount_roll_deg=0.0, settings=None):
        cfg = dict(DEFAULT_GRAVITY_SETTINGS)
        cfg["mount_pitch_deg"] = float(mount_pitch_deg)
        cfg["mount_roll_deg"] = float(mount_roll_deg)
        if settings:
            cfg.update(settings)
        self.settings = cfg
        self._lock = threading.Lock()
        self._nominal_up = gravity_up_from_pitch_roll(cfg["mount_pitch_deg"], cfg["mount_roll_deg"])
        self._committed_up = self._nominal_up.copy()
        self._source = "nominal_mount"
        self._revision = 0
        self._imu_ema = None
        self._imu_samples = 0
        self._imu_rejected = 0
        self._imu_last_stamp = None

    def reset(self):
        with self._lock:
            self._committed_up = self._nominal_up.copy()
            self._source = "nominal_mount"
            self._revision += 1
            self._imu_ema = None
            self._imu_samples = 0
            self._imu_rejected = 0
            self._imu_last_stamp = None

    def feed_imu(self, ax, ay, az, gx=0.0, gy=0.0, gz=0.0, stamp_s=None):
        cfg = self.settings
        try:
            fax, fay, faz = float(ax), float(ay), float(az)
            fgx, fgy, fgz = float(gx), float(gy), float(gz)
        except (TypeError, ValueError):
            with self._lock:
                self._imu_rejected += 1
            return False
        if not (
            math.isfinite(fax) and math.isfinite(fay) and math.isfinite(faz)
            and math.isfinite(fgx) and math.isfinite(fgy) and math.isfinite(fgz)
        ):
            with self._lock:
                self._imu_rejected += 1
            return False

        sx, sy, sz = cfg["imu_axis_signs"]
        ax_s, ay_s, az_s = fax * sx, fay * sy, faz * sz
        acc_norm = math.sqrt(ax_s * ax_s + ay_s * ay_s + az_s * az_s)
        gyro_norm = math.sqrt(fgx * fgx + fgy * fgy + fgz * fgz)
        if not (cfg["imu_norm_min_m_s2"] <= acc_norm <= cfg["imu_norm_max_m_s2"]):
            with self._lock:
                self._imu_rejected += 1
            return False
        if gyro_norm > cfg["imu_max_gyro_rad_s"]:
            with self._lock:
                self._imu_rejected += 1
            return False
        inv_norm = 1.0 / acc_norm
        ux, uy, uz = ax_s * inv_norm, ay_s * inv_norm, az_s * inv_norm
        if uz < cfg["imu_min_up_z"]:
            with self._lock:
                self._imu_rejected += 1
            return False

        with self._lock:
            self._imu_samples += 1
            if stamp_s is not None:
                fs = float(stamp_s)
                if math.isfinite(fs):
                    self._imu_last_stamp = fs
            if self._imu_ema is None:
                self._imu_ema = np.array([ux, uy, uz], dtype=np.float64)
            else:
                alpha = (
                    cfg["imu_ema_alpha_init"]
                    if self._imu_samples <= cfg["imu_min_samples"] * 3
                    else cfg["imu_ema_alpha_steady"]
                )
                one_m = 1.0 - alpha
                ema = self._imu_ema
                bx = one_m * float(ema[0]) + alpha * ux
                by = one_m * float(ema[1]) + alpha * uy
                bz = one_m * float(ema[2]) + alpha * uz
                bn = math.sqrt(bx * bx + by * by + bz * bz)
                if bn > 1e-9:
                    inv_bn = 1.0 / bn
                    ema[0], ema[1], ema[2] = bx * inv_bn, by * inv_bn, bz * inv_bn

            if self._imu_samples >= cfg["imu_min_samples"]:
                if self._source != "imu_static_gravity":
                    self._committed_up = self._imu_ema.copy()
                    self._source = "imu_static_gravity"
                    self._revision += 1
                else:
                    cu = self._committed_up
                    em = self._imu_ema
                    dot = float(cu[0]) * float(em[0]) + float(cu[1]) * float(em[1]) + float(cu[2]) * float(em[2])
                    dot = max(-1.0, min(1.0, dot))
                    if math.degrees(math.acos(dot)) >= cfg["imu_commit_angle_deg"]:
                        self._committed_up = em.copy()
                        self._revision += 1
        return True

    def snapshot(self):
        with self._lock:
            return {
                "up": self._committed_up.copy(),
                "source": self._source,
                "revision": int(self._revision),
                "imu_samples": int(self._imu_samples),
                "imu_rejected": int(self._imu_rejected),
                "imu_last_stamp_s": self._imu_last_stamp,
                "imu_extrinsics_verified": False,
                "mount_pitch_deg": self.settings["mount_pitch_deg"],
                "mount_roll_deg": self.settings["mount_roll_deg"],
            }


def fit_low_plane_candidate(static_xyz, gravity_up, settings, max_tilt_deg):
    """Find lowest significant horizontal floor plane from static points (deterministic RANSAC + TLS)."""
    pts = np.asarray(static_xyz, dtype=np.float64)
    if pts.ndim != 2 or pts.shape[1] != 3 or len(pts) < settings["min_band_points"]:
        return None, "insufficient_static_points"

    g_up = _unit_vec(gravity_up)
    r = np.linalg.norm(pts, axis=1)
    keep = np.isfinite(pts).all(axis=1) & (r >= settings["min_range_m"]) & (r <= settings["max_range_m"])
    pts = pts[keep]
    if len(pts) < settings["min_band_points"]:
        return None, "insufficient_range_filtered_points"

    max_n = settings["max_sample_points"]
    if len(pts) > max_n:
        stride = max(1, len(pts) // max_n)
        pts = pts[::stride][:max_n]

    h_g = pts @ g_up
    h_lo = -settings["max_sensor_height_m"]
    h_hi = -settings["min_sensor_height_m"]
    in_domain = (h_g >= h_lo) & (h_g <= h_hi)
    if int(in_domain.sum()) < settings["min_band_points"]:
        return None, "no_points_in_sensor_height_domain"

    h_dom = h_g[in_domain]
    pts_dom = pts[in_domain]
    bin_m = settings["hist_bin_m"]
    h_min = float(h_dom.min())
    h_max = float(h_dom.max())
    n_bins = max(1, int(math.ceil((h_max - h_min) / bin_m)) + 1)
    idx = np.clip(((h_dom - h_min) / bin_m).astype(np.int64), 0, n_bins - 1)
    counts = np.bincount(idx, minlength=n_bins)

    if n_bins >= 3:
        smooth = np.convolve(counts.astype(np.float64), np.array([1.0, 1.0, 1.0]), mode="same")
    else:
        smooth = counts.astype(np.float64)

    min_peak_pts = max(40, settings["min_band_points"] // 3)
    candidate_bins = []
    for b in range(n_bins):
        if smooth[b] < min_peak_pts:
            continue
        left_ok = (b == 0) or (smooth[b] >= smooth[b - 1])
        right_ok = (b == n_bins - 1) or (smooth[b] >= smooth[b + 1])
        if left_ok and right_ok:
            candidate_bins.append(b)
    if not candidate_bins:
        low_limit = max(1, int(math.ceil(n_bins * 0.4)))
        candidate_bins = [int(np.argmax(smooth[:low_limit]))]

    last_reason = "no_valid_floor_peak"
    tol = settings["inlier_threshold_m"]
    band_half = settings["band_half_width_m"]
    rng = np.random.RandomState(20261125)

    for peak_b in candidate_bins[:16]:
        h_peak = h_min + (peak_b + 0.5) * bin_m
        band_mask = np.abs(h_dom - h_peak) <= band_half
        band_pts = pts_dom[band_mask]
        if len(band_pts) < settings["min_band_points"]:
            last_reason = "floor_band_too_sparse"
            continue

        m = len(band_pts)
        best_inliers = None
        best_count = 0
        cos_min = math.cos(math.radians(max_tilt_deg))
        tri = rng.randint(0, m, size=(settings["ransac_iters"], 3))
        p0 = band_pts[tri[:, 0]]
        p1 = band_pts[tri[:, 1]]
        p2 = band_pts[tri[:, 2]]
        ns = np.cross(p1 - p0, p2 - p0)
        nns = np.linalg.norm(ns, axis=1)
        good_n = nns >= 1e-6
        if np.any(good_n):
            ns_g = ns[good_n] / nns[good_n, None]
            p0_g = p0[good_n]
            dots_g = ns_g @ g_up
            flip = dots_g < 0.0
            if np.any(flip):
                ns_g[flip] = -ns_g[flip]
                dots_g[flip] = -dots_g[flip]
            tilt_ok = dots_g >= cos_min
            if np.any(tilt_ok):
                ns_ok = ns_g[tilt_ok]
                d_ok = -np.einsum("ij,ij->i", ns_ok, p0_g[tilt_ok])
                dists = np.abs(band_pts @ ns_ok.T + d_ok[None, :])
                counts_r = (dists <= tol).sum(axis=0)
                idx_best = int(np.argmax(counts_r))
                if int(counts_r[idx_best]) > best_count:
                    best_count = int(counts_r[idx_best])
                    best_inliers = dists[:, idx_best] <= tol

        d0 = -float(np.median(band_pts @ g_up))
        inl0 = np.abs(band_pts @ g_up + d0) <= tol
        if int(inl0.sum()) > best_count:
            best_count = int(inl0.sum())
            best_inliers = inl0

        if best_inliers is None or best_count < settings["min_inliers"]:
            last_reason = "insufficient_plane_inliers"
            continue

        inlier_pts = band_pts[best_inliers]
        center = inlier_pts.mean(axis=0)
        _, _, vt = np.linalg.svd(inlier_pts - center, full_matrices=False)
        n_fit = vt[-1]
        if float(np.dot(n_fit, g_up)) < 0.0:
            n_fit = -n_fit
        n_fit = _unit_vec(n_fit)
        d_fit = -float(np.dot(n_fit, center))

        all_signed = pts @ n_fit + d_fit
        inlier_all = np.abs(all_signed) <= tol
        inlier_count = int(inlier_all.sum())
        if inlier_count < settings["min_inliers"]:
            last_reason = "insufficient_tls_inliers"
            continue

        if not (settings["min_sensor_height_m"] <= d_fit <= settings["max_sensor_height_m"]):
            last_reason = "sensor_height_out_of_domain"
            continue

        tilt_diff = _angle_deg(n_fit, g_up)
        if tilt_diff > max_tilt_deg:
            last_reason = "tilt_exceeds_gravity_gate"
            continue

        final_pts = pts[inlier_all]
        center = final_pts.mean(axis=0)
        _, _, vt = np.linalg.svd(final_pts - center, full_matrices=False)
        n_fit = vt[-1]
        if float(np.dot(n_fit, g_up)) < 0.0:
            n_fit = -n_fit
        n_fit = _unit_vec(n_fit)
        d_fit = -float(np.dot(n_fit, center))
        tilt_diff = _angle_deg(n_fit, g_up)
        if tilt_diff > max_tilt_deg or not (settings["min_sensor_height_m"] <= d_fit <= settings["max_sensor_height_m"]):
            last_reason = "refined_plane_gate_failed"
            continue

        res = np.abs(final_pts @ n_fit + d_fit)
        rms = float(np.sqrt(np.mean(res * res)))
        p95 = float(np.percentile(res, 95.0))
        if rms > settings["max_rms_m"] or p95 > settings["max_p95_m"]:
            last_reason = "plane_residual_too_high"
            continue

        u_f, v_f, _ = horizontal_basis(n_fit)
        uv = np.column_stack((final_pts @ u_f, final_pts @ v_f))
        uv_c = uv - uv.mean(axis=0)
        cov = (uv_c.T @ uv_c) / max(1, len(uv_c))
        _, eigvecs = np.linalg.eigh(cov)
        proj_minor = uv_c @ eigvecs[:, 0]
        proj_major = uv_c @ eigvecs[:, 1]
        span_minor = float(np.percentile(proj_minor, 95.0) - np.percentile(proj_minor, 5.0))
        span_major = float(np.percentile(proj_major, 95.0) - np.percentile(proj_major, 5.0))
        if span_major < settings["min_span_major_m"] or span_minor < settings["min_span_minor_m"]:
            last_reason = "insufficient_horizontal_support"
            continue

        below_frac = float((pts @ n_fit + d_fit < -settings["below_plane_margin_m"]).mean())
        if below_frac > settings["max_below_fraction"]:
            last_reason = "elevated_surface_rejected_below_points"
            continue

        return {
            "normal": n_fit,
            "offset_m": float(d_fit),
            "inliers": inlier_count,
            "rms_m": rms,
            "p95_m": p95,
            "span_major_m": span_major,
            "span_minor_m": span_minor,
            "below_fraction": below_frac,
            "tilt_diff_deg": tilt_diff,
        }, None

    return None, last_reason


class SilentGroundRefiner:
    """Background ground plane refiner aligning world z=0 to the measured floor."""

    def __init__(self, mount_pitch_deg=26.0, mount_roll_deg=0.0, gravity_estimator=None, settings=None):
        self.gravity = (
            gravity_estimator
            if gravity_estimator is not None
            else GravityUpEstimator(mount_pitch_deg=mount_pitch_deg, mount_roll_deg=mount_roll_deg)
        )
        cfg = dict(DEFAULT_REFINER_SETTINGS)
        if settings:
            cfg.update(settings)
        self.settings = cfg
        self._lock = threading.RLock()

        self._stage = STAGE_GRAVITY_ONLY
        self._normal = self.gravity.snapshot()["up"]
        self._offset_m = None
        self._source = "nominal_mount"
        self._quality = None
        self._revision = 0
        self._sha = _plane_sha(self._normal, self._offset_m, self._stage, self._source)
        self._last_gravity_rev = self.gravity.snapshot()["revision"]

        self._frames_seen = 0
        self._checks_run = 0
        self._last_check_reason = "awaiting_first_check"
        self._consensus_buf = []
        self._shift_buf = []
        self._foot_samples = []
        self._foot_offset_m = None
        self._foot_consistent = None
        self._foot_residual_m = None

    def reset(self):
        snap = self.gravity.snapshot()
        with self._lock:
            self._stage = STAGE_GRAVITY_ONLY
            self._normal = snap["up"]
            self._offset_m = None
            self._source = snap["source"]
            self._quality = None
            self._revision += 1
            self._sha = _plane_sha(self._normal, self._offset_m, self._stage, self._source)
            self._last_gravity_rev = snap["revision"]
            self._frames_seen = 0
            self._checks_run = 0
            self._last_check_reason = "reset"
            self._consensus_buf.clear()
            self._shift_buf.clear()
            self._foot_samples.clear()
            self._foot_offset_m = None
            self._foot_consistent = None
            self._foot_residual_m = None

    def seed_saved_plane(self, plane_dict):
        """Restore a previously persisted refined_plane on boot (live refiner continues verifying)."""
        if not isinstance(plane_dict, dict):
            return False
        normal = plane_dict.get("normal")
        offset_m = plane_dict.get("offset_m")
        stage = plane_dict.get("stage")
        if (
            stage != STAGE_REFINED_PLANE
            or not isinstance(normal, (list, tuple))
            or len(normal) != 3
            or offset_m is None
        ):
            return False
        try:
            n_vec = _unit_vec(normal)
            off = float(offset_m)
        except (TypeError, ValueError):
            return False
        if not (self.settings["min_sensor_height_m"] <= off <= self.settings["max_sensor_height_m"]):
            return False
        with self._lock:
            self._commit(
                STAGE_REFINED_PLANE,
                n_vec,
                off,
                "persisted_env_map_plane",
                quality=plane_dict.get("quality"),
            )
            self._last_check_reason = "loaded_from_saved_map"
        return True

    def _commit(self, stage, normal, offset_m, source, quality=None):
        with self._lock:
            self._stage = stage
            self._normal = _unit_vec(normal)
            self._offset_m = None if offset_m is None else float(offset_m)
            self._source = str(source)
            if quality is not None:
                self._quality = dict(quality)
            self._revision += 1
            self._sha = _plane_sha(self._normal, self._offset_m, self._stage, self._source)
            self._update_foot_consistency()

    def _update_foot_consistency(self):
        if self._stage != STAGE_REFINED_PLANE or self._offset_m is None or self._foot_offset_m is None:
            self._foot_consistent = None
            self._foot_residual_m = None
            return
        res = float(self._offset_m - self._foot_offset_m)
        self._foot_residual_m = res
        self._foot_consistent = abs(res) <= self.settings["foot_consistency_tol_m"]

    def observe_upright_foot(self, foot_h_along_up, horiz_u, horiz_v):
        if not all(math.isfinite(float(v)) for v in (foot_h_along_up, horiz_u, horiz_v)):
            return False
        est_offset = -float(foot_h_along_up)
        cfg = self.settings
        if not (cfg["min_sensor_height_m"] <= est_offset <= cfg["max_sensor_height_m"]):
            return False
        snap = self.gravity.snapshot()
        with self._lock:
            self._foot_samples.append((est_offset, float(horiz_u), float(horiz_v)))
            if len(self._foot_samples) > cfg["foot_max_history"]:
                self._foot_samples = self._foot_samples[-cfg["foot_max_history"]:]
            n = len(self._foot_samples)
            if n < cfg["foot_min_samples"]:
                return False
            us = [s[1] for s in self._foot_samples]
            vs = [s[2] for s in self._foot_samples]
            travel = math.hypot(max(us) - min(us), max(vs) - min(vs))
            if travel < cfg["foot_min_travel_m"] and n < cfg["foot_fallback_min_samples"]:
                return False
            med_offset = float(np.median([s[0] for s in self._foot_samples]))
            self._foot_offset_m = med_offset
            self._update_foot_consistency()
            if self._stage == STAGE_GRAVITY_ONLY:
                self._commit(
                    STAGE_FOOT_ANCHORED,
                    snap["up"],
                    med_offset,
                    "foot_anchored_" + snap["source"],
                    quality={"foot_samples": n, "foot_travel_m": round(travel, 3)},
                )
                return True
            if self._stage == STAGE_FOOT_ANCHORED and abs(med_offset - float(self._offset_m)) >= cfg["shift_offset_m"]:
                self._commit(
                    STAGE_FOOT_ANCHORED,
                    snap["up"],
                    med_offset,
                    "foot_anchored_" + snap["source"],
                    quality={"foot_samples": n, "foot_travel_m": round(travel, 3)},
                )
                return True
            return False

    def is_check_due(self):
        with self._lock:
            next_idx = self._frames_seen + 1
            interval = (
                self.settings["check_interval_steady"]
                if self._stage == STAGE_REFINED_PLANE
                else self.settings["check_interval_converging"]
            )
            return (next_idx == 1) or (next_idx % interval == 0)

    def observe_frame(self, static_xyz, force_check=False):
        changed = False
        snap = self.gravity.snapshot()
        cfg = self.settings
        with self._lock:
            self._frames_seen += 1
            if snap["revision"] != self._last_gravity_rev:
                self._last_gravity_rev = snap["revision"]
                if self._stage == STAGE_GRAVITY_ONLY:
                    self._commit(STAGE_GRAVITY_ONLY, snap["up"], None, snap["source"])
                    changed = True
                elif self._stage == STAGE_FOOT_ANCHORED:
                    self._commit(STAGE_FOOT_ANCHORED, snap["up"], self._offset_m, "foot_anchored_" + snap["source"])
                    changed = True

            interval = (
                cfg["check_interval_steady"]
                if self._stage == STAGE_REFINED_PLANE
                else cfg["check_interval_converging"]
            )
            due = force_check or (self._frames_seen == 1) or (self._frames_seen % interval == 0)
            if not due or static_xyz is None or len(static_xyz) == 0:
                return changed
            self._checks_run += 1

        max_tilt = (
            cfg["max_tilt_diff_imu_deg"]
            if snap["source"] == "imu_static_gravity"
            else cfg["max_tilt_diff_nominal_deg"]
        )
        cand, reason = fit_low_plane_candidate(static_xyz, snap["up"], cfg, max_tilt)
        with self._lock:
            if cand is None:
                self._last_check_reason = reason
                return changed

            self._last_check_reason = "candidate_accepted"
            if self._stage != STAGE_REFINED_PLANE:
                return self._accumulate_consensus(cand) or changed
            return self._monitor_steady_shift(cand) or changed

    def _accumulate_consensus(self, cand):
        cfg = self.settings
        if self._consensus_buf:
            ref = self._consensus_buf[-1]
            if (
                _angle_deg(ref["normal"], cand["normal"]) > cfg["consensus_angle_deg"]
                or abs(ref["offset_m"] - cand["offset_m"]) > cfg["consensus_offset_m"]
            ):
                self._consensus_buf = [cand]
                self._last_check_reason = "consensus_reset_inconsistent"
                return False
        self._consensus_buf.append(cand)
        if len(self._consensus_buf) < cfg["consensus_window"]:
            self._last_check_reason = "converging_{}_of_{}".format(len(self._consensus_buf), cfg["consensus_window"])
            return False

        normals = np.stack([c["normal"] for c in self._consensus_buf], axis=0)
        mean_n = _unit_vec(normals.mean(axis=0))
        med_off = float(np.median([c["offset_m"] for c in self._consensus_buf]))
        quality = {
            "inliers": int(np.median([c["inliers"] for c in self._consensus_buf])),
            "rms_m": round(float(np.median([c["rms_m"] for c in self._consensus_buf])), 5),
            "p95_m": round(float(np.median([c["p95_m"] for c in self._consensus_buf])), 5),
            "span_major_m": round(float(np.median([c["span_major_m"] for c in self._consensus_buf])), 3),
            "span_minor_m": round(float(np.median([c["span_minor_m"] for c in self._consensus_buf])), 3),
            "below_fraction": round(float(np.median([c["below_fraction"] for c in self._consensus_buf])), 4),
            "tilt_diff_deg": round(float(np.median([c["tilt_diff_deg"] for c in self._consensus_buf])), 3),
            "consensus_count": len(self._consensus_buf),
        }
        self._consensus_buf.clear()
        self._shift_buf.clear()
        self._last_check_reason = "refined_plane_converged"
        self._commit(STAGE_REFINED_PLANE, mean_n, med_off, "silent_plane_ransac_tls", quality=quality)
        return True

    def _monitor_steady_shift(self, cand):
        cfg = self.settings
        ang = _angle_deg(self._normal, cand["normal"])
        off = abs(float(self._offset_m) - cand["offset_m"])
        if ang <= cfg["shift_angle_deg"] and off <= cfg["shift_offset_m"]:
            self._shift_buf.clear()
            self._last_check_reason = "steady_consistent"
            return False

        if self._shift_buf:
            ref = self._shift_buf[-1]
            if (
                _angle_deg(ref["normal"], cand["normal"]) > cfg["consensus_angle_deg"]
                or abs(ref["offset_m"] - cand["offset_m"]) > cfg["consensus_offset_m"]
            ):
                self._shift_buf = [cand]
                self._last_check_reason = "shift_candidate_reset"
                return False
        self._shift_buf.append(cand)
        if len(self._shift_buf) < cfg["shift_confirm_count"]:
            self._last_check_reason = "shift_pending_{}_of_{}".format(len(self._shift_buf), cfg["shift_confirm_count"])
            return False

        normals = np.stack([c["normal"] for c in self._shift_buf], axis=0)
        mean_n = _unit_vec(normals.mean(axis=0))
        med_off = float(np.median([c["offset_m"] for c in self._shift_buf]))
        quality = {
            "inliers": int(np.median([c["inliers"] for c in self._shift_buf])),
            "rms_m": round(float(np.median([c["rms_m"] for c in self._shift_buf])), 5),
            "p95_m": round(float(np.median([c["p95_m"] for c in self._shift_buf])), 5),
            "span_major_m": round(float(np.median([c["span_major_m"] for c in self._shift_buf])), 3),
            "span_minor_m": round(float(np.median([c["span_minor_m"] for c in self._shift_buf])), 3),
            "below_fraction": round(float(np.median([c["below_fraction"] for c in self._shift_buf])), 4),
            "tilt_diff_deg": round(float(np.median([c["tilt_diff_deg"] for c in self._shift_buf])), 3),
            "releveling_detected": True,
        }
        self._shift_buf.clear()
        self._last_check_reason = "refined_plane_releveled"
        self._commit(STAGE_REFINED_PLANE, mean_n, med_off, "silent_plane_ransac_tls", quality=quality)
        return True

    @property
    def stage(self):
        with self._lock:
            return self._stage

    @property
    def normal(self):
        with self._lock:
            return self._normal.copy()

    @property
    def offset_m(self):
        with self._lock:
            return self._offset_m

    @property
    def effective_offset_m(self):
        with self._lock:
            return float(self._offset_m) if self._offset_m is not None else float(self.settings["nominal_display_offset_m"])

    @property
    def revision(self):
        with self._lock:
            return self._revision

    @property
    def sha256(self):
        with self._lock:
            return self._sha

    @property
    def frames_seen(self):
        with self._lock:
            return self._frames_seen

    def summary_dict(self):
        gsnap = self.gravity.snapshot()
        with self._lock:
            eff_off = float(self._offset_m) if self._offset_m is not None else float(self.settings["nominal_display_offset_m"])
            return {
                "stage": self._stage,
                "source": self._source,
                "normal": [round(float(v), 6) for v in self._normal],
                "offset_m": None if self._offset_m is None else round(float(self._offset_m), 5),
                "effective_offset_m": round(eff_off, 5),
                "offset_available": self._offset_m is not None,
                "gravity_source": gsnap["source"],
                "imu_samples": gsnap["imu_samples"],
                "imu_rejected": gsnap["imu_rejected"],
                "imu_extrinsics_verified": False,
                "revision": self._revision,
                "sha256": self._sha,
                "frames_seen": self._frames_seen,
                "checks_run": self._checks_run,
                "last_check_reason": self._last_check_reason,
                "quality": dict(self._quality) if self._quality is not None else None,
                "foot_consistent": self._foot_consistent,
                "foot_residual_m": None if self._foot_residual_m is None else round(self._foot_residual_m, 4),
                "physical_ground_truth": "UNKNOWN",
            }
