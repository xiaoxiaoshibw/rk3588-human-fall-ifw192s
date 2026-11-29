"""Dual-mode RK3588 container service for 3D static environment modeling, multi-person human
recognition, posture/state detection, fall monitoring, and full-showcase WebUI (:8896).

Modes (HUMAN_S3_INPUT_MODE / --input-mode):
  - foxglove (default): Runs firmware/esp32s3_human C++17 multi-person core as native
    libhuman_tracker.so/.dll subscribing read-only to Foxglove ws://127.0.0.1:8765
    (/innolidar_points + optional /inno_imu), running SilentGroundRefiner,
    StaticEnvVoxelMapper, lightweight 2D depth preview, and optional read-only HR-09 v2
    pure-NumPy shadow posture/fall-candidate sidecar.
  - serial: Connects to a physical ESP32-S3 over UART using human_s3_web.follow_serial_device().
  - session: Read-only offline replay of a recorded IFW192S session (meta.json + points.bin).
  - demo: Built-in synthetic 3-person room showcase (1 fall + 2 upright + anti-ghost room).
  - demo6: Built-in synthetic 6-person crowd showcase (6 concurrent locked humans: 1 fall + 1 bend + 4 walk).
  - replay: Replays a recorded Protocol 2 JSONL file over HTTP/SSE.

Also supports runtime interactive switching across live / demo / demo6 / read-only sessions
catalog (--sessions-dir), playback pause/resume/step/seek/speed, synchronized RGB visual
reference (/api/camera/frame), and diagnostics export (/api/diagnostics).

Python 3.8.10+ and NumPy 1.17.4+ compatible. confirmed_enabled=false; semantic_truth=UNKNOWN.
"""
import argparse
from collections import deque
from http import HTTPStatus
from http.server import ThreadingHTTPServer
import json
import math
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
from human_s3_web import (  # noqa: E402
    CALIBRATION_BYTES,
    HumanLiveHub,
    feed_jsonl_replay,
    follow_serial_device,
    make_handler,
)
from native_human_tracker import NativeHumanTracker  # noqa: E402
from pointcloud_grid import HUMAN_CELL_DTYPE, IFW192SHumanGrid  # noqa: E402
from preview_2d import RangePreview2DEncoder  # noqa: E402
from session_catalog import SessionCameraCache, discover_sessions, is_safe_session_id  # noqa: E402
from static_env_mapper import StaticEnvVoxelMapper  # noqa: E402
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

