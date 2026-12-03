"""Unified perception pipeline & live algorithm architecture descriptor for RK3588 :8896.

Orchestrates:
  1. C++17 NativeHumanTracker (primary multi-person tracking & rule-based fall detection)
  2. SilentGroundRefiner + StaticEnvVoxelMapper (anti-ghost 3D room modeling)
  3. RangePreview2DEncoder (128x96 2D depth heatmap)
  4. Shared human voxel decode (decodes base64 voxels once for both ML shadows)
  5. Optional read-only HR-09 v2 shadow (RF51 posture + temporal fall)
  6. Optional read-only HR-10 shadow (SKEL15 3D skeleton memory + incremental Lite-STGCN + FOV guard)
  7. Dual-shadow read-only consensus metadata (`semantic_consensus`, `fall_consensus`)

Hard boundaries: confirmed_enabled=False, semantic_truth='UNKNOWN', real_human_mpjpe_mm='UNKNOWN',
rk3588_board_latency_ms='UNKNOWN'; ML shadows NEVER mutate C++17 primary rule chain.
Python 3.8.10+ and NumPy 1.17.4+ compatible.
"""
import base64
import time

import numpy as np

from macro_body_pose import map_macro_posture_to_3class
from world_leveling import STAGE_REFINED_PLANE

VALID_SEMANTIC_SOURCES = ("auto", "hr10", "hr09", "macro_body", "geom")


def decode_track_voxels(tracks):
    """Decode each locked track's base64 int16 voxels ONCE into world float32 (N, 3) arrays."""
    decoded = {}
    for tr in tracks:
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
            decoded[str(tr.get("id"))] = (ijk.astype(np.float32) + np.float32(0.5)) * np.float32(vs)
        except Exception:
            continue
    return decoded


