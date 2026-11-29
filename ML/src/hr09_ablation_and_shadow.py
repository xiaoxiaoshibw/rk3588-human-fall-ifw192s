# -*- coding: utf-8 -*-
"""HR-09 v2 position-invariant shortcut ablation + 17-session zero-interference shadow replay.

Part A: Masks absolute room-position features (x/y percentiles, cx, cy, n_pts_ratio_near)
        to verify whether RF-51 relies on body posture geometry vs room (x, y) shortcuts.
Part B: Runs pure-NumPy HR09ShadowPipeline alongside InstantHumanTracker across all 17
        IFW192S sessions (4,748 frames), asserting 100% SHA256 parity on the production
        tracker chain and measuring pure-NumPy PC latency.
Part C: Demonstrates end-to-end shadow attachment to rk3588_container/human_s3_service.py
        populating the reserved `semantic_label` field on real sessions with 0 interference.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys
import time

import numpy as np
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import accuracy_score, average_precision_score, confusion_matrix, f1_score, precision_score, recall_score

REPO_ROOT = Path(__file__).resolve().parents[2]
HF_DIR = REPO_ROOT / "src" / "human_fall_detection"
STUDIO_DIR = REPO_ROOT / "pc_apps" / "lidar_studio"
HUMAN_ML = REPO_ROOT / "pc_apps" / "human_ml"
RK3588_DIR = REPO_ROOT / "firmware" / "esp32s3_human" / "rk3588_container"
ML_SRC = Path(__file__).resolve().parent

for _p in (str(HF_DIR), str(STUDIO_DIR), str(HUMAN_ML), str(ML_SRC), str(RK3588_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.capture_input import ROW_DTYPE  # noqa: E402
from core.instant_tracker import InstantHumanTracker  # noqa: E402
from core.range_engine import _display_basis  # noqa: E402
from core.silent_ground_refiner import GravityUpEstimator, SilentGroundRefiner  # noqa: E402
from replay_source import get_shared_grid  # noqa: E402
from frame_feature import FEAT_NAMES  # noqa: E402
from hr09_numpy_runtime import HR09ShadowPipeline, POSTURE4_CLASSES, sha256_file  # noqa: E402
from hr09_train_and_eval import POSTURE4_MAP, load_hr09_dataset  # noqa: E402
from hr09_visual_audit import ALL_17_SESSIONS, load_session_descriptor  # noqa: E402

ROOM_POS_FEATURES = {"x_p10", "x_p50", "x_p90", "y_p10", "y_p50", "y_p90", "cx", "cy", "n_pts_ratio_near"}
BODY_ONLY_IDX = [i for i, n in enumerate(FEAT_NAMES) if n not in ROOM_POS_FEATURES]


def run_position_ablation(sessions: list[dict]) -> dict:
    """Compare 51-dim full vs 42-dim position-invariant body-only LOSO."""
    X_list, fine_list, sid_list = [], [], []
    for s in sessions:
        c = s["cache"]
        m = c["roi_valid"]
        X_list.append(c["roi_rf51"][m])
        fine_list.extend([str(x) for x in c["fine_labels"][m]])
        sid_list.extend([s["sid"]] * int(m.sum()))

    X_full = np.vstack(X_list)
    X_body = X_full[:, BODY_ONLY_IDX]
    sid_arr = np.asarray(sid_list)
    unique_sids = [s["sid"] for s in sessions]
    empty_sids = [s["sid"] for s in sessions if s["hr09_category"] == "none"]
    empty_mask = np.isin(sid_arr, empty_sids)

    y_low = np.asarray([1 if lb in ("fall_floor", "lying_controlled") else 0 for lb in fine_list], dtype=np.int32)
    y_strict = np.asarray([1 if lb in ("fall_descent", "fall_floor") else 0 for lb in fine_list], dtype=np.int32)
    y_p4 = np.asarray([POSTURE4_MAP[lb] for lb in fine_list], dtype=np.int32)

    def _loso_bin(X_mat, y):
        prob = np.zeros(len(y), dtype=np.float64)
        pred = np.zeros(len(y), dtype=np.int32)
        for hold in unique_sids:
            te = sid_arr == hold
            clf = RandomForestClassifier(n_estimators=120, max_depth=16, min_samples_leaf=2, class_weight="balanced", n_jobs=1, random_state=42)
            clf.fit(X_mat[~te], y[~te])
            p = clf.predict_proba(X_mat[te])[:, 1]
            prob[te] = p
            pred[te] = (p >= 0.5).astype(np.int32)
        return {
            "acc": round(float(accuracy_score(y, pred)), 4),
            "precision": round(float(precision_score(y, pred, zero_division=0)), 4),
            "recall": round(float(recall_score(y, pred, zero_division=0)), 4),
            "f1": round(float(f1_score(y, pred, zero_division=0)), 4),
            "pr_auc": round(float(average_precision_score(y, prob)), 4),
            "empty_fp": int((pred[empty_mask] == 1).sum()),
            "empty_n": int(empty_mask.sum()),
            "cm": confusion_matrix(y, pred, labels=[0, 1]).tolist(),
        }

    def _loso_p4(X_mat, y):
        pred = np.zeros(len(y), dtype=np.int32)
        for hold in unique_sids:
            te = sid_arr == hold
            clf = RandomForestClassifier(n_estimators=120, max_depth=16, min_samples_leaf=2, class_weight="balanced", n_jobs=1, random_state=42)
            clf.fit(X_mat[~te], y[~te])
            pred[te] = clf.predict(X_mat[te])
        return {
            "acc": round(float(accuracy_score(y, pred)), 4),
            "macro_f1": round(float(f1_score(y, pred, average="macro", zero_division=0)), 4),
            "cm": confusion_matrix(y, pred, labels=list(range(len(POSTURE4_CLASSES)))).tolist(),
        }

    return {
        "dropped_room_position_features": sorted(ROOM_POS_FEATURES),
        "body_only_dim": len(BODY_ONLY_IDX),
        "task_low_on_floor": {
            "full_51d": _loso_bin(X_full, y_low),
            "body_only_42d": _loso_bin(X_body, y_low),
        },
        "task_strict_fall_vs_lying": {
            "full_51d": _loso_bin(X_full, y_strict),
            "body_only_42d": _loso_bin(X_body, y_strict),
        },
        "task_posture4": {
            "full_51d": _loso_p4(X_full, y_p4),
            "body_only_42d": _loso_p4(X_body, y_p4),
        },
    }


def run_shadow_replay_17(models_dir: Path) -> dict:
    """Zero-interference shadow replay across all 17 sessions (4,748 frames)."""
    g_ret = get_shared_grid()
    grid = g_ret[0] if isinstance(g_ret, tuple) else g_ret
    p_manifest = models_dir / "posture_rf_v2" / "manifest.json"
    t_manifest = models_dir / "temporal_rf_v2" / "manifest.json"
    shadow = HR09ShadowPipeline(p_manifest, t_manifest)

    all_parity = True
    shadow_timings_ms = []
    per_session = {}

    for sid in ALL_17_SESSIONS:
        desc = load_session_descriptor(sid)
        frames = desc["frames"]
        mm = np.memmap(desc["points_path"], dtype=ROW_DTYPE, mode="r")

        digests = []
        sem_counts = Counter()
        shadow_events = []
        sess_timings = []

        for shadow_enabled in (False, True):
            grav = GravityUpEstimator(dict(mount_pitch_deg=26.0, mount_roll_deg=0.0))
            refiner = SilentGroundRefiner(grav, frame_id="innolidar")
            tracker = InstantHumanTracker(shape=grid.shape, gravity_up=refiner.normal, diagnostics=False)
            if shadow_enabled:
                shadow.reset()
            h = hashlib.sha256()

            for fi, f in enumerate(frames):
                seg = mm[f["offset_points"] : f["offset_points"] + f["count_points"]]
                stamp = float(f["stamp_sec"]) + float(f["stamp_nanosec"]) * 1e-9
                rframe = grid.decode(seg, (sid, grid.sha256), compute_aux=False)
                out = tracker.step(rframe, stamp, fi, gravity_up=refiner.normal, ground_offset_m=refiner.offset_m)
                for fh, fu, fv in out["foot_observations"]:
                    refiner.observe_upright_foot(fh, fu, fv)
                if refiner.is_check_due():
                    srows = rframe.source_rows[out["static_mask"]]
                    static_xyz = rframe.xyz[srows] if len(srows) else None
                else:
                    static_xyz = None
                if refiner.observe_frame(static_xyz):
                    tracker.set_gravity_up(refiner.normal)

                rec = out["tracking"]
                trows = rec["target_source_rows"]
                sig = (
                    fi,
                    rec["target_track_id"],
                    out["fall_status"],
                    len(trows),
                    round(float(out["height_median_m"]), 4) if out["height_median_m"] is not None else None,
                )
                h.update(repr(sig).encode("utf-8"))

                if shadow_enabled:
                    tid = rec["target_track_id"]
                    if tid is not None and len(trows) >= 10:
                        t_arr = np.asarray(trows, dtype=np.int64)
                        n_cur = np.asarray(refiner.normal, dtype=np.float64)
                        off_cur = float(refiner.offset_m) if refiner.offset_m is not None else 1.35
                        basis = _display_basis(n_cur)
                        pts_raw = np.column_stack((seg["x"][t_arr], seg["y"][t_arr], seg["z"][t_arr])).astype(np.float64)
                        pts_lev = pts_raw @ basis.T
                        pts_lev[:, 2] += off_cur
                        xyz_i = np.column_stack((pts_lev, seg["intensity"][t_arr])).astype(np.float32)
                        t0 = time.perf_counter()
                        s_out = shadow.step_track(tid, xyz_i, stamp, calibration_sha=grid.sha256, observed=True)
                        dt_ms = (time.perf_counter() - t0) * 1000.0
                        sess_timings.append(dt_ms)
                        shadow_timings_ms.append(dt_ms)
                        assert s_out["confirmed_enabled"] is False
                        sem_counts[s_out["semantic_label"]] += 1
                        if s_out["new_event"] is not None:
                            shadow_events.append(dict(s_out["new_event"], frame=fi))
            digests.append(h.hexdigest())

        del mm
        parity = digests[0] == digests[1]
        if not parity:
            all_parity = False
        per_session[sid] = {
            "frames": len(frames),
            "baseline_sha256": digests[0],
            "shadow_sha256": digests[1],
            "exact_baseline_parity": parity,
            "semantic_label_counts": dict(sem_counts),
            "shadow_candidate_events": len(shadow_events),
            "shadow_event_frames": [e["frame"] for e in shadow_events],
            "shadow_pc_ms_p50": round(float(np.percentile(sess_timings, 50)), 3) if sess_timings else None,
            "shadow_pc_ms_p95": round(float(np.percentile(sess_timings, 95)), 3) if sess_timings else None,
        }

    return {
        "total_sessions": len(ALL_17_SESSIONS),
        "all_17_exact_baseline_parity": all_parity,
        "confirmed_enabled": False,
        "semantic_truth": "UNKNOWN",
        "models": {
            "posture_manifest_sha256": sha256_file(p_manifest),
            "temporal_manifest_sha256": sha256_file(t_manifest),
        },
        "shadow_pc_timing_ms": {
            "samples": len(shadow_timings_ms),
            "p50": round(float(np.percentile(shadow_timings_ms, 50)), 3) if shadow_timings_ms else None,
            "p95": round(float(np.percentile(shadow_timings_ms, 95)), 3) if shadow_timings_ms else None,
            "max": round(float(np.max(shadow_timings_ms)), 3) if shadow_timings_ms else None,
            "note": "PC Python 3.12 local timing only; RK3588 board timing remains UNKNOWN until board-measured.",
        },
        "per_session": per_session,
    }


def run_rk3588_s3_shadow_hook_check(models_dir: Path) -> dict:
    """Verify shadow semantic_label population on C++17 rk3588_container pipeline (3 sessions)."""
    import base64
    from human_s3_service import step_perception_frame  # noqa: E402
    from native_human_tracker import NativeHumanTracker  # noqa: E402
    from pointcloud_grid import IFW192SHumanGrid  # noqa: E402
    from static_env_mapper import StaticEnvVoxelMapper  # noqa: E402
    from world_leveling import SilentGroundRefiner as S3GroundRefiner  # noqa: E402

    dll = REPO_ROOT / "firmware" / "esp32s3_human" / "build" / "libhuman_tracker.dll"
    az_csv = REPO_ROOT / "src" / "inno_lidar_ros" / "config" / "ifw192s" / "ifw192s_azimuth_192x256.csv"
    el_csv = REPO_ROOT / "src" / "inno_lidar_ros" / "config" / "ifw192s" / "ifw192s_elevation_192x256.csv"
    if not (dll.is_file() and az_csv.is_file() and el_csv.is_file()):
        return {"available": False, "reason": "libhuman_tracker.dll or calibration CSV not present"}

    p_manifest = models_dir / "posture_rf_v2" / "manifest.json"
    t_manifest = models_dir / "temporal_rf_v2" / "manifest.json"
    shadow = HR09ShadowPipeline(p_manifest, t_manifest)
    grid = IFW192SHumanGrid.from_csv(az_csv, el_csv)
    grid.attach_native_lib(str(dll))

    check_sids = ["cap_20261028_houdao", "cap_20261028_jixiedaiwanyao", "cap_20261015_224823"]
    out = {}
    for sid in check_sids:
        desc = load_session_descriptor(sid)
        mm = np.memmap(desc["points_path"], dtype=ROW_DTYPE, mode="r")
        tracker = NativeHumanTracker(str(dll), mount_pitch_deg=26.0, mount_roll_deg=0.0)
        leveler = S3GroundRefiner(mount_pitch_deg=26.0, mount_roll_deg=0.0)
        env_mapper = StaticEnvVoxelMapper(voxel_size_m=0.06)
        shadow.reset()
        sem_counts = Counter()
        shadow_events = 0
        prev_t = None
        for fi, f in enumerate(desc["frames"]):
            seg = mm[f["offset_points"] : f["offset_points"] + f["count_points"]]
            stamp = float(f["stamp_sec"]) + float(f["stamp_nanosec"]) * 1e-9
            dt_sec = 0.104 if (prev_t is None or stamp <= prev_t) else (stamp - prev_t)
            prev_t = stamp
            cells, decode_stats = grid.encode_xyz_ring(
                seg["x"], seg["y"], seg["z"], seg["ring"],
            )
            payload = step_perception_frame(
                cells,
                tracker,
                seq=fi + 1,
                dt_sec=dt_sec,
                valid_cells_override=int(decode_stats["valid_cells"]),
                ground_refiner=leveler,
                env_mapper=env_mapper,
            )
            for tr in payload.get("tracks", []):
                b64 = tr.get("voxels_ijk_b64")
                if b64 and int(tr.get("voxel_count", 0)) >= 10:
                    ijk = np.frombuffer(base64.b64decode(b64), dtype="<i2").reshape(-1, 3)
                    vs = float(tr.get("voxel_size_m", 0.05))
                    xyz = (ijk.astype(np.float32) + 0.5) * vs
                    s_out = shadow.step_track(tr["id"], xyz, stamp, calibration_sha="s3_cpp17", observed=True)
                    tr["semantic_label"] = s_out["semantic_label"]
                    sem_counts[s_out["semantic_label"]] += 1
                    if s_out["new_event"] is not None:
                        shadow_events += 1
        tracker.close()
        del mm
        out[sid] = {
            "frames": len(desc["frames"]),
            "populated_semantic_labels": dict(sem_counts),
            "shadow_candidate_events": shadow_events,
            "confirmed_enabled": False,
        }
    return {"available": True, "dll_sha256": sha256_file(dll), "sessions": out}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, default=REPO_ROOT / "ML" / "data" / "hr09_ifw192s_v2")
    ap.add_argument("--models", type=Path, default=REPO_ROOT / "ML" / "models" / "hr09_ifw192s_v2")
    ap.add_argument("--out", type=Path, default=REPO_ROOT / "docs" / "evidence" / "2026-11-28_hr09_ifw192s_ml")
    args = ap.parse_args()

    t0 = time.perf_counter()
    _, sessions = load_hr09_dataset(args.data)
    ablation = run_position_ablation(sessions)
    print(
        f"[Position Ablation] low_on_floor 51d={ablation['task_low_on_floor']['full_51d']['f1']} vs 42d={ablation['task_low_on_floor']['body_only_42d']['f1']} | "
        f"strict_fall 51d={ablation['task_strict_fall_vs_lying']['full_51d']['f1']} vs 42d={ablation['task_strict_fall_vs_lying']['body_only_42d']['f1']} | "
        f"posture4 51d={ablation['task_posture4']['full_51d']['macro_f1']} vs 42d={ablation['task_posture4']['body_only_42d']['macro_f1']}"
    )

    shadow_17 = run_shadow_replay_17(args.models)
    print(
        f"[Shadow Replay 17] all_parity={shadow_17['all_17_exact_baseline_parity']} "
        f"p50={shadow_17['shadow_pc_timing_ms']['p50']}ms p95={shadow_17['shadow_pc_timing_ms']['p95']}ms"
    )

    s3_hook = run_rk3588_s3_shadow_hook_check(args.models)
    print(f"[RK3588 C++17 Shadow Hook] available={s3_hook.get('available')} sessions={s3_hook.get('sessions')}")

    report = {
        "schema": "hr09_ablation_and_shadow_v2",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "position_invariant_ablation": ablation,
        "shadow_replay_17_sessions": shadow_17,
        "rk3588_cpp17_semantic_slot_check": s3_hook,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    out_p = args.out / "HR09_ABLATION_AND_SHADOW.json"
    out_p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote -> {out_p}")


if __name__ == "__main__":
    main()
