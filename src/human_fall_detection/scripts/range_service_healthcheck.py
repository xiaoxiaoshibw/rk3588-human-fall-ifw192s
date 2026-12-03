#!/usr/bin/env python3
"""Board-side & offline health self-check CLI for range_service_node.py.

Python 3.8.10 + stdlib only (no third-party dependencies). Read-only.
Supports:
  1. --check-bundle <dir>   Verify MANIFEST.json SHA256/bytes, RELEASE.json, Python 3.8 AST.
  2. --check-file <path>    Evaluate a saved /single_target_live/state JSON snapshot.
  3. --check-ros            Verify single publisher on /single_target_live/state + live freshness.
"""

import argparse
import ast
import hashlib
import json
import math
from pathlib import Path
import sys
import time


EXIT_HEALTHY = 0
EXIT_UNHEALTHY = 1
EXIT_DEGRADED = 2


def verify_bundle_dir(bundle_dir):
    """Verify immutable recognition bundle integrity (MANIFEST SHA256 + RELEASE + Py3.8 AST)."""
    root = Path(bundle_dir).resolve()
    errors = []
    warnings = []
    manifest_path = root / "MANIFEST.json"
    release_path = root / "RELEASE.json"
    if not manifest_path.is_file():
        errors.append("missing_manifest_json")
    if not release_path.is_file():
        errors.append("missing_release_json")
    if errors:
        return {
            "status": "UNHEALTHY",
            "bundle_dir": str(root),
            "errors": errors,
            "warnings": warnings,
        }

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    release = json.loads(release_path.read_text(encoding="utf-8"))

    py_checked = 0
    files_verified = 0
    for rel, info in sorted(manifest.items()):
        fp = root / rel
        if not fp.is_file():
            errors.append("missing_file:" + rel)
            continue
        raw = fp.read_bytes()
        if len(raw) != int(info.get("bytes", -1)):
            errors.append("size_mismatch:" + rel)
            continue
        digest = hashlib.sha256(raw).hexdigest()
        if digest != info.get("sha256"):
            errors.append("sha256_mismatch:" + rel)
            continue
        files_verified += 1
        if rel.endswith(".py"):
            try:
                ast.parse(raw.decode("utf-8"), filename=rel, feature_version=(3, 8))
                py_checked += 1
            except SyntaxError as exc:
                errors.append("py38_syntax_error:%s:%s" % (rel, exc))

    expected_release_id = hashlib.sha256(
        json.dumps(manifest, sort_keys=True).encode("utf-8")
    ).hexdigest()
    if release.get("release_id") != expected_release_id:
        errors.append("release_id_mismatch")
    if release.get("confirmed_enabled") is not False:
        errors.append("confirmed_enabled_must_be_false")
    if release.get("canonical_state_topic") != "/single_target_live/state":
        warnings.append("non_canonical_state_topic:" + str(release.get("canonical_state_topic")))

    status = "UNHEALTHY" if errors else ("DEGRADED" if warnings else "HEALTHY")
    return {
        "status": status,
        "bundle_dir": str(root),
        "release_id": release.get("release_id"),
        "files_verified": files_verified,
        "py38_ast_checked": py_checked,
        "confirmed_enabled": release.get("confirmed_enabled"),
        "errors": errors,
        "warnings": warnings,
    }


