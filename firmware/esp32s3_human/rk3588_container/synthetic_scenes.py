"""Synthetic 3D room & multi-person scene generators for RK3588 :8896 showcase and tests.

Caches the static room background (floor + walls + furniture) per (scene_kind, pitch_deg,
sensor_height_m) so per-frame generation only paints the dynamic 3D human silhouettes (~6x faster)
while preserving exact sensor-frame geometry and anti-ghost room corridors.

Python 3.8.10+ and NumPy 1.17.4+ compatible.
"""
from collections import OrderedDict
import math
import threading

import numpy as np

from pointcloud_grid import HUMAN_CELL_DTYPE

DEMO_CYCLE_FRAMES = 180

_CACHE_LOCK = threading.Lock()
_STATIC_ROOM_CACHE = OrderedDict()
_MAX_STATIC_CACHE = 16


def _w2s_arr(wx, wy, wz, cp, sp, sensor_height_m):
    dz = wz - sensor_height_m
    sx = cp * wx - sp * dz
    sy = wy
    sz = sp * wx + cp * dz
    return sx, sy, sz


def _paint_into(best_r, pts_x, pts_y, pts_z, rows, cols, wx, wy, wz, cp, sp, sensor_height_m):
    sx, sy, sz = _w2s_arr(wx, wy, wz, cp, sp, sensor_height_m)
    rng = np.sqrt(sx * sx + sy * sy + sz * sz)
    ok = (rows >= 0) & (rows < 192) & (cols >= 0) & (cols < 256) & (rng >= 0.4) & (rng <= 7.8)
    if not np.any(ok):
        return
    idx = rows[ok] * 256 + cols[ok]
    r_ok = rng[ok]
    better = r_ok < best_r[idx]
    idx_b = idx[better]
    best_r[idx_b] = r_ok[better]
    pts_x[idx_b] = sx[ok][better]
    pts_y[idx_b] = sy[ok][better]
    pts_z[idx_b] = sz[ok][better]


