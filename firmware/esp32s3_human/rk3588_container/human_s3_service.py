"""Dual-mode RK3588 container service for 3D static environment modeling + multi-person human WebUI (:8896).

Modes (HUMAN_S3_INPUT_MODE / --input-mode):
  - foxglove (default): Runs the firmware/esp32s3_human C++17 multi-person core compiled as
    native ARM64/x86_64 libhuman_tracker.so, subscribing read-only to Foxglove ws://127.0.0.1:8765
    (/innolidar_points + optional /inno_imu), running pure-NumPy SilentGroundRefiner and
    StaticEnvVoxelMapper, and serving the 3D spatial WebUI on :8896.
  - serial: Connects to a physical ESP32-S3 over UART (/dev/serial/by-id/... or /dev/ttyACM4)
    using human_s3_web.follow_serial_device() and serves the exact same :8896 WebUI.
  - session: Read-only offline replay of a recorded IFW192S session directory (meta.json + points.bin)
    through the exact same C++17 tracker + SilentGroundRefiner + StaticEnvVoxelMapper pipeline.
  - demo: Built-in synthetic 3-person room scenario (floor + walls + furniture + 3 people where
    1 falls and recovers) for offline 3D WebUI demonstration when no live subjects are present.
  - replay: Replays a recorded Protocol 2 JSONL file over HTTP/SSE.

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
from human_s3_web import (  # noqa: E402
    CALIBRATION_BYTES,
    HumanLiveHub,
    feed_jsonl_replay,
    follow_serial_device,
    make_handler,
)
from native_human_tracker import NativeHumanTracker  # noqa: E402
from pointcloud_grid import HUMAN_CELL_DTYPE, IFW192SHumanGrid  # noqa: E402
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
    """HumanLiveHub extended with /healthz, /api/env_map lifecycle, and latency stats."""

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
    ):
        super().__init__(source_label)
        self._input_mode = input_mode
        self._endpoint = endpoint
        self._topic = topic
        self._imu_topic = imu_topic
        self._calibration_sha256 = calibration_sha256
        self._ground_refiner = ground_refiner
        self._env_mapper = env_mapper
        self._started_wall_s = round(time.time(), 3)
        self._reset_bg_event = threading.Event()
        self._rebuild_env_event = threading.Event()
        self._total_ms_ring = deque(maxlen=200)
        self._tracker_ms_ring = deque(maxlen=200)
        self._env_ms_ring = deque(maxlen=200)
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
            "last_total_ms": None,
            "p95_total_ms": None,
            "p95_tracker_ms": None,
            "last_valid_cells": None,
            "last_frame_mono_s": None,
        }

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
            plane_sha = self._ground_refiner.sha256 if self._ground_refiner is not None else None
            version = self._env_mapper.rebuild(plane_sha=plane_sha)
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
        snap["confirmed_enabled"] = False
        snap["semantic_truth"] = "UNKNOWN"
        return snap

    def record_timings(self, *, total_ms=None, tracker_ms=None, env_ms=None):
        with self._lock:
            if total_ms is not None:
                self._total_ms_ring.append(float(total_ms))
                if len(self._total_ms_ring) >= 5:
                    self._metrics["p95_total_ms"] = round(float(np.percentile(self._total_ms_ring, 95.0)), 3)
            if tracker_ms is not None:
                self._tracker_ms_ring.append(float(tracker_ms))
                if len(self._tracker_ms_ring) >= 5:
                    self._metrics["p95_tracker_ms"] = round(float(np.percentile(self._tracker_ms_ring, 95.0)), 3)
            if env_ms is not None:
                self._env_ms_ring.append(float(env_ms))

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
                    if self._input_mode in ("foxglove", "session", "demo")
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
                "metrics": metrics,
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


def make_service_handler(hub):
    """Wrap human_s3_web handler with /healthz, /reset-background, and /api/env_map/* APIs."""
    BaseHandler = make_handler(hub)

    class ServiceHandler(BaseHandler):
        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            if path == "/healthz":
                body = (json.dumps(hub.health(), ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                self._send_bytes(HTTPStatus.OK, "application/json; charset=utf-8", body)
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
):
    """Run one unified frame through C++17 tracker + SilentGroundRefiner + StaticEnvVoxelMapper."""
    step_res = tracker.step(cells, dt_sec=dt_sec, extract_human_voxels=True)
    tracker_ms = step_res["tracker_ms"]

    env_t0 = time.perf_counter()
    plane_summary = None
    env_summary = None

    if ground_refiner is not None:
        # Feed upright foot height samples from locked upright humans for foot-anchor fallback / cross-check
        for tr in step_res.get("tracks", ()):
            if tr.get("fall_state") == "UPRIGHT" and tr.get("height_m", 0.0) >= 0.95:
                wxyz = tr.get("world_xyz_m") or [0.0, 0.0, 0.0]
                ground_refiner.observe_upright_foot(tr.get("h_p05", 0.0), wxyz[0], wxyz[1])

        static_pts = tracker.extract_static_points(2000) if ground_refiner.is_check_due() else None
        plane_changed = ground_refiner.observe_frame(static_pts)
        plane_summary = ground_refiner.summary_dict()
        if plane_changed:
            n = ground_refiner.normal
            tracker.set_world_plane(float(n[0]), float(n[1]), float(n[2]), ground_refiner.effective_offset_m)

    if env_mapper is not None:
        if plane_summary is not None:
            env_mapper.on_plane_updated(plane_summary)
        # Wait briefly for refined_plane (normally converges in ~10 frames) unless already converged
        # or floorless fallback window elapsed.
        ready_for_env = (
            ground_refiner is None
            or ground_refiner.stage == STAGE_REFINED_PLANE
            or ground_refiner.offset_m is not None
            or step_res.get("frame_index", 0) >= env_wait_frames
        )
        if ready_for_env and not env_mapper.is_frozen:
            fidx = step_res.get("frame_index", 0)
            # Full-rate absorption while building; lightweight ~0.4 Hz maintenance once converged
            if not env_mapper.is_converged or (fidx % 25 == 0):
                static_vox = tracker.extract_static_voxels(voxel_size_m=env_mapper.voxel_size_m)
                env_mapper.ingest_voxels(static_vox, plane_summary=plane_summary)
        env_summary = env_mapper.status_summary()

    env_ms = round((time.perf_counter() - env_t0) * 1000.0, 3)
    total_ms = round(float(decode_ms) + float(tracker_ms) + float(env_ms), 3)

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
        "latency_ms": total_ms,
        "tracks": step_res.get("tracks", []),
        "plane": plane_summary,
        "env_map": env_summary,
        "confirmed_enabled": False,
        "semantic_truth": "UNKNOWN",
    }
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
):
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
            hub.record_error(exc)
            hub.reset_input("closed", "Foxglove 连接中断，正在重连: {}".format(exc))
            hub.request_background_reset()
            stop_event.wait(1.0)


def _foxglove_worker_loop(slot, grid, tracker, ground_refiner, env_mapper, hub, stop_event):
    previous_seq = None
    prev_stamp_s = None
    processed = 0
    seq_gaps = 0
    while not stop_event.is_set():
        item = slot.take(timeout=0.25)
        if item is None:
            continue
        if hub.consume_background_reset():
            tracker.reset()
            previous_seq = None
            prev_stamp_s = None
        if hub.consume_env_rebuild() and ground_refiner is not None:
            ground_refiner.reset()
            n = ground_refiner.normal
            tracker.set_world_plane(float(n[0]), float(n[1]), float(n[2]), ground_refiner.effective_offset_m)
        recv_wall_ms, recv_mono_ms, payload = item
        try:
            frame, seq, stamp_s, seq_gap, decode_stats = process_cloud_payload(
                payload,
                grid,
                tracker,
                prev_stamp_s=prev_stamp_s,
                previous_seq=previous_seq,
                recv_wall_ms=recv_wall_ms,
                recv_mono_ms=recv_mono_ms,
                ground_refiner=ground_refiner,
                env_mapper=env_mapper,
            )
            previous_seq = seq
            prev_stamp_s = stamp_s
            processed += 1
            if seq_gap:
                seq_gaps += 1
            hub.record_timings(
                total_ms=frame["latency_ms"],
                tracker_ms=frame["tracker_ms"],
                env_ms=frame["env_ms"],
            )
            hub.update_metrics(
                received=slot.received,
                processed=processed,
                overwritten=slot.overwritten,
                seq_gaps=seq_gaps,
                last_decode_ms=frame["materialize_ms"],
                last_tracker_ms=frame["tracker_ms"],
                last_env_ms=frame["env_ms"],
                last_total_ms=frame["latency_ms"],
                last_valid_cells=decode_stats["valid_cells"],
                last_frame_mono_s=time.monotonic(),
            )
            hub.publish(frame)
        except Exception as exc:
            hub.record_error(exc)
            print("Human S3 worker error: {}".format(exc), flush=True)


def _session_replay_loop(
    session_dir,
    grid,
    tracker,
    ground_refiner,
    env_mapper,
    hub,
    fps,
    loop,
    stop_event,
):
    """Read-only replay of a recorded IFW192S session (meta.json + points.bin)."""
    meta_path = session_dir / "meta.json"
    pts_path = session_dir / "points.bin"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    frames = meta["frames"]
    interval = 1.0 / max(float(fps), 0.5)
    hub.input_status("streaming", "离线会话回放: {} ({} 帧)".format(session_dir.name, len(frames)))
    processed = 0

    mm = np.memmap(str(pts_path), dtype=_SESSION_ROW_DTYPE, mode="r")
    try:
        while not stop_event.is_set():
            tracker.reset()
            if ground_refiner is not None:
                ground_refiner.reset()
                n = ground_refiner.normal
                tracker.set_world_plane(float(n[0]), float(n[1]), float(n[2]), ground_refiner.effective_offset_m)
            if env_mapper is not None and not env_mapper.status_summary()["frozen"]:
                env_mapper.rebuild()

            prev_t = None
            for idx, fr in enumerate(frames):
                if stop_event.is_set():
                    return
                if hub.consume_background_reset():
                    tracker.reset()
                if hub.consume_env_rebuild() and ground_refiner is not None:
                    ground_refiner.reset()
                    n = ground_refiner.normal
                    tracker.set_world_plane(float(n[0]), float(n[1]), float(n[2]), ground_refiner.effective_offset_m)

                t0 = time.perf_counter()
                off = int(fr["offset_points"])
                cnt = int(fr["count_points"])
                seq = int(fr.get("seq", idx))
                t_s = float(fr["stamp_sec"]) + float(fr["stamp_nanosec"]) * 1e-9
                dt_sec = 0.104 if prev_t is None or t_s <= prev_t else (t_s - prev_t)
                prev_t = t_s

                rows = mm[off : off + cnt]
                cells, decode_stats = grid.encode_xyz_ring(
                    np.ascontiguousarray(rows["x"], dtype="<f4"),
                    np.ascontiguousarray(rows["y"], dtype="<f4"),
                    np.ascontiguousarray(rows["z"], dtype="<f4"),
                    np.ascontiguousarray(rows["ring"], dtype="<u2"),
                )
                decode_ms = round((time.perf_counter() - t0) * 1000.0, 3)

                frame = step_perception_frame(
                    cells,
                    tracker,
                    seq=seq,
                    dt_sec=dt_sec,
                    decode_ms=decode_ms,
                    valid_cells_override=decode_stats["valid_cells"],
                    ground_refiner=ground_refiner,
                    env_mapper=env_mapper,
                    recv_wall_ms=round(time.time() * 1000.0, 3),
                    recv_mono_ms=round(time.monotonic() * 1000.0, 3),
                )
                processed += 1
                hub.record_timings(
                    total_ms=frame["latency_ms"],
                    tracker_ms=frame["tracker_ms"],
                    env_ms=frame["env_ms"],
                )
                hub.update_metrics(
                    received=processed,
                    processed=processed,
                    last_decode_ms=decode_ms,
                    last_tracker_ms=frame["tracker_ms"],
                    last_env_ms=frame["env_ms"],
                    last_total_ms=frame["latency_ms"],
                    last_valid_cells=decode_stats["valid_cells"],
                    last_frame_mono_s=time.monotonic(),
                )
                hub.publish(frame)
                rem = interval - (time.perf_counter() - t0)
                if rem > 0 and stop_event.wait(rem):
                    return

            if not loop:
                hub.input_status("closed", "离线会话回放结束")
                return
            hub.clear_history()
            hub.input_status("streaming", "离线会话循环回放: {}".format(session_dir.name))
    finally:
        del mm


def generate_synthetic_room_cells(frame_idx, pitch_deg=26.0, sensor_height_m=1.35):
    """Synthesize a realistic 3D room (floor + back/side walls + table) with 3 people (1 falls & recovers).

    Returns contiguous HUMAN_CELL_DTYPE array in sensor coordinates.
    """
    p = math.radians(float(pitch_deg))
    cp, sp = math.cos(p), math.sin(p)

    def w2s_arr(wx, wy, wz):
        # Sensor is at world (0, 0, sensor_height_m)
        dz = wz - sensor_height_m
        sx = cp * wx - sp * dz
        sy = wy
        sz = sp * wx + cp * dz
        return sx, sy, sz

    # Use a 192x256 buffer with nearest-return z-buffering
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

    # 5. Three real-shaped curved 3D people (starting after f18 so room plane converges cleanly)
    t = frame_idx % 180
    if t >= 15:
        u = t - 15
        # Person A (left lane, walking back and forth upright)
        p1_y = 1.15 - 0.55 * math.sin(u * 0.055)
        p1_x = 2.95 + 0.25 * math.cos(u * 0.04)
        # Person B (center lane, walks in, falls around u=35..41, stays down -> FALL_SUSPECTED, rises around u=82..90)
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
        # Person C (right-front lane, walking steadily upright)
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


def _demo_loop(tracker, ground_refiner, env_mapper, hub, fps, stop_event):
    interval = 1.0 / max(float(fps), 0.5)
    hub.input_status("streaming", "离线 3D 多人实景演示模式 (3人同框 + 环境建模 + 跌倒恢复)")
    seq = 0
    while not stop_event.is_set():
        if hub.consume_background_reset():
            tracker.reset()
        if hub.consume_env_rebuild() and ground_refiner is not None:
            ground_refiner.reset()
            n = ground_refiner.normal
            tracker.set_world_plane(float(n[0]), float(n[1]), float(n[2]), ground_refiner.effective_offset_m)
        t0 = time.perf_counter()
        cells = generate_synthetic_room_cells(seq)
        gen_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        frame = step_perception_frame(
            cells,
            tracker,
            seq=seq,
            dt_sec=0.100,
            decode_ms=gen_ms,
            valid_cells_override=len(cells),
            ground_refiner=ground_refiner,
            env_mapper=env_mapper,
            recv_wall_ms=round(time.time() * 1000.0, 3),
            recv_mono_ms=round(time.monotonic() * 1000.0, 3),
        )
        seq += 1
        hub.record_timings(total_ms=frame["latency_ms"], tracker_ms=frame["tracker_ms"], env_ms=frame["env_ms"])
        hub.update_metrics(
            received=seq,
            processed=seq,
            last_decode_ms=gen_ms,
            last_tracker_ms=frame["tracker_ms"],
            last_env_ms=frame["env_ms"],
            last_total_ms=frame["latency_ms"],
            last_valid_cells=len(cells),
            last_frame_mono_s=time.monotonic(),
        )
        hub.publish(frame)
        rem = interval - (time.perf_counter() - t0)
        if rem > 0 and stop_event.wait(rem):
            return


def _env_flag(name, default=True):
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input-mode",
        choices=("foxglove", "serial", "replay", "session", "demo"),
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

    if args.input_mode in ("foxglove", "session", "demo"):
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
        if args.input_mode == "foxglove":
            try:
                loaded = env_mapper.load()
                if loaded and loaded.get("plane"):
                    if ground_refiner.seed_saved_plane(loaded["plane"]):
                        n = ground_refiner.normal
                        tracker_ctx.set_world_plane(
                            float(n[0]), float(n[1]), float(n[2]), ground_refiner.effective_offset_m
                        )
                        env_mapper.bind_plane_sha(ground_refiner.sha256, ground_refiner.summary_dict())
                    print(
                        "Auto-loaded static env map from {} ({} voxels)".format(
                            loaded["path"], loaded["voxel_count"]
                        ),
                        flush=True,
                    )
            except Exception as exc:
                print("Env map auto-load skipped: {}".format(exc), flush=True)

        if args.input_mode == "foxglove":
            grid = IFW192SHumanGrid.from_csv(args.azimuth, args.elevation)
            grid.attach_native_lib(args.lib)
            imu_topic = None if args.disable_imu or not args.imu_topic else args.imu_topic
            hub = HumanS3ServiceHub(
                "实时 · RK3588 容器 C++17 3D空间多人体素",
                input_mode="foxglove",
                endpoint=args.foxglove_url,
                topic=args.topic,
                imu_topic=imu_topic,
                calibration_sha256=grid.sha256,
                ground_refiner=ground_refiner,
                env_mapper=env_mapper,
            )
            hub.set_device_info({
                "profile": "human_kinematic_v5_3d",
                "runtime": "rk3588-cpp17-3d",
                "input_mode": "foxglove",
                "transport": "Foxglove {} ({})".format(args.foxglove_url, args.topic),
                "workspace_bytes": tracker_ctx.workspace_bytes,
                "tracker_bytes": tracker_ctx.tracker_bytes,
                "mount_pitch_deg": args.mount_pitch_deg,
                "mount_roll_deg": args.mount_roll_deg,
                "planar_veto": not args.disable_planar_veto,
                "max_concurrent_tracks": 12,
                "env_voxel_m": args.env_voxel_m,
                "human_voxel_m": args.human_voxel_m,
            })
            t_worker = threading.Thread(
                target=_foxglove_worker_loop,
                args=(slot, grid, tracker_ctx, ground_refiner, env_mapper, hub, stop_event),
                daemon=True,
            )
            t_reader = threading.Thread(
                target=_foxglove_reader_loop,
                args=(args.foxglove_url, args.topic, imu_topic, slot, hub, ground_refiner, stop_event),
                kwargs={
                    "first_frame_timeout": args.first_frame_timeout,
                    "frame_timeout": args.frame_timeout,
                },
                daemon=True,
            )
            threads.extend([t_worker, t_reader])
        elif args.input_mode == "session":
            if args.session is None:
                raise ValueError("--session path is required in session mode")
            grid = IFW192SHumanGrid.from_csv(args.azimuth, args.elevation)
            grid.attach_native_lib(args.lib)
            hub = HumanS3ServiceHub(
                "离线会话 · {}".format(args.session.name),
                input_mode="session",
                endpoint=str(args.session),
                calibration_sha256=grid.sha256,
                ground_refiner=ground_refiner,
                env_mapper=env_mapper,
            )
            hub.set_device_info({
                "profile": "human_kinematic_v5_3d",
                "runtime": "offline-session-cpp17-3d",
                "input_mode": "session",
                "transport": "只读会话 {}".format(args.session.name),
                "workspace_bytes": tracker_ctx.workspace_bytes,
                "tracker_bytes": tracker_ctx.tracker_bytes,
                "mount_pitch_deg": args.mount_pitch_deg,
                "mount_roll_deg": args.mount_roll_deg,
                "max_concurrent_tracks": 12,
                "env_voxel_m": args.env_voxel_m,
                "human_voxel_m": args.human_voxel_m,
            })
            t_sess = threading.Thread(
                target=_session_replay_loop,
                args=(
                    args.session,
                    grid,
                    tracker_ctx,
                    ground_refiner,
                    env_mapper,
                    hub,
                    args.replay_fps,
                    not args.no_loop,
                    stop_event,
                ),
                daemon=True,
            )
            threads.append(t_sess)
        else:
            hub = HumanS3ServiceHub(
                "离线演示 · 3人同框 + 房间建模 + 跌倒恢复",
                input_mode="demo",
                endpoint="synthetic://3person_room",
                ground_refiner=ground_refiner,
                env_mapper=env_mapper,
            )
            hub.set_device_info({
                "profile": "human_kinematic_v5_3d",
                "runtime": "synthetic-demo-cpp17-3d",
                "input_mode": "demo",
                "transport": "离线 3D 多人合成演示",
                "workspace_bytes": tracker_ctx.workspace_bytes,
                "tracker_bytes": tracker_ctx.tracker_bytes,
                "mount_pitch_deg": args.mount_pitch_deg,
                "mount_roll_deg": args.mount_roll_deg,
                "max_concurrent_tracks": 12,
                "env_voxel_m": args.env_voxel_m,
                "human_voxel_m": args.human_voxel_m,
            })
            t_demo = threading.Thread(
                target=_demo_loop,
                args=(tracker_ctx, ground_refiner, env_mapper, hub, args.replay_fps, stop_event),
                daemon=True,
            )
            threads.append(t_demo)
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

    server = ThreadingHTTPServer((args.host, args.http_port), make_service_handler(hub))
    server.timeout = 0.5
    for th in threads:
        th.start()
    print(
        "RK3588 Human-S3 3D service listening on http://{}:{}/ (mode={})".format(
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
