"""ctypes wrapper for the compiled C++17 ESP32-S3 multi-person human tracker shared library.

Python 3.8+ and NumPy 1.17.4+ compatible. Supports >= 6 concurrent tracked humans,
real measured per-person 3D voxel extraction, and non-dynamic static voxel/point extraction
in a unified ground-leveled world coordinate frame.
"""
import base64
import ctypes
import os
from pathlib import Path
import shutil
from time import perf_counter

import numpy as np

from pointcloud_grid import HUMAN_CELL_DTYPE

_MAX_TRACKS = 16
_MAX_VOXELS_PER_TRACK = 512
_MAX_HUMAN_VOXELS_TOTAL = _MAX_TRACKS * _MAX_VOXELS_PER_TRACK
_MAX_STATIC_VOXELS_FRAME = 24576
_MAX_STATIC_POINTS_FRAME = 2000


class HumanTrackC(ctypes.Structure):
    _fields_ = [
        ("track_id", ctypes.c_uint32),
        ("locked_human", ctypes.c_uint8),
        ("measured_this_frame", ctypes.c_uint8),
        ("baseline_ready", ctypes.c_uint8),
        ("fall_state", ctypes.c_uint8),
        ("fall_reason", ctypes.c_uint8),
        ("pad", ctypes.c_uint8 * 3),
        ("point_count", ctypes.c_int32),
        ("box", ctypes.c_int32 * 4),
        ("xyz_m", ctypes.c_float * 3),
        ("range_m", ctypes.c_float),
        ("height_m", ctypes.c_float),
        ("h_p05", ctypes.c_float),
        ("h_p95", ctypes.c_float),
        ("horiz_m", ctypes.c_float),
        ("aspect", ctypes.c_float),
        ("drop_m", ctypes.c_float),
        ("vel_mps", ctypes.c_float),
        ("acc_mps2", ctypes.c_float),
        ("peak_down_vel", ctypes.c_float),
        ("peak_down_acc", ctypes.c_float),
        ("horiz_speed_mps", ctypes.c_float),
        ("low_sec", ctypes.c_float),
        ("still_sec", ctypes.c_float),
        ("world_xyz_m", ctypes.c_float * 3),
        ("world_bbox_min", ctypes.c_float * 3),
        ("world_bbox_max", ctypes.c_float * 3),
    ]


class HumanStepResultC(ctypes.Structure):
    _fields_ = [
        ("ok", ctypes.c_uint32),
        ("frame_index", ctypes.c_int32),
        ("valid_cells", ctypes.c_int32),
        ("fg_seed_cells", ctypes.c_int32),
        ("candidate_count", ctypes.c_int32),
        ("locked_count", ctypes.c_int32),
        ("tentative_count", ctypes.c_int32),
        ("fall_suspected_count", ctypes.c_int32),
        ("total_tracks", ctypes.c_uint32),
    ]


class HumanVoxelTrackHeaderC(ctypes.Structure):
    _fields_ = [
        ("track_id", ctypes.c_uint32),
        ("voxel_offset", ctypes.c_uint32),
        ("voxel_count", ctypes.c_uint32),
        ("raw_point_count", ctypes.c_uint32),
        ("world_center", ctypes.c_float * 3),
        ("world_min", ctypes.c_float * 3),
        ("world_max", ctypes.c_float * 3),
    ]


assert ctypes.sizeof(HumanTrackC) == 136
assert ctypes.sizeof(HumanStepResultC) == 36
assert ctypes.sizeof(HumanVoxelTrackHeaderC) == 52


