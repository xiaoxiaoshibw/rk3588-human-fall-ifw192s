# RK3588 人体看板（8896）

## 从仓库根目录构建

板上已有 `slam-localization:noetic` 时可省略下方的 `--build-arg`。普通 Linux 主机可用 Ubuntu 基础镜像，首次构建需联网安装 g++、Python 和 NumPy。

```sh
docker build --build-arg BASE_IMAGE=ubuntu:22.04 \
  -f firmware/esp32s3_human/rk3588_container/Dockerfile -t lidar-human-s3:latest .
docker run --rm -p 127.0.0.1:8896:8896 -e HUMAN_S3_INPUT_MODE=demo6 lidar-human-s3:latest
```

打开 [看板](http://127.0.0.1:8896/) 或 [健康检查](http://127.0.0.1:8896/healthz)。demo6 为合成场景。镜像内默认监听所有接口，示例只在本机发布端口。使用 host 网络时请单独设置 `HUMAN_S3_HTTP_HOST` 或限制入站访问。

- Foxglove 模式需把 `src/inno_lidar_ros/config/ifw192s` 只读挂载到 `/config/calibration`，并设置容器可达的 `HUMAN_S3_FOXGLOVE_URL`。默认地址指向容器自身的 8765 端口。
- 串口模式需映射设备，并通过 `HUMAN_S3_SERIAL_PORT` 指定容器内路径（默认 `/dev/ttyACM0`）。升级前请显式配置原设备路径。
- Dockerfile 的每条 COPY 使用一个仓库相对文件路径。新增文件时同步更新 Dockerfile.dockerignore 和分支发布清单。部署脚本从 COPY 生成上传列表。

## 更新已有板端服务

脚本仅用于已有 Compose 栈、`.env` 和名为 `lidar-human-s3` 的容器。要求服务镜像为 `lidar-human-s3:latest`，构建上下文为板端 repo 根，Dockerfile 为 `deploy/rk3588_containers/human_s3/Dockerfile`。脚本会更新配置、重建并重启该服务、保存环境地图。执行前设置以下环境变量。

| 变量 | 用途 |
| --- | --- |
| HUMAN_S3_SSH_HOST | 必填，SSH 用户名和主机，支持 SSH 别名 |
| HUMAN_S3_REMOTE_ROOT | 必填，板上含 repo 和 env_maps 的安装根目录绝对路径 |
| HUMAN_S3_BOARD_HOST | HTTP 验证主机，默认取 SSH 主机名。使用 SSH 别名时可另填可达地址 |
| HUMAN_S3_BROWSER_AUDIT | 默认关闭。设为 1 需本地 Playwright 和历史 evidence 中的 run_benchmarks_and_audit 模块 |

从根目录执行 `.venv/bin/python firmware/esp32s3_human/rk3588_container/deploy_human_s3_3d.py`。备份失败时脚本停止。每次运行将恢复命令写入本机 `docs/evidence/human_s3_<运行编号>/rollback.sh`。在板端用 sh 执行对应脚本，可恢复 Compose、.env 和容器镜像。源码与环境地图不在恢复范围内。备份包含配置，请限制访问并按需清理旧版本。
