# -*- coding: utf-8 -*-
"""HR-10 Unit Test Suite (runs cleanly under `python -B -W error -m unittest`).

Covers:
  1. SKEL15 topology contract & :8896 `t.skeleton_3d` (28 vertices / 14 bones) compatibility.
  2. IFW192S exact 192x256 physical ray-casting simulator (self-occlusion, ground clip,
     0.05 m voxels, external unilateral occluder box).
  3. SkeletonMemoryBank: upright stature & bone-length locking (anti-shrinkage on bend/lying),
     simultaneous exact bone-length + floor non-penetration projection, anti-180-deg flip guard,
     and zero-residual reset on missing/NaN/time-gap frames.
  4. Route S1 (pure geometric + memory) and Route S2 (48x48x7 feature map) translation/position
     invariance & causal execution.
  5. Position-invariance of Phase 2 skeleton sequence features (zero room x/y leakage) +
     17-fold LOSO empty-scene 0/617 check.
  6. Pure-NumPy Python 3.8 AST compatibility, zero torch/sklearn/onnx imports in runtime,
     SHA256 tamper rejection, and PyTorch vs Pure-NumPy vs ONNXRuntime numerical equivalence (< 1e-5).
  7. Offline :8896 shadow adapter zero-mutation & empty-frame safety.
"""
import ast
import base64
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
ML_SRC = Path(__file__).resolve().parent
if str(ML_SRC) not in sys.path:
    sys.path.insert(0, str(ML_SRC))

from hr10_skel15 import (  # noqa: E402
    JOINT_GROUND_CLEARANCE_M,
    SKEL15_BONES,
    SKEL15_LR_PAIRS,
    SKEL15_NUM_BONES,
    SKEL15_NUM_JOINTS,
    bone_length_violation_stats,
    build_prototype_pose,
    compute_bone_lengths,
    default_bone_lengths,
    joints_to_skeleton_3d,
    validate_skeleton_3d,
)
from hr10_skeleton_memory import (  # noqa: E402
    SkeletonMemoryBank,
    project_bone_lengths_and_ground,
)
from hr10_ifw192s_sim import IFW192SRaySimulator, _make_subject_pool  # noqa: E402
from hr10_pose_s1_geom import GeometricSkeletonEstimatorS1  # noqa: E402
from hr10_pose_s2_net import (  # noqa: E402
    GRID_CH,
    GRID_H,
    GRID_W,
    SUMMARY_DIM,
    build_torch_s2_model,
    extract_s2_frame_features,
)
from hr10_action_models import (  # noqa: E402
    ACTION_WINDOW_T,
    GLOB_FEAT_DIM,
    NODE_FEAT_DIM,
    build_torch_action_models,
    extract_skeleton_sequence_features,
)
from hr10_numpy_runtime import (  # noqa: E402
    HR10ShadowPipeline,
    NumpyLiteSkeletonNetS2,
    NumpyLiteSTGCN,
)

MODELS_DIR = REPO_ROOT / "ML" / "models" / "hr10_skeleton"
EVIDENCE_DIR = REPO_ROOT / "docs" / "evidence" / "2026-11-29_hr10_skeleton_memory"