def annotate_dual_shadow_consensus(tracks, semantic_source_pref="auto"):
    """Attach strictly read-only multi-source posture consensus & primary display fields per track.

    Hard contracts:
      - NEVER mutates C++17 `fall_state` / `fall_reason` / `id` / `bbox` / `world_xyz_m`.
      - Preserves raw 4-class `macro_posture_label` and legacy `hr09_*` / `hr10_*` fields.
      - Unified 3-class posture comparison (`posture_consensus`) across active sources.
      - `auto` keeps ML-first priority; falls back to `macro_body` ONLY when neither ML shadow
        provides a valid posture on that track.
      - Physical `macro_collapse_score` NEVER populates ML `posture_probs` / `fall_event_prob`,
        and NEVER increments `fall_consensus.agree_count`.
    """
    pref = semantic_source_pref if semantic_source_pref in VALID_SEMANTIC_SOURCES else "auto"
    for tr in tracks:
        h09_raw = tr.get("hr09_posture_label")
        h10_raw = tr.get("hr10_posture_label")
        h09_lbl = h09_raw if (h09_raw and h09_raw != "unknown") else None
        h10_lbl = h10_raw if (h10_raw and h10_raw != "unknown") else None
        h09_st = tr.get("hr09_fall_candidate_state")
        h10_st = tr.get("hr10_fall_candidate_state")
        fov_guard = bool(tr.get("hr10_fov_edge_truncated", False))

        mb_raw = tr.get("macro_posture_label")
        if mb_raw is None and isinstance(tr.get("macro_body"), dict):
            mb_raw = tr["macro_body"].get("posture_label")
        mb_3cls = map_macro_posture_to_3class(mb_raw)
        tr["macro_posture_3class"] = mb_3cls

        # Legacy dual-shadow consensus field (backward compatible)
        if h09_lbl and h10_lbl:
            consensus = "agree" if h09_lbl == h10_lbl else "conflict"
        elif h10_lbl:
            consensus = "hr10_only"
        elif h09_lbl:
            consensus = "hr09_only"
        elif mb_3cls:
            consensus = "macro_only"
        else:
            consensus = "geom_only"

        # Unified 3-class posture consensus across all active sources (HR-10, HR-09, MacroBody)
        active_3cls = []
        if h10_lbl:
            active_3cls.append(h10_lbl)
        if h09_lbl:
            active_3cls.append(h09_lbl)
        if mb_3cls:
            active_3cls.append(mb_3cls)
        if len(active_3cls) >= 2:
            posture_consensus = "agree" if len(set(active_3cls)) == 1 else "conflict"
        elif len(active_3cls) == 1:
            posture_consensus = "single_source"
        else:
            posture_consensus = "none"

        cpp_fall = tr.get("fall_state") == "FALL_SUSPECTED"
        h09_fall = h09_st == "fall_candidate_active"
        h10_fall = h10_st == "fall_candidate_active"
        # Physical collapse score NEVER increments fall_consensus.agree_count
        agree_cnt = int(cpp_fall) + int(h09_fall) + int(h10_fall)

        tr["semantic_consensus"] = consensus
        tr["posture_consensus"] = posture_consensus
        tr["fall_consensus"] = {
            "cpp": cpp_fall,
            "hr09": h09_fall,
            "hr10": h10_fall,
            "fov_guarded": fov_guard,
            "agree_count": agree_cnt,
        }

        # Deterministic per-track display source resolution (identical to human_s3_lib.js resolveSemanticDisplay)
        chosen_src = "geom"
        if pref == "geom":
            chosen_src = "geom"
        elif pref == "macro_body":
            chosen_src = "macro_body" if mb_3cls else "geom"
        elif pref == "hr10":
            chosen_src = "hr10" if h10_lbl else "geom"
        elif pref == "hr09":
            chosen_src = "hr09" if h09_lbl else "geom"
        else:
            # auto: preserve ML-first priority; fall back to macro_body ONLY when neither ML shadow is usable
            if h10_lbl and h09_lbl:
                c10 = tr.get("hr10_posture_confidence")
                c09 = tr.get("hr09_posture_confidence")
                c10_f = float(c10) if c10 is not None else 0.0
                c09_f = float(c09) if c09 is not None else 0.0
                if h10_lbl != h09_lbl and c10_f >= c09_f:
                    chosen_src = "hr10"
                else:
                    chosen_src = "hr09"
            elif h10_lbl:
                chosen_src = "hr10"
            elif h09_lbl:
                chosen_src = "hr09"
            elif mb_3cls:
                chosen_src = "macro_body"
            else:
                chosen_src = "geom"

        if chosen_src == "hr10":
            tr["semantic_label"] = h10_lbl
            tr["semantic_confidence"] = tr.get("hr10_posture_confidence")
            tr["posture_probs"] = tr.get("hr10_posture_probs")
            tr["fall_event_prob"] = tr.get("hr10_fall_event_prob")
            tr["fall_candidate_state"] = h10_st
            tr["semantic_source"] = "hr10"
        elif chosen_src == "hr09":
            tr["semantic_label"] = h09_lbl
            tr["semantic_confidence"] = tr.get("hr09_posture_confidence")
            tr["posture_probs"] = tr.get("hr09_posture_probs")
            tr["fall_event_prob"] = tr.get("hr09_fall_event_prob")
            tr["fall_candidate_state"] = h09_st
            tr["semantic_source"] = "hr09"
        elif chosen_src == "macro_body":
            tr["semantic_label"] = mb_3cls
            tr["semantic_confidence"] = None
            tr["posture_probs"] = None
            tr["fall_event_prob"] = None
            tr["fall_candidate_state"] = None
            tr["semantic_source"] = "macro_body"
        else:
            tr["semantic_label"] = None
            tr["semantic_confidence"] = None
            tr["posture_probs"] = None
            tr["fall_event_prob"] = None
            tr["fall_candidate_state"] = None
            tr["semantic_source"] = "geom"