def _get_static_room_buffers(kind, pitch_deg, sensor_height_m):
    key = (str(kind), round(float(pitch_deg), 4), round(float(sensor_height_m), 4))
    with _CACHE_LOCK:
        cached = _STATIC_ROOM_CACHE.get(key)
        if cached is not None:
            _STATIC_ROOM_CACHE.move_to_end(key)
            return cached

    p = math.radians(float(pitch_deg))
    cp, sp = math.cos(p), math.sin(p)
    best_r = np.full(192 * 256, 1e9, dtype=np.float32)
    pts_x = np.zeros(192 * 256, dtype=np.float32)
    pts_y = np.zeros(192 * 256, dtype=np.float32)
    pts_z = np.zeros(192 * 256, dtype=np.float32)

    if kind == "crowd6":
        # 1. Wide room floor (cols 6..250)
        rr, cc = np.meshgrid(np.arange(124, 186, dtype=np.int32), np.arange(6, 250, dtype=np.int32), indexing="ij")
        fx = 1.15 + (186 - rr.ravel()) * 0.078
        fy = (128 - cc.ravel()) * 0.025
        fz = np.zeros_like(fx, dtype=np.float32)
        _paint_into(best_r, pts_x, pts_y, pts_z, rr.ravel(), cc.ravel(), fx.astype(np.float32), fy.astype(np.float32), fz, cp, sp, sensor_height_m)

        # 2. Back wall at x = 5.6 m
        rr, cc = np.meshgrid(np.arange(20, 126, dtype=np.int32), np.arange(10, 246, dtype=np.int32), indexing="ij")
        wx = np.full(rr.size, 5.6, dtype=np.float32)
        wy = (128 - cc.ravel()).astype(np.float32) * 0.025
        wz = (126 - rr.ravel()).astype(np.float32) * 0.023
        _paint_into(best_r, pts_x, pts_y, pts_z, rr.ravel(), cc.ravel(), wx, wy, wz, cp, sp, sensor_height_m)

        # 3. Left wall at y = +2.95 m
        rr, cc = np.meshgrid(np.arange(26, 126, dtype=np.int32), np.arange(4, 14, dtype=np.int32), indexing="ij")
        wx = (1.8 + (cc.ravel() - 4) * 0.36).astype(np.float32)
        wy = np.full(rr.size, 2.95, dtype=np.float32)
        wz = (126 - rr.ravel()).astype(np.float32) * 0.023
        _paint_into(best_r, pts_x, pts_y, pts_z, rr.ravel(), cc.ravel(), wx, wy, wz, cp, sp, sensor_height_m)

        # 4. Rear furniture counter at x = 4.65 m
        rr, cc = np.meshgrid(np.arange(92, 126, dtype=np.int32), np.arange(188, 232, dtype=np.int32), indexing="ij")
        wx = np.full(rr.size, 4.65, dtype=np.float32)
        wy = (-1.45 - (cc.ravel() - 188) * 0.022).astype(np.float32)
        wz = ((126 - rr.ravel()) * 0.023).astype(np.float32)
        _paint_into(best_r, pts_x, pts_y, pts_z, rr.ravel(), cc.ravel(), wx, wy, wz, cp, sp, sensor_height_m)
    else:
        # 1. Floor (rows 124..186, cols 16..240)
        rr, cc = np.meshgrid(np.arange(124, 186, dtype=np.int32), np.arange(16, 240, dtype=np.int32), indexing="ij")
        fx = 1.15 + (186 - rr.ravel()) * 0.075
        fy = (128 - cc.ravel()) * 0.024
        fz = np.zeros_like(fx, dtype=np.float32)
        _paint_into(best_r, pts_x, pts_y, pts_z, rr.ravel(), cc.ravel(), fx.astype(np.float32), fy.astype(np.float32), fz, cp, sp, sensor_height_m)

        # 2. Back wall at x = 5.4 m (rows 22..126, cols 20..236)
        rr, cc = np.meshgrid(np.arange(22, 126, dtype=np.int32), np.arange(20, 236, dtype=np.int32), indexing="ij")
        wx = np.full(rr.size, 5.4, dtype=np.float32)
        wy = (128 - cc.ravel()).astype(np.float32) * 0.025
        wz = (126 - rr.ravel()).astype(np.float32) * 0.023
        _paint_into(best_r, pts_x, pts_y, pts_z, rr.ravel(), cc.ravel(), wx, wy, wz, cp, sp, sensor_height_m)

        # 3. Left wall at y = +2.6 m (rows 28..126, cols 8..22)
        rr, cc = np.meshgrid(np.arange(28, 126, dtype=np.int32), np.arange(8, 22, dtype=np.int32), indexing="ij")
        wx = (1.8 + (cc.ravel() - 8) * 0.25).astype(np.float32)
        wy = np.full(rr.size, 2.6, dtype=np.float32)
        wz = (126 - rr.ravel()).astype(np.float32) * 0.023
        _paint_into(best_r, pts_x, pts_y, pts_z, rr.ravel(), cc.ravel(), wx, wy, wz, cp, sp, sensor_height_m)

        # 4. Furniture desk on right side (x in 3.6..4.4, y in -2.1..-1.1, z in 0.0..0.78)
        rr, cc = np.meshgrid(np.arange(92, 126, dtype=np.int32), np.arange(182, 222, dtype=np.int32), indexing="ij")
        wx = np.full(rr.size, 3.85, dtype=np.float32)
        wy = (-1.15 - (cc.ravel() - 182) * 0.024).astype(np.float32)
        wz = ((126 - rr.ravel()) * 0.023).astype(np.float32)
        _paint_into(best_r, pts_x, pts_y, pts_z, rr.ravel(), cc.ravel(), wx, wy, wz, cp, sp, sensor_height_m)

    entry = (best_r, pts_x, pts_y, pts_z, cp, sp)
    with _CACHE_LOCK:
        _STATIC_ROOM_CACHE[key] = entry
        while len(_STATIC_ROOM_CACHE) > _MAX_STATIC_CACHE:
            _STATIC_ROOM_CACHE.popitem(last=False)
    return entry


