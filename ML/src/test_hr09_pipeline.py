# -*- coding: utf-8 -*-
"""Unit & regression tests for HR-09 v2 pure-NumPy runtime, dataset & contracts."""
import ast
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
ML_SRC = Path(__file__).resolve().parent
HUMAN_ML = REPO_ROOT / "pc_apps" / "human_ml"
for _p in (str(ML_SRC), str(HUMAN_ML)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import frame_feature as ff  # noqa: E402
from hr09_numpy_runtime import (  # noqa: E402
    HR09ShadowPipeline,
    NumpyDecisionForest,
    NumpyTemporalGRU,
    RF51_DIM,
    RF51_NAMES,
    TEMPORAL_FEAT_NAMES,
    compute_causal_window_features,
    extract_frame_kinematics,
    extract_rf51_numpy,
    pack_sklearn_forest,
    sha256_file,
)


class TestHR09Pipeline(unittest.TestCase):
    def test_rf51_matches_untouched_frame_feature_exact(self):
        self.assertEqual(RF51_DIM, ff.FEAT_DIM)
        self.assertEqual(RF51_NAMES, ff.FEAT_NAMES)
        rng = np.random.default_rng(123)
        for n in (12, 85, 640):
            pts = np.column_stack((
                rng.uniform(1.0, 4.0, n),
                rng.uniform(-1.5, 2.0, n),
                rng.uniform(0.05, 1.8, n),
                rng.uniform(10.0, 200.0, n),
            )).astype(np.float32)
            a = ff.extract_features(pts)
            b = extract_rf51_numpy(pts)
            max_diff = float(np.max(np.abs(a - b)))
            self.assertLess(max_diff, 1e-5, f"n={n} max_diff={max_diff}")

        # Degenerate <10 pts & NaN handling
        tiny = np.zeros((5, 4), dtype=np.float32)
        np.testing.assert_array_equal(extract_rf51_numpy(tiny), np.zeros(RF51_DIM, dtype=np.float32))
        pts_nan = np.ones((25, 4), dtype=np.float32)
        pts_nan[0, 1] = np.nan
        v = extract_rf51_numpy(pts_nan)
        self.assertTrue(np.isfinite(v).all())
        self.assertEqual(v[0], 24.0)

    def test_numpy_forest_matches_sklearn_multiclass_and_binary(self):
        from sklearn.ensemble import RandomForestClassifier

        rng = np.random.default_rng(7)
        X = rng.normal(size=(160, 12)).astype(np.float32)
        y_bin = (X[:, 0] + 0.5 * X[:, 1] > 0).astype(np.int32)
        y_mc = np.clip(((X[:, 0] + 2.0) * 1.1).astype(np.int32), 0, 3)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            for name, y in (("bin", y_bin), ("mc", y_mc)):
                clf = RandomForestClassifier(n_estimators=25, max_depth=8, random_state=0, n_jobs=1)
                clf.fit(X, y)
                npz = td_p / f"{name}.npz"
                pack_sklearn_forest(clf, npz)
                nf = NumpyDecisionForest(npz)
                p_sk = clf.predict_proba(X)
                p_np = nf.predict_proba(X)
                self.assertLess(float(np.max(np.abs(p_sk - p_np))), 1e-6)
                # Verify single-sample scalar fast path matches batch path exactly
                for idx in (0, 17, 63, 159):
                    p_one = nf.predict_proba(X[idx : idx + 1])
                    self.assertLess(float(np.max(np.abs(p_one - p_np[idx : idx + 1]))), 1e-12)
                with self.assertRaises(ValueError):
                    nf.predict_proba(np.full((1, 12), np.nan, dtype=np.float32))
                with self.assertRaises(ValueError):
                    nf.predict_proba(np.zeros((1, 5), dtype=np.float32))

    def test_numpy_gru_matches_pytorch_exact(self):
        import torch
        from hr09_train_and_eval import MaskedTemporalGRU, export_gru_npz

        torch.manual_seed(99)
        m = MaskedTemporalGRU(raw_dim=14, hidden_size=12).eval()
        rng = np.random.default_rng(99)
        mean = rng.normal(size=14)
        scale = rng.uniform(0.5, 2.0, size=14)
        seq = rng.normal(size=(30, 14))
        seq[5, 8] = np.nan
        seq[12, 10] = np.nan

        with tempfile.TemporaryDirectory() as td:
            npz = Path(td) / "gru.npz"
            export_gru_npz(m, mean, scale, npz)
            ng = NumpyTemporalGRU(npz)
            mask = np.isfinite(seq)
            normed = np.zeros_like(seq)
            normed[mask] = ((np.where(mask, seq, mean) - mean) / scale)[mask]
            enc = np.concatenate((normed, mask.astype(np.float64)), axis=-1).astype(np.float32)
            with torch.no_grad():
                logits, _ = m(torch.from_numpy(enc[None]))
                p_torch = torch.sigmoid(logits[0]).numpy()
            h = None
            max_diff = 0.0
            for i in range(len(seq)):
                p_np, h = ng.step(seq[i], h)
                max_diff = max(max_diff, abs(p_np - float(p_torch[i])))
            self.assertLess(max_diff, 1e-6)

    def test_shadow_pipeline_safety_gaps_resets_and_sha_tamper(self):
        models_dir = REPO_ROOT / "ML" / "models" / "hr09_ifw192s_v2"
        p_man = models_dir / "posture_rf_v2" / "manifest.json"
        t_man = models_dir / "temporal_rf_v2" / "manifest.json"
        if not (p_man.is_file() and t_man.is_file()):
            self.skipTest("HR-09 v2 exported models not yet built")

        # Tampered manifest SHA must raise ValueError
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            shutil.copy(p_man, td_p / "manifest.json")
            shutil.copy(p_man.parent / "weights.npz", td_p / "weights.npz")
            doc = json.loads((td_p / "manifest.json").read_text(encoding="utf-8"))
            doc["model_sha256"] = "0" * 64
            (td_p / "manifest.json").write_text(json.dumps(doc), encoding="utf-8")
            with self.assertRaises(ValueError):
                HR09ShadowPipeline(td_p / "manifest.json")

        pipe = HR09ShadowPipeline(p_man, t_man)
        rng = np.random.default_rng(5)
        standing = np.column_stack((
            rng.normal(2.2, 0.12, 300),
            rng.normal(0.5, 0.12, 300),
            rng.uniform(0.10, 1.75, 300),
            rng.uniform(20.0, 90.0, 300),
        )).astype(np.float32)

        r0 = pipe.step_track("t1", standing, 1.0, calibration_sha="c1", observed=True)
        self.assertFalse(r0["confirmed_enabled"])
        self.assertEqual(r0["semantic_truth"], "UNKNOWN")
        self.assertIn(r0["semantic_label"], ("upright", "sit_squat_bend", "low_on_floor", "none"))

        # Gap > 0.5 s resets track history cleanly without raising
        r_gap = pipe.step_track("t1", standing, 2.5, calibration_sha="c1", observed=True)
        self.assertFalse(r_gap["confirmed_enabled"])
        self.assertEqual(len(pipe._tracks["t1"].history), 1)

        # Calibration change resets history cleanly
        pipe.step_track("t1", standing, 2.6, calibration_sha="c2", observed=True)
        self.assertEqual(len(pipe._tracks["t1"].history), 1)

        # Unobserved / bad time / tiny cloud -> safe unknown
        r_unobs = pipe.step_track("t1", standing, 2.7, calibration_sha="c2", observed=False)
        self.assertEqual(r_unobs["semantic_label"], "unknown")
        r_bad_t = pipe.step_track("t1", standing, float("nan"), calibration_sha="c2", observed=True)
        self.assertEqual(r_bad_t["semantic_label"], "unknown")
        r_tiny = pipe.step_track("t1", standing[:3], 2.8, calibration_sha="c2", observed=True)
        self.assertEqual(r_tiny["semantic_label"], "unknown")

    def test_runtime_python38_ast_compatible_and_no_pc_ml_imports(self):
        rt_path = ML_SRC / "hr09_numpy_runtime.py"
        src = rt_path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(rt_path), feature_version=(3, 8))
        forbidden = {"sklearn", "torch", "joblib", "scipy", "cv2", "rospy"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(alias.name.split(".")[0], forbidden)
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertNotIn(node.module.split(".")[0], forbidden)

    def test_dataset_catalog_and_z_band_audit_integrity(self):
        cat_p = REPO_ROOT / "ML" / "data" / "hr09_ifw192s_v2" / "DATASET_CATALOG.json"
        if not cat_p.is_file():
            self.skipTest("HR-09 v2 dataset catalog not built")
        cat = json.loads(cat_p.read_text(encoding="utf-8"))
        self.assertEqual(cat["total_sessions"], 17)
        self.assertEqual(cat["total_frames"], 4748)
        self.assertTrue(cat["data_dir_read_only"])
        self.assertTrue(cat["all_z_band_consistent"])
        self.assertEqual(cat["frame_feature_sha256"], sha256_file(HUMAN_ML / "frame_feature.py"))
        # Verify causal window feature dim matches TEMPORAL_FEAT_NAMES
        kin = extract_frame_kinematics(np.random.default_rng(1).uniform(0, 1.7, (50, 3)))
        self.assertIsNotNone(kin)
        vec = compute_causal_window_features([dict(kin, t=1.0, p_low=0.1, p_upright=0.8, p_sit_squat=0.1)])
        self.assertEqual(len(vec), len(TEMPORAL_FEAT_NAMES))


if __name__ == "__main__":
    unittest.main()