def step_perception_frame(
    cells,
    tracker,
    *,
    seq,
    dt_sec,
    decode_ms=0.0,
    valid_cells_override=None,
    ground_refiner=None,
    env_mapper=None,
    env_wait_frames=20,
    recv_wall_ms=None,
    recv_mono_ms=None,
    preview_encoder=None,
    macro_body_sidecar=None,
    hr09_sidecar=None,
    hr10_sidecar=None,
    fast_forward=False,
    stamp_s=None,
    calibration_sha="default",
    playback_info=None,
    semantic_source_pref="auto",
):
    """Run one unified frame through C++17 tracker + SilentGroundRefiner + StaticEnvVoxelMapper + optional 2D preview, MacroBody, HR-09 & HR-10 shadow."""
    step_res = tracker.step(cells, dt_sec=dt_sec, extract_human_voxels=True)
    tracker_ms = step_res["tracker_ms"]

    env_t0 = time.perf_counter()
    plane_summary = None
    env_summary = None

    if ground_refiner is not None:
        foot_changed = False
        for tr in step_res.get("tracks", ()):
            if tr.get("fall_state") == "UPRIGHT" and tr.get("height_m", 0.0) >= 0.95:
                wxyz = tr.get("world_xyz_m") or [0.0, 0.0, 0.0]
                if ground_refiner.observe_upright_foot(tr.get("h_p05", 0.0), wxyz[0], wxyz[1]):
                    foot_changed = True

        static_pts = tracker.extract_static_points(2000) if ground_refiner.is_check_due() else None
        plane_changed = ground_refiner.observe_frame(static_pts) or foot_changed
        plane_summary = ground_refiner.summary_dict()
        if plane_changed:
            n = ground_refiner.normal
            tracker.set_world_plane(float(n[0]), float(n[1]), float(n[2]), ground_refiner.effective_offset_m)

    if env_mapper is not None:
        if plane_summary is not None:
            env_mapper.on_plane_updated(plane_summary)
        ready_for_env = (
            ground_refiner is None
            or ground_refiner.stage == STAGE_REFINED_PLANE
            or ground_refiner.frames_seen >= env_wait_frames
        )
        if ready_for_env and not env_mapper.is_frozen:
            fidx = step_res.get("frame_index", 0)
            if not env_mapper.is_converged or (fidx % 25 == 0):
                static_vox = tracker.extract_static_voxels(voxel_size_m=env_mapper.voxel_size_m)
                env_mapper.ingest_voxels(static_vox, plane_summary=plane_summary)
        env_summary = env_mapper.status_summary()

    env_ms = round((time.perf_counter() - env_t0) * 1000.0, 3)

    preview_2d = None
    preview_ms = 0.0
    if preview_encoder is not None:
        p_t0 = time.perf_counter()
        preview_2d = preview_encoder.encode_cells(cells)
        preview_ms = round((time.perf_counter() - p_t0) * 1000.0, 3)

    tracks = step_res.get("tracks", [])
    eff_stamp = (
        float(stamp_s)
        if stamp_s is not None
        else (float(step_res.get("frame_index", 0)) * max(0.01, float(dt_sec)))
    )

    # Decode human voxels ONCE and share across MacroBody, HR-09, and HR-10 read-only sidecars
    need_vox = bool(
        tracks
        and (
            (macro_body_sidecar is not None and macro_body_sidecar.enabled)
            or (hr09_sidecar is not None and hr09_sidecar.enabled)
            or (hr10_sidecar is not None and hr10_sidecar.enabled)
        )
    )
    decoded_voxels = decode_track_voxels(tracks) if need_vox else None

    macro_summary = None
    macro_ms = 0.0
    if macro_body_sidecar is not None:
        macro_summary = macro_body_sidecar.annotate_tracks(
            tracks,
            eff_stamp,
            decoded_voxels=decoded_voxels,
        )
        macro_ms = float(macro_summary.get("macro_ms", 0.0) or 0.0)

    hr09_summary = None
    hr09_ms = 0.0
    if hr09_sidecar is not None:
        hr09_summary = hr09_sidecar.annotate_tracks(
            tracks,
            eff_stamp,
            calibration_sha=calibration_sha,
            decoded_voxels=decoded_voxels,
        )
        hr09_ms = float(hr09_summary.get("shadow_ms", 0.0) or 0.0)

    hr10_summary = None
    hr10_ms = 0.0
    if hr10_sidecar is not None:
        fill_shared = hr09_sidecar is None or not hr09_sidecar.enabled
        hr10_summary = hr10_sidecar.annotate_tracks(
            tracks,
            eff_stamp,
            fill_shared_semantic=fill_shared,
            fast_forward=bool(fast_forward),
            decoded_voxels=decoded_voxels,
        )
        hr10_ms = float(hr10_summary.get("shadow_ms", 0.0) or 0.0)

    if tracks and (macro_body_sidecar is not None or hr09_sidecar is not None or hr10_sidecar is not None):
        annotate_dual_shadow_consensus(tracks, semantic_source_pref=semantic_source_pref)

    total_ms = round(
        float(decode_ms)
        + float(tracker_ms)
        + float(env_ms)
        + float(preview_ms)
        + float(macro_ms)
        + float(hr09_ms)
        + float(hr10_ms),
        3,
    )

    valid_cells = (
        int(valid_cells_override)
        if valid_cells_override is not None
        else int(step_res.get("valid_cells", len(cells)))
    )
    frame = {
        "seq": int(seq),
        "state": step_res["state"] if step_res.get("ok") else "UNKNOWN",
        "warmup": 0,
        "locked": step_res.get("locked", 0),
        "candidates": step_res.get("candidates", 0),
        "tentative": step_res.get("tentative", 0),
        "valid_cells": step_res.get("valid_cells", valid_cells),
        "fg_seeds": step_res.get("fg_seeds", 0),
        "fall_suspected": step_res.get("fall_suspected", 0),
        "human_voxels_total": step_res.get("human_voxels_total", 0),
        "records": valid_cells,
        "materialize_ms": round(float(decode_ms), 3),
        "tracker_ms": tracker_ms,
        "env_ms": env_ms,
        "preview_ms": preview_ms,
        "macro_ms": macro_ms,
        "hr09_ms": hr09_ms,
        "hr10_ms": hr10_ms,
        "latency_ms": total_ms,
        "pipeline_stages": {
            "decode_ms": round(float(decode_ms), 3),
            "tracker_ms": tracker_ms,
            "env_ms": env_ms,
            "preview_ms": preview_ms,
            "macro_ms": macro_ms,
            "hr09_ms": hr09_ms,
            "hr10_ms": hr10_ms,
            "total_ms": total_ms,
            "budget_ms": 100.0,
        },
        "tracks": tracks,
        "plane": plane_summary,
        "env_map": env_summary,
        "confirmed_enabled": False,
        "semantic_truth": "UNKNOWN",
    }
    if preview_2d is not None:
        frame["preview_2d"] = preview_2d
    if macro_summary is not None:
        frame["macro_body"] = macro_summary
    if hr09_summary is not None:
        frame["hr09_shadow"] = hr09_summary
    if hr10_summary is not None:
        frame["hr10_shadow"] = hr10_summary
    if playback_info is not None:
        frame["playback"] = playback_info
    if recv_wall_ms is not None:
        frame["host_wall_ms"] = recv_wall_ms
    if recv_mono_ms is not None:
        frame["host_mono_ms"] = recv_mono_ms
    return frame