def _paint_people_and_pack(base_entry, people, sensor_height_m):
    base_r, base_x, base_y, base_z, cp, sp = base_entry
    best_r = base_r.copy()
    pts_x = base_x.copy()
    pts_y = base_y.copy()
    pts_z = base_z.copy()

    for px, py, pz0, pz1, hw in people:
        c_center = int(round(128 - py / 0.025))
        c_half = max(6, int(round(hw / 0.025)))
        r_bot = 123
        r_top = max(45, int(round(r_bot - (pz1 - pz0) / 0.032)))
        rr_p, cc_p = np.meshgrid(
            np.arange(r_top, r_bot + 1, dtype=np.int32),
            np.arange(c_center - c_half, c_center + c_half + 1, dtype=np.int32),
            indexing="ij",
        )
        frac_z = (r_bot - rr_p).astype(np.float32) / float(max(1, r_bot - r_top))
        frac_y = ((cc_p - (c_center - c_half)).astype(np.float32) / float(max(1, 2 * c_half))) * 2.0 - 1.0
        p_wz = pz0 + frac_z * (pz1 - pz0)
        p_wy = py + frac_y * hw
        p_wx = px - 0.10 * np.sqrt(np.maximum(0.0, 1.0 - frac_y * frac_y))
        _paint_into(
            best_r,
            pts_x,
            pts_y,
            pts_z,
            rr_p.ravel(),
            cc_p.ravel(),
            p_wx.ravel(),
            p_wy.ravel(),
            p_wz.ravel(),
            cp,
            sp,
            sensor_height_m,
        )

    valid = np.flatnonzero(best_r < 1e8)
    out = np.empty(len(valid), dtype=HUMAN_CELL_DTYPE)
    out["cell"] = valid.astype("<u2")
    out["range_mm"] = np.clip(np.rint(best_r[valid] * 1000.0), 1.0, 65535.0).astype("<u2")
    out["x"] = pts_x[valid]
    out["y"] = pts_y[valid]
    out["z"] = pts_z[valid]
    return out


def generate_synthetic_room_cells(frame_idx, pitch_deg=26.0, sensor_height_m=1.35):
    """Synthesize a realistic 3D room (floor + back/side walls + table) with 3 people (1 falls & recovers).

    Returns contiguous HUMAN_CELL_DTYPE array in sensor coordinates.
    """
    base = _get_static_room_buffers("room3", pitch_deg, sensor_height_m)
    t = frame_idx % DEMO_CYCLE_FRAMES
    people = []
    if t >= 15:
        u = t - 15
        p1_y = 1.15 - 0.55 * math.sin(u * 0.055)
        p1_x = 2.95 + 0.25 * math.cos(u * 0.04)
        p2_x = 2.65
        if u < 30:
            p2_y = -0.35 + min(0.45, u * 0.03)
            p2_ztop, p2_hw = 1.72, 0.24
        elif u < 36:
            frac = (u - 29) / 6.0
            p2_y = 0.10
            p2_ztop = 1.72 - frac * 1.36
            p2_hw = 0.24 + frac * 0.46
        elif u < 78:
            p2_y = 0.10
            p2_ztop, p2_hw = 0.36, 0.70
        elif u < 86:
            frac = (u - 77) / 8.0
            p2_y = 0.10
            p2_ztop = 0.36 + frac * 1.36
            p2_hw = 0.70 - frac * 0.46
        else:
            p2_y = 0.10 + 0.20 * math.sin((u - 86) * 0.06)
            p2_ztop, p2_hw = 1.72, 0.24
        p3_y = -1.15 + 0.45 * math.sin(u * 0.05 + 0.8)
        p3_x = 3.25 + 0.20 * math.cos(u * 0.045)

        people = [
            (p1_x, p1_y, 0.05, 1.74, 0.24),
            (p2_x, p2_y, 0.05, p2_ztop, p2_hw),
            (p3_x, p3_y, 0.05, 1.66, 0.23),
        ]
    return _paint_people_and_pack(base, people, sensor_height_m)


