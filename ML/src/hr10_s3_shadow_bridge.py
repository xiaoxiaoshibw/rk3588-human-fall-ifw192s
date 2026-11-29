# -*- coding: utf-8 -*-
"""HR-10 Phase 3.3: Offline :8896 Shadow Bridge, 1920x1080 Chromium Audit & H.264 MP4 Demo Renderer.

Strictly offline shadow adapter:
  - Imports firmware/esp32s3_human/rk3588_container/human_s3_service.py READ-ONLY (zero edits
    to production files or defaults).
  - Populates existing :8896 reserved slots `t.skeleton_3d` (28 vertices / 14 bones matching
    human_s3_3d.js:643) and `t.semantic_label` using pure-NumPy Python 3.8 HR10ShadowPipeline.
  - Runs 1920x1080 headless Chromium audit (0 console errors, 0 page errors, 0 failed requests,
    0 overflow) and renders 3 high-quality 1920x1080 H.264 (yuv420p +faststart) MP4 demo videos
    verified via `ffmpeg -v error -i <mp4> -f null -`.
"""
from __future__ import annotations

import argparse
import base64
from bisect import bisect_left
from http.server import ThreadingHTTPServer
import io
import json
import math
from pathlib import Path
import subprocess
import sys
import threading
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright

REPO_ROOT = Path(__file__).resolve().parents[2]
ML_SRC = Path(__file__).resolve().parent
HF_DIR = REPO_ROOT / "src" / "human_fall_detection"
RK3588_DIR = REPO_ROOT / "firmware" / "esp32s3_human" / "rk3588_container"
WEB_DIR = REPO_ROOT / "firmware" / "esp32s3_human" / "web"