def process_cloud_payload(
    raw_payload,
    grid,
    tracker,
    *,
    prev_stamp_s=None,
    previous_seq=None,
    recv_wall_ms=None,
    recv_mono_ms=None,
    ground_refiner=None,
    env_mapper=None,
    preview_encoder=None,
    macro_body_sidecar=None,
    hr09_sidecar=None,
    hr10_sidecar=None,
    semantic_source_pref="auto",
):
    """Decode one ROS1 PointCloud2 frame and run unified tracking + leveling + env mapping."""
    cloud, cells, decode_stats = grid.decode_cloud_bytes(raw_payload)
    seq = int(cloud.header.seq)
    stamp_s = float(cloud.header.stamp.secs) + float(cloud.header.stamp.nsecs) * 1e-9
    seq_gap = previous_seq is not None and seq != (previous_seq + 1) % (2 ** 32)
    if prev_stamp_s is None or stamp_s <= prev_stamp_s:
        dt_sec = 0.104
    else:
        dt_sec = stamp_s - prev_stamp_s

    frame = step_perception_frame(
        cells,
        tracker,
        seq=seq,
        dt_sec=dt_sec,
        decode_ms=decode_stats["decode_ms"],
        valid_cells_override=decode_stats["valid_cells"],
        ground_refiner=ground_refiner,
        env_mapper=env_mapper,
        recv_wall_ms=recv_wall_ms,
        recv_mono_ms=recv_mono_ms,
        preview_encoder=preview_encoder,
        macro_body_sidecar=macro_body_sidecar,
        hr09_sidecar=hr09_sidecar,
        hr10_sidecar=hr10_sidecar,
        stamp_s=stamp_s,
        calibration_sha=getattr(grid, "sha256", "default"),
        semantic_source_pref=semantic_source_pref,
    )
    return frame, seq, stamp_s, seq_gap, decode_stats


def _ring_pct(ring, q):
    return round(float(np.percentile(ring, q)), 3) if len(ring) >= 3 else None