class TestHR10SkeletonMemory(unittest.TestCase):

    def test_01_skel15_contract_and_webui_skeleton_3d_protocol(self):
        self.assertEqual(SKEL15_NUM_JOINTS, 15)
        self.assertEqual(SKEL15_NUM_BONES, 14)
        # Topological parent < child invariant
        for p, c in SKEL15_BONES:
            self.assertLess(p, c)
        bones = default_bone_lengths(1.75)
        for pname in ("stand", "walk", "bend", "squat", "sit", "lying_supine", "lying_prone", "lying_side"):
            j = build_prototype_pose(pname, (2.6, 0.3), 0.4, bones)
            self.assertEqual(j.shape, (15, 3))
            # Exact bone lengths preserved
            stats = bone_length_violation_stats(j, bones, rel_tol=1e-4)
            self.assertLess(stats["max_rel_err"], 1e-4, f"{pname} bone err {stats}")
            # Strictly above floor clearance (z >= 0)
            self.assertTrue(np.all(j[:, 2] >= JOINT_GROUND_CLEARANCE_M - 1e-6), f"{pname} penetrated floor")
            # Wire protocol compatibility with human_s3_3d.js:643 (28 vertices = 14 LineSegments)
            skel_3d = joints_to_skeleton_3d(j)
            ok, msg = validate_skeleton_3d(skel_3d)
            self.assertTrue(ok, msg)
            self.assertEqual(len(skel_3d), 28)

        # Invalid payloads rejected
        ok_bad, _ = validate_skeleton_3d([[0.0, 0.0, 0.0]] * 10)
        self.assertFalse(ok_bad)
        ok_nan, _ = validate_skeleton_3d([[float("nan"), 0.0, 0.0]] * 28)
        self.assertFalse(ok_nan)

    def test_02_ifw192s_ray_simulator_occlusion_and_disjoint_splits(self):
        sim = IFW192SRaySimulator()
        self.assertEqual(sim.az_deg.shape, (192, 256))
        self.assertEqual(sim.el_deg.shape, (192, 256))

        bones = default_bone_lengths(1.72)
        j_stand = build_prototype_pose("stand", (2.4, 0.0), 0.0, bones)
        rng = np.random.default_rng(7)
        out_clear = sim.simulate_frame(
            j_stand, 1.72, pitch_deg=26.0, sensor_height_m=1.35,
            range_noise_std_m=0.010, ground_clip_m=0.14, voxel_size_m=0.05, rng=rng,
        )
        self.assertGreater(out_clear["n_raw_pts"], 200)
        self.assertGreater(out_clear["n_voxels"], 80)
        self.assertLessEqual(out_clear["n_voxels"], 400)
        self.assertEqual(out_clear["joint_vis_gt"].shape, (15,))
        # Near-ground clipping keeps nearly all points above ~0.05 m
        self.assertGreater(float(np.percentile(out_clear["voxels_xyz"][:, 2], 5)), 0.08)

        # Place unilateral occluder blocking left side (+Y) in front of subject
        occ_box = (np.array([1.75, 0.02, 0.0], np.float32), np.array([2.15, 0.65, 1.80], np.float32))
        out_occ = sim.simulate_frame(
            j_stand, 1.72, pitch_deg=26.0, sensor_height_m=1.35,
            occluder_box=occ_box, rng=np.random.default_rng(7),
        )
        self.assertLess(out_occ["n_raw_pts"], out_clear["n_raw_pts"])
        self.assertTrue(bool(np.any(out_occ["occluded_joint_mask"])))

        # Verify strictly disjoint subject IDs & heights across train/val/test
        pool = _make_subject_pool()
        s_tr = {s["subject_id"] for s in pool["train"]}
        s_va = {s["subject_id"] for s in pool["val"]}
        s_te = {s["subject_id"] for s in pool["test"]}
        self.assertFalse(s_tr & s_va)
        self.assertFalse(s_tr & s_te)
        self.assertFalse(s_va & s_te)
        h_tr = {s["height_m"] for s in pool["train"]}
        h_va = {s["height_m"] for s in pool["val"]}
        h_te = {s["height_m"] for s in pool["test"]}
        self.assertFalse(h_tr & h_va)
        self.assertFalse(h_tr & h_te)
        self.assertFalse(h_va & h_te)

    def test_03_skeleton_memory_lock_projection_antiflip_and_reset(self):
        sim = IFW192SRaySimulator()
        mem = SkeletonMemoryBank(default_height_m=1.70)
        true_h = 1.84
        bones = default_bone_lengths(true_h)
        rng = np.random.default_rng(11)

        # Feed 8 upright frames -> height should lock close to 1.84 m (not default 1.70)
        j_stand = build_prototype_pose("stand", (2.5, 0.1), 0.2, bones)
        for fi in range(8):
            sf = sim.simulate_frame(j_stand, true_h, rng=rng)
            out = mem.refine("t1", j_stand + rng.normal(0, 0.02, j_stand.shape), sf["voxels_xyz"], fi * 0.104)
            self.assertIsNotNone(out)
        self.assertTrue(out["height_locked"])
        locked_h = out["height_m"]
        self.assertGreater(locked_h, 1.76)

        # Now feed a shrunk/lying corrupted observation -> bone lengths MUST NOT shrink & z >= clearance!
        j_lie = build_prototype_pose("lying_supine", (2.5, 0.1), 0.2, bones)
        j_corrupt = j_lie.copy()
        j_corrupt[1:] = j_corrupt[0:1] + 0.55 * (j_corrupt[1:] - j_corrupt[0:1])  # artificially shrunk 45%!
        j_corrupt[:, 2] -= 0.30  # artificially below floor!
        sf_lie = sim.simulate_frame(j_lie, true_h, rng=rng)
        out_lie = mem.refine("t1", j_corrupt, sf_lie["voxels_xyz"], 8 * 0.104)
        self.assertAlmostEqual(out_lie["height_m"], locked_h, places=4)
        self.assertTrue(np.all(out_lie["joints_3d"][:, 2] >= JOINT_GROUND_CLEARANCE_M - 1e-5))
        b_stats = bone_length_violation_stats(out_lie["joints_3d"], out_lie["bone_lengths"], rel_tol=0.01)
        self.assertLess(b_stats["max_rel_err"], 0.01, f"Bone length violated: {b_stats}")

        # Anti-180-deg flip guard: swap left/right limbs on next frame -> should detect & correct!
        j_prev = out_lie["joints_3d"].copy()
        j_swapped = j_prev.copy()
        for l_i, r_i in SKEL15_LR_PAIRS:
            j_swapped[l_i], j_swapped[r_i] = j_prev[r_i].copy(), j_prev[l_i].copy()
        out_flip = mem.refine("t1", j_swapped, sf_lie["voxels_xyz"], 9 * 0.104, enable_flip_guard=True)
        self.assertTrue(out_flip["flipped_corrected"])

        # Missing frame / NaN input / time gap resets temporal velocity cleanly
        self.assertIsNone(mem.refine("t1", None, np.empty((0, 3)), 10 * 0.104, observed=False))
        j_nan = j_stand.copy()
        j_nan[2, 0] = float("nan")
        self.assertIsNone(mem.refine("t1", j_nan, sf["voxels_xyz"], 11 * 0.104, observed=True))

    def test_04_s1_geom_and_position_invariance_of_s2_and_action_features(self):
        sim = IFW192SRaySimulator()
        bones = default_bone_lengths(1.70)
        j_stand = build_prototype_pose("stand", (2.6, 0.2), 0.3, bones)
        j_bend = build_prototype_pose("bend", (2.6, 0.2), 0.3, bones)
        rng = np.random.default_rng(21)

        # S1 causal estimation on standing -> bending
        s1 = GeometricSkeletonEstimatorS1()
        sf1 = sim.simulate_frame(j_stand, 1.70, rng=rng)
        r1 = s1.step_track("p1", sf1["voxels_xyz"], 0.0, observed=True)
        self.assertIsNotNone(r1)
        self.assertEqual(r1["joints_3d"].shape, (15, 3))
        self.assertTrue(np.all(r1["joints_3d"][:, 2] >= 0.0))
        sf2 = sim.simulate_frame(j_bend, 1.70, rng=rng)
        r2 = s1.step_track("p1", sf2["voxels_xyz"], 0.104, observed=True)
        self.assertIsNotNone(r2)
        # Missing observation clears cleanly
        self.assertIsNone(s1.step_track("p1", None, 0.208, observed=False))

        # S2 feature invariance under radial translation along sensor ray (zero room x/y dependence!)
        pts_a = sf1["voxels_xyz"]
        # Shift along radial ray from (2.6, 0.2) to (5.2, 0.4) -> exact same sensor-centric local frame
        c_a = np.array([float(np.median(pts_a[:, 0])), float(np.median(pts_a[:, 1]))], dtype=np.float32)
        u_r_a = c_a / float(np.linalg.norm(c_a))
        pts_b = pts_a.copy()
        pts_b[:, 0] += 2.5 * u_r_a[0]
        pts_b[:, 1] += 2.5 * u_r_a[1]
        fm_a, fs_a, _, _, _ = extract_s2_frame_features(pts_a, height_hint_m=1.70)
        fm_b, fs_b, _, _, _ = extract_s2_frame_features(pts_b, height_hint_m=1.70)
        self.assertLess(float(np.max(np.abs(fm_a - fm_b))), 1e-5)
        self.assertLess(float(np.max(np.abs(fs_a - fs_b))), 1e-5)

        # And under 40-deg azimuth rotation around Z, summary features remain closely invariant (no room x/y)
        ang = math.radians(40.0)
        Rz = np.array([[math.cos(ang), -math.sin(ang), 0.0], [math.sin(ang), math.cos(ang), 0.0], [0.0, 0.0, 1.0]], np.float32)
        pts_rot = pts_a @ Rz.T
        _, fs_rot, _, _, _ = extract_s2_frame_features(pts_rot, height_hint_m=1.70)
        self.assertLess(float(np.max(np.abs(fs_a - fs_rot))), 0.05)

        # Phase 2 skeleton sequence feature invariance to arbitrary room (x, y) translation & yaw!
        seq_a = np.stack([j_stand, j_bend], axis=0)
        vis_a = np.ones((2, 15), dtype=np.float32)
        # Shift by (+12.3 m, -7.8 m) in room XY AND rotate yaw by +115 deg
        ang2 = math.radians(115.0)
        Rz2 = np.array([[math.cos(ang2), -math.sin(ang2), 0.0], [math.sin(ang2), math.cos(ang2), 0.0], [0.0, 0.0, 1.0]])
        seq_b = (seq_a @ Rz2.T) + np.array([[[12.3, -7.8, 0.0]]])
        n_a, g_a = extract_skeleton_sequence_features(seq_a, vis_a)
        n_b, g_b = extract_skeleton_sequence_features(seq_b, vis_a)
        self.assertLess(float(np.max(np.abs(n_a - n_b))), 1e-4, "Phase 2 node features leaked room (x,y) or yaw!")
        self.assertLess(float(np.max(np.abs(g_a - g_b))), 1e-4, "Phase 2 global features leaked room (x,y) or yaw!")

    def test_05_py38_ast_and_zero_external_ml_deps_in_numpy_runtime(self):
        runtime_files = [
            "hr10_skel15.py",
            "hr10_skeleton_memory.py",
            "hr10_pose_s1_geom.py",
            "hr10_pose_s2_net.py",
            "hr10_action_models.py",
            "hr10_numpy_runtime.py",
        ]
        for fname in runtime_files:
            p = ML_SRC / fname
            ast.parse(p.read_text(encoding="utf-8"), filename=str(p), feature_version=(3, 8))

        probe = (
            "import sys; sys.path.insert(0, r'" + str(ML_SRC) + "'); "
            "import hr10_numpy_runtime; "
            "bad = [m for m in ('torch','sklearn','onnx','onnxruntime','scipy','cv2') if m in sys.modules]; "
            "assert not bad, bad; print('OK_ZERO_DEPS')"
        )
        res = subprocess.run([sys.executable, "-B", "-W", "error", "-c", probe], capture_output=True, text=True, check=True)
        self.assertIn("OK_ZERO_DEPS", res.stdout)

    def test_06_pytorch_vs_numpy_vs_onnx_equivalence_and_sha_tamper_rejection(self):
        if not (MODELS_DIR / "pose_s2_numpy" / "manifest.json").is_file():
            self.skipTest("Exported HR-10 models not present yet")

        import onnxruntime as ort
        import torch

        rng = np.random.default_rng(99)

        # 1) S2 Pose Net equivalence
        NetCls = build_torch_s2_model()
        m_s2 = NetCls()
        m_s2.load_state_dict(torch.load(MODELS_DIR / "s2_pose_full.pt", map_location="cpu", weights_only=False)["state_dict"])
        m_s2.eval()
        np_s2 = NumpyLiteSkeletonNetS2(MODELS_DIR / "pose_s2_numpy" / "manifest.json")
        ort_s2 = ort.InferenceSession(str(MODELS_DIR / "pose_s2_step.onnx"), providers=["CPUExecutionProvider"])

        h_pt = torch.zeros((1, m_s2.hidden_dim), dtype=torch.float32)
        h_np = np.zeros(m_s2.hidden_dim, dtype=np.float32)
        h_ort = np.zeros((1, m_s2.hidden_dim), dtype=np.float32)
        for _ in range(5):
            xm = rng.normal(0.0, 0.5, (1, GRID_CH, GRID_H, GRID_W)).astype(np.float32)
            xs = rng.normal(0.0, 0.5, (1, SUMMARY_DIM)).astype(np.float32)
            with torch.no_grad():
                j_pt, v_pt, h_pt = m_s2.forward_step(torch.from_numpy(xm), torch.from_numpy(xs), h_pt)
            j_np, v_np, h_np = np_s2.step(xm[0], xs[0], h_np)
            j_ort, v_ort, h_ort = ort_s2.run(None, {"x_map": xm, "x_sum": xs, "h_prev": h_ort})
            self.assertLess(float(np.max(np.abs(j_pt[0].numpy() - j_np))), 1e-5)
            self.assertLess(float(np.max(np.abs(v_pt[0].numpy() - v_np))), 1e-5)
            self.assertLess(float(np.max(np.abs(j_pt.numpy() - j_ort))), 1e-5)

        # 2) Lite-STGCN posture4 equivalence
        LiteSTGCN, _, _ = build_torch_action_models()
        ck = torch.load(MODELS_DIR / "posture4_real_lite_stgcn.pt", map_location="cpu", weights_only=False)
        m_p4 = LiteSTGCN(num_classes=len(ck["classes"]))
        m_p4.load_state_dict(ck["state_dict"])
        m_p4.eval()
        np_p4 = NumpyLiteSTGCN(MODELS_DIR / "posture4_stgcn_numpy" / "manifest.json")
        ort_p4 = ort.InferenceSession(str(MODELS_DIR / "posture4_stgcn.onnx"), providers=["CPUExecutionProvider"])

        xn = rng.normal(0.0, 0.5, (1, ACTION_WINDOW_T, SKEL15_NUM_JOINTS, NODE_FEAT_DIM)).astype(np.float32)
        xg = rng.normal(0.0, 0.5, (1, ACTION_WINDOW_T, GLOB_FEAT_DIM)).astype(np.float32)
        with torch.no_grad():
            p_pt = torch.softmax(m_p4(torch.from_numpy(xn), torch.from_numpy(xg)), dim=-1).numpy()
        p_np = np_p4.predict_probs(xn[0], xg[0])
        (p_ort,) = ort_p4.run(None, {"x_node": xn, "x_glob": xg})
        self.assertLess(float(np.max(np.abs(p_pt[0] - p_np))), 1e-5)
        self.assertLess(float(np.max(np.abs(p_pt - p_ort))), 1e-5)

        # 3) Tampered weights SHA256 must be rejected
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            mf = json.loads((MODELS_DIR / "pose_s2_numpy" / "manifest.json").read_text(encoding="utf-8"))
            mf["weights_sha256"] = "0" * 64
            (td_p / "weights.npz").write_bytes((MODELS_DIR / "pose_s2_numpy" / "weights.npz").read_bytes())
            (td_p / "manifest.json").write_text(json.dumps(mf), encoding="utf-8")
            with self.assertRaises(ValueError):
                NumpyLiteSkeletonNetS2(td_p / "manifest.json")

    def test_07_shadow_pipeline_empty_and_s3_bridge_zero_mutation(self):
        if not (MODELS_DIR / "pose_s2_numpy" / "manifest.json").is_file():
            self.skipTest("Exported HR-10 models not present yet")

        pipe = HR10ShadowPipeline(
            MODELS_DIR / "pose_s2_numpy" / "manifest.json",
            MODELS_DIR / "posture4_stgcn_numpy" / "manifest.json",
            action9_manifest_path=MODELS_DIR / "action9_stgcn_numpy" / "manifest.json",
            fall_manifest_path=MODELS_DIR / "fall_stgcn_numpy" / "manifest.json",
        )
        # Empty / sparse / NaN inputs return None with zero ghosting
        self.assertIsNone(pipe.step_track("t0", np.empty((0, 3), np.float32), 1.0, observed=True))
        self.assertIsNone(pipe.step_track("t0", np.zeros((5, 3), np.float32), 1.1, observed=True))
        bad_pts = np.full((30, 3), np.nan, dtype=np.float32)
        self.assertIsNone(pipe.step_track("t0", bad_pts, 1.2, observed=True))

        # Valid simulated body cloud produces valid 28-vertex skeleton_3d & confirmed_enabled=False
        sim = IFW192SRaySimulator()
        j = build_prototype_pose("stand", (2.5, 0.0), 0.0, default_bone_lengths(1.72))
        sf = sim.simulate_frame(j, 1.72, rng=np.random.default_rng(3))
        out = pipe.step_track("t1", sf["voxels_xyz"], 2.0, observed=True)
        self.assertIsNotNone(out)
        self.assertFalse(out["confirmed_enabled"])
        self.assertEqual(out["semantic_truth"], "UNKNOWN")
        ok, msg = validate_skeleton_3d(out["skeleton_3d"])
        self.assertTrue(ok, msg)

        # Verify S3 shadow bridge never mutates primary fall_state / bbox
        from hr10_s3_shadow_bridge import HR10S3ShadowAdapter

        adapter = HR10S3ShadowAdapter(MODELS_DIR)
        ijk = np.floor(sf["voxels_xyz"] / 0.05).astype("<i2")
        tr = {
            "id": 1,
            "fall_state": "UPRIGHT",
            "fall_reason": "NONE",
            "world_bbox_min": [2.2, -0.3, 0.1],
            "world_bbox_max": [2.8, 0.3, 1.7],
            "voxel_size_m": 0.05,
            "voxel_count": int(len(ijk)),
            "voxels_ijk_b64": base64.b64encode(ijk.tobytes()).decode("ascii"),
        }
        adapter.annotate_tracks([tr], 2.0)
        self.assertEqual(tr["fall_state"], "UPRIGHT")
        self.assertEqual(tr["fall_reason"], "NONE")
        self.assertEqual(tr["world_bbox_min"], [2.2, -0.3, 0.1])
        self.assertEqual(len(tr["skeleton_3d"]), 28)
        self.assertIn(tr["semantic_label"], ("none", "upright", "sit_squat_bend", "low_on_floor"))

    def test_08_phase2_loso_and_empty_scene_audit_if_present(self):
        p2_path = EVIDENCE_DIR / "PHASE2_ACTION_AND_LOSO.json"
        if not p2_path.is_file():
            self.skipTest("PHASE2_ACTION_AND_LOSO.json not generated yet")
        doc = json.loads(p2_path.read_text(encoding="utf-8"))
        self.assertTrue(doc["position_invariant_verified"])
        emp = doc["benchmark_b_real_17fold_loso"]["empty_scene_verification"]
        self.assertEqual(emp["total_frames"], 617)
        self.assertTrue(emp["zero_fp_verified"])
        self.assertEqual(emp["hr10_lite_stgcn_fp_events"], 0)
        self.assertEqual(emp["hr10_skel_rf_fp_events"], 0)

    def test_09_incremental_stgcn_o1_stepper_parity_and_fov_exit_guard(self):
        from hr10_action_models import SkeletonSequenceFeatureStepper, build_causal_windows
        from hr10_numpy_runtime import STGCNIncrementalState, _is_fov_edge_truncated

        rng = np.random.default_rng(123)
        t_tot = 48
        base_j = build_prototype_pose("stand", (2.5, 0.0), 0.0, default_bone_lengths(1.72))
        j_seq = np.stack([base_j + rng.normal(0.0, 0.04, (15, 3)) for _ in range(t_tot)], axis=0)
        v_seq = np.clip(0.85 + rng.normal(0.0, 0.08, (t_tot, 15)), 0.0, 1.0)
        h_seq = np.full(t_tot, 1.72, dtype=np.float32)

        # 1) O(1) feature stepper must match full sequence extractor bit-for-bit
        n_full, g_full = extract_skeleton_sequence_features(j_seq, v_seq, np.ones(t_tot, dtype=np.bool_), h_seq)
        stepper = SkeletonSequenceFeatureStepper(fps=9.6)
        n_inc = np.zeros_like(n_full)
        g_inc = np.zeros_like(g_full)
        for t in range(t_tot):
            n_inc[t], g_inc[t] = stepper.step(j_seq[t], v_seq[t], height_m=h_seq[t])
        self.assertLess(float(np.max(np.abs(n_full - n_inc))), 1e-6)
        self.assertLess(float(np.max(np.abs(g_full - g_inc))), 1e-6)

        # 2) Incremental causal STGCN must match full predict_probs (<1e-5) across all 3 models
        if (MODELS_DIR / "posture4_stgcn_numpy" / "manifest.json").is_file():
            wn, wg = build_causal_windows(n_full, g_full, np.ones(t_tot, dtype=np.bool_), win_t=ACTION_WINDOW_T)
            for mdir in ("posture4_stgcn_numpy", "action9_stgcn_numpy", "fall_stgcn_numpy"):
                mp = MODELS_DIR / mdir / "manifest.json"
                if not mp.is_file():
                    continue
                net = NumpyLiteSTGCN(mp)
                st = STGCNIncrementalState(ACTION_WINDOW_T)
                for t in range(ACTION_WINDOW_T - 1, t_tot):
                    pf = net.predict_probs(wn[t], wg[t])
                    if t == ACTION_WINDOW_T - 1:
                        pi = net.predict_probs(wn[t], wg[t], inc_state=st, save_state=True)
                    else:
                        pi = net.predict_probs_incremental(n_full[t], g_full[t], st)
                    self.assertLess(float(np.max(np.abs(pf - pi))), 1e-5, mdir)

        # 3) FOV-edge exit truncation guard catches border clipping without affecting centered in-FOV tracks
        self.assertFalse(_is_fov_edge_truncated([80, 40, 140, 150], 120, 125))
        self.assertTrue(_is_fov_edge_truncated([2, 40, 26, 150], 28, 120))
        self.assertTrue(_is_fov_edge_truncated([90, 1, 140, 120], 95, 100))
        self.assertTrue(_is_fov_edge_truncated([235, 50, 253, 150], 50, 120))

        if (MODELS_DIR / "pose_s2_numpy" / "manifest.json").is_file():
            pipe = HR10ShadowPipeline(
                MODELS_DIR / "pose_s2_numpy" / "manifest.json",
                MODELS_DIR / "posture4_stgcn_numpy" / "manifest.json",
                fall_manifest_path=MODELS_DIR / "fall_stgcn_numpy" / "manifest.json",
            )
            sim = IFW192SRaySimulator()
            sf = sim.simulate_frame(base_j, 1.72, rng=np.random.default_rng(11))
            out_ok = pipe.step_track("fov_t", sf["voxels_xyz"], 1.0, box_rc=[80, 45, 140, 150])
            self.assertFalse(out_ok["fov_edge_truncated"])
            out_clip = pipe.step_track("fov_t", sf["voxels_xyz"][:24], 1.1, voxel_size_m=None, box_rc=[1, 45, 18, 150])
            self.assertTrue(out_clip["fov_edge_truncated"])
            self.assertEqual(out_clip["fall_candidate_state"], "fov_truncated")


if __name__ == "__main__":
    unittest.main()
