# -*- coding: utf-8 -*-
"""HR-09 read-only 17-session visual & geometric audit.

Strictly read-only on data/ and captures/. Writes contact sheets and traces only
under the caller-specified output directory (e.g. docs/evidence/...).
"""
from __future__ import annotations

import argparse
from bisect import bisect_left
import hashlib
import io
import json
import math
from pathlib import Path
import sys
import time

import numpy as np
from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parents[2]
HF_DIR = REPO_ROOT / "src" / "human_fall_detection"
STUDIO_DIR = REPO_ROOT / "pc_apps" / "lidar_studio"
for _p in (str(HF_DIR), str(STUDIO_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.capture_input import ROW_DTYPE  # noqa: E402
from core.instant_tracker import InstantHumanTracker  # noqa: E402
from core.range_engine import _display_basis  # noqa: E402
from core.range_image import ScanGrid  # noqa: E402
from core.silent_ground_refiner import GravityUpEstimator, SilentGroundRefiner  # noqa: E402
from replay_source import get_shared_grid  # noqa: E402

SESSIONS_ROOT = REPO_ROOT / "data" / "sessions"

STANDARD_SESSIONS = [
    "cap_20261013_082623",
    "cap_20261013_082717",
    "cap_20261013_082829",
    "cap_20261013_082906",
    "cap_20261013_083044",
    "cap_20261013_083120",
    "cap_20261013_083218",
    "cap_20261013_083254",
    "cap_20261015_224823",
    "cap_20261017_113516",
    "cap_20261018_110029",
    "cap_20261023_221125",
    "cap_20261028_houdao",
    "cap_20261028_huanmandiedao",
    "cap_20261028_jixiedaiwanyao",
    "cap_20261028_qiandao",
]
HOLDOUT_NO_META = "cap_20261017_141348"
ALL_17_SESSIONS = STANDARD_SESSIONS + [HOLDOUT_NO_META]


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def reconstruct_141348_boundaries(points_path: Path) -> list[dict]:
    """Read-only frame boundary reconstruction from ring wraps & point timestamps."""
    mm = np.memmap(points_path, dtype=ROW_DTYPE, mode="r")
    n = len(mm)
    rings = mm["ring"].astype(np.int32)
    rdrop = np.flatnonzero(rings[1:] < rings[:-1] - 100) + 1
    starts = np.r_[0, rdrop]
    ends = np.r_[rdrop, n]
    frames = []
    prev_t = None
    for idx, (s, e) in enumerate(zip(starts.tolist(), ends.tolist())):
        cnt = e - s
        if cnt < 1000:
            continue
        ts_slice = mm["timestamp"][s:e].astype(np.float64)
        finite_ts = ts_slice[np.isfinite(ts_slice) & (ts_slice > 0)]
        t_frame = float(np.median(finite_ts)) if len(finite_ts) else (0.0 if prev_t is None else prev_t + 0.104)
        if prev_t is not None and t_frame <= prev_t:
            t_frame = prev_t + 0.103664
        prev_t = t_frame
        sec = int(t_frame)
        nsec = int(round((t_frame - sec) * 1e9))
        if nsec >= 1_000_000_000:
            sec += 1
            nsec -= 1_000_000_000
        frames.append({
            "seq": idx + 1,
            "offset_points": s,
            "count_points": cnt,
            "stamp_sec": sec,
            "stamp_nanosec": nsec,
        })
    del mm
    return frames


def load_session_descriptor(sid: str, sessions_root: Path = SESSIONS_ROOT) -> dict:
    sdir = sessions_root / sid
    meta_p = sdir / "meta.json"
    pts_p = sdir / "points.bin"
    if not pts_p.is_file():
        raise FileNotFoundError(f"Missing points.bin in {sdir}")
    if meta_p.is_file():
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
        frames = meta["frames"]
        meta_sha = file_sha256(meta_p)
        name = str(meta.get("name") or "")
        reconstructed = False
    elif sid == HOLDOUT_NO_META:
        frames = reconstruct_141348_boundaries(pts_p)
        meta_sha = None
        name = "holdout_no_meta_reconstructed"
        reconstructed = True
    else:
        raise FileNotFoundError(f"Missing meta.json in {sdir}")

    return {
        "sid": sid,
        "session_dir": sdir,
        "meta_path": meta_p if meta_p.is_file() else None,
        "points_path": pts_p,
        "meta_sha256": meta_sha,
        "points_sha256": file_sha256(pts_p),
        "name": name,
        "frames": frames,
        "reconstructed": reconstructed,
        "has_camera": (sdir / "camera.mjpeg").is_file() and (sdir / "camera_frames.jsonl").is_file(),
    }


def _load_camera_rows(sdir: Path) -> tuple[list[dict], list[int]]:
    idx_p = sdir / "camera_frames.jsonl"
    rows, times = [], []
    with idx_p.open("r", encoding="utf-8") as fp:
        for line in fp:
            if not line.strip():
                continue
            r = json.loads(line)
            rows.append(r)
            times.append(int(r["recv_unix_ns"]))
    return rows, times


def render_camera_contact_sheet(desc: dict, frame_indices: list[int], traces: list[dict], out_path: Path, cols: int = 4) -> None:
    sdir = desc["session_dir"]
    rows, times_ns = _load_camera_rows(sdir)
    frames = desc["frames"]
    tile_w, tile_h = 360, 224
    nrows = math.ceil(len(frame_indices) / cols)
    canvas = Image.new("RGB", (cols * tile_w, nrows * tile_h), (18, 22, 28))
    draw = ImageDraw.Draw(canvas)
    with (sdir / "camera.mjpeg").open("rb") as cam_f:
        for k, fi in enumerate(frame_indices):
            f = frames[fi]
            bag_t = f.get("bag_time_sec")
            if bag_t is not None:
                target_ns = round(float(bag_t) * 1_000_000_000)
                at = bisect_left(times_ns, target_ns)
                choices = [i for i in (at - 1, at) if 0 <= i < len(times_ns)]
                ci = min(choices, key=lambda i: abs(times_ns[i] - target_ns))
                delta_ms = (times_ns[ci] - target_ns) / 1e6
            else:
                ci = min(len(rows) - 1, int(round(fi * (len(rows) - 1) / max(1, len(frames) - 1))))
                delta_ms = float("nan")
            r = rows[ci]
            cam_f.seek(r["offset"])
            jpg = cam_f.read(r["length"])
            im = Image.open(io.BytesIO(jpg)).convert("RGB")
            im = im.resize((tile_w, tile_h - 24), Image.BILINEAR)
            gx = (k % cols) * tile_w
            gy = (k // cols) * tile_h
            canvas.paste(im, (gx, gy + 24))
            tr = traces[fi]
            st = tr["fall_status"] if tr["locked"] else "UNLOCK"
            h_txt = f"h={tr['target_z_p95']:.2f}" if tr["target_z_p95"] is not None else (
                f"fg={tr['fg_z_p95']:.2f}" if tr["fg_z_p95"] is not None else "empty"
            )
            lbl = f"f{fi:03d} ({tr['t_rel_s']:.1f}s) {st[:7]} {h_txt} dt={delta_ms:+.0f}ms"
            draw.rectangle([gx, gy, gx + tile_w, gy + 24], fill=(15, 23, 38))
            draw.text((gx + 6, gy + 5), lbl, fill=(235, 245, 255))
    canvas.save(out_path)


def _tint_z(z: np.ndarray) -> np.ndarray:
    rgb = np.zeros((len(z), 3), dtype=np.uint8)
    m0 = z < 0.15
    m1 = (z >= 0.15) & (z < 0.60)
    m2 = (z >= 0.60) & (z < 1.20)
    m3 = (z >= 1.20) & (z < 1.80)
    m4 = z >= 1.80
    rgb[m0] = (40, 58, 86)
    rgb[m1] = (56, 198, 235)
    rgb[m2] = (86, 226, 130)
    rgb[m3] = (242, 222, 86)
    rgb[m4] = (246, 102, 78)
    return rgb


def render_lidar_sheet(
    desc: dict,
    mm: np.memmap,
    basis: np.ndarray,
    offset_m: float,
    fg_masks: dict[int, np.ndarray],
    traces: list[dict],
    frame_indices: list[int],
    out_path: Path,
) -> None:
    """Render 2x4 leveled top+side LiDAR panels + bottom timeline strip."""
    cols, rows_n = 4, 2
    pw, ph_top, ph_side, hdr = 300, 220, 90, 22
    panel_h = hdr + ph_top + 4 + ph_side
    timeline_h = 150
    W = cols * pw
    H = rows_n * panel_h + timeline_h
    canvas = Image.new("RGB", (W, H), (14, 18, 24))
    draw = ImageDraw.Draw(canvas)

    frames = desc["frames"]
    x0, x1 = 0.0, 6.2
    y0, y1 = -2.2, 6.2
    z0, z1 = -0.2, 2.2

    for k, fi in enumerate(frame_indices[: cols * rows_n]):
        f = frames[fi]
        seg = mm[f["offset_points"] : f["offset_points"] + f["count_points"]]
        xyz = np.column_stack((seg["x"], seg["y"], seg["z"])).astype(np.float64)
        valid = np.isfinite(xyz).all(axis=1) & (np.abs(xyz).sum(axis=1) > 1e-6)
        xyz_v = xyz[valid]
        lev = xyz_v @ basis.T
        lev[:, 2] += offset_m

        gx0 = (k % cols) * pw
        gy0 = (k // cols) * panel_h
        arr = np.full((ph_top + 4 + ph_side, pw, 3), (18, 23, 31), dtype=np.uint8)

        sx = pw / (x1 - x0)
        sy = ph_top / (y1 - y0)
        for xm in range(0, 7):
            px = int((xm - x0) * sx)
            if 0 <= px < pw:
                arr[:ph_top, px] = (32, 39, 50)
        for ym in range(-2, 7):
            py = ph_top - 1 - int((ym - y0) * sy)
            if 0 <= py < ph_top:
                arr[py, :] = (32, 39, 50)

        step = max(1, len(lev) // 16000)
        sub = lev[::step]
        px = ((sub[:, 0] - x0) * sx).astype(np.int32)
        py = (ph_top - 1 - (sub[:, 1] - y0) * sy).astype(np.int32)
        ok = (px >= 0) & (px < pw) & (py >= 0) & (py < ph_top)
        arr[py[ok], px[ok]] = (58, 70, 88)

        sz = ph_side / (z1 - z0)
        sy0 = ph_top + 4
        for zm in (0.0, 0.5, 1.0, 1.5, 2.0):
            pz = sy0 + ph_side - 1 - int((zm - z0) * sz)
            if sy0 <= pz < sy0 + ph_side:
                arr[pz, :] = (65, 72, 85) if zm == 0.0 else (30, 36, 46)
        pz_bg = sy0 + ph_side - 1 - ((sub[:, 2] - z0) * sz).astype(np.int32)
        ok_s = (px >= 0) & (px < pw) & (pz_bg >= sy0) & (pz_bg < sy0 + ph_side)
        arr[pz_bg[ok_s], px[ok_s]] = (58, 70, 88)

        fg_idx = fg_masks.get(fi)
        if fg_idx is not None and len(fg_idx) > 0:
            fg_pts = xyz[fg_idx] @ basis.T
            fg_pts[:, 2] += offset_m
            order = np.argsort(fg_pts[:, 2])
            fg_pts = fg_pts[order]
            cols_rgb = _tint_z(fg_pts[:, 2])
            fpx = ((fg_pts[:, 0] - x0) * sx).astype(np.int32)
            fpy = (ph_top - 1 - (fg_pts[:, 1] - y0) * sy).astype(np.int32)
            ok_f = (fpx >= 0) & (fpx < pw) & (fpy >= 0) & (fpy < ph_top)
            arr[fpy[ok_f], fpx[ok_f]] = cols_rgb[ok_f]
            fpz = sy0 + ph_side - 1 - ((fg_pts[:, 2] - z0) * sz).astype(np.int32)
            ok_fs = (fpx >= 0) & (fpx < pw) & (fpz >= sy0) & (fpz < sy0 + ph_side)
            arr[fpz[ok_fs], fpx[ok_fs]] = cols_rgb[ok_fs]

        canvas.paste(Image.fromarray(arr), (gx0, gy0 + hdr))
        tr = traces[fi]
        draw.rectangle([gx0, gy0, gx0 + pw - 1, gy0 + hdr], fill=(12, 20, 34))
        fz = tr["fg_z_p95"] if tr["fg_z_p95"] is not None else 0.0
        tz = tr["target_z_p95"] if tr["target_z_p95"] is not None else 0.0
        lbl = f"f{fi:03d} {tr['t_rel_s']:.1f}s fg={tr['fg_pts']}({fz:.2f}) tk={tr['target_pts']}({tz:.2f})"
        draw.text((gx0 + 4, gy0 + 4), lbl, fill=(235, 244, 255))

    ty0 = rows_n * panel_h
    draw.rectangle([0, ty0, W, H], fill=(11, 15, 22))
    n = len(traces)
    pad_x, pad_y = 50, 22
    plot_w = W - 2 * pad_x
    plot_h = timeline_h - pad_y - 24
    title = f"{desc['sid']}  f={n}  (cyan=offline_fg_z95, yellow=causal_target_z95, red=causal_fall_suspected)"
    draw.text((pad_x, ty0 + 4), title, fill=(230, 240, 255))
    for zm in (0.0, 0.5, 1.0, 1.5, 2.0):
        yy = ty0 + pad_y + plot_h - int((zm / 2.2) * plot_h)
        draw.line([(pad_x, yy), (pad_x + plot_w, yy)], fill=(36, 44, 58), width=1)
        draw.text((6, yy - 6), f"{zm:.1f}m", fill=(150, 165, 185))

    prev_fg = None
    prev_tk = None
    for i, tr in enumerate(traces):
        xx = pad_x + int(i * plot_w / max(1, n - 1))
        if tr["fall_status"] in ("FALL_SUSPECTED", "suspected"):
            draw.line([(xx, ty0 + pad_y), (xx, ty0 + pad_y + plot_h)], fill=(95, 26, 36), width=2)
        if tr["fg_z_p95"] is not None:
            yy = ty0 + pad_y + plot_h - int(min(2.2, max(0.0, tr["fg_z_p95"])) / 2.2 * plot_h)
            if prev_fg is not None:
                draw.line([prev_fg, (xx, yy)], fill=(64, 214, 245), width=2)
            prev_fg = (xx, yy)
        else:
            prev_fg = None
        if tr["target_z_p95"] is not None:
            yy = ty0 + pad_y + plot_h - int(min(2.2, max(0.0, tr["target_z_p95"])) / 2.2 * plot_h)
            if prev_tk is not None:
                draw.line([prev_tk, (xx, yy)], fill=(250, 215, 72), width=2)
            prev_tk = (xx, yy)
        else:
            prev_tk = None

    for tick in range(0, n, max(1, n // 10)):
        xx = pad_x + int(tick * plot_w / max(1, n - 1))
        draw.text((xx - 10, H - 16), f"f{tick}", fill=(165, 180, 200))

    canvas.save(out_path)


def audit_single_session(desc: dict, grid: ScanGrid, out_dir: Path) -> dict:
    sid = desc["sid"]
    frames = desc["frames"]
    n_frames = len(frames)
    mm = np.memmap(desc["points_path"], dtype=ROW_DTYPE, mode="r")

    grav = GravityUpEstimator(dict(mount_pitch_deg=26.0, mount_roll_deg=0.0))
    refiner = SilentGroundRefiner(grav, frame_id="innolidar")
    tracker = InstantHumanTracker(shape=grid.shape, gravity_up=refiner.normal, diagnostics=False)

    sample_step = max(1, n_frames // 45)
    bg_samples = []
    per_frame_cache = []
    t0 = None

    for fi, f in enumerate(frames):
        seg = mm[f["offset_points"] : f["offset_points"] + f["count_points"]]
        stamp = float(f["stamp_sec"]) + float(f["stamp_nanosec"]) * 1e-9
        if t0 is None:
            t0 = stamp
        rframe = grid.decode(seg, (sid, grid.sha256), compute_aux=False)
        out = tracker.step(
            rframe,
            stamp,
            fi,
            gravity_up=refiner.normal,
            ground_offset_m=refiner.offset_m,
        )
        for fh, fu, fv in out["foot_observations"]:
            refiner.observe_upright_foot(fh, fu, fv)
        if refiner.is_check_due():
            smask = out["static_mask"]
            srows = rframe.source_rows[smask]
            static_xyz = rframe.xyz[srows] if len(srows) else None
        else:
            static_xyz = None
        if refiner.observe_frame(static_xyz):
            tracker.set_gravity_up(refiner.normal)

        rec = out["tracking"]
        trows = np.asarray(rec["target_source_rows"], dtype=np.int64)
        locked = bool(rec["target_track_id"] is not None)
        fall_st = str(out["fall_status"])

        rmap = np.where(rframe.valid, rframe.range_m, 0.0).astype(np.float32)
        if fi % sample_step == 0:
            bg_samples.append(rmap)
        per_frame_cache.append((stamp - t0, locked, fall_st, trows, rmap, rframe.source_rows))

    g_st = refiner.status_dict(sid)
    normal = np.asarray(refiner.normal, dtype=np.float64)
    offset_m = float(refiner.offset_m) if refiner.offset_m is not None else 1.35
    plane_stage = str(g_st.get("refinementStage") or "nominal")
    plane_rms = g_st.get("rmsM")
    basis = _display_basis(normal)
    assert basis is not None

    # Offline static range envelope (90th pct of valid positive range across session)
    stack = np.stack(bg_samples, axis=0)
    pos_mask = stack > 0.1
    valid_cnt = pos_mask.sum(axis=0)
    masked = np.where(pos_mask, stack, -1.0)
    masked.sort(axis=0)
    S = stack.shape[0]
    idx90 = np.clip(S - 1 - np.maximum(0, (valid_cnt * 0.10).astype(np.int32)), 0, S - 1)
    rr, cc = np.indices(stack.shape[1:])
    bg_range = np.where(valid_cnt >= 3, masked[idx90, rr, cc], 0.0)

    traces = []
    fg_masks_for_sheet = {}
    pick_indices = sorted(set(int(round(i * (n_frames - 1) / 7)) for i in range(8))) if n_frames >= 8 else list(range(n_frames))
    pick_set = set(pick_indices)

    for fi, f in enumerate(frames):
        t_rel, locked, fall_st, trows, rmap, srows_grid = per_frame_cache[fi]
        seg = mm[f["offset_points"] : f["offset_points"] + f["count_points"]]
        xyz = np.column_stack((seg["x"], seg["y"], seg["z"])).astype(np.float64)

        trows = trows[(trows >= 0) & (trows < len(xyz))]
        target_stats = dict(target_pts=int(len(trows)), target_z_min=None, target_z_p50=None, target_z_p95=None, target_z_max=None, target_cx=None, target_cy=None)
        if len(trows) >= 10:
            tlev = xyz[trows] @ basis.T
            tlev[:, 2] += offset_m
            target_stats = dict(
                target_pts=int(len(trows)),
                target_z_min=round(float(np.percentile(tlev[:, 2], 5)), 3),
                target_z_p50=round(float(np.percentile(tlev[:, 2], 50)), 3),
                target_z_p95=round(float(np.percentile(tlev[:, 2], 95)), 3),
                target_z_max=round(float(np.max(tlev[:, 2])), 3),
                target_cx=round(float(np.median(tlev[:, 0])), 3),
                target_cy=round(float(np.median(tlev[:, 1])), 3),
            )

        fg_pix = (rmap > 0.35) & (bg_range > 0.35) & ((bg_range - rmap) > 0.22)
        fg_rows = srows_grid[fg_pix]
        fg_rows = fg_rows[(fg_rows >= 0) & (fg_rows < len(xyz))]
        fg_stats = dict(fg_pts=0, fg_z_min=None, fg_z_p50=None, fg_z_p95=None, fg_z_max=None, fg_cx=None, fg_cy=None, fg_r90=None)
        if len(fg_rows) > 0:
            flev = xyz[fg_rows] @ basis.T
            flev[:, 2] += offset_m
            keep = (flev[:, 2] >= 0.05) & (flev[:, 2] <= 2.35) & (flev[:, 0] >= 0.4) & (flev[:, 0] <= 7.0)
            fg_rows_k = fg_rows[keep]
            flev_k = flev[keep]
            if len(flev_k) >= 35:
                cx = float(np.median(flev_k[:, 0]))
                cy = float(np.median(flev_k[:, 1]))
                dxy = np.hypot(flev_k[:, 0] - cx, flev_k[:, 1] - cy)
                in_c = dxy <= 1.25
                if int(in_c.sum()) >= 30:
                    flev_c = flev_k[in_c]
                    fg_rows_c = fg_rows_k[in_c]
                    cx2 = float(np.median(flev_c[:, 0]))
                    cy2 = float(np.median(flev_c[:, 1]))
                    r90 = float(np.percentile(np.hypot(flev_c[:, 0] - cx2, flev_c[:, 1] - cy2), 90))
                    fg_stats = dict(
                        fg_pts=int(len(flev_c)),
                        fg_z_min=round(float(np.percentile(flev_c[:, 2], 5)), 3),
                        fg_z_p50=round(float(np.percentile(flev_c[:, 2], 50)), 3),
                        fg_z_p95=round(float(np.percentile(flev_c[:, 2], 95)), 3),
                        fg_z_max=round(float(np.max(flev_c[:, 2])), 3),
                        fg_cx=round(cx2, 3),
                        fg_cy=round(cy2, 3),
                        fg_r90=round(r90, 3),
                    )
                    if fi in pick_set:
                        fg_masks_for_sheet[fi] = fg_rows_c

        traces.append({
            "frame": fi,
            "t_rel_s": round(float(t_rel), 3),
            "locked": locked,
            "fall_status": fall_st,
            **target_stats,
            **fg_stats,
        })

    render_lidar_sheet(desc, mm, basis, offset_m, fg_masks_for_sheet, traces, pick_indices, out_dir / f"lidar_{sid}.png")

    if desc["has_camera"]:
        cam_picks = sorted(set(int(round(i * (n_frames - 1) / 15)) for i in range(16))) if n_frames >= 16 else list(range(n_frames))
        render_camera_contact_sheet(desc, cam_picks, traces, out_dir / f"cam_{sid}.png", cols=4)

    del mm

    fg_active_frames = [t["frame"] for t in traces if t["fg_pts"] >= 60]
    locked_frames = [t["frame"] for t in traces if t["locked"]]
    susp_frames = [t["frame"] for t in traces if t["fall_status"] in ("FALL_SUSPECTED", "suspected")]
    fg_z95_vals = [t["fg_z_p95"] for t in traces if t["fg_pts"] >= 60 and t["fg_z_p95"] is not None]
    trk_z95_vals = [t["target_z_p95"] for t in traces if t["locked"] and t["target_z_p95"] is not None]

    return {
        "sid": sid,
        "name": desc["name"],
        "reconstructed": desc["reconstructed"],
        "has_camera": desc["has_camera"],
        "meta_sha256": desc["meta_sha256"],
        "points_sha256": desc["points_sha256"],
        "frames": n_frames,
        "duration_s": round(float(traces[-1]["t_rel_s"]) if traces else 0.0, 2),
        "plane": {
            "stage": plane_stage,
            "normal": [round(float(x), 6) for x in normal],
            "offset_m": round(float(offset_m), 5),
            "rms_m": round(float(plane_rms), 5) if plane_rms is not None else None,
        },
        "summary": {
            "fg_active_frames": len(fg_active_frames),
            "fg_active_ratio": round(len(fg_active_frames) / max(1, n_frames), 3),
            "fg_z95_min_med_max": (
                [round(min(fg_z95_vals), 3), round(float(np.median(fg_z95_vals)), 3), round(max(fg_z95_vals), 3)]
                if fg_z95_vals else None
            ),
            "locked_frames": len(locked_frames),
            "first_lock": locked_frames[0] if locked_frames else None,
            "last_lock": locked_frames[-1] if locked_frames else None,
            "trk_z95_min_med_max": (
                [round(min(trk_z95_vals), 3), round(float(np.median(trk_z95_vals)), 3), round(max(trk_z95_vals), 3)]
                if trk_z95_vals else None
            ),
            "suspected_frames": len(susp_frames),
            "first_suspected": susp_frames[0] if susp_frames else None,
            "last_suspected": susp_frames[-1] if susp_frames else None,
        },
        "traces": traces,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--sids", nargs="*", default=None)
    args = ap.parse_args()

    out_dir = args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    g_ret = get_shared_grid()
    grid = g_ret[0] if isinstance(g_ret, tuple) else g_ret
    sids = args.sids or ALL_17_SESSIONS

    t0 = time.perf_counter()
    results = {}
    for sid in sids:
        ts = time.perf_counter()
        desc = load_session_descriptor(sid)
        res = audit_single_session(desc, grid, out_dir)
        results[sid] = res
        s = res["summary"]
        print(
            f"{sid:28s} | name={res['name'][:12]:12s} | f={res['frames']:3d} | "
            f"fg={s['fg_active_frames']:3d} z95={str(s['fg_z95_min_med_max']):24s} | "
            f"lk={s['locked_frames']:3d} susp={s['suspected_frames']:3d} | cam={res['has_camera']} ({time.perf_counter()-ts:.1f}s)",
            flush=True,
        )

    (out_dir / "session_traces.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"DONE {len(results)} sessions in {time.perf_counter()-t0:.1f}s -> {out_dir}")


if __name__ == "__main__":
    main()
