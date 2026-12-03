# -*- coding: utf-8 -*-
"""HR-09 v2 dataset builder: visually-verified labels, z-band audit & feature caches.

Strictly READ-ONLY on data/ and captures/.
Calls pc_apps/human_ml/frame_feature.py UNCHANGED (HR-09 §2 rule).
Writes all derived labels, audits, and caches under ML/data/hr09_ifw192s_v2/.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import sys
import time

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
HF_DIR = REPO_ROOT / "src" / "human_fall_detection"
STUDIO_DIR = REPO_ROOT / "pc_apps" / "lidar_studio"
HUMAN_ML_DIR = REPO_ROOT / "pc_apps" / "human_ml"
ML_SRC_DIR = Path(__file__).resolve().parent

for _p in (str(HF_DIR), str(STUDIO_DIR), str(HUMAN_ML_DIR), str(ML_SRC_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.capture_input import ROW_DTYPE  # noqa: E402
from core.instant_tracker import InstantHumanTracker  # noqa: E402
from core.range_engine import _display_basis  # noqa: E402
from core.silent_ground_refiner import GravityUpEstimator, SilentGroundRefiner  # noqa: E402
from replay_source import get_shared_grid  # noqa: E402
from frame_feature import FEAT_DIM, FEAT_NAMES, extract_features  # noqa: E402
from fall_geometry import frame_geometry  # noqa: E402
from hr09_visual_audit import ALL_17_SESSIONS, file_sha256, load_session_descriptor  # noqa: E402


# Visually verified session timeline annotations (2026-11-28).
# Provenance:
#   - 6 sessions verified from synchronized RGB camera.mjpeg + LiDAR top/side projections
#     (zoomed to 2-frame ~0.2 s granularity on all fall/crouch transitions).
#   - 8 sessions verified from explicit meta.json['name'] + leveled LiDAR top/side projections.
#   - 3 sessions verified from leveled LiDAR top/side projections & z95 timelines.
# Semantic note: All falls are staged; subject IDs are inferred only visually where camera exists
# and otherwise marked UNKNOWN_SITE_SINGLE_ACTOR. Not independent clinical GT.
SESSION_SPECS = {
    "cap_20261028_houdao": {
        "hr09_category": "fall",
        "evidence_source": "camera_mjpeg_and_lidar_visual",
        "subject_group": "cam_actor_A",
        "staged": True,
        "fall_event": {"onset_frame": 52, "impact_frame": 66, "floor_end_frame": 115, "recovery_frame": 139},
        "segments": [
            (0, 16, "none"),
            (17, 51, "upright"),
            (52, 66, "fall_descent"),
            (67, 115, "fall_floor"),
            (116, 138, "sit_squat_bend"),
            (139, 168, "upright"),
        ],
    },
    "cap_20261028_qiandao": {
        "hr09_category": "fall",
        "evidence_source": "camera_mjpeg_and_lidar_visual",
        "subject_group": "cam_actor_A",
        "staged": True,
        "fall_event": {"onset_frame": 134, "impact_frame": 148, "floor_end_frame": 184, "recovery_frame": 209},
        "segments": [
            (0, 91, "upright"),
            (92, 133, "upright"),
            (134, 148, "fall_descent"),
            (149, 184, "fall_floor"),
            (185, 208, "sit_squat_bend"),
            (209, 234, "upright"),
            (235, 240, "sit_squat_bend"),
        ],
    },
    "cap_20261028_huanmandiedao": {
        "hr09_category": "fall",
        "evidence_source": "camera_mjpeg_and_lidar_visual",
        "subject_group": "cam_actor_A",
        "staged": True,
        "fall_event": {"onset_frame": 84, "impact_frame": 106, "floor_end_frame": 169, "recovery_frame": 199},
        "segments": [
            (0, 13, "none"),
            (14, 83, "upright"),
            (84, 106, "fall_descent"),
            (107, 169, "fall_floor"),
            (170, 198, "sit_squat_bend"),
            (199, 223, "upright"),
            (224, 229, "none"),
        ],
    },
    "cap_20261013_082623": {
        "hr09_category": "lying",
        "evidence_source": "meta_name_and_lidar_visual",
        "subject_group": "oct13_actor",
        "staged": True,
        "fall_event": None,
        "segments": [
            (0, 88, "upright"),
            (89, 133, "sit_squat_bend"),
            (134, 222, "lying_controlled"),
            (223, 257, "sit_squat_bend"),
            (258, 294, "upright"),
        ],
    },
    "cap_20261013_082717": {
        "hr09_category": "lying",
        "evidence_source": "meta_name_and_lidar_visual",
        "subject_group": "oct13_actor",
        "staged": True,
        "fall_event": None,
        "segments": [
            (0, 124, "upright"),
            (125, 161, "sit_squat_bend"),
            (162, 236, "lying_controlled"),
            (237, 276, "sit_squat_bend"),
            (277, 326, "upright"),
        ],
    },
    "cap_20261013_082829": {
        "hr09_category": "lying",
        "evidence_source": "meta_name_and_lidar_visual",
        "subject_group": "oct13_actor",
        "staged": True,
        "fall_event": None,
        "segments": [
            (0, 58, "lying_controlled"),
            (59, 98, "sit_squat_bend"),
            (99, 182, "upright"),
        ],
    },
    "cap_20261013_082906": {
        "hr09_category": "lying",
        "evidence_source": "meta_name_and_lidar_visual",
        "subject_group": "oct13_actor",
        "staged": True,
        "fall_event": None,
        "segments": [
            (0, 64, "lying_controlled"),
            (65, 104, "sit_squat_bend"),
            (105, 174, "upright"),
        ],
    },
    "cap_20261023_221125": {
        "hr09_category": "lying",
        "evidence_source": "camera_mjpeg_and_lidar_visual",
        "subject_group": "cam_actor_B",
        "staged": True,
        "fall_event": None,
        "segments": [
            (0, 11, "upright"),
            (12, 43, "upright"),
            (44, 59, "sit_squat_bend"),
            (60, 84, "lying_controlled"),
            (85, 93, "sit_squat_bend"),
            (94, 116, "upright"),
            (117, 125, "none"),
        ],
    },
    "cap_20261013_083044": {
        "hr09_category": "sit",
        "evidence_source": "meta_name_and_lidar_visual",
        "subject_group": "oct13_actor",
        "staged": True,
        "fall_event": None,
        "segments": [
            (0, 74, "upright"),
            (75, 170, "sit_squat_bend"),
            (171, 250, "upright"),
        ],
    },
    "cap_20261013_083120": {
        "hr09_category": "sit",
        "evidence_source": "meta_name_and_lidar_visual",
        "subject_group": "oct13_actor",
        "staged": True,
        "fall_event": None,
        "segments": [
            (0, 79, "upright"),
            (80, 184, "sit_squat_bend"),
            (185, 246, "upright"),
        ],
    },
    "cap_20261013_083218": {
        "hr09_category": "squat",
        "evidence_source": "meta_name_and_lidar_visual",
        "subject_group": "oct13_actor",
        "staged": True,
        "fall_event": None,
        "segments": [
            (0, 64, "upright"),
            (65, 160, "sit_squat_bend"),
            (161, 230, "upright"),
        ],
    },
    "cap_20261013_083254": {
        "hr09_category": "squat",
        "evidence_source": "meta_name_and_lidar_visual",
        "subject_group": "oct13_actor",
        "staged": True,
        "fall_event": None,
        "segments": [
            (0, 47, "upright"),
            (48, 154, "sit_squat_bend"),
            (155, 224, "upright"),
        ],
    },
    "cap_20261028_jixiedaiwanyao": {
        "hr09_category": "squat",
        "evidence_source": "camera_mjpeg_and_lidar_visual",
        "subject_group": "cam_actor_A",
        "staged": True,
        "fall_event": None,
        "segments": [
            (0, 22, "none"),
            (23, 52, "upright"),
            (53, 100, "sit_squat_bend"),
            (101, 144, "upright"),
            (145, 181, "sit_squat_bend"),
            (182, 198, "upright"),
            (199, 217, "sit_squat_bend"),
            (218, 258, "upright"),
            (259, 264, "none"),
        ],
    },
    "cap_20261017_113516": {
        "hr09_category": "walk",
        "evidence_source": "lidar_visual_only",
        "subject_group": "oct17_actor",
        "staged": False,
        "fall_event": None,
        "segments": [
            (0, 383, "none"),
            (384, 652, "upright"),
            (653, 716, "sit_squat_bend"),
            (717, 759, "upright"),
            (760, 779, "none"),
        ],
    },
    "cap_20261018_110029": {
        "hr09_category": "stand_walk",
        "evidence_source": "lidar_visual_only",
        "subject_group": "oct18_actor",
        "staged": False,
        "fall_event": None,
        "segments": [
            (0, 103, "none"),
            (104, 371, "upright"),
            (372, 385, "none"),
        ],
    },
    "cap_20261015_224823": {
        "hr09_category": "none",
        "evidence_source": "camera_mjpeg_and_lidar_visual",
        "subject_group": "empty_scene",
        "staged": False,
        "fall_event": None,
        "segments": [(0, 47, "none")],
    },
    "cap_20261017_141348": {
        "hr09_category": "none",
        "evidence_source": "lidar_visual_only_no_meta",
        "subject_group": "empty_scene",
        "staged": False,
        "fall_event": None,
        "segments": [(0, 568, "none")],
    },
}

POSTURE_CLASSES = ["none", "upright", "sit_squat_bend", "lying_controlled", "fall_staged"]
POSTURE_TO_ID = {k: i for i, k in enumerate(POSTURE_CLASSES)}

# Unified causal kinematic + geometry feature vector (14 dims per frame)
CAUSAL_KIN_NAMES = [
    "centroid_height_m",
    "top_height_m",
    "bottom_height_m",
    "vertical_span_m",
    "horiz_extent_m",
    "aspect_ratio",
    "inclination_deg",
    "axis_valid",
    "vertical_vel_mps",
    "top_vel_mps",
    "top_acc_mps2",
    "log_points",
    "dt_s",
    "observed",
]


def frame_posture_for_index(spec: dict, fi: int) -> str:
    for a, b, label in spec["segments"]:
        if a <= fi <= b:
            return label
    return "none"


def collapse_to_posture5(fine_label: str) -> str:
    if fine_label in ("fall_descent", "fall_floor"):
        return "fall_staged"
    return fine_label


def crop_roi_leveled(xyz_i_lev: np.ndarray, cx: float, cy: float, r_xy: float, z_min: float = 0.05, z_max: float = 2.6) -> np.ndarray:
    dxy = np.hypot(xyz_i_lev[:, 0] - cx, xyz_i_lev[:, 1] - cy)
    keep = (dxy <= r_xy) & (xyz_i_lev[:, 2] >= z_min) & (xyz_i_lev[:, 2] <= z_max)
    return xyz_i_lev[keep]


def build_session_artifacts(sid: str, spec: dict, grid, out_root: Path) -> dict:
    desc = load_session_descriptor(sid)
    frames = desc["frames"]
    n_frames = len(frames)
    mm = np.memmap(desc["points_path"], dtype=ROW_DTYPE, mode="r")

    # Pass 1: 100% CAUSAL tracker + SilentGroundRefiner (zero future frames!)
    grav = GravityUpEstimator(dict(mount_pitch_deg=26.0, mount_roll_deg=0.0))
    refiner = SilentGroundRefiner(grav, frame_id="innolidar")
    tracker = InstantHumanTracker(shape=grid.shape, gravity_up=refiner.normal, diagnostics=False)

    sample_step = max(1, n_frames // 45)
    bg_samples = []

    causal_rf51 = np.zeros((n_frames, FEAT_DIM), dtype=np.float32)
    causal_kin = np.full((n_frames, len(CAUSAL_KIN_NAMES)), np.nan, dtype=np.float64)
    causal_obs = np.zeros(n_frames, dtype=np.bool_)
    causal_rule_susp = np.zeros(n_frames, dtype=np.bool_)
    causal_track_ids = []
    timestamps = np.zeros(n_frames, dtype=np.float64)

    # Also store per-frame decoded maps for Pass 2 offline ROI labeling
    decoded_maps = []
    prev_t = None
    prev_centroid_h = None
    prev_top_h = None
    prev_top_v = None
    prev_tid = None

    for fi, f in enumerate(frames):
        seg = mm[f["offset_points"] : f["offset_points"] + f["count_points"]]
        stamp = float(f["stamp_sec"]) + float(f["stamp_nanosec"]) * 1e-9
        timestamps[fi] = stamp
        rframe = grid.decode(seg, (sid, grid.sha256), compute_aux=False)
        out = tracker.step(
            rframe,
            stamp,
            fi,
            gravity_up=refiner.normal,
            ground_offset_m=refiner.offset_m,
        )
        for fh, fu, fv in out["foot_observations"]:
            refiner.observe_upright_foot(fh, fu, fv)
        if refiner.is_check_due():
            smask = out["static_mask"]
            srows = rframe.source_rows[smask]
            static_xyz = rframe.xyz[srows] if len(srows) else None
        else:
            static_xyz = None
        if refiner.observe_frame(static_xyz):
            tracker.set_gravity_up(refiner.normal)

        rec = out["tracking"]
        tid = rec["target_track_id"]
        trows = np.asarray(rec["target_source_rows"], dtype=np.int64)
        trows = trows[(trows >= 0) & (trows < len(seg))]
        locked = tid is not None and len(trows) >= 10
        causal_track_ids.append(str(tid) if tid is not None else "")
        causal_rule_susp[fi] = str(out["fall_status"]) in ("suspected", "FALL_SUSPECTED")

        # Causal plane available at THIS frame only (never future!)
        n_cur = np.asarray(refiner.normal, dtype=np.float64)
        off_cur = float(refiner.offset_m) if refiner.offset_m is not None else 1.35
        basis_cur = _display_basis(n_cur)

        dt_s = (stamp - prev_t) if prev_t is not None else np.nan
        if tid != prev_tid or (math.isfinite(dt_s) and (dt_s <= 0 or dt_s > 0.5)):
            prev_centroid_h = None
            prev_top_h = None
            prev_top_v = None

        if locked and basis_cur is not None:
            pts_raw = np.column_stack((seg["x"][trows], seg["y"][trows], seg["z"][trows])).astype(np.float64)
            inten_t = seg["intensity"][trows].astype(np.float32)
            pts_lev = pts_raw @ basis_cur.T
            pts_lev[:, 2] += off_cur
            # 51-dim classic feature on causal leveled target points
            xyz_i_t = np.column_stack((pts_lev, inten_t)).astype(np.float32)
            causal_rf51[fi] = extract_features(xyz_i_t)

            fg = frame_geometry(pts_raw, n_cur, off_cur, minimum_points=10)
            if fg.get("valid"):
                ch = float(fg["centroid_height_m"])
                z_vals = pts_lev[:, 2]
                top_h = float(np.percentile(z_vals, 95))
                bot_h = float(np.percentile(z_vals, 5))
                vspan = float(fg["vertical_span_m"])
                horiz = float(max(np.ptp(pts_lev[:, 0]), np.ptp(pts_lev[:, 1])))
                aspect = vspan / max(horiz, 0.10)
                inc = float(fg["inclination_deg"]) if fg["inclination_deg"] is not None else np.nan
                ax_v = 1.0 if fg["axis_valid"] else 0.0
                vel_c = ((ch - prev_centroid_h) / dt_s) if (prev_centroid_h is not None and math.isfinite(dt_s) and dt_s > 0) else np.nan
                vel_t = ((top_h - prev_top_h) / dt_s) if (prev_top_h is not None and math.isfinite(dt_s) and dt_s > 0) else np.nan
                acc_t = ((vel_t - prev_top_v) / dt_s) if (prev_top_v is not None and math.isfinite(vel_t) and math.isfinite(dt_s) and dt_s > 0) else np.nan
                causal_kin[fi] = [
                    ch, top_h, bot_h, vspan, horiz, aspect,
                    inc, ax_v, vel_c, vel_t, acc_t,
                    math.log1p(float(len(trows))),
                    dt_s, 1.0,
                ]
                causal_obs[fi] = True
                prev_centroid_h = ch
                prev_top_h = top_h
                prev_top_v = vel_t if math.isfinite(vel_t) else None
            else:
                prev_centroid_h = prev_top_h = prev_top_v = None
        else:
            causal_kin[fi, 12] = dt_s
            causal_kin[fi, 13] = 0.0
            prev_centroid_h = prev_top_h = prev_top_v = None

        prev_t = stamp
        prev_tid = tid

        rmap = np.where(rframe.valid, rframe.range_m, 0.0).astype(np.float32)
        if fi % sample_step == 0:
            bg_samples.append(rmap)
        decoded_maps.append((rmap, rframe.source_rows))

    # Converged session plane for offline HR-09 ROI labeling & z-band cylinder audit
    normal = np.asarray(refiner.normal, dtype=np.float64)
    offset_m = float(refiner.offset_m) if refiner.offset_m is not None else 1.35
    basis = _display_basis(normal)
    assert basis is not None

    # Offline static range envelope (for ROI discovery on pre-lock frames like initial lying)
    stack = np.stack(bg_samples, axis=0)
    pos_mask = stack > 0.1
    valid_cnt = pos_mask.sum(axis=0)
    masked = np.where(pos_mask, stack, -1.0)
    masked.sort(axis=0)
    S = stack.shape[0]
    idx90 = np.clip(S - 1 - np.maximum(0, (valid_cnt * 0.10).astype(np.int32)), 0, S - 1)
    rr, cc = np.indices(stack.shape[1:])
    bg_range = np.where(valid_cnt >= 3, masked[idx90, rr, cc], 0.0)

    # Pass 2: Extract classic HR-09 51-dim ROI features + build ai_labels.json + z-band audit
    roi_rf51 = np.zeros((n_frames, FEAT_DIM), dtype=np.float32)
    roi_valid = np.zeros(n_frames, dtype=np.bool_)
    fine_labels = []
    posture5_ids = np.zeros(n_frames, dtype=np.int32)
    ai_frames = {}
    z_by_posture = {}

    last_xy = None
    for fi, f in enumerate(frames):
        fine = frame_posture_for_index(spec, fi)
        p5 = collapse_to_posture5(fine)
        fine_labels.append(fine)
        posture5_ids[fi] = POSTURE_TO_ID[p5]

        seg = mm[f["offset_points"] : f["offset_points"] + f["count_points"]]
        xyz = np.column_stack((seg["x"], seg["y"], seg["z"])).astype(np.float64)
        inten = seg["intensity"].astype(np.float32)
        valid_p = np.isfinite(xyz).all(axis=1) & (np.abs(xyz).sum(axis=1) > 1e-6)
        lev = xyz[valid_p] @ basis.T
        lev[:, 2] += offset_m
        xyz_i_all = np.column_stack((lev, inten[valid_p])).astype(np.float32)

        if p5 == "none":
            # HR-09 session_load.py convention: empty frame uses full scene z >= 0.05
            frame_pts = xyz_i_all[xyz_i_all[:, 2] >= 0.05]
            if len(frame_pts) >= 30:
                roi_rf51[fi] = extract_features(frame_pts)
                roi_valid[fi] = True
            ai_frames[str(fi)] = {
                "posture": "none",
                "fine_posture": "none",
                "confidence": "high" if spec["evidence_source"].startswith("camera") else "visual_lidar",
            }
            continue

        # Locate foreground cluster center for ROI crop
        rmap, srows_grid = decoded_maps[fi]
        fg_pix = (rmap > 0.35) & (bg_range > 0.35) & ((bg_range - rmap) > 0.22)
        fg_rows = srows_grid[fg_pix]
        fg_rows = fg_rows[(fg_rows >= 0) & (fg_rows < len(seg))]
        cx = cy = r_xy = None
        if len(fg_rows) >= 20:
            flev = xyz[fg_rows] @ basis.T
            flev[:, 2] += offset_m
            keep = (flev[:, 2] >= 0.05) & (flev[:, 2] <= 2.35) & (flev[:, 0] >= 0.4) & (flev[:, 0] <= 7.0)
            flev_k = flev[keep]
            if len(flev_k) >= 25:
                cx0 = float(np.median(flev_k[:, 0]))
                cy0 = float(np.median(flev_k[:, 1]))
                in_c = np.hypot(flev_k[:, 0] - cx0, flev_k[:, 1] - cy0) <= 1.25
                if int(in_c.sum()) >= 20:
                    flev_c = flev_k[in_c]
                    cx = float(np.median(flev_c[:, 0]))
                    cy = float(np.median(flev_c[:, 1]))
                    r90 = float(np.percentile(np.hypot(flev_c[:, 0] - cx, flev_c[:, 1] - cy), 90))
                    r_xy = max(0.65, min(1.35, 1.8 * r90))
                    last_xy = (cx, cy, r_xy)

        if cx is None and last_xy is not None:
            cx, cy, r_xy = last_xy

        if cx is not None:
            # Extract foreground points inside cylinder ROI (using foreground mask for clean z-band & body ROI)
            fg_rows_valid = fg_rows
            if len(fg_rows_valid) >= 20:
                flev_all = xyz[fg_rows_valid] @ basis.T
                flev_all[:, 2] += offset_m
                fg_i_all = np.column_stack((flev_all, inten[fg_rows_valid])).astype(np.float32)
                roi = crop_roi_leveled(fg_i_all, cx, cy, r_xy, z_min=0.05, z_max=2.5)
            else:
                roi = crop_roi_leveled(xyz_i_all, cx, cy, r_xy, z_min=0.05, z_max=2.5)

            if len(roi) >= 30:
                roi_rf51[fi] = extract_features(roi)
                roi_valid[fi] = True
                zp95 = float(np.percentile(roi[:, 2], 95))
                zmax = float(np.max(roi[:, 2]))
                z_by_posture.setdefault(fine, []).append(zp95)
                ai_frames[str(fi)] = {
                    "posture": p5,
                    "fine_posture": fine,
                    "x": round(cx, 3),
                    "y": round(cy, 3),
                    "r_xy": round(r_xy, 3),
                    "n_pts": int(len(roi)),
                    "z_p95": round(zp95, 3),
                    "z_max": round(zmax, 3),
                    "confidence": "camera_verified" if spec["evidence_source"].startswith("camera") else "lidar_meta_verified",
                }
            else:
                ai_frames[str(fi)] = {"posture": "none", "fine_posture": fine, "reason": "roi_lt_30_pts"}
        else:
            ai_frames[str(fi)] = {"posture": "none", "fine_posture": fine, "reason": "no_fg_cluster"}

    del mm

    # Write per-session ai_labels.json under ML/data/hr09_ifw192s_v2/labels/
    labels_dir = out_root / "labels"
    labels_dir.mkdir(parents=True, exist_ok=True)
    label_doc = {
        "schema": "hr09_ai_labels_v2",
        "session_id": sid,
        "meta_name": desc["name"],
        "hr09_category": spec["hr09_category"],
        "subject_group": spec["subject_group"],
        "staged": spec["staged"],
        "labelled_by": "hr09_visual_audit+camera_lidar_inspection_2026-11-28",
        "evidence_source": spec["evidence_source"],
        "source_sha256": {
            "meta.json": desc["meta_sha256"],
            "points.bin": desc["points_sha256"],
        },
        "plane": {
            "normal": [round(float(x), 6) for x in normal],
            "offset_m": round(float(offset_m), 5),
        },
        "fall_event": spec["fall_event"],
        "posture_set": POSTURE_CLASSES,
        "frames": ai_frames,
    }
    label_path = labels_dir / f"{sid}.json"
    label_path.write_text(json.dumps(label_doc, ensure_ascii=False, indent=2), encoding="utf-8")

    # Save per-session compressed feature cache
    cache_dir = out_root / "caches"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_path = cache_dir / f"{sid}.npz"
    np.savez_compressed(
        cache_path,
        timestamps_s=timestamps,
        roi_rf51=roi_rf51,
        roi_valid=roi_valid,
        causal_rf51=causal_rf51,
        causal_kin=causal_kin,
        causal_obs=causal_obs,
        causal_rule_susp=causal_rule_susp,
        posture5_id=posture5_ids,
        fine_labels=np.asarray(fine_labels),
        causal_track_ids=np.asarray(causal_track_ids),
    )

    # Z-band consistency audit (HR-09 §4 R2)
    z_summary = {}
    for k, vals in sorted(z_by_posture.items()):
        z_summary[k] = {
            "frames": len(vals),
            "z_p95_min": round(float(min(vals)), 3),
            "z_p95_median": round(float(np.median(vals)), 3),
            "z_p95_max": round(float(max(vals)), 3),
        }

    non_none_declared = sum(1 for fi in range(n_frames) if collapse_to_posture5(frame_posture_for_index(spec, fi)) != "none")
    non_none_valid = int(np.sum(roi_valid & (posture5_ids != POSTURE_TO_ID["none"])))
    z_consistent = True
    if "upright" in z_summary and z_summary["upright"]["z_p95_median"] < 1.0:
        z_consistent = False
    if "fall_floor" in z_summary and z_summary["fall_floor"]["z_p95_median"] > 0.65:
        z_consistent = False
    if "lying_controlled" in z_summary and z_summary["lying_controlled"]["z_p95_median"] > 0.70:
        z_consistent = False

    return {
        "sid": sid,
        "meta_name": desc["name"],
        "hr09_category": spec["hr09_category"],
        "evidence_source": spec["evidence_source"],
        "subject_group": spec["subject_group"],
        "frames": n_frames,
        "non_none_declared": non_none_declared,
        "non_none_roi_valid": non_none_valid,
        "causal_obs_frames": int(causal_obs.sum()),
        "causal_rule_susp_frames": int(causal_rule_susp.sum()),
        "z_band_by_fine_posture": z_summary,
        "z_band_consistent": z_consistent,
        "meta_sha256": desc["meta_sha256"],
        "points_sha256": desc["points_sha256"],
        "label_sha256": file_sha256(label_path),
        "cache_sha256": file_sha256(cache_path),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=REPO_ROOT / "ML" / "data" / "hr09_ifw192s_v2")
    args = ap.parse_args()

    out_root = args.out
    out_root.mkdir(parents=True, exist_ok=True)
    g_ret = get_shared_grid()
    grid = g_ret[0] if isinstance(g_ret, tuple) else g_ret

    t0 = time.perf_counter()
    catalog = []
    for sid in ALL_17_SESSIONS:
        spec = SESSION_SPECS[sid]
        rec = build_session_artifacts(sid, spec, grid, out_root)
        catalog.append(rec)
        print(
            f"{sid:28s} | cat={rec['hr09_category']:10s} | f={rec['frames']:3d} | "
            f"roi_nonnone={rec['non_none_roi_valid']:3d}/{rec['non_none_declared']:3d} | "
            f"causal_obs={rec['causal_obs_frames']:3d} | z_ok={rec['z_band_consistent']}",
            flush=True,
        )

    cat_counts = {}
    for r in catalog:
        cat_counts[r["hr09_category"]] = cat_counts.get(r["hr09_category"], 0) + 1

    audit_doc = {
        "schema": "hr09_dataset_catalog_v2",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "data_dir_read_only": True,
        "frame_feature_sha256": file_sha256(HUMAN_ML_DIR / "frame_feature.py"),
        "grid_sha256": grid.sha256,
        "total_sessions": len(catalog),
        "total_frames": sum(r["frames"] for r in catalog),
        "category_session_counts": cat_counts,
        "all_z_band_consistent": all(r["z_band_consistent"] for r in catalog),
        "posture_classes": POSTURE_CLASSES,
        "causal_kin_names": CAUSAL_KIN_NAMES,
        "rf51_names": FEAT_NAMES,
        "semantic_honesty": {
            "staged_actions": True,
            "independent_multi_subject_clinical_gt": False,
            "labels_provenance": "synchronized camera.mjpeg visual inspection (6 sessions) + meta.name & leveled LiDAR inspection (11 sessions)",
            "real_world_accuracy_recall_fp_rate": "UNKNOWN",
        },
        "sessions": catalog,
    }
    (out_root / "DATASET_CATALOG.json").write_text(
        json.dumps(audit_doc, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        f"BUILT HR-09 v2 dataset: {len(catalog)} sessions, {audit_doc['total_frames']} frames, "
        f"z_consistent={audit_doc['all_z_band_consistent']} in {time.perf_counter()-t0:.1f}s -> {out_root}"
    )


if __name__ == "__main__":
    main()