def generate_synthetic_crowd6_cells(frame_idx, pitch_deg=26.0, sensor_height_m=1.35):
    """Synthesize a wide 3D room with 6 concurrent people (1 falls & recovers, 1 squats/bends, 4 walk).

    Demonstrates C++17 >=6 concurrent human locking with stable IDs #1..#6, anti-adhesion separation,
    and anti-ghost room mapping.
    """
    base = _get_static_room_buffers("crowd6", pitch_deg, sensor_height_m)
    t = frame_idx % DEMO_CYCLE_FRAMES
    people = []
    if t >= 15:
        u = t - 15
        # Brisk forward/back walking along depth X inside 6 non-overlapping lateral lanes
        # so all 6 cross radial depth + horizontal displacement lock gates quickly as IDs #1..#6.
        p1_x = 3.15 + 0.50 * math.sin(u * 0.10 + 0.0)
        p1_y = 2.25 + 0.14 * math.sin(u * 0.08 + 0.4)

        # Person 2: left-center lane (walks in u=0..29, falls fast u=30..36, stays down -> FALL_SUSPECTED, recovers u=78..86)
        p2_y = 1.35
        if u < 30:
            p2_x = 3.25 - min(0.70, u * 0.032)
            p2_ztop, p2_hw = 1.72, 0.21
        elif u < 36:
            frac = (u - 29) / 6.0
            p2_x = 2.55
            p2_ztop = 1.72 - frac * 1.36
            p2_hw = 0.21 + frac * 0.34
        elif u < 78:
            p2_x = 2.55
            p2_ztop, p2_hw = 0.36, 0.55
        elif u < 86:
            frac = (u - 77) / 8.0
            p2_x = 2.55
            p2_ztop = 0.36 + frac * 1.36
            p2_hw = 0.55 - frac * 0.34
        else:
            p2_x = 2.55 + 0.45 * math.sin((u - 86) * 0.10)
            p2_ztop, p2_hw = 1.72, 0.21

        # Person 3: center-left lane (upright walker; initial phase 0.15 ensures steady entry velocity without reversal)
        p3_x = 3.10 + 0.52 * math.sin(u * 0.11 + 0.15)
        p3_y = 0.45 + 0.14 * math.sin(u * 0.09 + 0.35)

        # Person 4: center-right lane (walks in, bends/squats smoothly to 0.92m and rises, non-fall ADL)
        p4_y = -0.45
        if u < 40:
            p4_x = 3.30 - min(0.65, u * 0.030)
            p4_ztop, p4_hw = 1.68, 0.21
        elif u < 48:
            frac = (u - 39) / 8.0
            p4_x = 2.65
            p4_ztop, p4_hw = 1.68 - frac * 0.76, 0.21 + frac * 0.07
        elif u < 66:
            p4_x = 2.65
            p4_ztop, p4_hw = 0.92, 0.28
        elif u < 74:
            frac = (u - 65) / 8.0
            p4_x = 2.65
            p4_ztop, p4_hw = 0.92 + frac * 0.76, 0.28 - frac * 0.07
        else:
            p4_x = 2.65 + 0.45 * math.sin((u - 74) * 0.10)
            p4_ztop, p4_hw = 1.68, 0.21

        # Person 5: right-center lane (upright walker)
        p5_x = 3.25 + 0.50 * math.sin(u * 0.10 + 2.1)
        p5_y = -1.35 + 0.14 * math.sin(u * 0.08 + 2.4)

        # Person 6: far right lane (upright walker)
        p6_x = 2.95 + 0.50 * math.sin(u * 0.11 + 3.0)
        p6_y = -2.20 + 0.14 * math.sin(u * 0.09 + 0.8)

        people = [
            (p1_x, p1_y, 0.05, 1.76, 0.21),
            (p2_x, p2_y, 0.05, p2_ztop, p2_hw),
            (p3_x, p3_y, 0.05, 1.69, 0.21),
            (p4_x, p4_y, 0.05, p4_ztop, p4_hw),
            (p5_x, p5_y, 0.05, 1.64, 0.21),
            (p6_x, p6_y, 0.05, 1.73, 0.21),
        ]
    return _paint_people_and_pack(base, people, sensor_height_m)
