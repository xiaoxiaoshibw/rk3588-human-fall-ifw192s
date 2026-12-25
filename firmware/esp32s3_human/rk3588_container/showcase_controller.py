"""Interactive showcase source switcher, bounded causal replay cache, and playback controller.

Provides:
  - BoundedReplayCache: per-source LRU frame cache enabling instant backward seek and
    `step_back` without replaying from frame 0, while automatically re-aligning causal
    tracker/shadow state whenever resuming forward execution from a cached frame.
  - ShowcaseController: single-worker-thread interactive switcher across live Foxglove,
    synthetic 3-person (`demo`) / 6-person (`demo6`), and read-only recorded IFW192S sessions.

Python 3.8.10+ and NumPy 1.17.4+ compatible.
"""
from collections import OrderedDict
import copy
import json
import math
from pathlib import Path
import threading
import time

import numpy as np

from perception_pipeline import (
    annotate_dual_shadow_consensus,
    process_cloud_payload,
    step_perception_frame,
)
from synthetic_scenes import (
    DEMO_CYCLE_FRAMES,
    generate_synthetic_crowd6_cells,
    generate_synthetic_room_cells,
)

# Raw points.bin record layout matching src/human_fall_detection/core/capture_input.py (28 B stride)
_SESSION_ROW_DTYPE = np.dtype([
    ("x", "<f4"),
    ("y", "<f4"),
    ("z", "<f4"),
    ("intensity", "<f4"),
    ("ring", "<u2"),
    ("_pad1", "<u2"),
    ("timestamp", "<f4"),
    ("_pad2", "<f4"),
])


def _frame_timeline_code(frame):
    """Compact timeline severity code: 0=empty, 1=upright, 2=falling, 3=suspected."""
    tracks = frame.get("tracks") or []
    if not tracks:
        return 0
    best = 1
    for tr in tracks:
        st = tr.get("fall_state")
        if st == "FALL_SUSPECTED":
            return 3
        if st == "FALLING":
            best = 2
    return best


class BoundedReplayCache:
    """Thread-safe bounded per-source LRU cache of rendered causal frames for instant backward scrub."""

    def __init__(self, max_frames=320):
        self._lock = threading.Lock()
        self._max_frames = max(16, int(max_frames))
        self._source_id = None
        self._frames = OrderedDict()
        self._hits = 0
        self._misses = 0

    def reset(self, source_id=None):
        with self._lock:
            self._source_id = source_id
            self._frames.clear()

    def put(self, source_id, frame_idx, frame):
        with self._lock:
            if source_id != self._source_id:
                self._source_id = source_id
                self._frames.clear()
            key = int(frame_idx)
            # Store shallow-copied frame dict with deep-copied tracks so mutations never alias
            snap = dict(frame)
            if "tracks" in frame and frame["tracks"] is not None:
                snap["tracks"] = copy.deepcopy(frame["tracks"])
            self._frames[key] = snap
            self._frames.move_to_end(key)
            while len(self._frames) > self._max_frames:
                self._frames.popitem(last=False)

    def get(self, source_id, frame_idx):
        with self._lock:
            if source_id != self._source_id:
                self._misses += 1
                return None
            key = int(frame_idx)
            snap = self._frames.get(key)
            if snap is None:
                self._misses += 1
                return None
            self._frames.move_to_end(key)
            self._hits += 1
            out = dict(snap)
            if "tracks" in snap and snap["tracks"] is not None:
                out["tracks"] = copy.deepcopy(snap["tracks"])
            return out

    def summary(self):
        with self._lock:
            return {
                "enabled": True,
                "source_id": self._source_id,
                "cached_frames": len(self._frames),
                "max_frames": self._max_frames,
                "hits": self._hits,
                "misses": self._misses,
            }