DEMO_CYCLE_FRAMES = 180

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
    """HumanLiveHub extended with /healthz, /api/env_map, /api/sources, /api/diagnostics, HR-09 & HR-10 shadow."""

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
        self._hr09_sidecar = hr09_sidecar
        self._hr10_sidecar = hr10_sidecar
        self._live_camera_url = live_camera_url or None
        self._controller = None
        self._started_wall_s = round(time.time(), 3)
        self._reset_bg_event = threading.Event()
        self._rebuild_env_event = threading.Event()
        self._total_ms_ring = deque(maxlen=200)
        self._tracker_ms_ring = deque(maxlen=200)
        self._env_ms_ring = deque(maxlen=200)
        self._preview_ms_ring = deque(maxlen=200)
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

    def attach_controller(self, controller):
        self._controller = controller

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

    def set_hr09_enabled(self, enabled):
        if self._hr09_sidecar is None:
            return {"ok": True, "available": False, "enabled": False}
        state = self._hr09_sidecar.set_enabled(bool(enabled))
        summary = self._hr09_sidecar.status_summary()
        with self._lock:
            self._events.appendleft({
                "wall_ms": round(time.time() * 1000.0, 1),
                "kind": "info",
                "text": "HR-09 v2 影子语义推理已{}".format("启用 (confirmed=false)" if state else "暂停 (仅纯几何)"),
            })
            self._broadcast_locked("hr09_status", summary)
        return dict(summary, ok=True)

    def set_hr10_enabled(self, enabled):
        if self._hr10_sidecar is None:
            return {"ok": True, "available": False, "enabled": False}
        state = self._hr10_sidecar.set_enabled(bool(enabled))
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
        return dict(summary, ok=True)

    def request_background_reset(self):
        self._reset_bg_event.set()
        self.clear_history()

    def consume_background_reset(self):
        if self._reset_bg_event.is_set():
            self._reset_bg_event.clear()
            return True
        return False

    def request_env_rebuild(self):
        version = 0
        if self._env_mapper is not None:
            # Clear plane_sha binding (None) so the worker's post-reset refined_plane
            # always binds cleanly and never skips cleanup if the room plane SHA repeats.
            version = self._env_mapper.rebuild(plane_sha=None)
        self._rebuild_env_event.set()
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
        snap["hr09_shadow"] = self._hr09_sidecar.status_summary() if self._hr09_sidecar is not None else None
        snap["hr10_shadow"] = self._hr10_sidecar.status_summary() if self._hr10_sidecar is not None else None
        snap["live_camera_url"] = self._live_camera_url
        if self._controller is not None:
            snap["sources"] = self._controller.sources_payload()
        snap["confirmed_enabled"] = False
        snap["semantic_truth"] = "UNKNOWN"
        return snap

    def record_timings(
        self,
        *,
        total_ms=None,
        tracker_ms=None,
        env_ms=None,
        preview_ms=None,
        hr09_ms=None,
        hr10_ms=None,
    ):
        with self._lock:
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
                "hr09_shadow": self._hr09_sidecar.status_summary() if self._hr09_sidecar is not None else None,
                "hr10_shadow": self._hr10_sidecar.status_summary() if self._hr10_sidecar is not None else None,
                "metrics": metrics,
            }

    def diagnostics(self):
        """Comprehensive read-only diagnostic summary for UI modal and JSON export."""
        h = self.health()
        with self._lock:
            def _pct(ring, q):
                return round(float(np.percentile(ring, q)), 3) if len(ring) >= 3 else None

            timings = {
                "samples": len(self._total_ms_ring),
                "total_p50_ms": _pct(self._total_ms_ring, 50.0),
                "total_p95_ms": _pct(self._total_ms_ring, 95.0),
                "tracker_p50_ms": _pct(self._tracker_ms_ring, 50.0),
                "tracker_p95_ms": _pct(self._tracker_ms_ring, 95.0),
                "env_p50_ms": _pct(self._env_ms_ring, 50.0),
                "preview_p50_ms": _pct(self._preview_ms_ring, 50.0),
                "hr09_p50_ms": _pct(self._hr09_ms_ring, 50.0),
                "hr10_p50_ms": _pct(self._hr10_ms_ring, 50.0),
            }
            events_count = len(self._events)
            clients_count = len(self._subscribers)

        sources_summary = self._controller.sources_payload() if self._controller is not None else None
        return {
            "ok": True,
            "generated_wall_s": round(time.time(), 3),
            "health": h,
            "timings": timings,
            "sse_clients": clients_count,
            "events_buffered": events_count,
            "sources_available": len(sources_summary["sources"]) if sources_summary else 1,
            "active_source_id": sources_summary["active_source_id"] if sources_summary else self._input_mode,
            "live_camera_url": self._live_camera_url,
            "contract": {
                "confirmed_enabled": False,
                "semantic_truth": "UNKNOWN",
                "real_human_mpjpe_mm": "UNKNOWN",
                "camera_enters_algorithm": False,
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
    """Wrap human_s3_web handler with full-showcase APIs, /healthz, /api/env_map/*, /api/camera/frame."""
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
                        "hr09_shadow": hub._hr09_sidecar.status_summary() if hub._hr09_sidecar else None,
                        "hr10_shadow": hub._hr10_sidecar.status_summary() if hub._hr10_sidecar else None,
                        "live_camera_url": hub._live_camera_url,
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
    hr09_sidecar=None,
    hr10_sidecar=None,
    fast_forward=False,
    stamp_s=None,
    calibration_sha="default",
    playback_info=None,
):
    """Run one unified frame through C++17 tracker + SilentGroundRefiner + StaticEnvVoxelMapper + optional 2D preview, HR-09 & HR-10 shadow."""
    step_res = tracker.step(cells, dt_sec=dt_sec, extract_human_voxels=True)
    tracker_ms = step_res["tracker_ms"]

    env_t0 = time.perf_counter()
    plane_summary = None
    env_summary = None

    if ground_refiner is not None:
        # Feed upright foot height samples from locked upright humans for foot-anchor fallback / cross-check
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
        # Wait for refined_plane (normally converges in ~10 frames) unless already converged
        # or floorless fallback window elapsed since ground_refiner started/reset.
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
    hr09_summary = None
    hr09_ms = 0.0
    if hr09_sidecar is not None:
        hr09_summary = hr09_sidecar.annotate_tracks(tracks, eff_stamp, calibration_sha=calibration_sha)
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
        )
        hr10_ms = float(hr10_summary.get("shadow_ms", 0.0) or 0.0)

    total_ms = round(
        float(decode_ms) + float(tracker_ms) + float(env_ms) + float(preview_ms) + float(hr09_ms) + float(hr10_ms),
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
        "hr09_ms": hr09_ms,
        "hr10_ms": hr10_ms,
        "latency_ms": total_ms,
        "tracks": tracks,
        "plane": plane_summary,
        "env_map": env_summary,
        "confirmed_enabled": False,
        "semantic_truth": "UNKNOWN",
    }
    if preview_2d is not None:
        frame["preview_2d"] = preview_2d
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
    hr09_sidecar=None,
    hr10_sidecar=None,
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
        hr09_sidecar=hr09_sidecar,
        hr10_sidecar=hr10_sidecar,
        stamp_s=stamp_s,
        calibration_sha=getattr(grid, "sha256", "default"),
    )
    return frame, seq, stamp_s, seq_gap, decode_stats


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


