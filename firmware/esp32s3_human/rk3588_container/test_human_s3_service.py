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
    ShowcaseController,
    build_parser,
    generate_synthetic_crowd6_cells,
    generate_synthetic_room_cells,
    make_service_handler,
    process_cloud_payload,
    step_perception_frame,
)
from hr09_shadow_adapter import HR09ShadowSidecar  # noqa: E402
from hr10_shadow_adapter import HR10ShadowSidecar, find_default_hr10_models_dir  # noqa: E402
from native_human_tracker import NativeHumanTracker  # noqa: E402
from pointcloud_grid import HUMAN_CELL_DTYPE, IFW192SHumanGrid  # noqa: E402
from preview_2d import RangePreview2DEncoder  # noqa: E402
from session_catalog import SessionCameraCache, discover_sessions  # noqa: E402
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

        # Verify bit-exact parity between Python and C++17 native grid encoder (including .5 mm tie rounding)
        rng_tie = np.full(len(cells), 3.0005, dtype=np.float32)
        xt = (rng_tie * np.cos(el_rad[cells]) * np.cos(az_rad[cells])).astype(np.float32)
        yt = (rng_tie * np.cos(el_rad[cells]) * np.sin(az_rad[cells])).astype(np.float32)
        zt = (rng_tie * np.sin(el_rad[cells])).astype(np.float32)
        py_cells, py_stats = self.grid.encode_xyz_ring(xt, yt, zt, rings)
        native_grid = IFW192SHumanGrid.from_csv(AZ_CSV, EL_CSV)
        native_grid.attach_native_lib(self.lib_path)
        try:
            cpp_cells, cpp_stats = native_grid.encode_xyz_ring(xt, yt, zt, rings)
            self.assertEqual(cpp_stats, py_stats)
            self.assertEqual(len(cpp_cells), len(py_cells))
            py_ord = np.argsort(py_cells["cell"])
            cpp_ord = np.argsort(cpp_cells["cell"])
            np.testing.assert_array_equal(cpp_cells["cell"][cpp_ord], py_cells["cell"][py_ord])
            np.testing.assert_array_equal(cpp_cells["range_mm"][cpp_ord], py_cells["range_mm"][py_ord])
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

                # Offline Three.js & OrbitControls & modular 3D frontend served locally (zero CDN)
                for asset in (
                    "three.min.js",
                    "OrbitControls.js",
                    "human_s3_ui.css",
                    "human_s3_lib.js",
                    "human_s3_scene.js",
                    "human_s3_charts.js",
                    "human_s3_3d.js",
                ):
                    with urlopen("http://127.0.0.1:{}/vendor/{}".format(port, asset), timeout=2) as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertGreater(len(resp.read()), 1000)

                # GET /api/architecture live 7-node DAG descriptor & strict contracts
                with urlopen("http://127.0.0.1:{}/api/architecture".format(port), timeout=2) as resp:
                    arch = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(arch["ok"])
                self.assertEqual(arch["frame_budget_ms"], 100.0)
                node_ids = [n["id"] for n in arch["nodes"]]
                for req_id in ("ingest_grid", "cpp17_tracker", "ground_env", "preview_2d", "hr09_shadow", "hr10_shadow", "rgb_reference"):
                    self.assertIn(req_id, node_ids)
                self.assertFalse(arch["contracts"]["confirmed_enabled"])
                self.assertEqual(arch["contracts"]["semantic_truth"], "UNKNOWN")
                self.assertFalse(arch["contracts"]["camera_enters_algorithm"])

                # POST /api/semantic/source valid & invalid
                req_sem = Request(
                    "http://127.0.0.1:{}/api/semantic/source".format(port),
                    data=b'{"source":"hr10"}',
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req_sem, timeout=2) as resp:
                    sem_res = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(sem_res["ok"])
                self.assertEqual(sem_res["source"], "hr10")
                with self.assertRaises(HTTPError) as bad_sem:
                    urlopen(Request(
                        "http://127.0.0.1:{}/api/semantic/source".format(port),
                        data=b'{"source":"bogus"}',
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    ), timeout=2)
                self.assertEqual(bad_sem.exception.code, 400)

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

    def test_online_rebuild_waits_for_refined_plane_without_offset0_pollution(self):
        """After >20 frames, POST /api/env_map/rebuild must wait for post-reset refined_plane, not tracker.frame_index."""
        refiner = SilentGroundRefiner(mount_pitch_deg=26.0, mount_roll_deg=0.0)
        mapper = StaticEnvVoxelMapper(voxel_size_m=0.06)
        hub = HumanS3ServiceHub(
            "rebuild_test",
            input_mode="demo",
            endpoint="demo",
            ground_refiner=refiner,
            env_mapper=mapper,
        )
        with NativeHumanTracker(self.lib_path, mount_pitch_deg=26.0) as tr:
            for fidx in range(45):
                cells = generate_synthetic_room_cells(fidx, pitch_deg=26.0, sensor_height_m=1.35)
                step_perception_frame(cells, tr, seq=fidx, dt_sec=0.100, ground_refiner=refiner, env_mapper=mapper)
            self.assertEqual(refiner.stage, STAGE_REFINED_PLANE)
            self.assertGreater(mapper.status_summary()["counts"]["total"], 200)

            # Trigger online rebuild while tracker.frame_index == 45 (>= env_wait_frames=20)
            hub.request_env_rebuild()
            self.assertTrue(hub.consume_env_rebuild())
            refiner.reset()
            n = refiner.normal
            tr.set_world_plane(float(n[0]), float(n[1]), float(n[2]), refiner.effective_offset_m)
            self.assertEqual(refiner.frames_seen, 0)
            self.assertIsNone(refiner.offset_m)

            # Next 4 frames are still pre-convergence (gravity_only, offset=0.0):
            # env_mapper MUST NOT ingest shifted offset=0 voxels!
            for fidx in range(45, 49):
                cells = generate_synthetic_room_cells(fidx, pitch_deg=26.0, sensor_height_m=1.35)
                step_perception_frame(cells, tr, seq=fidx, dt_sec=0.100, ground_refiner=refiner, env_mapper=mapper)
            st_pre = mapper.status_summary()
            self.assertEqual(st_pre["frames_ingested"], 0)
            self.assertEqual(st_pre["counts"]["total"], 0)
            self.assertEqual(st_pre["promoted_total"], 0)

            # Continue until refined_plane re-converges and map rebuilds cleanly
            for fidx in range(49, 95):
                cells = generate_synthetic_room_cells(fidx, pitch_deg=26.0, sensor_height_m=1.35)
                step_perception_frame(cells, tr, seq=fidx, dt_sec=0.100, ground_refiner=refiner, env_mapper=mapper)
            self.assertEqual(refiner.stage, STAGE_REFINED_PLANE)
            self.assertAlmostEqual(refiner.offset_m, 1.35, delta=0.04)
            st_post = mapper.status_summary()
            c = st_post["counts"]
            self.assertGreater(c["total"], 200)
            self.assertEqual(c["floor"] + c["wall"] + c["furniture"], c["total"])

    def test_status_summary_counts_invariant_and_duplicate_frame_dedup(self):
        """Duplicate keys in one frame must not double-count hits, and floor+wall+furniture must always equal total."""
        mapper = StaticEnvVoxelMapper(voxel_size_m=0.06, min_hits=2, min_occupancy=0.60)
        floor_v = np.array([[20 + x, y, 0] for x in range(8) for y in range(-4, 4)], dtype="<i2")
        # Duplicate the entire array in frame 1 -> must NOT promote on frame 1!
        dup_frame = np.vstack([floor_v, floor_v])
        res1 = mapper.ingest_voxels(dup_frame)
        self.assertEqual(res1["promoted_now"], 0)
        st1 = mapper.status_summary()
        self.assertEqual(st1["counts"]["total"], 0)
        self.assertEqual(
            st1["counts"]["floor"] + st1["counts"]["wall"] + st1["counts"]["furniture"],
            st1["counts"]["total"],
        )

        # Frame 2 promotes all 64 floor voxels (>= 50 -> map_version bumps to 1)
        res2 = mapper.ingest_voxels(floor_v)
        self.assertEqual(res2["promoted_now"], len(floor_v))
        st2 = mapper.status_summary()
        self.assertEqual(st2["counts"]["total"], len(floor_v))
        self.assertEqual(
            st2["counts"]["floor"] + st2["counts"]["wall"] + st2["counts"]["furniture"],
            st2["counts"]["total"],
        )

        # Add 10 new wall voxels while map_version == 1 -> early-bootstrap bumps v1->v2 immediately
        wall_v = np.array([[50, 0, z] for z in range(1, 11)], dtype="<i2")
        mapper.ingest_voxels(wall_v)
        mapper.ingest_voxels(wall_v)
        st3 = mapper.status_summary()
        c3 = st3["counts"]
        self.assertEqual(st3["map_version"], 2)
        self.assertEqual(c3["total"], len(floor_v) + len(wall_v))
        self.assertEqual(c3["floor"] + c3["wall"] + c3["furniture"], c3["total"])
        self.assertEqual(st3["promoted_total"], len(floor_v) + len(wall_v))
        self.assertEqual(st3["pending_promoted"], 0)

        # Add 10 more wall voxels while map_version == 2 (below version-bump threshold):
        # counts MUST stay consistent with published v2 while promoted_total & pending_promoted track unpublished growth
        wall_v2 = np.array([[52, 0, z] for z in range(1, 11)], dtype="<i2")
        mapper.ingest_voxels(wall_v2)
        mapper.ingest_voxels(wall_v2)
        st4 = mapper.status_summary()
        c4 = st4["counts"]
        self.assertEqual(st4["map_version"], 2)
        self.assertEqual(c4["total"], len(floor_v) + len(wall_v))
        self.assertEqual(c4["floor"] + c4["wall"] + c4["furniture"], c4["total"])
        self.assertEqual(st4["promoted_total"], len(floor_v) + len(wall_v) + len(wall_v2))
        self.assertEqual(st4["pending_promoted"], len(wall_v2))

    def test_deploy_script_guards_rollback_tag_idempotently(self):
        src = (HERE / "deploy_human_s3_3d.py").read_text(encoding="utf-8")
        self.assertIn("docker image inspect lidar-human-s3:pre_env3d", src)
        self.assertIn("cp -n {stack}/docker-compose.yml", src)
        self.assertIn("cp -n {stack}/.env", src)

    def test_preview_2d_encoder_png_validity_and_empty_frame(self):
        enc = RangePreview2DEncoder(downsample=2)
        empty = np.empty(0, dtype=HUMAN_CELL_DTYPE)
        p_empty = enc.encode_cells(empty)
        self.assertEqual(p_empty["w"], 128)
        self.assertEqual(p_empty["h"], 96)
        raw_empty = base64.b64decode(p_empty["png_b64"])
        self.assertTrue(raw_empty.startswith(b"\x89PNG\r\n\x1a\n"))

        cells = generate_synthetic_room_cells(40, pitch_deg=26.0, sensor_height_m=1.35)
        p_room = enc.encode_cells(cells)
        raw_room = base64.b64decode(p_room["png_b64"])
        self.assertTrue(raw_room.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(p_room["bytes"], len(raw_room))
        self.assertGreater(p_room["bytes"], 600)
        self.assertLess(p_room["bytes"], 20000)

    def test_crowd6_synthetic_scene_locks_six_humans_and_detects_fall(self):
        refiner = SilentGroundRefiner(mount_pitch_deg=26.0, mount_roll_deg=0.0)
        mapper = StaticEnvVoxelMapper(voxel_size_m=0.06)
        enc = RangePreview2DEncoder(downsample=2)
        with NativeHumanTracker(self.lib_path, mount_pitch_deg=26.0, human_voxel_size_m=0.045) as tr:
            max_locked = 0
            saw_suspected = False
            for fidx in range(95):
                cells = generate_synthetic_crowd6_cells(fidx, pitch_deg=26.0, sensor_height_m=1.35)
                fr = step_perception_frame(
                    cells,
                    tr,
                    seq=fidx,
                    dt_sec=0.100,
                    ground_refiner=refiner,
                    env_mapper=mapper,
                    preview_encoder=enc if fidx == 70 else None,
                )
                max_locked = max(max_locked, fr["locked"])
                if fr["fall_suspected"] >= 1:
                    saw_suspected = True
                if fidx == 70:
                    self.assertIn("preview_2d", fr)
                    self.assertEqual([t["id"] for t in fr["tracks"]], [1, 2, 3, 4, 5, 6])
            self.assertEqual(refiner.stage, STAGE_REFINED_PLANE)
            self.assertGreaterEqual(max_locked, 6)
            self.assertTrue(saw_suspected, "Expected at least 1 FALL_SUSPECTED in 6-person crowd showcase")
            self.assertGreater(mapper.status_summary()["counts"]["total"], 300)

    def test_hr09_shadow_sidecar_optional_and_non_mutating(self):
        models_dir = REPO_ROOT / "ML" / "models" / "hr09_ifw192s_v2"
        if not (models_dir / "posture_rf_v2" / "manifest.json").is_file():
            self.skipTest("HR-09 v2 exported numpy models not present")

        sidecar = HR09ShadowSidecar(models_dir, enabled=True, repo_root=REPO_ROOT)
        self.assertTrue(sidecar.available)
        self.assertTrue(sidecar.enabled)

        # Run identical synthetic frames with and without HR-09 shadow sidecar:
        # C++17 fall_state / fall_reason / locked must be 100% identical (zero mutation)
        with NativeHumanTracker(self.lib_path, mount_pitch_deg=26.0) as tr_a, \
             NativeHumanTracker(self.lib_path, mount_pitch_deg=26.0) as tr_b:
            ref_a = SilentGroundRefiner(mount_pitch_deg=26.0)
            ref_b = SilentGroundRefiner(mount_pitch_deg=26.0)
            saw_semantic = False
            for fidx in range(75):
                cells = generate_synthetic_room_cells(fidx, pitch_deg=26.0, sensor_height_m=1.35)
                fa = step_perception_frame(cells, tr_a, seq=fidx, dt_sec=0.100, ground_refiner=ref_a)
                fb = step_perception_frame(
                    cells, tr_b, seq=fidx, dt_sec=0.100, ground_refiner=ref_b,
                    hr09_sidecar=sidecar, stamp_s=fidx * 0.100,
                )
                self.assertEqual(fa["locked"], fb["locked"])
                self.assertEqual(fa["fall_suspected"], fb["fall_suspected"])
                self.assertEqual(
                    [(t["id"], t["fall_state"], t["fall_reason"], t["voxel_count"]) for t in fa["tracks"]],
                    [(t["id"], t["fall_state"], t["fall_reason"], t["voxel_count"]) for t in fb["tracks"]],
                )
                for tb in fb["tracks"]:
                    if tb.get("semantic_label") is not None:
                        saw_semantic = True
                        self.assertIn("posture_probs", tb)
                        self.assertIn("fall_event_prob", tb)
                self.assertFalse(fb["confirmed_enabled"])
                self.assertEqual(fb["semantic_truth"], "UNKNOWN")
            self.assertTrue(saw_semantic)

    def test_hr10_shadow_sidecar_default_enabled_non_mutating_and_zero_residue(self):
        models_dir = find_default_hr10_models_dir(repo_root=REPO_ROOT)
        if models_dir is None:
            self.skipTest("HR-10 exported numpy models not present")

        sidecar = HR10ShadowSidecar(models_dir, enabled=True, repo_root=REPO_ROOT)
        self.assertTrue(sidecar.available)
        self.assertTrue(sidecar.enabled)
        st0 = sidecar.status_summary()
        self.assertFalse(st0["confirmed_enabled"])
        self.assertEqual(st0["semantic_truth"], "UNKNOWN")
        self.assertEqual(st0["real_human_mpjpe_mm"], "UNKNOWN")
        self.assertIsNotNone(st0["pose_model_sha256"])
        self.assertIsNotNone(st0["posture4_model_sha256"])

        # Bit-exact parity between tracker with and without HR-10 sidecar (zero mutation of C++17 rule chain)
        with NativeHumanTracker(self.lib_path, mount_pitch_deg=26.0) as tr_a, \
             NativeHumanTracker(self.lib_path, mount_pitch_deg=26.0) as tr_b:
            ref_a = SilentGroundRefiner(mount_pitch_deg=26.0)
            ref_b = SilentGroundRefiner(mount_pitch_deg=26.0)
            saw_skel = False
            for fidx in range(45):
                cells = generate_synthetic_room_cells(fidx, pitch_deg=26.0, sensor_height_m=1.35)
                fa = step_perception_frame(cells, tr_a, seq=fidx, dt_sec=0.100, ground_refiner=ref_a)
                fb = step_perception_frame(
                    cells, tr_b, seq=fidx, dt_sec=0.100, ground_refiner=ref_b,
                    hr10_sidecar=sidecar, stamp_s=fidx * 0.100,
                )
                self.assertEqual(fa["locked"], fb["locked"])
                self.assertEqual(fa["fall_suspected"], fb["fall_suspected"])
                self.assertEqual(
                    [(t["id"], t["fall_state"], t["fall_reason"], t["voxel_count"]) for t in fa["tracks"]],
                    [(t["id"], t["fall_state"], t["fall_reason"], t["voxel_count"]) for t in fb["tracks"]],
                )
                for tb in fb["tracks"]:
                    if tb.get("skeleton_3d") is not None:
                        saw_skel = True
                        self.assertEqual(len(tb["skeleton_3d"]), 28)
                        self.assertEqual(len(tb["skeleton_joints_3d"]), 15)
                        self.assertEqual(len(tb["skeleton_joint_vis"]), 15)
                        self.assertIn(tb["hr10_posture_label"], ("none", "upright", "sit_squat_bend", "low_on_floor"))
                        # Without HR-09, HR-10 also populates shared semantic_label cleanly
                        self.assertEqual(tb.get("semantic_source"), "hr10")
                        self.assertEqual(tb.get("semantic_label"), tb["hr10_posture_label"])
                self.assertFalse(fb["confirmed_enabled"])
                self.assertEqual(fb["semantic_truth"], "UNKNOWN")
            self.assertTrue(saw_skel)

            # Empty frame immediately yields 0 tracks and 0 active skeletons (zero ghosting)
            empty_fb = step_perception_frame(
                np.empty(0, dtype=HUMAN_CELL_DTYPE),
                tr_b,
                seq=999,
                dt_sec=0.100,
                ground_refiner=ref_b,
                hr10_sidecar=sidecar,
                stamp_s=9.9,
            )
            self.assertEqual(empty_fb["tracks"], [])
            self.assertEqual(empty_fb["hr10_shadow"]["active_skeletons"], 0)

        # Missing models dir degrades gracefully without crashing
        missing = HR10ShadowSidecar(None, enabled=True, repo_root=REPO_ROOT)
        self.assertFalse(missing.available)
        self.assertFalse(missing.enabled)

    def test_showcase_api_sources_playback_diagnostics_and_camera_guard(self):
        sessions_dir = REPO_ROOT / "data" / "sessions"
        sessions_list = discover_sessions(sessions_dir) if sessions_dir.is_dir() else []
        cam_cache = SessionCameraCache(sessions_dir) if sessions_dir.is_dir() else None

        refiner = SilentGroundRefiner(mount_pitch_deg=26.0)
        mapper = StaticEnvVoxelMapper(voxel_size_m=0.06)
        enc = RangePreview2DEncoder(downsample=2)
        models_dir = REPO_ROOT / "ML" / "models" / "hr09_ifw192s_v2"
        sidecar = HR09ShadowSidecar(models_dir if models_dir.is_dir() else None, enabled=False, repo_root=REPO_ROOT)
        hr10_dir = find_default_hr10_models_dir(repo_root=REPO_ROOT)
        hr10_sidecar = HR10ShadowSidecar(hr10_dir, enabled=False, repo_root=REPO_ROOT)

        hub = HumanS3ServiceHub(
            "展示测试",
            input_mode="demo",
            endpoint="synthetic://3person_room",
            ground_refiner=refiner,
            env_mapper=mapper,
            hr09_sidecar=sidecar,
            hr10_sidecar=hr10_sidecar,
        )
        with NativeHumanTracker(self.lib_path, mount_pitch_deg=26.0) as tr:
            ctrl = ShowcaseController(
                initial_source_id="demo",
                live_enabled=False,
                live_label="",
                live_endpoint="",
                live_topic="",
                sessions_list=sessions_list,
                grid=self.grid,
                tracker=tr,
                ground_refiner=refiner,
                env_mapper=mapper,
                preview_encoder=enc,
                hr09_sidecar=sidecar,
                hr10_sidecar=hr10_sidecar,
                hub=hub,
                slot=None,
                default_fps=20.0,
                loop=True,
            )
            stop_ev = threading.Event()
            t_ctrl = threading.Thread(target=ctrl.run_loop, args=(stop_ev,), daemon=True)
            server = ThreadingHTTPServer(("127.0.0.1", 0), make_service_handler(hub, controller=ctrl, camera_cache=cam_cache))
            port = server.server_address[1]
            t_srv = threading.Thread(target=server.serve_forever, daemon=True)
            t_ctrl.start()
            t_srv.start()
            try:
                # 1. GET /api/sources
                with urlopen("http://127.0.0.1:{}/api/sources".format(port), timeout=3) as resp:
                    src_data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(src_data["ok"])
                self.assertTrue(src_data["switchable"])
                self.assertEqual(src_data["active_source_id"], "demo")
                src_ids = [s["source_id"] for s in src_data["sources"]]
                self.assertIn("demo", src_ids)
                self.assertIn("demo6", src_ids)

                # 2. POST /api/source/switch -> demo6 + invalid source rejected
                req_sw = Request(
                    "http://127.0.0.1:{}/api/source/switch".format(port),
                    data=b'{"source_id":"demo6"}',
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req_sw, timeout=3) as resp:
                    sw_res = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(sw_res["ok"])
                self.assertEqual(sw_res["source_id"], "demo6")

                with self.assertRaises(HTTPError) as bad_sw:
                    urlopen(Request(
                        "http://127.0.0.1:{}/api/source/switch".format(port),
                        data=b'{"source_id":"nonexistent"}',
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    ), timeout=3)
                self.assertEqual(bad_sw.exception.code, 400)

                # 3. POST /api/playback (pause / seek / step / step_back / speed / resume)
                for body in (
                    b'{"action":"pause"}',
                    b'{"action":"seek","frame_idx":35}',
                    b'{"action":"step"}',
                    b'{"action":"step_back"}',
                    b'{"action":"speed","speed":2.0}',
                    b'{"action":"resume"}',
                ):
                    req_pb = Request(
                        "http://127.0.0.1:{}/api/playback".format(port),
                        data=body,
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urlopen(req_pb, timeout=3) as resp:
                        pb_res = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(pb_res["ok"])

                # 3b. BoundedReplayCache direct contract test (LRU cap + source isolation + deep copy)
                from showcase_controller import BoundedReplayCache
                rc = BoundedReplayCache(max_frames=16)
                for fi in range(25):
                    rc.put("demo6", fi, {"seq": fi, "tracks": [{"id": 1, "fall_state": "UPRIGHT"}]})
                self.assertEqual(rc.summary()["cached_frames"], 16)
                self.assertIsNone(rc.get("demo6", 0))
                hit = rc.get("demo6", 20)
                self.assertIsNotNone(hit)
                self.assertEqual(hit["seq"], 20)
                hit["tracks"][0]["fall_state"] = "MUTATED"
                self.assertEqual(rc.get("demo6", 20)["tracks"][0]["fall_state"], "UPRIGHT")
                self.assertIsNone(rc.get("other_source", 20))

                # 4. GET /api/diagnostics & POST /api/hr10/toggle
                with urlopen("http://127.0.0.1:{}/api/diagnostics".format(port), timeout=3) as resp:
                    diag = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(diag["ok"])
                self.assertFalse(diag["contract"]["confirmed_enabled"])
                self.assertEqual(diag["contract"]["semantic_truth"], "UNKNOWN")
                self.assertEqual(diag["contract"]["real_human_mpjpe_mm"], "UNKNOWN")
                self.assertFalse(diag["contract"]["camera_enters_algorithm"])
                self.assertFalse(diag["contract"]["hr10_mutates_rule_chain"])
                self.assertTrue(diag["contract"]["data_dir_read_only"])
                self.assertIn("hr10_shadow", diag["health"])

                req_h10_on = Request(
                    "http://127.0.0.1:{}/api/hr10/toggle".format(port),
                    data=b'{"enabled":true}',
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req_h10_on, timeout=3) as resp:
                    h10_on = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(h10_on["ok"])
                self.assertEqual(h10_on["enabled"], hr10_sidecar.available)
                req_h10_off = Request(
                    "http://127.0.0.1:{}/api/hr10/toggle".format(port),
                    data=b'{"enabled":false}',
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req_h10_off, timeout=3) as resp:
                    h10_off = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(h10_off["ok"])
                self.assertFalse(h10_off["enabled"])

                # 5. GET /api/camera/frame path-traversal rejection & valid session frame if present
                with self.assertRaises(HTTPError) as bad_cam:
                    urlopen("http://127.0.0.1:{}/api/camera/frame?sid=../etc&frame=0".format(port), timeout=3)
                self.assertEqual(bad_cam.exception.code, 400)

                if cam_cache is not None and any(s["sid"] == "cap_20261028_houdao" and s["has_camera"] for s in sessions_list):
                    with urlopen("http://127.0.0.1:{}/api/camera/frame?sid=cap_20261028_houdao&frame=10".format(port), timeout=3) as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertEqual(resp.headers.get("X-Camera-Role"), "visual_reference_only")
                        jpg = resp.read()
                        self.assertTrue(jpg.startswith(b"\xff\xd8"))
            finally:
                stop_ev.set()
                server.shutdown()
                server.server_close()
                t_ctrl.join(timeout=3)
                t_srv.join(timeout=3)

    def test_python38_ast_compatibility_all_container_and_web_modules(self):
        import ast
        py_files = sorted(list(HERE.glob("*.py")) + list((S3_DIR / "web").glob("*.py")))
        self.assertGreaterEqual(len(py_files), 10)
        for p in py_files:
            src = p.read_text(encoding="utf-8")
            ast.parse(src, filename=str(p), feature_version=(3, 8))


if __name__ == "__main__":
    unittest.main()
