"""Dual-mode RK3588 container service for 3D static environment modeling, multi-person human
recognition, posture/state detection, fall monitoring, and full-showcase WebUI (:8896).

Modular architecture:
  - synthetic_scenes.py: cached static-room 3-person (`demo`) & 6-person (`demo6`) generators
  - perception_pipeline.py: C++17 tracker + ground/env + shared voxel decode + HR-09/HR-10 dual shadow + architecture DAG
  - showcase_controller.py: interactive source switcher + bounded causal LRU replay cache + playback control
  - human_s3_service.py: HumanS3ServiceHub, HTTP/SSE API handler (incl. /api/architecture), CLI entry point

Python 3.8.10+ and NumPy 1.17.4+ compatible. confirmed_enabled=false; semantic_truth=UNKNOWN.
"""
import argparse
from collections import deque
from http import HTTPStatus
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import sys
import threading
import time
from urllib.parse import parse_qs, urlparse

import numpy as np

_HERE = Path(__file__).resolve().parent
for _cand in (_HERE, _HERE.parent / "web"):
    if _cand.is_dir() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))

from foxglove_client import FoxgloveError, stream_topics  # noqa: E402
from hr09_shadow_adapter import HR09ShadowSidecar  # noqa: E402
from hr10_shadow_adapter import HR10ShadowSidecar, find_default_hr10_models_dir  # noqa: E402
from macro_body_pose import MacroBodyEstimator, MacroBodySidecar  # noqa: E402
from human_s3_web import (  # noqa: E402
    CALIBRATION_BYTES,
    HumanLiveHub,
    feed_jsonl_replay,
    follow_serial_device,
    make_handler,
)
from native_human_tracker import NativeHumanTracker  # noqa: E402
from perception_pipeline import (  # noqa: E402
    VALID_SEMANTIC_SOURCES,
    annotate_dual_shadow_consensus,
    build_architecture_descriptor,
    decode_track_voxels,
    process_cloud_payload,
    step_perception_frame,
)
from pointcloud_grid import HUMAN_CELL_DTYPE, IFW192SHumanGrid  # noqa: E402
from preview_2d import RangePreview2DEncoder  # noqa: E402
from session_catalog import SessionCameraCache, discover_sessions, is_safe_session_id  # noqa: E402
from showcase_controller import (  # noqa: E402
    BoundedReplayCache,
    ShowcaseController,
    _SESSION_ROW_DTYPE,
    _frame_timeline_code,
)
from static_env_mapper import StaticEnvVoxelMapper  # noqa: E402
from synthetic_scenes import (  # noqa: E402
    DEMO_CYCLE_FRAMES,
    generate_synthetic_crowd6_cells,
    generate_synthetic_room_cells,
)
from world_leveling import (  # noqa: E402
    STAGE_REFINED_PLANE,
    SilentGroundRefiner,
    parse_ros1_imu,
)

DEFAULT_FOXGLOVE_URL = "ws://127.0.0.1:8765"
DEFAULT_TOPIC = "/innolidar_points"
DEFAULT_IMU_TOPIC = "/inno_imu"
DEFAULT_HTTP_PORT = 8896
DEFAULT_SERIAL_PORT = "/dev/serial/by-id/usb-1a86_USB_Single_Serial_54E2025778-if00"
DEFAULT_CAL_BIN = "/config/s3_runtime/calibration_sdk_geometry.bin"
DEFAULT_AZ_CSV = "/config/calibration/ifw192s_azimuth_192x256.csv"
DEFAULT_EL_CSV = "/config/calibration/ifw192s_elevation_192x256.csv"
DEFAULT_ENV_MAP_DIR = "/data/env_maps"
DEFAULT_LIB_PATH = _HERE / ("libhuman_tracker.dll" if os.name == "nt" else "libhuman_tracker.so")


class LatestSlot:
    """Single-slot drop-old queue so live recognition never lags behind Foxglove."""

    def __init__(self):
        self._cond = threading.Condition()
        self._item = None
        self._closed = False
        self.received = 0
        self.overwritten = 0

    def put(self, item):
        with self._cond:
            self.received += 1
            if self._item is not None:
                self.overwritten += 1
            self._item = item
            self._cond.notify()

    def take(self, timeout=0.25):
        with self._cond:
            if self._item is None and not self._closed:
                self._cond.wait(timeout=timeout)
            item = self._item
            self._item = None
            return item

    def clear(self):
        with self._cond:
            self._item = None

    def close(self):
        with self._cond:
            self._closed = True
            self._cond.notify_all()