def evaluate_state_health(payload, *, max_compute_ms=75.0, max_local_age_ms=500.0):
    """Evaluate a decoded /single_target_live/state JSON dictionary.

    Returns a structured report with status in ('HEALTHY', 'DEGRADED', 'UNHEALTHY').
    """
    errors = []
    warnings = []
    if not isinstance(payload, dict):
        return {"status": "UNHEALTHY", "errors": ["payload_not_dict"], "warnings": []}

    if payload.get("schema_version") != 1 or payload.get("kind") != "target_state":
        errors.append("unexpected_schema_or_kind")
    if payload.get("confirmed_enabled") is not False:
        errors.append("semantic_violation_confirmed_enabled_not_false")
    if payload.get("semantic") != "unknown":
        warnings.append("unexpected_semantic:" + str(payload.get("semantic")))

    obs = payload.get("observability")
    acq_reason = (payload.get("acquisition") or {}).get("reason")
    if obs != "valid":
        errors.append("observability_not_valid:" + str(obs) + ":" + str(acq_reason))

    perf = payload.get("performance") or {}
    svc = payload.get("service") or {}
    lr = payload.get("local_range") or {}
    gr = lr.get("ground") or {}
    fe = lr.get("fallEvidence") or {}

    compute_ms = perf.get("service_compute_ms")
    if compute_ms is None:
        compute_ms = perf.get("process_ms")
    local_age_ms = perf.get("local_age_ms")

    if compute_ms is not None:
        if not math.isfinite(float(compute_ms)):
            errors.append("nonfinite_compute_ms")
        elif float(compute_ms) > float(max_compute_ms):
            warnings.append("compute_ms_above_budget:%.1f>%.1f" % (float(compute_ms), float(max_compute_ms)))
    if local_age_ms is not None and math.isfinite(float(local_age_ms)):
        if float(local_age_ms) > float(max_local_age_ms):
            errors.append("local_age_over_ttl:%.1f" % float(local_age_ms))

    if int(svc.get("computeOver500", 0) or 0) > 0:
        warnings.append("service_compute_over_500:%d" % int(svc["computeOver500"]))
    if int(svc.get("sourceAgeOver500", 0) or 0) > 0:
        warnings.append("service_source_age_over_500:%d" % int(svc["sourceAgeOver500"]))
    if int(svc.get("overwrittenOverflow", 0) or 0) > 0:
        warnings.append("service_overwritten_overflow:%d" % int(svc["overwrittenOverflow"]))
    if int(svc.get("discardedAfterInvalidation", 0) or 0) > 0:
        warnings.append("discarded_after_invalidation:%d" % int(svc["discardedAfterInvalidation"]))

    sub_health = svc.get("subscription") or {}
    if sub_health and sub_health.get("healthy") is False:
        errors.append("subscription_unhealthy:" + str(sub_health.get("reason")))

    ground_stage = gr.get("refinementStage") or ("bound" if gr.get("available") else "unavailable")
    if ground_stage == "gravity_only":
        warnings.append("ground_still_refining")

    status = "UNHEALTHY" if errors else ("DEGRADED" if warnings else "HEALTHY")
    return {
        "status": status,
        "release_id": svc.get("releaseId"),
        "observability": obs,
        "acquisition_reason": acq_reason,
        "track_id": payload.get("track_id"),
        "fall_status": payload.get("fall_status"),
        "missed_echo_state": fe.get("missed_echo_state"),
        "ground_stage": ground_stage,
        "ground_offset_available": gr.get("offsetAvailable"),
        "service_compute_ms": None if compute_ms is None else round(float(compute_ms), 2),
        "local_age_ms": None if local_age_ms is None else round(float(local_age_ms), 2),
        "processed": svc.get("processed", perf.get("processed")),
        "overwritten_count": svc.get("overwrittenCount"),
        "confirmed_enabled": payload.get("confirmed_enabled"),
        "semantic": payload.get("semantic"),
        "errors": errors,
        "warnings": warnings,
    }


def check_live_ros(state_topic="/single_target_live/state", timeout_s=3.0, max_compute_ms=75.0):
    """Read-only ROS1 probe: verifies single publisher + receives one fresh state message."""
    import rosgraph
    import rospy
    from std_msgs.msg import String

    master = rosgraph.Master("/range_service_healthcheck")
    publishers = master.getSystemState()[0]
    pubs = []
    for topic, names in publishers:
        if topic == state_topic:
            pubs = list(names)
            break
    if len(pubs) == 0:
        return {
            "status": "UNHEALTHY",
            "state_topic": state_topic,
            "publishers": pubs,
            "errors": ["no_publisher_on_state_topic"],
            "warnings": [],
        }
    if len(pubs) > 1:
        return {
            "status": "UNHEALTHY",
            "state_topic": state_topic,
            "publishers": pubs,
            "errors": ["multiple_publishers_violation:" + ",".join(pubs)],
            "warnings": [],
        }

    rospy.init_node("range_service_healthcheck_probe", anonymous=True, disable_signals=True)
    t0 = time.monotonic()
    try:
        msg = rospy.wait_for_message(state_topic, String, timeout=float(timeout_s))
    except Exception as exc:  # noqa: BLE001
        return {
            "status": "UNHEALTHY",
            "state_topic": state_topic,
            "publishers": pubs,
            "errors": ["wait_for_message_timeout:" + str(exc)],
            "warnings": [],
        }
    wait_ms = (time.monotonic() - t0) * 1000.0
    payload = json.loads(msg.data)
    report = evaluate_state_health(payload, max_compute_ms=max_compute_ms)
    report["state_topic"] = state_topic
    report["publishers"] = pubs
    report["probe_wait_ms"] = round(wait_ms, 2)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check-bundle", type=Path, help="verify immutable bundle directory")
    mode.add_argument("--check-file", type=Path, help="evaluate saved target_state JSON file")
    mode.add_argument("--check-ros", action="store_true", help="probe live ROS1 /single_target_live/state")
    parser.add_argument("--state-topic", default="/single_target_live/state")
    parser.add_argument("--timeout", type=float, default=3.0)
    parser.add_argument("--max-compute-ms", type=float, default=75.0)
    parser.add_argument("--strict-degraded", action="store_true",
                        help="exit non-zero (2) when DEGRADED as well as UNHEALTHY")
    args = parser.parse_args(argv)

    if args.check_bundle is not None:
        report = verify_bundle_dir(args.check_bundle)
    elif args.check_file is not None:
        payload = json.loads(args.check_file.read_text(encoding="utf-8"))
        report = evaluate_state_health(payload, max_compute_ms=args.max_compute_ms)
    else:
        report = check_live_ros(
            state_topic=args.state_topic,
            timeout_s=args.timeout,
            max_compute_ms=args.max_compute_ms,
        )

    print(json.dumps(report, indent=2, ensure_ascii=False))
    if report["status"] == "UNHEALTHY":
        return EXIT_UNHEALTHY
    if report["status"] == "DEGRADED" and args.strict_degraded:
        return EXIT_DEGRADED
    return EXIT_HEALTHY


if __name__ == "__main__":
    sys.exit(main())
