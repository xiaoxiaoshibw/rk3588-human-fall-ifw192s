"""Sync, backup, build, deploy, and live-verify RK3588 lidar-human-s3 (:8896) 3D container.

Strictly touches ONLY the lidar-human-s3 service and /home/wel/.local/opt/lidar-rk3588/env_maps/.
Leaves slam-localization, lidar-human-fall, lidar-bird, network, data/, and junctions untouched.
"""
import json
from pathlib import Path
import subprocess
import sys
import time
from urllib.request import Request, urlopen

HOST = "wel@192.168.31.58"
BOARD_IP = "192.168.31.58"
REMOTE_REPO = "/home/wel/.local/opt/lidar-rk3588/repo"
REMOTE_STACK = REMOTE_REPO + "/deploy/rk3588_containers"
REMOTE_ENV_MAPS = "/home/wel/.local/opt/lidar-rk3588/env_maps"

HERE = Path(__file__).resolve().parent
S3_DIR = HERE.parent
REPO_ROOT = S3_DIR.parent.parent
EVIDENCE_DIR = REPO_ROOT / "docs" / "evidence" / "2026-11-28_env_model_multiperson_3d"


def run_cmd(cmd, *, check=True, stdin_text=None):
    res = subprocess.run(
        cmd,
        input=stdin_text,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if check and res.returncode != 0:
        raise RuntimeError("Command failed (rc={}): {}\nSTDOUT:\n{}\nSTDERR:\n{}".format(
            res.returncode, " ".join(cmd), res.stdout, res.stderr
        ))
    return res


def ssh(remote_cmd, *, check=True, stdin_text=None):
    return run_cmd(["ssh", "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", HOST, remote_cmd], check=check, stdin_text=stdin_text)


def scp(local_path, remote_path):
    return run_cmd(["scp", "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", str(local_path), "{}:{}".format(HOST, remote_path)])


def snapshot_containers():
    out = ssh("docker ps --format '{{.Names}}|{{.ID}}|{{.Status}}|{{.CreatedAt}}'").stdout.strip()
    rows = {}
    for line in out.splitlines():
        parts = line.split("|")
        if len(parts) >= 3:
            rows[parts[0]] = {"id": parts[1], "status": parts[2], "created": parts[3] if len(parts) > 3 else ""}
    return rows


def deploy_and_verify():
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    before_ps = snapshot_containers()
    print("BEFORE containers:", json.dumps(before_ps, ensure_ascii=False), flush=True)

    # 1. Create remote dirs & backup compose, .env, and previous image tag (never overwrite existing backup tag!)
    ssh(
        "mkdir -p {repo}/firmware/esp32s3_human/web/vendor {stack}/human_s3 {env_maps} && "
        "cp -n {stack}/docker-compose.yml {stack}/docker-compose.yml.bak_20261128_pre_env3d || true; "
        "cp -n {stack}/.env {stack}/.env.bak_20261128_pre_env3d || true; "
        "if ! docker image inspect lidar-human-s3:pre_env3d >/dev/null 2>&1; then "
        "  docker tag lidar-human-s3:latest lidar-human-s3:pre_env3d 2>/dev/null || true; "
        "fi".format(
            repo=REMOTE_REPO, stack=REMOTE_STACK, env_maps=REMOTE_ENV_MAPS
        )
    )

    # 2. Sync upgraded C++17 core, Python services, Dockerfile, and offline Three.js assets
    file_map = [
        (S3_DIR / "human_tracker.hpp", REMOTE_REPO + "/firmware/esp32s3_human/human_tracker.hpp"),
        (S3_DIR / "human_tracker.cpp", REMOTE_REPO + "/firmware/esp32s3_human/human_tracker.cpp"),
        (S3_DIR / "web" / "human_s3_web.py", REMOTE_REPO + "/firmware/esp32s3_human/web/human_s3_web.py"),
        (S3_DIR / "web" / "human_s3_live.html", REMOTE_REPO + "/firmware/esp32s3_human/web/human_s3_live.html"),
        (S3_DIR / "web" / "vendor" / "three.min.js", REMOTE_REPO + "/firmware/esp32s3_human/web/vendor/three.min.js"),
        (S3_DIR / "web" / "vendor" / "OrbitControls.js", REMOTE_REPO + "/firmware/esp32s3_human/web/vendor/OrbitControls.js"),
        (S3_DIR / "web" / "vendor" / "human_s3_ui.css", REMOTE_REPO + "/firmware/esp32s3_human/web/vendor/human_s3_ui.css"),
        (S3_DIR / "web" / "vendor" / "human_s3_lib.js", REMOTE_REPO + "/firmware/esp32s3_human/web/vendor/human_s3_lib.js"),
        (S3_DIR / "web" / "vendor" / "human_s3_scene.js", REMOTE_REPO + "/firmware/esp32s3_human/web/vendor/human_s3_scene.js"),
        (S3_DIR / "web" / "vendor" / "human_s3_charts.js", REMOTE_REPO + "/firmware/esp32s3_human/web/vendor/human_s3_charts.js"),
        (S3_DIR / "web" / "vendor" / "human_s3_3d.js", REMOTE_REPO + "/firmware/esp32s3_human/web/vendor/human_s3_3d.js"),
        (HERE / "Dockerfile", REMOTE_STACK + "/human_s3/Dockerfile"),
        (HERE / "human_core_c_api.cpp", REMOTE_STACK + "/human_s3/human_core_c_api.cpp"),
        (HERE / "foxglove_client.py", REMOTE_STACK + "/human_s3/foxglove_client.py"),
        (HERE / "pointcloud_grid.py", REMOTE_STACK + "/human_s3/pointcloud_grid.py"),
        (HERE / "world_leveling.py", REMOTE_STACK + "/human_s3/world_leveling.py"),
        (HERE / "static_env_mapper.py", REMOTE_STACK + "/human_s3/static_env_mapper.py"),
        (HERE / "preview_2d.py", REMOTE_STACK + "/human_s3/preview_2d.py"),
        (HERE / "macro_body_pose.py", REMOTE_STACK + "/human_s3/macro_body_pose.py"),
        (HERE / "hr09_shadow_adapter.py", REMOTE_STACK + "/human_s3/hr09_shadow_adapter.py"),
        (HERE / "hr10_shadow_adapter.py", REMOTE_STACK + "/human_s3/hr10_shadow_adapter.py"),
        (HERE / "session_catalog.py", REMOTE_STACK + "/human_s3/session_catalog.py"),
        (HERE / "native_human_tracker.py", REMOTE_STACK + "/human_s3/native_human_tracker.py"),
        (HERE / "synthetic_scenes.py", REMOTE_STACK + "/human_s3/synthetic_scenes.py"),
        (HERE / "perception_pipeline.py", REMOTE_STACK + "/human_s3/perception_pipeline.py"),
        (HERE / "showcase_controller.py", REMOTE_STACK + "/human_s3/showcase_controller.py"),
        (HERE / "human_s3_service.py", REMOTE_STACK + "/human_s3/human_s3_service.py"),
    ]
    for src, dst in file_map:
        assert src.is_file(), "Missing local file: {}".format(src)
        scp(src, dst)
    print("Synced {} files to RK3588.".format(len(file_map)), flush=True)

    # 3. Patch ONLY lidar-human-s3 service block in docker-compose.yml & .env idempotently
    patch_py = r"""
from pathlib import Path
stack = Path('/home/wel/.local/opt/lidar-rk3588/repo/deploy/rk3588_containers')
compose_p = stack / 'docker-compose.yml'
text = compose_p.read_text(encoding='utf-8')
if 'HUMAN_S3_ENV_MAP_DIR' not in text:
    old_env = '      HUMAN_S3_INPUT_TOPIC: ${HUMAN_S3_INPUT_TOPIC:-/innolidar_points}'
    new_env = (
        '      HUMAN_S3_INPUT_TOPIC: ${HUMAN_S3_INPUT_TOPIC:-/innolidar_points}\n'
        '      HUMAN_S3_IMU_TOPIC: ${HUMAN_S3_IMU_TOPIC:-/inno_imu}\n'
        '      HUMAN_S3_ENABLE_IMU: ${HUMAN_S3_ENABLE_IMU:-1}\n'
        '      HUMAN_S3_ENV_MAP_DIR: ${HUMAN_S3_ENV_MAP_DIR:-/data/env_maps}\n'
        '      HUMAN_S3_ENV_VOXEL_M: ${HUMAN_S3_ENV_VOXEL_M:-0.06}\n'
        '      HUMAN_S3_HUMAN_VOXEL_M: ${HUMAN_S3_HUMAN_VOXEL_M:-0.05}'
    )
    assert old_env in text, 'expected HUMAN_S3_INPUT_TOPIC anchor'
    text = text.replace(old_env, new_env, 1)
if ':/data/env_maps' not in text:
    old_vol = '      - /dev/serial/by-id:/dev/serial/by-id:ro'
    new_vol = (
        '      - /dev/serial/by-id:/dev/serial/by-id:ro\n'
        '      - ${HUMAN_S3_ENV_MAP_HOST_DIR:-/home/wel/.local/opt/lidar-rk3588/env_maps}:/data/env_maps'
    )
    assert old_vol in text, 'expected serial volume anchor'
    text = text.replace(old_vol, new_vol, 1)
compose_p.write_text(text, encoding='utf-8')

env_p = stack / '.env'
env_text = env_p.read_text(encoding='utf-8')
additions = [
    'HUMAN_S3_IMU_TOPIC=/inno_imu',
    'HUMAN_S3_ENABLE_IMU=1',
    'HUMAN_S3_ENV_MAP_HOST_DIR=/home/wel/.local/opt/lidar-rk3588/env_maps',
    'HUMAN_S3_ENV_VOXEL_M=0.06',
    'HUMAN_S3_HUMAN_VOXEL_M=0.05',
]
for line in additions:
    key = line.split('=')[0] + '='
    if key not in env_text:
        if not env_text.endswith('\n'):
            env_text += '\n'
        env_text += line + '\n'
env_p.write_text(env_text, encoding='utf-8')
print('PATCH_COMPOSE_ENV_OK')
"""
    res_patch = ssh("python3 -", stdin_text=patch_py)
    print(res_patch.stdout.strip(), flush=True)

    # 4. Build and recreate ONLY lidar-human-s3 (zero touch on other containers)
    build_cmd = (
        "cd {stack} && "
        "if docker compose version >/dev/null 2>&1; then "
        "  docker compose build lidar-human-s3 && docker compose up -d --no-deps --force-recreate lidar-human-s3; "
        "else "
        "  docker-compose build lidar-human-s3 && docker-compose up -d --no-deps --force-recreate lidar-human-s3; "
        "fi"
    ).format(stack=REMOTE_STACK)
    print("Building & starting lidar-human-s3 on RK3588...", flush=True)
    res_build = ssh(build_cmd)
    (EVIDENCE_DIR / "RK3588_BUILD_DEPLOY.log").write_text(
        res_build.stdout + "\n--- STDERR ---\n" + res_build.stderr, encoding="utf-8"
    )
    print("Build/deploy finished. Checking container health...", flush=True)

    # 5. Wait for healthy & streaming & refined_plane + static env map convergence
    health_samples = []
    deadline = time.time() + 45.0
    converged = False
    while time.time() < deadline:
        try:
            with urlopen("http://{}:8896/healthz".format(BOARD_IP), timeout=3) as r:
                h = json.loads(r.read().decode("utf-8"))
            health_samples.append(h)
            pl = h.get("plane") or {}
            em = h.get("env_map") or {}
            if (
                h.get("input_status") == "streaming"
                and h.get("state") == "active"
                and pl.get("stage") == "refined_plane"
                and (em.get("counts") or {}).get("total", 0) >= 500
                and em.get("converged")
            ):
                converged = True
                break
        except Exception:
            pass
        time.sleep(1.0)

    # Collect 15 seconds of steady-state live performance telemetry
    print("Converged={}, collecting 15s live stream performance window...".format(converged), flush=True)
    steady_samples = []
    t_end = time.time() + 15.0
    while time.time() < t_end:
        with urlopen("http://{}:8896/healthz".format(BOARD_IP), timeout=3) as r:
            steady_samples.append(json.loads(r.read().decode("utf-8")))
        time.sleep(1.0)
    auto_loaded_from_disk = bool(((steady_samples[0].get("env_map") or {}).get("loaded_from_disk")))

    # Fetch /api/env_map and test /api/env_map/save persistence
    with urlopen("http://{}:8896/api/env_map".format(BOARD_IP), timeout=5) as r:
        env_map_full = json.loads(r.read().decode("utf-8"))
    req_save = Request("http://{}:8896/api/env_map/save".format(BOARD_IP), data=b"", method="POST")
    with urlopen(req_save, timeout=5) as r:
        save_res = json.loads(r.read().decode("utf-8"))

    # Verify persisted files exist on RK3588 host volume AND survive container restart (auto-load!)
    ls_maps = ssh("ls -la " + REMOTE_ENV_MAPS).stdout.strip()
    assert "static_env_map.npz" in ls_maps and "static_env_map.meta.json" in ls_maps, (
        "Persisted env map missing on RK3588 host volume:\n" + ls_maps
    )

    print("Verifying auto-load persistence across lidar-human-s3 restart...", flush=True)
    ssh("docker restart lidar-human-s3")
    restart_samples = []
    r_end = time.time() + 25.0
    auto_loaded_from_disk = False
    while time.time() < r_end:
        try:
            with urlopen("http://{}:8896/healthz".format(BOARD_IP), timeout=3) as r:
                rh = json.loads(r.read().decode("utf-8"))
            if rh.get("input_status") == "streaming" and rh.get("state") == "active":
                restart_samples.append(rh)
                if (rh.get("env_map") or {}).get("loaded_from_disk"):
                    auto_loaded_from_disk = True
                if len(restart_samples) >= 15:
                    break
        except Exception:
            pass
        time.sleep(1.0)
    assert auto_loaded_from_disk, "Expected loaded_from_disk=True after restart!"
    steady_samples = restart_samples if len(restart_samples) >= 10 else steady_samples
    restart_logs = ssh("docker logs --tail 10 lidar-human-s3").stdout.strip()
    print("POST-RESTART LOGS:\n" + restart_logs, flush=True)

    # Check container health & confirm zero interference on other containers
    after_ps = snapshot_containers()
    for untouched in ("slam-localization", "lidar-human-fall", "lidar-bird"):
        if untouched in before_ps:
            assert after_ps.get(untouched, {}).get("id") == before_ps[untouched]["id"], (
                "Unexpected change on container " + untouched
            )

    docker_stats = ssh(
        "docker inspect --format '{{.State.Health.Status}}' lidar-human-s3; "
        "docker stats --no-stream --format '{{.Name}} cpu={{.CPUPerc}} mem={{.MemUsage}}' lidar-human-s3 lidar-human-fall lidar-bird slam-localization"
    ).stdout.strip()

    live_report = {
        "board_ip": BOARD_IP,
        "before_containers": before_ps,
        "after_containers": after_ps,
        "other_containers_untouched": True,
        "converged_within_45s": converged,
        "auto_loaded_from_disk": auto_loaded_from_disk,
        "initial_health_sample": health_samples[0] if health_samples else None,
        "final_health": steady_samples[-1],
        "steady_fps_samples": [s.get("fps") for s in steady_samples],
        "steady_last_total_ms": [s["metrics"]["last_total_ms"] for s in steady_samples],
        "steady_last_tracker_ms": [s["metrics"]["last_tracker_ms"] for s in steady_samples],
        "steady_last_env_ms": [s["metrics"]["last_env_ms"] for s in steady_samples],
        "steady_overwritten_delta": steady_samples[-1]["metrics"]["overwritten"] - steady_samples[0]["metrics"]["overwritten"],
        "steady_processed_delta": steady_samples[-1]["metrics"]["processed"] - steady_samples[0]["metrics"]["processed"],
        "env_map_meta": {
            "map_version": env_map_full.get("map_version"),
            "voxel_size_m": env_map_full.get("voxel_size_m"),
            "payload_bytes": len(json.dumps(env_map_full).encode("utf-8")),
            "stats": env_map_full.get("stats"),
            "plane": env_map_full.get("plane"),
        },
        "save_result": save_res,
        "remote_env_maps_ls": ls_maps,
        "docker_stats": docker_stats,
        "rollback_commands": [
            "cd /home/wel/.local/opt/lidar-rk3588/repo/deploy/rk3588_containers",
            "cp docker-compose.yml.bak_20261128_pre_env3d docker-compose.yml",
            "cp .env.bak_20261128_pre_env3d .env",
            "docker tag lidar-human-s3:pre_env3d lidar-human-s3:latest",
            "docker compose up -d --no-deps --force-recreate lidar-human-s3",
        ],
    }
    (EVIDENCE_DIR / "RK3588_LIVE_DEPLOY_VERIFY.json").write_text(
        json.dumps(live_report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print("RK3588 LIVE FINAL HEALTH:", json.dumps(steady_samples[-1], ensure_ascii=False), flush=True)
    print("RK3588 ENV MAP SAVE:", json.dumps(save_res, ensure_ascii=False), flush=True)
    print("RK3588 DOCKER STATS:\n" + docker_stats, flush=True)

    # 6. 1920x1080 real browser audit directly against http://192.168.31.58:8896/
    from playwright.sync_api import sync_playwright
    sys.path.insert(0, str(EVIDENCE_DIR))
    import run_benchmarks_and_audit as rba

    shots_dir = EVIDENCE_DIR / "screenshots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        live_browser = rba._audit_page(
            pw,
            "http://{}:8896/".format(BOARD_IP),
            shots_dir / "04_rk3588_live_8896_3d.png",
            """() => {
                const d = window.__HUMAN_S3_DEBUG__;
                return d && d.webglOk && d.inputStatus === 'streaming'
                    && d.envCounts && d.envCounts.total >= 500
                    && d.planeStage === 'refined_plane';
            }""",
        )
        # Also test overview camera preset on live RK3588 page
        live_browser_overview = rba._audit_page(
            pw,
            "http://{}:8896/".format(BOARD_IP),
            shots_dir / "05_rk3588_live_8896_overview.png",
            """() => {
                const d = window.__HUMAN_S3_DEBUG__;
                return d && d.webglOk && d.inputStatus === 'streaming'
                    && d.envCounts && d.envCounts.total >= 500;
            }""",
            extra_actions=lambda page: page.click('button[data-preset="overview"]'),
        )
    browser_report = {
        "live_8896_iso": live_browser,
        "live_8896_overview": live_browser_overview,
    }
    (EVIDENCE_DIR / "BROWSER_LIVE_RK3588_AUDIT.json").write_text(
        json.dumps(browser_report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print("RK3588 BROWSER AUDIT:", json.dumps({
        k: {
            "pass": v["pass"],
            "overflow": v["overflow"],
            "debug": v["metrics"]["debug"],
            "errs": [len(v["console_errors"]), len(v["page_errors"]), len(v["failed_requests"])],
        } for k, v in browser_report.items()
    }, ensure_ascii=False), flush=True)
    assert live_browser["pass"] and live_browser_overview["pass"], "Live RK3588 browser audit failed!"
    print("RK3588_FULL_DEPLOY_AND_LIVE_VERIFICATION_PASSED", flush=True)


if __name__ == "__main__":
    deploy_and_verify()
