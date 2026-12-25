# RK3588 dual-mode container for 3D static environment modeling + multi-person human WebUI (:8896)
#   - Default HUMAN_S3_INPUT_MODE=foxglove: runs firmware/esp32s3_human C++17 multi-person core as
#     native ARM64 .so subscribing read-only to Foxglove ws://127.0.0.1:8765 (/innolidar_points + /inno_imu)
#   - Optional HUMAN_S3_INPUT_MODE=serial: bridges physical ESP32-S3 UART (/dev/ttyACM4) into :8896 WebUI
#
# Offline RK3588 build reusing existing local slam-localization:noetic image (already has g++, python3.8, numpy):
#   docker build --build-arg BASE_IMAGE=slam-localization:noetic \
#     -f firmware/esp32s3_human/rk3588_container/Dockerfile -t lidar-human-s3:latest .
ARG BASE_IMAGE=slam-localization:noetic
FROM ${BASE_IMAGE}

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HUMAN_S3_INPUT_MODE=foxglove \
    HUMAN_S3_FOXGLOVE_URL=ws://127.0.0.1:8765 \
    HUMAN_S3_INPUT_TOPIC=/innolidar_points \
    HUMAN_S3_IMU_TOPIC=/inno_imu \
    HUMAN_S3_ENABLE_IMU=1 \
    HUMAN_S3_HTTP_HOST=0.0.0.0 \
    HUMAN_S3_HTTP_PORT=8896 \
    HUMAN_S3_MOUNT_PITCH_DEG=26.0 \
    HUMAN_S3_MOUNT_ROLL_DEG=0.0 \
    HUMAN_S3_PLANAR_VETO=1 \
    HUMAN_S3_VERTICAL_LOCK=1 \
    HUMAN_S3_ENV_MAP_DIR=/data/env_maps \
    HUMAN_S3_ENV_VOXEL_M=0.06 \
    HUMAN_S3_HUMAN_VOXEL_M=0.05 \
    HUMAN_S3_TRACKER_LIB=/app/libhuman_tracker.so \
    HUMAN_S3_AZIMUTH_CSV=/config/calibration/ifw192s_azimuth_192x256.csv \
    HUMAN_S3_ELEVATION_CSV=/config/calibration/ifw192s_elevation_192x256.csv \
    HUMAN_S3_SERIAL_PORT=/dev/ttyACM0 \
    HUMAN_S3_CALIBRATION_BIN=/config/s3_runtime/calibration_sdk_geometry.bin \
    HUMAN_S3_VENDOR_DIR=/config/s3_runtime/vendor

RUN if ! command -v g++ >/dev/null 2>&1 || ! python3 -c "import numpy" >/dev/null 2>&1; then \
        apt-get update && \
        apt-get install -y --no-install-recommends g++ python3 python3-numpy ca-certificates && \
        rm -rf /var/lib/apt/lists/*; \
    fi

WORKDIR /app

COPY firmware/esp32s3_human/human_tracker.hpp /app/core/human_tracker.hpp
COPY firmware/esp32s3_human/human_tracker.cpp /app/core/human_tracker.cpp
COPY firmware/esp32s3_human/web/human_s3_web.py /app/human_s3_web.py
COPY firmware/esp32s3_human/web/human_s3_live.html /app/human_s3_live.html
COPY firmware/esp32s3_human/web/vendor/OrbitControls.js /app/vendor/OrbitControls.js
COPY firmware/esp32s3_human/web/vendor/human_s3_3d.js /app/vendor/human_s3_3d.js
COPY firmware/esp32s3_human/web/vendor/human_s3_charts.js /app/vendor/human_s3_charts.js
COPY firmware/esp32s3_human/web/vendor/human_s3_lib.js /app/vendor/human_s3_lib.js
COPY firmware/esp32s3_human/web/vendor/human_s3_scene.js /app/vendor/human_s3_scene.js
COPY firmware/esp32s3_human/web/vendor/human_s3_ui.css /app/vendor/human_s3_ui.css
COPY firmware/esp32s3_human/web/vendor/three.min.js /app/vendor/three.min.js
COPY firmware/esp32s3_human/rk3588_container/human_core_c_api.cpp /app/human_core_c_api.cpp
COPY firmware/esp32s3_human/rk3588_container/foxglove_client.py /app/foxglove_client.py
COPY firmware/esp32s3_human/rk3588_container/pointcloud_grid.py /app/pointcloud_grid.py
COPY firmware/esp32s3_human/rk3588_container/world_leveling.py /app/world_leveling.py
COPY firmware/esp32s3_human/rk3588_container/static_env_mapper.py /app/static_env_mapper.py
COPY firmware/esp32s3_human/rk3588_container/preview_2d.py /app/preview_2d.py
COPY firmware/esp32s3_human/rk3588_container/macro_body_pose.py /app/macro_body_pose.py
COPY firmware/esp32s3_human/rk3588_container/hr09_shadow_adapter.py /app/hr09_shadow_adapter.py
COPY firmware/esp32s3_human/rk3588_container/hr10_shadow_adapter.py /app/hr10_shadow_adapter.py
COPY firmware/esp32s3_human/rk3588_container/session_catalog.py /app/session_catalog.py
COPY firmware/esp32s3_human/rk3588_container/native_human_tracker.py /app/native_human_tracker.py
COPY firmware/esp32s3_human/rk3588_container/synthetic_scenes.py /app/synthetic_scenes.py
COPY firmware/esp32s3_human/rk3588_container/perception_pipeline.py /app/perception_pipeline.py
COPY firmware/esp32s3_human/rk3588_container/showcase_controller.py /app/showcase_controller.py
COPY firmware/esp32s3_human/rk3588_container/human_s3_service.py /app/human_s3_service.py

# Compile exact firmware/esp32s3_human C++17 core into native ARM64/x86_64 shared library.
RUN g++ -O3 -std=c++17 -shared -fPIC -Wall -Wextra -Werror \
        -I/app/core \
        /app/human_core_c_api.cpp \
        /app/core/human_tracker.cpp \
        -o /app/libhuman_tracker.so && \
    python3 -B -W error -c "import sys; sys.path.insert(0, '/app'); import native_human_tracker, pointcloud_grid, foxglove_client, world_leveling, static_env_mapper, preview_2d, macro_body_pose, hr09_shadow_adapter, hr10_shadow_adapter, session_catalog, synthetic_scenes, perception_pipeline, showcase_controller, human_s3_service; t = native_human_tracker.NativeHumanTracker('/app/libhuman_tracker.so'); assert t.workspace_bytes == 1032192; t.close(); print('HUMAN_S3_3D_IMAGE_VERIFY_OK', t.workspace_bytes, t.tracker_bytes)"

EXPOSE 8896

HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
    CMD python3 -B -c "import os, urllib.request; port=os.environ.get('HUMAN_S3_HTTP_PORT','8896'); urllib.request.urlopen('http://127.0.0.1:{}/healthz'.format(port), timeout=2).read()"

ENTRYPOINT ["python3", "-u", "-B", "/app/human_s3_service.py"]
CMD []
