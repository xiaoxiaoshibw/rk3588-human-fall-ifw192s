"""Optional read-only pure-NumPy HR-10 3D skeleton (SKEL15) & action shadow sidecar.

Strictly read-only on ML/ models and source; never writes model files, never mutates
C++17 fall_state / fall_reason / locked tracks / bboxes, and preserves
confirmed_enabled=False, semantic_truth='UNKNOWN', real_human_mpjpe_mm='UNKNOWN'.
Python 3.8.10+ and NumPy 1.17.4+ compatible.
"""
import base64
from pathlib import Path
import sys
import threading
import time

import numpy as np


def find_default_hr10_models_dir(repo_root=None):
    """Locate default exported pure-NumPy HR-10 models dir if present (read-only)."""
    roots = []
    if repo_root is not None:
        roots.append(Path(repo_root))
    here = Path(__file__).resolve()
    for anc in here.parents:
        if (anc / "ML").is_dir():
            roots.append(anc)
            break
    for r in roots:
        for cand in (
            r / "ML" / "models" / "hr10_skeleton",
            r / "ML" / "models" / "hr10_skeleton" / "numpy_export",
        ):
            if (cand / "pose_s2_numpy" / "manifest.json").is_file():
                return cand
    return None


def _try_import_hr10_runtime(repo_root=None):
    candidates = []
    if repo_root is not None:
        candidates.append(Path(repo_root) / "ML" / "src")
    here = Path(__file__).resolve()
    for anc in here.parents:
        ml_src = anc / "ML" / "src"
        if ml_src.is_dir():
            candidates.append(ml_src)
            break
    for c in candidates:
        s = str(c)
        if c.is_dir() and s not in sys.path:
            sys.path.insert(0, s)
    try:
        from hr10_numpy_runtime import HR10ShadowPipeline  # noqa: E402
        from hr10_skel15 import validate_skeleton_3d  # noqa: E402
        return HR10ShadowPipeline, validate_skeleton_3d, None
    except Exception as exc:
        return None, None, str(exc)


