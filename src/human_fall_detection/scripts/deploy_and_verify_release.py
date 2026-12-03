#!/usr/bin/env python3
"""Immutable recognition release verifier, stager, and lossless rollback tool.

Python 3.8.10 + stdlib only. Strictly scoped to recognition bundles:
  - NEVER touches data/, captures/, shared 'current' symlink, driver, foxglove, or network.
  - NEVER deletes previous releases (preserves instant lossless rollback).
"""

import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile


def _safe_extract_tar(tar_path, dest_dir):
    dest = Path(dest_dir).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(str(tar_path), "r:*") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                raise ValueError("unexpected non-file tar member: " + member.name)
            rel = Path(member.name)
            if rel.is_absolute() or ".." in rel.parts:
                raise ValueError("unsafe tar path: " + member.name)
            target = (dest / rel).resolve()
            if dest not in target.parents:
                raise ValueError("tar path escapes destination: " + member.name)
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(member)
            if src is None:
                raise ValueError("cannot read tar member: " + member.name)
            target.write_bytes(src.read())
    return dest


def verify_unpacked_bundle(bundle_dir, *, run_import_smoke=True):
    """Verify MANIFEST SHA256, RELEASE metadata, Python 3.8 AST, and isolated import."""
    root = Path(bundle_dir).resolve()
    manifest = json.loads((root / "MANIFEST.json").read_text(encoding="utf-8"))
    release = json.loads((root / "RELEASE.json").read_text(encoding="utf-8"))

    verified = 0
    py_ast_ok = 0
    for rel, info in sorted(manifest.items()):
        fp = root / rel
        if not fp.is_file():
            raise ValueError("missing bundle file: " + rel)
        raw = fp.read_bytes()
        if len(raw) != int(info["bytes"]):
            raise ValueError("byte length mismatch for " + rel)
        digest = hashlib.sha256(raw).hexdigest()
        if digest != info["sha256"]:
            raise ValueError("sha256 mismatch for " + rel)
        verified += 1
        if rel.endswith(".py"):
            ast.parse(raw.decode("utf-8"), filename=rel, feature_version=(3, 8))
            py_ast_ok += 1

    calc_id = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode("utf-8")).hexdigest()
    if release.get("release_id") != calc_id:
        raise ValueError("release_id does not match MANIFEST digest")
    if release.get("confirmed_enabled") is not False:
        raise ValueError("confirmed_enabled must be false")

    import_check = "skipped"
    if run_import_smoke:
        smoke_code = (
            "import sys; sys.path.insert(0, sys.argv[1]); "
            "from core.range_engine import RangeEngine; "
            "from core.range_service import RangeService; "
            "from core.instant_tracker import InstantHumanTracker; "
            "from core.silent_ground_refiner import SilentGroundRefiner; "
            "from core.range_image import ScanGrid; "
            "print('ISOLATED_IMPORT_OK')"
        )
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        proc = subprocess.run(
            [sys.executable, "-B", "-S" if False else "-I", "-c", smoke_code,
             str(root / "src" / "human_fall_detection")],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            check=False,
        )
        if proc.returncode != 0 or b"ISOLATED_IMPORT_OK" not in proc.stdout:
            raise RuntimeError(
                "isolated import failed: " + proc.stderr.decode("utf-8", errors="replace")
            )
        import_check = "passed"

    return {
        "verified": True,
        "bundle_dir": str(root),
        "release_id": release["release_id"],
        "files_verified": verified,
        "py38_ast_checked": py_ast_ok,
        "confirmed_enabled": release["confirmed_enabled"],
        "isolated_import": import_check,
    }


def verify_tarball(tar_path, *, run_import_smoke=True):
    tar_p = Path(tar_path).resolve()
    tar_sha = hashlib.sha256(tar_p.read_bytes()).hexdigest()
    with tempfile.TemporaryDirectory(prefix="range_bundle_verify_") as td:
        unpacked = _safe_extract_tar(tar_p, Path(td) / "bundle")
        res = verify_unpacked_bundle(unpacked, run_import_smoke=run_import_smoke)
        res["tar_path"] = str(tar_p)
        res["tar_sha256"] = tar_sha
        res["tar_bytes"] = tar_p.stat().st_size
        return res


