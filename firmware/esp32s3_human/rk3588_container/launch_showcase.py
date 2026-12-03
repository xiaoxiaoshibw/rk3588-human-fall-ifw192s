"""One-command local Full-Showcase launcher for the RK3588 3D Human Recognition,
Posture Detection & Fall Monitoring interactive WebUI (:8896).

Automatically resolves local repo paths (read-only on data/sessions and ML/models):
  - Native C++17 library: firmware/esp32s3_human/build/libhuman_tracker.{dll,so}
  - IFW192S calibration CSVs: src/inno_lidar_ros/config/ifw192s/
  - Read-only session catalog: data/sessions/
  - Optional read-only HR-09 v2 pure-NumPy shadow models: ML/models/hr09_ifw192s_v2/
  - Optional read-only HR-10 SKEL15 pure-NumPy shadow models (default ON when present): ML/models/hr10_skeleton/

Usage:
  python -B firmware/esp32s3_human/rk3588_container/launch_showcase.py
  python -B firmware/esp32s3_human/rk3588_container/launch_showcase.py --start-mode demo6
  python -B firmware/esp32s3_human/rk3588_container/launch_showcase.py --foxglove-url ws://192.168.31.58:8765 --start-mode foxglove
"""
import argparse
import os
from pathlib import Path
import sys

# Avoid OpenBLAS/OMP multi-thread contention with browser WebGL on small pure-NumPy mats
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")

HERE = Path(__file__).resolve().parent
S3_DIR = HERE.parent
REPO_ROOT = S3_DIR.parent.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import human_s3_service  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--start-mode",
        choices=("session", "demo", "demo6", "foxglove"),
        default="session",
        help="Initial source on startup (all other sources remain one-click switchable in the browser)",
    )
    parser.add_argument("--session-id", default="cap_20261028_houdao", help="Default session ID when --start-mode session")
    parser.add_argument("--foxglove-url", default="ws://192.168.31.58:8765")
    parser.add_argument("--live-camera-url", default="")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8896)
    parser.add_argument("--fps", type=float, default=10.0)
    parser.add_argument("--disable-hr09", action="store_true", default=False)
    parser.add_argument("--disable-hr10", action="store_true", default=False)
    args = parser.parse_args()

    lib_name = "libhuman_tracker.dll" if os.name == "nt" else "libhuman_tracker.so"
    lib_path = S3_DIR / "build" / lib_name
    az_csv = REPO_ROOT / "src" / "inno_lidar_ros" / "config" / "ifw192s" / "ifw192s_azimuth_192x256.csv"
    el_csv = REPO_ROOT / "src" / "inno_lidar_ros" / "config" / "ifw192s" / "ifw192s_elevation_192x256.csv"
    sessions_dir = REPO_ROOT / "data" / "sessions"
    hr09_dir = REPO_ROOT / "ML" / "models" / "hr09_ifw192s_v2"
    hr10_dir = REPO_ROOT / "ML" / "models" / "hr10_skeleton"

    argv = [
        "--input-mode", args.start_mode,
        "--lib", str(lib_path),
        "--azimuth", str(az_csv),
        "--elevation", str(el_csv),
        "--host", args.host,
        "--http-port", str(args.port),
        "--replay-fps", str(args.fps),
    ]
    if sessions_dir.is_dir():
        argv.extend(["--sessions-dir", str(sessions_dir)])
    if args.start_mode == "session":
        sdir = sessions_dir / args.session_id
        if sdir.is_dir():
            argv.extend(["--session", str(sdir)])
        else:
            argv[1] = "demo"
    if args.start_mode == "foxglove":
        argv.extend(["--foxglove-url", args.foxglove_url])
    if args.live_camera_url:
        argv.extend(["--live-camera-url", args.live_camera_url])
    if hr09_dir.is_dir() and not args.disable_hr09:
        argv.extend(["--hr09-models-dir", str(hr09_dir)])
    else:
        argv.append("--disable-hr09-shadow")
    if hr10_dir.is_dir() and not args.disable_hr10:
        argv.extend(["--hr10-models-dir", str(hr10_dir)])
    else:
        argv.append("--disable-hr10-shadow")

    human_s3_service.main(argv)


if __name__ == "__main__":
    main()