def generate_synthetic_room_cells(frame_idx, pitch_deg=26.0, sensor_height_m=1.35):
    """Synthesize a realistic 3D room (floor + back/side walls + table) with 3 people (1 falls & recovers).

    Returns contiguous HUMAN_CELL_DTYPE array in sensor coordinates.
    """
    p = math.radians(float(pitch_deg))
    cp, sp = math.cos(p), math.sin(p)

    def w2s_arr(wx, wy, wz):
        dz = wz - sensor_height_m
        sx = cp * wx - sp * dz
        sy = wy
        sz = sp * wx + cp * dz
        return sx, sy, sz

    best_r = np.full(192 * 256, 1e9, dtype=np.float32)
    pts_x = np.zeros(192 * 256, dtype=np.float32)
    pts_y = np.zeros(192 * 256, dtype=np.float32)
    pts_z = np.zeros(192 * 256, dtype=np.float32)

    def paint(rows, cols, wx, wy, wz):
        sx, sy, sz = w2s_arr(wx, wy, wz)
        rng = np.sqrt(sx * sx + sy * sy + sz * sz)
        ok = (rows >= 0) & (rows < 192) & (cols >= 0) & (cols < 256) & (rng >= 0.4) & (rng <= 7.8)
        if not np.any(ok):
            return
        idx = rows[ok] * 256 + cols[ok]
        r_ok = rng[ok]
        better = r_ok < best_r[idx]
        idx_b = idx[better]
        best_r[idx_b] = r_ok[better]
        pts_x[idx_b] = sx[ok][better]
        pts_y[idx_b] = sy[ok][better]
        pts_z[idx_b] = sz[ok][better]

    # 1. Floor (rows 124..186, cols 16..240)
    rr, cc = np.meshgrid(np.arange(124, 186, dtype=np.int32), np.arange(16, 240, dtype=np.int32), indexing="ij")
    fx = 1.15 + (186 - rr.ravel()) * 0.075
    fy = (128 - cc.ravel()) * 0.024
    fz = np.zeros_like(fx, dtype=np.float32)
    paint(rr.ravel(), cc.ravel(), fx.astype(np.float32), fy.astype(np.float32), fz)

    # 2. Back wall at x = 5.4 m (rows 22..126, cols 20..236)
    rr, cc = np.meshgrid(np.arange(22, 126, dtype=np.int32), np.arange(20, 236, dtype=np.int32), indexing="ij")
    wx = np.full(rr.size, 5.4, dtype=np.float32)
    wy = (128 - cc.ravel()).astype(np.float32) * 0.025
    wz = (126 - rr.ravel()).astype(np.float32) * 0.023
    paint(rr.ravel(), cc.ravel(), wx, wy, wz)

    # 3. Left wall at y = +2.6 m (rows 28..126, cols 8..22)
    rr, cc = np.meshgrid(np.arange(28, 126, dtype=np.int32), np.arange(8, 22, dtype=np.int32), indexing="ij")
    wx = (1.8 + (cc.ravel() - 8) * 0.25).astype(np.float32)
    wy = np.full(rr.size, 2.6, dtype=np.float32)
    wz = (126 - rr.ravel()).astype(np.float32) * 0.023
    paint(rr.ravel(), cc.ravel(), wx, wy, wz)

    # 4. Furniture desk on right side (x in 3.6..4.4, y in -2.1..-1.1, z in 0.0..0.78)
    rr, cc = np.meshgrid(np.arange(92, 126, dtype=np.int32), np.arange(182, 222, dtype=np.int32), indexing="ij")
    wx = np.full(rr.size, 3.85, dtype=np.float32)
    wy = (-1.15 - (cc.ravel() - 182) * 0.024).astype(np.float32)
    wz = ((126 - rr.ravel()) * 0.023).astype(np.float32)
    paint(rr.ravel(), cc.ravel(), wx, wy, wz)

    # 5. Three real-shaped curved 3D people (starting after f15 so room plane converges cleanly)
    t = frame_idx % DEMO_CYCLE_FRAMES
    if t >= 15:
        u = t - 15
        p1_y = 1.15 - 0.55 * math.sin(u * 0.055)
        p1_x = 2.95 + 0.25 * math.cos(u * 0.04)
        p2_x = 2.65
        if u < 30:
            p2_y = -0.35 + min(0.45, u * 0.03)
            p2_ztop, p2_hw = 1.72, 0.24
        elif u < 36:
            frac = (u - 29) / 6.0
            p2_y = 0.10
            p2_ztop = 1.72 - frac * 1.36
            p2_hw = 0.24 + frac * 0.46
        elif u < 78:
            p2_y = 0.10
            p2_ztop, p2_hw = 0.36, 0.70
        elif u < 86:
            frac = (u - 77) / 8.0
            p2_y = 0.10
            p2_ztop = 0.36 + frac * 1.36
            p2_hw = 0.70 - frac * 0.46
        else:
            p2_y = 0.10 + 0.20 * math.sin((u - 86) * 0.06)
            p2_ztop, p2_hw = 1.72, 0.24
        p3_y = -1.15 + 0.45 * math.sin(u * 0.05 + 0.8)
        p3_x = 3.25 + 0.20 * math.cos(u * 0.045)

        people = [
            (p1_x, p1_y, 0.05, 1.74, 0.24),
            (p2_x, p2_y, 0.05, p2_ztop, p2_hw),
            (p3_x, p3_y, 0.05, 1.66, 0.23),
        ]
        for px, py, pz0, pz1, hw in people:
            c_center = int(round(128 - py / 0.025))
            c_half = max(6, int(round(hw / 0.025)))
            r_bot = 123
            r_top = max(45, int(round(r_bot - (pz1 - pz0) / 0.032)))
            rr_p, cc_p = np.meshgrid(
                np.arange(r_top, r_bot + 1, dtype=np.int32),
                np.arange(c_center - c_half, c_center + c_half + 1, dtype=np.int32),
                indexing="ij",
            )
            frac_z = (r_bot - rr_p).astype(np.float32) / float(max(1, r_bot - r_top))
            frac_y = ((cc_p - (c_center - c_half)).astype(np.float32) / float(max(1, 2 * c_half))) * 2.0 - 1.0
            p_wz = pz0 + frac_z * (pz1 - pz0)
            p_wy = py + frac_y * hw
            p_wx = px - 0.10 * np.sqrt(np.maximum(0.0, 1.0 - frac_y * frac_y))
            paint(rr_p.ravel(), cc_p.ravel(), p_wx.ravel(), p_wy.ravel(), p_wz.ravel())

    valid = np.flatnonzero(best_r < 1e8)
    out = np.empty(len(valid), dtype=HUMAN_CELL_DTYPE)
    out["cell"] = valid.astype("<u2")
    out["range_mm"] = np.clip(np.rint(best_r[valid] * 1000.0), 1.0, 65535.0).astype("<u2")
    out["x"] = pts_x[valid]
    out["y"] = pts_y[valid]
    out["z"] = pts_z[valid]
    return out