def stage_release(tar_path, releases_root):
    """Unpack verified immutable tarball into <releases_root>/<release_id>/bundle."""
    tar_p = Path(tar_path).resolve()
    root = Path(releases_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="stage_tmp_", dir=str(root)) as td:
        tmp_bundle = _safe_extract_tar(tar_p, Path(td) / "bundle")
        info = verify_unpacked_bundle(tmp_bundle, run_import_smoke=False)
        rel_id = info["release_id"]
        target_release = root / rel_id
        target_bundle = target_release / "bundle"
        if target_bundle.exists():
            existing = verify_unpacked_bundle(target_bundle, run_import_smoke=False)
            if existing["release_id"] != rel_id:
                raise RuntimeError("existing release directory corrupted: " + str(target_bundle))
            return {
                "action": "already_staged_verified",
                "release_id": rel_id,
                "bundle_dir": str(target_bundle),
                "files_verified": existing["files_verified"],
            }
        target_release.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tmp_bundle), str(target_bundle))
        verified = verify_unpacked_bundle(target_bundle, run_import_smoke=False)
        return {
            "action": "staged_new_release",
            "release_id": rel_id,
            "bundle_dir": str(target_bundle),
            "files_verified": verified["files_verified"],
        }


def switch_active_pointer(releases_root, release_id, pointer_file):
    """Record active/previous recognition release pointer without touching shared 'current'."""
    root = Path(releases_root).resolve()
    pointer = Path(pointer_file).resolve()
    if pointer.name == "current":
        raise ValueError("refusing to touch protected 'current' path; use a dedicated recognition pointer")
    target_bundle = root / release_id / "bundle"
    if not target_bundle.is_dir():
        raise ValueError("target release bundle not found: " + str(target_bundle))
    verify_unpacked_bundle(target_bundle, run_import_smoke=False)

    previous_id = None
    if pointer.is_file():
        try:
            old = json.loads(pointer.read_text(encoding="utf-8"))
            if old.get("active_release_id") != release_id:
                previous_id = old.get("active_release_id")
            else:
                previous_id = old.get("previous_release_id")
        except (ValueError, OSError):
            previous_id = None

    state = {
        "active_release_id": release_id,
        "active_bundle_dir": str(target_bundle),
        "previous_release_id": previous_id,
    }
    tmp = pointer.with_suffix(pointer.suffix + ".tmp")
    pointer.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(str(tmp), str(pointer))
    return state


def rollback_active_pointer(releases_root, pointer_file):
    """Atomically roll back dedicated recognition pointer to previous_release_id."""
    pointer = Path(pointer_file).resolve()
    if not pointer.is_file():
        raise ValueError("pointer file not found: " + str(pointer))
    cur = json.loads(pointer.read_text(encoding="utf-8"))
    prev_id = cur.get("previous_release_id")
    if not prev_id:
        raise ValueError("no previous_release_id recorded for rollback")
    return switch_active_pointer(releases_root, prev_id, pointer)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_vt = sub.add_parser("verify-tar")
    p_vt.add_argument("--tar", type=Path, required=True)
    p_vt.add_argument("--no-import-smoke", action="store_true")

    p_st = sub.add_parser("stage")
    p_st.add_argument("--tar", type=Path, required=True)
    p_st.add_argument("--releases-root", type=Path, required=True)

    p_sw = sub.add_parser("switch")
    p_sw.add_argument("--releases-root", type=Path, required=True)
    p_sw.add_argument("--release-id", required=True)
    p_sw.add_argument("--pointer", type=Path, required=True)

    p_rb = sub.add_parser("rollback")
    p_rb.add_argument("--releases-root", type=Path, required=True)
    p_rb.add_argument("--pointer", type=Path, required=True)

    args = parser.parse_args(argv)
    if args.cmd == "verify-tar":
        res = verify_tarball(args.tar, run_import_smoke=not args.no_import_smoke)
    elif args.cmd == "stage":
        res = stage_release(args.tar, args.releases_root)
    elif args.cmd == "switch":
        res = switch_active_pointer(args.releases_root, args.release_id, args.pointer)
    else:
        res = rollback_active_pointer(args.releases_root, args.pointer)

    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
