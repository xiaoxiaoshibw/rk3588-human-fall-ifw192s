"""Static 3D environment voxel mapper with anti-ghosting, floor/wall/furniture layering, and persistence.

Strictly absorbs only non-dynamic measured cells (filtered by C++ tracker foreground/motion/owner
flags and conservative 3D track guard cylinders). Promotes voxels only after multi-frame temporal
occupancy and minimum hit count, ensuring walking humans are never baked into the static room map.

Python 3.8.10+ and NumPy 1.17.4+ compatible.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import threading
import time

import numpy as np

CLASS_FLOOR = 0
CLASS_WALL = 1
CLASS_FURNITURE = 2

_KEY_OFFSET = 32768
_MAX_COORD = 1024  # At 0.06m, covers +/-61.4m safely within int16


def _pack_keys(ijk):
    """Pack int16 (N, 3) coordinates into unique int64 keys."""
    x = ijk[:, 0].astype(np.int64) + _KEY_OFFSET
    y = ijk[:, 1].astype(np.int64) + _KEY_OFFSET
    z = ijk[:, 2].astype(np.int64) + _KEY_OFFSET
    return (x << 32) | (y << 16) | z


def _unpack_keys(keys):
    """Unpack int64 keys into int16 (N, 3) coordinates."""
    arr = np.asarray(keys, dtype=np.int64)
    if len(arr) == 0:
        return np.empty((0, 3), dtype="<i2")
    ix = ((arr >> 32) & 0xFFFF) - _KEY_OFFSET
    iy = ((arr >> 16) & 0xFFFF) - _KEY_OFFSET
    iz = (arr & 0xFFFF) - _KEY_OFFSET
    out = np.empty((len(arr), 3), dtype="<i2")
    out[:, 0] = ix
    out[:, 1] = iy
    out[:, 2] = iz
    return out


def classify_static_voxels(ijk, voxel_size_m, floor_tol_m=0.12, wall_min_z_m=1.50, wall_col_span_m=0.80):
    """Classify promoted static voxels into floor (0), wall (1), and furniture (2).

    Uses world z = (iz + 0.5) * voxel_size_m (floor at z = 0) and 2D (ix, iy) column
    continuity so full-height vertical walls stay cleanly labeled from floor to ceiling.
    """
    n = len(ijk)
    if n == 0:
        return np.empty(0, dtype=np.uint8)

    v = float(voxel_size_m)
    wz = (ijk[:, 2].astype(np.float32) + 0.5) * v
    classes = np.full(n, CLASS_FURNITURE, dtype=np.uint8)
    is_floor = (wz >= -floor_tol_m - 0.02) & (wz <= floor_tol_m)
    classes[is_floor] = CLASS_FLOOR

    non_floor_idx = np.flatnonzero(~is_floor)
    if len(non_floor_idx) == 0:
        return classes

    nf_ijk = ijk[non_floor_idx]
    nf_wz = wz[non_floor_idx]

    # Map (ix, iy) onto a compact 2D column grid for O(N) vectorized column max/min/count
    ix = nf_ijk[:, 0].astype(np.int32)
    iy = nf_ijk[:, 1].astype(np.int32)
    min_x = int(ix.min())
    min_y = int(iy.min())
    gx = ix - min_x
    gy = iy - min_y
    w_x = int(gx.max()) + 1
    w_y = int(gy.max()) + 1

    # Fallback directly to height threshold if sparse outliers create huge bounding box
    if w_x * w_y > 1_000_000:
        is_wall_nf = nf_wz >= wall_min_z_m
    else:
        flat_col = gx * w_y + gy
        n_cols = w_x * w_y
        col_max_z = np.full(n_cols, -1e9, dtype=np.float32)
        col_min_z = np.full(n_cols, 1e9, dtype=np.float32)
        col_cnt = np.bincount(flat_col, minlength=n_cols)
        np.maximum.at(col_max_z, flat_col, nf_wz)
        np.minimum.at(col_min_z, flat_col, nf_wz)

        col_wall_2d = (
            (col_cnt >= 4)
            & (col_max_z >= wall_min_z_m)
            & ((col_max_z - col_min_z) >= wall_col_span_m)
        ).reshape(w_x, w_y)

        # 3x3 morphological dilation in (ix, iy) so slanted/noisy wall edges remain classified as wall
        if w_x >= 3 and w_y >= 3:
            padded = np.pad(col_wall_2d, 1, mode="constant", constant_values=False)
            dilated = np.zeros_like(col_wall_2d)
            for dx in range(3):
                for dy in range(3):
                    dilated |= padded[dx : dx + w_x, dy : dy + w_y]
        else:
            dilated = col_wall_2d

        is_wall_nf = (nf_wz >= wall_min_z_m) | dilated[gx, gy]

    classes[non_floor_idx[is_wall_nf]] = CLASS_WALL
    return classes


class StaticEnvVoxelMapper:
    """Thread-safe temporal-occupancy 3D static environment voxel mapper with disk persistence."""

    def __init__(
        self,
        voxel_size_m=0.06,
        *,
        min_hits=8,
        min_occupancy=0.60,
        stale_ttl_frames=15,
        max_voxels=45000,
        max_candidates=120000,
        min_z_m=-0.16,
        max_z_m=3.40,
        save_dir=None,
    ):
        self.voxel_size_m = float(voxel_size_m)
        self.min_hits = int(min_hits)
        self.min_occupancy = float(min_occupancy)
        self.stale_ttl_frames = int(stale_ttl_frames)
        self.max_voxels = int(max_voxels)
        self.max_candidates = int(max_candidates)
        self.min_z_m = float(min_z_m)
        self.max_z_m = float(max_z_m)
        self.save_dir = Path(save_dir) if save_dir is not None else None

        self._lock = threading.Lock()
        self._promoted = set()
        self._cand_hits = {}
        self._cand_first = {}
        self._cand_last = {}

        self._frames_ingested = 0
        self._frozen = False
        self._converged = False
        self._loaded_from_disk = False
        self._map_version = 0
        self._pending_new_voxels = 0
        self._last_bump_frame = 0
        self._recent_promotions = 0
        self._plane_sha_bound = None
        self._last_plane = None
        self._saved_at_wall_s = None
        self._persisted_path = None

        # Cached serialized arrays rebuilt lazily when map_version changes
        self._cache_version = -1
        self._cached_ijk = np.empty((0, 3), dtype="<i2")
        self._cached_classes = np.empty(0, dtype=np.uint8)
        self._cached_ijk_b64 = ""
        self._cached_classes_b64 = ""
        self._cached_counts = {"total": 0, "floor": 0, "wall": 0, "furniture": 0}
        self._cached_bounds = {"min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0]}

    def rebuild(self, *, plane_sha=None):
        """Clear static voxels and candidates, unfreeze, and bump map_version."""
        with self._lock:
            self._promoted.clear()
            self._cand_hits.clear()
            self._cand_first.clear()
            self._cand_last.clear()
            self._frames_ingested = 0
            self._frozen = False
            self._converged = False
            self._loaded_from_disk = False
            self._pending_new_voxels = 0
            self._last_bump_frame = 0
            self._recent_promotions = 0
            self._plane_sha_bound = plane_sha
            self._map_version += 1
            return self._map_version

    def set_frozen(self, frozen=True):
        with self._lock:
            new_state = bool(frozen)
            if self._frozen != new_state:
                self._frozen = new_state
                if self._frozen and len(self._promoted) > 0:
                    self._converged = True
                if self._pending_new_voxels > 0:
                    self._pending_new_voxels = 0
                    self._map_version += 1
            return self._frozen

    def bind_plane_sha(self, plane_sha, plane_summary=None):
        with self._lock:
            self._plane_sha_bound = plane_sha
            if isinstance(plane_summary, dict):
                self._last_plane = dict(plane_summary)

    def on_plane_updated(self, plane_summary):
        """Bind or auto-rebuild when the ground plane transitions to a new refined plane."""
        if not isinstance(plane_summary, dict):
            return False
        stage = plane_summary.get("stage")
        sha = plane_summary.get("sha256")
        with self._lock:
            prev_plane = self._last_plane
            self._last_plane = dict(plane_summary)
            if self._frozen:
                return False
            if stage == "refined_plane" and sha != self._plane_sha_bound:
                # If loaded from disk and the live plane agrees within tolerance (<=2.5 deg, <=5 cm),
                # keep the persisted map without wiping!
                if self._loaded_from_disk and isinstance(prev_plane, dict):
                    n0 = prev_plane.get("normal")
                    o0 = prev_plane.get("offset_m")
                    n1 = plane_summary.get("normal")
                    o1 = plane_summary.get("offset_m")
                    if (
                        isinstance(n0, (list, tuple)) and len(n0) == 3
                        and isinstance(n1, (list, tuple)) and len(n1) == 3
                        and o0 is not None and o1 is not None
                    ):
                        dot = max(-1.0, min(1.0, float(n0[0]) * float(n1[0]) + float(n0[1]) * float(n1[1]) + float(n0[2]) * float(n1[2])))
                        ang_deg = float(np.degrees(np.arccos(dot)))
                        if ang_deg <= 2.5 and abs(float(o0) - float(o1)) <= 0.05:
                            self._plane_sha_bound = sha
                            return False
                self._promoted.clear()
                self._cand_hits.clear()
                self._cand_first.clear()
                self._cand_last.clear()
                self._frames_ingested = 0
                self._converged = False
                self._loaded_from_disk = False
                self._pending_new_voxels = 0
                self._last_bump_frame = 0
                self._recent_promotions = 0
                self._plane_sha_bound = sha
                self._map_version += 1
                return True
        return False

    def ingest_voxels(self, ijk_array, *, plane_summary=None):
        """Ingest one frame of deduplicated non-dynamic int16 (N, 3) static voxel coordinates."""
        if plane_summary is not None:
            self.on_plane_updated(plane_summary)

        with self._lock:
            if self._frozen:
                return {"ingested": 0, "promoted_now": 0, "map_version": self._map_version}

            self._frames_ingested += 1
            frame_idx = self._frames_ingested

            arr = np.asarray(ijk_array, dtype=np.int16)
            if arr.ndim != 2 or arr.shape[1] != 3 or len(arr) == 0:
                if frame_idx % 10 == 0:
                    self._prune_candidates_locked(frame_idx)
                return {"ingested": 0, "promoted_now": 0, "map_version": self._map_version}

            # Enforce physical z bounds and int16 range safety
            iz_lo = int(np.floor(self.min_z_m / self.voxel_size_m))
            iz_hi = int(np.ceil(self.max_z_m / self.voxel_size_m))
            mask = (
                (arr[:, 0] >= -_MAX_COORD) & (arr[:, 0] <= _MAX_COORD)
                & (arr[:, 1] >= -_MAX_COORD) & (arr[:, 1] <= _MAX_COORD)
                & (arr[:, 2] >= iz_lo) & (arr[:, 2] <= iz_hi)
            )
            arr = arr[mask]
            if len(arr) == 0:
                if frame_idx % 10 == 0:
                    self._prune_candidates_locked(frame_idx)
                return {"ingested": 0, "promoted_now": 0, "map_version": self._map_version}

            keys = _pack_keys(arr).tolist()
            promoted = self._promoted
            cand_hits = self._cand_hits
            cand_first = self._cand_first
            cand_last = self._cand_last
            min_hits = self.min_hits
            min_occ = self.min_occupancy
            max_voxels = self.max_voxels

            # Fast C-level set difference avoids iterating already-promoted steady-state voxels in Python
            # Always deduplicate within a frame even before any voxels are promoted.
            key_set = set(keys)
            unseen_keys = key_set.difference(promoted) if promoted else key_set
            promoted_now = 0
            for k in unseen_keys:
                h = cand_hits.get(k)
                if h is None:
                    cand_hits[k] = 1
                    cand_first[k] = frame_idx
                    cand_last[k] = frame_idx
                else:
                    h += 1
                    cand_hits[k] = h
                    cand_last[k] = frame_idx
                    if h >= min_hits:
                        span = frame_idx - cand_first[k] + 1
                        if span >= min_hits and (float(h) / float(span)) >= min_occ:
                            if len(promoted) < max_voxels:
                                promoted.add(k)
                                promoted_now += 1
                            del cand_hits[k]
                            del cand_first[k]
                            del cand_last[k]

            if frame_idx % 10 == 0 or len(cand_hits) > self.max_candidates:
                self._prune_candidates_locked(frame_idx)

            self._pending_new_voxels += promoted_now
            self._recent_promotions += promoted_now

            # Smart version bump throttling so clients pull /api/env_map only on meaningful growth
            frames_since_bump = frame_idx - self._last_bump_frame
            should_bump = False
            if self._pending_new_voxels > 0:
                if self._map_version <= 1 and len(promoted) >= 50:
                    should_bump = True
                elif not self._converged and frame_idx <= 45 and frames_since_bump >= 10 and self._pending_new_voxels >= 80:
                    should_bump = True
                elif self._pending_new_voxels >= 250:
                    should_bump = True
                elif frames_since_bump >= 40 and self._pending_new_voxels >= 60:
                    should_bump = True

            if should_bump:
                self._map_version += 1
                self._pending_new_voxels = 0
                self._last_bump_frame = frame_idx

            if frame_idx >= 25 and frame_idx % 10 == 0 and len(promoted) >= 150:
                growth_ratio = float(self._recent_promotions) / float(max(1, len(promoted)))
                plane_ok = self._last_plane is None or self._last_plane.get("stage") == "refined_plane"
                if plane_ok and growth_ratio < 0.04:
                    self._converged = True
                    if self._pending_new_voxels > 0:
                        self._map_version += 1
                        self._pending_new_voxels = 0
                        self._last_bump_frame = frame_idx
                self._recent_promotions = 0

            return {
                "ingested": len(keys),
                "promoted_now": promoted_now,
                "map_version": self._map_version,
            }

    @property
    def is_frozen(self):
        return self._frozen

    @property
    def is_converged(self):
        return self._converged

    def _prune_candidates_locked(self, frame_idx):
        ttl = self.stale_ttl_frames
        cand_last = self._cand_last
        cand_hits = self._cand_hits
        cand_first = self._cand_first
        stale = [k for k, last_f in cand_last.items() if frame_idx - last_f > ttl]
        for k in stale:
            del cand_last[k]
            del cand_hits[k]
            del cand_first[k]
        if len(cand_hits) > self.max_candidates:
            # Drop lowest-hit / oldest candidates to maintain strict bounded memory
            drop_n = len(cand_hits) - (self.max_candidates * 3) // 4
            order = sorted(cand_hits.keys(), key=lambda key: (cand_hits[key], cand_last[key]))
            for k in order[:drop_n]:
                del cand_last[k]
                del cand_hits[k]
                del cand_first[k]

    def _refresh_cache_locked(self):
        if self._cache_version == self._map_version:
            return
        if len(self._promoted) == 0:
            ijk = np.empty((0, 3), dtype="<i2")
            classes = np.empty(0, dtype=np.uint8)
        else:
            keys_sorted = np.fromiter(self._promoted, dtype=np.int64, count=len(self._promoted))
            keys_sorted.sort()
            ijk = _unpack_keys(keys_sorted)
            classes = classify_static_voxels(ijk, self.voxel_size_m)

        self._cached_ijk = ijk
        self._cached_classes = classes
        self._cached_ijk_b64 = base64.b64encode(ijk.tobytes()).decode("ascii") if len(ijk) else ""
        self._cached_classes_b64 = base64.b64encode(classes.tobytes()).decode("ascii") if len(classes) else ""
        n_floor = int((classes == CLASS_FLOOR).sum()) if len(classes) else 0
        n_wall = int((classes == CLASS_WALL).sum()) if len(classes) else 0
        n_furn = int((classes == CLASS_FURNITURE).sum()) if len(classes) else 0
        self._cached_counts = {
            "total": int(len(ijk)),
            "floor": n_floor,
            "wall": n_wall,
            "furniture": n_furn,
        }
        if len(ijk) > 0:
            vmin = (ijk.min(axis=0).astype(np.float64) * self.voxel_size_m).tolist()
            vmax = ((ijk.max(axis=0).astype(np.float64) + 1.0) * self.voxel_size_m).tolist()
            self._cached_bounds = {
                "min": [round(x, 3) for x in vmin],
                "max": [round(x, 3) for x in vmax],
            }
        else:
            self._cached_bounds = {"min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0]}
        self._cache_version = self._map_version

    def status_summary(self):
        """Lightweight metadata included in SSE frames & /healthz.

        Refreshes cached class counts only when map_version actually incremented (rare),
        keeping hot-path cost O(1) while guaranteeing floor + wall + furniture == total.
        """
        with self._lock:
            if self._cache_version != self._map_version:
                self._refresh_cache_locked()
            counts = dict(self._cached_counts)
            return {
                "map_version": self._map_version,
                "voxel_size_m": self.voxel_size_m,
                "frozen": self._frozen,
                "converged": self._converged,
                "loaded_from_disk": self._loaded_from_disk,
                "frames_ingested": self._frames_ingested,
                "candidate_voxels": len(self._cand_hits),
                "promoted_total": len(self._promoted),
                "pending_promoted": self._pending_new_voxels,
                "counts": counts,
                "bounds_m": {
                    "min": list(self._cached_bounds["min"]),
                    "max": list(self._cached_bounds["max"]),
                },
                "saved_at_wall_s": self._saved_at_wall_s,
            }

    def get_map_payload(self, *, since_version=None, plane_summary=None):
        """Return compact quantized voxel package for GET /api/env_map."""
        with self._lock:
            # Flush any pending promoted voxels on explicit client fetch if version hasn't bumped yet
            if self._pending_new_voxels > 0 and self._map_version == 0 and len(self._promoted) > 0:
                self._map_version += 1
                self._pending_new_voxels = 0
            self._refresh_cache_locked()
            plane = dict(plane_summary) if plane_summary is not None else (
                dict(self._last_plane) if self._last_plane is not None else None
            )
            stats = {
                "map_version": self._map_version,
                "voxel_size_m": self.voxel_size_m,
                "frozen": self._frozen,
                "converged": self._converged,
                "loaded_from_disk": self._loaded_from_disk,
                "frames_ingested": self._frames_ingested,
                "candidate_voxels": len(self._cand_hits),
                "counts": dict(self._cached_counts),
                "bounds_m": {
                    "min": list(self._cached_bounds["min"]),
                    "max": list(self._cached_bounds["max"]),
                },
                "saved_at_wall_s": self._saved_at_wall_s,
                "persisted_path": self._persisted_path,
            }
            if since_version is not None and int(since_version) == self._map_version:
                return {
                    "ok": True,
                    "unchanged": True,
                    "map_version": self._map_version,
                    "plane": plane,
                    "stats": stats,
                    "semantic_truth": "UNKNOWN",
                }
            return {
                "ok": True,
                "unchanged": False,
                "map_version": self._map_version,
                "voxel_size_m": self.voxel_size_m,
                "encoding": "int16_le_base64+uint8_base64",
                "ijk_b64": self._cached_ijk_b64,
                "classes_b64": self._cached_classes_b64,
                "plane": plane,
                "stats": stats,
                "semantic_truth": "UNKNOWN",
            }

    def get_promoted_world_centers(self):
        """Return (N, 3) float32 world centers and uint8 classes of promoted static voxels."""
        with self._lock:
            self._refresh_cache_locked()
            if len(self._cached_ijk) == 0:
                return np.empty((0, 3), dtype=np.float32), np.empty(0, dtype=np.uint8)
            centers = (self._cached_ijk.astype(np.float32) + 0.5) * np.float32(self.voxel_size_m)
            return centers.copy(), self._cached_classes.copy()

    def save(self, *, save_dir=None, plane_summary=None):
        """Persist static voxel map atomically to container-independent volume."""
        target_dir = Path(save_dir) if save_dir is not None else self.save_dir
        if target_dir is None:
            raise ValueError("No save_dir configured for StaticEnvVoxelMapper")
        target_dir.mkdir(parents=True, exist_ok=True)

        with self._lock:
            if self._pending_new_voxels > 0:
                self._map_version += 1
                self._pending_new_voxels = 0
            self._refresh_cache_locked()
            ijk = self._cached_ijk.copy()
            classes = self._cached_classes.copy()
            counts = dict(self._cached_counts)
            bounds = {
                "min": list(self._cached_bounds["min"]),
                "max": list(self._cached_bounds["max"]),
            }
            plane = dict(plane_summary) if plane_summary is not None else (
                dict(self._last_plane) if self._last_plane is not None else None
            )
            frames_ingested = self._frames_ingested
            map_version = self._map_version
            frozen = self._frozen

        npz_path = target_dir / "static_env_map.npz"
        meta_path = target_dir / "static_env_map.meta.json"
        tmp_npz = target_dir / "static_env_map.tmp.npz"
        tmp_meta = target_dir / "static_env_map.meta.tmp.json"

        with tmp_npz.open("wb") as fh:
            np.savez_compressed(fh, ijk=ijk, classes=classes)
        npz_bytes = tmp_npz.read_bytes()
        npz_sha256 = hashlib.sha256(npz_bytes).hexdigest()
        os.replace(str(tmp_npz), str(npz_path))

        saved_at = round(time.time(), 3)
        meta = {
            "schema": "static_env_voxel_map_v1",
            "voxel_size_m": self.voxel_size_m,
            "map_version": map_version,
            "frozen": frozen,
            "frames_ingested": frames_ingested,
            "counts": counts,
            "bounds_m": bounds,
            "plane": plane,
            "saved_at_wall_s": saved_at,
            "npz_file": npz_path.name,
            "npz_bytes": len(npz_bytes),
            "npz_sha256": npz_sha256,
            "semantic_truth": "UNKNOWN",
        }
        tmp_meta.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(str(tmp_meta), str(meta_path))

        with self._lock:
            self._saved_at_wall_s = saved_at
            self._persisted_path = str(npz_path)

        return {
            "ok": True,
            "path": str(npz_path),
            "meta_path": str(meta_path),
            "bytes": len(npz_bytes),
            "sha256": npz_sha256,
            "map_version": map_version,
            "counts": counts,
            "saved_at_wall_s": saved_at,
        }

    def load(self, *, save_dir=None):
        """Auto-load persisted static voxel map from disk if present and valid."""
        target_dir = Path(save_dir) if save_dir is not None else self.save_dir
        if target_dir is None:
            return None
        npz_path = target_dir / "static_env_map.npz"
        meta_path = target_dir / "static_env_map.meta.json"
        if not npz_path.is_file() or not meta_path.is_file():
            return None

        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("schema") != "static_env_voxel_map_v1":
            return None
        saved_v = float(meta.get("voxel_size_m", 0.0))
        if abs(saved_v - self.voxel_size_m) > 1e-6:
            return None
        expected_sha = meta.get("npz_sha256")
        raw_bytes = npz_path.read_bytes()
        if expected_sha and hashlib.sha256(raw_bytes).hexdigest() != expected_sha:
            return None

        with np.load(str(npz_path)) as data:
            ijk = np.asarray(data["ijk"], dtype="<i2")
            if ijk.ndim != 2 or ijk.shape[1] != 3:
                return None
            if len(ijk) > self.max_voxels:
                ijk = ijk[: self.max_voxels]

        keys = _pack_keys(ijk).tolist() if len(ijk) else []
        plane = meta.get("plane")
        with self._lock:
            self._promoted = set(keys)
            self._cand_hits.clear()
            self._cand_first.clear()
            self._cand_last.clear()
            self._frames_ingested = int(meta.get("frames_ingested", 0))
            self._frozen = bool(meta.get("frozen", False))
            self._converged = len(self._promoted) > 0
            self._loaded_from_disk = True
            self._pending_new_voxels = 0
            self._last_plane = dict(plane) if isinstance(plane, dict) else None
            self._plane_sha_bound = plane.get("sha256") if isinstance(plane, dict) else None
            self._saved_at_wall_s = meta.get("saved_at_wall_s")
            self._persisted_path = str(npz_path)
            self._map_version = max(1, self._map_version + 1)
            self._refresh_cache_locked()
            return {
                "ok": True,
                "path": str(npz_path),
                "voxel_count": len(self._promoted),
                "plane": dict(self._last_plane) if self._last_plane is not None else None,
                "map_version": self._map_version,
            }
