"""Optional read-only pure-NumPy HR-09 v2 shadow posture & fall-candidate sidecar.

Strictly read-only on ML/ models and source; never writes model files, never mutates
C++17 fall_state / fall_reason / locked tracks, and preserves confirmed_enabled=False
and semantic_truth='UNKNOWN'. Python 3.8.10+ and NumPy 1.17.4+ compatible.
"""
import base64
from pathlib import Path
import sys
import threading
import time

import numpy as np


def _try_import_hr09_runtime(repo_root=None):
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
        from hr09_numpy_runtime import HR09ShadowPipeline  # noqa: E402
        return HR09ShadowPipeline, None
    except Exception as exc:
        return None, str(exc)


class HR09ShadowSidecar:
    """Thread-safe optional pure-NumPy posture + temporal fall shadow scorer."""

    def __init__(self, models_dir=None, *, enabled=True, repo_root=None):
        self._lock = threading.Lock()
        self._models_dir = Path(models_dir) if models_dir else None
        self._pipeline = None
        self._available = False
        self._enabled = False
        self._error = None
        self._last_ms = 0.0
        self._posture_sha = None
        self._temporal_sha = None
        self._posture_manifest_sha = None
        self._temporal_manifest_sha = None

        if self._models_dir is None:
            self._error = "models_dir_not_configured"
            return

        p_manifest = self._models_dir / "posture_rf_v2" / "manifest.json"
        t_manifest = self._models_dir / "temporal_rf_v2" / "manifest.json"
        if not p_manifest.is_file():
            self._error = "posture_manifest_not_found"
            return

        pipeline_cls, import_err = _try_import_hr09_runtime(repo_root=repo_root)
        if pipeline_cls is None:
            self._error = "hr09_runtime_unavailable: {}".format(import_err)
            return

        try:
            self._pipeline = pipeline_cls(
                p_manifest,
                t_manifest if t_manifest.is_file() else None,
                max_tracks=24,
            )
            self._available = True
            self._enabled = bool(enabled)
            self._posture_sha = self._pipeline.posture_manifest.get("model_sha256")
            self._posture_manifest_sha = self._pipeline.posture_manifest_sha
            if self._pipeline.temporal_manifest is not None:
                self._temporal_sha = self._pipeline.temporal_manifest.get("model_sha256")
                self._temporal_manifest_sha = self._pipeline.temporal_manifest_sha
        except Exception as exc:
            self._error = "hr09_load_failed: {}".format(exc)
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
            return self._enabled

    def reset(self):
        with self._lock:
            if self._pipeline is not None:
                self._pipeline.reset()
            self._last_ms = 0.0

    def annotate_tracks(self, tracks, stamp_s, calibration_sha="default", *, decoded_voxels=None):
        """Annotate locked track dicts in-place with shadow posture & temporal fall probabilities."""
        with self._lock:
            if not (self._available and self._enabled and self._pipeline is not None):
                self._last_ms = 0.0
                return self._status_locked()
            t0 = time.perf_counter()
            for tr in tracks:
                tid = tr.get("id")
                tid_key = str(tid)
                xyz = decoded_voxels.get(tid_key) if decoded_voxels is not None else None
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
                        float(stamp_s),
                        calibration_sha=str(calibration_sha or "default"),
                        observed=True,
                    )
                    tr["semantic_label"] = out.get("semantic_label")
                    tr["semantic_confidence"] = out.get("semantic_confidence")
                    tr["posture_probs"] = out.get("posture_probs")
                    tr["fall_event_prob"] = out.get("fall_event_prob")
                    tr["fall_candidate_state"] = out.get("fall_candidate_state")
                    tr["hr09_event_id"] = out.get("event_id")
                    tr["hr09_posture_label"] = out.get("semantic_label")
                    tr["hr09_posture_confidence"] = out.get("semantic_confidence")
                    tr["hr09_posture_probs"] = out.get("posture_probs")
                    tr["hr09_fall_event_prob"] = out.get("fall_event_prob")
                    tr["hr09_fall_candidate_state"] = out.get("fall_candidate_state")
                    tr["semantic_source"] = "hr09"
                except Exception:
                    # Shadow inference failure must never affect primary C++17 tracking output
                    continue
            self._last_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            return self._status_locked()

    def _status_locked(self):
        return {
            "available": self._available,
            "enabled": self._available and self._enabled,
            "shadow_ms": self._last_ms,
            "models_dir": str(self._models_dir) if self._models_dir else None,
            "posture_model_sha256": self._posture_sha,
            "temporal_model_sha256": self._temporal_sha,
            "posture_manifest_sha256": self._posture_manifest_sha,
            "temporal_manifest_sha256": self._temporal_manifest_sha,
            "error": self._error,
            "confirmed_enabled": False,
            "semantic_truth": "UNKNOWN",
            "note": "纯 NumPy HR-09 v2 影子候选，不改写 C++17 规则链",
        }

    def status_summary(self):
        with self._lock:
            return self._status_locked()