class HumanS3ServiceHub(HumanLiveHub):
    """HumanLiveHub extended with /healthz, /api/architecture, /api/env_map, /api/sources, /api/diagnostics, HR-09 & HR-10 shadow."""

    def __init__(
        self,
        source_label,
        *,
        input_mode,
        endpoint,
        topic=None,
        imu_topic=None,
        calibration_sha256=None,
        ground_refiner=None,
        env_mapper=None,
        macro_body_sidecar=None,
        hr09_sidecar=None,
        hr10_sidecar=None,
        live_camera_url=None,
    ):
        super().__init__(source_label)
        self._input_mode = input_mode
        self._endpoint = endpoint
        self._topic = topic
        self._imu_topic = imu_topic
        self._calibration_sha256 = calibration_sha256
        self._ground_refiner = ground_refiner
        self._env_mapper = env_mapper
        self._macro_body_sidecar = macro_body_sidecar
        self._hr09_sidecar = hr09_sidecar
        self._hr10_sidecar = hr10_sidecar
        self._live_camera_url = live_camera_url or None
        self._semantic_source_pref = "auto"
        self._controller = None
        self._started_wall_s = round(time.time(), 3)
        self._reset_bg_event = threading.Event()
        self._rebuild_env_event = threading.Event()
        self._decode_ms_ring = deque(maxlen=200)
        self._total_ms_ring = deque(maxlen=200)
        self._tracker_ms_ring = deque(maxlen=200)
        self._env_ms_ring = deque(maxlen=200)
        self._preview_ms_ring = deque(maxlen=200)
        self._macro_ms_ring = deque(maxlen=200)
        self._hr09_ms_ring = deque(maxlen=200)
        self._hr10_ms_ring = deque(maxlen=200)
        self._metrics = {
            "received": 0,
            "processed": 0,
            "overwritten": 0,
            "seq_gaps": 0,
            "errors": 0,
            "imu_received": 0,
            "last_error": None,
            "last_decode_ms": None,
            "last_tracker_ms": None,
            "last_env_ms": None,
            "last_preview_ms": None,
            "last_macro_ms": None,
            "last_hr09_ms": None,
            "last_hr10_ms": None,
            "last_total_ms": None,
            "p50_total_ms": None,
            "p95_total_ms": None,
            "p50_tracker_ms": None,
            "p95_tracker_ms": None,
            "last_valid_cells": None,
            "last_frame_mono_s": None,
        }

    @property
    def semantic_source_pref(self):
        with self._lock:
            return self._semantic_source_pref

    def set_semantic_source_pref(self, source):
        src = str(source or "auto").strip().lower()
        if src not in VALID_SEMANTIC_SOURCES:
            return {"ok": False, "error": "invalid_semantic_source: {}".format(src)}
        with self._lock:
            self._semantic_source_pref = src
            self._events.appendleft({
                "wall_ms": round(time.time() * 1000.0, 1),
                "kind": "info",
                "text": "语义显示偏好切换为 {} (只读视图，不改写 C++17 规则链)".format(src.upper()),
            })
            updated = None
            if isinstance(self._latest, dict) and self._latest.get("tracks"):
                updated = dict(self._latest)
                updated_tracks = [dict(tr) for tr in self._latest["tracks"]]
                annotate_dual_shadow_consensus(updated_tracks, semantic_source_pref=src)
                updated["tracks"] = updated_tracks
                updated["events_head"] = list(self._events)[:30]
                self._latest = updated
            self._broadcast_locked("semantic_source", {"source": src})
            if updated is not None:
                self._broadcast_locked(None, updated)
        # Pure display preference: keep BoundedReplayCache warm; _publish_cached_frame re-annotates on cache hit.
        return {"ok": True, "source": src}

    def attach_controller(self, controller):
        self._controller = controller

    def broadcast_seek_progress(self, current_idx, target_idx, total_frames):
        with self._lock:
            self._broadcast_locked(
                "seek_progress",
                {
                    "frame_idx": int(current_idx),
                    "target_idx": int(target_idx),
                    "total_frames": int(total_frames),
                },
            )

    def update_source_context(self, *, input_mode, source_label, endpoint, device_updates=None):
        with self._lock:
            self._input_mode = input_mode
            self.source_label = source_label
            self._endpoint = endpoint
            if isinstance(device_updates, dict):
                self._device_info.update(device_updates)
            self._reset_histories_locked()
            self._prev_states.clear()
            self._frame_times.clear()
            self._events.appendleft({
                "wall_ms": round(time.time() * 1000.0, 1),
                "kind": "status",
                "text": "切换展示数据源 -> {}".format(source_label),
            })
            self._broadcast_locked("init", self._snapshot_locked())

    def broadcast_sources(self):
        if self._controller is None:
            return
        payload = self._controller.sources_payload()
        with self._lock:
            self._broadcast_locked("sources", payload)

    def _strip_disabled_sidecar_from_latest_locked(self, sidecar_key, summary):
        if not isinstance(self._latest, dict):
            return
        updated = dict(self._latest)
        if sidecar_key == "macro_body":
            updated["macro_body"] = summary
            drop_keys = (
                "macro_body",
                "macro_tilt_deg",
                "macro_tilt_vel_dps",
                "macro_posture_label",
                "macro_posture_3class",
                "macro_height_ratio",
                "macro_floor_ratio",
                "macro_collapse_score",
            )
        elif sidecar_key == "hr09":
            updated["hr09_shadow"] = summary
            drop_keys = (
                "hr09_posture_label",
                "hr09_posture_confidence",
                "hr09_posture_probs",
                "hr09_fall_event_prob",
                "hr09_fall_candidate_state",
            )
        elif sidecar_key == "hr10":
            updated["hr10_shadow"] = summary
            drop_keys = (
                "skeleton_3d",
                "skeleton_joints_3d",
                "skeleton_joint_vis",
                "hr10_height_m",
                "hr10_height_locked",
                "hr10_vis_mean",
                "hr10_posture_label",
                "hr10_posture_confidence",
                "hr10_posture_probs",
                "hr10_action9_label",
                "hr10_fall_event_prob",
                "hr10_fall_candidate_state",
                "hr10_fov_edge_truncated",
            )
        else:
            drop_keys = ()

        tracks = self._latest.get("tracks")
        if tracks:
            new_tracks = []
            for tr in tracks:
                nt = dict(tr)
                for k in drop_keys:
                    nt.pop(k, None)
                new_tracks.append(nt)
            annotate_dual_shadow_consensus(new_tracks, semantic_source_pref=self._semantic_source_pref)
            updated["tracks"] = new_tracks
        updated["events_head"] = list(self._events)[:30]
        self._latest = updated
        self._broadcast_locked(None, updated)

    def set_macro_body_enabled(self, enabled):
        if self._macro_body_sidecar is None:
            return {"ok": True, "available": False, "enabled": False}
        state = self._macro_body_sidecar.set_enabled(bool(enabled))
        if self._controller is not None:
            self._controller.invalidate_cache()
        summary = self._macro_body_sidecar.status_summary()
        with self._lock:
            self._events.appendleft({
                "wall_ms": round(time.time() * 1000.0, 1),
                "kind": "info",
                "text": "物理宏体态引擎 (3锚点+主轴椭球) 已{}".format("启用" if state else "暂停"),
            })
            self._broadcast_locked("macro_body_status", summary)
            if not state:
                self._strip_disabled_sidecar_from_latest_locked("macro_body", summary)
        return dict(summary, ok=True)

    def set_hr09_enabled(self, enabled):
        if self._hr09_sidecar is None:
            return {"ok": True, "available": False, "enabled": False}
        state = self._hr09_sidecar.set_enabled(bool(enabled))
        if self._controller is not None:
            self._controller.invalidate_cache()
        summary = self._hr09_sidecar.status_summary()
        with self._lock:
            self._events.appendleft({
                "wall_ms": round(time.time() * 1000.0, 1),
                "kind": "info",
                "text": "HR-09 v2 影子语义推理已{}".format("启用 (confirmed=false)" if state else "暂停 (仅纯几何)"),
            })
            self._broadcast_locked("hr09_status", summary)
            if not state:
                self._strip_disabled_sidecar_from_latest_locked("hr09", summary)
        return dict(summary, ok=True)

    def set_hr10_enabled(self, enabled):
        if self._hr10_sidecar is None:
            return {"ok": True, "available": False, "enabled": False}
        state = self._hr10_sidecar.set_enabled(bool(enabled))
        if self._controller is not None:
            self._controller.invalidate_cache()
        summary = self._hr10_sidecar.status_summary()
        with self._lock:
            self._events.appendleft({
                "wall_ms": round(time.time() * 1000.0, 1),
                "kind": "info",
                "text": "HR-10 SKEL15 3D骨架影子已{}".format(
                    "启用 (confirmed=false · real_MPJPE=UNKNOWN)" if state else "暂停"
                ),
            })
            self._broadcast_locked("hr10_status", summary)
            if not state:
                self._strip_disabled_sidecar_from_latest_locked("hr10", summary)
        return dict(summary, ok=True)

    def request_background_reset(self):
        self._reset_bg_event.set()
        if self._controller is not None:
            self._controller.invalidate_cache()
        self.clear_history()

    def consume_background_reset(self):
        if self._reset_bg_event.is_set():
            self._reset_bg_event.clear()
            return True
        return False

    def request_env_rebuild(self):
        version = 0
        if self._env_mapper is not None:
            version = self._env_mapper.rebuild(plane_sha=None)
        self._rebuild_env_event.set()
        if self._controller is not None:
            self._controller.invalidate_cache()
        with self._lock:
            self._events.appendleft({
                "wall_ms": round(time.time() * 1000.0, 1),
                "kind": "info",
                "text": "已触发静态环境 3D 体素重建 (v{})".format(version),
            })
            self._broadcast_locked("env_status", self._env_status_locked())
        return version

    def consume_env_rebuild(self):
        if self._rebuild_env_event.is_set():
            self._rebuild_env_event.clear()
            return True
        return False

    def set_env_frozen(self, frozen=True):
        if self._env_mapper is None:
            return False
        state = self._env_mapper.set_frozen(bool(frozen))
        with self._lock:
            self._events.appendleft({
                "wall_ms": round(time.time() * 1000.0, 1),
                "kind": "info",
                "text": "静态环境模型已{}".format("冻结" if state else "解冻继续吸收"),
            })
            self._broadcast_locked("env_status", self._env_status_locked())
        return state

    def save_env_map(self):
        if self._env_mapper is None:
            raise RuntimeError("Static environment mapper is not enabled in this mode")
        plane = self._ground_refiner.summary_dict() if self._ground_refiner is not None else None
        res = self._env_mapper.save(plane_summary=plane)
        with self._lock:
            self._events.appendleft({
                "wall_ms": round(time.time() * 1000.0, 1),
                "kind": "info",
                "text": "静态环境已持久化保存 ({} 体素, {} KB)".format(
                    res["counts"]["total"], round(res["bytes"] / 1024.0, 1)
                ),
            })
            self._broadcast_locked("env_status", self._env_status_locked())
        return res

    def get_env_map(self, since_version=None):
        plane = self._ground_refiner.summary_dict() if self._ground_refiner is not None else None
        if self._env_mapper is None:
            return {
                "ok": True,
                "unchanged": False,
                "map_version": 0,
                "voxel_size_m": 0.06,
                "encoding": "int16_le_base64+uint8_base64",
                "ijk_b64": "",
                "classes_b64": "",
                "plane": plane,
                "stats": {
                    "map_version": 0,
                    "voxel_size_m": 0.06,
                    "frozen": True,
                    "converged": False,
                    "loaded_from_disk": False,
                    "frames_ingested": 0,
                    "candidate_voxels": 0,
                    "counts": {"total": 0, "floor": 0, "wall": 0, "furniture": 0},
                    "bounds_m": {"min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0]},
                    "saved_at_wall_s": None,
                    "persisted_path": None,
                },
                "semantic_truth": "UNKNOWN",
            }
        return self._env_mapper.get_map_payload(since_version=since_version, plane_summary=plane)

    def _env_status_locked(self):
        return {
            "env_map": self._env_mapper.status_summary() if self._env_mapper is not None else None,
            "plane": self._ground_refiner.summary_dict() if self._ground_refiner is not None else None,
        }

    def _snapshot_locked(self):
        snap = super()._snapshot_locked()
        snap["input_mode"] = self._input_mode
        snap["env_map"] = self._env_mapper.status_summary() if self._env_mapper is not None else None
        snap["plane"] = self._ground_refiner.summary_dict() if self._ground_refiner is not None else None
        snap["macro_body"] = self._macro_body_sidecar.status_summary() if self._macro_body_sidecar is not None else None
        snap["hr09_shadow"] = self._hr09_sidecar.status_summary() if self._hr09_sidecar is not None else None
        snap["hr10_shadow"] = self._hr10_sidecar.status_summary() if self._hr10_sidecar is not None else None
        snap["live_camera_url"] = self._live_camera_url
        snap["semantic_source_pref"] = self._semantic_source_pref
        if self._controller is not None:
            snap["sources"] = self._controller.sources_payload()
        snap["confirmed_enabled"] = False
        snap["semantic_truth"] = "UNKNOWN"
        return snap

    def record_timings(
        self,
        *,
        decode_ms=None,
        total_ms=None,
        tracker_ms=None,
        env_ms=None,
        preview_ms=None,
        macro_ms=None,
        hr09_ms=None,
        hr10_ms=None,
    ):
        with self._lock:
            if decode_ms is not None:
                self._decode_ms_ring.append(float(decode_ms))
            if total_ms is not None:
                self._total_ms_ring.append(float(total_ms))
                if len(self._total_ms_ring) >= 5:
                    self._metrics["p50_total_ms"] = round(float(np.percentile(self._total_ms_ring, 50.0)), 3)
                    self._metrics["p95_total_ms"] = round(float(np.percentile(self._total_ms_ring, 95.0)), 3)
            if tracker_ms is not None:
                self._tracker_ms_ring.append(float(tracker_ms))
                if len(self._tracker_ms_ring) >= 5:
                    self._metrics["p50_tracker_ms"] = round(float(np.percentile(self._tracker_ms_ring, 50.0)), 3)
                    self._metrics["p95_tracker_ms"] = round(float(np.percentile(self._tracker_ms_ring, 95.0)), 3)
            if env_ms is not None:
                self._env_ms_ring.append(float(env_ms))
            if preview_ms is not None:
                self._preview_ms_ring.append(float(preview_ms))
            if macro_ms is not None:
                self._macro_ms_ring.append(float(macro_ms))
            if hr09_ms is not None:
                self._hr09_ms_ring.append(float(hr09_ms))
            if hr10_ms is not None:
                self._hr10_ms_ring.append(float(hr10_ms))

    def update_metrics(self, **kwargs):
        with self._lock:
            self._metrics.update(kwargs)

    def record_error(self, err):
        with self._lock:
            self._metrics["errors"] += 1
            self._metrics["last_error"] = str(err)

    def health(self):
        now_mono = time.monotonic()
        with self._lock:
            latest = dict(self._latest) if isinstance(self._latest, dict) else None
            metrics = dict(self._metrics)
            last_mono = metrics.pop("last_frame_mono_s", None)
            frame_age_ms = round((now_mono - last_mono) * 1000.0, 1) if last_mono is not None else None
            return {
                "ok": True,
                "service": "lidar-human-s3-rk3588",
                "runtime": (
                    "rk3588-native-cpp17-3d"
                    if self._input_mode in ("foxglove", "session", "demo", "demo6")
                    else "esp32s3-uart-bridge"
                ),
                "input_mode": self._input_mode,
                "source": self.source_label,
                "endpoint": self._endpoint,
                "topic": self._topic,
                "imu_topic": self._imu_topic,
                "input_status": self._input_status or "waiting",
                "calibration_sha256": self._calibration_sha256,
                "started_wall_s": self._started_wall_s,
                "frame_age_ms": frame_age_ms,
                "state": latest.get("state") if latest else "UNKNOWN",
                "seq": latest.get("seq") if latest else None,
                "locked": latest.get("locked") if latest else 0,
                "max_concurrent_tracks": 12,
                "fall_suspected": latest.get("fall_suspected") if latest else 0,
                "fps": latest.get("fps") if latest else 0.0,
                "confirmed_enabled": False,
                "semantic_truth": "UNKNOWN",
                "device": dict(self._device_info),
                "plane": self._ground_refiner.summary_dict() if self._ground_refiner is not None else None,
                "env_map": self._env_mapper.status_summary() if self._env_mapper is not None else None,
                "macro_body": self._macro_body_sidecar.status_summary() if self._macro_body_sidecar is not None else None,
                "hr09_shadow": self._hr09_sidecar.status_summary() if self._hr09_sidecar is not None else None,
                "hr10_shadow": self._hr10_sidecar.status_summary() if self._hr10_sidecar is not None else None,
                "metrics": metrics,
            }

    def architecture(self):
        return build_architecture_descriptor(self)

    def diagnostics(self):
        """Comprehensive read-only diagnostic summary for UI modal and JSON export."""
        h = self.health()
        with self._lock:
            def _pct(ring, q):
                return round(float(np.percentile(ring, q)), 3) if len(ring) >= 3 else None

            timings = {
                "samples": len(self._total_ms_ring),
                "decode_p50_ms": _pct(self._decode_ms_ring, 50.0),
                "decode_p95_ms": _pct(self._decode_ms_ring, 95.0),
                "total_p50_ms": _pct(self._total_ms_ring, 50.0),
                "total_p95_ms": _pct(self._total_ms_ring, 95.0),
                "tracker_p50_ms": _pct(self._tracker_ms_ring, 50.0),
                "tracker_p95_ms": _pct(self._tracker_ms_ring, 95.0),
                "env_p50_ms": _pct(self._env_ms_ring, 50.0),
                "preview_p50_ms": _pct(self._preview_ms_ring, 50.0),
                "macro_p50_ms": _pct(self._macro_ms_ring, 50.0),
                "hr09_p50_ms": _pct(self._hr09_ms_ring, 50.0),
                "hr10_p50_ms": _pct(self._hr10_ms_ring, 50.0),
            }
            events_count = len(self._events)
            clients_count = len(self._subscribers)

        sources_summary = self._controller.sources_payload() if self._controller is not None else None
        cache_stats = self._controller.cache_summary() if self._controller is not None else None
        return {
            "ok": True,
            "generated_wall_s": round(time.time(), 3),
            "health": h,
            "timings": timings,
            "cache": cache_stats,
            "sse_clients": clients_count,
            "events_buffered": events_count,
            "sources_available": len(sources_summary["sources"]) if sources_summary else 1,
            "active_source_id": sources_summary["active_source_id"] if sources_summary else self._input_mode,
            "live_camera_url": self._live_camera_url,
            "contract": {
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


def _read_json_body(handler):
    try:
        length = int(handler.headers.get("Content-Length", "0") or "0")
    except ValueError:
        return {}
    if length <= 0 or length > 65536:
        return {}
    raw = handler.rfile.read(length)
    try:
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def make_service_handler(hub, controller=None, camera_cache=None):
    """Wrap human_s3_web handler with full-showcase APIs, /healthz, /api/architecture, /api/env_map/*, /api/camera/frame."""
    BaseHandler = make_handler(hub)

    class ServiceHandler(BaseHandler):
        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            if path == "/healthz":
                body = (json.dumps(hub.health(), ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                self._send_bytes(HTTPStatus.OK, "application/json; charset=utf-8", body)
                return
            if path == "/api/diagnostics":
                body = (json.dumps(hub.diagnostics(), ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                self._send_bytes(HTTPStatus.OK, "application/json; charset=utf-8", body)
                return
            if path == "/api/architecture":
                body = (json.dumps(hub.architecture(), ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                self._send_bytes(HTTPStatus.OK, "application/json; charset=utf-8", body)
                return
            if path == "/api/sources":
                if controller is not None:
                    payload = controller.sources_payload()
                else:
                    payload = {
                        "ok": True,
                        "switchable": False,
                        "active_source_id": hub._input_mode,
                        "sources": [{
                            "source_id": hub._input_mode,
                            "kind": hub._input_mode,
                            "title": hub.source_label,
                            "category": "当前源",
                            "has_camera": False,
                        }],
                        "playback": None,
                        "macro_body": hub._macro_body_sidecar.status_summary() if hub._macro_body_sidecar else None,
                        "hr09_shadow": hub._hr09_sidecar.status_summary() if hub._hr09_sidecar else None,
                        "hr10_shadow": hub._hr10_sidecar.status_summary() if hub._hr10_sidecar else None,
                        "live_camera_url": hub._live_camera_url,
                        "semantic_source_pref": hub.semantic_source_pref,
                    }
                body = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                self._send_bytes(HTTPStatus.OK, "application/json; charset=utf-8", body)
                return
            if path == "/api/camera/frame":
                if camera_cache is None:
                    self._send_bytes(HTTPStatus.NOT_FOUND, "application/json; charset=utf-8", b'{"error":"camera_unavailable"}\n')
                    return
                qs = parse_qs(parsed.query)
                sid = (qs.get("sid") or [""])[0]
                raw_fi = (qs.get("frame") or ["0"])[0]
                if not is_safe_session_id(sid):
                    self._send_bytes(HTTPStatus.BAD_REQUEST, "application/json; charset=utf-8", b'{"error":"invalid_sid"}\n')
                    return
                try:
                    fi = int(raw_fi)
                except ValueError:
                    self._send_bytes(HTTPStatus.BAD_REQUEST, "application/json; charset=utf-8", b'{"error":"invalid_frame"}\n')
                    return
                found = camera_cache.get_synced_jpeg(sid, fi)
                if found is None:
                    self._send_bytes(HTTPStatus.NOT_FOUND, "application/json; charset=utf-8", b'{"error":"camera_frame_not_found"}\n')
                    return
                jpeg, delta_ms, cam_idx, cam_total = found
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(jpeg)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Camera-Delta-Ms", "{:.1f}".format(delta_ms))
                self.send_header("X-Camera-Index", str(cam_idx))
                self.send_header("X-Camera-Total", str(cam_total))
                self.send_header("X-Camera-Role", "visual_reference_only")
                self.end_headers()
                self.wfile.write(jpeg)
                return
            if path == "/api/env_map":
                qs = parse_qs(parsed.query)
                since = None
                if "since_version" in qs and qs["since_version"]:
                    try:
                        since = int(qs["since_version"][0])
                    except ValueError:
                        since = None
                payload = hub.get_env_map(since_version=since)
                body = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                self._send_bytes(HTTPStatus.OK, "application/json; charset=utf-8", body)
                return
            super().do_GET()

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            if path == "/reset-background":
                hub.request_background_reset()
                self._send_bytes(
                    HTTPStatus.OK,
                    "application/json; charset=utf-8",
                    b'{"ok":true,"action":"reset_background"}\n',
                )
                return
            if path == "/api/source/switch":
                if controller is None:
                    self._send_bytes(
                        HTTPStatus.BAD_REQUEST,
                        "application/json; charset=utf-8",
                        b'{"ok":false,"error":"source_switching_not_enabled"}\n',
                    )
                    return
                req = _read_json_body(self)
                target_id = str(req.get("source_id") or "").strip()
                res = controller.request_switch(target_id)
                code = HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST
                body = (json.dumps(res, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                self._send_bytes(code, "application/json; charset=utf-8", body)
                return
            if path == "/api/playback":
                if controller is None:
                    self._send_bytes(
                        HTTPStatus.BAD_REQUEST,
                        "application/json; charset=utf-8",
                        b'{"ok":false,"error":"playback_control_not_enabled"}\n',
                    )
                    return
                req = _read_json_body(self)
                res = controller.handle_playback(req)
                code = HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST
                body = (json.dumps(res, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                self._send_bytes(code, "application/json; charset=utf-8", body)
                return
            if path == "/api/semantic/source":
                req = _read_json_body(self)
                res = hub.set_semantic_source_pref(req.get("source"))
                code = HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST
                body = (json.dumps(res, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                self._send_bytes(code, "application/json; charset=utf-8", body)
                return
            if path == "/api/macro_body/toggle":
                req = _read_json_body(self)
                enabled_req = req.get("enabled")
                if enabled_req is None:
                    cur = hub._macro_body_sidecar.enabled if hub._macro_body_sidecar else False
                    enabled_req = not cur
                res = hub.set_macro_body_enabled(bool(enabled_req))
                body = (json.dumps(res, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                self._send_bytes(HTTPStatus.OK, "application/json; charset=utf-8", body)
                return
            if path == "/api/hr09/toggle":
                req = _read_json_body(self)
                enabled_req = req.get("enabled")
                if enabled_req is None:
                    cur = hub._hr09_sidecar.enabled if hub._hr09_sidecar else False
                    enabled_req = not cur
                res = hub.set_hr09_enabled(bool(enabled_req))
                body = (json.dumps(res, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                self._send_bytes(HTTPStatus.OK, "application/json; charset=utf-8", body)
                return
            if path == "/api/hr10/toggle":
                req = _read_json_body(self)
                enabled_req = req.get("enabled")
                if enabled_req is None:
                    cur = hub._hr10_sidecar.enabled if hub._hr10_sidecar else False
                    enabled_req = not cur
                res = hub.set_hr10_enabled(bool(enabled_req))
                body = (json.dumps(res, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                self._send_bytes(HTTPStatus.OK, "application/json; charset=utf-8", body)
                return
            if path == "/api/env_map/rebuild":
                version = hub.request_env_rebuild()
                body = json.dumps(
                    {"ok": True, "action": "rebuild", "map_version": version},
                    separators=(",", ":"),
                ).encode("utf-8") + b"\n"
                self._send_bytes(HTTPStatus.OK, "application/json; charset=utf-8", body)
                return
            if path == "/api/env_map/freeze":
                req = _read_json_body(self)
                frozen_req = req.get("frozen", True)
                frozen = hub.set_env_frozen(bool(frozen_req))
                body = json.dumps(
                    {"ok": True, "action": "freeze", "frozen": frozen},
                    separators=(",", ":"),
                ).encode("utf-8") + b"\n"
                self._send_bytes(HTTPStatus.OK, "application/json; charset=utf-8", body)
                return
            if path == "/api/env_map/save":
                try:
                    res = hub.save_env_map()
                    body = (json.dumps(res, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                    self._send_bytes(HTTPStatus.OK, "application/json; charset=utf-8", body)
                except Exception as exc:
                    body = (
                        json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False) + "\n"
                    ).encode("utf-8")
                    self._send_bytes(HTTPStatus.BAD_REQUEST, "application/json; charset=utf-8", body)
                return
            super().do_POST()

    return ServiceHandler


def _foxglove_reader_loop(
    url,
    topic,
    imu_topic,
    slot,
    hub,
    ground_refiner,
    stop_event,
    *,
    first_frame_timeout,
    frame_timeout,
    is_live_active_fn=None,
):
    if is_live_active_fn is None or is_live_active_fn():
        hub.reset_input("waiting", "等待连接 RK3588 Foxglove {} ({})...".format(url, topic))
    imu_count = 0
    while not stop_event.is_set():
        try:
            got_any = False
            for kind, _log_ns, recv_wall_ms, recv_mono_ms, payload in stream_topics(
                url,
                topic,
                stop_event,
                imu_topic=imu_topic,
                first_frame_timeout=first_frame_timeout,
                frame_timeout=frame_timeout,
            ):
                if stop_event.is_set():
                    return
                active_live = True if is_live_active_fn is None else bool(is_live_active_fn())
                if not active_live:
                    continue
                if kind == "imu":
                    if ground_refiner is not None:
                        try:
                            imu = parse_ros1_imu(payload)
                            ground_refiner.gravity.feed_imu(
                                imu["ax"], imu["ay"], imu["az"],
                                imu["gx"], imu["gy"], imu["gz"],
                                stamp_s=imu["stamp_s"],
                            )
                            imu_count += 1
                            if imu_count % 50 == 0:
                                hub.update_metrics(imu_received=imu_count)
                        except Exception:
                            pass
                    continue
                if not got_any:
                    got_any = True
                    hub.input_status("streaming", "已连接 RK3588 Foxglove 实时流 ({})".format(topic))
                slot.put((recv_wall_ms, recv_mono_ms, payload))
                hub.update_metrics(received=slot.received, overwritten=slot.overwritten)
            if stop_event.is_set():
                return
            raise FoxgloveError("Foxglove stream ended")
        except Exception as exc:
            slot.clear()
            if is_live_active_fn is None or is_live_active_fn():
                hub.record_error(exc)
                hub.reset_input("closed", "Foxglove 连接中断，正在重连: {}".format(exc))
                hub.request_background_reset()
            stop_event.wait(1.0)


def _env_flag(name, default=True):
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input-mode",
        choices=("foxglove", "serial", "replay", "session", "demo", "demo6"),
        default=os.environ.get("HUMAN_S3_INPUT_MODE", "foxglove").strip().lower(),
    )
    parser.add_argument("--foxglove-url", default=os.environ.get("HUMAN_S3_FOXGLOVE_URL", DEFAULT_FOXGLOVE_URL))
    parser.add_argument("--topic", default=os.environ.get("HUMAN_S3_INPUT_TOPIC", DEFAULT_TOPIC))
    parser.add_argument("--imu-topic", default=os.environ.get("HUMAN_S3_IMU_TOPIC", DEFAULT_IMU_TOPIC))
    parser.add_argument("--disable-imu", action="store_true", default=not _env_flag("HUMAN_S3_ENABLE_IMU", True))
    parser.add_argument("--azimuth", type=Path, default=Path(os.environ.get("HUMAN_S3_AZIMUTH_CSV", DEFAULT_AZ_CSV)))
    parser.add_argument("--elevation", type=Path, default=Path(os.environ.get("HUMAN_S3_ELEVATION_CSV", DEFAULT_EL_CSV)))
    parser.add_argument("--lib", type=Path, default=Path(os.environ.get("HUMAN_S3_TRACKER_LIB", str(DEFAULT_LIB_PATH))))
    parser.add_argument("--mount-pitch-deg", type=float, default=float(os.environ.get("HUMAN_S3_MOUNT_PITCH_DEG", "26.0")))
    parser.add_argument("--mount-roll-deg", type=float, default=float(os.environ.get("HUMAN_S3_MOUNT_ROLL_DEG", "0.0")))
    parser.add_argument("--disable-planar-veto", action="store_true", default=not _env_flag("HUMAN_S3_PLANAR_VETO", True))
    parser.add_argument("--disable-vertical-lock", action="store_true", default=not _env_flag("HUMAN_S3_VERTICAL_LOCK", True))
    parser.add_argument("--env-map-dir", type=Path, default=Path(os.environ.get("HUMAN_S3_ENV_MAP_DIR", DEFAULT_ENV_MAP_DIR)))
    parser.add_argument("--env-voxel-m", type=float, default=float(os.environ.get("HUMAN_S3_ENV_VOXEL_M", "0.06")))
    parser.add_argument("--human-voxel-m", type=float, default=float(os.environ.get("HUMAN_S3_HUMAN_VOXEL_M", "0.05")))
    parser.add_argument("--disable-preview-2d", action="store_true", default=not _env_flag("HUMAN_S3_ENABLE_PREVIEW_2D", True))
    parser.add_argument("--disable-macro-body", action="store_true", default=not _env_flag("HUMAN_S3_ENABLE_MACRO_BODY", True))
    parser.add_argument(
        "--sessions-dir",
        type=Path,
        default=Path(os.environ["HUMAN_S3_SESSIONS_DIR"]) if os.environ.get("HUMAN_S3_SESSIONS_DIR") else None,
        help="Optional read-only directory of recorded IFW192S sessions for in-browser source switching",
    )
    parser.add_argument(
        "--hr09-models-dir",
        type=Path,
        default=Path(os.environ["HUMAN_S3_HR09_MODELS_DIR"]) if os.environ.get("HUMAN_S3_HR09_MODELS_DIR") else None,
        help="Optional read-only HR-09 v2 pure-NumPy models dir for shadow posture/fall probability display",
    )
    parser.add_argument("--disable-hr09-shadow", action="store_true", default=not _env_flag("HUMAN_S3_ENABLE_HR09", True))
    parser.add_argument(
        "--hr10-models-dir",
        type=Path,
        default=Path(os.environ["HUMAN_S3_HR10_MODELS_DIR"]) if os.environ.get("HUMAN_S3_HR10_MODELS_DIR") else None,
        help="Optional read-only HR-10 pure-NumPy models dir for SKEL15 3D skeleton & action shadow display (auto-detected when omitted)",
    )
    parser.add_argument("--disable-hr10-shadow", action="store_true", default=not _env_flag("HUMAN_S3_ENABLE_HR10", True))
    parser.add_argument(
        "--live-camera-url",
        default=os.environ.get("HUMAN_S3_LIVE_CAMERA_URL", ""),
        help="Optional live MJPEG camera reference URL (visual comparison only, never enters algorithm)",
    )
    parser.add_argument("--first-frame-timeout", type=float, default=float(os.environ.get("HUMAN_S3_FIRST_FRAME_TIMEOUT", "15.0")))
    parser.add_argument("--frame-timeout", type=float, default=float(os.environ.get("HUMAN_S3_FRAME_TIMEOUT", "3.0")))
    parser.add_argument("--port", type=Path, default=Path(os.environ.get("HUMAN_S3_SERIAL_PORT", DEFAULT_SERIAL_PORT)))
    parser.add_argument("--calibration", type=Path, default=Path(os.environ.get("HUMAN_S3_CALIBRATION_BIN", DEFAULT_CAL_BIN)))
    parser.add_argument("--spi-mhz", type=int, default=int(os.environ.get("HUMAN_S3_SPI_MHZ", "80")), choices=(40, 80))
    parser.add_argument("--vendor-dir", type=Path, default=Path(os.environ.get("HUMAN_S3_VENDOR_DIR", "/config/s3_runtime/vendor")))
    parser.add_argument("--replay", type=Path, default=None)
    parser.add_argument("--session", type=Path, default=None)
    parser.add_argument("--replay-fps", type=float, default=10.0)
    parser.add_argument("--no-loop", action="store_true", default=False)
    parser.add_argument("--host", default=os.environ.get("HUMAN_S3_HTTP_HOST", "0.0.0.0"))
    parser.add_argument("--http-port", type=int, default=int(os.environ.get("HUMAN_S3_HTTP_PORT", str(DEFAULT_HTTP_PORT))))
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.replay is not None:
        args.input_mode = "replay"
    elif args.session is not None:
        args.input_mode = "session"

    stop_event = threading.Event()
    slot = LatestSlot()

    def _handle_sig(_signum, _frame):
        stop_event.set()
        slot.close()

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, _handle_sig)
        signal.signal(signal.SIGINT, _handle_sig)

    threads = []
    tracker_ctx = None
    ground_refiner = None
    env_mapper = None
    controller = None
    camera_cache = None

    if args.input_mode in ("foxglove", "session", "demo", "demo6"):
        ground_refiner = SilentGroundRefiner(
            mount_pitch_deg=args.mount_pitch_deg,
            mount_roll_deg=args.mount_roll_deg,
        )
        env_mapper = StaticEnvVoxelMapper(
            voxel_size_m=args.env_voxel_m,
            save_dir=args.env_map_dir if args.input_mode == "foxglove" else None,
        )
        tracker_ctx = NativeHumanTracker(
            args.lib,
            mount_pitch_deg=args.mount_pitch_deg,
            mount_roll_deg=args.mount_roll_deg,
            enable_planar_veto=not args.disable_planar_veto,
            enable_vertical_lock=not args.disable_vertical_lock,
            human_voxel_size_m=args.human_voxel_m,
        )
        preview_encoder = None if args.disable_preview_2d else RangePreview2DEncoder(downsample=2)
        macro_body_sidecar = MacroBodySidecar(enabled=not args.disable_macro_body)
        hr09_sidecar = HR09ShadowSidecar(
            args.hr09_models_dir,
            enabled=(args.hr09_models_dir is not None and not args.disable_hr09_shadow),
        )
        hr10_models_dir = args.hr10_models_dir
        if hr10_models_dir is None and not args.disable_hr10_shadow:
            hr10_models_dir = find_default_hr10_models_dir()
        hr10_sidecar = HR10ShadowSidecar(
            hr10_models_dir,
            enabled=(hr10_models_dir is not None and not args.disable_hr10_shadow),
        )

        grid = None
        if args.azimuth.is_file() and args.elevation.is_file():
            grid = IFW192SHumanGrid.from_csv(args.azimuth, args.elevation)
            grid.attach_native_lib(args.lib)
        elif args.input_mode in ("foxglove", "session"):
            raise FileNotFoundError("Missing IFW192S calibration CSVs: {} / {}".format(args.azimuth, args.elevation))

        sessions_root = args.sessions_dir
        if sessions_root is None and args.session is not None and args.session.parent.is_dir():
            sessions_root = args.session.parent
        sessions_list = discover_sessions(sessions_root) if (sessions_root is not None and grid is not None) else []
        if args.session is not None:
            sid_arg = args.session.name
            if not any(s["sid"] == sid_arg for s in sessions_list):
                meta_p = args.session / "meta.json"
                meta_d = json.loads(meta_p.read_text(encoding="utf-8"))
                sessions_list.insert(0, {
                    "sid": sid_arg,
                    "source_id": "session:{}".format(sid_arg),
                    "title": sid_arg,
                    "category": "实采会话",
                    "highlight": "{} 帧实采雷达会话".format(len(meta_d.get("frames", []))),
                    "priority": 1,
                    "frame_count": len(meta_d.get("frames", [])),
                    "duration_sec": meta_d.get("duration_sec"),
                    "has_camera": (args.session / "camera.mjpeg").is_file() and (args.session / "camera_frames.jsonl").is_file(),
                    "path": str(args.session),
                })
        camera_cache = SessionCameraCache(sessions_root) if sessions_root is not None else None

        imu_topic = None if (args.input_mode != "foxglove" or args.disable_imu or not args.imu_topic) else args.imu_topic
        if args.input_mode == "foxglove":
            initial_src = "live"
            init_label = "实时 · RK3588 容器 C++17 3D空间多人体素"
            init_ep = args.foxglove_url
        elif args.input_mode == "session":
            if args.session is None:
                raise ValueError("--session path is required in session mode")
            initial_src = "session:{}".format(args.session.name)
            init_label = "离线会话 · {}".format(args.session.name)
            init_ep = str(args.session)
        elif args.input_mode == "demo6":
            initial_src = "demo6"
            init_label = "6人并发满载 · 跌倒+蹲起+多轨压测 (合成)"
            init_ep = "synthetic://6person_room"
        else:
            initial_src = "demo"
            init_label = "3人同框 · 跌倒恢复与防鬼影房间 (合成)"
            init_ep = "synthetic://3person_room"

        hub = HumanS3ServiceHub(
            init_label,
            input_mode=args.input_mode,
            endpoint=init_ep,
            topic=args.topic if args.input_mode == "foxglove" else None,
            imu_topic=imu_topic,
            calibration_sha256=grid.sha256 if grid is not None else None,
            ground_refiner=ground_refiner,
            env_mapper=env_mapper,
            macro_body_sidecar=macro_body_sidecar,
            hr09_sidecar=hr09_sidecar,
            hr10_sidecar=hr10_sidecar,
            live_camera_url=(args.live_camera_url or None),
        )
        hub.set_device_info({
            "profile": "human_kinematic_v5_3d",
            "runtime": "rk3588-cpp17-3d",
            "input_mode": args.input_mode,
            "transport": (
                "Foxglove {} ({})".format(args.foxglove_url, args.topic)
                if args.input_mode == "foxglove"
                else init_label
            ),
            "workspace_bytes": tracker_ctx.workspace_bytes,
            "tracker_bytes": tracker_ctx.tracker_bytes,
            "mount_pitch_deg": args.mount_pitch_deg,
            "mount_roll_deg": args.mount_roll_deg,
            "planar_veto": not args.disable_planar_veto,
            "max_concurrent_tracks": 12,
            "env_voxel_m": args.env_voxel_m,
            "human_voxel_m": args.human_voxel_m,
        })

        controller = ShowcaseController(
            initial_source_id=initial_src,
            live_enabled=(args.input_mode == "foxglove"),
            live_label="实时 · RK3588 Foxglove C++17 3D",
            live_endpoint=args.foxglove_url,
            live_topic=args.topic,
            sessions_list=sessions_list,
            grid=grid,
            tracker=tracker_ctx,
            ground_refiner=ground_refiner,
            env_mapper=env_mapper,
            preview_encoder=preview_encoder,
            macro_body_sidecar=macro_body_sidecar,
            hr09_sidecar=hr09_sidecar,
            hr10_sidecar=hr10_sidecar,
            hub=hub,
            slot=slot,
            default_fps=args.replay_fps,
            loop=not args.no_loop,
            mount_pitch_deg=args.mount_pitch_deg,
            mount_roll_deg=args.mount_roll_deg,
        )

        t_ctrl = threading.Thread(target=controller.run_loop, args=(stop_event,), daemon=True)
        threads.append(t_ctrl)
        if args.input_mode == "foxglove":
            t_reader = threading.Thread(
                target=_foxglove_reader_loop,
                args=(args.foxglove_url, args.topic, imu_topic, slot, hub, ground_refiner, stop_event),
                kwargs={
                    "first_frame_timeout": args.first_frame_timeout,
                    "frame_timeout": args.frame_timeout,
                    "is_live_active_fn": controller.is_live_active,
                },
                daemon=True,
            )
            threads.append(t_reader)
    elif args.input_mode == "serial":
        if args.vendor_dir.is_dir() and str(args.vendor_dir) not in sys.path:
            sys.path.insert(0, str(args.vendor_dir))
        cal_bytes = args.calibration.read_bytes()
        if len(cal_bytes) != CALIBRATION_BYTES:
            raise ValueError("Wrong calibration size: {}".format(len(cal_bytes)))
        hub = HumanS3ServiceHub(
            "实时 · ESP32-S3 串口 (容器化)",
            input_mode="serial",
            endpoint=str(args.port),
            live_camera_url=(args.live_camera_url or None),
        )
        t_serial = threading.Thread(
            target=follow_serial_device,
            args=(args.port, cal_bytes, args.spi_mhz, hub, stop_event),
            daemon=True,
        )
        threads.append(t_serial)
    else:
        if args.replay is None:
            raise ValueError("--replay path is required in replay mode")
        hub = HumanS3ServiceHub(
            "回放 · {}".format(args.replay.name),
            input_mode="replay",
            endpoint=str(args.replay),
        )
        t_replay = threading.Thread(
            target=feed_jsonl_replay,
            args=(args.replay, hub, args.replay_fps, not args.no_loop, stop_event),
            daemon=True,
        )
        threads.append(t_replay)

    server = ThreadingHTTPServer(
        (args.host, args.http_port),
        make_service_handler(hub, controller=controller, camera_cache=camera_cache),
    )
    server.timeout = 0.5
    for th in threads:
        th.start()
    print(
        "RK3588 Human-S3 3D Showcase service listening on http://{}:{}/ (mode={})".format(
            args.host, args.http_port, args.input_mode
        ),
        flush=True,
    )
    try:
        while not stop_event.is_set():
            server.handle_request()
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        slot.close()
        server.server_close()
        for th in threads:
            th.join(timeout=2.0)
        if tracker_ctx is not None:
            tracker_ctx.close()


if __name__ == "__main__":
    main()
