"""Unit & integration tests for RK3588 3D env-modeling + multi-person human container service."""
import base64
from http.server import ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import numpy as np

HERE = Path(__file__).resolve().parent
S3_DIR = HERE.parent
REPO_ROOT = S3_DIR.parent.parent
for p in (str(HERE), str(S3_DIR / "web")):
    if p not in sys.path:
        sys.path.insert(0, p)

from human_s3_service import (  # noqa: E402
    HumanS3ServiceHub,
    build_parser,
    generate_synthetic_room_cells,
    make_service_handler,
    process_cloud_payload,
    step_perception_frame,
)
from native_human_tracker import NativeHumanTracker  # noqa: E402
from pointcloud_grid import HUMAN_CELL_DTYPE, IFW192SHumanGrid  # noqa: E402
from static_env_mapper import (  # noqa: E402
    CLASS_FLOOR,
    CLASS_FURNITURE,
    CLASS_WALL,
    StaticEnvVoxelMapper,
)
from world_leveling import (  # noqa: E402
    STAGE_REFINED_PLANE,
    SilentGroundRefiner,
    parse_ros1_imu,
)

AZ_CSV = REPO_ROOT / "src" / "inno_lidar_ros" / "config" / "ifw192s" / "ifw192s_azimuth_192x256.csv"
EL_CSV = REPO_ROOT / "src" / "inno_lidar_ros" / "config" / "ifw192s" / "ifw192s_elevation_192x256.csv"


def _pack_ros1_string(text):
    raw = text.encode("utf-8")
    return struct.pack("<I", len(raw)) + raw


def _pack_pointcloud2(seq, secs, nsecs, x, y, z, ring, frame_id="innolidar"):
    n = len(x)
    rec = np.empty(
        n,
        dtype=np.dtype([("x", "<f4"), ("y", "<f4"), ("z", "<f4"), ("ring", "<u2"), ("pad", "<u2")]),
    )
    rec["x"] = x
    rec["y"] = y
    rec["z"] = z
    rec["ring"] = ring
    rec["pad"] = 0
    raw_pts = rec.tobytes()
    fields = (
        ("x", 0, 7, 1),
        ("y", 4, 7, 1),
        ("z", 8, 7, 1),
        ("ring", 12, 4, 1),
    )
    parts = [
        struct.pack("<III", seq, secs, nsecs),
        _pack_ros1_string(frame_id),
        struct.pack("<III", 1, n, len(fields)),
    ]
    for name, off, dt, cnt in fields:
        parts.append(_pack_ros1_string(name))
        parts.append(struct.pack("<IBI", off, dt, cnt))
    parts.append(struct.pack("<?III", False, 16, 16 * n, len(raw_pts)))
    parts.append(raw_pts)
    parts.append(struct.pack("<?", True))
    return b"".join(parts)


def _pack_ros1_imu(seq, secs, nsecs, ax, ay, az, gx=0.0, gy=0.0, gz=0.0, frame_id="inno_imu"):
    fid = frame_id.encode("utf-8")
    return b"".join([
        struct.pack("<IIII", seq, secs, nsecs, len(fid)),
        fid,
        struct.pack("<4d", 0.0, 0.0, 0.0, 1.0),
        struct.pack("<9d", *([0.0] * 9)),
        struct.pack("<3d", gx, gy, gz),
        struct.pack("<9d", *([0.0] * 9)),
        struct.pack("<3d", ax, ay, az),
        struct.pack("<9d", *([0.0] * 9)),
    ])