for _p in (str(ML_SRC), str(HF_DIR), str(RK3588_DIR), str(WEB_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.capture_input import ROW_DTYPE  # noqa: E402
from human_s3_service import (  # noqa: E402
    HumanS3ServiceHub,
    make_service_handler,
    step_perception_frame,
)
from native_human_tracker import NativeHumanTracker  # noqa: E402
from pointcloud_grid import IFW192SHumanGrid  # noqa: E402
from preview_2d import RangePreview2DEncoder  # noqa: E402
from static_env_mapper import StaticEnvVoxelMapper  # noqa: E402
from world_leveling import SilentGroundRefiner  # noqa: E402
from hr09_visual_audit import load_session_descriptor  # noqa: E402

from hr10_skel15 import SKEL15_BONES, validate_skeleton_3d  # noqa: E402
from hr10_numpy_runtime import HR10ShadowPipeline  # noqa: E402
from hr10_phase3_shadow_and_audit import (  # noqa: E402
    _BONE_COLORS,
    _draw_skeleton_projection,
    _get_font,
    _load_cam_index,
    _read_cam_frame,
)

DLL_PATH = REPO_ROOT / "firmware" / "esp32s3_human" / "build" / "libhuman_tracker.dll"
AZ_CSV = REPO_ROOT / "src" / "inno_lidar_ros" / "config" / "ifw192s" / "ifw192s_azimuth_192x256.csv"
EL_CSV = REPO_ROOT / "src" / "inno_lidar_ros" / "config" / "ifw192s" / "ifw192s_elevation_192x256.csv"

FONT_SM = _get_font(12)
FONT_MD = _get_font(14)


class HR10S3ShadowAdapter:
    """Offline shadow adapter populating `t.skeleton_3d` and `t.semantic_label` on :8896 tracks.

    Never mutates primary C++17 fall_state, fall_reason, bbox, or track IDs.
    """

    def __init__(self, models_dir: Path):
        self._pipeline = HR10ShadowPipeline(
            models_dir / "pose_s2_numpy" / "manifest.json",
            models_dir / "posture4_stgcn_numpy" / "manifest.json",
            action9_manifest_path=models_dir / "action9_stgcn_numpy" / "manifest.json",
            fall_manifest_path=models_dir / "fall_stgcn_numpy" / "manifest.json",
        )
        self._active_ids = set()
        self._last_ms = 0.0

    def reset(self):
        self._pipeline.reset()
        self._active_ids.clear()
        self._last_ms = 0.0

    def annotate_tracks(self, tracks: list[dict], stamp_s: float) -> dict[str, dict]:
        """Annotate track dicts in-place with shadow skeleton_3d & semantic_label; return per-id outputs."""
        t0 = time.perf_counter()
        seen_ids = set()
        outputs = {}
        for tr in tracks:
            tid = str(tr.get("id"))
            b64 = tr.get("voxels_ijk_b64")
            vcnt = int(tr.get("voxel_count", 0) or 0)
            if not b64 or vcnt < 10:
                continue
            raw = base64.b64decode(b64)
            if len(raw) < 60:
                continue
            ijk = np.frombuffer(raw, dtype="<i2").reshape(-1, 3)
            vs = float(tr.get("voxel_size_m", 0.05) or 0.05)
            xyz = (ijk.astype(np.float32) + np.float32(0.5)) * np.float32(vs)
            out = self._pipeline.step_track(tid, xyz, float(stamp_s), observed=True, voxel_size_m=None)
            if out is None:
                continue
            ok, msg = validate_skeleton_3d(out["skeleton_3d"])
            assert ok, f"invalid skeleton_3d: {msg}"
            seen_ids.add(tid)
            # Populate ONLY reserved shadow fields (never touch fall_state/fall_reason/bbox)
            tr["skeleton_3d"] = out["skeleton_3d"]
            tr["semantic_label"] = out["semantic_label"]
            tr["semantic_confidence"] = out["semantic_confidence"]
            tr["posture_probs"] = out["posture_probs"]
            tr["fall_event_prob"] = out["fall_event_prob"]
            tr["fall_candidate_state"] = out["fall_candidate_state"]
            tr["hr10_height_m"] = out["height_m"]
            tr["hr10_height_locked"] = out["height_locked"]
            tr["hr10_action9_hint"] = out["action9_label"]
            outputs[tid] = dict(out, vox_xyz=xyz)

        # Reset tracks that disappeared this frame (zero stale ghosting)
        for gone in list(self._active_ids - seen_ids):
            self._pipeline.step_track(gone, None, float(stamp_s), observed=False)
        self._active_ids = seen_ids
        self._last_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return outputs


def _draw_hr10_pip_overlay(
    base_img: Image.Image,
    cam_img: Image.Image,
    hr10_out: dict | None,
    fi: int,
    t_rel: float,
    delta_ms: float,
    title: str,
) -> Image.Image:
    """Composite bottom-right PiP: synced RGB camera + 3D SKEL15 zoom + HR-10 prob bars."""
    # Place neatly over bottom-right of 3D viewport without overlapping right inspector column
    px, py = 740, 448
    cam_w, skel_w = 340, 320
    top_h = 205
    hud_h = 132
    pw = cam_w + skel_w + 6
    ph = 26 + top_h + hud_h

    draw = ImageDraw.Draw(base_img, "RGBA")
    draw.rounded_rectangle(
        [px - 4, py - 4, px + pw + 4, py + ph + 4],
        radius=10,
        fill=(8, 13, 22, 236),
        outline=(56, 200, 245, 230),
        width=2,
    )
    draw.rectangle([px, py, px + pw, py + 26], fill=(14, 26, 44, 255))
    draw.text(
        (px + 10, py + 5),
        f"HR-10 离线影子演示 · {title}  f{fi:03d} ({t_rel:4.1f}s) | 相机仅作视觉参考 (dt={delta_ms:+.0f}ms)",
        fill=(220, 242, 255),
        font=FONT_SM,
    )

    # Left: RGB camera
    cam_r = cam_img.resize((cam_w, top_h), Image.BILINEAR)
    base_img.paste(cam_r, (px, py + 26))

    # Right: Color-coded 3D SKEL15 + voxels front projection
    vox_xyz = hr10_out.get("vox_xyz") if hr10_out else None
    joints = hr10_out.get("joints_3d") if hr10_out else None
    jvis = hr10_out.get("joint_vis") if hr10_out else None
    skel_im = _draw_skeleton_projection(vox_xyz, joints, jvis, width=skel_w, height=top_h, mode="front_sensor")
    base_img.paste(skel_im, (px + cam_w + 6, py + 26))

    # Bottom: HR-10 posture & action HUD
    hy = py + 26 + top_h
    draw.rectangle([px, hy, px + pw, hy + hud_h], fill=(10, 17, 29, 248))
    draw.line([(px, hy), (px + pw, hy)], fill=(45, 78, 115, 255), width=1)

    if hr10_out is not None:
        sem = hr10_out["semantic_label"]
        conf = hr10_out["semantic_confidence"]
        probs = hr10_out.get("posture_probs") or {}
        fprob = float(hr10_out.get("fall_event_prob") or 0.0)
        cstate = str(hr10_out.get("fall_candidate_state") or "idle")
        h_m = float(hr10_out.get("height_m", 1.70))
        h_lk = bool(hr10_out.get("height_locked", False))
        a9 = str(hr10_out.get("action9_label") or "-")
        vis_m = float(np.mean(hr10_out["joint_vis"]))

        sem_col = (248, 92, 92) if sem == "low_on_floor" else ((250, 204, 72) if sem == "sit_squat_bend" else (72, 232, 165))
        draw.text(
            (px + 10, hy + 6),
            f"HR-10 骨架语义: {sem} ({conf*100:.0f}%)   |   记忆身高: {h_m:.2f}m ({'已锁定' if h_lk else '估计中'})   |   9类提示: {a9}",
            fill=sem_col,
            font=FONT_MD,
        )

        # Two columns of bars (left: upright & sit_squat, right: low_floor & fall_prob)
        left_bars = [
            ("upright", float(probs.get("upright", 0.0)), (72, 222, 160)),
            ("sit/squat", float(probs.get("sit_squat_bend", 0.0)), (250, 198, 66)),
        ]
        right_bars = [
            ("low_floor", float(probs.get("low_on_floor", 0.0)), (248, 92, 92)),
            ("fall_prob", fprob, (255, 64, 128) if cstate == "fall_candidate_active" else (120, 175, 255)),
        ]
        for col_idx, grp in enumerate((left_bars, right_bars)):
            cx0 = px + 10 + col_idx * (pw // 2)
            by = hy + 34
            for name, val, col in grp:
                draw.text((cx0, by), name, fill=(185, 205, 228), font=FONT_SM)
                bx0 = cx0 + 78
                bx1 = cx0 + (pw // 2) - 56
                draw.rectangle([bx0, by + 2, bx1, by + 16], fill=(24, 34, 52))
                bw = int((bx1 - bx0) * max(0.0, min(1.0, val)))
                if bw > 0:
                    draw.rectangle([bx0, by + 2, bx0 + bw, by + 16], fill=col)
                draw.text((bx1 + 6, by), f"{val*100:4.0f}%", fill=(225, 236, 248), font=FONT_SM)
                by += 26

        draw.text(
            (px + 10, hy + hud_h - 22),
            f"t.skeleton_3d=28顶点/14骨段 | 关节可见度={vis_m:.2f} | state={cstate} | confirmed=false | real_MPJPE=UNKNOWN",
            fill=(132, 156, 184),
            font=FONT_SM,
        )
    else:
        draw.text((px + 10, hy + 14), "HR-10 骨架影子: 等待锁定人体体素输入 (零残留)", fill=(150, 172, 198), font=FONT_MD)
        draw.text(
            (px + 10, hy + hud_h - 22),
            "shadow_only=true | confirmed=false | semantic_truth=UNKNOWN",
            fill=(132, 156, 184),
            font=FONT_SM,
        )

    return base_img


def _start_ffmpeg(out_mp4: Path, fps: float) -> subprocess.Popen:
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "1920x1080", "-r", f"{fps:.3f}",
        "-i", "-",
        "-c:v", "libx264", "-preset", "medium", "-crf", "20",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        str(out_mp4),
    ]
    return subprocess.Popen(cmd, stdin=subprocess.PIPE)


def _verify_mp4_ffmpeg(mp4_path: Path) -> bool:
    res = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(mp4_path), "-f", "null", "-"],
        capture_output=True,
        text=True,
    )
    return res.returncode == 0 and res.stderr.strip() == ""


def _wait_seq(page, target_seq: int, timeout_ms: int = 5000) -> None:
    page.wait_for_function(
        f"() => window.__HUMAN_S3_DEBUG__ && window.__HUMAN_S3_DEBUG__.seq >= {target_seq}",
        timeout=timeout_ms,
    )
    page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")


def run_browser_audit_and_mp4s(models_dir: Path, evidence_dir: Path, *, render_videos: bool = True) -> dict:
    videos_dir = evidence_dir / "videos"
    shots_dir = evidence_dir / "browser_audit"
    videos_dir.mkdir(parents=True, exist_ok=True)
    shots_dir.mkdir(parents=True, exist_ok=True)

    grid = IFW192SHumanGrid.from_csv(AZ_CSV, EL_CSV)
    grid.attach_native_lib(str(DLL_PATH))
    adapter = HR10S3ShadowAdapter(models_dir)
    preview_enc = RangePreview2DEncoder()

    browser_audit_scenes = []
    videos_summary = []

    def _run_session_on_webui(
        playwright,
        sid: str,
        title: str,
        *,
        out_mp4: Path | None,
        keyframe_out: Path | None,
        keyframe_idx: int,
        audit_frames: list[int] | None = None,
        max_frames: int | None = None,
    ) -> dict:
        desc = load_session_descriptor(sid)
        frames = desc["frames"][:max_frames] if max_frames else desc["frames"]
        n_frames = len(frames)
        mm = np.memmap(desc["points_path"], dtype=ROW_DTYPE, mode="r")
        has_cam = bool(desc["has_camera"])
        cam_rows, cam_times = _load_cam_index(desc["session_dir"]) if has_cam else ([], [])

        tracker = NativeHumanTracker(str(DLL_PATH), mount_pitch_deg=26.0, mount_roll_deg=0.0)
        refiner = SilentGroundRefiner(mount_pitch_deg=26.0, mount_roll_deg=0.0)
        env_mapper = StaticEnvVoxelMapper(voxel_size_m=0.06)
        adapter.reset()

        hub = HumanS3ServiceHub(
            f"HR-10 离线影子演示 · {sid}",
            input_mode="session",
            endpoint=sid,
            topic="/innolidar_points",
            calibration_sha256=grid.sha256,
            ground_refiner=refiner,
            env_mapper=env_mapper,
        )
        hub.set_device_info({
            "profile": "human_kinematic_v5_3d_hr10_shadow",
            "runtime": "rk3588-cpp17-3d+hr10-numpy",
            "input_mode": "session",
            "transport": f"Offline Shadow {sid}",
            "workspace_bytes": tracker.workspace_bytes,
            "tracker_bytes": tracker.tracker_bytes,
            "mount_pitch_deg": 26.0,
            "mount_roll_deg": 0.0,
            "planar_veto": True,
            "max_concurrent_tracks": 12,
            "env_voxel_m": 0.06,
            "human_voxel_m": 0.05,
        })
        hub.input_status("streaming", f"HR-10 离线 3D 骨架影子回放 {sid} ({n_frames} 帧)")

        server = ThreadingHTTPServer(("127.0.0.1", 0), make_service_handler(hub))
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()

        browser = playwright.chromium.launch(
            headless=True,
            args=["--use-gl=angle", "--use-angle=d3d11", "--enable-webgl", "--ignore-gpu-blocklist"],
        )
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        console_errors = []
        page_errors = []
        failed_requests = []
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on("requestfailed", lambda req: failed_requests.append(f"{req.url}: {req.failure}"))

        page.goto(f"http://127.0.0.1:{port}/", wait_until="domcontentloaded")
        page.wait_for_function("() => window.__HUMAN_S3_DEBUG__ && window.__HUMAN_S3_DEBUG__.webglOk === true", timeout=15000)

        ff = _start_ffmpeg(out_mp4, fps=9.64) if out_mp4 is not None else None
        t0_wall = time.perf_counter()
        t_start = None
        prev_t = None
        skel_frames_rendered = 0
        audit_shots = []
        overflow_seen = False

        cam_fp = (desc["session_dir"] / "camera.mjpeg").open("rb") if has_cam else None
        try:
            for fi, f in enumerate(frames):
                seg = mm[f["offset_points"] : f["offset_points"] + f["count_points"]]
                stamp = float(f["stamp_sec"]) + float(f["stamp_nanosec"]) * 1e-9
                if t_start is None:
                    t_start = stamp
                dt_sec = 0.104 if (prev_t is None or stamp <= prev_t) else (stamp - prev_t)
                prev_t = stamp

                cells, dstats = grid.encode_xyz_ring(seg["x"], seg["y"], seg["z"], seg["ring"])
                payload = step_perception_frame(
                    cells,
                    tracker,
                    seq=fi + 1,
                    dt_sec=dt_sec,
                    decode_ms=dstats.get("decode_ms", 0.0),
                    valid_cells_override=int(dstats["valid_cells"]),
                    ground_refiner=refiner,
                    env_mapper=env_mapper,
                    preview_encoder=preview_enc,
                )
                outs = adapter.annotate_tracks(payload.get("tracks", []), stamp)
                hr10_first = next(iter(outs.values()), None)
                if any(isinstance(tr.get("skeleton_3d"), list) and len(tr["skeleton_3d"]) == 28 for tr in payload.get("tracks", [])):
                    skel_frames_rendered += 1

                hub.publish(payload)
                need_render = (ff is not None) or (audit_frames is not None and fi in audit_frames) or (keyframe_out is not None and fi == keyframe_idx)
                if need_render:
                    _wait_seq(page, fi + 1)
                    if audit_frames is not None and fi in audit_frames:
                        ov = page.evaluate(
                            "() => ({sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth, "
                            "sh: document.documentElement.scrollHeight, ch: document.documentElement.clientHeight, "
                            "webgl: !!(window.__HUMAN_S3_DEBUG__ && window.__HUMAN_S3_DEBUG__.webglOk)})"
                        )
                        if ov["sw"] > ov["cw"] + 2 or ov["sh"] > ov["ch"] + 2:
                            overflow_seen = True
                        shot_p = shots_dir / f"webui_1080p_{sid}_f{fi:03d}.png"
                        page.screenshot(path=str(shot_p))
                        audit_shots.append(str(shot_p.relative_to(REPO_ROOT)))

                    if ff is not None or (keyframe_out is not None and fi == keyframe_idx):
                        jpg_bytes = page.screenshot(type="jpeg", quality=92)
                        img = Image.open(io.BytesIO(jpg_bytes)).convert("RGB")
                        if has_cam and cam_fp is not None:
                            cam_img, dms = _read_cam_frame(cam_fp, cam_rows, cam_times, f, fi, n_frames)
                            comp = _draw_hr10_pip_overlay(img, cam_img, hr10_first, fi, stamp - t_start, dms, title)
                        else:
                            comp = img
                        if keyframe_out is not None and fi == keyframe_idx:
                            comp.save(keyframe_out)
                        if ff is not None:
                            ff.stdin.write(comp.tobytes())
        finally:
            if cam_fp is not None:
                cam_fp.close()
            if ff is not None:
                ff.stdin.close()
                ret = ff.wait()
                if ret != 0:
                    raise RuntimeError(f"ffmpeg failed ({ret}) for {out_mp4}")
            browser.close()
            server.shutdown()
            server.server_close()
            tracker.close()
            del mm

        info = {
            "sid": sid,
            "frames": n_frames,
            "skeleton_3d_frames": skel_frames_rendered,
            "console_errors": len(console_errors),
            "page_errors": len(page_errors),
            "failed_requests": len(failed_requests),
            "overflow": overflow_seen,
            "audit_screenshots": audit_shots,
            "elapsed_s": round(time.perf_counter() - t0_wall, 1),
        }
        if out_mp4 is not None:
            ff_ok = _verify_mp4_ffmpeg(out_mp4)
            assert ff_ok, f"ffmpeg null decode check FAILED for {out_mp4}"
            info["video"] = {
                "file": out_mp4.name,
                "path": str(out_mp4.relative_to(REPO_ROOT)),
                "frames": n_frames,
                "fps": 9.64,
                "duration_s": round(n_frames / 9.64, 2),
                "bytes": int(out_mp4.stat().st_size),
                "ffmpeg_null_decode_ok": ff_ok,
                "keyframe_png": str(keyframe_out.relative_to(REPO_ROOT)) if keyframe_out else None,
            }
        return info

    with sync_playwright() as p:
        # 1) houdao: full 1920x1080 MP4 + browser audit on upright (f32) & fall suspected (f76)
        r1 = _run_session_on_webui(
            p,
            "cap_20261028_houdao",
            "houdao · 后倒跌倒与直立恢复",
            out_mp4=(videos_dir / "01_houdao_hr10_3d_skeleton_and_camera.mp4") if render_videos else None,
            keyframe_out=videos_dir / "keyframe_01_houdao.png",
            keyframe_idx=76,
            audit_frames=[32, 76],
        )
        print("[Phase 3.3] houdao done:", r1, flush=True)
        browser_audit_scenes.append(r1)
        if "video" in r1:
            videos_summary.append(r1["video"])

        # 2) jixiedaiwanyao: full 1920x1080 MP4 + browser audit on bend (f72)
        r2 = _run_session_on_webui(
            p,
            "cap_20261028_jixiedaiwanyao",
            "jixiedaiwanyao · 困难负例弯腰系鞋带 (0跌倒误报)",
            out_mp4=(videos_dir / "02_jixiedaiwanyao_hr10_hard_neg_skeleton.mp4") if render_videos else None,
            keyframe_out=videos_dir / "keyframe_02_jixiedaiwanyao.png",
            keyframe_idx=72,
            audit_frames=[72],
        )
        print("[Phase 3.3] jixiedaiwanyao done:", r2, flush=True)
        browser_audit_scenes.append(r2)
        if "video" in r2:
            videos_summary.append(r2["video"])

        # 3) huanmandiedao: full 1920x1080 MP4 + browser audit on slow fall floor (f125)
        r3 = _run_session_on_webui(
            p,
            "cap_20261028_huanmandiedao",
            "huanmandiedao · 缓慢跌倒与恢复",
            out_mp4=(videos_dir / "03_huanmandiedao_hr10_slow_fall_skeleton.mp4") if render_videos else None,
            keyframe_out=videos_dir / "keyframe_03_huanmandiedao.png",
            keyframe_idx=125,
            audit_frames=[125],
        )
        print("[Phase 3.3] huanmandiedao done:", r3, flush=True)
        browser_audit_scenes.append(r3)
        if "video" in r3:
            videos_summary.append(r3["video"])

        # 4) Empty scene 224823 browser audit (zero tracks, zero skeleton, zero errors)
        r4 = _run_session_on_webui(
            p,
            "cap_20261015_224823",
            "224823 · 纯空场",
            out_mp4=None,
            keyframe_out=None,
            keyframe_idx=-1,
            audit_frames=[24],
        )
        print("[Phase 3.3] 224823 empty audit done:", r4, flush=True)
        browser_audit_scenes.append(r4)

    grid.close()

    all_clean = all(
        s["console_errors"] == 0 and s["page_errors"] == 0 and s["failed_requests"] == 0 and not s["overflow"]
        for s in browser_audit_scenes
    )
    assert all_clean, f"Headless Chromium audit FAILED: {browser_audit_scenes}"

    audit_doc = {
        "schema": "hr10_phase3_webui_audit_and_videos_v1",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "viewport": "1920x1080",
        "production_code_modified": False,
        "confirmed_enabled": False,
        "semantic_truth": "UNKNOWN",
        "all_scenes_zero_error_zero_overflow": all_clean,
        "scenes": browser_audit_scenes,
        "videos": videos_summary,
    }
    out_json = evidence_dir / "PHASE3_BROWSER_AUDIT.json"
    out_json.write_text(json.dumps(audit_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[Phase 3.3] ALL CLEAN ({all_clean}) | {len(videos_summary)} MP4s verified -> {out_json}", flush=True)
    return audit_doc


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models-dir", type=Path, default=REPO_ROOT / "ML" / "models" / "hr10_skeleton")
    ap.add_argument("--evidence-dir", type=Path, default=REPO_ROOT / "docs" / "evidence" / "2026-11-29_hr10_skeleton_memory")
    ap.add_argument("--skip-videos", action="store_true")
    args = ap.parse_args()
    run_browser_audit_and_mp4s(args.models_dir, args.evidence_dir, render_videos=not args.skip_videos)


if __name__ == "__main__":
    main()