def build_architecture_descriptor(hub):
    """Build live 6-stage algorithm architecture DAG + latency/budget/contract payload for GET /api/architecture."""
    h = hub.health()
    metrics = h.get("metrics") or {}
    device = h.get("device") or {}
    plane = h.get("plane") or {}
    env_map = h.get("env_map") or {}
    macro = h.get("macro_body") or {}
    hr09 = h.get("hr09_shadow") or {}
    hr10 = h.get("hr10_shadow") or {}

    with hub._lock:
        decode_p50 = _ring_pct(hub._decode_ms_ring, 50.0)
        decode_p95 = _ring_pct(hub._decode_ms_ring, 95.0)
        tracker_p50 = _ring_pct(hub._tracker_ms_ring, 50.0)
        tracker_p95 = _ring_pct(hub._tracker_ms_ring, 95.0)
        env_p50 = _ring_pct(hub._env_ms_ring, 50.0)
        preview_p50 = _ring_pct(hub._preview_ms_ring, 50.0)
        macro_p50 = _ring_pct(getattr(hub, "_macro_ms_ring", ()), 50.0)
        hr09_p50 = _ring_pct(hub._hr09_ms_ring, 50.0)
        hr10_p50 = _ring_pct(hub._hr10_ms_ring, 50.0)
        total_p50 = _ring_pct(hub._total_ms_ring, 50.0)
        total_p95 = _ring_pct(hub._total_ms_ring, 95.0)
        samples = len(hub._total_ms_ring)
        sem_pref = getattr(hub, "_semantic_source_pref", "auto")

    cache_stats = None
    has_camera = bool(h.get("live_camera_url"))
    if hub._controller is not None:
        cache_stats = hub._controller.cache_summary()
        src_p = hub._controller.sources_payload()
        pb = src_p.get("playback") or {}
        if pb.get("has_camera"):
            has_camera = True

    budget_ms = 100.0
    ref_total = total_p50 if total_p50 is not None else (metrics.get("last_total_ms") or 0.0)
    budget_pct = round(min(999.0, (float(ref_total) / budget_ms) * 100.0), 1) if ref_total else 0.0
    max_hz = round(1000.0 / float(ref_total), 1) if ref_total and float(ref_total) > 0.01 else None

    nodes = [
        {
            "id": "ingest_grid",
            "title": "IFW192S 球面网格编码",
            "short": "C++17 LUT",
            "group": "primary",
            "status": "active" if h.get("input_status") == "streaming" else "waiting",
            "last_ms": metrics.get("last_decode_ms"),
            "p50_ms": decode_p50,
            "p95_ms": decode_p95,
            "impl": "human_core_c_api.cpp (196KB L2 菱形角 LUT + 扫描预测)",
            "detail": "有效网格 {} 单元 · 输入模式 {}".format(
                metrics.get("last_valid_cells") or 0, h.get("input_mode")
            ),
        },
        {
            "id": "cpp17_tracker",
            "title": "C++17 多人追踪与跌倒规则链",
            "short": "主规则链",
            "group": "primary",
            "status": "alert" if (h.get("fall_suspected") or 0) > 0 else "active",
            "last_ms": metrics.get("last_tracker_ms"),
            "p50_ms": tracker_p50,
            "p95_ms": tracker_p95,
            "impl": "human_tracker.cpp (1.03 MB 静态工作区 · 0 堆分配)",
            "detail": "锁定 {}/{} 人 · 疑似跌倒 {} · 唯一主告警权威".format(
                h.get("locked") or 0, h.get("max_concurrent_tracks") or 12, h.get("fall_suspected") or 0
            ),
            "workspace_bytes": device.get("workspace_bytes", 1032192),
            "mutates_alarm": True,
        },
        {
            "id": "ground_env",
            "title": "静默地平面与静态3D环境体素",
            "short": "防鬼影房间",
            "group": "primary",
            "status": "active" if env_map.get("converged") else "warming",
            "last_ms": metrics.get("last_env_ms"),
            "p50_ms": env_p50,
            "impl": "world_leveling.py + static_env_mapper.py (6cm 体素)",
            "detail": "地平面 {} · 静态体素 {} ({})".format(
                plane.get("stage") or "init",
                (env_map.get("counts") or {}).get("total", 0),
                "已收敛" if env_map.get("converged") else "建图中",
            ),
        },
        {
            "id": "preview_2d",
            "title": "2D 深度热图编码",
            "short": "128×96 PNG",
            "group": "aux",
            "status": "active",
            "last_ms": metrics.get("last_preview_ms"),
            "p50_ms": preview_p50,
            "impl": "preview_2d.py (2x 下采样 Turbo 色图)",
            "detail": "轻量化深度图旁路编码",
        },
        {
            "id": "macro_body",
            "title": "物理宏体态引擎 (3锚点 + 主轴倾角 + 3D椭球)",
            "short": "物理宏体态",
            "group": "primary",
            "status": "active" if macro.get("enabled") else "standby",
            "last_ms": metrics.get("last_macro_ms"),
            "p50_ms": macro_p50,
            "impl": "macro_body_pose.py (纯物理 PCA 主轴 + 3锚点 + 身高记忆 · 零训练)",
            "detail": "活跃体态 {} · 零肢体臆测 · confirmed=false".format(macro.get("active_bodies") or 0),
            "read_only_shadow": True,
        },
        {
            "id": "hr09_shadow",
            "title": "HR-09 v2 体素 RF51 姿态/时序影子",
            "short": "HR-09 影子",
            "group": "shadow",
            "status": "active" if hr09.get("enabled") else ("standby" if hr09.get("available") else "unavailable"),
            "last_ms": metrics.get("last_hr09_ms"),
            "p50_ms": hr09_p50,
            "impl": "hr09_numpy_runtime.py (纯 NumPy RF51 + 时序森林)",
            "detail": "只读影子 · confirmed=false · 共享体素解码",
            "model_sha256": (hr09.get("posture_model_sha256") or "")[:12] or None,
            "read_only_shadow": True,
        },
        {
            "id": "hr10_shadow",
            "title": "HR-10 SKEL15 3D骨架 + 增量 Lite-STGCN",
            "short": "HR-10 3D骨架",
            "group": "shadow",
            "status": "active" if hr10.get("enabled") else ("standby" if hr10.get("available") else "unavailable"),
            "last_ms": metrics.get("last_hr10_ms"),
            "p50_ms": hr10_p50,
            "impl": "hr10_numpy_runtime.py (S2 + SkeletonMemory + 增量 STGCN + FOV 边缘保护)",
            "detail": "活跃骨架 {} · 只读影子 · real_MPJPE=UNKNOWN".format(hr10.get("active_skeletons") or 0),
            "model_sha256": (hr10.get("pose_model_sha256") or "")[:12] or None,
            "read_only_shadow": True,
            "fov_exit_guard": True,
        },
        {
            "id": "rgb_reference",
            "title": "RGB 同步视觉参考",
            "short": "仅对照 · 隔离",
            "group": "isolated",
            "status": "active" if has_camera else "standby",
            "last_ms": None,
            "p50_ms": None,
            "impl": "session_catalog.py (/api/camera/frame)",
            "detail": "严格不进入任何检测、跟踪、骨架或告警算法",
            "isolated": True,
            "enters_algorithm": False,
        },
    ]

    edges = [
        {"from": "ingest_grid", "to": "cpp17_tracker", "label": "49K 深度网格", "kind": "primary"},
        {"from": "ingest_grid", "to": "preview_2d", "label": "2x 深度图", "kind": "aux"},
        {"from": "cpp17_tracker", "to": "ground_env", "label": "静态点/体素", "kind": "primary"},
        {"from": "ground_env", "to": "cpp17_tracker", "label": "世界地平面反馈", "kind": "feedback"},
        {"from": "cpp17_tracker", "to": "macro_body", "label": "锁定体素(共享解码)", "kind": "primary"},
        {"from": "cpp17_tracker", "to": "hr09_shadow", "label": "锁定体素(共享解码)", "kind": "shadow"},
        {"from": "cpp17_tracker", "to": "hr10_shadow", "label": "锁定体素 + FOV框", "kind": "shadow"},
    ]

    return {
        "ok": True,
        "generated_wall_s": round(time.time(), 3),
        "frame_budget_ms": budget_ms,
        "target_hz": 10.0,
        "samples": samples,
        "semantic_source_pref": sem_pref,
        "totals": {
            "total_p50_ms": total_p50,
            "total_p95_ms": total_p95,
            "last_total_ms": metrics.get("last_total_ms"),
            "budget_utilization_pct": budget_pct,
            "effective_max_hz": max_hz,
        },
        "nodes": nodes,
        "edges": edges,
        "cache": cache_stats,
        "contracts": {
            "confirmed_enabled": False,
            "semantic_truth": "UNKNOWN",
            "real_human_mpjpe_mm": "UNKNOWN",
            "rk3588_board_latency_ms": "UNKNOWN",
            "camera_enters_algorithm": False,
            "macro_mutates_rule_chain": False,
            "hr09_mutates_rule_chain": False,
            "hr10_mutates_rule_chain": False,
            "data_dir_read_only": True,
        },
    }