def generate_synthetic_crowd6_cells(frame_idx, pitch_deg=26.0, sensor_height_m=1.35):
    """Synthesize a wide 3D room with 6 concurrent people (1 falls & recovers, 1 squats/bends, 4 walk).

    Demonstrates C++17 >=6 concurrent human locking, anti-adhesion separation, and anti-ghost room mapping.
    """
    p = math.radians(float(pitch_deg))
    cp, sp = math.cos(p), math.sin(p)

    def w2s_arr(wx, wy, wz):
        dz = wz - sensor_height_m
        sx = cp * wx - sp * dz
        sy = wy
        sz = sp * wx + cp * dz
        return sx, sy, sz

    best_r = np.full(192 * 256, 1e9, dtype=np.float32)
    pts_x = np.zeros(192 * 256, dtype=np.float32)
    pts_y = np.zeros(192 * 256, dtype=np.float32)
    pts_z = np.zeros(192 * 256, dtype=np.float32)

    def paint(rows, cols, wx, wy, wz):
        sx, sy, sz = w2s_arr(wx, wy, wz)
        rng = np.sqrt(sx * sx + sy * sy + sz * sz)
        ok = (rows >= 0) & (rows < 192) & (cols >= 0) & (cols < 256) & (rng >= 0.4) & (rng <= 7.8)
        if not np.any(ok):
            return
        idx = rows[ok] * 256 + cols[ok]
        r_ok = rng[ok]
        better = r_ok < best_r[idx]
        idx_b = idx[better]
        best_r[idx_b] = r_ok[better]
        pts_x[idx_b] = sx[ok][better]
        pts_y[idx_b] = sy[ok][better]
        pts_z[idx_b] = sz[ok][better]

    # 1. Wide room floor (cols 6..250)
    rr, cc = np.meshgrid(np.arange(124, 186, dtype=np.int32), np.arange(6, 250, dtype=np.int32), indexing="ij")
    fx = 1.15 + (186 - rr.ravel()) * 0.078
    fy = (128 - cc.ravel()) * 0.025
    fz = np.zeros_like(fx, dtype=np.float32)
    paint(rr.ravel(), cc.ravel(), fx.astype(np.float32), fy.astype(np.float32), fz)

    # 2. Back wall at x = 5.6 m
    rr, cc = np.meshgrid(np.arange(20, 126, dtype=np.int32), np.arange(10, 246, dtype=np.int32), indexing="ij")
    wx = np.full(rr.size, 5.6, dtype=np.float32)
    wy = (128 - cc.ravel()).astype(np.float32) * 0.025
    wz = (126 - rr.ravel()).astype(np.float32) * 0.023
    paint(rr.ravel(), cc.ravel(), wx, wy, wz)

    # 3. Left wall at y = +2.95 m
    rr, cc = np.meshgrid(np.arange(26, 126, dtype=np.int32), np.arange(4, 14, dtype=np.int32), indexing="ij")
    wx = (1.8 + (cc.ravel() - 4) * 0.36).astype(np.float32)
    wy = np.full(rr.size, 2.95, dtype=np.float32)
    wz = (126 - rr.ravel()).astype(np.float32) * 0.023
    paint(rr.ravel(), cc.ravel(), wx, wy, wz)

    # 4. Rear furniture counter at x = 4.65 m
    rr, cc = np.meshgrid(np.arange(92, 126, dtype=np.int32), np.arange(188, 232, dtype=np.int32), indexing="ij")
    wx = np.full(rr.size, 4.65, dtype=np.float32)
    wy = (-1.45 - (cc.ravel() - 188) * 0.022).astype(np.float32)
    wz = ((126 - rr.ravel()) * 0.023).astype(np.float32)
    paint(rr.ravel(), cc.ravel(), wx, wy, wz)

    # 5. Six distinct well-separated curved 3D people (starting after f15)
    t = frame_idx % DEMO_CYCLE_FRAMES
    if t >= 15:
        u = t - 15
        # Brisk forward/back walking along depth X inside 6 non-overlapping lateral lanes
        # so all 6 cross radial depth + horizontal displacement lock gates quickly.
        p1_x = 3.15 + 0.50 * math.sin(u * 0.10 + 0.0)
        p1_y = 2.25 + 0.14 * math.sin(u * 0.08 + 0.4)

        # Person 2: left-center lane (walks in u=0..29, falls fast u=30..36, stays down -> FALL_SUSPECTED, recovers u=78..86)
        p2_y = 1.35
        if u < 30:
            p2_x = 3.25 - min(0.70, u * 0.032)
            p2_ztop, p2_hw = 1.72, 0.21
        elif u < 36:
            frac = (u - 29) / 6.0
            p2_x = 2.55
            p2_ztop = 1.72 - frac * 1.36
            p2_hw = 0.21 + frac * 0.34
        elif u < 78:
            p2_x = 2.55
            p2_ztop, p2_hw = 0.36, 0.55
        elif u < 86:
            frac = (u - 77) / 8.0
            p2_x = 2.55
            p2_ztop = 0.36 + frac * 1.36
            p2_hw = 0.55 - frac * 0.34
        else:
            p2_x = 2.55 + 0.45 * math.sin((u - 86) * 0.10)
            p2_ztop, p2_hw = 1.72, 0.21

        # Person 3: center-left lane (upright walker)
        p3_x = 3.10 + 0.52 * math.sin(u * 0.11 + 1.0)
        p3_y = 0.45 + 0.14 * math.sin(u * 0.09 + 1.3)

        # Person 4: center-right lane (walks in, bends/squats smoothly to 0.90m and rises, non-fall ADL)
        p4_y = -0.45
        if u < 40:
            p4_x = 3.30 - min(0.65, u * 0.030)
            p4_ztop, p4_hw = 1.68, 0.21
        elif u < 48:
            frac = (u - 39) / 8.0
            p4_x = 2.65
            p4_ztop, p4_hw = 1.68 - frac * 0.76, 0.21 + frac * 0.07
        elif u < 66:
            p4_x = 2.65
            p4_ztop, p4_hw = 0.92, 0.28
        elif u < 74:
            frac = (u - 65) / 8.0
            p4_x = 2.65
            p4_ztop, p4_hw = 0.92 + frac * 0.76, 0.28 - frac * 0.07
        else:
            p4_x = 2.65 + 0.45 * math.sin((u - 74) * 0.10)
            p4_ztop, p4_hw = 1.68, 0.21

        # Person 5: right-center lane (upright walker)
        p5_x = 3.25 + 0.50 * math.sin(u * 0.10 + 2.1)
        p5_y = -1.35 + 0.14 * math.sin(u * 0.08 + 2.4)

        # Person 6: far right lane (upright walker)
        p6_x = 2.95 + 0.50 * math.sin(u * 0.11 + 3.0)
        p6_y = -2.20 + 0.14 * math.sin(u * 0.09 + 0.8)

        people = [
            (p1_x, p1_y, 0.05, 1.76, 0.21),
            (p2_x, p2_y, 0.05, p2_ztop, p2_hw),
            (p3_x, p3_y, 0.05, 1.69, 0.21),
            (p4_x, p4_y, 0.05, p4_ztop, p4_hw),
            (p5_x, p5_y, 0.05, 1.64, 0.21),
            (p6_x, p6_y, 0.05, 1.73, 0.21),
        ]
        for px, py, pz0, pz1, hw in people:
            c_center = int(round(128 - py / 0.025))
            c_half = max(6, int(round(hw / 0.025)))
            r_bot = 123
            r_top = max(45, int(round(r_bot - (pz1 - pz0) / 0.032)))
            rr_p, cc_p = np.meshgrid(
                np.arange(r_top, r_bot + 1, dtype=np.int32),
                np.arange(c_center - c_half, c_center + c_half + 1, dtype=np.int32),
                indexing="ij",
            )
            frac_z = (r_bot - rr_p).astype(np.float32) / float(max(1, r_bot - r_top))
            frac_y = ((cc_p - (c_center - c_half)).astype(np.float32) / float(max(1, 2 * c_half))) * 2.0 - 1.0
            p_wz = pz0 + frac_z * (pz1 - pz0)
            p_wy = py + frac_y * hw
            p_wx = px - 0.10 * np.sqrt(np.maximum(0.0, 1.0 - frac_y * frac_y))
            paint(rr_p.ravel(), cc_p.ravel(), p_wx.ravel(), p_wy.ravel(), p_wz.ravel())

    valid = np.flatnonzero(best_r < 1e8)
    out = np.empty(len(valid), dtype=HUMAN_CELL_DTYPE)
    out["cell"] = valid.astype("<u2")
    out["range_mm"] = np.clip(np.rint(best_r[valid] * 1000.0), 1.0, 65535.0).astype("<u2")
    out["x"] = pts_x[valid]
    out["y"] = pts_y[valid]
    out["z"] = pts_z[valid]
    return out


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
        hr10_sidecar=None,
        default_fps=10.0,
        loop=True,
        mount_pitch_deg=26.0,
        mount_roll_deg=0.0,
    ):
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._grid = grid
        self._tracker = tracker
        self._ground_refiner = ground_refiner
        self._env_mapper = env_mapper
        self._preview_encoder = preview_encoder
        self._hr09_sidecar = hr09_sidecar
        self._hr10_sidecar = hr10_sidecar
        self._hub = hub
        self._slot = slot
        self._default_fps = max(0.5, float(default_fps))
        self._loop = bool(loop)
        self._mount_pitch_deg = float(mount_pitch_deg)
        self._mount_roll_deg = float(mount_roll_deg)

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
                "hr09_shadow": self._hr09_sidecar.status_summary() if self._hr09_sidecar else None,
                "hr10_shadow": self._hr10_sidecar.status_summary() if self._hr10_sidecar else None,
                "live_camera_url": self._hub._live_camera_url,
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
        if self._slot is not None:
            self._slot.clear()
        return {"ok": True, "source_id": source_id, "title": self._source_map[source_id]["title"]}

    def handle_playback(self, req):
        action = str(req.get("action") or "").strip().lower()
        with self._lock:
            active_meta = self._source_map.get(self._active_source_id, {})
            if active_meta.get("kind") not in ("session", "demo", "demo6"):
                return {"ok": False, "error": "playback_not_supported_in_live_mode"}
            if action == "pause":
                self._paused = True
            elif action == "resume":
                self._paused = False
            elif action == "toggle":
                self._paused = not self._paused
            elif action == "step":
                self._paused = True
                self._step_budget += 1
            elif action == "restart":
                self._pending_seek = 0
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
                max_i = max(0, self._total_frames - 1) if self._total_frames > 0 else 0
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
        if self._hr09_sidecar is not None:
            self._hr09_sidecar.reset()
        if self._hr10_sidecar is not None:
            self._hr10_sidecar.reset()

    def _make_playback_info(self, meta, frame_idx, total_frames):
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
                    hr09_sidecar=self._hr09_sidecar,
                    hr10_sidecar=self._hr10_sidecar,
                )
                previous_seq = seq
                prev_stamp_s = stamp_s
                processed += 1
                if seq_gap:
                    seq_gaps += 1
                frame["playback"] = self._make_playback_info(meta, processed, 0)
                self._hub.record_timings(
                    total_ms=frame["latency_ms"],
                    tracker_ms=frame["tracker_ms"],
                    env_ms=frame["env_ms"],
                    preview_ms=frame.get("preview_ms"),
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

        with self._lock:
            self._total_frames = n_frames
            self._timeline = [-1] * n_frames

        self._hub.input_status("streaming", "只读实采回放: {} ({} 帧)".format(meta["title"], n_frames))
        processed = 0
        mm = np.memmap(str(session_dir / "points.bin"), dtype=_SESSION_ROW_DTYPE, mode="r")
        try:
            idx = 0
            prev_t = None
            while not self._has_switch_or_stop(stop_event):
                action, seek_tgt = self._wait_if_paused(stop_event)
                if action == "switch":
                    return
                if action == "seek":
                    if seek_tgt < idx or seek_tgt == 0:
                        self._reset_pipeline_for_source(meta)
                        self._hub.clear_history()
                        prev_t = None
                        idx = 0
                        with self._lock:
                            self._timeline = [-1] * n_frames
                    # Fast-forward causally to seek_tgt - 1 (skipping PNG encoding on intermediate frames)
                    while idx < seek_tgt and not self._has_switch_or_stop(stop_event):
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
                        ff_frame = step_perception_frame(
                            cells,
                            self._tracker,
                            seq=seq,
                            dt_sec=dt_sec,
                            decode_ms=0.0,
                            valid_cells_override=dstats["valid_cells"],
                            ground_refiner=self._ground_refiner,
                            env_mapper=self._env_mapper,
                            preview_encoder=None,
                            hr09_sidecar=self._hr09_sidecar,
                            hr10_sidecar=self._hr10_sidecar,
                            fast_forward=(idx < seek_tgt - 24),
                            stamp_s=t_s,
                            calibration_sha=self._grid.sha256,
                        )
                        with self._lock:
                            self._timeline[idx] = _frame_timeline_code(ff_frame)
                        self._hub.record_history_silent(ff_frame)
                        idx += 1
                    if self._has_switch_or_stop(stop_event):
                        return
                    self._hub.broadcast_init_snapshot()

                if idx >= n_frames:
                    if not self._loop:
                        with self._lock:
                            self._paused = True
                        self._hub.broadcast_sources()
                        continue
                    self._reset_pipeline_for_source(meta)
                    self._hub.clear_history()
                    idx = 0
                    prev_t = None
                    with self._lock:
                        self._timeline = [-1] * n_frames

                if self._hub.consume_background_reset():
                    self._tracker.reset()
                    if self._hr09_sidecar is not None:
                        self._hr09_sidecar.reset()
                    if self._hr10_sidecar is not None:
                        self._hr10_sidecar.reset()
                if self._hub.consume_env_rebuild() and self._ground_refiner is not None:
                    self._ground_refiner.reset()
                    n = self._ground_refiner.normal
                    self._tracker.set_world_plane(
                        float(n[0]), float(n[1]), float(n[2]), self._ground_refiner.effective_offset_m
                    )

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
                    hr09_sidecar=self._hr09_sidecar,
                    hr10_sidecar=self._hr10_sidecar,
                    stamp_s=t_s,
                    calibration_sha=self._grid.sha256,
                )
                with self._lock:
                    self._frame_idx = idx
                    self._timeline[idx] = _frame_timeline_code(frame)
                frame["playback"] = self._make_playback_info(meta, idx, n_frames)

                processed += 1
                self._hub.record_timings(
                    total_ms=frame["latency_ms"],
                    tracker_ms=frame["tracker_ms"],
                    env_ms=frame["env_ms"],
                    preview_ms=frame.get("preview_ms"),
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
                    last_hr09_ms=frame.get("hr09_ms"),
                    last_hr10_ms=frame.get("hr10_ms"),
                    last_total_ms=frame["latency_ms"],
                    last_valid_cells=dstats["valid_cells"],
                    last_frame_mono_s=time.monotonic(),
                )
                self._hub.publish(frame)
                idx += 1
                self._sleep_paced(time.perf_counter() - t0, base_interval, stop_event)
        finally:
            del mm

    def _run_synthetic_demo(self, meta, stop_event):
        gen_fn = generate_synthetic_crowd6_cells if meta["kind"] == "demo6" else generate_synthetic_room_cells
        base_interval = 1.0 / self._default_fps
        n_frames = DEMO_CYCLE_FRAMES
        with self._lock:
            self._total_frames = n_frames
            self._timeline = [-1] * n_frames

        self._hub.input_status("streaming", meta["title"])
        seq = 0
        idx = 0
        while not self._has_switch_or_stop(stop_event):
            action, seek_tgt = self._wait_if_paused(stop_event)
            if action == "switch":
                return
            if action == "seek":
                if seek_tgt < idx or seek_tgt == 0:
                    self._reset_pipeline_for_source(meta)
                    self._hub.clear_history()
                    idx = 0
                    with self._lock:
                        self._timeline = [-1] * n_frames
                while idx < seek_tgt and not self._has_switch_or_stop(stop_event):
                    cells = gen_fn(idx, pitch_deg=self._mount_pitch_deg)
                    ff = step_perception_frame(
                        cells,
                        self._tracker,
                        seq=seq,
                        dt_sec=0.100,
                        decode_ms=0.0,
                        valid_cells_override=len(cells),
                        ground_refiner=self._ground_refiner,
                        env_mapper=self._env_mapper,
                        preview_encoder=None,
                        hr09_sidecar=self._hr09_sidecar,
                        hr10_sidecar=self._hr10_sidecar,
                        fast_forward=(idx < seek_tgt - 24),
                        stamp_s=seq * 0.100,
                        calibration_sha=meta["kind"],
                    )
                    with self._lock:
                        self._timeline[idx] = _frame_timeline_code(ff)
                    self._hub.record_history_silent(ff)
                    idx += 1
                    seq += 1
                if self._has_switch_or_stop(stop_event):
                    return
                self._hub.broadcast_init_snapshot()

            if idx >= n_frames:
                idx = 0
                with self._lock:
                    self._timeline = [-1] * n_frames

            if self._hub.consume_background_reset():
                self._tracker.reset()
                if self._hr09_sidecar is not None:
                    self._hr09_sidecar.reset()
                if self._hr10_sidecar is not None:
                    self._hr10_sidecar.reset()
            if self._hub.consume_env_rebuild() and self._ground_refiner is not None:
                self._ground_refiner.reset()
                n = self._ground_refiner.normal
                self._tracker.set_world_plane(
                    float(n[0]), float(n[1]), float(n[2]), self._ground_refiner.effective_offset_m
                )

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
                hr09_sidecar=self._hr09_sidecar,
                hr10_sidecar=self._hr10_sidecar,
                stamp_s=seq * 0.100,
                calibration_sha=meta["kind"],
            )
            with self._lock:
                self._frame_idx = idx
                self._timeline[idx] = _frame_timeline_code(frame)
            frame["playback"] = self._make_playback_info(meta, idx, n_frames)

            seq += 1
            idx += 1
            self._hub.record_timings(
                total_ms=frame["latency_ms"],
                tracker_ms=frame["tracker_ms"],
                env_ms=frame["env_ms"],
                preview_ms=frame.get("preview_ms"),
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
                last_hr09_ms=frame.get("hr09_ms"),
                last_hr10_ms=frame.get("hr10_ms"),
                last_total_ms=frame["latency_ms"],
                last_valid_cells=len(cells),
                last_frame_mono_s=time.monotonic(),
            )
            self._hub.publish(frame)
            self._sleep_paced(time.perf_counter() - t0, base_interval, stop_event)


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

        # Load calibration grid if CSV files exist (required for foxglove and session replay)
        grid = None
        if args.azimuth.is_file() and args.elevation.is_file():
            grid = IFW192SHumanGrid.from_csv(args.azimuth, args.elevation)
            grid.attach_native_lib(args.lib)
        elif args.input_mode in ("foxglove", "session"):
            raise FileNotFoundError("Missing IFW192S calibration CSVs: {} / {}".format(args.azimuth, args.elevation))

        # Discover read-only sessions catalog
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
