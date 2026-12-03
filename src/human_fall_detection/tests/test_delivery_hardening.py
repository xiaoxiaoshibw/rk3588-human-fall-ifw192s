"""Unit tests for production-hardening healthcheck and immutable deploy/rollback CLI."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = ROOT / "src" / "human_fall_detection" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import deploy_and_verify_release as deploy_cli  # noqa: E402
import prepare_range_service_bundle as bundle_cli  # noqa: E402
import range_service_healthcheck as health_cli  # noqa: E402


class DeliveryHardeningTests(unittest.TestCase):
    def test_evaluate_state_health_healthy_degraded_and_unhealthy(self):
        base = {
            "schema_version": 1,
            "kind": "target_state",
            "observability": "valid",
            "confirmed_enabled": False,
            "semantic": "unknown",
            "track_id": "g0_t0001",
            "fall_status": "upright",
            "acquisition": {"reason": "current_target"},
            "performance": {"service_compute_ms": 38.5, "local_age_ms": 42.0, "processed": 120},
            "service": {
                "releaseId": "rel_test",
                "computeOver500": 0,
                "sourceAgeOver500": 0,
                "overwrittenOverflow": 0,
                "discardedAfterInvalidation": 0,
                "processed": 120,
                "overwrittenCount": 0,
                "subscription": {"healthy": True},
            },
            "local_range": {
                "ground": {"refinementStage": "refined_plane", "offsetAvailable": True},
                "fallEvidence": {"missed_echo_state": None},
            },
        }
        r_ok = health_cli.evaluate_state_health(base, max_compute_ms=75.0)
        self.assertEqual(r_ok["status"], "HEALTHY")
        self.assertEqual(r_ok["errors"], [])
        self.assertEqual(r_ok["warnings"], [])

        # Over budget -> DEGRADED
        slow = json.loads(json.dumps(base))
        slow["performance"]["service_compute_ms"] = 88.2
        r_deg = health_cli.evaluate_state_health(slow, max_compute_ms=75.0)
        self.assertEqual(r_deg["status"], "DEGRADED")
        self.assertTrue(any("compute_ms_above_budget" in w for w in r_deg["warnings"]))

        # Invalid observability or semantic violation -> UNHEALTHY
        bad = json.loads(json.dumps(base))
        bad["confirmed_enabled"] = True
        bad["observability"] = "invalid"
        r_bad = health_cli.evaluate_state_health(bad)
        self.assertEqual(r_bad["status"], "UNHEALTHY")
        self.assertIn("semantic_violation_confirmed_enabled_not_false", r_bad["errors"])

    def test_bundle_stage_switch_and_lossless_rollback_end_to_end(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            tar_path = td_p / "bundle_v1.tar"
            built = bundle_cli.build(ROOT, tar_path)
            rel_id = built["release"]["release_id"]

            # 1. Verify tar in isolated temp dir (SHA256 + Py3.8 AST + isolated import)
            vt = deploy_cli.verify_tarball(tar_path, run_import_smoke=True)
            self.assertTrue(vt["verified"])
            self.assertEqual(vt["release_id"], rel_id)
            self.assertEqual(vt["isolated_import"], "passed")

            # 2. Stage release twice (idempotent, never corrupts)
            rel_root = td_p / "recognition_releases"
            st1 = deploy_cli.stage_release(tar_path, rel_root)
            self.assertEqual(st1["action"], "staged_new_release")
            st2 = deploy_cli.stage_release(tar_path, rel_root)
            self.assertEqual(st2["action"], "already_staged_verified")

            # 3. Healthcheck bundle directory directly
            hc = health_cli.verify_bundle_dir(st1["bundle_dir"])
            self.assertEqual(hc["status"], "HEALTHY")
            self.assertFalse(hc["confirmed_enabled"])

            # 4. Refuse touching protected 'current' symlink name
            with self.assertRaises(ValueError):
                deploy_cli.switch_active_pointer(rel_root, rel_id, td_p / "current")

            # 5. Switch between two release directories & lossless rollback
            fake_prev_id = "prev_release_placeholder"
            prev_bundle = rel_root / fake_prev_id / "bundle"
            # Stage same valid bundle under prev dir and update its RELEASE/MANIFEST consistently
            import shutil
            shutil.copytree(st1["bundle_dir"], prev_bundle)
            pointer = td_p / "active_recognition_release.json"
            s_prev = deploy_cli.switch_active_pointer(rel_root, fake_prev_id, pointer)
            self.assertEqual(s_prev["active_release_id"], fake_prev_id)
            s_new = deploy_cli.switch_active_pointer(rel_root, rel_id, pointer)
            self.assertEqual(s_new["active_release_id"], rel_id)
            self.assertEqual(s_new["previous_release_id"], fake_prev_id)

            s_rb = deploy_cli.rollback_active_pointer(rel_root, pointer)
            self.assertEqual(s_rb["active_release_id"], fake_prev_id)
            self.assertEqual(s_rb["previous_release_id"], rel_id)
            # Both release directories remain intact
            self.assertTrue((rel_root / rel_id / "bundle" / "MANIFEST.json").is_file())
            self.assertTrue((rel_root / fake_prev_id / "bundle" / "MANIFEST.json").is_file())


if __name__ == "__main__":
    unittest.main()