class ShowcaseController:
    """Single-worker-thread interactive source switcher + causal playback controller."""

    def __init__(
        self,
        *,
        initial_source_id,
        live_enabled,
        live_label,
        live_endpoint,
        live_topic,
        sessions_list,
        grid,
        tracker,
        ground_refiner,
        env_mapper,
        preview_encoder,
        hr09_sidecar,
        hub,
        slot,
        macro_body_sidecar=None,
        hr10_sidecar=None,
        default_fps=10.0,
        loop=True,
        mount_pitch_deg=26.0,
        mount_roll_deg=0.0,
        cache_max_frames=320,
    ):
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._grid = grid
        self._tracker = tracker
        self._ground_refiner = ground_refiner
        self._env_mapper = env_mapper
        self._preview_encoder = preview_encoder
        self._macro_body_sidecar = macro_body_sidecar
        self._hr09_sidecar = hr09_sidecar
        self._hr10_sidecar = hr10_sidecar
        self._hub = hub
        self._slot = slot
        self._default_fps = max(0.5, float(default_fps))
        self._loop = bool(loop)
        self._mount_pitch_deg = float(mount_pitch_deg)
        self._mount_roll_deg = float(mount_roll_deg)
        self._replay_cache = BoundedReplayCache(max_frames=cache_max_frames)

        self._sources = []
        self._source_map = {}
        if live_enabled:
            live_item = {
                "source_id": "live",
                "kind": "foxglove",
                "title": live_label,
                "category": "实时雷达",
                "highlight": "RK3588 实时 Foxglove 点云与 IMU 流 ({})".format(live_topic),
                "endpoint": live_endpoint,
                "has_camera": bool(hub._live_camera_url),
                "frame_count": None,
                "duration_sec": None,
            }
            self._sources.append(live_item)
            self._source_map["live"] = live_item

        demo3 = {
            "source_id": "demo",
            "kind": "demo",
            "title": "3人同框 · 跌倒恢复与防鬼影房间 (合成)",
            "category": "多人演示",
            "highlight": "3人并发锁定：1人急倒+起身恢复，2人走动，0鬼影静态房间建模",
            "endpoint": "synthetic://3person_room",
            "has_camera": False,
            "frame_count": DEMO_CYCLE_FRAMES,
            "duration_sec": round(DEMO_CYCLE_FRAMES / 10.0, 1),
        }
        demo6 = {
            "source_id": "demo6",
            "kind": "demo6",
            "title": "6人并发满载 · 跌倒+蹲起+多轨压测 (合成)",
            "category": "多人演示",
            "highlight": "6人同框并发锁定：1人急倒、1人蹲起非跌倒、4人走动",
            "endpoint": "synthetic://6person_room",
            "has_camera": False,
            "frame_count": DEMO_CYCLE_FRAMES,
            "duration_sec": round(DEMO_CYCLE_FRAMES / 10.0, 1),
        }
        for item in (demo3, demo6):
            self._sources.append(item)
            self._source_map[item["source_id"]] = item

        for sess in sessions_list:
            s_item = dict(sess)
            s_item["kind"] = "session"
            s_item["endpoint"] = s_item["path"]
            self._sources.append(s_item)
            self._source_map[s_item["source_id"]] = s_item

        if initial_source_id not in self._source_map:
            initial_source_id = self._sources[0]["source_id"]

        self._active_source_id = initial_source_id
        self._pending_switch_id = None
        self._paused = False
        self._speed = 1.0
        self._step_budget = 0
        self._pending_seek = None
        self._frame_idx = 0
        self._total_frames = self._source_map[initial_source_id].get("frame_count") or 0
        self._timeline = []
        self._hub.attach_controller(self)

    def invalidate_cache(self):
        self._replay_cache.reset(self._active_source_id)

    def cache_summary(self):
        return self._replay_cache.summary()

    def is_live_active(self):
        with self._lock:
            return self._active_source_id == "live" and self._pending_switch_id is None

    def sources_payload(self):
        with self._lock:
            active_meta = self._source_map.get(self._active_source_id, {})
            sources_pub = [
                {
                    "source_id": s["source_id"],
                    "sid": s.get("sid"),
                    "kind": s["kind"],
                    "title": s["title"],
                    "category": s["category"],
                    "highlight": s.get("highlight", ""),
                    "frame_count": s.get("frame_count"),
                    "duration_sec": s.get("duration_sec"),
                    "has_camera": bool(s.get("has_camera")),
                }
                for s in self._sources
            ]
            playback = None
            if active_meta.get("kind") in ("session", "demo", "demo6"):
                playback = {
                    "source_id": self._active_source_id,
                    "kind": active_meta.get("kind"),
                    "sid": active_meta.get("sid"),
                    "title": active_meta.get("title"),
                    "frame_idx": self._frame_idx,
                    "total_frames": self._total_frames,
                    "paused": self._paused,
                    "speed": self._speed,
                    "has_camera": bool(active_meta.get("has_camera")),
                }
            return {
                "ok": True,
                "switchable": True,
                "active_source_id": self._active_source_id,
                "sources": sources_pub,
                "playback": playback,
                "macro_body": self._macro_body_sidecar.status_summary() if self._macro_body_sidecar else None,
                "hr09_shadow": self._hr09_sidecar.status_summary() if self._hr09_sidecar else None,
                "hr10_shadow": self._hr10_sidecar.status_summary() if self._hr10_sidecar else None,
                "live_camera_url": self._hub._live_camera_url,
                "semantic_source_pref": getattr(self._hub, "_semantic_source_pref", "auto"),
            }

    def request_switch(self, source_id):
        with self._lock:
            if source_id not in self._source_map:
                return {"ok": False, "error": "unknown_source_id: {}".format(source_id)}
            self._pending_switch_id = source_id
            self._paused = False
            self._step_budget = 0
            self._pending_seek = None
            self._total_frames = int(self._source_map[source_id].get("frame_count") or 0)
            self._cond.notify_all()
        self._replay_cache.reset(source_id)
        if self._slot is not None:
            self._slot.clear()
        return {"ok": True, "source_id": source_id, "title": self._source_map[source_id]["title"]}

    def _find_alert_frame_locked(self, direction="next"):
        tl = self._timeline
        if not tl:
            return None
        cur = self._frame_idx
        alert_indices = [i for i, c in enumerate(tl) if c >= 3]
        if not alert_indices:
            alert_indices = [i for i, c in enumerate(tl) if c >= 2]
        if not alert_indices:
            return None
        if direction == "prev":
            prevs = [i for i in alert_indices if i < cur]
            return prevs[-1] if prevs else alert_indices[-1]
        nexts = [i for i in alert_indices if i > cur]
        return nexts[0] if nexts else alert_indices[0]

    def handle_playback(self, req):
        action = str(req.get("action") or "").strip().lower()
        with self._lock:
            active_meta = self._source_map.get(self._active_source_id, {})
            if active_meta.get("kind") not in ("session", "demo", "demo6"):
                return {"ok": False, "error": "playback_not_supported_in_live_mode"}
            max_i = max(0, self._total_frames - 1) if self._total_frames > 0 else 0
            if action == "pause":
                self._paused = True
            elif action == "resume":
                self._paused = False
            elif action == "toggle":
                self._paused = not self._paused
            elif action == "step":
                self._paused = True
                self._step_budget += 1
            elif action == "step_back":
                self._paused = True
                self._step_budget = 0
                self._pending_seek = max(0, self._frame_idx - 1)
            elif action == "restart":
                self._pending_seek = 0
            elif action == "jump_alert":
                direction = str(req.get("direction") or "next").strip().lower()
                tgt = self._find_alert_frame_locked(direction=direction)
                if tgt is None:
                    return {
                        "ok": False,
                        "error": "no_alert_frame_in_timeline",
                        "frame_idx": self._frame_idx,
                        "total_frames": self._total_frames,
                    }
                self._paused = True
                self._pending_seek = max(0, min(max_i, int(tgt)))
            elif action == "speed":
                try:
                    sp = float(req.get("speed", 1.0))
                except (TypeError, ValueError):
                    return {"ok": False, "error": "invalid_speed"}
                if not math.isfinite(sp):
                    return {"ok": False, "error": "invalid_speed"}
                self._speed = max(0.25, min(4.0, sp))
            elif action == "seek":
                try:
                    fi = int(req.get("frame_idx", 0))
                except (TypeError, ValueError):
                    return {"ok": False, "error": "invalid_frame_idx"}
                self._pending_seek = max(0, min(max_i, fi))
            else:
                return {"ok": False, "error": "unknown_playback_action: {}".format(action)}
            self._cond.notify_all()
            snap = {
                "ok": True,
                "action": action,
                "paused": self._paused,
                "speed": self._speed,
                "frame_idx": self._frame_idx,
                "total_frames": self._total_frames,
                "pending_seek": self._pending_seek,
            }
        self._hub.broadcast_sources()
        return snap

    def _reset_pipeline_for_source(self, meta):
        self._tracker.reset()
        if self._ground_refiner is not None:
            self._ground_refiner.reset()
            n = self._ground_refiner.normal
            self._tracker.set_world_plane(float(n[0]), float(n[1]), float(n[2]), self._ground_refiner.effective_offset_m)
        if self._env_mapper is not None:
            self._env_mapper.set_frozen(False)
            self._env_mapper.rebuild(plane_sha=None)
            if meta["kind"] == "foxglove":
                try:
                    loaded = self._env_mapper.load()
                    if loaded and loaded.get("plane") and self._ground_refiner is not None:
                        if self._ground_refiner.seed_saved_plane(loaded["plane"]):
                            n = self._ground_refiner.normal
                            self._tracker.set_world_plane(
                                float(n[0]), float(n[1]), float(n[2]), self._ground_refiner.effective_offset_m
                            )
                            self._env_mapper.bind_plane_sha(
                                self._ground_refiner.sha256, self._ground_refiner.summary_dict()
                            )
                except Exception:
                    pass
        if self._macro_body_sidecar is not None:
            self._macro_body_sidecar.reset()
        if self._hr09_sidecar is not None:
            self._hr09_sidecar.reset()
        if self._hr10_sidecar is not None:
            self._hr10_sidecar.reset()

    def _make_playback_info(self, meta, frame_idx, total_frames, *, cache_hit=False):
        with self._lock:
            paused = self._paused
            speed = self._speed
            tl = list(self._timeline)
        cam_url = None
        if meta["kind"] == "session" and meta.get("has_camera"):
            cam_url = "/api/camera/frame?sid={}&frame={}".format(meta["sid"], int(frame_idx))
        elif meta["kind"] == "foxglove" and self._hub._live_camera_url:
            cam_url = self._hub._live_camera_url
        return {
            "source_id": meta["source_id"],
            "kind": meta["kind"],
            "sid": meta.get("sid"),
            "title": meta["title"],
            "category": meta.get("category", ""),
            "highlight": meta.get("highlight", ""),
            "frame_idx": int(frame_idx),
            "total_frames": int(total_frames),
            "paused": paused,
            "speed": speed,
            "has_camera": bool(cam_url),
            "camera_url": cam_url,
            "timeline": tl,
            "cache_hit": bool(cache_hit),
        }

    def run_loop(self, stop_event):
        """Main single-threaded perception/showcase runner."""
        while not stop_event.is_set():
            with self._lock:
                if self._pending_switch_id is not None:
                    self._active_source_id = self._pending_switch_id
                    self._pending_switch_id = None
                src_id = self._active_source_id
                meta = self._source_map[src_id]
                self._frame_idx = 0
                self._total_frames = int(meta.get("frame_count") or 0)
                self._timeline = [-1] * self._total_frames if self._total_frames > 0 else []

            self._replay_cache.reset(src_id)
            self._reset_pipeline_for_source(meta)
            self._hub.update_source_context(
                input_mode=meta["kind"],
                source_label=meta["title"],
                endpoint=meta["endpoint"],
                device_updates={
                    "input_mode": meta["kind"],
                    "transport": meta["highlight"],
                },
            )
            self._hub.broadcast_sources()

            if meta["kind"] == "foxglove":
                self._run_live_foxglove(meta, stop_event)
            elif meta["kind"] == "session":
                self._run_session(meta, stop_event)
            else:
                self._run_synthetic_demo(meta, stop_event)

    def _has_switch_or_stop(self, stop_event):
        if stop_event.is_set():
            return True
        with self._lock:
            return self._pending_switch_id is not None

    def _wait_if_paused(self, stop_event):
        """Block while paused unless step, seek, switch, or stop arrives. Returns ('continue'|'seek'|'switch', val)."""
        with self._lock:
            while not stop_event.is_set():
                if self._pending_switch_id is not None:
                    return ("switch", None)
                if self._pending_seek is not None:
                    tgt = self._pending_seek
                    self._pending_seek = None
                    return ("seek", tgt)
                if not self._paused:
                    return ("continue", None)
                if self._step_budget > 0:
                    self._step_budget -= 1
                    return ("continue", None)
                self._cond.wait(timeout=0.1)
        return ("switch", None)

    def _sleep_paced(self, elapsed_s, base_interval_s, stop_event):
        with self._lock:
            speed = self._speed
        target = base_interval_s / max(0.25, speed)
        rem = target - elapsed_s
        if rem <= 0:
            return
        deadline = time.monotonic() + rem
        with self._lock:
            while not stop_event.is_set():
                if self._pending_switch_id is not None or self._pending_seek is not None:
                    return
                if self._paused:
                    return
                left = deadline - time.monotonic()
                if left <= 0:
                    return
                self._cond.wait(timeout=min(left, 0.08))

    def _publish_cached_frame(self, meta, target_idx, n_frames, cached_frame):
        if cached_frame.get("tracks"):
            annotate_dual_shadow_consensus(
                cached_frame["tracks"],
                semantic_source_pref=self._hub.semantic_source_pref,
            )
        with self._lock:
            self._frame_idx = target_idx
            if 0 <= target_idx < len(self._timeline):
                self._timeline[target_idx] = _frame_timeline_code(cached_frame)
        cached_frame["playback"] = self._make_playback_info(meta, target_idx, n_frames, cache_hit=True)
        self._hub.publish(cached_frame)

    def _run_live_foxglove(self, meta, stop_event):
        previous_seq = None
        prev_stamp_s = None
        processed = 0
        seq_gaps = 0
        self._hub.input_status("waiting", "等待 RK3588 Foxglove 实时流 ({})...".format(meta["endpoint"]))
        while not self._has_switch_or_stop(stop_event):
            item = self._slot.take(timeout=0.20)
            if item is None:
                continue
            if self._hub.consume_background_reset():
                self._tracker.reset()
                if self._macro_body_sidecar is not None:
                    self._macro_body_sidecar.reset()
                if self._hr09_sidecar is not None:
                    self._hr09_sidecar.reset()
                if self._hr10_sidecar is not None:
                    self._hr10_sidecar.reset()
                previous_seq = None
                prev_stamp_s = None
            if self._hub.consume_env_rebuild() and self._ground_refiner is not None:
                self._ground_refiner.reset()
                n = self._ground_refiner.normal
                self._tracker.set_world_plane(
                    float(n[0]), float(n[1]), float(n[2]), self._ground_refiner.effective_offset_m
                )
            recv_wall_ms, recv_mono_ms, payload = item
            try:
                frame, seq, stamp_s, seq_gap, decode_stats = process_cloud_payload(
                    payload,
                    self._grid,
                    self._tracker,
                    prev_stamp_s=prev_stamp_s,
                    previous_seq=previous_seq,
                    recv_wall_ms=recv_wall_ms,
                    recv_mono_ms=recv_mono_ms,
                    ground_refiner=self._ground_refiner,
                    env_mapper=self._env_mapper,
                    preview_encoder=self._preview_encoder,
                    macro_body_sidecar=self._macro_body_sidecar,
                    hr09_sidecar=self._hr09_sidecar,
                    hr10_sidecar=self._hr10_sidecar,
                    semantic_source_pref=self._hub.semantic_source_pref,
                )
                previous_seq = seq
                prev_stamp_s = stamp_s
                processed += 1
                if seq_gap:
                    seq_gaps += 1
                frame["playback"] = self._make_playback_info(meta, processed, 0)
                self._hub.record_timings(
                    decode_ms=frame["materialize_ms"],
                    total_ms=frame["latency_ms"],
                    tracker_ms=frame["tracker_ms"],
                    env_ms=frame["env_ms"],
                    preview_ms=frame.get("preview_ms"),
                    macro_ms=frame.get("macro_ms"),
                    hr09_ms=frame.get("hr09_ms"),
                    hr10_ms=frame.get("hr10_ms"),
                )
                self._hub.update_metrics(
                    received=self._slot.received,
                    processed=processed,
                    overwritten=self._slot.overwritten,
                    seq_gaps=seq_gaps,
                    last_decode_ms=frame["materialize_ms"],
                    last_tracker_ms=frame["tracker_ms"],
                    last_env_ms=frame["env_ms"],
                    last_preview_ms=frame.get("preview_ms"),
                    last_macro_ms=frame.get("macro_ms"),
                    last_hr09_ms=frame.get("hr09_ms"),
                    last_hr10_ms=frame.get("hr10_ms"),
                    last_total_ms=frame["latency_ms"],
                    last_valid_cells=decode_stats["valid_cells"],
                    last_frame_mono_s=time.monotonic(),
                )
                self._hub.publish(frame)
            except Exception as exc:
                self._hub.record_error(exc)
                print("Human S3 live worker error: {}".format(exc), flush=True)

    def _run_session(self, meta, stop_event):
        if self._grid is None:
            self._hub.input_status("closed", "未加载 IFW192S 标定表，无法回放实采会话")
            while not self._has_switch_or_stop(stop_event):
                stop_event.wait(0.2)
            return

        session_dir = Path(meta["path"])
        meta_json = json.loads((session_dir / "meta.json").read_text(encoding="utf-8"))
        frames = meta_json["frames"]
        n_frames = len(frames)
        base_interval = 1.0 / self._default_fps
        src_id = meta["source_id"]

        with self._lock:
            self._total_frames = n_frames
            self._timeline = [-1] * n_frames

        self._hub.input_status("streaming", "只读实采回放: {} ({} 帧)".format(meta["title"], n_frames))
        processed = 0
        mm = np.memmap(str(session_dir / "points.bin"), dtype=_SESSION_ROW_DTYPE, mode="r")
        try:
            idx = 0
            tracker_idx = 0  # Tracks exact causal position of live tracker/shadow state
            prev_t = None

            def _causal_realign_to(target_idx):
                nonlocal idx, tracker_idx, prev_t
                if target_idx < tracker_idx or target_idx == 0:
                    self._reset_pipeline_for_source(meta)
                    self._hub.clear_history()
                    prev_t = None
                    tracker_idx = 0
                emit_prog = (target_idx - tracker_idx) >= 20
                while tracker_idx < target_idx and not self._has_switch_or_stop(stop_event):
                    fr_i = frames[tracker_idx]
                    off_i = int(fr_i["offset_points"])
                    cnt_i = int(fr_i["count_points"])
                    seq_i = int(fr_i.get("seq", tracker_idx))
                    t_si = float(fr_i["stamp_sec"]) + float(fr_i["stamp_nanosec"]) * 1e-9
                    dt_i = 0.104 if prev_t is None or t_si <= prev_t else (t_si - prev_t)
                    prev_t = t_si
                    rows_i = mm[off_i : off_i + cnt_i]
                    cells_i, dstats_i = self._grid.encode_xyz_ring(
                        np.ascontiguousarray(rows_i["x"], dtype="<f4"),
                        np.ascontiguousarray(rows_i["y"], dtype="<f4"),
                        np.ascontiguousarray(rows_i["z"], dtype="<f4"),
                        np.ascontiguousarray(rows_i["ring"], dtype="<u2"),
                    )
                    ff_frame = step_perception_frame(
                        cells_i,
                        self._tracker,
                        seq=seq_i,
                        dt_sec=dt_i,
                        decode_ms=0.0,
                        valid_cells_override=dstats_i["valid_cells"],
                        ground_refiner=self._ground_refiner,
                        env_mapper=self._env_mapper,
                        preview_encoder=None,
                        macro_body_sidecar=self._macro_body_sidecar,
                        hr09_sidecar=self._hr09_sidecar,
                        hr10_sidecar=self._hr10_sidecar,
                        fast_forward=(tracker_idx < target_idx - 24),
                        stamp_s=t_si,
                        calibration_sha=self._grid.sha256,
                        semantic_source_pref=self._hub.semantic_source_pref,
                    )
                    with self._lock:
                        self._timeline[tracker_idx] = _frame_timeline_code(ff_frame)
                    self._hub.record_history_silent(ff_frame)
                    tracker_idx += 1
                    if emit_prog and (tracker_idx % 15 == 0):
                        self._hub.broadcast_seek_progress(tracker_idx, target_idx, n_frames)
                idx = tracker_idx

            while not self._has_switch_or_stop(stop_event):
                action, seek_tgt = self._wait_if_paused(stop_event)
                if action == "switch":
                    return
                if action == "seek":
                    # Instant cache hit when paused or stepping back to an already-rendered frame!
                    cached = self._replay_cache.get(src_id, seek_tgt)
                    with self._lock:
                        is_paused = self._paused
                    if cached is not None and is_paused:
                        self._publish_cached_frame(meta, seek_tgt, n_frames, cached)
                        idx = seek_tgt + 1
                        continue
                    _causal_realign_to(seek_tgt)
                    if self._has_switch_or_stop(stop_event):
                        return
                    self._hub.broadcast_init_snapshot()
                elif idx != tracker_idx:
                    # Resuming forward execution after cached backward scrub: re-align causally once
                    if idx < n_frames:
                        cached_next = self._replay_cache.get(src_id, idx)
                        with self._lock:
                            is_paused = self._paused
                        if cached_next is not None and is_paused:
                            self._publish_cached_frame(meta, idx, n_frames, cached_next)
                            idx += 1
                            continue
                    _causal_realign_to(idx)
                    if self._has_switch_or_stop(stop_event):
                        return

                if idx >= n_frames:
                    if not self._loop:
                        with self._lock:
                            self._paused = True
                        self._hub.broadcast_sources()
                        continue
                    self._reset_pipeline_for_source(meta)
                    self._hub.clear_history()
                    idx = 0
                    tracker_idx = 0
                    prev_t = None
                    with self._lock:
                        self._timeline = [-1] * n_frames

                if self._hub.consume_background_reset():
                    self._tracker.reset()
                    if self._macro_body_sidecar is not None:
                        self._macro_body_sidecar.reset()
                    if self._hr09_sidecar is not None:
                        self._hr09_sidecar.reset()
                    if self._hr10_sidecar is not None:
                        self._hr10_sidecar.reset()
                    self._replay_cache.reset(src_id)
                if self._hub.consume_env_rebuild() and self._ground_refiner is not None:
                    self._ground_refiner.reset()
                    n = self._ground_refiner.normal
                    self._tracker.set_world_plane(
                        float(n[0]), float(n[1]), float(n[2]), self._ground_refiner.effective_offset_m
                    )
                    self._replay_cache.reset(src_id)

                t0 = time.perf_counter()
                fr = frames[idx]
                off = int(fr["offset_points"])
                cnt = int(fr["count_points"])
                seq = int(fr.get("seq", idx))
                t_s = float(fr["stamp_sec"]) + float(fr["stamp_nanosec"]) * 1e-9
                dt_sec = 0.104 if prev_t is None or t_s <= prev_t else (t_s - prev_t)
                prev_t = t_s

                rows = mm[off : off + cnt]
                cells, dstats = self._grid.encode_xyz_ring(
                    np.ascontiguousarray(rows["x"], dtype="<f4"),
                    np.ascontiguousarray(rows["y"], dtype="<f4"),
                    np.ascontiguousarray(rows["z"], dtype="<f4"),
                    np.ascontiguousarray(rows["ring"], dtype="<u2"),
                )
                decode_ms = round((time.perf_counter() - t0) * 1000.0, 3)

                frame = step_perception_frame(
                    cells,
                    self._tracker,
                    seq=seq,
                    dt_sec=dt_sec,
                    decode_ms=decode_ms,
                    valid_cells_override=dstats["valid_cells"],
                    ground_refiner=self._ground_refiner,
                    env_mapper=self._env_mapper,
                    recv_wall_ms=round(time.time() * 1000.0, 3),
                    recv_mono_ms=round(time.monotonic() * 1000.0, 3),
                    preview_encoder=self._preview_encoder,
                    macro_body_sidecar=self._macro_body_sidecar,
                    hr09_sidecar=self._hr09_sidecar,
                    hr10_sidecar=self._hr10_sidecar,
                    stamp_s=t_s,
                    calibration_sha=self._grid.sha256,
                    semantic_source_pref=self._hub.semantic_source_pref,
                )
                with self._lock:
                    self._frame_idx = idx
                    self._timeline[idx] = _frame_timeline_code(frame)
                frame["playback"] = self._make_playback_info(meta, idx, n_frames, cache_hit=False)
                self._replay_cache.put(src_id, idx, frame)

                processed += 1
                self._hub.record_timings(
                    decode_ms=decode_ms,
                    total_ms=frame["latency_ms"],
                    tracker_ms=frame["tracker_ms"],
                    env_ms=frame["env_ms"],
                    preview_ms=frame.get("preview_ms"),
                    macro_ms=frame.get("macro_ms"),
                    hr09_ms=frame.get("hr09_ms"),
                    hr10_ms=frame.get("hr10_ms"),
                )
                self._hub.update_metrics(
                    received=processed,
                    processed=processed,
                    last_decode_ms=decode_ms,
                    last_tracker_ms=frame["tracker_ms"],
                    last_env_ms=frame["env_ms"],
                    last_preview_ms=frame.get("preview_ms"),
                    last_macro_ms=frame.get("macro_ms"),
                    last_hr09_ms=frame.get("hr09_ms"),
                    last_hr10_ms=frame.get("hr10_ms"),
                    last_total_ms=frame["latency_ms"],
                    last_valid_cells=dstats["valid_cells"],
                    last_frame_mono_s=time.monotonic(),
                )
                self._hub.publish(frame)
                idx += 1
                tracker_idx = idx
                self._sleep_paced(time.perf_counter() - t0, base_interval, stop_event)
        finally:
            del mm

    def _run_synthetic_demo(self, meta, stop_event):
        gen_fn = generate_synthetic_crowd6_cells if meta["kind"] == "demo6" else generate_synthetic_room_cells
        base_interval = 1.0 / self._default_fps
        n_frames = DEMO_CYCLE_FRAMES
        src_id = meta["source_id"]
        with self._lock:
            self._total_frames = n_frames
            self._timeline = [-1] * n_frames

        self._hub.input_status("streaming", meta["title"])
        seq = 0
        idx = 0
        tracker_idx = 0

        def _causal_realign_demo(target_idx):
            nonlocal idx, tracker_idx, seq
            if target_idx < tracker_idx or target_idx == 0:
                self._reset_pipeline_for_source(meta)
                self._hub.clear_history()
                tracker_idx = 0
                seq = 0
            emit_prog = (target_idx - tracker_idx) >= 20
            while tracker_idx < target_idx and not self._has_switch_or_stop(stop_event):
                cells_i = gen_fn(tracker_idx, pitch_deg=self._mount_pitch_deg)
                ff = step_perception_frame(
                    cells_i,
                    self._tracker,
                    seq=seq,
                    dt_sec=0.100,
                    decode_ms=0.0,
                    valid_cells_override=len(cells_i),
                    ground_refiner=self._ground_refiner,
                    env_mapper=self._env_mapper,
                    preview_encoder=None,
                    macro_body_sidecar=self._macro_body_sidecar,
                    hr09_sidecar=self._hr09_sidecar,
                    hr10_sidecar=self._hr10_sidecar,
                    fast_forward=(tracker_idx < target_idx - 24),
                    stamp_s=seq * 0.100,
                    calibration_sha=meta["kind"],
                    semantic_source_pref=self._hub.semantic_source_pref,
                )
                with self._lock:
                    self._timeline[tracker_idx] = _frame_timeline_code(ff)
                self._hub.record_history_silent(ff)
                tracker_idx += 1
                seq += 1
                if emit_prog and (tracker_idx % 15 == 0):
                    self._hub.broadcast_seek_progress(tracker_idx, target_idx, n_frames)
            idx = tracker_idx

        while not self._has_switch_or_stop(stop_event):
            action, seek_tgt = self._wait_if_paused(stop_event)
            if action == "switch":
                return
            if action == "seek":
                cached = self._replay_cache.get(src_id, seek_tgt)
                with self._lock:
                    is_paused = self._paused
                if cached is not None and is_paused:
                    self._publish_cached_frame(meta, seek_tgt, n_frames, cached)
                    idx = seek_tgt + 1
                    continue
                _causal_realign_demo(seek_tgt)
                if self._has_switch_or_stop(stop_event):
                    return
                self._hub.broadcast_init_snapshot()
            elif idx != tracker_idx:
                if idx < n_frames:
                    cached_next = self._replay_cache.get(src_id, idx)
                    with self._lock:
                        is_paused = self._paused
                    if cached_next is not None and is_paused:
                        self._publish_cached_frame(meta, idx, n_frames, cached_next)
                        idx += 1
                        continue
                _causal_realign_demo(idx)
                if self._has_switch_or_stop(stop_event):
                    return

            if idx >= n_frames:
                idx = 0
                tracker_idx = 0
                with self._lock:
                    self._timeline = [-1] * n_frames

            if self._hub.consume_background_reset():
                self._tracker.reset()
                if self._macro_body_sidecar is not None:
                    self._macro_body_sidecar.reset()
                if self._hr09_sidecar is not None:
                    self._hr09_sidecar.reset()
                if self._hr10_sidecar is not None:
                    self._hr10_sidecar.reset()
                self._replay_cache.reset(src_id)
            if self._hub.consume_env_rebuild() and self._ground_refiner is not None:
                self._ground_refiner.reset()
                n = self._ground_refiner.normal
                self._tracker.set_world_plane(
                    float(n[0]), float(n[1]), float(n[2]), self._ground_refiner.effective_offset_m
                )
                self._replay_cache.reset(src_id)

            t0 = time.perf_counter()
            cells = gen_fn(idx, pitch_deg=self._mount_pitch_deg)
            gen_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            frame = step_perception_frame(
                cells,
                self._tracker,
                seq=seq,
                dt_sec=0.100,
                decode_ms=gen_ms,
                valid_cells_override=len(cells),
                ground_refiner=self._ground_refiner,
                env_mapper=self._env_mapper,
                recv_wall_ms=round(time.time() * 1000.0, 3),
                recv_mono_ms=round(time.monotonic() * 1000.0, 3),
                preview_encoder=self._preview_encoder,
                macro_body_sidecar=self._macro_body_sidecar,
                hr09_sidecar=self._hr09_sidecar,
                hr10_sidecar=self._hr10_sidecar,
                stamp_s=seq * 0.100,
                calibration_sha=meta["kind"],
                semantic_source_pref=self._hub.semantic_source_pref,
            )
            with self._lock:
                self._frame_idx = idx
                self._timeline[idx] = _frame_timeline_code(frame)
            frame["playback"] = self._make_playback_info(meta, idx, n_frames, cache_hit=False)
            self._replay_cache.put(src_id, idx, frame)

            seq += 1
            idx += 1
            tracker_idx = idx
            self._hub.record_timings(
                decode_ms=gen_ms,
                total_ms=frame["latency_ms"],
                tracker_ms=frame["tracker_ms"],
                env_ms=frame["env_ms"],
                preview_ms=frame.get("preview_ms"),
                macro_ms=frame.get("macro_ms"),
                hr09_ms=frame.get("hr09_ms"),
                hr10_ms=frame.get("hr10_ms"),
            )
            self._hub.update_metrics(
                received=seq,
                processed=seq,
                last_decode_ms=gen_ms,
                last_tracker_ms=frame["tracker_ms"],
                last_env_ms=frame["env_ms"],
                last_preview_ms=frame.get("preview_ms"),
                last_macro_ms=frame.get("macro_ms"),
                last_hr09_ms=frame.get("hr09_ms"),
                last_hr10_ms=frame.get("hr10_ms"),
                last_total_ms=frame["latency_ms"],
                last_valid_cells=len(cells),
                last_frame_mono_s=time.monotonic(),
            )
            self._hub.publish(frame)
            self._sleep_paced(time.perf_counter() - t0, base_interval, stop_event)