class NativeHumanTracker:
    """Lifecycle-managed ctypes wrapper around libhuman_tracker.so / .dll."""

    def __init__(
        self,
        lib_path,
        *,
        mount_pitch_deg=26.0,
        mount_roll_deg=0.0,
        enable_planar_veto=True,
        enable_vertical_lock=True,
        human_voxel_size_m=0.05,
        max_voxels_per_track=400,
    ):
        self.lib_path = Path(lib_path)
        self._dll_dir_handle = None
        if os.name == "nt" and hasattr(os, "add_dll_directory"):
            gpp = shutil.which("g++")
            if gpp:
                self._dll_dir_handle = os.add_dll_directory(str(Path(gpp).resolve().parent))
        self._lib = ctypes.CDLL(str(self.lib_path))
        self._bind_symbols()
        self.human_voxel_size_m = float(human_voxel_size_m)
        self.max_voxels_per_track = int(min(max_voxels_per_track, _MAX_VOXELS_PER_TRACK))

        ws_bytes = ctypes.c_size_t(0)
        tr_bytes = ctypes.c_size_t(0)
        self._lib.human_tracker_info(ctypes.byref(ws_bytes), ctypes.byref(tr_bytes))
        self.workspace_bytes = int(ws_bytes.value)
        self.tracker_bytes = int(tr_bytes.value)

        self._handle = self._lib.human_tracker_create(
            ctypes.c_float(float(mount_pitch_deg)),
            ctypes.c_float(float(mount_roll_deg)),
            ctypes.c_int(1 if enable_planar_veto else 0),
            ctypes.c_int(1 if enable_vertical_lock else 0),
        )
        if not self._handle:
            raise RuntimeError("Failed to allocate NativeHumanTracker")

        # Pre-allocated output buffers (zero per-frame allocations)
        self._track_buf = (HumanTrackC * _MAX_TRACKS)()
        self._vox_headers = (HumanVoxelTrackHeaderC * _MAX_TRACKS)()
        self._human_vox_buf = np.empty((_MAX_HUMAN_VOXELS_TOTAL, 3), dtype="<i2")
        self._static_vox_buf = np.empty((_MAX_STATIC_VOXELS_FRAME, 3), dtype="<i2")
        self._static_pts_buf = np.empty((_MAX_STATIC_POINTS_FRAME, 3), dtype="<f4")

        self._state_names = {}
        self._reason_names = {}
        for code in range(8):
            s = self._lib.human_fall_state_name(code)
            if s:
                self._state_names[code] = s.decode("ascii")
            r = self._lib.human_fall_reason_name(code)
            if r:
                self._reason_names[code] = r.decode("ascii")

    def _bind_symbols(self):
        lib = self._lib
        lib.human_tracker_create.argtypes = [ctypes.c_float, ctypes.c_float, ctypes.c_int, ctypes.c_int]
        lib.human_tracker_create.restype = ctypes.c_void_p

        lib.human_tracker_destroy.argtypes = [ctypes.c_void_p]
        lib.human_tracker_destroy.restype = None

        lib.human_tracker_reset.argtypes = [ctypes.c_void_p]
        lib.human_tracker_reset.restype = None

        lib.human_tracker_set_gravity_up.argtypes = [ctypes.c_void_p, ctypes.c_float, ctypes.c_float, ctypes.c_float]
        lib.human_tracker_set_gravity_up.restype = None

        lib.human_tracker_set_world_plane.argtypes = [
            ctypes.c_void_p,
            ctypes.c_float,
            ctypes.c_float,
            ctypes.c_float,
            ctypes.c_float,
        ]
        lib.human_tracker_set_world_plane.restype = None

        lib.human_tracker_info.argtypes = [ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_size_t)]
        lib.human_tracker_info.restype = None

        lib.human_fall_state_name.argtypes = [ctypes.c_uint8]
        lib.human_fall_state_name.restype = ctypes.c_char_p

        lib.human_fall_reason_name.argtypes = [ctypes.c_uint8]
        lib.human_fall_reason_name.restype = ctypes.c_char_p

        lib.human_tracker_step.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_float,
            ctypes.POINTER(HumanStepResultC),
        ]
        lib.human_tracker_step.restype = ctypes.c_int

        lib.human_tracker_copy_tracks.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(HumanTrackC),
            ctypes.c_uint32,
        ]
        lib.human_tracker_copy_tracks.restype = ctypes.c_uint32

        lib.human_tracker_extract_human_voxels.argtypes = [
            ctypes.c_void_p,
            ctypes.c_float,
            ctypes.c_uint32,
            ctypes.POINTER(HumanVoxelTrackHeaderC),
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        lib.human_tracker_extract_human_voxels.restype = ctypes.c_uint32

        lib.human_tracker_extract_static_voxels.argtypes = [
            ctypes.c_void_p,
            ctypes.c_float,
            ctypes.c_float,
            ctypes.c_float,
            ctypes.c_float,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        lib.human_tracker_extract_static_voxels.restype = ctypes.c_uint32

        lib.human_tracker_extract_static_points.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
        ]
        lib.human_tracker_extract_static_points.restype = ctypes.c_uint32

    def close(self):
        if getattr(self, "_handle", None):
            self._lib.human_tracker_destroy(self._handle)
            self._handle = None
        if getattr(self, "_dll_dir_handle", None) is not None:
            self._dll_dir_handle.close()
            self._dll_dir_handle = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    def reset(self):
        if self._handle:
            self._lib.human_tracker_reset(self._handle)

    def set_gravity_up(self, gx, gy, gz):
        if self._handle:
            self._lib.human_tracker_set_gravity_up(
                self._handle,
                ctypes.c_float(float(gx)),
                ctypes.c_float(float(gy)),
                ctypes.c_float(float(gz)),
            )

    def set_world_plane(self, nx, ny, nz, offset_m):
        if self._handle:
            self._lib.human_tracker_set_world_plane(
                self._handle,
                ctypes.c_float(float(nx)),
                ctypes.c_float(float(ny)),
                ctypes.c_float(float(nz)),
                ctypes.c_float(float(offset_m)),
            )

    def extract_static_voxels(
        self,
        *,
        voxel_size_m=0.06,
        min_range_m=0.45,
        max_range_m=7.80,
        track_guard_margin_m=0.60,
    ):
        """Extract deduplicated int16 (N, 3) world voxel coords strictly from non-dynamic cells."""
        if not self._handle:
            return np.empty((0, 3), dtype="<i2")
        n = int(
            self._lib.human_tracker_extract_static_voxels(
                self._handle,
                ctypes.c_float(float(voxel_size_m)),
                ctypes.c_float(float(min_range_m)),
                ctypes.c_float(float(max_range_m)),
                ctypes.c_float(float(track_guard_margin_m)),
                ctypes.c_void_p(self._static_vox_buf.ctypes.data),
                ctypes.c_uint32(_MAX_STATIC_VOXELS_FRAME),
            )
        )
        return self._static_vox_buf[:n].copy()

    def extract_static_points(self, max_points=2000):
        """Extract strided sensor-frame float32 (N, 3) static points for SilentGroundRefiner."""
        if not self._handle:
            return np.empty((0, 3), dtype=np.float32)
        cap = int(min(max_points, _MAX_STATIC_POINTS_FRAME))
        n = int(
            self._lib.human_tracker_extract_static_points(
                self._handle,
                ctypes.c_uint32(cap),
                ctypes.c_void_p(self._static_pts_buf.ctypes.data),
            )
        )
        return self._static_pts_buf[:n].copy()

    def step(
        self,
        cell_records,
        dt_sec=0.104,
        *,
        include_unmeasured=False,
        extract_human_voxels=True,
        human_voxel_size_m=None,
    ):
        if not self._handle:
            raise RuntimeError("NativeHumanTracker is closed")
        arr = np.ascontiguousarray(cell_records, dtype=HUMAN_CELL_DTYPE)
        ptr = ctypes.c_void_p(arr.ctypes.data) if len(arr) > 0 else ctypes.c_void_p(0)
        res = HumanStepResultC()

        t0 = perf_counter()
        ok = self._lib.human_tracker_step(
            self._handle, ptr, ctypes.c_uint32(len(arr)), ctypes.c_float(float(dt_sec)), ctypes.byref(res)
        )
        if not ok or not res.ok:
            tracker_ms = round((perf_counter() - t0) * 1000.0, 3)
            return {"ok": False, "tracker_ms": tracker_ms, "tracks": [], "all_tracks": []}

        copied = 0
        if res.total_tracks > 0:
            copied = int(self._lib.human_tracker_copy_tracks(self._handle, self._track_buf, _MAX_TRACKS))

        vox_by_id = {}
        vox_size = self.human_voxel_size_m if human_voxel_size_m is None else float(human_voxel_size_m)
        total_human_voxels = 0
        if extract_human_voxels and res.locked_count > 0:
            vox_tr_cnt = ctypes.c_uint32(0)
            total_human_voxels = int(
                self._lib.human_tracker_extract_human_voxels(
                    self._handle,
                    ctypes.c_float(vox_size),
                    ctypes.c_uint32(self.max_voxels_per_track),
                    self._vox_headers,
                    ctypes.c_uint32(_MAX_TRACKS),
                    ctypes.c_void_p(self._human_vox_buf.ctypes.data),
                    ctypes.c_uint32(_MAX_HUMAN_VOXELS_TOTAL),
                    ctypes.byref(vox_tr_cnt),
                )
            )
            for idx in range(int(vox_tr_cnt.value)):
                hdr = self._vox_headers[idx]
                off = int(hdr.voxel_offset)
                cnt = int(hdr.voxel_count)
                ijk_slice = self._human_vox_buf[off : off + cnt]
                vox_by_id[int(hdr.track_id)] = {
                    "voxel_count": cnt,
                    "voxel_size_m": vox_size,
                    "voxels_ijk_b64": base64.b64encode(ijk_slice.tobytes()).decode("ascii") if cnt > 0 else "",
                    "world_center": [round(float(hdr.world_center[k]), 4) for k in range(3)],
                    "world_min": [round(float(hdr.world_min[k]), 4) for k in range(3)],
                    "world_max": [round(float(hdr.world_max[k]), 4) for k in range(3)],
                }

        tracker_ms = round((perf_counter() - t0) * 1000.0, 3)

        locked_tracks = []
        all_tracks = []
        for idx in range(copied):
            tr = self._track_buf[idx]
            tid = int(tr.track_id)
            vox_info = vox_by_id.get(tid)
            item = {
                "id": tid,
                "box": [int(tr.box[0]), int(tr.box[1]), int(tr.box[2]), int(tr.box[3])],
                "xyz_m": [round(float(tr.xyz_m[0]), 4), round(float(tr.xyz_m[1]), 4), round(float(tr.xyz_m[2]), 4)],
                "world_xyz_m": (
                    vox_info["world_center"]
                    if vox_info is not None
                    else [round(float(tr.world_xyz_m[k]), 4) for k in range(3)]
                ),
                "world_bbox_min": (
                    vox_info["world_min"]
                    if vox_info is not None
                    else [round(float(tr.world_bbox_min[k]), 4) for k in range(3)]
                ),
                "world_bbox_max": (
                    vox_info["world_max"]
                    if vox_info is not None
                    else [round(float(tr.world_bbox_max[k]), 4) for k in range(3)]
                ),
                "points": int(tr.point_count),
                "range_m": round(float(tr.range_m), 3),
                "height_m": round(float(tr.height_m), 3),
                "h_p05": round(float(tr.h_p05), 3),
                "h_p95": round(float(tr.h_p95), 3),
                "horiz_m": round(float(tr.horiz_m), 3),
                "aspect": round(float(tr.aspect), 3),
                "drop_m": round(float(tr.drop_m), 3),
                "vel_mps": round(float(tr.vel_mps), 3),
                "acc_mps2": round(float(tr.acc_mps2), 3),
                "peak_down_vel": round(float(tr.peak_down_vel), 3),
                "peak_down_acc": round(float(tr.peak_down_acc), 3),
                "horiz_speed_mps": round(float(tr.horiz_speed_mps), 3),
                "low_sec": round(float(tr.low_sec), 2),
                "still_sec": round(float(tr.still_sec), 2),
                "baseline_ready": bool(tr.baseline_ready),
                "fall_state": self._state_names.get(int(tr.fall_state), "UNKNOWN"),
                "fall_reason": self._reason_names.get(int(tr.fall_reason), "NONE"),
                "voxel_size_m": vox_info["voxel_size_m"] if vox_info is not None else vox_size,
                "voxel_count": vox_info["voxel_count"] if vox_info is not None else 0,
                "voxels_ijk_b64": vox_info["voxels_ijk_b64"] if vox_info is not None else "",
                # Reserved optional hooks for future NPU semantic / 3D skeleton models
                "semantic_label": None,
                "skeleton_3d": None,
            }
            if tr.locked_human and tr.measured_this_frame:
                locked_tracks.append(item)
            if include_unmeasured:
                full_item = dict(item)
                full_item["locked"] = bool(tr.locked_human)
                full_item["measured"] = bool(tr.measured_this_frame)
                all_tracks.append(full_item)

        out = {
            "ok": True,
            "state": "active",
            "warmup": 0,
            "frame_index": int(res.frame_index),
            "valid_cells": int(res.valid_cells),
            "fg_seeds": int(res.fg_seed_cells),
            "candidates": int(res.candidate_count),
            "locked": int(res.locked_count),
            "tentative": int(res.tentative_count),
            "fall_suspected": int(res.fall_suspected_count),
            "human_voxels_total": total_human_voxels,
            "tracker_ms": tracker_ms,
            "tracks": locked_tracks,
        }
        if include_unmeasured:
            out["all_tracks"] = all_tracks
        return out