class HR10ShadowSidecar:
    """Thread-safe optional pure-NumPy SKEL15 3D skeleton + Lite-STGCN action shadow sidecar."""

    def __init__(self, models_dir=None, *, enabled=True, repo_root=None, max_tracks=16):
        self._lock = threading.Lock()
        self._models_dir = Path(models_dir) if models_dir else None
        self._pipeline = None
        self._validate_skel = None
        self._available = False
        self._enabled = False
        self._error = None
        self._last_ms = 0.0
        self._active_ids = set()
        self._last_skeleton_count = 0
        self._pose_sha = None
        self._posture_sha = None
        self._action9_sha = None
        self._fall_sha = None

        if self._models_dir is None:
            self._error = "models_dir_not_configured"
            return

        pose_manifest = self._models_dir / "pose_s2_numpy" / "manifest.json"
        posture_manifest = self._models_dir / "posture4_stgcn_numpy" / "manifest.json"
        action9_manifest = self._models_dir / "action9_stgcn_numpy" / "manifest.json"
        fall_manifest = self._models_dir / "fall_stgcn_numpy" / "manifest.json"

        if not pose_manifest.is_file():
            self._error = "pose_manifest_not_found"
            return
        if not posture_manifest.is_file():
            self._error = "posture4_manifest_not_found"
            return

        pipeline_cls, validate_fn, import_err = _try_import_hr10_runtime(repo_root=repo_root)
        if pipeline_cls is None:
            self._error = "hr10_runtime_unavailable: {}".format(import_err)
            return

        try:
            self._pipeline = pipeline_cls(
                pose_manifest,
                posture_manifest,
                action9_manifest_path=action9_manifest if action9_manifest.is_file() else None,
                fall_manifest_path=fall_manifest if fall_manifest.is_file() else None,
                max_tracks=int(max_tracks),
            )
            self._validate_skel = validate_fn
            self._available = True
            self._enabled = bool(enabled)
            self._pose_sha = self._pipeline.pose_net.manifest.get("weights_sha256")
            self._posture_sha = self._pipeline.posture4_net.manifest.get("weights_sha256")
            if self._pipeline.action9_net is not None:
                self._action9_sha = self._pipeline.action9_net.manifest.get("weights_sha256")
            if self._pipeline.fall_net is not None:
                self._fall_sha = self._pipeline.fall_net.manifest.get("weights_sha256")
        except Exception as exc:
            self._error = "hr10_load_failed: {}".format(exc)
            self._pipeline = None
            self._available = False
            self._enabled = False

    @property
    def available(self):
        with self._lock:
            return self._available

    @property
    def enabled(self):
        with self._lock:
            return self._available and self._enabled

    def set_enabled(self, enabled):
        with self._lock:
            if not self._available:
                self._enabled = False
                return False
            self._enabled = bool(enabled)
            if self._pipeline is not None:
                self._pipeline.reset()
            self._active_ids.clear()
            self._last_ms = 0.0
            self._last_skeleton_count = 0
            return self._enabled

    def reset(self):
        with self._lock:
            if self._pipeline is not None:
                self._pipeline.reset()
            self._active_ids.clear()
            self._last_ms = 0.0
            self._last_skeleton_count = 0

    def annotate_tracks(
        self,
        tracks,
        stamp_s,
        *,
        fill_shared_semantic=False,
        fast_forward=False,
        decoded_voxels=None,
    ):
        """Annotate locked track dicts in-place with SKEL15 3D skeleton & shadow action outputs.

        Never modifies primary C++17 tracking fields (id, fall_state, fall_reason, bbox,
        world_xyz_m, voxels_ijk_b64). Resets disappeared track IDs immediately to prevent
        cross-frame ghosting.
        """
        with self._lock:
            if not (self._available and self._enabled and self._pipeline is not None):
                self._last_ms = 0.0
                self._last_skeleton_count = 0
                return self._status_locked()

            t0 = time.perf_counter()
            seen_ids = set()
            skel_cnt = 0
            ts_f = float(stamp_s)

            for tr in tracks:
                tid = str(tr.get("id"))
                xyz = decoded_voxels.get(tid) if decoded_voxels is not None else None
                if xyz is None:
                    b64 = tr.get("voxels_ijk_b64")
                    vcnt = int(tr.get("voxel_count", 0) or 0)
                    if not b64 or vcnt < 10:
                        continue
                    try:
                        raw = base64.b64decode(b64)
                        if len(raw) < 60:
                            continue
                        ijk = np.frombuffer(raw, dtype="<i2").reshape(-1, 3)
                        vs = float(tr.get("voxel_size_m", 0.05) or 0.05)
                        xyz = (ijk.astype(np.float32) + np.float32(0.5)) * np.float32(vs)
                    except Exception:
                        continue
                if len(xyz) < 10:
                    continue
                try:
                    out = self._pipeline.step_track(
                        tid,
                        xyz,
                        ts_f,
                        observed=True,
                        voxel_size_m=None,
                        run_classifiers=not fast_forward,
                        box_rc=tr.get("box"),
                        enable_fov_exit_guard=True,
                    )
                    if out is None:
                        continue
                    skel_3d = out.get("skeleton_3d")
                    if self._validate_skel is not None:
                        ok, _msg = self._validate_skel(skel_3d)
                        if not ok:
                            continue

                    joints_3d = out.get("joints_3d")
                    joint_vis = out.get("joint_vis")
                    joints_list = (
                        [[round(float(p[0]), 4), round(float(p[1]), 4), round(float(p[2]), 4)] for p in joints_3d]
                        if joints_3d is not None
                        else None
                    )
                    vis_list = (
                        [round(float(v), 3) for v in joint_vis]
                        if joint_vis is not None
                        else None
                    )
                    vis_mean = round(float(np.mean(joint_vis)), 3) if joint_vis is not None and len(joint_vis) else None

                    seen_ids.add(tid)
                    skel_cnt += 1

                    # Populate reserved skeleton_3d + dedicated HR-10 shadow fields only
                    tr["skeleton_3d"] = skel_3d
                    tr["skeleton_joints_3d"] = joints_list
                    tr["skeleton_joint_vis"] = vis_list
                    tr["hr10_height_m"] = out.get("height_m")
                    tr["hr10_height_locked"] = bool(out.get("height_locked", False))
                    tr["hr10_vis_mean"] = vis_mean
                    tr["hr10_posture_label"] = out.get("semantic_label")
                    tr["hr10_posture_confidence"] = out.get("semantic_confidence")
                    tr["hr10_posture_probs"] = out.get("posture_probs")
                    tr["hr10_action9_label"] = out.get("action9_label")
                    tr["hr10_fall_event_prob"] = out.get("fall_event_prob")
                    tr["hr10_fall_candidate_state"] = out.get("fall_candidate_state")
                    tr["hr10_fov_edge_truncated"] = bool(out.get("fov_edge_truncated", False))

                    if fill_shared_semantic or not tr.get("semantic_label"):
                        tr["semantic_label"] = out.get("semantic_label")
                        tr["semantic_confidence"] = out.get("semantic_confidence")
                        tr["posture_probs"] = out.get("posture_probs")
                        tr["fall_event_prob"] = out.get("fall_event_prob")
                        tr["fall_candidate_state"] = out.get("fall_candidate_state")
                        tr["semantic_source"] = "hr10"
                except Exception:
                    # Shadow inference failure must never affect primary C++17 tracking output
                    continue

            # Reset tracks that disappeared this frame so no stale skeleton memory lingers
            for gone in list(self._active_ids - seen_ids):
                try:
                    self._pipeline.step_track(gone, None, ts_f, observed=False)
                except Exception:
                    pass
            self._active_ids = seen_ids
            self._last_skeleton_count = skel_cnt
            self._last_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            return self._status_locked()

    def _status_locked(self):
        return {
            "available": self._available,
            "enabled": self._available and self._enabled,
            "shadow_ms": self._last_ms,
            "active_skeletons": self._last_skeleton_count,
            "models_dir": str(self._models_dir) if self._models_dir else None,
            "topology": "SKEL15 (15 joints / 14 bones / 28 vertices)",
            "pose_model_sha256": self._pose_sha,
            "posture4_model_sha256": self._posture_sha,
            "action9_model_sha256": self._action9_sha,
            "fall_model_sha256": self._fall_sha,
            "error": self._error,
            "confirmed_enabled": False,
            "semantic_truth": "UNKNOWN",
            "real_human_mpjpe_mm": "UNKNOWN",
            "rk3588_board_latency_ms": "UNKNOWN",
            "note": "纯 NumPy HR-10 SKEL15 3D 骨架记忆与动作影子，不改写 C++17 规则链",
        }

    def status_summary(self):
        with self._lock:
            return self._status_locked()
