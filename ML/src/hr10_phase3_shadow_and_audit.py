# -*- coding: utf-8 -*-
"""HR-10 Phase 3.1 & 3.2: 17-Session Zero-Interference Pure-NumPy Shadow Replay & 6-Camera Visual Audit.

Strictly READ-ONLY on data/ and captures/. Never modifies production tracker state.
Uses pure-NumPy Python 3.8 HR10ShadowPipeline (zero torch/sklearn/onnxruntime).
Outputs:
  - docs/evidence/2026-11-29_hr10_skeleton_memory/PHASE3_SHADOW_REPLAY_17.json
  - docs/evidence/2026-11-29_hr10_skeleton_memory/visual_audit/audit_<sid>.png (all 6 camera sessions)
"""
from __future__ import annotations

import argparse
from bisect import bisect_left
from collections import Counter
import hashlib
import io
import json
import math
from pathlib import Path
import sys
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parents[2]
ML_SRC = Path(__file__).resolve().parent
HF_DIR = REPO_ROOT / "src" / "human_fall_detection"
STUDIO_DIR = REPO_ROOT / "pc_apps" / "lidar_studio"

for _p in (str(ML_SRC), str(HF_DIR), str(STUDIO_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.capture_input import ROW_DTYPE  # noqa: E402
from core.instant_tracker import InstantHumanTracker  # noqa: E402
from core.range_engine import _display_basis  # noqa: E402
from core.silent_ground_refiner import GravityUpEstimator, SilentGroundRefiner  # noqa: E402
from replay_source import get_shared_grid  # noqa: E402
from hr09_visual_audit import ALL_17_SESSIONS, load_session_descriptor  # noqa: E402

from hr10_skel15 import (  # noqa: E402
    SKEL15_BONES,
    SKEL15_JOINT_NAMES,
    validate_skeleton_3d,
)
from hr10_numpy_runtime import HR10ShadowPipeline, sha256_file  # noqa: E402

CAMERA_6_SESSIONS = {
    "cap_20261028_houdao": {
        "title": "houdao (后倒与恢复)",
        "keyframes": [25, 58, 74, 126, 152],
    },
    "cap_20261028_qiandao": {
        "title": "qiandao (桌后站立 + 前倒恢复)",
        "keyframes": [45, 118, 142, 165, 218],
    },
    "cap_20261028_huanmandiedao": {
        "title": "huanmandiedao (缓慢倒地与恢复)",
        "keyframes": [35, 94, 125, 182, 212],
    },
    "cap_20261028_jixiedaiwanyao": {
        "title": "jixiedaiwanyao (困难负例: 弯腰系鞋带)",
        "keyframes": [36, 72, 120, 162, 208],
    },
    "cap_20261023_221125": {
        "title": "221125 (演员B 困难负例: 跪趴贴地)",
        "keyframes": [22, 50, 72, 89, 105],
    },
    "cap_20261015_224823": {
        "title": "224823 (纯空场零误报核验)",
        "keyframes": [5, 16, 28, 40],
    },
}

# Bone color groups: torso=cyan, head=gold, left_arm=lime, right_arm=sky, left_leg=orange, right_leg=magenta
_BONE_COLORS = [
    (64, 235, 255),   # 0: pelvis->chest
    (255, 224, 96),   # 1: chest->head
    (96, 240, 140),   # 2: chest->l_sh
    (96, 240, 140),   # 3: l_sh->l_el
    (96, 240, 140),   # 4: l_el->l_wr
    (92, 184, 255),   # 5: chest->r_sh
    (92, 184, 255),   # 6: r_sh->r_el
    (92, 184, 255),   # 7: r_el->r_wr
    (255, 164, 72),   # 8: pelvis->l_hip
    (255, 164, 72),   # 9: l_hip->l_kn
    (255, 164, 72),   # 10: l_kn->l_an
    (244, 114, 182),  # 11: pelvis->r_hip
    (244, 114, 182),  # 12: r_hip->r_kn
    (244, 114, 182),  # 13: r_kn->r_an
]


def _get_font(size: int = 13):
    for p in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf", r"C:\Windows\Fonts\consola.ttf"):
        if Path(p).is_file():
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    return ImageFont.load_default()


FONT_SM = _get_font(12)
FONT_MD = _get_font(14)
FONT_LG = _get_font(16)


def _load_cam_index(sdir: Path) -> tuple[list[dict], list[int]]:
    rows, times = [], []
    with (sdir / "camera_frames.jsonl").open("r", encoding="utf-8") as fp:
        for line in fp:
            if not line.strip():
                continue
            r = json.loads(line)
            rows.append(r)
            times.append(int(r["recv_unix_ns"]))
    return rows, times


def _read_cam_frame(cam_fp, rows, times_ns, frame_meta, fi, total_frames) -> tuple[Image.Image, float]:
    bag_t = frame_meta.get("bag_time_sec")
    if bag_t is not None:
        target_ns = round(float(bag_t) * 1_000_000_000)
        at = bisect_left(times_ns, target_ns)
        choices = [i for i in (at - 1, at) if 0 <= i < len(times_ns)]
        ci = min(choices, key=lambda i: abs(times_ns[i] - target_ns))
        delta_ms = (times_ns[ci] - target_ns) / 1e6
    else:
        ci = min(len(rows) - 1, int(round(fi * (len(rows) - 1) / max(1, total_frames - 1))))
        delta_ms = 0.0
    r = rows[ci]
    cam_fp.seek(r["offset"])
    jpg = cam_fp.read(r["length"])
    return Image.open(io.BytesIO(jpg)).convert("RGB"), delta_ms


def _draw_skeleton_projection(
    pts_lev: np.ndarray | None,
    joints: np.ndarray | None,
    joint_vis: np.ndarray | None,
    *,
    width: int = 340,
    height: int = 240,
    mode: str = "side_3d",
) -> Image.Image:
    """Render local body voxels + SKEL15 bones/joints in canonical 3D-front or top-down view."""
    img = Image.new("RGB", (width, height), (14, 19, 29))
    draw = ImageDraw.Draw(img)

    if pts_lev is None or len(pts_lev) == 0:
        draw.text((16, height // 2 - 8), "无锁定人体前景点云 (空场 / 未锁定)", fill=(135, 155, 180), font=FONT_MD)
        return img

    cx = float(np.median(pts_lev[:, 0]))
    cy = float(np.median(pts_lev[:, 1]))
    r = max(math.hypot(cx, cy), 1e-4)
    u_r = np.array([cx / r, cy / r], dtype=np.float64)
    u_lat = np.array([-u_r[1], u_r[0]], dtype=np.float64)

    def _proj(xyz_arr: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        dx = xyz_arr[:, 0] - cx
        dy = xyz_arr[:, 1] - cy
        s_lat = dx * u_lat[0] + dy * u_lat[1]
        s_dep = dx * u_r[0] + dy * u_r[1]
        z = xyz_arr[:, 2]
        if mode == "front_sensor":
            # Fronto-parallel sensor view: horizontal = s_lat in [-1.15, 1.15], vertical = z in [-0.08, 2.12]
            px = (s_lat + 1.15) / 2.30 * (width - 24) + 12
            py = height - 18 - (z + 0.08) / 2.20 * (height - 30)
        elif mode == "side_profile":
            # Radial side profile: horizontal = s_dep in [-1.15, 1.15], vertical = z in [-0.08, 2.12]
            px = (s_dep + 1.15) / 2.30 * (width - 24) + 12
            py = height - 18 - (z + 0.08) / 2.20 * (height - 30)
        else:
            # Top-down XY relative: horizontal = s_lat, vertical = s_dep
            px = (s_lat + 1.15) / 2.30 * (width - 24) + 12
            py = height - 18 - (s_dep + 1.15) / 2.30 * (height - 30)
        return px, py

    # Grid lines
    if mode in ("front_sensor", "side_profile"):
        for zm in (0.0, 0.5, 1.0, 1.5, 2.0):
            yy = int(height - 18 - (zm + 0.08) / 2.20 * (height - 30))
            col_g = (72, 86, 108) if zm == 0.0 else (26, 34, 48)
            draw.line([(8, yy), (width - 8, yy)], fill=col_g, width=2 if zm == 0.0 else 1)
            draw.text((4, yy - 12), f"{zm:.1f}m", fill=(105, 125, 150), font=FONT_SM)
    else:
        for gv in (-1.0, -0.5, 0.0, 0.5, 1.0):
            xx = int((gv + 1.15) / 2.30 * (width - 24) + 12)
            yy = int(height - 18 - (gv + 1.15) / 2.30 * (height - 30))
            draw.line([(xx, 10), (xx, height - 10)], fill=(26, 34, 48), width=1)
            draw.line([(10, yy), (width - 10, yy)], fill=(26, 34, 48), width=1)

    # Draw foreground voxels (height-tinted)
    px_p, py_p = _proj(pts_lev)
    zs = pts_lev[:, 2]
    for i in range(len(pts_lev)):
        x_i, y_i = int(px_p[i]), int(py_p[i])
        if 4 <= x_i < width - 4 and 4 <= y_i < height - 4:
            zf = max(0.0, min(1.0, float(zs[i]) / 1.85))
            c = (int(48 + 90 * zf), int(120 + 70 * (1.0 - abs(zf - 0.5))), int(170 - 70 * zf))
            draw.rectangle([x_i - 1, y_i - 1, x_i + 1, y_i + 1], fill=c)

    # Overlay SKEL15 bones & visibility-scaled joints
    if joints is not None and len(joints) == 15:
        jx, jy = _proj(joints)
        for bi, (p_idx, c_idx) in enumerate(SKEL15_BONES):
            p0 = (int(jx[p_idx]), int(jy[p_idx]))
            p1 = (int(jx[c_idx]), int(jy[c_idx]))
            draw.line([p0, p1], fill=_BONE_COLORS[bi], width=3)
        for ji in range(15):
            cx_j, cy_j = int(jx[ji]), int(jy[ji])
            v = float(joint_vis[ji]) if joint_vis is not None else 1.0
            rad = 4 if v >= 0.45 else 3
            fill_j = (255, 255, 255) if v >= 0.45 else (255, 110, 110)
            outline_j = (12, 16, 24)
            draw.ellipse([cx_j - rad, cy_j - rad, cx_j + rad, cy_j + rad], fill=fill_j, outline=outline_j)

    tag_map = {
        "front_sensor": "雷达正面视角 (s_lat vs Z) + SKEL15",
        "side_profile": "雷达侧面深度剖面 (s_dep vs Z) + SKEL15",
        "top_xy": "雷达俯视 (s_lat vs s_dep) + SKEL15",
    }
    draw.rectangle([0, 0, width, 20], fill=(10, 16, 28))
    draw.text((8, 3), tag_map.get(mode, mode), fill=(195, 220, 245), font=FONT_SM)
    return img


def _draw_prob_panel(shadow_out: dict | None, rule_status: str, n_vox: int, fi: int, t_rel: float, width: int = 330, height: int = 240) -> Image.Image:
    img = Image.new("RGB", (width, height), (12, 17, 27))
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, width, 22], fill=(18, 28, 44))
    draw.text((8, 4), f"HR-10 骨架记忆 + 动作分类  f{fi:03d} ({t_rel:4.1f}s)", fill=(220, 238, 255), font=FONT_SM)

    if shadow_out is None:
        draw.text((12, 42), "状态: 无锁定目标 / 空场", fill=(140, 165, 195), font=FONT_MD)
        draw.text((12, 68), f"生产规则链: {rule_status}", fill=(140, 165, 195), font=FONT_SM)
        draw.text((12, 92), "骨架输出: 无 (零幽灵残留)", fill=(95, 220, 155), font=FONT_SM)
        draw.text((12, 214), "confirmed=false | real_MPJPE=UNKNOWN", fill=(125, 145, 170), font=FONT_SM)
        return img

    sem = shadow_out["semantic_label"]
    conf = shadow_out["semantic_confidence"]
    h_m = shadow_out["height_m"]
    h_lk = shadow_out["height_locked"]
    a9 = shadow_out.get("action9_label") or "-"
    fprob = shadow_out.get("fall_event_prob")
    fprob_v = float(fprob) if fprob is not None else 0.0
    probs = shadow_out.get("posture_probs") or {}
    vis_m = float(np.mean(shadow_out["joint_vis"]))

    sem_col = (248, 92, 92) if sem == "low_on_floor" else ((250, 198, 66) if sem == "sit_squat_bend" else (72, 232, 165))
    draw.text((10, 28), f"姿态: {sem} ({conf*100:.0f}%)", fill=sem_col, font=FONT_MD)
    draw.text((10, 49), f"骨架记忆身高: {h_m:.2f}m ({'已锁定' if h_lk else '估计中'})  体素={n_vox}", fill=(195, 215, 238), font=FONT_SM)
    draw.text((10, 67), f"9类仿真动作提示: {a9}  均可见度={vis_m:.2f}", fill=(165, 195, 225), font=FONT_SM)
    draw.text((10, 85), f"规则链: {rule_status} | 候选: {shadow_out['fall_candidate_state']}", fill=(165, 195, 225), font=FONT_SM)

    bars = [
        ("upright", float(probs.get("upright", 0.0)), (72, 222, 160)),
        ("sit/squat", float(probs.get("sit_squat_bend", 0.0)), (250, 198, 66)),
        ("low_floor", float(probs.get("low_on_floor", 0.0)), (248, 92, 92)),
        ("fall_prob", fprob_v, (255, 64, 128) if fprob_v >= 0.55 else (115, 165, 255)),
    ]
    by = 110
    for name, val, col in bars:
        draw.text((10, by), name, fill=(185, 205, 228), font=FONT_SM)
        bx0, bx1 = 84, width - 48
        draw.rectangle([bx0, by + 2, bx1, by + 15], fill=(24, 34, 52))
        bw = int((bx1 - bx0) * max(0.0, min(1.0, val)))
        if bw > 0:
            draw.rectangle([bx0, by + 2, bx0 + bw, by + 15], fill=col)
        draw.text((bx1 + 6, by), f"{val*100:4.0f}%", fill=(225, 236, 248), font=FONT_SM)
        by += 23

    draw.text((10, height - 20), "白点=高可见关节 红点=遮挡推算 | confirmed=false", fill=(125, 145, 170), font=FONT_SM)
    return img


def render_camera_audit_sheet(desc: dict, title: str, keyframes: list[int], frame_records: dict[int, dict], out_png: Path) -> None:
    """Create multi-row side-by-side sheet: RGB Camera | Front+SKEL15 | Side+SKEL15 | Prob Panel."""
    sdir = desc["session_dir"]
    cam_rows, cam_times = _load_cam_index(sdir)
    frames = desc["frames"]
    n_frames = len(frames)

    cam_w, proj_w, prob_w = 340, 340, 330
    row_h = 240
    hdr_h = 34
    total_w = cam_w + proj_w * 2 + prob_w
    total_h = hdr_h + len(keyframes) * (row_h + 4)

    canvas = Image.new("RGB", (total_w, total_h), (8, 12, 20))
    draw = ImageDraw.Draw(canvas)
    draw.rectangle([0, 0, total_w, hdr_h], fill=(16, 26, 42))
    draw.text(
        (12, 7),
        f"HR-10 真机因果影子视觉审计 · {desc['sid']} · {title}  (同步相机仅视觉核验，绝不进入雷达算法链)",
        fill=(235, 245, 255),
        font=FONT_LG,
    )

    with (sdir / "camera.mjpeg").open("rb") as cam_fp:
        for ri, fi in enumerate(keyframes):
            fi = min(n_frames - 1, max(0, fi))
            y0 = hdr_h + ri * (row_h + 4)
            cam_im, dms = _read_cam_frame(cam_fp, cam_rows, cam_times, frames[fi], fi, n_frames)
            cam_tile = cam_im.resize((cam_w, row_h - 20), Image.BILINEAR)
            canvas.paste(cam_tile, (0, y0 + 20))
            draw.rectangle([0, y0, cam_w, y0 + 20], fill=(12, 20, 34))
            rec = frame_records.get(fi, {})
            t_rel = rec.get("t_rel_s", 0.0)
            draw.text((8, y0 + 3), f"RGB 同步相机 f{fi:03d} ({t_rel:4.1f}s) dt={dms:+.0f}ms", fill=(220, 238, 255), font=FONT_SM)

            pts_lev = rec.get("vox_xyz")
            sout = rec.get("shadow_out")
            joints = sout["joints_3d"] if sout is not None else None
            jvis = sout["joint_vis"] if sout is not None else None

            front_im = _draw_skeleton_projection(pts_lev, joints, jvis, width=proj_w, height=row_h, mode="front_sensor")
            side_im = _draw_skeleton_projection(pts_lev, joints, jvis, width=proj_w, height=row_h, mode="side_profile")
            prob_im = _draw_prob_panel(sout, rec.get("rule_status", "unknown"), len(pts_lev) if pts_lev is not None else 0, fi, t_rel, width=prob_w, height=row_h)

            canvas.paste(front_im, (cam_w, y0))
            canvas.paste(side_im, (cam_w + proj_w, y0))
            canvas.paste(prob_im, (cam_w + proj_w * 2, y0))

    canvas.save(out_png)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models-dir", type=Path, default=REPO_ROOT / "ML" / "models" / "hr10_skeleton")
    ap.add_argument("--evidence-dir", type=Path, default=REPO_ROOT / "docs" / "evidence" / "2026-11-29_hr10_skeleton_memory")
    args = ap.parse_args()

    t_all = time.perf_counter()
    audit_dir = args.evidence_dir / "visual_audit"
    audit_dir.mkdir(parents=True, exist_ok=True)

    g_ret = get_shared_grid()
    grid = g_ret[0] if isinstance(g_ret, tuple) else g_ret

    shadow = HR10ShadowPipeline(
        args.models_dir / "pose_s2_numpy" / "manifest.json",
        args.models_dir / "posture4_stgcn_numpy" / "manifest.json",
        action9_manifest_path=args.models_dir / "action9_stgcn_numpy" / "manifest.json",
        fall_manifest_path=args.models_dir / "fall_stgcn_numpy" / "manifest.json",
    )

    all_parity = True
    all_skel_valid = True
    shadow_timings_ms = []
    per_session = {}
    audit_pngs = []

    for sid in ALL_17_SESSIONS:
        desc = load_session_descriptor(sid)
        frames = desc["frames"]
        mm = np.memmap(desc["points_path"], dtype=ROW_DTYPE, mode="r")

        digests = []
        sem_counts = Counter()
        a9_counts = Counter()
        shadow_events = []
        sess_timings = []
        heights_locked_vals = []
        vis_vals = []

        cam_spec = CAMERA_6_SESSIONS.get(sid)
        want_kf = set(cam_spec["keyframes"]) if cam_spec else set()
        kf_records = {}

        for shadow_enabled in (False, True):
            grav = GravityUpEstimator(dict(mount_pitch_deg=26.0, mount_roll_deg=0.0))
            refiner = SilentGroundRefiner(grav, frame_id="innolidar")
            tracker = InstantHumanTracker(shape=grid.shape, gravity_up=refiner.normal, diagnostics=False)
            if shadow_enabled:
                shadow.reset()
            h = hashlib.sha256()
            t0_s = None

            for fi, f in enumerate(frames):
                seg = mm[f["offset_points"] : f["offset_points"] + f["count_points"]]
                stamp = float(f["stamp_sec"]) + float(f["stamp_nanosec"]) * 1e-9
                if t0_s is None:
                    t0_s = stamp
                rframe = grid.decode(seg, (sid, grid.sha256), compute_aux=False)
                out = tracker.step(rframe, stamp, fi, gravity_up=refiner.normal, ground_offset_m=refiner.offset_m)
                for fh, fu, fv in out["foot_observations"]:
                    refiner.observe_upright_foot(fh, fu, fv)
                if refiner.is_check_due():
                    srows = rframe.source_rows[out["static_mask"]]
                    static_xyz = rframe.xyz[srows] if len(srows) else None
                else:
                    static_xyz = None
                if refiner.observe_frame(static_xyz):
                    tracker.set_gravity_up(refiner.normal)

                rec = out["tracking"]
                trows = rec["target_source_rows"]
                sig = (
                    fi,
                    rec["target_track_id"],
                    out["fall_status"],
                    len(trows),
                    round(float(out["height_median_m"]), 4) if out["height_median_m"] is not None else None,
                )
                h.update(repr(sig).encode("utf-8"))

                if shadow_enabled:
                    tid = rec["target_track_id"]
                    s_out = None
                    vox_for_vis = None
                    if tid is not None and len(trows) >= 10:
                        t_arr = np.asarray(trows, dtype=np.int64)
                        t_arr = t_arr[(t_arr >= 0) & (t_arr < len(seg))]
                        n_cur = np.asarray(refiner.normal, dtype=np.float64)
                        off_cur = float(refiner.offset_m) if refiner.offset_m is not None else 1.35
                        basis = _display_basis(n_cur)
                        pts_raw = np.column_stack((seg["x"][t_arr], seg["y"][t_arr], seg["z"][t_arr])).astype(np.float64)
                        pts_lev = pts_raw @ basis.T
                        pts_lev[:, 2] += off_cur

                        t0_p = time.perf_counter()
                        s_out = shadow.step_track(tid, pts_lev, stamp, observed=True, voxel_size_m=0.05)
                        dt_ms = (time.perf_counter() - t0_p) * 1000.0
                        sess_timings.append(dt_ms)
                        shadow_timings_ms.append(dt_ms)

                        if s_out is not None:
                            assert s_out["confirmed_enabled"] is False
                            ok_sk, _ = validate_skeleton_3d(s_out["skeleton_3d"])
                            if not ok_sk:
                                all_skel_valid = False
                            sem_counts[s_out["semantic_label"]] += 1
                            if s_out.get("action9_label"):
                                a9_counts[s_out["action9_label"]] += 1
                            if s_out["height_locked"]:
                                heights_locked_vals.append(float(s_out["height_m"]))
                            vis_vals.append(float(np.mean(s_out["joint_vis"])))
                            if s_out["new_event"] is not None:
                                shadow_events.append(dict(s_out["new_event"], frame=fi))
                            if fi in want_kf:
                                ijk = np.floor(pts_lev / 0.05).astype(np.int32)
                                vox_for_vis = (np.unique(ijk, axis=0).astype(np.float32) + 0.5) * 0.05

                    if fi in want_kf:
                        kf_records[fi] = {
                            "t_rel_s": round(stamp - t0_s, 2),
                            "rule_status": str(out["fall_status"]),
                            "vox_xyz": vox_for_vis,
                            "shadow_out": s_out,
                        }

            digests.append(h.hexdigest())

        if cam_spec is not None and desc["has_camera"]:
            out_png = audit_dir / f"audit_{sid}.png"
            render_camera_audit_sheet(desc, cam_spec["title"], cam_spec["keyframes"], kf_records, out_png)
            audit_pngs.append(str(out_png.relative_to(REPO_ROOT)))
            print(f"[Visual Audit PNG] {out_png.name} saved", flush=True)

        del mm
        parity = digests[0] == digests[1]
        if not parity:
            all_parity = False

        per_session[sid] = {
            "frames": len(frames),
            "baseline_sha256": digests[0],
            "shadow_sha256": digests[1],
            "exact_baseline_parity": parity,
            "semantic_label_counts": dict(sem_counts),
            "action9_hint_counts": dict(a9_counts),
            "memorized_height_locked_median_m": round(float(np.median(heights_locked_vals)), 3) if heights_locked_vals else None,
            "mean_joint_vis": round(float(np.mean(vis_vals)), 3) if vis_vals else None,
            "shadow_candidate_events": len(shadow_events),
            "shadow_event_frames": [e["frame"] for e in shadow_events],
            "shadow_pc_ms_p50": round(float(np.percentile(sess_timings, 50)), 3) if sess_timings else None,
            "shadow_pc_ms_p95": round(float(np.percentile(sess_timings, 95)), 3) if sess_timings else None,
        }
        print(
            f"[Shadow 17] {sid:28s} | parity={parity} | h_lk={per_session[sid]['memorized_height_locked_median_m']} | "
            f"sem={dict(sem_counts)} | ev={per_session[sid]['shadow_event_frames']} | p50={per_session[sid]['shadow_pc_ms_p50']}ms",
            flush=True,
        )

    assert all_parity, "Production tracker baseline SHA256 parity FAILED!"
    assert all_skel_valid, "skeleton_3d validation FAILED!"

    report = {
        "schema": "hr10_phase3_shadow_replay_17_v1",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_s": round(time.perf_counter() - t_all, 2),
        "total_sessions": len(ALL_17_SESSIONS),
        "all_17_exact_baseline_parity": all_parity,
        "all_skeleton_3d_valid_28_vertices": all_skel_valid,
        "confirmed_enabled": False,
        "semantic_truth": "UNKNOWN",
        "real_human_mpjpe_mm": "UNKNOWN",
        "shadow_pc_timing_ms": {
            "samples": len(shadow_timings_ms),
            "p50": round(float(np.percentile(shadow_timings_ms, 50)), 3) if shadow_timings_ms else None,
            "p95": round(float(np.percentile(shadow_timings_ms, 95)), 3) if shadow_timings_ms else None,
            "max": round(float(np.max(shadow_timings_ms)), 3) if shadow_timings_ms else None,
            "note": "PC Python 3.12 pure-NumPy local timing only; RK3588 board timing remains UNKNOWN.",
        },
        "camera_6_visual_audit_pngs": audit_pngs,
        "per_session": per_session,
    }
    out_json = args.evidence_dir / "PHASE3_SHADOW_REPLAY_17.json"
    out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[Phase 3.1/3.2] DONE: 17/17 parity={all_parity} | p50={report['shadow_pc_timing_ms']['p50']}ms -> {out_json}", flush=True)


if __name__ == "__main__":
    main()