class TestRK3588HumanS3Container(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = None
        cls._dll_dir_handle = None
        if os.name == "nt":
            gpp = shutil.which("g++")
            if gpp and hasattr(os, "add_dll_directory"):
                cls._dll_dir_handle = os.add_dll_directory(str(Path(gpp).resolve().parent))
            build_dir = S3_DIR / "build"
            build_dir.mkdir(parents=True, exist_ok=True)
            cls.lib_path = build_dir / "libhuman_tracker.dll"
        else:
            cls._tmpdir = tempfile.TemporaryDirectory()
            cls.lib_path = Path(cls._tmpdir.name) / "libhuman_tracker.so"
        cmd = [
            "g++",
            "-O3",
            "-std=c++17",
            "-shared",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-I",
            str(S3_DIR),
            str(HERE / "human_core_c_api.cpp"),
            str(S3_DIR / "human_tracker.cpp"),
            "-o",
            str(cls.lib_path),
        ]
        if os.name == "nt":
            cmd.extend(["-static-libgcc", "-static-libstdc++", "-Wl,-Bstatic", "-lwinpthread", "-Wl,-Bdynamic"])
        else:
            cmd.insert(4, "-fPIC")
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode != 0:
            raise RuntimeError("g++ build failed:\n" + res.stderr)
        cls.grid = IFW192SHumanGrid.from_csv(AZ_CSV, EL_CSV)

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "_dll_dir_handle", None) is not None:
            cls._dll_dir_handle.close()
        if cls._tmpdir is not None:
            cls._tmpdir.cleanup()

    def test_native_tracker_lifecycle_and_workspace_contract(self):
        with NativeHumanTracker(self.lib_path, mount_pitch_deg=26.0, mount_roll_deg=0.0) as tr:
            self.assertEqual(tr.workspace_bytes, 1_032_192)
            self.assertGreater(tr.tracker_bytes, 5000)
            empty = np.empty(0, dtype=HUMAN_CELL_DTYPE)
            r0 = tr.step(empty, dt_sec=0.104)
            self.assertTrue(r0["ok"])
            self.assertEqual(r0["state"], "active")
            self.assertEqual(r0["locked"], 0)
            self.assertEqual(r0["tracks"], [])
            tr.set_world_plane(-0.438, 0.0, 0.899, 1.35)
            tr.reset()
            r1 = tr.step(empty, dt_sec=0.104)
            self.assertEqual(r1["frame_index"], 0)

    def test_pointcloud2_roundtrip_and_process_cloud_payload(self):
        az_rad = np.radians(self.grid._az_flat)
        el_rad = np.radians(self.grid._el_flat)
        cells = np.arange(20 * 256 + 100, 20 * 256 + 140, dtype=np.int64)
        rng = np.full(len(cells), 3.0, dtype=np.float32)
        x = (rng * np.cos(el_rad[cells]) * np.cos(az_rad[cells])).astype(np.float32)
        y = (rng * np.cos(el_rad[cells]) * np.sin(az_rad[cells])).astype(np.float32)
        z = (rng * np.sin(el_rad[cells])).astype(np.float32)
        rings = (cells // 256).astype(np.uint16)
        raw = _pack_pointcloud2(101, 1700000000, 100000000, x, y, z, rings)

        # Verify bit-exact parity between Python and C++17 native grid encoder
        py_cells, py_stats = self.grid.encode_xyz_ring(x, y, z, rings)
        native_grid = IFW192SHumanGrid.from_csv(AZ_CSV, EL_CSV)
        native_grid.attach_native_lib(self.lib_path)
        try:
            cpp_cells, cpp_stats = native_grid.encode_xyz_ring(x, y, z, rings)
            self.assertEqual(cpp_stats, py_stats)
            self.assertEqual(len(cpp_cells), len(py_cells))
            np.testing.assert_array_equal(np.sort(cpp_cells["cell"]), np.sort(py_cells["cell"]))
        finally:
            native_grid.close()

        with NativeHumanTracker(self.lib_path, mount_pitch_deg=26.0) as tr:
            frame, seq, stamp_s, seq_gap, stats = process_cloud_payload(
                raw, self.grid, tr, prev_stamp_s=None, previous_seq=None, recv_wall_ms=1000.0, recv_mono_ms=10.0
            )
            self.assertEqual(seq, 101)
            self.assertFalse(seq_gap)
            self.assertEqual(stats["valid_cells"], len(cells))
            self.assertEqual(frame["state"], "active")
            self.assertEqual(frame["locked"], 0)
            self.assertAlmostEqual(stamp_s, 1700000000.1, places=4)

    def test_ros1_imu_parser_and_gravity_commit(self):
        raw_imu = _pack_ros1_imu(5, 1700000001, 250000000, -4.13, 0.01, 9.08, 0.01, -0.02, 0.01)
        parsed = parse_ros1_imu(raw_imu)
        self.assertEqual(parsed["seq"], 5)
        self.assertEqual(parsed["frame_id"], "inno_imu")
        self.assertAlmostEqual(parsed["ax"], -4.13, places=4)
        self.assertAlmostEqual(parsed["az"], 9.08, places=4)

        refiner = SilentGroundRefiner(mount_pitch_deg=26.0, mount_roll_deg=0.0)
        for _ in range(12):
            self.assertTrue(
                refiner.gravity.feed_imu(
                    parsed["ax"], parsed["ay"], parsed["az"],
                    parsed["gx"], parsed["gy"], parsed["gz"],
                    stamp_s=parsed["stamp_s"],
                )
            )
        snap = refiner.gravity.snapshot()
        self.assertEqual(snap["source"], "imu_static_gravity")
        self.assertEqual(snap["imu_samples"], 12)
        self.assertFalse(snap["imu_extrinsics_verified"])

    def test_static_env_modeling_anti_ghost_and_human_voxels_zero_residue(self):
        # Run synthetic 3-person room (floor + walls + desk + walking people).
        # Verify:
        # 1) SilentGroundRefiner converges to refined_plane (offset ~1.35 m)
        # 2) StaticEnvVoxelMapper labels floor, wall, and furniture
        # 3) Walking person corridor above floor has ZERO ghost voxels baked in
        # 4) Locked humans export real 3D human voxels (~100-400 each), and empty frame exports 0 voxels
        with tempfile.TemporaryDirectory() as tmpdir:
            save_dir = Path(tmpdir) / "env_maps"
            refiner = SilentGroundRefiner(mount_pitch_deg=26.0, mount_roll_deg=0.0)
            mapper = StaticEnvVoxelMapper(voxel_size_m=0.06, save_dir=save_dir)
            with NativeHumanTracker(self.lib_path, mount_pitch_deg=26.0, human_voxel_size_m=0.045) as tr:
                last_frame = None
                max_locked = 0
                for fidx in range(70):
                    cells = generate_synthetic_room_cells(fidx, pitch_deg=26.0, sensor_height_m=1.35)
                    last_frame = step_perception_frame(
                        cells,
                        tr,
                        seq=fidx,
                        dt_sec=0.100,
                        ground_refiner=refiner,
                        env_mapper=mapper,
                    )
                    max_locked = max(max_locked, last_frame["locked"])

                self.assertEqual(refiner.stage, STAGE_REFINED_PLANE)
                self.assertAlmostEqual(refiner.offset_m, 1.35, delta=0.04)
                self.assertGreaterEqual(max_locked, 3)

                # Verify real human voxels are exported per locked track
                self.assertGreaterEqual(len(last_frame["tracks"]), 3)
                for track in last_frame["tracks"]:
                    self.assertGreaterEqual(track["voxel_count"], 40)
                    self.assertLessEqual(track["voxel_count"], 400)
                    raw_v = base64.b64decode(track["voxels_ijk_b64"])
                    self.assertEqual(len(raw_v), track["voxel_count"] * 6)
                    self.assertIsNone(track["semantic_label"])
                    self.assertIsNone(track["skeleton_3d"])

                # Verify static env layering (floor, wall, furniture all present)
                payload_em = mapper.get_map_payload(plane_summary=refiner.summary_dict())
                summary = payload_em["stats"]
                self.assertGreater(summary["counts"]["floor"], 200)
                self.assertGreater(summary["counts"]["wall"], 200)
                self.assertGreater(summary["counts"]["furniture"], 30)

                # Anti-ghost check: person walking corridor x in [2.2, 3.5], y in [-0.7, 1.6], z in [0.24, 1.8]
                # must contain ZERO static environment voxels!
                centers, _ = mapper.get_promoted_world_centers()
                in_corridor = (
                    (centers[:, 0] >= 2.2) & (centers[:, 0] <= 3.5)
                    & (centers[:, 1] >= -0.7) & (centers[:, 1] <= 1.6)
                    & (centers[:, 2] >= 0.24) & (centers[:, 2] <= 1.80)
                )
                self.assertEqual(int(in_corridor.sum()), 0, "walking people must leave 0 ghost voxels in static env")

                # Verify save + fresh load persistence roundtrip
                saved = mapper.save(plane_summary=refiner.summary_dict())
                self.assertTrue(saved["ok"])
                self.assertGreater(saved["bytes"], 200)
                mapper2 = StaticEnvVoxelMapper(voxel_size_m=0.06, save_dir=save_dir)
                loaded = mapper2.load()
                self.assertIsNotNone(loaded)
                self.assertEqual(loaded["voxel_count"], summary["counts"]["total"])

                # Verify empty frame immediately exports 0 human voxels (no cross-frame residue)
                empty_frame = step_perception_frame(
                    np.empty(0, dtype=HUMAN_CELL_DTYPE),
                    tr,
                    seq=999,
                    dt_sec=0.100,
                    ground_refiner=refiner,
                    env_mapper=mapper,
                )
                self.assertEqual(empty_frame["locked"], 0)
                self.assertEqual(empty_frame["human_voxels_total"], 0)
                self.assertEqual(empty_frame["tracks"], [])

    def test_http_healthz_env_map_lifecycle_and_offline_vendor_assets(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            refiner = SilentGroundRefiner(mount_pitch_deg=26.0)
            mapper = StaticEnvVoxelMapper(voxel_size_m=0.06, save_dir=Path(tmpdir) / "maps", min_hits=2)
            # Ingest 3 frames of synthetic floor + wall voxels
            ijk = np.array(
                [[20 + x, y, 0] for x in range(10) for y in range(-5, 5)]
                + [[60, y, z] for y in range(-4, 5) for z in range(1, 32)],
                dtype="<i2",
            )
            for _ in range(4):
                mapper.ingest_voxels(ijk)

            hub = HumanS3ServiceHub(
                "实时 · 测试",
                input_mode="foxglove",
                endpoint="ws://127.0.0.1:8765",
                topic="/innolidar_points",
                imu_topic="/inno_imu",
                calibration_sha256="deadbeef",
                ground_refiner=refiner,
                env_mapper=mapper,
            )
            hub.set_device_info({"profile": "human_kinematic_v5_3d", "workspace_bytes": 1032192, "tracker_bytes": 8000})
            hub.input_status("streaming", "ok")
            hub.publish({
                "seq": 7,
                "state": "active",
                "warmup": 0,
                "locked": 0,
                "candidates": 0,
                "tentative": 0,
                "valid_cells": 1200,
                "fg_seeds": 10,
                "fall_suspected": 0,
                "materialize_ms": 5.0,
                "tracker_ms": 0.9,
                "env_ms": 0.5,
                "latency_ms": 6.4,
                "tracks": [],
                "plane": refiner.summary_dict(),
                "env_map": mapper.status_summary(),
            })

            server = ThreadingHTTPServer(("127.0.0.1", 0), make_service_handler(hub))
            port = server.server_address[1]
            th = threading.Thread(target=server.serve_forever, daemon=True)
            th.start()
            try:
                with urlopen("http://127.0.0.1:{}/healthz".format(port), timeout=2) as resp:
                    h = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(h["ok"])
                self.assertEqual(h["input_mode"], "foxglove")
                self.assertEqual(h["max_concurrent_tracks"], 12)
                self.assertFalse(h["confirmed_enabled"])
                self.assertEqual(h["semantic_truth"], "UNKNOWN")
                self.assertGreater(h["env_map"]["counts"]["total"], 100)

                # GET /api/env_map full + conditional since_version
                with urlopen("http://127.0.0.1:{}/api/env_map".format(port), timeout=2) as resp:
                    em = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(em["ok"])
                self.assertFalse(em["unchanged"])
                self.assertGreater(em["stats"]["counts"]["floor"], 0)
                self.assertGreater(em["stats"]["counts"]["wall"], 0)
                ver = em["map_version"]

                with urlopen("http://127.0.0.1:{}/api/env_map?since_version={}".format(port, ver), timeout=2) as resp:
                    em_same = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(em_same["unchanged"])
                self.assertNotIn("ijk_b64", em_same)

                # POST /api/env_map/freeze
                req_f = Request(
                    "http://127.0.0.1:{}/api/env_map/freeze".format(port),
                    data=b'{"frozen":true}',
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req_f, timeout=2) as resp:
                    fr = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(fr["ok"])
                self.assertTrue(fr["frozen"])

                # POST /api/env_map/save
                req_s = Request("http://127.0.0.1:{}/api/env_map/save".format(port), data=b"", method="POST")
                with urlopen(req_s, timeout=2) as resp:
                    sv = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(sv["ok"])
                self.assertTrue(Path(sv["path"]).is_file())

                # POST /api/env_map/rebuild
                req_r = Request("http://127.0.0.1:{}/api/env_map/rebuild".format(port), data=b"", method="POST")
                with urlopen(req_r, timeout=2) as resp:
                    rb = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(rb["ok"])
                self.assertGreater(rb["map_version"], ver)

                # Offline Three.js & OrbitControls & 3D frontend served locally (zero CDN)
                for asset in ("three.min.js", "OrbitControls.js", "human_s3_3d.js"):
                    with urlopen("http://127.0.0.1:{}/vendor/{}".format(port, asset), timeout=2) as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertGreater(len(resp.read()), 1000)

                # Path traversal must be rejected
                with self.assertRaises(HTTPError) as ctx:
                    urlopen("http://127.0.0.1:{}/vendor/..%2fhuman_s3_web.py".format(port), timeout=2)
                self.assertEqual(ctx.exception.code, 404)
            finally:
                server.shutdown()
                server.server_close()
                th.join(timeout=2)

    def test_dual_mode_parser_defaults_and_serial_switch(self):
        args_fg = build_parser().parse_args([])
        self.assertEqual(args_fg.input_mode, "foxglove")
        self.assertEqual(args_fg.http_port, 8896)
        self.assertAlmostEqual(args_fg.env_voxel_m, 0.06, places=4)

        args_ser = build_parser().parse_args(["--input-mode", "serial", "--port", "/dev/ttyACM4"])
        self.assertEqual(args_ser.input_mode, "serial")
        self.assertEqual(str(args_ser.port), str(Path("/dev/ttyACM4")))


if __name__ == "__main__":
    unittest.main()
