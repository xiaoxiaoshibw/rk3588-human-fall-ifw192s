# 项目当前状态

## 2026-12-02 物理宏体态引擎 P0/P1 几何加固与 P2 显示源集成（Codex CLI 只读决策 GO，本地闭环 / 未部署 / 未 commit）

- 由 `codex cli` 在严格只读沙箱复跑 16 段实采与 `demo6` 后给出 **GO** 决策（决策原文归档于 [CODEX_DECISION.md](evidence/2026-12-02_macro_body_opt/CODEX_DECISION.md)）：批准本轮聚焦三项高确定性优化（P0 低位证据与渐进截断保护、P1 站姿身高记忆 $H_0$ 与尺度归一化、P2 `macro_body` 显示来源与回退），明确暂缓 C++17 `human_tracker.cpp`、HR-10 推理内核、静态地图/解码/PNG/回放缓存深拷贝改动；严守全部红线（`data/` 与 junction 只读、`pc_apps/human_ml/frame_feature.py` SHA256 `6d437bc2...`、`ML/models/` 及历史 evidence 零改动，Python 3.8.10 + NumPy 1.17.4、离线 Three.js r128 零 CDN，未部署 RK3588、未执行 Git 写操作；保持 `confirmed_enabled=false`、`semantic_truth=UNKNOWN`、`real_human_mpjpe_mm=UNKNOWN`、`rk3588_board_latency_ms=UNKNOWN`、`camera_enters_algorithm=false`）：
  1. **P0 低位几何证据与渐进截断保护（[macro_body_pose.py](../firmware/esp32s3_human/rk3588_container/macro_body_pose.py)）**：分离“观测点靠近地面”与“观测到横卧躯体”，新增偏航无关 2×2 水平 PCA 展开（`horiz_major_span_m`/`horiz_minor_span_m`/`hv_aspect_ratio`）、IFW192S 有效列边界检测及同轨渐进丢失可观测性保护（`observability_ok` / `observability_reason`），可观测性不足时显式输出 `unknown` 并阻断其污染 $H_0$ 与倾倒历史（`collapse_score=0.0`）；独立开关 `enable_p0_low_trunc=True`。
  2. **P1 站姿身高记忆 $H_0$ 与尺度归一化（[macro_body_pose.py](../firmware/esp32s3_human/rk3588_container/macro_body_pose.py)）**：引入无量纲垂向重心占比 `z50_over_z95` 区分真站立与椅坐、抗离群点且防坐蹲拉低的多帧站姿参考 $H_0$、长间隔 ID 重用复位与家具遮挡下肢补偿，消除绝对高度硬门对矮个/远距站姿的误判；独立开关 `enable_p1_height_norm=True`。
  3. **P2 物理姿态显示来源、自动回退与统一三类对照（[perception_pipeline.py](../firmware/esp32s3_human/rk3588_container/perception_pipeline.py)、[human_s3_service.py](../firmware/esp32s3_human/rk3588_container/human_s3_service.py)、[showcase_controller.py](../firmware/esp32s3_human/rk3588_container/showcase_controller.py)、[human_s3_live.html](../firmware/esp32s3_human/web/human_s3_live.html)、[human_s3_lib.js](../firmware/esp32s3_human/web/vendor/human_s3_lib.js)、[human_s3_3d.js](../firmware/esp32s3_human/web/vendor/human_s3_3d.js)、[human_s3_scene.js](../firmware/esp32s3_human/web/vendor/human_s3_scene.js)）**：`#selSemSource` 新增可选 `macro_body`（`物理宏体态`），`auto` 保持 ML 优先且仅当 HR-09/HR-10 均不可用时逐轨自动回退至物理姿态（`unknown` 则诚实回退 `geom`）；统一三类多源一致性（`posture_consensus`）同时保留原始四类与旧双影子字段；物理指标绝不填入 `posture_probs`/`fall_event_prob`/`semantic_confidence` 或增加 `fall_consensus.agree_count`；修复暂停切源与停用侧车时 SSE 帧广播事件名及 `BoundedReplayCache` 命中重标注，保证 API / 列表 / 选中卡 / 3D 标签零延迟一致且不重复推入波形尾迹。
- **固定分母 2,128 帧四组消融与 P2 纯显示等价（[ABLATION_FINAL.json](evidence/2026-12-02_macro_body_opt/ABLATION_FINAL.json)、[P2_DISPLAY_PARITY.json](evidence/2026-12-02_macro_body_opt/P2_DISPLAY_PARITY.json)）**：
  - **严格零回归**：四组消融与五组 P2 显示配置在 16 段实采上达成 **`cpp_sha256` 16/16、`hr09_sha256` 16/16、`hr10_sha256` 16/16、原始 `macro_body` 16/16 全一致**，`0` 概率/共识泄漏，`0` `unknown` 回退违规。
  - **参考标签一致率（独立人体真值仍为 `UNKNOWN`，`unknown` 严格留在分母不映射为 `upright`）**：
    - `baseline`：`Acc 85.76%`、`Macro-F1 0.8123`、`upright TP 1245/1442`、`sit TP 388/460`、`low TP 192/226`、`low FP 71 (16+55)`、`unk 0`。
    - `p0_only`：`Acc 86.98%`、`Macro-F1 0.8565`、`sit TP 414`、`low TP 192`、`low FP 22 (0+22, -69%)`、`unk 44`（净增 `+26`，非靠 `unknown` 凑数）。
    - `p1_only`：`Acc 88.53%`、`Macro-F1 0.8335`、`upright TP 1310 (+65)`、`sit TP 380`、`low TP 194`、`unk 0`（净增 `+59`）。
    - **`p0_p1`（默认启用）**：**`Acc 89.76% (+4.00 pp)`、`Macro-F1 0.8788 (+0.0665)`**；`upright TP 1310 (+65, F1 0.9435)`、`sit_squat_bend TP 408 (+20, F1 0.8201)`、`low_on_floor TP 192/226（完全保住）`、`low FP 71 → 22（-69%，其中 `upright→low` 16→0，`jixiedaiwanyao` 9→0，`113516` 24→0）`；44 帧 `unknown`（覆盖率 `97.93%`，其中 `41/44` 原为基线错判）；单帧 P50 **`0.435 ms`**、3 锚点中位抖动 **`1.351 m/s²`**、`demo6` 6 人 f70 `[1..6]` 6/6 全对（P50 `1.51 ms`）。
- **验证与证据**：Python `-B -W error` 58/58 全过（`rk3588_container` **19 OK** 含 P0/P1/P2 新单测与全量 Py3.8 AST、`web` **3 OK**、`test_human_tracker` **21 OK**、`ML/src/test_hr*` **15 OK**）；Node `human_s3_lib.test.js` **15/15 PASS** + 4 份 JS `node --check` 零错；无头 Chromium 9 场景 E2E（`1920×1080` + `1280×800`）**52/52 PASS**（[WEBUI_E2E_AUDIT.json](evidence/2026-12-02_macro_body_opt/WEBUI_E2E_AUDIT.json) + 7 张实图核验截图，0 控制台错/0 页错/0 失败与外网请求/0 溢出，含 `jixiedaiwanyao` f255 边缘截断保护与暂停回退缓存命中）；完整 SHA256 清单归档于 [docs/evidence/2026-12-02_macro_body_opt/](evidence/2026-12-02_macro_body_opt/)。

## 2026-12-01 单雷达物理宏体态引擎（3 锚点 + 躯干主轴倾角 + 3D 朝向椭球）与四方法定量消融（本地闭环，未部署 / 未 commit）

- 针对单视角 IFW192S 雷达自遮挡导致的 15 关节细骨架肢体臆测与抖动问题，按已批准计划完成**阶段 1–4** 纯物理闭环（零模型训练、Python 3.8.10 + stdlib + NumPy 1.17.4、离线 Three.js r128 零 CDN；严守红线：`data/` 与 `captures/` junction 只读、`pc_apps/human_ml/frame_feature.py` SHA256 `6d437bc2...` 与 `ML/models/` 零改动、未部署 RK3588、未执行 Git 写操作、`confirmed_enabled=false`、`semantic_truth=UNKNOWN`、`rk3588_board_latency_ms=UNKNOWN`、`camera_enters_algorithm=false`）：
  1. **纯物理宏体态引擎（[macro_body_pose.py](../firmware/esp32s3_human/rk3588_container/macro_body_pose.py)）**：从共享解码后的世界系人体 3D 体素直接提取雷达高置信可观测几何量——沿防 180° 翻转主轴划分的 **3 段实测锚点**（`head_xyz`/`torso_xyz`/`base_xyz`）、**3D PCA 朝向椭球与躯干倾角 $\theta$ / 角速度 $\dot{\theta}$**、无量纲伸长率/球度、贴地占比、FOV 边缘截断保护下的**个体站姿身高记忆 $H_0$**、未配平帧 `vspan` 防护，以及零训练可解释四类物理姿态（`upright`/`bend_forward`/`sit_squat`/`lying_low`）与倾倒评分；严格只读，绝不改写 C++17 规则链。
  2. **后端管线与 `:8896` 3D 诚实物理可视化（[perception_pipeline.py](../firmware/esp32s3_human/rk3588_container/perception_pipeline.py)、[human_s3_service.py](../firmware/esp32s3_human/rk3588_container/human_s3_service.py)、[showcase_controller.py](../firmware/esp32s3_human/rk3588_container/showcase_controller.py)、[human_s3_scene.js](../firmware/esp32s3_human/web/vendor/human_s3_scene.js)、[human_s3_charts.js](../firmware/esp32s3_human/web/vendor/human_s3_charts.js)、[human_s3_3d.js](../firmware/esp32s3_human/web/vendor/human_s3_3d.js)）**：默认开启 `MacroBodySidecar`（`POST /api/macro_body/toggle`、`GET /api/architecture` 扩至 8 节点含 `macro_body`，同步 `Dockerfile` 与 `deploy_human_s3_3d.py`）；3D 视口默认展示**物理主轴 + 3 锚点 + 3D 朝向椭球**，支持顶栏一键切换 **`主轴 / 骨架 / 叠加`** 同帧对比，底部运动学曲线叠加主轴倾角 $\theta$（0–90° 紫线），右侧分析卡新增物理主轴读数条；顺带修复暂停快速跳转时 RGB 画中画并发请求未补拉最新帧的竞态。
  3. **16 段实采 + `demo6` 四方法定量消融（[FOUR_METHOD_COMPARISON.json](evidence/2026-12-01_macro_body_pose/FOUR_METHOD_COMPARISON.json)）**：
     - **零回归**：16 段实采主规则链 `cpp_sha256` **16/16 逐位一致**。
     - **物理可分性（2,128 锁定标注帧）**：主轴倾角中位数 `upright` **`3.7°`**（IQR `2.4°–5.7°`）vs `sit_squat_bend` **`16.0°`**（IQR `8.1°–42.7°`）vs `low_on_floor` **`83.0°`**（IQR `77.1°–85.0°`）；贴地占比 `6.8%` vs `10.0%` vs **`68.4%`**；伸长率 `0.88` vs **`0.66`** vs `0.84`。
     - **姿态对比（零训练 vs 零训练）**：物理宏体态（`Acc 85.76%`、`Macro-F1 0.8123`、`low_on_floor F1 0.7853`、`sit_squat_bend F1 0.7314`）全面优于纯质心基线（`84.92%` / `0.7813` / `0.7081` / `0.7097`）；`demo6` 6 人并发 f70 达成 **6/6 姿态全对**。
     - **3D 稳定性与耗时**：3 实测锚点加速度抖动中位 **`1.339 m/s²`**，仅为 HR-10 全 15 关节（`3.946 m/s²`）的 **1/2.95**、远侧 8 肢体关节（`4.306 m/s²`）的 **1/3.22**；实采单帧 P50 仅 **`0.368 ms`**（较 HR-09 `0.812 ms` 快 **2.2×**、较 HR-10 `2.333 ms` 快 **6.3×**），6 人并发 `demo6` 仅 **`1.431 ms`**（较 HR-10 `12.767 ms` 快 **8.9×**）。
- **验证与证据**：`-B -W error` 单测全过（`rk3588_container` **16 OK** 含宏体态精度/防翻转/身高记忆/零改写与全量 Py3.8 AST、`web` **3 OK**、`test_human_tracker` **21 OK**、`ML/src/test_hr*` **15 OK**，Node `human_s3_lib.test.js` **14/14 PASS**）；无头 Chromium 5 场景 E2E（`1920×1080` + `1280×800`）**27/27 PASS**（[WEBUI_E2E_AUDIT.json](evidence/2026-12-01_macro_body_pose/WEBUI_E2E_AUDIT.json) + 5 张实图核验截图 + `FILES_SHA256.json` 归档于 [docs/evidence/2026-12-01_macro_body_pose/](evidence/2026-12-01_macro_body_pose/)）。

## 2026-12-01 RK3588 `:8896` 算法、架构与交互 UI 协同优化（本地闭环完成，未部署 RK3588 / 未 commit）

- 围绕 RK3588 `:8896` 纯雷达 3D 人体识别、姿态/状态侦测、3D 骨架记忆与跌倒监控平台，在严守全部红线前提下（`data/` 与 `captures/` junction 绝对只读、`pc_apps/human_ml/frame_feature.py` 零改动 SHA256 `6d437bc2...`、`ML/models/` 权重与历史 `docs/evidence/2026-11-*` 零改动、未部署 RK3588、未执行 Git 写操作、`confirmed_enabled=false`、`semantic_truth=UNKNOWN`、`real_human_mpjpe_mm=UNKNOWN`、`rk3588_board_latency_ms=UNKNOWN`、`camera_enters_algorithm=false`），完成算法、架构与 UI 三层端到端优化闭环：
  1. **算法数值等价加速与边界加固**：
     - **C++17 球面网格 LUT 编码（[human_core_c_api.cpp](../firmware/esp32s3_human/rk3588_container/human_core_c_api.cpp)）**：为 `human_grid_encode_xyz_ring` 引入 196 KB L2 驻留菱形角 LUT + `prev_col ± 1` 行相干扫描预测 + `std::rintf`（`-O3 -std=c++17 -Wall -Wextra -Werror` 0 警告，重建 `build/libhuman_tracker.dll`）；纯编码耗时加速 **10.7×**（`11.27 ms → 1.06 ms`），16 段实采主规则链 `cpp_sha256` **16/16 逐位一致**，整段 decode P50 由 `10.88–14.59 ms` 降至 **`2.48–3.64 ms`（3.1×–5.0× 加速）**。
     - **HR-10 纯 NumPy 因果热路径与 FOV 离场截断保护（[hr10_numpy_runtime.py](../ML/src/hr10_numpy_runtime.py)、[hr10_action_models.py](../ML/src/hr10_action_models.py)、[hr10_skeleton_memory.py](../ML/src/hr10_skeleton_memory.py)、[hr10_pose_s2_net.py](../ML/src/hr10_pose_s2_net.py)、[hr10_skel15.py](../ML/src/hr10_skel15.py)）**：新增 `np.einsum("ij,j->i", W, x)` 规避小矩阵 OpenBLAS SGEMV 线程池唤醒开销（`fuse/gru/fc1` 加速 **24×–58×**）、`SkeletonSequenceFeatureStepper` O(1) 增量特征（与全序列最大差 `0.0`）、精确因果滑窗 `STGCNIncrementalState` + `predict_probs_incremental`（与全量前向最大差 `< 2e-7`）、纯标量骨长/地面投影与快速分位数；新增 `_is_fov_edge_truncated` 视野边缘离场保护（`enable_fov_exit_guard=True`，抑制走离边缘截断时的误锁存并显式输出 `hr10_fov_edge_truncated`）；16 段实采 HR-10 耗时 P50 由 `7.92–10.07 ms` 降至 **`2.91–4.65 ms`（1.8×–3.2× 加速）**，3/3 真机跌倒同帧检出（`houdao` f57、`qiandao` f161、`huanmandiedao` f86），非跌倒/ADL 维持 **0/13 误报**。
     - **HR-09 特征快路径、共享体素解码与 `demo6` 6 人稳态锁定（[hr09_numpy_runtime.py](../ML/src/hr09_numpy_runtime.py)、[hr09_shadow_adapter.py](../firmware/esp32s3_human/rk3588_container/hr09_shadow_adapter.py)、[hr10_shadow_adapter.py](../firmware/esp32s3_human/rk3588_container/hr10_shadow_adapter.py)）**：`extract_rf51_numpy` 单次排序 + `searchsorted` z 分箱 + 单次 `hypot`（相对未改 `frame_feature.py` 实现 16/16 `hr09_sha256` 逐位一致），双影子共享 `decode_track_voxels` 解码并保留独立 `hr09_*` / `hr10_*` 与双影子一致性标记（`agree`/`conflict`）；修正 `demo6` 人员 4 初始相位，消除 f70 `#4 → #7` 掉轨，稳定锁定 **`[1, 2, 3, 4, 5, 6]`**。
  2. **后端单体解耦、因果 LRU 回放缓存与实时架构自检 API**：
     - 将 2,232 行单体 [human_s3_service.py](../firmware/esp32s3_human/rk3588_container/human_s3_service.py) 拆分为 4 个职责清晰的 Python 3.8 模块：[synthetic_scenes.py](../firmware/esp32s3_human/rk3588_container/synthetic_scenes.py)（缓存静态房间缓冲的 `demo`/`demo6` 场景生成器）、[perception_pipeline.py](../firmware/esp32s3_human/rk3588_container/perception_pipeline.py)（共享体素解码、双影子一致性标注、`step_perception_frame` 与 7 节点架构拓扑描述）、[showcase_controller.py](../firmware/esp32s3_human/rk3588_container/showcase_controller.py)（`BoundedReplayCache` 有界 LRU 帧缓存、瞬时 `step_back` 回退命中缓存、`jump_alert` 跳告警与 `seek_progress` SSE 进度流）及 1,096 行服务入口 [human_s3_service.py](../firmware/esp32s3_human/rk3588_container/human_s3_service.py)（全量符号向后兼容导出）。
     - 新增 `GET /api/architecture`（返回实时 7 节点 DAG 耗时 P50/P95、缓存命中率与技术契约）与 `POST /api/semantic/source`（在线切换只读语义视图 `auto`/`hr10`/`hr09`/`geom`）；同步更新 [Dockerfile](../firmware/esp32s3_human/rk3588_container/Dockerfile) 与 [deploy_human_s3_3d.py](../firmware/esp32s3_human/rk3588_container/deploy_human_s3_3d.py) 文件清单（仅本地同步，未部署板端）。
  3. **前端模块化、实时算法架构 SVG 拓扑与交互 UI 打磨**：
     - 将 2,716 行 `human_s3_3d.js` 拆分为 4 个零 CDN 离线模块：[human_s3_lib.js](../firmware/esp32s3_human/web/vendor/human_s3_lib.js)（双影子解析、自动聚焦 `FALL_SUSPECTED`、告警跳转与架构视图模型）、[human_s3_scene.js](../firmware/esp32s3_human/web/vendor/human_s3_scene.js)（Three.js r128 引擎 + 3D 人体射线拾取点选 + SKEL15 骨架 + 姿态坐标轴）、[human_s3_charts.js](../firmware/esp32s3_human/web/vendor/human_s3_charts.js)（波形、2D 热图/俯视图点击选人、实时交互 7 节点 **算法架构** SVG 拓扑图与诊断阶段 P50 条形图）及 [human_s3_3d.js](../firmware/esp32s3_human/web/vendor/human_s3_3d.js) 协调器；配套升级 [human_s3_live.html](../firmware/esp32s3_human/web/human_s3_live.html) 与 [human_s3_ui.css](../firmware/esp32s3_human/web/vendor/human_s3_ui.css)。
     - 引入原生 `<dialog closedby="any">` 系统自检弹窗（含 P50 分阶段条形图 + 折叠原始 JSON + Esc/点外轻退）、`role="toolbar"` 键盘漫游、标准 `scrollbar-color/width` 与 `scroll-state` 滚动提示、回放栏 `-1 帧 (←)` / `跳告警 (A)` / 时间轴悬停帧预览、右侧非截断双行元信息 + 双影子对照与 `分歧` 标签 + 语义源选择器 + RGB 画中画缩放；修复低帧率/软件 WebGL 下 `.fsm-step` CSS 过渡滞留导致的选中切换红绿残留缺陷，并打磨 `1280×800` 窄屏零截断适配。
- **验证与证据**：
  - **全量测试（`-B -W error` + Node）**：`rk3588_container` **15 OK**（含全量 Python 3.8 AST 检查）、`firmware/esp32s3_human/web` **3 OK**、`test_human_tracker.py` **21 OK**、`ML/src/test_hr*.py` **15 OK**（含增量 STGCN / O(1) stepper / FOV 保护单测）、`test_instant_start.py` **17 OK**（合计 Python **71/71 OK**），`human_s3_lib.test.js` **13/13 PASS** + 4 份 JS `node --check` 零错。
  - **16 段实采 + `demo`/`demo6` 前后对照基准（[BENCH_COMPARISON.json](evidence/2026-12-01_algo_arch_ui_opt/BENCH_COMPARISON.json)）**：16 段总耗时 **`99.71 s → 57.29 s`（1.74× 加速）**，`cpp_sha256` **16/16 逐位一致**，`hr09_sha256` **16/16 逐位一致**；实采单帧 P50 总耗时由 `22.2–27.8 ms` 降至 **`9.6–14.9 ms`**（空场 `17.3 → 12.8 ms`），`demo6` 由 `61.3 → 44.4 ms` 且稳定锁定 `[1..6]`。
  - **无头 Chromium 视觉与交互 E2E（[WEBUI_E2E_AUDIT.json](evidence/2026-12-01_algo_arch_ui_opt/WEBUI_E2E_AUDIT.json) + 6 张实图核验截图）**：`1920×1080` 与 `1280×800` 全部 **33/33 断言 PASS**（0 控制台错、0 页面异常、0 失败请求、0 溢出、0 顶栏/底栏截断、回放 `-1 帧` `cache_hit=true`、`<dialog>` Esc 关闭、Track `#5` 切换瞬时绿灯且 `#3` 告警自动聚焦）。证据与 25 源码 + 12 证据文件 SHA256 清单归档于 [docs/evidence/2026-12-01_algo_arch_ui_opt/](evidence/2026-12-01_algo_arch_ui_opt/)。

## 2026-11-29 HR-10 离线闭环：基于个体骨架记忆与体态变化的单视角 IFW192S 3D 骨架反推与动作分类（影子模式，未改生产默认 / 未部署 / 未 commit）

- 在严格遵守全部红线前提下（`data/` 与 `captures/` junction 绝对只读、`pc_apps/human_ml/frame_feature.py` 零改动 SHA256 `6d437bc2...`、历史 `docs/evidence/2026-11-28_*` 与 `firmware/`/`src/` 零改动、未部署 RK3588、未执行 Git 写操作、`confirmed_enabled=false`、`real_human_mpjpe_mm=UNKNOWN`），完成 HR-10 Phase 0–4 全流程离线研发闭环：
  1. **SKEL15 契约与物理射线仿真（[hr10_skel15.py](../ML/src/hr10_skel15.py)、[hr10_ifw192s_sim.py](../ML/src/hr10_ifw192s_sim.py)）**：定义 15 关节 / 14 骨段（28 顶点）拓扑直接兼容 `:8896` 前端 `human_s3_3d.js:643` `t.skeleton_3d`；利用精确 `192×256` 标定射线表构建 19 胶囊单视角物理射线仿真器，合成 270 段 / **12,960 帧** 9 类动作集（[ML/data/hr10_skeleton/](../ML/data/hr10_skeleton/)，12/4/6 受试者身高与安装视角严格互斥），近距 1.5–2.5 m 分布与真机 `data/sessions/` 对齐（`z05` 中位 `0.225 m` vs `0.233 m`）。
  2. **个体骨架记忆引擎与 S1 / S2 消融（[hr10_skeleton_memory.py](../ML/src/hr10_skeleton_memory.py)、[hr10_pose_s1_geom.py](../ML/src/hr10_pose_s1_geom.py)、[hr10_pose_s2_net.py](../ML/src/hr10_pose_s2_net.py)、[hr10_phase1_train_ablate.py](../ML/src/hr10_phase1_train_ablate.py)）**：留出测试集（54 段 / 2,591 帧，27 段含单侧遮挡块）消融显示，92.7K 参数 2D DS-CNN + GRU 路线 **S2**（`140.8–144.1 mm`）远优于纯几何 **S1**（`249.7 mm`）；引入 `SkeletonMemoryBank` 将骨长违背率（`>5%`）由 **`62.83%` 降至 `2.30%`**（段内 CV `13.85% → 0.123%`）、地面穿透 **`0.000%`**、加速度抖动降 **`12.6%`**、快速前/后倒净降误差 **`9.5–14.4 mm`**；帧间体态变化通道（`Δz/Δr`）一致降低抖动与单侧遮挡关节误差。
  3. **位置无关骨架动作分类与真机 17 折 LOSO（[hr10_action_models.py](../ML/src/hr10_action_models.py)、[hr10_phase2_eval.py](../ML/src/hr10_phase2_eval.py)）**：零房间 `(x,y)` 特征在仿真留出 9 类动作上 `Lite-STGCN`（27.5K 参数）达帧准确率 **`85.18%` / Macro-F1 `0.8410` / 片段 `94.44%`**。在全部 17 段真机 IFW192S 严格 17 折 LOSO 上：因果 4 类体态将 HR-09 偏弱的 **`low_on_floor` 召回率由 `0.4153` 翻倍提升至 `0.8226`（Lite-STGCN，F1 `0.8160`）与 `0.8911`（Skeleton-RF，F1 `0.9057`）**，纯空场维持 **`0/617` 误报**；因果跌倒事件层在仅 3 段真机跌倒样本下（`Skeleton-Temporal-RF` 召回 `3/3` / FP `3/14`，`Lite-STGCN` 召回 `2/3` / FP `3/14`）仍弱于生产规则链（`3/3`, FP `1/14`），故明确保留为影子 3D 骨架与体态增强层，不取代生产规则链。
  4. **纯 Py3.8 NumPy & 静态 ONNX 导出、17 段零干扰影子回放与 `:8896` 演示（[hr10_numpy_runtime.py](../ML/src/hr10_numpy_runtime.py)、[hr10_export_runtime.py](../ML/src/hr10_export_runtime.py)、[hr10_phase3_shadow_and_audit.py](../ML/src/hr10_phase3_shadow_and_audit.py)、[hr10_s3_shadow_bridge.py](../ML/src/hr10_s3_shadow_bridge.py)）**：导出至 [ML/models/hr10_skeleton/](../ML/models/hr10_skeleton/)（主链总计 146,962 参数 / 16.71 MFLOPs，4 份静态 ONNX 零动态循环算子、RKNN-Toolkit2 友好，PyTorch vs Pure-NumPy/ONNX 最大差 **`≤ 7.30e-07`**，Py3.8 AST 6/6 通过）；17 段真机影子回放达成 **17/17 生产链 SHA256 零差异**（PC P50 `20.18 ms`）；6 路同步相机并排审计图全部实图核验；`:8896` 离线桥接 1920×1080 无头 Chromium 四场景 **0 错 0 溢出**并产出 3 段 `ffmpeg` 零错校验的 H.264 演示 MP4（`houdao`/`jixiedaiwanyao`/`huanmandiedao`）。
- **验证与证据**：`-B -W error` 单测全过（[test_hr10_skeleton_memory.py](../ML/src/test_hr10_skeleton_memory.py) **8 OK**、`ML/src` **150 OK**、`rk3588_container` **14 OK**、`test_instant_start.py` **17 OK**）；完整技术报告见 [hr10_skeleton_memory_report.md](../ML/docs/hr10_skeleton_memory_report.md)，全部机器 JSON、视检 PNG、3 段 MP4 与 `FILES_SHA256.json` 归档于 [docs/evidence/2026-11-29_hr10_skeleton_memory/](evidence/2026-11-29_hr10_skeleton_memory/)。**边界**：真机人体 3D 关节 `MPJPE`、RK3588 实机 NPU/CPU 耗时与多受试者跨场景泛化均为 **UNKNOWN**，`confirmed_enabled=false`。

## 2026-11-29 RK3588 `:8896` 人体识别 · 状态侦测与跌倒全量展示交互页面升级（本地闭环完成，未部署 RK3588 / 未 commit）

- 围绕 RK3588 3D 人体识别、姿态/状态侦测、跌倒监控与静态环境建模全量展示需求，完成前后端模块化升级（纯 Python 3.8.10 + stdlib + NumPy 1.17.4、离线 Three.js r128 零 CDN、`confirmed_enabled=false`、`semantic_truth=UNKNOWN`；只读消费 `data/sessions` 与 `ML/models/hr09_ifw192s_v2`，C++17 核心零改动、未部署 RK3588、未执行 git 写操作）：
  1. **后端全量展示与感知增强（[firmware/esp32s3_human/rk3588_container/](../firmware/esp32s3_human/rk3588_container/)）**：
     - 新增 [preview_2d.py](../firmware/esp32s3_human/rk3588_container/preview_2d.py)：纯 stdlib `zlib` + NumPy 2×2 最近回波池化，将 192×256 距离图编码为 `96×128` 索引色 Turbo 深度热力 PNG（约 `7.2–8.2 KB/帧`，PC P50 **`0.72–0.85 ms`**），彻底替换原空黑框。
     - 新增 [hr09_shadow_adapter.py](../firmware/esp32s3_human/rk3588_container/hr09_shadow_adapter.py)：可选只读纯 NumPy HR-09 v2 影子侧车（SHA256 核验，零修改 C++17 规则链，支持 `/api/hr09/toggle` 实时开关对比；未挂模型时优雅退回纯几何运动学指标，不编造概率）。
     - 新增 [session_catalog.py](../firmware/esp32s3_human/rk3588_container/session_catalog.py)：只读发现 `data/sessions/` 实采会话目录与同步 RGB 帧按 `bag_time_sec` 查表接口（`/api/camera/frame`，带路径穿越拒绝与 `X-Camera-Role: visual_reference_only` 头，绝不进入雷达算法链）。
     - 升级 [human_s3_service.py](../firmware/esp32s3_human/rk3588_container/human_s3_service.py) 与 [human_s3_web.py](../firmware/esp32s3_human/web/human_s3_web.py)：新增 6 人并发满载合成场景 `demo6`（1 倒 + 1 蹲起 + 4 行走）、单工作线程 `ShowcaseController`（支持 `GET /api/sources`、`POST /api/source/switch`、`POST /api/playback` 暂停/单步/倍速/因果跳转并同步补录历史波形与尾迹、`GET /api/diagnostics`）、修复 SSE `events_head` 仅发 8 条的截断问题；同步更新 [Dockerfile](../firmware/esp32s3_human/rk3588_container/Dockerfile)、[deploy_human_s3_3d.py](../firmware/esp32s3_human/rk3588_container/deploy_human_s3_3d.py)，并新增本地一键全量展示启动器 [launch_showcase.py](../firmware/esp32s3_human/rk3588_container/launch_showcase.py)。
  2. **前端模块化与全量展示交互升级（[firmware/esp32s3_human/web/](../firmware/esp32s3_human/web/)）**：
     - 拆分纯逻辑库 [vendor/human_s3_lib.js](../firmware/esp32s3_human/web/vendor/human_s3_lib.js)（配套 Node 单测 [human_s3_lib.test.js](../firmware/esp32s3_human/web/human_s3_lib.test.js) 8 组断言）与外部样式 [vendor/human_s3_ui.css](../firmware/esp32s3_human/web/vendor/human_s3_ui.css)，全面升级 [human_s3_live.html](../firmware/esp32s3_human/web/human_s3_live.html) 与 [vendor/human_s3_3d.js](../firmware/esp32s3_human/web/vendor/human_s3_3d.js)：
     - **全量展示交互**：顶部一键数据源切换下拉框（实时 Foxglove / 3 人与 6 人演示 / 全量实采会话）、HR-09 语义开关、可停靠同步 RGB 视觉对照画中画、**大屏展示模式（快捷键 `F`）**、**系统自检与技术契约弹窗**（支持导出诊断 JSON）、可选告警提示音、重置背景与清除轨迹。
     - **3D 实景与分析视图**：6 视角预设（`1–6`）+ 自动环绕 + PNG 截图（`S`）、3 种人体体素着色（状态/高度/语义）、10 项独立图层精细开关弹层、地面 1–6 m 距离标尺环、疑似跌倒扩散脉冲光环、实时联动 3D 姿态坐标轴、3D 悬浮标签防重叠避让与点击选人；底部支持带门限/状态色带/悬停读数的运动学波形图、**2D 深度热力图（悬停测距）/ 俯视 XY 平面图 / 实时链路性能剖析**三标签页，以及可点击因果色带回放进度条；右侧新增**选中目标三阶跌倒状态机 + 姿态概率/几何指标条**与可筛选可导出事件日志；修复 `/api/env_map` 暂停/跳转时的版本竞态与隐藏画布零尺寸异常。
- **验证与证据**：
  - 单元测试（`-B -W error` + Node）：`human_s3_lib.test.js` **8/8 PASS**、`node --check` 2/2、`web` **3 OK**、`rk3588_container` **14 OK**（含 Py3.8 AST 全量检查、`demo6` 6 人并发锁定与跌倒、2D PNG、HR-09 零改写与 HTTP 展示 API）、`esp32s3_human` **21 OK**、`ML/src/test_hr09_pipeline.py` **6 OK**。
  - 离线因果回放逐帧等价与性能（[REPLAY_PARITY_AND_PERF.json](evidence/2026-11-29_rk3588_interactive_ui_upgrade/REPLAY_PARITY_AND_PERF.json)）：5 段实采会话（`houdao`/`qiandao`/`huanmandiedao`/`jixiedaiwanyao`/`224823`）相对无预览/无影子基线 **`all_zero_diff=true`**（0 帧差异），`demo` 锁定 3 人、`demo6` 锁定 6 人且检出跌倒；PC 单帧总耗时 P50 `11.94–13.66 ms` / P95 `15.36–19.94 ms`（其中 2D 深度 PNG P50 `0.72–0.85 ms`、HR-09 影子 P50 `1.04–1.31 ms`）。
  - 无头 Chromium 6 场景实页巡检（[BROWSER_AUDIT.json](evidence/2026-11-29_rk3588_interactive_ui_upgrade/BROWSER_AUDIT.json) 与 6 张截图）：`1920×1080`（`houdao` 跌倒+RGB+波形、`jixiedaiwanyao` 弯腰 0 误报+RGB、`demo6` 6 人+俯视图、大屏展示模式+高度色、系统自检弹窗）及 `1366×768` 紧凑屏全部 **0 控制台错、0 页面异常、0 失败请求、0 溢出**。
- **本地一键展示入口**：`python -B firmware/esp32s3_human/rk3588_container/launch_showcase.py` → 浏览器打开 `http://127.0.0.1:8896/`。**边界**：本轮未部署至 RK3588 `:8896` 容器（待用户明确授权后可用 `deploy_human_s3_3d.py` 上线）；RK3588 板端新增 2D 预览/HR-09 实测耗时及真实多人现场效果仍为 **UNKNOWN**。证据归档：[docs/evidence/2026-11-29_rk3588_interactive_ui_upgrade/](evidence/2026-11-29_rk3588_interactive_ui_upgrade/)。

## 2026-11-29 最终审查缺陷修复（本地闭环，未部署 RK3588 / 未 commit）

- 针对 2026-11-28 三阶段交付（3D 环境建模/多人 `:8896` 容器、HR-09 离线闭环、3 段演示 MP4）最终审查发现的 7 项工程与报告缺陷完成本地修复与验证（Python 3.8.10 / NumPy 1.17.4 兼容，`confirmed_enabled=false`，`semantic_truth=UNKNOWN`，只读消费 `data/` 与 junction，未触碰 `pc_apps/human_ml/frame_feature.py` 或历史 `docs/evidence/2026-11-28_*`，**未重新部署 RK3588，未执行 git commit**）：
  1. **幂等回滚保护**：[deploy_human_s3_3d.py](../firmware/esp32s3_human/rk3588_container/deploy_human_s3_3d.py) 为 `docker tag lidar-human-s3:latest lidar-human-s3:pre_env3d` 增加 `docker image inspect` 存在性检查，防止二次部署覆盖原始回滚镜像。
  2. **在线重建防污染与线程锁加固**：[world_leveling.py](../firmware/esp32s3_human/rk3588_container/world_leveling.py) 为 `SilentGroundRefiner` 引入 `threading.RLock` 并暴露 `frames_seen`；[human_s3_service.py](../firmware/esp32s3_human/rk3588_container/human_s3_service.py) 在 `request_env_rebuild()` 中以 `plane_sha=None` 解绑并在 `step_perception_frame()` 改为按 `ground_refiner.frames_seen >= env_wait_frames`（且仅在 `refined_plane` 收敛或等待窗满后）放行吸收，消除在线重建后因 `tracker.frame_index` 已超阈值导致的 `z_offset=0` / 暂态平面体素污染。
  3. **体素计数不变量与同帧去重**：[static_env_mapper.py](../firmware/esp32s3_human/rk3588_container/static_env_mapper.py) 对同帧重复键始终 `set(keys)` 去重；`status_summary()` 仅在 `map_version` 变化时按需刷新缓存，严格保证 `floor + wall + furniture == total` 恒成立，并显式暴露 `promoted_total` 与 `pending_promoted`。
  4. **Python / C++17 半整数舍入逐位等价**：[human_core_c_api.cpp](../firmware/esp32s3_human/rk3588_container/human_core_c_api.cpp) 将 `std::sqrt(r2)*1000.0f + 0.5f` 改为 `std::nearbyintf(std::sqrt(r2)*1000.0f)`，与 NumPy `np.rint` 偶数舍入对齐（`-O3 -std=c++17 -Wall -Wextra -Werror` 0 警告）。
  5. **WebUI XSS 转义与 HR-09 报告勘误**：[human_s3_3d.js](../firmware/esp32s3_human/web/vendor/human_s3_3d.js) 新增 `escapeHtml()` 转义 `innerHTML` 动态字段；[hr09_ifw192s_report.md](../ML/docs/hr09_ifw192s_report.md) 修正 Exp 3A 42 维消融准确率（`0.9537 → 0.9518`）并补充 Exp 3B `low_on_floor` LOSO 召回 `0.4153`、全量导出 3 列体素 vs 4 列原始点分布差异及单层 OOF 方法学附注。
- **验证与证据**：`-B -W error` 单测全过（`rk3588_container` **9 OK** 含 3 项新增回归测试、`esp32s3_human` **21 OK**、`web` **3 OK**、`ML/src` **142 OK**）、Py3.8 AST 9/9 + `node --check human_s3_3d.js` 通过；真实会话离线 E2E 回放（`cap_20261028_houdao` 169 帧 + `cap_20261028_jixiedaiwanyao` 265 帧 + `houdao` f60 在线重建 169 帧）验证 **434/434 真实帧 Python vs C++17 `encode_xyz_ring` 0 `cell` 差 / 0 `range_mm` 差**、**603/603 帧 `counts` 守恒 0 违背**、在线重建收敛前吸收 **0 帧**且 f69 干净重收敛、跟踪结果 0 回退（`houdao` 147f/id=[1]/f73→f136，`jixiedaiwanyao` 0 误报）。证据归档：[docs/evidence/2026-11-29_review_fixes/](evidence/2026-11-29_review_fixes/)。

## 2026-11-28 HR-09 激活（`ML/` 离线闭环：17 会话自采视觉标签 + 51 维 RF / 因果时序对照 + 纯 NumPy Py3.8 影子导出）

- 按用户明确口令「开工 HR-09」激活 `ML/` 离线开发（严守边界：`data/` 与 `captures/` junction 只读零写入、`pc_apps/human_ml/frame_feature.py` 零改动、未部署 RK3588、未采集、未下载外部权重、未执行 Git 写操作、`confirmed_enabled=false`、`semantic_truth=UNKNOWN`）：
  1. **17 会话视觉核验与 SHA 绑定标签（HR-09 R1/R2）**：[hr09_visual_audit.py](../ML/src/hr09_visual_audit.py) + [hr09_build_dataset.py](../ML/src/hr09_build_dataset.py) 对现有全部 17 段可读 IFW192S 会话（`4,748` 帧，含 6 段同步 `camera.mjpeg` 2 帧变焦图与 11 段配平雷达投影）逐段视觉审计并落盘至 [ML/data/hr09_ifw192s_v2/](../ML/data/hr09_ifw192s_v2/)（`fall`×3、`lying`×5、`sit`×2、`squat`×3、`walk/stand`×2、`none` 空场×2），非 `none` ROI 覆盖率 100%，z-band 圆柱审计 **17/17 PASS**（`all_z_band_consistent=true`）。
  2. **HR-08 对照 vs HR-09 v2 17 折留一会话 RF 与位置无关消融（HR-09 R3/R4）**：[hr09_train_and_eval.py](../ML/src/hr09_train_and_eval.py) 与 [hr09_ablation_and_shadow.py](../ML/src/hr09_ablation_and_shadow.py) 复现 HR-08 `rf_v0_lidata.joblib` 跨域全崩（`4,748/4,748` 全判 fall、空场误报 **617/617 = 100%**）；HR-09 v2 自采重训后 `low_on_floor` 17 折 LOSO 准确率 **0.9791**（F1 **0.8886**、PR-AUC `0.9171`）、空场误报 **0/617 (0.0%)**；剔除 9 个绝对房间 `(x,y)` 特征后 42 维人体特征 F1 反而升至 **0.8901**（4 类瞬时语义姿态 `none/upright/sit_squat_bend/low_on_floor` 离线 ROI 准确率 **0.9568 / 宏 F1 0.9298**，纯因果轨准确率 **0.9081**）。
  3. **因果时序跌倒事件四方对照（100% 因果轨，零测试集调参）**：在全部 17 段因果流上，现行规则链 `InstantHumanTracker` 召回 **3/3**、非跌倒误报 **1/14**（`082717` `受控躺下_侧向`）；`ML/src/fall_geometry.py` 召回 **3/3**、误报 **1/14**（`082717`）；HR-09 v2 因果时序 RF（24 维轨迹 + 折外 OOF 姿态概率）召回 **3/3**（`houdao`/`qiandao` 延迟提前至 `0.83 s`/`0.62 s`）、误报 **2/14**（`082717` + `221125` 跪趴）；因果掩码 GRU 召回 **2/3**（漏 `huanmandiedao`）、误报 **2/14**。**结论**：在仅 3 次单人表演跌倒样本下，ML 时序头尚不足以取代规则链，仅作离线/影子候选，不改生产默认。
  4. **纯 NumPy Python 3.8 运行时、数值等价与全量影子回放**：新增 [hr09_numpy_runtime.py](../ML/src/hr09_numpy_runtime.py)（纯 Python 3.8 + NumPy 1.17，零 `sklearn/torch/joblib` 推理依赖），导出模型至 [ML/models/hr09_ifw192s_v2/](../ML/models/hr09_ifw192s_v2/)（`posture_rf_v2` / `temporal_rf_v2` 最大差 **`0.00e+00`**，`temporal_gru_v2` 最大差 **`7.60e-07`**）；17 段全量影子回放生产链 SHA256 **17/17 逐帧一致**，经单样本标量树优化后 PC 耗时 **P50 `1.402 ms` / P95 `2.017 ms`**；并完成 C++17 `rk3588_container` `voxels_ijk_b64 → semantic_label` 离线填充联调（`houdao` 1 候选事件、`jixiedaiwanyao` 0 误报、`224823` 0 轨）。
  5. **测试与报告**：`-B -W error` 全过（`ML/src` **142 OK** 含新增 [test_hr09_pipeline.py](../ML/src/test_hr09_pipeline.py) 6 项、`rk3588_container` **6 OK**、`test_instant_start.py` **17 OK**）；完整报告见 [hr09_ifw192s_report.md](../ML/docs/hr09_ifw192s_report.md)，证据与视检图见 [docs/evidence/2026-11-28_hr09_ifw192s_ml/](evidence/2026-11-28_hr09_ifw192s_ml/)。真实多受试者/跨场景效果与 RK3588 板端 ML 推理耗时保持 **UNKNOWN**。

## 2026-11-28 静态环境 3D 体素建模 + 多人并发体素融合 + RK3588 `:8896` 3D 实景 WebUI 上线

- 在原 `lidar-human-s3` 双模容器基础上完成五项交付闭环（纯 C++17 + Python 3.8.10 / NumPy 1.17.4，`confirmed_enabled=false`，`semantic_truth=UNKNOWN`；只读消费 `data/` 与 junction；仅升级重启 `lidar-human-s3`，`slam-localization`、`lidar-human-fall`、`lidar-bird` 与网络零干扰）：
  1. **统一世界坐标配平与静态环境 3D 体素建模引擎**：
     - 新增 [world_leveling.py](../firmware/esp32s3_human/rk3588_container/world_leveling.py)（纯 NumPy `GravityUpEstimator` + `SilentGroundRefiner` + ROS1 `sensor_msgs/Imu` 解析，无 `rospy` 依赖；标称 `26°` 起步，经 [foxglove_client.py](../firmware/esp32s3_human/rk3588_container/foxglove_client.py) 同步只读订阅 `/innolidar_points` 与可选 `/inno_imu`，自动收敛 `refined_plane` 使地板对齐 `z=0`）。
     - 新增 [static_env_mapper.py](../firmware/esp32s3_human/rk3588_container/static_env_mapper.py)（默认体素 `0.06 m`，多帧时间占有率 `>=0.60` + 最小命中 `>=8` + C++ 动目标/前景/运动掩码与 3D 轨保护柱防鬼影，自动分层 `floor / wall / furniture`）；支持原子持久化保存与开机自动加载（RK3588 独立挂载卷 `/home/wel/.local/opt/lidar-rk3588/env_maps:/data/env_maps`，严禁写 `data/` 或 `captures/`）。
     - 在 [human_s3_service.py](../firmware/esp32s3_human/rk3588_container/human_s3_service.py) 暴露 `GET /api/env_map`（含 `?since_version=N` 增量短包）、`POST /api/env_map/rebuild`、`POST /api/env_map/freeze`、`POST /api/env_map/save`，并保留双模（`foxglove` / `serial`）与离线回放（`session` / `demo` / `replay`）。
  2. **C++17 多人并发跟踪、防粘连拆分、最优关联与实测人体体素**：
     - 升级 [human_tracker.hpp](../firmware/esp32s3_human/human_tracker.hpp) / [human_tracker.cpp](../firmware/esp32s3_human/human_tracker.cpp)（`-O3 -std=c++17 -Wall -Wextra -Werror` 0 警告，核心循环零堆分配，`workspace_bytes` 保持 **`1,032,192 B`** 不变，`tracker_bytes = 8,256 B`）：并发轨上限扩至 **12 轨（≥ 6 人并发锁定）**，新增已锁多轨位置引导拆分 + 水平主轴峰谷防粘连拆分，与零堆小规模 Kuhn-Munkres（匈牙利）全局最优二分关联。
     - 升级 [human_core_c_api.cpp](../firmware/esp32s3_human/rk3588_container/human_core_c_api.cpp) 与 [native_human_tracker.py](../firmware/esp32s3_human/rk3588_container/native_human_tracker.py) / [pointcloud_grid.py](../firmware/esp32s3_human/rk3588_container/pointcloud_grid.py)：导出每人当帧真实关联前景点的 **3D 人体体素**（默认 `0.05 m`，全身均匀采样上限 400 体素，缺测立即清零零残留）、`world_xyz_m / world_bbox_min / world_bbox_max / horiz_speed_mps` 及预留 `semantic_label / skeleton_3d` 字段；并实现 C++17 `human_grid_encode_xyz_ring` 逐位等价加速。
     - 原 6 段真实单人会话（1,417 帧）**100% 0 回退**（`houdao` 147f/f73→f136、`qiandao` 142f/f156→f209、`huanmandiedao` 200f/f110→f197、`jixiedaiwanyao` 0 误报、`110029`、`221125` 全单 ID）；新增 6 项多人/抗鬼影/非人基准全过（2 人迎面交叉 0 ID 互换、2 人 `0.62 m` 近距触碰防粘连拆分、3 人同框 1 倒 2 直立、6 人并发锁定、建模期人走动 **0 鬼影体素**、4 项门板/悬空非人 0 误锁）。
  3. **离线 Three.js `:8896` 3D 实景 WebUI 与 1920×1080 巡检**：
     - 将仓库离线 `three.min.js`（r128）与 `OrbitControls.js` 打包入 [firmware/esp32s3_human/web/vendor/](../firmware/esp32s3_human/web/vendor/)，升级 [human_s3_live.html](../firmware/esp32s3_human/web/human_s3_live.html) 与 [human_s3_3d.js](../firmware/esp32s3_human/web/vendor/human_s3_3d.js)：`THREE.InstancedMesh` 半透明分层渲染房间体素并高亮融合实测人体 3D 体素、3D 包围盒、地面投影环、3D 尾迹、3D 悬浮标签、5 视角预设、环境显隐/透明度与一键重建/冻结/保存、右侧多人卡片、运动学曲线与事件日志。
     - 1920×1080 无头 Chromium 巡检离线真实会话 `houdao`（直立与跌倒疑似）、离线 3 人同框演示与 RK3588 实时 `http://192.168.31.58:8896/`（`iso` / `overview`）全通过：WebGL 正常渲染、0 控制台错误、0 页面异常、0 溢出。
  4. **3,200 帧长跑浸泡、全仓 `-B -W error` 回归与 RK3588 实流闭环**：
     - 3,200 帧连续多人+环境建模浸泡与混沌测试（3.5 s 断流、重建环境、冻结保存/解冻、空场切换）体素与 Python 堆严格有界（`max_env=9,592`、`max_cand=9,128`、`tracemalloc +657.6 KB`；Windows 离线 `rss_drift_mb=null`；RK3588 实机连续运行 ~84 分钟实测内存 `59.0 → 69.0 MiB / 512 MiB`、49,029/49,029 帧 0 丢帧）。
     - 全仓 `-B -W error` + Python 3.8 AST（10/10 `.py`）+ JS 全部通过：`esp32s3_human` **21 OK**、`rk3588_container` **6 OK**、`web` **3 OK**、`human_fall_detection` **967 OK**（skip 1）、`human_capture` **69 OK**、`human_follow_calibration` **2 OK**、`pc_apps/lidar_studio` **24 OK** + `studio_lib.test.js` + `node --check human_s3_3d.js`。
     - **RK3588 实机上线（[deploy_human_s3_3d.py](../firmware/esp32s3_human/rk3588_container/deploy_human_s3_3d.py)，已保留 `.bak_20261128_pre_env3d` 与 `lidar-human-s3:pre_env3d` 一键回滚）**：`lidar-human-s3` 状态 **`healthy`**（CPU `31.3%`、内存 `59.0 MiB / 512 MiB`），实流 **9.71 Hz / 0 覆盖丢帧 / 0 跳号 / 0 报错**，单帧端到端 **P95 = `24.743 ms`**（≤ 35 ms，末帧 `10.58 ms`），C++17 多人核心 **P95 = `2.862 ms`**（≤ 4 ms）；`/inno_imu` 接收 3,447+ 样本（`imu_static_gravity`），`refined_plane` 收敛（`offset=1.303 m`, `RMS=16.92 mm`, `below=0.2%`），静态房间收敛至 **11,898 体素**（`floor=3,156 / wall=5,538 / furniture=3,204`），已原子保存至 `/home/wel/.local/opt/lidar-rk3588/env_maps/static_env_map.npz`（`29,401 B`）并实测容器重启自动加载（`loaded_from_disk=true`）。
- **剩余 `UNKNOWN` 边界**：因缺少独立逐帧多人/跌倒真值标注数据，且 RK3588 实流核验期间现场无真人走动，现场真实多人识别准确率、召回率、误报率、ID 切换率、跌倒真值效果及物理地面绝对真值仍为 **UNKNOWN**，保持 `confirmed_enabled=false`。机器产物、多视角 1920×1080 截屏与 SHA256 清单归档于 [docs/evidence/2026-11-28_env_model_multiperson_3d/](evidence/2026-11-28_env_model_multiperson_3d/)。

## 2026-11-28 RK3588 `lidar-human-s3` 双模容器迁移（`:8896` 实时 WebUI 上线）

- 按用户指令将原宿主机 `esp32s3-human-web.service` 迁移至 RK3588 容器栈 `/home/wel/.local/opt/lidar-rk3588/repo/deploy/rk3588_containers/`，新增双模容器 `lidar-human-s3`（`cpuset: 6,7`、`mem_limit: 512m`、`network_mode: host`、`restart: unless-stopped`），停用并禁用宿主机 `esp32s3-human-web.service`（保留 unit 与文件可无损回滚），`lidar-human-fall`、`lidar-bird` 与 `slam-localization` 零中断：
  - 源码归档于 [firmware/esp32s3_human/rk3588_container/](../firmware/esp32s3_human/rk3588_container/)（`human_core_c_api.cpp`、`native_human_tracker.py`、`pointcloud_grid.py`、`foxglove_client.py`、`human_s3_service.py`、`Dockerfile`、`test_human_s3_service.py`），并将 [human_s3_live.html](../firmware/esp32s3_human/web/human_s3_live.html) 补齐 `3588 C++17` 内存与传输来源诚实展示。
  - **默认 `HUMAN_S3_INPUT_MODE=foxglove`**：以 `-O3 -std=c++17 -shared -fPIC -Wall -Wextra -Werror` 将 `firmware/esp32s3_human/human_tracker.cpp` 编译为 ARM64 `libhuman_tracker.so`，只读订阅 `ws://127.0.0.1:8765` `/innolidar_points` 并在 `http://192.168.31.58:8896/` 实时提供 WebUI 与 `/healthz`；`cap_20261028_houdao` 实测回放与主机版逐帧一致（`locked=147`, `ids=[1]`, `first_susp=73`, `rec=136`）。
  - **可选 `HUMAN_S3_INPUT_MODE=serial`**：已映射 `/dev/ttyACM4`、`/dev/serial/by-id` 与 `/config/s3_runtime`（含 `calibration_sdk_geometry.bin` 与 `pyserial`），改 `.env` 一行即可切回物理 ESP32-S3 串口桥接模式。
  - **验证**：本地 `-B -W error` 单测（`rk3588_container` 4/4 OK + `web` 3/3 OK）与 Python 3.8 AST 检查全过；RK3588 离线复用 `slam-localization:noetic` 一次构建通过（`HUMAN_S3_IMAGE_VERIFY_OK 1032192 5584`），线上 `/healthz` 实测 `input_status=streaming`、`state=active`、**9.68 Hz**、82/82 帧 0 覆盖 0 跳号 0 报错、`last_decode_ms=20.0 ms`、`last_tracker_ms=0.87 ms`、`last_total_ms=20.87 ms`、`confirmed_enabled=false`、`semantic_truth=UNKNOWN`。

## 2026-11-28 工程交付级加固、热路径优化、板端平滑升级与 ESP32-S3 真机闭环

- 严格按 `docs/PROJECT_WORKFLOW.md` 与 `docs/DEVELOPMENT_DEBUGGING.md` 完成五项交付闭环（Python 3.8.10 + stdlib + NumPy 1.17.4 兼容，`confirmed_enabled=false`；只读消费 `data/` 与 junction；板端仅切换 `lidar-human-fall` 容器与 ESP32-S3 `/dev/ttyACM4`，未触碰 `slam-localization` 驱动/Foxglove `:8765`/采集 `:8766`/共享 `current`/`lidar-bird`/网络/`ML/`）：
  1. **全量 18 段会话盘点与零盲区因果基准**：盘点 `data/sessions/` 全量 18 个会话目录（校验全部 `meta.json`/`points.bin` SHA256，`data_dir_modified=false`）：16 段标准会话（4,179 帧，`dev_tuning_core_7` + `dev_sit_squat_4` + `dev_regression_5`）+ 1 段缺失 `meta.json` 的独立只评不调留出集 `cap_20261017_141348`（569 帧，由 `points.bin` 只读重构，0 误锁 / 0 疑似 / f9 `refined_plane` `rms=15.88 mm`）+ 1 段无雷达数据的失败采集 `cap_20261025_202824`；完成全部弱点归因（`082623` f70–f91 静止未跨动态位移门、f260 起身锁定；`082829`/`082906` 低位起步起身后 3 帧内锁定；`jixiedaiwanyao` 7 次单帧间隔为防分裂保护且 0 ID 切换）。最终 16+1 段（4,748 帧）因果回放与基线 **0 差异**（`ALL_16_PLUS_1_EXACT_PARITY=True`），100% 在 f9–f19 收敛至 `refined_plane`、切换 ID 跳变 0 次。
  2. **抗误报单因素消融、压力基准与 `human_physical_v1` 评估**：
     - 15 类合成场景 + 35 次 `±3°` 安装角扰动（7 段实测全 0 差异/0 ID 切换）+ `±20 mm` 测距噪声与 15% 丢点压测。
     - 单因素 A/B 证伪全量 `human_physical_v1` 上板可行性（PC 单帧 +23–72 ms、估算 RK3588 140–350 ms 超 75 ms 预算，16 段 `confirmed_frames=0`），维持 `HUMAN_FALL_PHYSICAL_V1=0` 离线可选。
     - 在 [instant_tracker.py](../src/human_fall_detection/core/instant_tracker.py) 合入 O(N) 3×3 协方差轻量平面硬否决（`enable_planar_surface_veto=True`，有名可切换，仅作用直立初锁：`horiz>=0.35 m && rms<=0.024 m && inlier_25mm>=0.76`，全量真实人体最小 `rms=38.82 mm`）：16+1 段实测 **100% 逐帧一致**，4 类移动平滑门板/幕布/带噪 18 mm 门板误锁 **`167 → 0` 帧**，增量耗时仅 +0.03–0.08 ms；诚实记录斜向双面刚体推车（`rms=86 mm`）为纯几何不可分边界。
  3. **ESP32-S3 C++17 核心同步、真机烧录与 `USB2` 实测**：
     - 同步 [human_tracker.hpp](../firmware/esp32s3_human/human_tracker.hpp) / [human_tracker.cpp](../firmware/esp32s3_human/human_tracker.cpp)：修复长缺测伪造 `FALL_UPRIGHT` 缺陷（改为 `FallState::kUnknown`）、对齐无跳变 `set_gravity_up` 重投影、对齐 `enable_vertical_articulation_lock` 与零堆分配 3×3 Jacobi 平面硬否决；`g++ -O3 -std=c++17 -Wall -Wextra -Werror` 0 警告，`workspace_bytes = 1,032,192 B` 不变，6 段主机回放 0 回退。
     - ESP-IDF v5.5.3 构建镜像（258,016 B，SHA256 `4888cd90d86db1c3315b64ec8128ddf4695cd297b8009fec339033449d7dc03d`）归档于 RK3588 `~/.local/opt/esp32s3-human-web/releases/20261128-v4-sync/`，已先备份旧 `0x10000` 分区（SHA256 `6476ab7f...`）并实测验证自动无损回滚与 `verify_flash` 通过；真机 `USB2` 实测真实 IFW192S PCAP（9,217 包 / 12 完整帧，0 丢包/0 畸形）：`materialize_ms` P95 **38.55 ms**、`tracker_step_ms` P95 **20.92 ms**、端到端 `tail_to_result_ms` P50 **59.30 ms** / P95 **59.48 ms** / max **59.51 ms**（`>85 ms` 0 帧，较目标 85 ms 留余 25.5 ms）；`:8896/api/snapshot` 确认 `profile=human_kinematic_v4`、`workspace_bytes=1032192`、`tracker_bytes=5556`、`internal_free=172,731 B`、`psram_free=5,911,052 B`。
  4. **10,200 帧长跑浸泡、6 项混沌故障注入与板端运维加固**：
     - 连续 10,200 帧（模拟 17.7 分钟 @ 9.6 Hz）102/102 次跌倒→短缺测→疑似→直立恢复循环：RSS f2000→f10000 漂移 `+8.55 MB`、`tracemalloc` `+131.7 KiB`，轨表/事件/脚底/配对缓存严格有界零泄漏；6/6 混沌注入（重复/回拨 seq、3.5 s 断流、>0.5 s TTL 过期、IMU 坏值/断流、地面遮挡 `foot_anchored` 兜底→`refined_plane` 升级、5,000 帧配对缓存边界）全通过。
     - 新增 Python 3.8 stdlib 生产工具：[range_service_healthcheck.py](../src/human_fall_detection/scripts/range_service_healthcheck.py)（bundle/file/ROS 校验）、[deploy_and_verify_release.py](../src/human_fall_detection/scripts/deploy_and_verify_release.py)（隔离验包/投递/切换/一键无损回滚，硬拒绝触碰 `current`）、[range-recognition-service.service](../src/human_fall_detection/deploy/range-recognition-service.service) 与 [docker-compose.recognition.yml](../src/human_fall_detection/deploy/docker-compose.recognition.yml) 监督模板，已纳入发布包并由 [test_delivery_hardening.py](../src/human_fall_detection/tests/test_delivery_hardening.py) 闭环验证。
  5. **LiDAR Studio 交付诊断与 1920×1080 真机联调巡检**：[server.py](../pc_apps/lidar_studio/server.py) 新增 `GET /api/diagnostics/summary`，前端新增“诊断自检”弹窗与一键导出 JSON 及 `planar_sheet_veto` 中文化；1920×1080 无头 Chromium 实测四模式（`board_causal`、`offline_research`、实机 `json_only` 与 `cloud_and_json` 均 `observability=valid` + `pairing=matched` + `refined_plane`）0 控制台错误、0 页面异常、0 溢出。
  6. **热路径优化、不可变发布包与 RK3588 交替有载基准 + 实机切换**：
     - 在 [range_image.py](../src/human_fall_detection/core/range_image.py)（float32 查表 + 边界精确 float64 回退 + `compute_aux=False`）、[range_engine.py](../src/human_fall_detection/core/range_engine.py)、[silent_ground_refiner.py](../src/human_fall_detection/core/silent_ground_refiner.py)（矩阵化 RANSAC 保持同序 RNG）、[range_live.py](../src/human_fall_detection/core/range_live.py) 与 [instant_tracker.py](../src/human_fall_detection/core/instant_tracker.py) 落地逐位/逐帧等价优化；生成不可变发布包 `range_service_delivery_v2.tar`（`release_id=e74caceb13c31fcbef7bd2f19291ab7feb0f7f09e39b0e3aba3258ebd906e1c2`，tar SHA256 `4b39d00a5b4eb9188414148dcb31717f56da08a7f59c096918572b4b927e79a2`，88 文件 82 `.py` Python 3.8 AST + 隔离解包全通）。
     - **RK3588 大核（cpu4,5 @ 2352 MHz，Python 3.8.10 / NumPy 1.17.4）4 轮新旧交替有载重放基准**（337 真实帧：`224823` 空场 + `houdao` 跌倒恢复 + `jixiedaiwanyao` 弯腰，结果 100% 一致）：有目标稳态 `service_compute_ms` 由旧版 `46a530d1...` P50 **39.25–40.04 ms** / P95 **72.41–75.82 ms** / max **86.39–87.61 ms** 降至新版 `e74caceb...` P50 **22.54–22.90 ms**（-42.7%）/ **P95 32.57–32.88 ms**（-55.8%，较 75 ms 目标留余 >42 ms）/ max **42.23–49.60 ms**；空场稳态 P95 由 28.43–30.42 ms 降至 **18.76–19.51 ms**。
     - **RK3588 平滑切换上线与 15 s 实流核验**：同步留存于 `slam-localization:/root/catkin_ws/human_fall_deploy/recognition_releases/e74caceb...` 与宿主 `/home/wel/.local/opt/lidar-rk3588/releases/e74caceb...`（保留旧版 `46a530d1...` 与 `.env.bak_46a530d1` 可一键回滚）；切换仅重启 `lidar-human-fall` 容器，145 唯一实流帧实测 **9.66 Hz**、**0 覆盖丢帧**、`service_compute_ms` P50 **28.17 ms** / P95 **32.90 ms** / max **40.28 ms**、`observability=valid`、`refined_plane` + `imu_static_gravity`（467 IMU 样本）、唯一发布者、`confirmed_enabled=false`；`slam-localization`（Up 7 weeks）与 `lidar-bird`（Up 3 days）零干扰。
- **全仓 `-B -W error` 回归**：`human_fall_detection` **967 OK**（skipped=1）、`human_capture` **69 OK**、`human_follow_calibration` **2 OK**、`pc_apps/lidar_studio` **24 OK**、`firmware/esp32s3_human` **17 OK** + `web` **3 OK**，以及全部 Node JS 测试套件（`studio_lib`、`webui/human_fall`、`webui/human_fall_preview`、`webui/human_capture`、`pc_apps/human_replay`）全通过，0 警告 0 失败。
- **剩余 `UNKNOWN` 边界**：因缺少独立逐帧人体/跌倒真值及现场长时真人/非人值守标注数据，现场真实准确率、召回率、每有效小时误报率、物理地面绝对误差及 S3 接上实雷达网口后有真人走入的长时现场表现仍为 **UNKNOWN**，维持 `confirmed_enabled=false`。机器证据见 [docs/evidence/2026-11-28_delivery_hardening/](evidence/2026-11-28_delivery_hardening/)。

## 2026-11-27 LiDAR Studio 同源配对、板端因果回放、坐蹲初锁与缺测/地面语义修复（本地闭环完成，未部署板端）

- 按[开发调试方案第 10 节](DEVELOPMENT_DEBUGGING.md#10-2026-11-27-rk3588-人体与跌倒识别实施计划)顺序完成第 1–4 步代码实现与 PC 侧第 5 步评估准备（全链路 Python 3.8.10 + stdlib + NumPy 1.17.4 兼容，`confirmed_enabled=false`；板端当前仍运行 11 月 25 日发布包 `46a530d1...`，未部署或触碰板端/驱动/网络/`data/`/junction）：
  1. **Studio 实时同源配对（防跨帧叠加）**：[live_source.py](../pc_apps/lidar_studio/live_source.py) 改为双侧有界缓存按 `(conn_gen, seq, stamp_secs, stamp_nsecs, frame_id)` + 64 位原始 ROS1 `PointCloud2` `wireSha256` 精确配对，`on_reconnect()` 隔离重连序号复用；纯 JSON 与点云+JSON 双模式均禁止跨帧复用旧预览/旧目标/旧疑似，并记录 `pairing_metrics()`（匹配/等待/晚到同帧预览/因驱逐或被取代丢失的有效结果数与等待耗时 P50/P95/max）；[view2d.js](../pc_apps/lidar_studio/web/view2d.js) 增加 `_previewToken` 防慢解码覆盖已清画布，[view3d.js](../pc_apps/lidar_studio/web/view3d.js) 清理过期尾迹，[panels.js](../pc_apps/lidar_studio/web/panels.js)/[studio_lib.js](../pc_apps/lidar_studio/web/studio_lib.js) 补全配对与缺测中文化状态。
  2. **Studio 板端因果回放（`board_causal`）**：[replay_source.py](../pc_apps/lidar_studio/replay_source.py)、[server.py](../pc_apps/lidar_studio/server.py) 与前端 `#replayModeSelect` 新增默认模式 `board_causal`（调用共享 `RangeService + RangeEngine(instant_start=True)` 从第 0 帧计算），保留 `offline_research` 作离线研究对照；缓存键隔离模式/配置/标定/代码 SHA（兼容旧离线缓存），显式标注重建 wire 身份与无 IMU（标称 26°），并补充真间隔/丢帧/>0.5 s 超时调度仿真 `run_causal_schedule_simulation`。
  3. **缺测、疑似去重、脚底锚定地面与边距口径分离**：[instant_tracker.py](../src/human_fall_detection/core/instant_tracker.py) 在疑似后短缺测（≤2 帧）维持“上次疑似 · 当前缺测”（`last_suspected_missing_echo`）、暂停累计 `low_posture_sec` 且跨越短缺测只计 1 次 episode；长缺测（>2 帧）在顶层与逐轨同时落回 `FALL_UNKNOWN`（`lost_after_suspected`，不再在无新直立观测时伪造 `FALL_UPRIGHT`）；`measurement` 单独记录径向背景边距（`0.22 m` / `0.14 m`）与物理离地高度；[silent_ground_refiner.py](../src/human_fall_detection/core/silent_ground_refiner.py) 在 `foot_anchored` 阶段显式标注 `offsetSource="upright_foot_anchor_only"`、`footConsistent=None`、`footResidualM=None`，仅在独立 `refined_plane` 收敛后才输出交叉残差。
  4. **坐蹲初锁两类失败独立定位与修复**：[instant_tracker.py](../src/human_fall_detection/core/instant_tracker.py) 新增默认关闭的诊断开关 `diagnostics=False`；诊断证实前三段（`083044/083120/083218`）并非距离图 BFS 断簇，而是第 0 帧人在场导致 `bg_far_mm` 自吸收下肢；侧面蹲起（`083254`）10/10 两步运动帧全被直线度门 `disp >= 0.60 * path_m` 拦截且暂态轨 `1.3 s` 硬超时。经 16 段实测 + 12 项合成对照（含 8 项悬挂鸟贴细杆/贴支架断开/窗帘摆动/悬空刚体上下晃/锁前快蹲负例）隔离 A/B 均 0 误锁、0 回退后，默认启用两项有名可切换配置：`enable_f0_body_completion=True` 与 `enable_vertical_articulation_lock=True`（支持显式设为 `False` 复现基线）：
     - 6 段主力（`houdao` f73→136、`qiandao` f155→209、`huanmandiedao` f109→197、`jixiedaiwanyao` 0 疑似、`110029`、`221125`）及空场 `224823` 与基线 **0 帧差异**；
     - 四段原 0 锁定坐蹲全部解锁且全程单 ID、0 误报疑似：`083044`（0→84 帧，f166）、`083120`（0→166 帧，f80）、`083218`（0→71 帧，f160）、`083254`（0→170 帧，f54）；`082717` 提早至 f34 锁定（41→292 帧）并检出倒地疑似与同 ID 恢复（f277）。
- **验证与边界**：
  - 全仓四套 `-B -W error` + JS 全过：`human_fall_detection` **964 OK**（skipped=1，含 `test_instant_start.py` 16 项及 Python 3.8 AST 检查）、`human_capture` **69 OK**、`human_follow_calibration` **2 OK**、`pc_apps/lidar_studio` **24 OK**（含 6 项同源配对 + 因果截断/跳转/缓存隔离/调度仿真）+ `studio_lib.test.js` 与 5 份 JS 语法检查全过；
  - 16 段 **4,179 帧** Studio `board_causal` 与直跑 `RangeService + RangeEngine(instant_start=True)` 逐帧 **0 差异**（PC 服务侧 `diagnostics=False` P50 **8.10–14.61 ms** / P95 **12.74–23.88 ms**）；1920×1080 真实浏览器验证因果/离线切换、纯 JSON “有图→待图”清屏及“上次疑似 · 当前缺测”展示、点云错帧拒叠（0 控制台/页面错误，截图 [browser_live_mismatched_cleared.png](evidence/2026-11-27_studio_causal_and_tracker_dev/screenshots/browser_live_mismatched_cleared.png)）；
  - **边界与下一步**：工作区另含本轮前既有未提交的 11 月 25 日性能优化改动（`range_image/live/png/service/wire.py`、`range_service_node.py`，与板端已部署包 `46a530d1...` 边界已记入 `FILES_SHA256.json`）；无逐帧人体/跌倒真值，现场准确率/召回率/每有效小时误报及 **RK3588 有目标实机延迟（第 5 步板测）仍为 UNKNOWN**，需用户明确授权后再打包并在板端执行新旧交替有载重放对比。证据见 [docs/evidence/2026-11-27_studio_causal_and_tracker_dev/](evidence/2026-11-27_studio_causal_and_tracker_dev/)。

## 2026-11-27 RK3588 与 LiDAR Studio 优化方向评估

- 已将后续实施顺序、分割与运动对照实验、状态语义和板端有载测量方法写入[开发调试方案第 10 节](DEVELOPMENT_DEBUGGING.md#10-2026-11-27-rk3588-人体与跌倒识别实施计划)。首项从 Studio 两帧错配反例和正确配对正例开始。

- 当前工作区与 11 月 25 日部署包的 15 段 4,131 帧 PC 因果回放中，逐帧目标 ID、目标源行、跌倒状态和地面阶段一致。Studio 实时入口可复现跨帧叠加，建议先按源帧配对，再让 Studio 支持与板端相同的因果回放入口。
- 坐下/蹲下起身的四段回放将初锁位移门从 0.11 m 单独降至 0 后仍全程零锁定。下一轮宜分别检查前三段候选的高度覆盖与侧面蹲起的运动证据。现场人体效果 UNKNOWN。本轮评估记录见 [PROGRESS.md](PROGRESS.md) 与[逐帧回放对照](evidence/2026-11-27_optimization_review/REPLAY_COMPARISON.json)。

## 2026-11-25 RK3588 人体/倒地识别常驻服务上线（`--instant-start` 免空场 + `/inno_imu` + 后台无感精修）

- 按用户明确要求部署至 RK3588（`192.168.31.58`，`slam-localization` 容器），未碰驱动 `inno_lidar_node`（PID `126812`）、`foxglove_bridge`（PID `105`）、采集 `capture_server.py`（PID `57942`）、页面服务（`57954`/`174`）、网络、`data/`、junction 与共享 `current`；`imu-web` 保持 `Exited (0)`。
- **不可变发布与切换**：
  - 包：[range_service_instant_v1.tar](evidence/2026-11-25_board_instant_deploy/range_service_instant_v1.tar)（`release_id=46a530d156854aff8ab6f3d513092278330bd2fc9aba18610c811b764bf25e33`，tar SHA256 `9f9ce67065a9765a7be6543d94f07a0d50c5cd71f9b821684fca5294dae6c34d`，88 文件含 86 载荷）。
  - 板端 Python 3.8.10 / NumPy 1.17.4 核验 86/86 文件 SHA256 与隔离导入通过（`BOARD_VERIFY_OK`）；平滑停止旧 `range_service_node.py` PID `127841`（保留旧 release 目录 `22f23d30...` 供回滚），以 `taskset -c 4-7` 大核启动新服务 PID **`128168`**（run `range_20261125T0401Z_instant`，`--instant-start --mount-pitch-deg 26.0 --mount-roll-deg 0.0`，默认订阅 `/inno_imu`，`/single_target_live/state` 唯一发布者，`node.log` 0 字节 0 报错）。
- **板端 `/inno_imu` 轴向核查与实机 15 s 实流基准**（`BOARD_LIVE_BENCHMARK.json`、`BOARD_CPU_STATUS.txt`）：
  - 现场 `/inno_imu` 约 200 Hz，`linear_acceleration ≈ [-4.13, +0.01, +9.08] m/s²`（模长 `9.97 m/s²`）、`|ω| ≈ 0.041 rad/s`，单位向量 `[-0.414, +0.001, +0.910]` 与前日拟合地面法向同向同号（夹角约 4.0°；仍诚实标注 `imuExtrinsicsVerified=false`）。
  - **零空场零等待**：启动 2 s 内即收敛至 `refined_plane`（`normal=[-0.4430, -0.0178, 0.8964]`、`offsetM=1.3288 m`，`inliers=456`、`rms=16.8 mm`、`p95=31.6 mm`、`span=2.21×1.94 m`、`below_fraction=0.3%`、`tilt_diff_deg=1.92°`、`steady_consistent`）。
  - **实时性能（15.0 s / 145 唯一源帧，空场静止场景）**：**9.67 Hz / 0.0% 丢帧**（0 覆盖）；`service_compute_ms` P50 **40.44 ms** / P95 **59.51 ms** / max **77.84 ms**（其中 `decode_ms` P50 **20.46 ms**、`instant_tracker_ms` P50 **8.61 ms**、`silent_refine_ms` P50 **0.20 ms** / max 34.21 ms、异步 `preview_ms` P50 **16.07 ms**、`result_source_age_ms` P50 **59.74 ms** / max **98.12 ms**）；纯 JSON 带宽 **10.56 Mbps**；板端 CPU **74.8%** 单核（较旧 v2 `109%` 显著下降）、RSS **82.6 MB**（较旧 v2 `223.9 MB` 降 63%）；空场 `locked_frames=0`（0 误锁），`confirmed_enabled=false`。
- **端到端与回归验证**：
  - `-B -W error`：`src/human_fall_detection/tests` **959 OK**（skip 1）、`pc_apps/lidar_studio/tests` **17 OK** + `studio_lib.test.js` 全过；解包隔离回放 `houdao`（f73 疑似/f136 直立恢复、单 ID `g0_t0001`）与 `jixiedaiwanyao`（0 误报）通过；`STUDIO_LIVE_E2E.json` 实测 `LiDAR Studio` 双模式（`json_only` 53.3 KB/帧 + `cloud_and_json` 20,242 点）实时消费板端新流全通。
- **边界**：15 s 板端实测为现场静止无真人场景，真人走入后的板端实测耗时、现场真人锁定/倒地识别准确率、召回率与误报率及物理地面真值仍为 **UNKNOWN**，`confirmed` 关闭。证据见 [docs/evidence/2026-11-25_board_instant_deploy/](evidence/2026-11-25_board_instant_deploy/)。

## 2026-11-25 RK3588 “开机直接算 + 后台无感精修”重构（`--instant-start`，本地闭环完成未部署板端）

- 为 RK3588 识别服务新增免空场、免阻塞地面拟合的可选运行模式（默认不改既有 `--declare-empty-prefix` / 离线回放零差异契约；全链路 Python 3.8.10 + stdlib + NumPy 1.17.4 兼容）：
  1. [silent_ground_refiner.py](../src/human_fall_detection/core/silent_ground_refiner.py)：
     - `GravityUpEstimator`：第 0 帧即由标称安装角（默认 `pitch=26°, roll=0°`）给出 `gravity_up` 与水平配平 `displayPlane`；收到静止 `/inno_imu`（`|a|∈[8.5,11.0]`、`|ω|≤0.15 rad/s`、连续 ≥10 样本）后离散提交，小抖动不触发下游重置（显式标明 `imuExtrinsicsVerified=False`）。
     - `SilentGroundRefiner`：后台周期（收敛期每 5 帧、稳态每 25 帧）仅取静态非前景点云沿 `gravity_up` 找最低显著水平峰，执行确定性 RANSAC + TLS 精修 + 倾斜一致门 + 水平跨度门 + “平面下方静态点 < 3%”防桌面/床面劫持门；3 次一致后原子提交 `refined_plane`，收敛后遇遮挡冻结保持、不掉回未配平；另提供直立人脚底 `h_p02` 兜底（`foot_anchored`）与交叉校验（`footConsistent`）。
  2. [instant_tracker.py](../src/human_fall_detection/core/instant_tracker.py)：
     - 完整移植并 NumPy 向量化 ESP32-S3 v3 + 2026-11-22 悬挂鸟粘连修复核心：第 0 帧自举最远背景包络（免 50 帧空场）、两阶段 2D 距离图深度连通保留精确 `source_rows`、垂向连续性/IQR/三段占比门、水平 `(u, v)` 位移窗口与上下半区协同运动门、$\alpha$-$\beta$-$\gamma$ 头顶垂向运动学与体态坍塌三联状态机（`upright / descending / suspected`，`confirmed_enabled=False`）。
     - 后台精修切换 `gravity_up` 时，按各活跃轨迹当前 3D 中心平移重投影基线与滤波状态，**零 ID 切换、零速度尖峰、零清空跌倒史**；精修获得 `offset_m` 后自动启用额外物理悬空门（`bottom_above_ground > 0.95 m`）并暴露 `InstantBackgroundAdapter` 供 `human_physical_v1` 局部回收使用。
  3. 服务与工作台贯通：[range_engine.py](../src/human_fall_detection/core/range_engine.py)、[range_service.py](../src/human_fall_detection/core/range_service.py)、[range_service_node.py](../src/human_fall_detection/scripts/range_service_node.py) 新增 `--instant-start`、`--mount-pitch-deg`、`--mount-roll-deg`、`--imu-topic`、`--disable-imu`，通告 `instant_start` / `silent_ground_refinement` 能力并支持 `submit_imu`；[pc_apps/lidar_studio/](../pc_apps/lidar_studio/) 透传 `local_range.kinematics` 并在健康条/原因码展示 `免空场自适应`、`重力配平(精修中…)`、`后台精修(非真值)` 与运动学原因码。
- **验证**：
  - 全仓五套 `-B -W error` + Node 全过：`human_fall_detection` **959 OK**（skip 1，含新增 [test_instant_start.py](../src/human_fall_detection/tests/test_instant_start.py) 11 项 + Python 3.8 AST 检查）、`human_capture` **69 OK**、`human_follow_calibration` **2 OK**、`pc_apps/range_fall` **84 OK**、`pc_apps/lidar_studio` **17 OK**（含 `houdao` r2 130/130 帧 0 差异与 `instant_start` 纯 JSON 透传测试）+ `studio_lib.test.js` 全过。
  - **15 段真实 IFW192S 录制零空场零预拟合因果回放**（7 段主力 2,197 帧 + 8pack 8 段 1,934 帧 = 4,131 帧，仅给标称 26°、不喂离线背景/地面）：
    - **15/15** 在第 0 帧即输出配平 `displayPlane`；**15/15** 在第 **9–19 帧（~0.9–1.9 s）**后台静默收敛至 `refined_plane`（含旧阻塞拟合失败的 `082829`/`082906`/`083218`）；相对全段非因果离线参考平面，法向差 **0.26°–0.87°**、地面偏移差 **0–16 mm**；精修切换造成 ID 跳变 **0 次**。
    - 7 段主力回放：后倒 `f73→恢复 f136`、前倒 `f155→恢复 f209`、慢倒 `f109→恢复 f197` 全程单一 ID `g0_t0001` 且同 ID 直立恢复；系鞋带弯腰、386 帧、126 帧、780 帧对照均 **0 误触发 `suspected`**，全程单 ID；PC 单帧耗时（`instant_only`）P50 **9.3–15.8 ms** / P95 **18.5–32.1 ms**（含 `ScanGrid.decode`），叠开 `human_physical_v1` 时 P50 **40.1–56.0 ms** / P95 **71.6–120.8 ms**（780 帧 P50 10.9 ms）。
- **已知边界**：8pack 中 4 段（`083044/083120/083218/083254`）`locked=0`（其中 `083254` 有 175 帧暂态直立轨未跨过 `0.11 m` 动态位移初锁门），体现免空场动态初锁“拒静态杂物但对原地极慢/不动人员不初锁”的固有权衡；前景 14 cm 贴地截断使直立脚底 `h_p02` 稳定高于精修地板约 `0.14–0.22 m`；**本轮未部署至 RK3588 板端**，板端实机耗时、现场 `/inno_imu` 轴向复核、真实人体/跌倒准确率与误报率仍为 **UNKNOWN**，`confirmed` 关闭。证据见 [docs/evidence/2026-11-25_rk3588_instant_start_refinement/](evidence/2026-11-25_rk3588_instant_start_refinement/)。

## 2026-11-24 RK3588 板端常驻识别服务上线（v2：`human_physical_v1` + `--single-person-lock` + 地面配平）与 `LiDAR Studio` 板端纯 JSON 实时联调

- 按用户指令停止板端 `imu-web` 容器（`Exited (0)`，保留未删），不碰驱动（`inno_lidar_node`）、网络、采集（`:8766`）与共享 `current` 软链：
  - **板端服务扩展与 v2 优化**（Python 3.8.10 / NumPy 1.17.4）：[range_engine.py](../src/human_fall_detection/core/range_engine.py)、[range_service.py](../src/human_fall_detection/core/range_service.py)、[range_service_node.py](../src/human_fall_detection/scripts/range_service_node.py) 新增可选 `--human-physical-v1`、实例级 `--single-person-lock`（碎片预筛 + 地面可用时初锁要求人体几何相容，不改全局 `SETTINGS`）、紧凑 `local_range.bbox` 与 `point_count`；[range_features.py](../src/human_fall_detection/core/range_features.py)/[human_prior.py](../src/human_fall_detection/core/human_prior.py) 用单帧 O(1) `valid_source_row_mask` 替代 `np.isin` 并修正 `choose_single` 同级竞争；[range_normals.py](../src/human_fall_detection/core/range_normals.py)/[human_belief.py](../src/human_fall_detection/core/human_belief.py) 改为分轨紧凑多 ROI 法向（与全图逐位等价）。打包不可变包 `range_service_phys_v1_v2.tar`（`release_id=22f23d303590c6a6311a56c4b921e69d7285906cececce174959b1717af799c6`，SHA256 `be1450058fd605cf1a68ed8144910b8dbaa53ab5567627cb881a235b20c66cb2`，84 文件核验通过），部署在 `slam-localization` 独立目录，以 `taskset -c 4-7` 大核运行（PID `127841`，run `range_20261124T0557Z_phys_v1_lock`，`--declare-empty-prefix --fit-ground-out .../site_ground --human-physical-v1 --single-person-lock`）。
  - **板端初始化与 RK3588 实测**：
    - 现场空场 15.02 s / 146 唯一源帧（`BOARD_LIVE_BENCHMARK_v2.json`）：50 帧背景 `ready`、25+3 帧现场地面 `bound`（`current_patch_support` 四区全 PASS）；**9.72 Hz / 0.0% 丢帧**，`service_compute_ms` P50 **50.24 ms** / P95 **59.65 ms** / max **66.60 ms**，`locked_frames=0`（消除 v1 7 条 18–52 点碎片误锁与 41% 丢帧/TTL 频繁清史），纯 JSON（含 192×256 PNG 预览）带宽 **11.12 Mbps**。
    - RK3588 同机内存合成 A/B（1 大簇 + 5 处散落杂物，`BOARD_AB_SYNTH_BENCH.txt`）：v1 无锁 P50 **216.7 ms**（法向 51.4 ms）→ v2 无锁 **163.0 ms**（法向 20.0 ms）→ v2 + `--single-person-lock` **60.5 ms** / P95 **79.1 ms**（5 杂物全滤除，提速 3.6×）。
  - **PC 端 `LiDAR Studio` 升级**：[live_source.py](../pc_apps/lidar_studio/live_source.py) / [server.py](../pc_apps/lidar_studio/server.py) / [web/](../pc_apps/lidar_studio/web/) 新增 **`板端纯 JSON（低带宽）`**（默认，只订阅 `/single_target_live/state`）与 **`板端 JSON + 3D 点云`** 一键切换，完整透传背景/地面 `displayPlane`/回收点/`human_physical_v1`，探测超时放宽至 `2.5 s + 1 次重试`；本地服务运行于 `http://127.0.0.1:8960/`。
  - **验证与边界**：`-B -W error` 全过（`human_fall_detection` 948 OK / skip 1、`pc_apps/range_fall` 84 OK、`pc_apps/lidar_studio` 16 OK 含 `houdao` r2 130/130 帧 0 差异 + `studio_lib.test.js` 全过）；WS 端到端与 `1920×1080` 浏览器双模式实页核验 0 报错。**边界**：真人走入触发完整肢体回收后的 RK3588 耗时、真人锁定与跌倒准确率/召回率/误报率及物理地面真值仍为 **UNKNOWN**，`confirmed` 关闭。证据见 [docs/evidence/2026-11-24_board_range_service_deploy/](evidence/2026-11-24_board_range_service_deploy/)。

## 2026-11-24 雷达体态工作台（`pc_apps/lidar_studio/`，P0–P5 回放与 P4 真机只读实流全验证）

- PC 端独立无构建 Web 控制中心，Windows 一键启动入口 [start_studio.cmd](../pc_apps/lidar_studio/start_studio.cmd) 或 `python -B pc_apps/lidar_studio/server.py --host 127.0.0.1 --port 8960`（协议见 [CONTRACT.md](../pc_apps/lidar_studio/CONTRACT.md)，使用说明见 [README.md](../pc_apps/lidar_studio/README.md)）：
  - **三屏同屏 & 多视角**：主视图 3D 点云（[view3d.js](../pc_apps/lidar_studio/web/view3d.js)，基于本地副本 Three.js r128 与自定义点精灵 Shader，支持 5 种着色与正面/侧面/俯视/传感器/立体 5 视角平滑补间、跟随目标、配平显示切换、包围盒、几何骨架及轨迹尾迹）；192×256 原生 `rotate180` 2D 距离图（[view2d.js](../pc_apps/lidar_studio/web/view2d.js)，与 `core/range_live.py::preview_rgb` 同色标 0.1–8.0 m，叠加目标/回收掩码、骨架 `imageXY` 投影与鼠标悬停读数）；USB 摄像头对照画面（[camera_hub.py](../pc_apps/lidar_studio/camera_hub.py)，回放按 `bag_time_sec` vs `recv_unix_ns` `±250 ms` 对齐、实时对板端 `:8081/stream` 单连接扇出，绝不进入算法链）。
  - **算法与状态对齐**：[replay_source.py](../pc_apps/lidar_studio/replay_source.py) 复用 `RangeRuntime(..., human_physical_v1=True)` 输出与 `range_engine.py` 对齐的状态字段，`CONFIRMED_HUMAN` 显示为“多证据物理一致（非真值）”，`confirmed` 关闭；缓存写 `pc_apps/lidar_studio/.cache/`（`.gitignore` 忽略），不写 `data/` 或 `captures/`。
  - **验证**：`node pc_apps/lidar_studio/web/studio_lib.test.js` 全过；本模块 `python -B -W error` 15 项全过（含 `cap_20261028_houdao` 130/130 实测帧与 r2 账本 0 差异、mock Foxglove 实时闭环与离线探测）；四套全仓 `-B -W error` 全过（945 skip 1 / 69 / 2 / 15）；**RK3588 真机只读实流验证通过**：Foxglove `/innolidar_points` 实测 **8.62 Hz / 0 丢帧**（处理 `9.97–21.75 ms`、本地帧龄 `15–31 ms`、降采样 1/2 约 20,833 点），相机 `:8081/stream` 单连接扇出 **10.29 Hz**（均值 88.7 KB/帧）；1920×1080 浏览器 6 场景截图（含真机三屏实时流 [06_live_board_streaming.png](evidence/2026-11-24_lidar_studio/screenshots/06_live_board_streaming.png)）核对 0 报错。
  - **边界**：实测时板端 `/single_target_live/state` 未发布消息（2.5 s 为 0 条），实时只读模式不擅自声明空场前缀，故背景/地面如实显示“未声明”，仅展示实时 3D/2D/相机流；人体/跌倒真值效果仍为 **UNKNOWN**。证据见 [docs/evidence/2026-11-24_lidar_studio/](evidence/2026-11-24_lidar_studio/)。

## 2026-11-24 RK3588 纯雷达阶段 1 物理人体识别增强（`human_physical_v1` r2，离线闭环未部署板端）

- 100% 纯雷达（零相机依赖）、Python 3.8.10 + stdlib + NumPy 1.17.4 兼容；默认关闭，`RangeRuntime(..., human_physical_v1=True)` 显式开启（配置记 `revision=physical_v1_r2`）。只追加 `human_physical_v1` 遥测字段，不回写原跟踪 / 跌倒链，**目前不影响产品行为**：
  1. [range_normals.py](../src/human_fall_detection/core/range_normals.py)：有序网格 `roi_bbox` 局部法向、法向熵、单/双平面内点占比、近地法向对齐。
  2. [human_prior.py](../src/human_fall_detection/core/human_prior.py)：原 `describe()` 不变；`describe_physical_v1` 做 10 层剖面 + 平面 / 双面盒体 / 悬挂粘连拒识。r2：断层 / 低填充判据要求底部离地（p02 ≥0.20 m），桌面遮挡中段的站立人不再被拒。
  3. [human_kinematics_filter.py](../src/human_fall_detection/core/human_kinematics_filter.py)：r2 用“非目标且 prior 不兼容”的静止杂物轨迹在线标定残差速度噪声底（可选调参集离线回退 0.1313 / 0.1019 m/s）；刚体 ≤0.8×、非刚体 ≥2.5×；未标定时两者都不产生。振荡只作软证据，“悬空振荡”要求整窗最低点 >0.30 m。
  4. [full_body_recovery.py](../src/human_fall_detection/core/full_body_recovery.py)：核心→肢体局部回收 + 贴地法向剥离 + 平面截断 + 竞争 / 膨胀 / 平面泄漏护栏（本轮未改）。
  5. [human_belief.py](../src/human_fall_detection/core/human_belief.py)：Log-Odds 三态（上限 5）；硬否决只来自平面 / 悬挂 / 碎片 / 法向平面，否决帧封顶 1.0 并把 `CONFIRMED` 降为 `CANDIDATE`；振荡、悬空振荡、刚体平移都是软惩罚。各阶段异常隔离并输出原因码，`RangeRuntime` 外层再兜底。
- **验证**：四套 `-B -W error` 全过（`human_fall_detection` 945 OK / skip 1，含 26 项物理变体测试；`human_capture` 69；`human_follow_calibration` 2；`esp32s3_human` 15）。调参集 7 段（2,197 帧）只用于推导噪声底 / 门限；验证集 9 段（1,982 帧，2026-10-13 8pack + `224823`）只跑不调。两集原链 `parity_diff=0`，评估器全 `ok`；目标 `CONFIRMED` 占比调参集 0.819、验证集 0.932（无真值，只是状态分布）；验证集在线噪声底 0.117–0.200 m/s；回收在跌倒 / 低姿帧拒绝率明显高于直立帧（调参集 suspected 37/76 vs upright 13/867）。
- **已知限制**：人形弯曲刚体在带真实噪声时运动学上与人无法区分（只能不加分）；`no_ground_contact` 依赖地面拟合精度（8pack 段大量触发）；刚体通道在验证集上不是严格盲测；回收新增点的人体归属无真值。
- **边界**：原始鸟归档本地缺失；离线回放用整段非因果背景与离线拟合地面；准确率 / 召回率 / 误报率 / 完整性与 RK3588 板端耗时为 **UNKNOWN**，`confirmed` 跌倒告警关闭；真实负例采集与板端测时需用户授权。证据见 [r2](evidence/2026-11-24_rk3588_human_phys_v1_r2/) 与 [r1](evidence/2026-11-24_rk3588_human_phys_v1/)。

## 2026-11-22 ESP32-S3 悬挂鸟粘连误锁与误触发 FALLING 本地修复（未部署板端）

- 针对现场视频 `0:15–0:16` 悬挂鸟模型 `#7`（`2.39 m, X=1.82/Y=1.14/Z=0.91 m, H=1.58 m, W=0.51 m, 220 pts` 粘连支架/桌面后断开突降至 `H=0.25 m / 180 pts` 误触发 `FALLING`），在本地 [human_tracker.hpp](../firmware/esp32s3_human/human_tracker.hpp) / [human_tracker.cpp](../firmware/esp32s3_human/human_tracker.cpp) 加强直立人体准入与初锁运动门（不增 `Workspace` 静态内存，保持 1,032,192 B）：
  1. `grow_cluster` 复用 2 cm 垂向直方图计算四分位高差 `iqr_height_m`、4 cm 垂向填充率 `vertical_fill`、最大垂向空洞 `max_vertical_gap_m`、上中下三段最小点数占比 `min_third_ratio`，以及上下半区运动点数 `motion_lower / motion_upper`。
  2. `upright_geometry` 增加悬空底行拦截（`r0 <= 98`）、宽簇最小点数（`W >= 0.25 m` 时 `>= 260` 点）及垂向连续/核心分布门（`vertical_fill >= 0.72`、`max_vertical_gap_m <= 0.14 m`、`iqr_height_m >= 0.28 * H`、`min_third_ratio >= 0.10`）。
  3. 初锁运动窗口 `MotionWindow` 改用水平 `(u, v)` 位移（避免垂向粘连比例变化漂移 `ch` 伪造行走位移），初锁要求 `>= 260` 点且上下半区均有运动（或头底均稳定的连贯径向移动）。
- 验证：`g++ -O3 -std=c++17 -Wall -Wextra -Werror` 0 警告编译；`-B -W error` 核心 15 项（含新增 3 项悬挂鸟粘连断开、仅上半区运动粘连静态底座、中高行悬空物体回归，三项在旧 `human_host_v3.exe` 上分别误锁 24/7/9 帧，在新版均 0 帧）与 Web 3 项全过。6 段 1,417 帧开发回放与 v3 逐帧对照：实测锁定帧数（147/142/200/224/263/102）、跌倒疑似首帧（f73/f156/f110）、同 ID 直立恢复（f136/f209/f197）均 0 回退，且 `qiandao` f74 的 183 点碎片暂态轨被消除（IDs `[2] -> [1]`）。
- **边界**：仅完成本地代码修改、主机编译与离线回放/单测，**未重新编 ESP-IDF 镜像或烧录至板端**（板端当前仍运行 v3）；现场悬挂鸟实流改善与真人准确率/召回率/误报率仍为 **UNKNOWN**，`confirmed` 关闭。证据见 [docs/evidence/2026-11-22_esp32s3_bird_adhesion_fix/](evidence/2026-11-22_esp32s3_bird_adhesion_fix/)。

## 2026-11-22 ESP32-S3 人体 v3 同轨恢复与实流

- v3 源码、构建配置、测试和看板已发布到 [GitHub 的 `codex/esp32s3-human-v3` 分支](https://github.com/xiaoxiaoshibw/rk3588-human-fall-ifw192s/tree/codex/esp32s3-human-v3/firmware/esp32s3_human)，提交 `ec2899f`。发布版实时看板通过 `--port` 与 `--calibration` 接收现场设备参数，systemd 配置方式见该分支 README。
- RK3588 [实时人体看板](http://192.168.31.58:8896/) 运行 `human_kinematic_v3`，页面已打开并显示 `LIVE · ACTIVE`。Protocol 2 目标表显示距上次续期的秒数。应用区与 Web 旧版备份位于板端 `~/.local/opt/esp32s3-human-web/releases/20261122-v3/previous/`，同一 release 存有 v2 镜像。首轮上线检查超时后验证已回滚，延长检查窗口后重新烧录并验证同一 v3 镜像，服务在约 17 秒完成启动。
- v3 保留原有人体准入门槛，已锁轨迹可由微动或实测头顶位移续期，静止释放期 25 秒。倒地与起身使用有水平和深度约束的关联，1–2 帧短缺测不推测目标或累计低位证据。三段指定跌倒的疑似首帧为 f73、f156、f110，同 ID 实测直立恢复为 f136、f209、f197。五段原先换 ID 的录制在固定区间均消除切换，第六段仍单轨。慢倒缺测 1 帧，系鞋带片段共缺测 6 帧且每次最多 1 帧。六段开发回放和 780 帧双鸟对照见 [逐帧对照](evidence/2026-11-22_esp32s3_human_v3/final/SUMMARY.json)。
- 现场 SSE 约 15 秒、146 个连续 active 帧，9.65 Hz，0 锁定、0 疑似。解算 P95 52.87 ms、跟踪 P95 31.33 ms、尾包到结果 P95 84.14 ms，空闲 SRAM 172,987 B、PSRAM 5,911,052 B。真人走动、真实跌倒和长时间运行的准确率及误报率仍为 **UNKNOWN**。实流与固件证据见 [v3 实流](evidence/2026-11-22_esp32s3_human_v3/live_v3.json) 和 [v3 镜像](evidence/2026-11-22_esp32s3_human_v3/esp32s3_human_fall_v3.bin)。

## 2026-11-22 ESP32-S3 动态人体锁定与轨迹时效

- 本地固件 `human_kinematic_v2` 在 [ESP32-S3 人体核心](../firmware/esp32s3_human/README.md) 接入人体尺寸、1.3 秒同轨运动窗口、5 秒锁定续期、12 秒疑似低位保持和缺测断链。覆盖归属于有实测关联的轨迹，过期回波可重新融入背景。Protocol 2 协议保留，串口只发当前帧实测锁定。RK3588 Web 本地版本在目标最后出现 20 秒后清理轨迹及波形，事件日志独立保留。
- C++ 和 Web 单测共 15 项通过。6 段 1,417 帧开发录制中，首次实测锁定高度低于 0.90 m 的轨迹从 6 条降至 0 条。后倒、前倒主轨、慢倒的新版本疑似首帧为 73、156、110。前倒旧版第 121 帧的疑似来自次要轨迹，旧版主轨首帧为 156。系鞋带与其余两段无疑似。另用 780 帧双悬挂鸟模型录制做新旧对照，两版均为 0 锁定、0 疑似。证据见 [逐轨对照](evidence/2026-11-22_esp32s3_dynamic_human/replay_comparison.json) 和 [本地 Web SSE 回放](evidence/2026-11-22_esp32s3_dynamic_human/web_replay.json)。
- 新 [ESP32-S3 固件镜像](evidence/2026-11-22_esp32s3_dynamic_human/esp32s3_human_fall_v2.bin) 已由 ESP-IDF 5.5.3 构建，252,768 B。现场网页只读快照仍报告 `human_kinematic_v1`。新版本的现场识别准确率、漏检率、隔夜误锁表现和板端耗时为 **UNKNOWN**，跌倒输出上限为 `FALL_SUSPECTED`。持续静止的人会按锁定时效释放，重新运动后需要重新满足人体准入。

## 2026-11-21 ESP32-S3 人体运动学与跌倒固件真机烧录与实流验证
- 新增独立 ESP-IDF 固件工程 `firmware/esp32s3_human/esp_idf/`（`CMakeLists.txt`、`sdkconfig.defaults`、`main/main.cpp`、`main/w5500.hpp`、`main/wire.hpp`、`main/geometry.hpp`、`test_live_s3.py`），在 `HumanTracker` 补齐 `set_cell_range_mm` 快路径避免 49,152 次/帧 `sqrtf`；本机 ESP-IDF v5.5.3（240 MHz、`-O3`/PERF、16 MB Flash、Octal PSRAM 80 MHz）一次编过，生成 `esp32s3_human_fall.bin`（251,280 B，SHA256 `de991953849aa9a3c384232eb92b0e652e953f7382ae8a725a1ff5ad462c5457`）。
- 用户授权 SSH 3588（`192.168.31.58`）烧录实测：临时停止 `lidar-bird-s3.service` 释放 `/dev/ttyACM4`（`usb-1a86_USB_Single_Serial_54E2025778-if00`），通过纯 Python `esptool v4.12.dev1` 写入应用分区 `0x10000` 并校验通过（芯片 ESP32-S3 rev v0.1、8 MB PSRAM、MAC `34:85:18:ac:f9:04`；保留原 bootloader/分区表及 `/home/wel/.local/opt/lidar-bird-s3/` 回滚镜像）。
- **20 s 真机实流实测（W5500 80 MHz SPI 直连 IFW192S、0 帧空场、标称 pitch=26°）**：
  - 内存余量：`internal_free = 173,499 B`（~169 KB SRAM 空闲）、`psram_free = 5,911,052 B`（5.64 MB PSRAM 空闲）；`workspace_bytes = 1,032,192 B`、`tracker_bytes = 4,752 B`。
  - 吞吐与稳定性：169/169 完整 active 帧，0 unknown 帧、0 序列号跳洞、0 错误、实测 **9.64 fps**（满雷达帧率）。
  - **ESP32-S3 单核实测耗时**：`materialize_ms` P50 **52.62 ms** / P95 **52.73 ms** / max 52.77 ms；`tracker_step_ms` P50 **21.22 ms** / P95 **21.38 ms** / max 21.45 ms；端到端 `tail_to_result_ms` P50 **73.80 ms** / P95 **74.03 ms** / max **74.12 ms**（`>100 ms` 0 帧，距 104 ms 帧周期留有 ~30 ms 余量）。
  - 现场静态/无人空场景：`valid_cells_mean = 46,954`、`fg_seeds_mean = 273.3`、`locked_frames = 0`、`fall_suspected_frames = 0`。
- 协议完全兼容 Protocol 2：已新增专用人体运动学与跌倒 Web 看板 `firmware/esp32s3_human/web/`（`human_s3_web.py`、`human_s3_live.html`、`esp32s3-human-web.service`、`test_human_s3_web.py`），部署至 3588 `~/.local/opt/esp32s3-human-web/` 并以 `esp32s3-human-web.service` 监听 **`http://192.168.31.58:8896/`**（已停止 `lidar-bird-s3.service` 释放串口，保留 `/home/wel/.local/opt/lidar-bird-s3/` 不动）。实时 SSE 与 `/api/snapshot` 验证通过（`input_status: streaming`，`9.65 fps`，`74.1–74.3 ms`，展示俯视图、2D 扫描框、头顶高度/落差/速度/加速度曲线、跌倒告警条与目标表）；`-B -W error` 2 项 Web 单测全过。证据 `docs/evidence/2026-11-21_esp32s3_human_web/`。
- **边界**：本轮 20 s 实测为现场静止场景，尚未有真人走入或真机现场跌倒测试，真机人体锁定/跌倒准确率与误报率仍 **UNKNOWN**，`confirmed` 关闭。PC 6 项单测（`-B -W error`）复跑全过。证据 `docs/evidence/2026-11-21_esp32s3_human_live_flash/`。

## 2026-11-21 ESP32-S3 无空场人体运动学与跌倒核心（C++17 原型）
- 新增独立纯 C++17 核心 `firmware/esp32s3_human/`（`human_tracker.hpp/.cpp`、`host_replay.cpp`、`run_sessions.py`、`test_human_tracker.py`），全 `float32`、零堆分配、零外部依赖，静态工作区仅 **1,032,192 B（1.01 MB）** + 对象 **4,776 B**，可直接迁入 ESP32-S3（8 MB PSRAM + 512 KB SRAM）。
- **去空场与免地面拟合**：第 0 帧直接初始化最远背景包络与帧间距离图（`uint16_t` 毫米级），由帧间突近 + 2D 距离图 BFS 区域生长与锁定保持拉出人体；仅需重力方向 `gravity_up`（来自 IMU 或标称安装 pitch/roll），无需 25+3 帧地面拟合或地面 offset；用 $\alpha$-$\beta$-$\gamma$ 滤波平滑 10 Hz 头顶垂向速度/加速度，结合体态坍塌（$H \le 0.55\text{ m}$ 且 $H/W \le 0.55$）与持续低位（$\ge 1.2\text{ s}$）输出 `FALL_SUSPECTED`（`confirmed` 关闭）。
- **离线验证**（仅标称 pitch=26°、0 帧空场、无地面拟合）：`g++ -O3 -std=c++17 -Wall -Wextra -Werror` 0 警告编译；`-B -W error` 6 项单测全过；6 段真实会话（1,417 帧）回放：后倒 65 帧（首帧 f73）、前倒 65 帧（f121）、慢倒 88 帧（f109）均由 `FAST_KINEMATIC` 检出；系鞋带弯腰/蹲 0 帧、386 帧标准场景 0 帧（单 ID）、126 帧标准场景 0 帧（单 ID）；PC 单帧 C++ P95 耗时 **0.27–0.41 ms**。
- **边界**：6 段为开发对照集、无逐帧人体/跌倒 GT，真实准确率/召回率/误报率与 ESP32-S3 真机实测耗时均 **UNKNOWN**；上电即静止不动的人在移动前不会触发运动种子；未改既有 `src/`、`data/`、junction 或板端。证据 `docs/evidence/2026-11-21_esp32s3_human_kinematic/`。

## 2026-11-16 QT 实时页“断断续续”归因与板端现状
- 板端识别服务于 14:33 由现场重启（release `1be292b6`，run `range_restart_20261116T0600Z`，唯一发布者）；背景 ready，地面 `not_loaded`（`existing_quality_rejected`：RANSAC 通过、TLS/SVD 留出帧 27 分区 1 超门）→ 高度/低位/倒地提示 unavailable，confirmed 关闭。
- 显示侧主因：PC 经 USB 百兆网卡（100 Mbps）连板，原始点云 1.28 MB/帧 × 9.6 Hz ≈ 99 Mbps；Qt 接收 8.2 fps、跳号累积，500 ms TTL 匹配失败出现“无结果/识别输入失效”。板端主链均值 96 ms/帧（45 s 丢 7%）、结果源年龄中位 186 ms/max 370 ms，余量不足；板端 `rows==0` 仅 0.6%。
- 目标身份仍不稳定：45 s 内 3 个选中 ID；录屏 12 s 内 t0580→t0627。人体/跌倒语义 UNKNOWN。
- 待办：千兆链路或点云降频/仅订阅算法结果；主链耗时优化；空场重拟合地面；清理僵尸 ws 客户端。证据 `docs/evidence/2026-11-16_board_live_check/`。

## 2026-10-29 分支：3D 点云链 / 2D 距离图→3D 链

- 仓库两条算法线拆成两个长期分支（详见根目录 [BRANCHES.md](../BRANCHES.md)）：`algo-3d` 只保留 3D 点云算法链（`core/` 3D 模块 + `human_fall_node`/`single_target_node`），`algo-2d3d` 保留 2D 径向距离图→同源 3D 全链（`range_*`、`RangeEngine`/`RangeRuntime`、`range_service_node`、`pc_apps/range_fall`、Qt 控制台）；`master` 保留全部，两个分支从同一提交拉出，互不 merge。
- 依赖实况：`range_runtime` 依赖 `baseline/features/fall_state/lidar_candidates/human_prior/support_composition/candidate_history`，`human_prior` 又依赖 `range_features.bound_ground`，所以 `algo-2d3d` 是 `algo-3d` 的超集；`range_features`/`range_contract` 作为共享原语留在 `algo-3d`。
- 验证：`algo-3d` 上 Python 套件 733 tests OK（43.7 s）；分支拆分未改算法、阈值、配置或数据，`data/`、junction、驱动/网络未动。人体/跌倒语义仍 UNKNOWN，`confirmed` 关闭。

## 2026-10-29 板端演示规则启用与现场初始化

- 用户确认视野清空并授权建立背景及地面。停止已核验的旧识别进程（PID 64149，release 7530fd08），保留旧版本和共享 current；新识别服务 PID 65456，release 2c19d73989dfc4e2b5afa0e082da5bc71eac95b57697ee3218a1356991636bb4，独立运行目录 `runs/range_2c19d739_20261029/`。初次切换检测将旧僵尸 PID 当活进程，后续启动脚本 CRLF 导致重定向失败，均已定位修正，失败日志/脚本保留。
- 板端即时状态：背景 ready、地面 bound/current_patch_support，输入 receiving，订阅连接 1，处理 149 帧；实时状态已声明 `horizontal_low_posture_v1`，空场无目标时 demoFallCandidate unavailable、confirmed 关闭。当前平面 normal [-0.463888, -0.032116, 0.885311]、offset 1.366635 m，几何质量门通过但物理地面与人体/跌倒 GT UNKNOWN；没有做真人跌倒或可靠性验证。启动参数已自动进行空场背景和一次拟合，进程内背景不能跨进程恢复；本次手动启动并未证明设备重启后自动启动。
- 证据 `docs/evidence/2026-10-29_board_demo_deploy/health.json` 与安装包；未改驱动、网络、数据目录。既有现场资源保护与识别服务单独回滚适用。


## 2026-10-29 板端演示规则部署准备

- 用户授权将新方法放到板端。当前可连接 `192.168.31.58`，容器内实际识别 PID 64149、release `7530fd08938238d1003abb54576310007197db41754388315c57e1b81566ff90`，带空场前缀及现场地面拟合参数；该状态不同于历史记录，未停止或替换。
- 新包 release `2c19d73989dfc4e2b5afa0e082da5bc71eac95b57697ee3218a1356991636bb4`、tar SHA256 `bf6ce862243c356cc4ceb7009f218ee0b3ec6736c94ca6331955d3e4b5250562` 已放入板端独立 recognition_releases 目录，79 个 manifest 文件哈希一致；板端 Python 3.8.10/NumPy 1.17.4 和服务入口导入检查通过。尚未切换/启动新服务；已有识别现场内存背景无法跨进程直接保留，新服务需重新声明空场和地面拟合，正等待用户确认现场空场及授权初始化。未改驱动网络、未采集记录、未改 data/junction；板端真实识别效果 UNKNOWN。
- 本轮证据 `docs/evidence/2026-10-29_board_demo_deploy/`；本地新方法的离线回放及完整测试见 `docs/evidence/2026-10-29_demo_method/`。


## 2026-10-29 借鉴四会话演示规则接入实时链

- 读取「预处理跌倒演示会话」及其代码：演示规则要求同轨连续实测，地面相对高度中位数≤0.5 m、最大高度≤0.7 m、水平 5–95 分位跨度最大值≥0.5 m；连续 1.5/3.0 秒分两级。视频还将该规则与既有 suspected 合并；固定“人体”文字不代表身份跟踪已修复。演示规则是在这四段开发集调出的几何候选，不含下降门，主动躺下、部分坐卧或误选也可能触发；3 秒不是真实跌倒 confirmed。
- 将规则移到 `core/range_demo_alert.py`，演示和共享 `RangeEngine` 复用；实时按当前有效地面、同帧源行、同轨/代际/绑定及源时间计算，缺测、跳帧、换轨、上下文变化和 TTL 清理中断计时。新增 `local_range.demoFallCandidate`、能力标识和配置快照/SHA；旧 `groundAlert`、fall 状态和 confirmed 开关保持原契约。Qt 对新字段可选校验并展示“水平低位疑似 / 持续 ≥3 秒”，明确为几何候选，旧协议仍可用。
- 四段相同输入完整回放：后倒一级/二级 33/19 帧（首帧 83/97）、前倒 30/16（159/173）、慢倒默认及带锁均 43/29（120/134）、弯腰 0/0；实时原始精度与演示四舍五入规则逐帧等级 0 差异。它们是本轮同源开发集，不是独立测试或人体/跌倒 GT；采用全段非因果背景和离线未物理验证地面，不能推断现场结果。
- 386/780 服务替身完整回放：新提示一级分别 0/13 帧（780 为 693–705），二级均 0；与上一轮逐帧源行 SHA、目标数/ID/高度、动态状态、旧低位提示和原消息 SHA 全一致，预览与既有参考一致；本机回放服务循环 P95 分别为 93.75/109 ms，非配对负载测量，不能当板端性能。初次试图从旧 PROBE 复算时发现其未保存水平跨度，产生的全零 SCREEN 已明确标无效；随后改从运行时实测特征重放。780 506/507 帧碎片误选及主轨被附属组件冲突连带阻塞的根因已定位，未凭三帧就改变跟踪器；人体身份与重识别仍未解决。
- 验证：核心 `-W error` 911 OK（skip 1）、range_fall 74、demo 6、range_experiment 26；Python 3.8 语法检查、Qt/C# 本地构建通过。ROS 消息/伪 Foxglove → 两个真实 Qt 窗口的合成持续低位测试传递新候选并保持 confirmed 关闭；板端服务联动 1 项和旧协议 2 项通过。一次 Qt 测试发现未列出的姿态会显示 undefined，已补空字符串并重跑通过；初次失败日志保留。最终两次 Qt 截图一张点云未呈现、一张点云与提示均可见，不能仅凭 ACK 推断 GPU 稳定呈现。
- 机器证据 `docs/evidence/2026-10-29_demo_method/`：DEMO_COMPARISON、逐帧账本、服务前后对照、源/结果 SHA、Qt 报告截图与测试日志。变更前 HEAD 及跟踪+非忽略未跟踪文件 SHA 以两段非原子清单记录（61,333 项列出、61,269 文件摘要、0 读取错误；受保护数据及本轮证据目录排除），定向改前副本保留。未部署/采集/训练/下载模型，未修改数据与 junction；板端性能、现场人体身份、跌倒准确率/召回率及物理地面有效性均 UNKNOWN。


## 2026-10-29 关联歧义回退修复与逐帧对照

- 修正上一条“清除旧事件证据”的归因：后倒 33→0、慢倒带锁 43→0 是短暂关联歧义前的同轨下降/姿态证据被提前清除，属于开发集回退；四段当时 `observation_gap_timeout` 为 0。此前 qiandao 有 39 帧 `posture=unknown` 和 2 帧 `posture=transitioning` 从 recovering 变 unknown，后者是已知过渡态，不能称为姿态不明。
- 受阻旧轨不再屏蔽其他已跟踪的非歧义候选；竞争和单人锁规则仍生效。短歧义只打断持续时间、保留同轨动作史；超时、明确地面失效或切轨清史。长缺测检查不再依赖 posture，旧 ROS 节点传入当前有效帧的明确地面失效，普通无帧不伪称失效。歧义或已锁定不可观测帧缺时间戳时先中断计时，待有效时间判断是否超限。关联歧义下游标 `target_ambiguous`。
- 姿态、基线、特征、跌倒与低姿态默认配置纳入运行时配置快照/SHA 和漂移检查；漂移报 `settings_drift_requires_new_runtime`，历史清理按快照重建。历史回放旧配置兼容、工具合成夹具 binding/非退化 PCA 修复。confirmed 和单人锁默认仍关闭。
- `-W error`：核心 907 OK（skip 1）、capture 69、calibration 2、range_fall 74、工具 range_experiment 26 均 OK；Python 3.8 语法检查通过。386/780 全帧服务替身：原消息 SHA、预览一致；对上一轮 sealed，386 目标行/ID/高度 0 差异、状态 2 帧；780 目标行/ID/高度各 2 帧（506、508），状态 15 帧，低姿态 active 均 689–707 共 19 帧。508 恢复 g0_t0027 的 5844 点，但 506/507 仍选 98/84 点碎片。
- 四段逐帧：后倒疑似 0→33、慢倒带锁 0→43；慢倒默认仍 0，前倒和弯腰仍 0。默认慢倒/弯腰分别有 2/5 帧目标变化，身份切换、碎片选择和重识别仍待解决。Qt 板端联动本轮未跑；此前目录约束导致启动前失败的事实不变。无真人 GT，人体身份/真实跌倒/准确率召回率及地面物理有效性 UNKNOWN；没有部署、采集、训练或改数据/junction。
- 证据 `docs/evidence/2026-10-29_ambiguity_continuity/`：COMPARISON、逐帧账本、测试日志、源/输入 SHA。回放中修改源码曾触发 source changed 自检并保留失败日志，最终两段均在稳定源码下通过传输核验；历史参考算法本就不同，其全等断言按脚本记录差异。改前有定向副本、HEAD 和定向 SHA，但没有完成含所有未跟踪文件的改前全树 SHA，不能声称具有原子全树基线。


## 最新：2026-10-28 自动配平窗口修复与 2D 深度图保留

- 用户问“现在为什么都配平不了，以前纯 3D 算法可以”，并补充“2D 指深度图”。自动配平入口（`local_replay_worker --kind ground` → `ablate.py fit-ground`）对 `data/sessions` 12 段：修复前 4 段成功。根因是固定前 50 帧窗口（fit 0..48、留出 50/75/99）且种子只看第 0 帧；前段有人时留出帧整段被遮挡，48 帧会话还会越界并被“至少 100 帧”挡住。旧工作台用整段帧，所以旧“纯 3D”能出结果。
- 改：`fit-ground` 按 `head`→`spread`(≤50)→`wide`(≤120) 依次尝试，同一 ROI/三方法一致性/留出质量门不放宽；种子改为拟合点集子样本 RANSAC；`GROUND_FIT.json.attempts` 逐窗口记录原因；`Program.cs` 最低帧数 100→4；新增 5 项窗口回归。结果 **4/12→9/12**（386/780/082623/082717/083044/083120/083254/224823/221125）；082829/082906/083218 仍被一致性、留出或地面域质量门拒绝。
- **2D 深度图实测**（08:57 板端直连 run.json）：1054 个发布帧中带深度 309（29%），深度图间隔中位 **210 ms（约 4.8 Hz）**，>500 ms 82 次、>1 s 15 次；识别状态 44 次 stale + 44 次 history invalidated。板端 `previewExpired` 仅 70/89,503，说明预览基本都生成了，问题在带预览的状态没在展示前送达；Qt 在缺预览时又会清空深度图 → 闪空。
- 改（Qt，重建生效）：缺同帧预览时保留上一张深度图并记录来源帧/旋转版本（`depthStale`），切会话/身份变化/清目标时清空；`Main.qml` 用 `depthRotation` 旋转旧图，`depthStale` 时隐藏骨架叠层并黄字标“深度图来自帧 N · 当前帧缺同帧距离图”，不再闪空。继续加了**同帧晚到预览只刷新深度图**：帧已展示、预览在 500 ms 内才到时，服务发 `type=depth`（同 submission），Qt 只换深度图、不碰目标/3D/骨架；并修 `LiveSource` 缺 `preview` 键时抛 `The given key was not present` 导致状态流断开的缺陷。改（板端代码，**未部署**）：`RangeService.updated` 事件 + 节点 `updated.wait(.05)` 立即发布预览状态；本地 386 覆盖 99.1%→100%，需新 release 才对现场生效。
- 验证：`pc_apps/range_fall` 74 项 OK、窗口回归 5 项 OK；核心 848 项 OK（skip 1）；`test_service_ttl` **11 项 OK（含新增 depth-late：无预览结果先展示、同帧预览晚到，断言 depthUpdate 且不断流）**、`test_ui_tour` 1 项 OK、`test_board_service` 1 项 OK（并发时曾 flaky，单独复跑通过）。`test_local_bridge` 最终复跑 5 项 1 失败（RAM site fit 的 heightMedianM 为空；该失败在本轮改动前的首轮全集中已出现，疑与并发树/该 mock 路径有关，未修）；完整 Qt 全集在并发负载下仍有既有 flaky，未重跑全绿。
- 边界：自动配平仍是离线几何候选（`physical_verified=false`）；保留旧深度图只是显示层，帧号明示且不叠骨架，不代表当前帧识别有效；未连板端/部署/采集，未改 `data/` 或 junction。证据 `docs/evidence/2026-10-28_ground_fit_window/`、`docs/evidence/2026-10-28_depth_preview_delivery/`。

## 最新：2026-10-27 剩余软件缺口修复与有界诊断（Sol/Terra）

- 新证据 `docs/evidence/2026-10-27_service_diagnostics/`。GPT-6.1 Sol只读分析服务/并发/连续性，Terra只读分析Qt并核对截图；主会话唯一写入。修改前保留含未跟踪源码的SHA/副本、全树元数据和非原子源码清单，已有Qt界面改动保留。
- 已复现并修复：ROS回调统计与入槽分离导致较旧回调逆序覆盖新帧、随后被误判源回退；拟合完成后的poll/子进程回收/保存/文件校验仍阻塞识别；Qt等ACK时跳过TTL/身份清理。回调时钟/计数/入槽现同锁；拟合整个完成路径在单一后台线程，仅识别线程执行已验证地面的内存安装；ACK占用共享槽时仍转发状态清理，不消费帧槽。修前并发1项、慢拟合2项及缺ACK2项失败保留。
- Qt在收到无source心跳时也立即校验协议、版本、instance和必需能力；原始流仍在但状态流沉默时明确显示 `recognition state stream stale: UNKNOWN`，不再只显示connected。状态流沉默只能说明消息未到，不能单凭客户端区分发布端与网络；服务本地health另有输入/识别/发布年龄与停滞原因。该路径修前失败亦保留。
- `--diagnostics`默认关闭，增加前32组件的保留/点数/成员行SHA/8行样例/几何摘要、选择前后/原因、历史重置/缺口；原关联诊断也加32轨/每轨8边等上限和总数。覆盖header账本保留128条并计overflow；不存XYZ、不另选目标、不调整阈值或采用gap_v2。历史103帧竞争仍缺完整成员及关联序列，最早错误阶段UNKNOWN；15个未处理seq已由417/432账本重建，逐次覆盖的阶段根因及现场是否减少UNKNOWN。
- 核心838项（1 ROS环境跳过）、PC Range68项通过；诊断开启的386/780完整1166帧与完成结果源行/ID/高度/动态/v1/PNG零差异，780仍f689–707。最终原生16项回归通过，含ACK实测高度清空、状态流沉默、双窗口和持续低位专项，详见本轮CHECKS_FINAL/TTL_NATIVE_SUMMARY_DELIVERY/NATIVE_INDEX；所有ROS/Foxglove均为消息替身，Qt为真实窗口。压力输入覆盖后不跨缺测计算下降或累计低位，长缺口要求重绑。PC耗时不是板端性能。
- 新识别包 `range_service_diagnostics.tar`，release `01bdd510aa64cbe84463b63195b0a286961e850c4779e4ebb2b9708ab406a96b`，tar SHA `05539bd8b5ad6490515a4b4dd609bf3ce1f0f0f68ef2e5a0883ed322070cfa81`；76 payload逐字节、Python3.8语法、隔离导入通过，依赖仍stdlib/NumPy/ROS。识别专用最小迁移/旧识别回滚清单和配置SHA重新绑定，保留旧release，不切共享current、不联动capture/页面/驱动，未activate或启停。
- 本轮没有设备访问。旧release `20261023T034639Z_60ce5d46` 和single_target_node运行信息仅引用前轮只读快照，当前板端版本/有效输入/性能UNKNOWN。仍需获授权的识别迁移、当前空场/现场地面初始化和限时真实链路；竞争成员/人体身份/物理地面/跌倒GT仍有证据缺口，不能说只剩启停。confirmed关闭，准确率/召回率UNKNOWN。不可中断磁盘IO可能超过后台线程join期限，但stop禁止再安装结果。

## 最新：2026-10-27 Sol + Terra 协作修复服务时效、拟合隔离与重复启动

- 按用户明确要求由6.1 Sol与6.1 Terra并行分析/独立计算/只读界面核验，当前会话agent唯一写入。Sol复现服务源龄940ms仍valid、推理中途失效后旧低位证据复活；Terra定位Qt仍用2s匹配/缓存、忽略服务500ms TTL及身份变化不立即清空。新证据 `docs/evidence/2026-10-27_board_service_joint/`，TTL_BEFORE保留两个真实回归失败。
- 服务现在绑定每条结果自己的单调接收时间，持续新回调不能续旧结果寿命；心跳失效递增revision，跨失效边界的在途推理被丢弃并清时间历史，不能短暂恢复旧报警。新增resultSourceAgeMs、失效revision及丢弃计数。Qt按service.ttlMs≤500和对应原始云本地接收时间匹配、显示与清空，重复心跳不续命，已展示帧不接晚到辅助；session/epoch/selection变化立即请求清旧身份。旧协议维持既有2s契约并明确缺新版能力。
- 地面拟合改为独立可终止spawn进程，默认60s截止；大样本发送与完整报告接收均放独立IO线程，主识别仅非阻塞取完整结果，半截消息不能卡住主链/绕过截止。停机terminate/join/kill有界回收，拟合创建与停机共享槽同步；拟合子进程、保存、加载失败只使地面不可用，保留原因并继续识别。Qt显示地面初始化具体失败原因。目标/高度/报警算法、阈值与gap_v2默认未改。
- 新服务使用进程生命周期OS锁、ROS注册前规范发布者检查和匿名节点，重复启动不能先靠ROS同名替换关闭旧节点。锁自动随句柄释放，不删除旧PID清单；没有部署、启停或重新检查板端。最近一次实际板端信息仍来自上一轮旧release60ce5d46只读证据，不能把本轮本地通过当板端版本改变。
- 核心834项完成（1 ROS环境跳过）；最终ROS386/780完整1166帧源行/ID/高度/动态状态/低位触发/PNG零差异。原生12项全部通过，追加截图专项4项通过。新独立源测试先用780回放进入已触发低位，再以冻结XYZ/递增合成header持续输入，两个真实Qt窗口打开/关闭期间triggerFrame始终689、背景不换；无客户端区间继续处理。它是明确的离线软件时序替身，不是危险跌倒动作或新现场数据。
- 新识别包 `docs/evidence/2026-10-27_board_service_joint/range_service_joint.tar`，release `54c3856352434373a4eea1803ac5e1446bd52cba21d99c1134bcde9dff4f6a1b`，tar SHA `019fbeb8eb7be5bfb085c40a920306afbd26c19572782125314c7db1bf319786`。76payload文件逐字节匹配、Python3.8语法及隔离入口通过；包依赖仍为板端stdlib+NumPy+ROS，目标Python3.8.10/NumPy1.17.4执行与性能尚未实测。识别专用替换/旧识别回滚计划随新包重新绑定，不联动capture/页面。
- 56869文件非原子全树基线、246份定向修改前副本、源码/输入/配置/二进制SHA、初始失败和最终图像均封存。前轮旧地面测试缺历史会话的失败没有被修补或改成通过。仍缺合法设备迁移/当前背景与现场地面初始化、限时实际ROS/Foxglove/Qt同源与性能验证，以及103帧现场竞争/成员身份根因和人体/物理GT；confirmed关闭，准确率/召回率UNKNOWN。不以协作安排扩大设备授权。


## 最新：2026-10-27 共享Range核心已接入常驻ROS入口；板端仍为旧release，未部署

- 本轮只读核实板端current为 `20261023T034639Z_60ce5d46`（release_id `60ce5d467478863c`），PID57934运行旧 `single_target_node.py`，入口SHA `a86493f75e8db6e8a08c9dc223b76926d2aaf3340458ce30c8fcfcee9f940ea1`。规范状态只有该旧发布者；两次XMLRPC连接快照均只有rosout输出，没有点云/IMU/device输入连接；旧release缺subscription_health.py。驱动发布者注册≠驱动当前有新帧≠算法收到数据≠算法产生新结果≠Qt接收；后三项本轮现场新鲜度UNKNOWN，未进行新真实订阅。getBusStats因ROS XMLRPC整型溢出失败，保留失败与改用getBusInfo的记录。板端环境确认为Python3.8.10/NumPy1.17.4。
- 产品入口改为 `src/human_fall_detection/scripts/range_service_node.py` / `launch/range_service.launch`，共享 `core/range_engine.py`、RangeRuntime、ScanGrid、特征/动态状态机/低位观察器；PC LiveEngine只保留可选部位与RAM交接封装。地面选择、质量、估计器迁入 `core/ground_fit/`，旧PC模块为兼容导入；共享现场绑定/监视在range_site_ground.py。ROS回调仅放有界最新槽，单worker每帧只解码一次；预览与区域骨架单独有界槽，地面拟合spawn进程一次25+3帧，不阻塞主链；部位分支明确未声明为板端能力。
- 默认不声明空场、不加载旧PC背景/地面，直接显示具体不可用原因。显式 `--declare-empty-prefix` 才能建立当前服务连续50帧RAM背景；现场拟合另需site-id与新的派生证据目录。Qt连接、关闭或重开不能初始化/重启算法。源回退、长断流、坏输入或标定变化要求重绑；缺地面/监视失配清高度相关历史。接口继续用现有Foxglove与 `/single_target_live/state`，新增service版本/能力/release/有效配置SHA、背景状态、诊断与健康；保留local_range/1，指纹来自完整收到的ROS消息序列化（含header/fields/stride/padding），不是推理行SHA。
- Qt可消费新版服务的当前目标/高度和稍后同源预览；无预览不挡主结果，晚到预览不能越帧/代际回写。显示服务版本、地面原因、动态证据及旧协议缺能力，拒绝无效地面带高度。产品模式已标记range_service_automatic，界面显示“板端共享几何跟踪”。本地ROS替身→Foxglove替身→真实Qt两次窗口共70帧（客户端前已处理10帧），同实例/背景，连续源下客户端只读操作不重置已触发低位提示/特征历史的专项也通过；缺地面与有效离线地面分别通过，末尾target/result/depth全清。8项原生相关回归通过；最终模式修复后另有双窗口专项通过及6.1 Terra只读截图核验。当前板端旧服务不能因此宣称已提供新版能力。
- 修复短缺测立即丢选中偏好、把None当换人清特征历史的问题：原轨未关联歧义且距实测≤0.3s才保留偏好/绑定；缺测仍不发布目标行/旧框、不累计时间，恢复后的下降与低位计时另起连续段。真正换轨、竞争、超时/失配继续清历史。v1阈值不变，gap_v2仍仅命名对照。新回归证明短空洞保留已有绑定历史但不能制造下降/疑似。103帧现场竞争无原始点/组件账本，成员粘连/碎裂及真正身份成因仍未闭环；不声称它们已修复。
- 最终核心827项通过（1 ROS环境跳过）；range相关64、工具26通过；原地面30项仍29通过、1缺历史cap_20261004_202456/meta.json失败，未改数据。最终386/780 ROS服务完整同输入逐帧目标行/ID/高度/动态状态/v1触发/PNG均0差异，780仍f689–707低位提示；PC含部位完整回放亦单独封存。实测背景/地面切换、坏输入、短缺测、长断流、epoch、重复发布者、订阅沉默、重启及旧协议均由本地回归覆盖，不能当作板端已运行。
- 性能改动为去掉ROS端重复wire解析、只生成所需预览数组、把PNG/区域骨架移出主链，新增各段/队列/覆盖统计。80帧交替配对PC封装对照输出0差异：原同步封装P95 21.26ms，新主链13.44ms，含辅助总P95 21.17ms；只是PC调度对照，总CPU耗时未证明降低，不能宣称现场15帧覆盖已消除。板端新服务性能、实际Foxglove同源SHA与GPU呈现延迟仍UNKNOWN。
- 最终识别专用不可变包 `docs/evidence/2026-10-27_board_range_service/range_service_product.tar`，release `641d458580651ed41c433244c51eb799de2fa21119fa626a78caf08059278b92`，tar SHA `50d1fe955ba39ecc5ecad58e766b9b6677c85650a169732c86cf182fae39b6fb`。75个payload文件逐字节比对、Python3.8语法、独立解包入口与确定性检查通过；首次隔离检查发现sensor_health依赖遗漏，修正并留永久回归/失败证据。已准备仅识别PID替换、独立release目录及旧识别源码/新run配置回滚，不调用会联动capture/页面的总控制器；没有部署/activate/启停任何板端服务。
- 使用与限制见 [BOARD_RANGE_SERVICE.md](BOARD_RANGE_SERVICE.md)。机器证据根 `docs/evidence/2026-10-27_board_range_service/`：SUMMARY、SOURCE_FINAL、CHECKS_FINAL、BUNDLE_PRODUCT_CHECK、RECOGNITION_ONLY_PRODUCT_PLAN、native_product。55747文件非原子基线包含未跟踪非忽略文件，277份定向改前源码副本保留；不把预存脏树diff当本轮修改；另检测到本会话未编辑的Program.cs/main.cpp及Main.qml其它段同期变化，原样保留并单列UI_CONCURRENT_CHANGES，实际构建/测试源已封存，不归入本轮识别算法修改。下一步设备范围包括独立暂存/目标运行环境检查、仅识别服务迁移、合法当前背景/现场地面初始化和限时真实链路/板端性能测量；另有现场竞争与人体/物理效果缺口，不能说仅剩一次启停。confirmed关闭，低位提示不是确认跌倒，准确率/召回率UNKNOWN。无Git写、驱动网络、data/junction修改、采集、训练、模型或HR-09动作。


## 最新：2026-10-27 界面 P1：会话列表单行+过滤 / 坐标轴+色带图例 / 就近错误 / 配平视图

- 会话列表改为单行（名称·次要编号·分析状态点，行高 30 px、正文 12 px、省略 + tooltip/`Accessible.name` 全编号），新增按名称或编号过滤（真实按键输入、清除、匹配数、无匹配提示）；过滤只改列表显示，已加载会话/播放位置/数据不变，过滤后点行会真的切换会话并出帧（首次帧 1–3 s 是服务重建视频 worker 的既有开销）。删掉自定义 contentItem 下无用的 `Button.text`。
- 3D 视图：右下角坐标轴指示器（X/Y/Z + m，方向来自相机 `mapToViewport` 实测投影，传感器系 `(x,y,z)→(x,z,-y)`；箭头长度按投影长度缩放，Y/Z 这类共线方向不再叠在一起；只在相机/配平/视口尺寸变化时刷新）；工具行新增当前色带图例，范围直接读 `CloudGeometry.colorRange`（着色实际用的 lo/hi）：深度固定 0.10–8.00 m（文案由 lo/hi 拼出）、高度逐帧 Z、反射逐帧强度（无单位、非置信度）；**只有反射依赖强度**，缺强度只回退反射，深度/高度照常着色；「聚焦目标 / 框选目标」移入工具行不再压点云。
- **配平视图**（回答“又不配平”）：`--ground docs/evidence/2026-10-23_range_p0_w2/BOUND_GROUND.json` 后工具行「配平视图」可用，只把显示旋转到「地面法向 = 世界竖直」，点云/高度/判定不改；未配平时底部明确写“原始传感器坐标 / m（未配平）”。默认关闭，未绑定地面时禁用。386 会话实测：未配平残差 25.4°（安装倾角）→ 配平后 <0.01°。
- 就近错误提示：每条要回包的命令带 `seq`，服务端在终止回包里回声，界面按 `seq` 结算（不再用“最后一条命令”猜通道，A 通道的失败不会显示在 B 的控件下）；失败原因显示在发起动作的控件下方并可单独清除，状态条复用红点 + 一行；正常/可恢复/持续失败（**过去 30 s 内 ≥3 次**，滑动窗口）三态；无主/重复回包只计 `staleReplies`，30 s 未回包计 `expiredCommands`；USB 页每秒轮询带 `poll:true` 且不发 `seq`，既不结算用户动作也不会把录制服务失败记到别的通道。
- 回归：`--tour-report` **112 项全 PASS**（过滤真实按键/清除/无匹配/过滤后选择、图例范围与实际帧范围逐值对照、无强度时高度/深度仍着色、yaw=0/90 坐标轴方向与 Y/Z 标签分离、指示器刷新计数、配平前后残差）；`test_alert.py` **20 项 PASS**（本机 mock 录制服务 503 → 真实按钮 → 就近提示/红点/清除/持续失败；`seq` 归因的跨通道/重复/超时/滑动窗口）；`console_v2/app` 全集 **39 项 OK（skip 6）**，整轮 `commandError` 为空、`staleReplies=expiredCommands=0`；`test_camera.py` 用现有会话 2/2。Python 三套 825(skip 1)/69/2 OK（上一轮记录，P1 及其修复未改 Python 包代码）。
- P1 审查发现的问题已修复（见 [evidence/2026-10-27_ui_p1_review/](evidence/2026-10-27_ui_p1_review/)）：切会话不再给旧会话发 `gtLoad`（`pendingOpenSid` 守卫）；归因改 `seq` 精确匹配；持续失败改滑动窗口；缺强度不再牵连深度/高度；深度图例读常量；坐标轴按投影长度画并在 resize 后刷新；ack 超时 10 s→30 s 且写 `ackTimeout`/`failed` 再失败退出。
- 边界：只做本机离线与 loopback，没有连板端/采集/部署；配平只是显示旋转，不代表点云或高度判定已配平；ack 是“槽已被读走”的唯一证据，30 s 超时仍是硬失败（原因可诊断）；人体/跌倒/姿态有效性 UNKNOWN。证据 [evidence/2026-10-27_ui_p1/](evidence/2026-10-27_ui_p1/)、[evidence/2026-10-27_ui_p1_review/](evidence/2026-10-27_ui_p1_review/)。
- 过程记录（如实）：编辑 `main.cpp` 时一次 PowerShell 5.1 的 `Get-Content/Set-Content` 往返把文件按 GBK 写回，89 处行尾中文/标点被替换成 `?` 并吃掉换行；按行修复后重新编译，`_damage.txt` / `_repair_main.py` 保留在证据目录。另有自检代码里“零参数捕获 lambda 在 -O2 下取到未初始化捕获值（0xbaadf00d）”导致的自检崩溃，改为无捕获自由函数后消失。

## 历史计划：板端常驻识别服务 → 现有接口 → Qt直连

- 计划已保存至 [BOARD_SERVICE_NEXT_PLAN.md](BOARD_SERVICE_NEXT_PLAN.md)。先只读核实板端实际release、入口和发布者，再将同一RangeRuntime/地面/报警核心接入ROS服务，对齐现有Foxglove状态契约；Qt仅连接、校验和显示，不负责算法进程管理。
- 软件接入与候选连续性、队列尾部修复连续推进；386/780及Qt消息替身回归后准备最小识别服务发布包和回滚。板端部署/启停与新真实窗口尚未执行，本轮制定计划不改变此前操作边界。
- 本轮仅只读源码核对与计划/状态文档更新，没有修改运行时代码、改变当前服务或新增效果结论；没有重跑与文档无关的算法测试。代码/测试依据仍为下方最近一轮机器证据。

## 最新：2026-10-27 现场地面已实际拟合并加载；45秒高度链完成，真实跌倒仍UNKNOWN

- 唯一一轮真实只读窗口已到45秒停止：源432帧（17999721–18000152）、算法417、最新槽覆盖15、客户端覆盖0、错误0；Qt发布/ACK 431帧（17999721–18000151），414帧带同源距离图、309帧带当前高度，SHA差异0、GPU错误0，仅已知布局告警。不是满帧算法覆盖；最后1个源帧未进入Qt发布。部位409、待处理覆盖6、错误0。初次启动因C#报告私有目录校验失败，Qt未连接，wait-client未释放、上游0帧；修复路径后才开始上述唯一真实窗口，没有续跑。
- 现场地面使用当前连续28帧（25拟合选区、3独立留出，seq17999721–17999748），复用floor_roi v3/v2/v1与原TLS/SVD/RANSAC质量门，原始点只在RAM。法向(-0.4382335451,0.0021274862,0.8988586284)、offset=1.3063137140 m，RAW/innolidar，height=raw·normal+offset；选区12002点、11949内点（99.5584%），绝对残差中位9.594 mm/P95 33.504 mm/max64.082 mm，RMS16.193 mm。连通片2.5 m²，切向跨度1.215/1.880 m；逐帧最大角差0.1921°、偏移差3.143 mm，三方法、四区与留出均通过。最大残差不单独作为通过门，沿用RMS/P95/内点率门；物理地面身份、安装外参和实际正方向真值仍UNKNOWN。
- runtime实际在处理完seq17999800后加载同次SITE_GROUND/provenance SHA，之后337个处理帧均通过当前选区质量门，310帧有当前同源实测高度（0.797–1.710 m）。现场低位提示0、动态疑似0、confirmed关闭；离线780低位段不是跌倒GT。现场103帧候选竞争、4帧无稳定实测，两个选中ID有1次切换；不能据框和高度认定稳定同人或人体有效。
- 修复现场地面契约缺少质量/源/法向符号校验；新增冻结完整高度选区的当前支撑监视，至少3个独立区通过才允许高度；失配/遮挡/漂移暂停并清历史，不学人物背景、不回填已发布前缀。断流、过期、源回退、换标定/地面统一清时间证据。另修复失效心跳固定epoch=0、换地面后可能被Qt丢弃的问题，原生回归验证当前代际心跳能在原始云TTL前清目标。
- 持续低位v1仍是0.7 m/1.5 s提示，不是跌倒；旧动态疑似还要求0.35 m下降、0.35 m/s及躺倒几何。只保留ground_alert_gap_v2作对照：同ID唯一预测轨迹≤0.3 s空洞暂停、空洞不报警不累计；换ID/竞争/无地面清空，不跨ID接历史。修复候选误把其它组件歧义用于清已选目标证据。386/780最终完整回放目标行、ID、高度、动态状态、PNG、部位、v1提示逐帧0差异，v2也保持780 f689–707；真实准确率/召回率UNKNOWN。
- 现场算法处理P50/P95/max=63/125/172 ms，本机接收→结果P95/max=188/250 ms，本机队列P95/max=93/109 ms；Qt拷贝ACK P95=13.15 ms，另有350 ms预览等待，均不等于实际显示延迟（后者UNKNOWN）。现场后消除地面监视重复decode，80帧离线交替配对输出0差异，P95 50.63→43.44 ms；没有第二轮现场性能结论。实际2D截图恰落在被算法覆盖的seq17999954，正确显示无深度/无高度；414帧深度ACK和MOCK正向渲染另存，不能把该空图说成成功截图。真实断连clearTarget有日志，结束截图因Qt长粗定时器合并而漏拍；已改精确定时器，49秒MOCK末尾目标/结果/深度全部清空通过，未补真实截图。
- 最终验证：核心814 OK（1 ROS环境跳过），engine/地面13 OK；原生5项（含49秒MOCK）+当前epoch专项1项OK；原地面/配平30项中29通过、1项缺旧cap_20261004_202456/meta.json失败，数据目录未补写。初次核心的零偏移合成兼容回退、mock拟合连接超时及测试fixture错误均保留日志并修正；最终源码与真实运行源码分开封存。证据 `docs/evidence/2026-10-27_live_ground/`：ACTUAL_SUMMARY、CHECKS_FINAL、SOURCE_FINAL、OFFLINE_FINAL、SINGLE_DECODE_BENCH、实际3D/2D与MOCK结束图。branch/HEAD未变，55344文件非原子清单包含未跟踪文件，定向源码改前副本另存；无原始云落盘、板端动作、Git写或data/junction变更。
- 下一优先级：定位同源候选竞争和目标成员/切换条件，避免低姿态过程被真正换目标或ID抖动打断；继续减少>104 ms处理尾部及端到端丢帧，补实际GPU显示时间观测。现场真实跌倒正例、姿态语义、可见性和基线资格尚缺，不能将持续低位升级confirmed。入口及约束见 `LOCAL_RANGE_LIVE.md`。

## 最新：2026-10-27 P0 审查修复与证据口径收尾

- live 禁用空格/左右/Home/End，公共 send 同时拦截回放命令；主窗/视频窗播放入口统一。QTest 真实按键覆盖播放暂停、逐帧、首末帧、Esc、改名输入隔离，tour 49/49；标注画布 49,115 点且同帧，整轮 frameCopies=12 / annotationCopies=1，隐藏加载/播放不再漏计 setFrame。
- 同帧对照改用 cap_20261018_110029 帧 3、1360×749，两图 49,113 点及 raw/XYZ/强度 SHA 相同；原 P0 目录只读。当前页对比度 4.17→7.37:1；fontTitle/palette.highlight 用上既有角色，文档按实际 7 个命名颜色记载。仅 tour 失败走正常 quit，其他自检未统一。
- 全套 36 项：30 通过、6 跳过，287.958s，显式 FALL_SESSION 指向现有 386 帧会话。期间并发修改 LiveSource/live_engine/local bridge（3→4 项），保留并用最新独立服务构建重跑相关 8 项全过（82.822s）；各轮 SHA 分开保存，不将旧 34 项日志当当前状态。先前 camera 默认会话缺失与一次热重载时限失败原样保留，隔离 camera 及后续全套均通过。
- 证据 [evidence/2026-10-27_ui_p0_review_fix/](evidence/2026-10-27_ui_p0_review_fix/)（SUMMARY、tour_final、same_frame/match、全套/定向日志和 SHA）。封存时另一个会话又改独立现场 CLI live_site_check.py；它无本轮测试导入、未执行，不纳入本轮通过结论。其余 96 份源码未漂移；不作“整个移动中的树全绿”承诺。
- 150ms 切页轮询保留，P1 尚未开始。本轮仅离线/loopback，无实际设备连接、Git 写、data/junction 变更或部署/采集/训练；人体/物理有效性 UNKNOWN。

## 最新：2026-10-27 代操作真实45秒已运行；修复Qt目标框渲染和地址显示

- 用户再次要求代操作，正常前台 `start_local_range.cmd` 成功复用已声明的50帧RAM背景，只读接流45秒后停止。431/431帧处理，源seq17979285–17979715连续；主链/客户端覆盖0、错误0。397帧输出几何目标，31帧候选竞争、3帧无稳定实测，两个ID间切换3次；几何获取已工作，稳定同人锁定/人体语义仍UNKNOWN。
- 本机算法耗时P50 47ms、P95 78.5ms；本机接收至算法结果P95 86ms、最大172ms，不含传感器传输/Qt显示，不能当端到端延迟。部位进程处理423、待处理替换6、错误0。
- Qt构建占用大部分45秒窗口，仅最后22帧进入Qt并获ACK，深度/目标SHA不匹配0，接收约9.67fps、源跳号0；因此不是完整45秒界面验证。真实3D出现43次input layout错误和43次pipeline错误。根因是BoxGeometry同一提交两次声明Position；删重复声明，覆盖自动框和手动框。启动 `--live-url` 现在同步地址框，避免连接本机时仍显示旧板端地址；smoke验证该字段实际值。
- 缺地面loopback用例改为真正显示3D并拒绝GPU错误：修前112条渲染错误、用例失败，修后3项local桥/坏SHA/无地面 + 1项UI巡检全部通过，仅保留已知布局自恢复告警。截图MOCK_OFFLINE_3D_AFTER明确来自既有会话经loopback，不是现场。共享runtime复制先因文件锁失败，隔离构建通过，未结束他人进程；以后先完成构建再启动短时接流。
- 未追加真实45秒测试，现场地面仍未绑定，低位报警unavailable/confirmed关闭；未保存原始云/背景，不改板端，无Git写和data/junction变更。历史两次工具拒绝保留，已被本轮成功运行事实更新。证据 [evidence/2026-10-27_live_operate_user/](evidence/2026-10-27_live_operate_user/)（ACTUAL_SUMMARY/CHECKS_AFTER/SOURCE_SHA256、前后回归日志、原始桥报告）。

## 最新：2026-10-27 本机实时2D→3D链接线完成；真实45秒推理被工具拦截

- 新增PC `live_engine.py/live_bridge.py`，只订阅板端原始点云，在本机复用唯一ScanGrid/RangeRuntime/GroundAlertObserver；不依赖旧识别state，不发ROS或设备控制。loopback Foxglove仅接订阅（拒绝发布和浏览器Origin），主链/部位各一个最新任务槽；部位独立进程隔离GIL。Qt按完整源header+原消息SHA、目标源行、骨架支撑、PNG SHA/尺寸验证并显示实时距离图/目标/骨架/部位点数。跨帧、过期、坏SHA拒绝；实时标题不再沿用旧回放sid/帧总数。
- 用户明确回复空场后，实际连续接收接下来50帧，40788背景像素观测充分；原始点/背景只留本机RAM，落盘仅header/sha/参数清单。内存服务URL在EMPTY_BACKGROUND_SERVICE.json，采满即关闭上游订阅；没有继续学习人物。交接校验清单/标定/数组/来源epoch，重连或时钟回退要求重绑；默认无背景仅显示距离图，不假定空场。支持显式--declare-empty-prefix，但仅用于确实空场。入口console_v2/start_local_range.cmd。
- 现场地面未绑定：允许几何目标跟踪，低位判断明确unavailable。拒绝直接套离线会话地面；新增live_site_ground/1需现场site/frame/grid/provenance SHA一致，物理有效性仍UNKNOWN。新依赖只用PC已有websockets/NumPy，不进板端。
- 完整1166帧既有会话重封驱动26字节ROS1消息→新实时engine，最终源SHA封存重跑：目标源行/ID/高度、PNG、部位源行及因果提示0差异，780活跃提示仍f689–707。不是现场/人体GT验证。
- 本机假上游→真实新算法→本机bridge→C#/Qt端到端：初两轮线程版处理19/30，未下调检查；进程隔离后30/30、主链/客户端覆盖0，30帧深度同源匹配、28帧实测目标，25帧部位赶上期限（4个待处理部位被替换）。缺部位不挡主链、不跨帧套旧部位。坏wire SHA拒绝、无地面时高度UNKNOWN/提示不可用、默认Qt回放与功能巡检均过；截图明确标MOCK，不把LIVE标签当真实现场。
- 用户随后又明确授权本机只读45秒真实流推理。该启动两次均被自动审批拒绝；第二次已含明确授权，理由仍只有blocked by policy，无详细原因。没有换工具/启动方式绕过，没有真实45秒推理、锁定、报警或性能结论，板端未动。已在POLICY_BLOCKS.json和LOCAL_RANGE_LIVE.md记录；内存背景服务保留供用户使用，其他测试进程正常结束。
- 核心814 OK（1实际ROS本地跳过）、range61、engine6；原生14回归及最终4项local桥/坏SHA/无地面/UI tour通过，Python-B -W error；Qt/C#构建通过，Python3.8仅语法核对，运行桥明确PC Python3.12/websockets15。原core及两份上一轮analysis的54份定向SHA保持；基线55172文件为跟踪+非忽略未跟踪的非原子扫描，新PC文件在扫描期间新增而未改既有文件，源码最终SHA另存。
- 证据 [evidence/2026-10-27_live_local/](evidence/2026-10-27_live_local/)，用法与尚未执行的用户终端复现命令见 [LOCAL_RANGE_LIVE.md](LOCAL_RANGE_LIVE.md)。没有Git写、data/junction删移改写、板端部署/启停、采集落盘、驱动网络或模型训练/下载/HR-09。人体/身份/部位/真实跌倒准确性UNKNOWN，confirmed关闭。

## 最新：2026-10-27 界面 P0：状态条 / 字号与颜色角色 / 快捷键 / 惰性拷贝

- 顶部 68→52 px，右侧常驻状态条：模式 / 会话 / 帧 n/总数 / 目标状态 / 低位提示 / 未注册分析 / 当前页；目标状态颜色只表达“是否偏离正常”。结果卡大号状态在无结果时显示「无结果」并用次要灰；目标/高度两栏仍是 UNKNOWN（P1 清理）。
- 字号固定 4 级（12/14/18/22），颜色固定 5 个角色（info/warning/alarm/selection + muted/dim）；状态条与结果卡先迁移，旧字面量逐步替换。
- 回放快捷键：空格播放/暂停、←/→ 逐帧、Home/End 首末帧、Esc 取消框选/选中；滑块右侧常显帧号。
- 标注画布只在标注页可见时 `setFrame`，隐藏时不再每帧整帧拷贝（本轮发布 6 帧、`annotationCopies=1`）。
- 回归：`--tour-report` 扩到 25 项全 PASS；全套 34 项 OK（skip 6）；标注台 21 项 PASS（画布 1057×551，米数随画布变）。证据 [evidence/2026-10-27_ui_p0/](evidence/2026-10-27_ui_p0/)，方案见 [UI_OPTIMIZATION_AUDIT_2026-10-27.md](UI_OPTIMIZATION_AUDIT_2026-10-27.md)。

## 最新：2026-10-27 Qt 默认会话回放 + 功能页自选巡检

- 启动默认：第 0 页「会话回放」、replay、会话已载入且**暂停在首帧**、侧栏/结果卡展开；实时锁定/联合录制/标注台由用户在「☰ 功能」抽屉里自己选，启动不替用户切页。不带视频的会话启动只有主窗口；带视频时会话同步窗仍自动打开（2026-10-26 既有行为）。
- 新增 `--tour-report` 启动巡检（20 项）：默认落地 + 依次点开 1→2→3 再回 0 + 播放-暂停-逐帧，写 `tour.png`/JSON；`test_ui_tour.py` 同时要求 `nativeStderr` 为空（只放行已知的 Qt 布局自恢复告警）。
- 清掉启动路径两类 Qt 告警：7 个 `QQuick3DGeometry` 构造补 stride（`invalid stride` ×7）、视频子窗 `flags` 改读可 NOTIFY 的 `headlessChecks`（`non-NOTIFYable` ×1）；`nativeStderr` 日志加 `atMs`。标注台重跑 stderr 0 条。
- 已知未修：快速连续切页时 Qt 布局引擎自报一次 `Layout polish loop detected`（两次迭代后自恢复，2026-10-26 的多轮运行已有同一行）。
- 回归：全套 32 项 OK（skip 6，163.7 s）、`test_ui_tour.py` 1/1、标注台 21 项 PASS。证据 [evidence/2026-10-27_qt_default_tour/](evidence/2026-10-27_qt_default_tour/)。

## 最新：2026-10-26 标注台审查修复（跨会话串标注 / 保存竞态 / 跨帧选中 / store 校验）

- 按审查结论修了 8 条：① 换会话清 GT、丢弃迟到回包，`gtLoadedSessionId` 不匹配不许保存；② 保存中用 `gtSaving` 锁按钮，回包只认在飞那次并比对快照决定是否清脏；③ `selectedBox` 只从当前帧 `frameBoxes` 取，翻帧清选中；④ z 控件标签改 `/ cm`；⑤ `AnnotationView` 交互写侧补锁，注释与实现一致；⑥ `GtStore` 补 `suggestion.duplicate-id` / `suggestion.empty`；⑦ 会话编号拒绝 `..`，`Load` 与 `Save` 共用根目录检查；⑧ `Root` 去尾分隔符，`--gt-root …\` 不再保存必失败。
- 新增 `--self-check-gt`（不启动 Qt）15 项 store 级回归；自检新增外会话回包丢弃、未载入不许保存、翻帧清选中、重载恢复版本、字段拒绝不改版本等检查。`test_annotation.py` 3/3，`console_v2/app` 全套 31 项 OK（skip 6），构建零警告。
- 真实 386 帧会话 `cap_20261018_110029` 自检 21 项全 PASS，1 框 + 1 区间，V0→V1→V2；归档这次画布 1057×562，框 5.82301 × 4.20179 m，dx 4.13175 / dy −2.06587 m，宽度不变（与旧报告/审查复跑一致）。**米数随画布尺寸变**（本轮另一次 1057×668 的画布是 4.899 × 4.20179、dx 3.47611 / dy −1.73806，宽度/位移与画布高成反比，框高不变），引用时要带画布尺寸；旧证据 `CHECKS.md:48-50` 的 0.7399 那组数来自合成用例，已勘误。
- 证据 [evidence/2026-10-26_annotation_review_fixes/](evidence/2026-10-26_annotation_review_fixes/)；`data/`、历史 evidence 未改，无 Git 写/部署/采集/训练；框仍是人工范围，不是人体/跌倒真值。

## 最新：2026-10-26 标注台改为 Qt 原生页面（重新写，不嵌网页）

- 用户要求「把标注台集中进 Qt 界面、重新写」：功能抽屉「标注台」现在是窗口内页面——C++ `AnnotationView`（QQuickPaintedItem）画当前帧传感器系 XY 俯视点云，左键拖框 / 点选 / 拖框身移动 / 拖角缩放，右键平移、滚轮缩放；QML 提供人物 P1…、动作/事件区间（起点/终点/新增/跳转/删除）、框属性（z 上下限/可见性/复核）、撤销重做、保存/重载。原浏览器入口保留为「旧版网页标注台 ↗」。
- 存储仍是 `gt_annotate/2`：默认 `pc_apps/annotator_v2/gt_store_v2/<sid>/draft.json`（`--gt-root` 可指私有目录），C# `GtStore` 原子替换 + 版本冲突拒绝 + 字段校验（对齐 `validation.ts` error 规则）；载入网页草稿后 persons / suggestions / sampleFrames / annotator 原样保留。
- 自检 `--annotation-report` 用真实窗口鼠标事件通过：拖框、拖框身移动（真实 386 会话那次 dx 4.13175 / dy −2.06587 m、宽度不变；「dx0.525 / 宽 0.7399」是合成用例的数，误记在此，已于 2026-10-26 审查修复轮勘误）、保存 V+1、重载保留、区间 [0,24]、旧版本保存被拒、zMax≤zMin 被拒；`test_annotation.py` 含真实网页草稿 `cap_20261023_221125` 兼容用例。`console_v2/app` 全套 30 项仅 camera 2 项因本机缺 `cap_20261025_203653` 会话失败（既有环境缺口，换现存会话 2/2 通过）。
- 范围与边界：本轮只有整人框 + 区间；身体部位像素标注、2D 距离图像素层、算法建议采用、同帧 3D 视图仍在网页版。框是人工范围，不是人体分割或跌倒真值；源会话只读，未连板端、未部署/采集/训练。证据 [evidence/2026-10-26_native_annotation_bench/](evidence/2026-10-26_native_annotation_bench/)。
- 同期另一会话并行改同一批源文件（疑似区间提示、`--smoke-frame`、`test_unified.py` 等），改动全部保留并随本轮构建/测试通过。

## 最新：2026-10-26 同源目标→部位/持续低姿态→Qt/Web 本地集成与流畅性

- 固定入口 `console_v2/start_integrated_preview.cmd`，注册本轮 `run386_final/run780_final`，默认780 f690；Qt当前源码私有实例已打开（PREVIEW_WINDOW.json），不自动连板端或录制。共享analysis包含原动态状态、独立groundAlert、预计算bodyCandidates、距离图和同源骨架；网页打开即显示预计算候选，既有手工部位保留，独立flow_store_dev。Qt显示部位点数，完整同色2D/3D部位仍在网页；新增时间条和触发帧跳转。原生/Web标注台显式GT根现一致。
- `--alert-variant ground_alert_v1`与`--body-candidates`均默认关闭。低位提示保留独立语义，蹲/坐地也触发，不改原state/confirmed；采用建议标为持续低姿态动作。780段f674–707、首次实际提示f689（非f674），f688观察中、f708消失；386无提示。补跳帧/时钟/间隔/目标/代际/绑定重置，在线前缀不借未来结果。
- 两段1166帧最终全量重跑，sourceRows/trackId/generation/box对旧结果0差异；性能改前后**整帧结果**（含姿态、部位、提示）0差异。386 f200头137/躯干1045；780 f453自动头171/躯干916（不是旧165点手工区域）。重计算不写源会话/GT。
- 首次780源节奏因背景初始化与审计/显示开销覆盖10帧，原账本保留。逐射线中位/MAD改为等价排序取中值，保留原数值门；来源审计与分区守恒采用NumPy整数数组，校验不删除。最终单独1×源节奏780/780、0覆盖、实际消费序列复算及全帧对照0差异；循环P95=63.259ms、发布年龄P95=63.400ms（含诊断/显示/JSON/IO，非ROS网络/GPU），原更严G1/G2及f360缺口仍保留。前轮有短时前端构建/HTTP并发，不把前后耗时当严格控制的加速比。
- 原生真实f640–734共95帧/95个同帧ACK，播放中94帧约9.645fps，间隔P95=112.565ms/max124.577ms，提示亮起恰为f689–707；初始暂停/Qt启动间隔另列，不混入播放fps。原生f690距离图/提示和f200 3D已看图。网页真HTTP与实际AX核对137/1045、预计算及提示；IAB约504px窄窗截图明确标窄，不声称大视口并排检查。
- 本地订阅恢复补“连接仍在但回调沉默”的10s重建，按接收回调而非推理速度判断；Qt显示required_cloud_stale与输入年龄。**尚未部署**；现场仍走旧/single_target_live/state，新2D/3D实时跟踪、现场地面/空场背景绑定与实时部位传输尚待板端授权后接入，不能称实时锁人完成。
- 回归：核心814 OK(skip1实际ROS)、range55、body/server26、Web97，Python均-B -W error；Qt/C#构建及原生11回归、2实时模拟、两会话全帧与专项、10秒播放通过（一个会话专用用例按输入跳过）；相关9份Python3.8语法通过，板端实际运行未做。源码/输入绑定检查保持；同期开发main.cpp的外部修改已保留，曾短暂非UTF8导致补丁拒绝，刷新后有效源码构建通过。
- 证据 [evidence/2026-10-26_unified_flow/](evidence/2026-10-26_unified_flow/)；运行/重建/实时缺口见 [UNIFIED_FLOW.md](UNIFIED_FLOW.md)。完整51156文件非原子基线（跟踪+非忽略未跟踪，忽略数据/构建未纳入），最终关键SHA另存；没有历史evidence全量后验SHA声明。无Git写、源数据删移改写、板端部署/启停、采集、驱动网络、训练下载模型或HR-09。人体/部位/姿态/实际跌倒效果UNKNOWN，confirmed关闭。

## 最新：2026-10-26 倒地报警（持续低姿态）首轮（默认关闭，未接界面）

- 新增命名变体 `ground_alert_v1`：只判"目标持续处于地面高度"——`height_median_m ≤ 0.7 m` 连续 `≥ 1.5 s`，两个值原样引用 `fall_state.DEFAULT_SETTINGS`；删掉生产链的"确认下降"与"躺倒几何"两门。**不是跌倒识别**：蹲/坐地 ≥1.5 s 也会报（误报偏安全侧），`confirmed` 恒 False，`semantic=UNKNOWN`。
- 真实会话结果：386 = **0 段**（两段低姿态 0.52 / 0.31 s，正是 GT 站立局部可见帧）；780 自拟合地面 = **1 段 f674–f707 / 3.42 s / 34 帧**（与 GT 蹲坐地帧重合，起身前结束）；780 原状无地面 = 0 段（780 帧高度不可用）。这是"之前一条报警都没有"的直接解释：4 道门里第 2、3 道在真实数据上过不去。
- 可信度：386 上 269/269 有目标帧的复算 `height_m.median` 与既有 `analysis.json.heightMedianM` 完全相等（maxAbsDiff 0.0）；低姿态帧数与规则层一致（386 = 10、780g = 55）。
- 入口：`pc_apps/range_fall/ground_alert.py --session … --analysis … [--ground …] [--verify]`；判定 `core/range_ground_alert.py`；单测 13 项。核心 **810 OK**（skip 1）、`pc_apps/range_fall` **53 OK**，均 `-B -W error`。
- **未接运行时/控制台**：接法是在 `runtime_replay.py` 加默认关闭的 `--alert-variant`，把区间写进 `analysis.intervals`，现有"疑似区间"即可显示；是否开启"蹲坐也报"这一语义需用户决定。证据 [evidence/2026-10-26_ground_alert/](evidence/2026-10-26_ground_alert/)（REPORT.md + ALERT_INTERVALS.json，派生 42,616 B 已删）。未 Git 写、`data/` 只读、冻结配置/ML 未动、未部署/采集/训练；人体/跌倒效果 UNKNOWN，confirmed 关闭。

## 最新：2026-10-26 22:09:08 实时锁定诊断：识别输入再次过期，新链未接实时

- 现场只读8秒15条状态全部required_cloud_stale/unselected，源绑定为空、0目标点；点云/IMU/device输入约4小时9分未更新，而原始点云另窗38帧约9.59fps。识别worker心跳仍健康，不能当输入正常；与已有订阅失联症状一致，复发底层原因未确认，未操作板端恢复。
- 当前Qt仍消费旧/single_target_live/state；新2D前景候选→同源3D点集→跟踪只在离线运行，板端距离图短测仅转换且已退出，实时整链未完成。几何候选不等于已验证的人体识别。
- 本轮无生产改码；24项相关测试完成（1实际ROS跳过）、386帧转换/历史图对照零差异。证据[2026-10-26_live_lock_diagnosis_220731](evidence/2026-10-26_live_lock_diagnosis_220731/)。没有部署/启停/采集/训练或模型下载；人体效果UNKNOWN。


## 最新：2026-10-26 修复举臂头部消失与躯干窄条漏分（v2）

- 用户实图反馈有效：v1将头部强依赖脊线端点，举臂时中央头顶不是端点就整块漏掉；躯干用线种子+有界距离分配，被手臂路径抢点，只剩中间窄条。此前映射测试通过不能证明这种部位划分可用。本轮实际查看同帧完整掩膜与RAW点集的高分辨率前后对照，不把点数增加当准确率。
- `body_branches.py` v2改为实测中央紧凑顶帽和躯干横截面区域种子，再以原始XYZ邻接检查与主干连通。头/躯干不再要求三个末端分支，不放宽原0.15m连接门或0.16m路径上限；无效像素/背面仍不补点。躯干内部优先，边缘留实测肢体路径；中央帽/横截面范围仍是比例启发式，不是解剖颈/肩/髋。紧凑低姿无可靠主干时不将整个背部造为大头。
- 同源386 f200：纯自动头部0→137点、躯干515→1045点，两脚20/27源行保持；实际页面已读到v2与新计数。780 f453：纯自动头部336→171点（旧头区域伸进肩部）、躯干318→916点；已有165点手工编辑器头区域保留，不能算自动成功。贴身上臂与躯干分不清时留空，前臂19/62、小腿97/110保留；f700低姿仍全空。肩/腋下/贴身上臂分界与人体精度仍UNKNOWN。
- 新算法1166帧回放PASS，43,410,912有效像素/1,530,598目标行的映射与互斥检查通过，原目标/trackId/generation/state/posture/距离图输入逐值不变。已分配1,179,728点，350,870未解析；不是人体效果指标。两段头候选帧180→260、139→259，躯干256→329、251→264；上臂/部分前臂候选减少，逐帧loss及原因在BEFORE_AFTER.json中保留，不能用更宽躯干掩盖。腿/脚候选帧数保持，重点帧脚源行逐个相同。
- Python body+server25（-B -W error）、Web96、核心797完成（1实际ROS本地跳过），构建通过（Vite包大小提示保留）。新增举臂中央帽/横截面宽度、断开帽不赋标签、紧凑形态不造大头回归。早期形状与测试失败保留，不冒称人体GT。真实HTTP重算/版本锁保存重载/错绑定拒绝通过；当前两示例独立存储已刷新，旧自动缓存有版本提示，手工区域保留。
- 服务仍8947，只重启本轮本机开发服务；刷新 `http://127.0.0.1:8947/?sid=cap_20261018_110029&frame=200`。没有板端/采集/训练/模型/HR-09/Git写或告警规则修改。证据 [evidence/2026-10-26_head_torso_repair/](evidence/2026-10-26_head_torso_repair/)：head_torso_3d_before_after.png及两帧完整2D/3D对照均按同源RAW点绘制，灰色未解析点未删；这是诊断渲染图，不冒充浏览器截图。实际页面AX与工具截图也核对到137/1045，但窄窗口/临时tab失效限制已记录。

## 最新：2026-10-26 四肢与脚部距离图候选（同源点集，解剖语义UNKNOWN）

- `annotator_v2/start_body_parts.cmd` 现在启动本机 **8947**；旧8946服务保留但仍是旧条带算法。入口 `http://127.0.0.1:8947/?sid=cap_20261017_113516&frame=453`；脚部示例 `cap_20261018_110029&frame=200`。主视图仍为2D LiDAR距离图；新增脚部1/2，完整图适配/2×缩放，3D在新增脚部支撑扩展范围时重新取景，单纯改变选择不重置相机。
- 新`body_branches.py`仅消费当前目标掩膜与源行：实测像素细化、端点/共享主干、RAW XYZ≤0.15m的相邻连接、多源路径区域归属；不补洞、不跨缺测/深度跳变连线、不重新选人、不改跟踪。根点限于最大脊线连通域，修复孤立小孔根点（780 f668/f755从留空变为有支撑候选，原有候选帧无丢失）。不复用旧human_limb的Z=重力假设或补关节点，不改原黄色区域骨架的语义。
- 上臂/前臂、大腿/小腿按可分离实测路径分段；边界只是弧长比例，不是肘/膝关节。粘连或路径太短只给有支撑的远端，未解析部位无点集。脚部额外要求实测末端转向≥30°、跨度≥45mm和源点支撑；不是把图像底部都当脚，地面接触/鞋/背景仍未验证。分支编号只保证当前帧像面顺序，不是解剖左右，不保证跨帧身份。
- 标注格式兼容旧矩形，新增稀疏`pixels=y*width+x`点集并重算同源3D/回显；不可见/无法判断不能带点集，遮挡编辑保留可见稀疏点，撤销/保存/重载正常。旧16份保存标注原样重算一致；手工部位刷新建议时保留。独立body_store_dev，不写源会话/历史证据。几何增加小腿—脚无向表面轴角，未接告警，姿态仍不假定传感器Z=重力。
- 真实f453纯自动：上臂59/118点、前臂32/93点、小腿97/110点；大腿/脚留空。当前页面保留之前agent编辑器探针的165点头区域（不是GT），其余为新automatic候选。386 f200上臂48/162、前臂110/117、大腿220/267、小腿152/169、脚20/27；头部因举臂粘连留空。脚候选末端转向69.8°/56.1°仅是形状依据，不证明解剖脚、地面接触或跌倒。
- 两段1166帧最终回放PASS，43,410,912有效像素/1,530,598目标行往返及争点检查一致；807,123点分配部位、723,475点保留未解析。780/386有部位候选258/251帧、有脚候选149/188帧，**候选数不是准确率**。旧条带有建议但新拓扑留空97/18帧，原因分别为分支不足93/18、紧凑低姿4，逐帧保留并未隐藏。原目标/跟踪/规则/距离图输入与分析SHA不变，人体部位/姿态/跌倒准确性UNKNOWN。
- Web96、body+server23、核心797完成（1实际ROS本地跳过），Python均-B -W error；构建通过，Vite>500kB提示保留。真实HTTP错帧/SHA/方向/标定/人物及版本冲突拒绝；真实UI脚部20点遮挡/撤销/保存重载、切201清旧叠加通过。截图含f453四肢与f200脚部2D/3D特写；最终IAB视口收窄至311px，未将窄窗截图冒称完整并排大图，保留此前984px实图。
- 证据 [evidence/2026-10-26_limb_foot_mapping/](evidence/2026-10-26_limb_foot_mapping/)：replay_final为最终源码封存，replay01为根点修复前对照；CANDIDATE_COMPARISON/ABSTENTION_DIAGNOSTICS记录退化边界。完整50951文件非原子基线扫描完成后才修改生产代码；已有历史证据/原核心未改，期间外部STATE/PROGRESS更新已保留。没有Git写、模型/训练/HR-09、部署/采集/设备/驱动网络操作。

## 最新：2026-10-26 2D+3D 联合路线深化（消融 / 最小 GT / 地面口径统一）

- 新增只读实验脚本 `pc_apps/range_fall/exp_2d3d/ablate.py`（survey / fit-ground / ablate / render / tables / compare）。复算的**唯一前端**与既有运行账本逐帧一致：386 386/386、780 780/780（连通域 id、`ambiguous_component_ids`、目标来源行全对），证明消融用的是同一条链而不是另写的近似实现。仅 stdlib+NumPy，`ast.parse(feature_version=(3,8))` 通过。
- 消融结论：**2D 与 3D 不互补，是同一测量的两个特征空间。** 进入两路的源行逐帧完全相同（386+780 共 1166/1166 帧、1,530,598 行），2D 目标掩膜 `targetPixels` 恒等于 3D 目标行数（投影恒等，不能当互验）；同一行集上 2D 栅格连通与 3D 5 cm 体素连通的分块一致率 386=266/269（98.9%）、780=339/355（95.5%）。2D 独占"像面截断"（38 帧）但给不出任何姿态（冻结判据以米为单位，2D 无地面）；3D 独占地面相对结构，其可用性 100% 取决于地面绑定。
- 780 地面**可行**：用与 386 相同的 `floor_roi v3 + TLS/SVD/RANSAC` 估计器与同一 fit（0..48 偶数）/held（50/75/99）帧集合，只从 780 自己的帧拟合（`consensus=GOOD`，留出帧 RMS 27.6/27.3/27.3 mm，往返 7.1e-15）。与 386 独立结果相差 0.3514°/19.87 mm。同口径重跑 780：780/780 帧、0 丢帧、`software_status=PASS`、差异数组为空，`sourceRows/box/trackId` 与无地面运行 **0 差异**；355 个目标帧得 313 `vertical_surface` + 4 `lying_pending` + 55 `low_posture_unclassified`，仍 0 suspected 区间、0 confirmed。
- 之前"780 好看"的归属：显示层（2D 距离图/掩膜/3D 框，355 帧）真实，规则层在绑定前**全空**（355/355 帧 reason=`no_ground_or_candidate`）；绑定后姿态层补上（89.3% 的有目标帧），事件层仍为 0。
- 最小 GT（**agent 判读，非人体真值**）：48 帧（386 20 / 780 28），覆盖空场、进入、站立、举臂、低姿态、离场、边界；人体存在性在 44 个确定帧上无矛盾（**选择偏倚，不能当效果指标**）；直立轴 R3D-only 24/24、联合 18/24；低姿态轴联合 8/9（含躺 9/9）、R3D 4/9。蹲/坐/卧与站立/走动在单帧不可分，已在 GT 内合并并声明。
- **未统一项**：`FallStateMachine` 的低姿态用 `height_median_m ≤ 0.7`，`range_posture` 的躺倒用 `height_m.max`，同一帧给出相反结论（386 8 帧、780g 27 帧）。本轮不改生产规则；统一需要新命名变体 + 人工 GT。
- 采集清单 12 类 + 最小 3 会话批次（B1 进出/贴边、B2 蹲坐卧、B3 双人）；**本轮未采集**，需用户授权。设备前置检查写明 2026-10-25 20:28 `cap_20261025_202824` 联合录制失败（`joint.json` error="bag 里没有 PointCloud2 消息"，无 meta/points）的复现条件。
- 回归：核心 797 OK(skip 1)、`pc_apps/range_fall` 53、capture 69、follow_calibration 2、joint 17、JS 9 套件全过，均 `-B -W error`。附带修一处既有缺陷：`make_release.py` 白名单缺 `analysis.py`/`depth.py`，导致 `test_portable_package_verifies_and_starts_outside_repository` 在本轮之前就失败（修前 1 FAILED，修后 53 OK），不影响任何历史运行绑定。
- 证据 [evidence/2026-10-26_2d3d_route/](evidence/2026-10-26_2d3d_route/) 只保留 5 份 md + `MIN_GT.json`；派生数据 3,163 文件 / 169,447,525 B 已整体删除，清单/聚合 SHA/再生命令在 REPORT.md §4。未 Git 写、未改 `data/`、junction、历史 evidence、冻结配置或 ML，未部署/采集/训练/下载/HR-09。**人体/跌倒效果 UNKNOWN，confirmed 关闭。**
- **同日复验**（不重生派生数据）：`ablate.py survey` 复算 386 632,913 = 632,913、780 897,685 = 897,685（合计 1,166 帧 / 1,530,598 行）；`analysis.json` 的 state/posture/reason、`MIN_GT.json` 的 48 条计数均逐值一致；回归 797+53+69+2+17+9 套件全过。临时目录已空，工作树新增仅 6 份产物 + `ablate.py`。


## 最新：2026-10-26 会话附带视频同步看与USB连续预览

- 会话目录自动发现视频、优先camera.mjpeg，独立Qt窗口自动显示并跟随回放播放/暂停/逐帧/seek/倍速，可切文件、调±60秒偏移、关窗后重开。索引MJPEG按相机接收时刻与雷达录包时刻匹配，普通视频按PTS/首帧相对时间对齐；跨设备时钟和硬件同步UNKNOWN。切会话/实时/缺口清旧图，视频损坏不阻塞点云；源文件不改。
- 视频使用现有PC PyAV/Pillow，最新请求/结果单槽、限30次/秒/1280×720；无板端新依赖。USB改为独立50ms异步取最新帧，单在途、帧号/年龄、未变204、1.5秒过期遮蔽，收起停止请求；仍共享唯一上游流和录制互斥。新本地实例45316/62911已载入新接口，旧15116/57011保留，两者收尾均idle、preview off，未发真实录制命令。
- 原生23、收尾视频6、joint17通过，Python-B -W error，构建零警告错误；包括旧386全帧/同帧ACK/骨架/相机交互及新视频/预览。真实85帧视频全部匹配，软件记录时间最大取帧差70.973ms；真实视频窗8流程通过。相机预览10.017fps与点云接收9.681Hz同时运行，短窗接收跳号/预览跳过0；非GPU物理呈现、长期稳定性或物理同步/人体效果证明。
- 自动审批阻止了停止旧代理及最后后台打开新版窗口，原因仅blocked by policy，未绕过。最终展示窗未自动打开；手动运行`console_v2/start_video_sync.cmd`可构建新版、打开85帧现有联合会话与视频，复用本轮62911（服务重启用--joint-url覆盖）。现有最新版/骨架入口保持。
- 证据[evidence/2026-10-26_video_sync_preview/](evidence/2026-10-26_video_sync_preview/)含CHECKS、真实预览与视频PNG、逐帧账本和失败/最终测试。meta/points/camera/index四文件SHA保持；保留同期其它工作，不Git写、不改设备/网络驱动、不部署/启停板端/真实采集/训练模型或开HR-09。


## 最新：2026-10-26 身体部位距离图标注 → 同源3D映射最小闭环

- `pc_apps/annotator_v2/start_body_parts.cmd` 构建并启动本机8946，显式注册两份已有skeleton final analysis。打开 `http://127.0.0.1:8946/?sid=cap_20261017_113516&frame=453`；默认主视图是用户截图的 **2D LiDAR径向距离图**，不是XY俯瞰图。可放大标注区/2×像素，原XY整人框入口与顶部工具保留，画框自动回XY。
- 距离图上按帧/人物标头、躯干、上臂/前臂/大腿/小腿1/2矩形区域，支持遮挡、不可见、无法判断、重画/删除、独立撤销/重做/保存/重载/导出。1/2不命名解剖左右；区域中位数是表面部位代表点，不是真实关节。两个视图复用相同源行着色，点击2D彩色像素/3D点/部位按钮同步选中。原黄色区域骨架与算法告警未改。
- `body_parts.py`复用唯一ScanGrid；显示逆变换180°，仅映射最近代表回波（同距最小源行），不补洞/背面点。无效像素、范围外背景排除计数；索引冲突、跨部位争点拒绝。人物框RAW范围或自动目标源行过滤均不是人体分割，范围内背景纯度UNKNOWN。切帧/换会话/人物/缺测不借旧叠加，后端绑定会话/帧/人物/整源和源帧SHA/方向/标定/坐标单位，拒绝错绑和存储篡改。
- 部位保存独立 `body_store_dev/body_parts_v1/<sid>/<frame>/<person>.json`（开发入口；一般服务随--store-root），原GT兼容。保存版本锁+原子替换；切帧前需点本区「保存部位」，顶部保存仅负责整人框。origin明确human/automatic/propagated；human表示手工编辑器来源，不等于GT。无人物时用candidate_<trackId>并标对应未验证，软件链不依赖人工步骤。当前未提供跨帧自动传播，propagated导入须保留来源。
- 自动建议`image_extent_bands_v1`仅头/躯干纵向条带假设；举臂时头候选实际可落在手臂上，弯腰/遮挡/正背面仍不可靠，四肢不自动补齐。输出头—躯干RAW差向量/距离、可辨表面主轴和段无向轴夹角；缺重力/地面时站立/躺倒/离地高度UNKNOWN，静态形状不等于跌倒，未接现有告警。人体部位/姿态/跌倒准确性全部UNKNOWN。
- 验证：Web94、server+body17（Python均-B -W error）、核心797完成（1实际ROS跳过），构建通过，有既有>500kB bundle提示；两真实会话全1166帧、43,410,912有效像素、1,530,598目标像素往返/范围过滤通过，自动生成不需要人工标注；16抽帧保存重载/错绑定拒绝通过，真实HTTP及浏览器453重画165点、撤销238点、重做/保存重载165点、3D点反选、换帧清空通过。原analysis/目标/跟踪/规则/距离图输入保持，不能代替人体效果验证。
- 对照780的400/453/550/600/650/700/750及386的105/120/160/200/240/350/380、两段f0；包含侧身、正或背面外观、举臂、弯腰低姿/部分遮挡/边缘和缺目标。外观场景标签不是GT，正背面/真实遮挡身体结构不可确定。证据 [evidence/2026-10-26_body_mapping/](evidence/2026-10-26_body_mapping/) 含全帧账本、逐源行/XYZ/回显像素JSON、真实2D/3D截图与UI状态。editor的human截图为agent操作的软件探针，不是独立人体GT。未训练/下载模型/HR-09/部署/采集/设备操作或Git写。

## 最新：2026-10-26 两会话区域骨架预览（关节语义未验证）

- 按用户“不要只高亮，先骨架、最后跌倒”新增纯NumPy `core/range_skeleton.py`：仅消费当前目标RAW来源行，用实测主轴/区域中心及有支撑分支构成候选；缺支撑/主轴歧义留空，不跨帧补关节、不命名解剖左右/头脚、不把区域中心当真关节。沿用现有2D+3D目标结果，不重新选人，不改跟踪/规则阈值。
- `skeleton_replay.py`读取验证过的analysis，校验源SHA/逐帧点集/框，写全新结果目录；距离图资产逐字节复制并校验。未来analysis.export_run同时导出候选。2D节点从同一支撑行反查唯一ScanGrid并旋转180°，3D保持RAW；Qt金色线/浅色节点、开关、计数和未验证说明，切帧/缺测/clearTarget清旧骨架。C#逐节点核对来源行子集及XYZ中位数，拒绝错点/错位置。
- `cap_20261018_110029` 386帧中269帧有骨架边，`cap_20261017_113516` 780帧中354帧有边；后者1帧轴歧义，其余无支撑。两段原目标/框/动态规则/静态姿态/距离图不变，重复单帧计算一致。动态规则386为376 unknown+10 low_posture_unclassified，780全unknown，suspected=0；没有真实跌倒/人体关节GT，准确性UNKNOWN，不因连出骨架开启confirmed。骨架未进入跌倒判定，稳定性/人体解剖仍需继续发展。
- 核心796项（1实际ROS本地跳过）+最终骨架2项（含像素反查）、analysis4项、原生最终10项通过，Python均-B -W error；另780全帧C#核对、386最终160帧3D/距离图原生截图与布局核对通过，C#/C++零警告错误。首轮9原生通过；结果卡溢出已修为独立列并重新构建/截图。初次单项测试导入路径错误保留说明；完整SHA扫描长IO中断，改存47273文件路径/大小盘点+91份定向源码SHA，不能声称全树SHA保持。
- 新入口 `console_v2/start_skeleton_preview.cmd`显式注册两份新结果；已开独立只读预览（service PID36400，私有QML仅自动定位f160/放大，真实源像素未改），原窗口保留。预览启动脚本访问Windows subprocess._active引发TypeError及析构ResourceWarning，启动本身成功、应用stderr空，未当成无告警启动。同期外部视频接线新增SessionVideo/改Program，保留；构建遇到其1./30语法错误，仅修为1.0/30。源SHA差异单列，不归因全部为本轮。无Git写、原始数据改写、板端/网络/驱动访问或部署采集/模型训练下载/HR-09。
- 证据 [evidence/2026-10-26_target_skeleton/](evidence/2026-10-26_target_skeleton/)：replay386_final/replay780_final为最终封存结果；早期replay/v2为中间产物，不用其源码绑定替代final。后续先检查关节候选时序和遮挡/侧面/弯腰边界，再决定哪些可验证姿态特征进入跌倒算法。


## 最新：2026-10-26 标注台 v2：长会话卡顿、无法标注人、无法放大

- `pc_apps/annotator_v2` 针对 780 帧 / 49k 点会话修复：底图由逐点 `fillStyle+fillRect` 改为离屏 24 级 z 色板 `ImageData`（真实帧 498×543 P50 49.8→2.7 ms）；滚轮改为 wrapper 原生非 passive 监听；画框自动建/选人物；暂停切帧 80ms 去抖、预取停手 150ms、分析请求 120ms 去抖 + Abort；自动取景用 1%–99% 分位。播放时钟按当前帧初始化/同步，打开第 68 帧后播放不再从 0 开始。
- 验证：Web 90 项、server 9 项、构建通过；浏览器真实页面滚轮 preventDefault、无人物自动 P1、落框 666 点；20 次快速逐帧只请求 6 帧。桌面截图不可见，绘制路径以单测 + 同页 Canvas 计时为准；人体/跌倒真值 UNKNOWN。证据 `docs/evidence/2026-10-26_annotator_v2_zoom_perf/`。未改数据/算法/服务端帧格式，未 Git 写/部署/采集/训练/HR-09。

## 最新：2026-10-26 点云实时链路恢复与控制台功能抽屉

- 实时原始点云在板端约9.65Hz；已定位识别节点三个传感器订阅失联，通过重发已登记publisher列表恢复当前连接，无服务重启/部署/采集/驱动网络改动。永久防复发的无连接10秒重建订阅及诊断已在本地实现/测试，尚未部署；触发最初断连的原因UNKNOWN。
- C#启用桥既有压缩，解除预览按识别速度节流；采用350ms固定本地同帧缓冲，完整源header绑定、有界缓存/TTL和不跨帧用旧目标约束保留。录制HTTP后台串行化，UI显示接收fps/源频率估计/接收跳号。最终14秒单路真实流接收9.6631fps、Qt送达9.6656fps，接收跳号/预览跳过0、67帧有同源识别；非GPU物理呈现或长期稳定性证明，算法仍约5fps、人体/跌倒GT UNKNOWN。
- 左上功能抽屉集中回放/实时锁定/USB联合录制/标注台，选择后自动收起；侧栏可单独折叠，“放大点云”同时收起侧栏与结果卡。“修改会话名称”保存独立显示名，sid/源文件不变；标注入口按当前会话/帧打开浏览器，按需本机服务跟随控制台退出，标注仍需点击保存到独立GT库。
- 核心795（1实际ROS本地跳过）、原生9含真实386全帧SHA与同帧ACK/距图/删除保护、相机2、工作空间1、慢请求/延迟识别1、Web86/server9、joint17通过；构建零警告错误。桌面实点抽屉与放大、浏览器真实第105帧已核对。当前新版私有Qt PID28308/服务29992已开实时、侧栏/结果卡收起；本地录制服务57011保持idle，未开始采集。固定“最新版”入口可重新构建当前源。
- 证据[evidence/2026-10-26_console_live_workspace/](evidence/2026-10-26_console_live_workspace/)含CHECKS、真实serial时序、desktop_expanded与失败尝试。49个既有core源码SHA保持；保留同期launcher/range旁路工作。既有8943网页服务按GET自动追加了一份历史运行日志，未声明历史evidence全SHA保持；未手工回填。未Git写/部署/真实采集/训练/下载模型/HR-09或改设备网络驱动。


## 最新：2026-10-26 Qt固定桌面启动入口：每次构建并运行当前源码

- 已创建桌面“雷达控制台（最新版）.lnk”→固定`console_v2/start_latest.cmd`→当前`app_dev.py run --isolated-run --qml-file .../Main.qml`。每次增量构建成功才启动，失败停在错误/日志，不回退旧exe；入口不指向某一轮私有exe。QML磁盘热重载保留，C#/C++下次启动重建。
- 新增可选--isolated-run：C#稳定构建缓存不执行，每次复制至本轮私有service；Qt exe/运行库也在本轮私有runtime，旧窗口可继续运行且不锁下次构建。旧固定目录入口保持。默认离线、不自动连接设备或启动录制；额外参数可经cmd传入，说明见console_v2/app/README.md。
- 3项-B -W error回归通过，含旧运行文件打开时更新源→第二次启动新副本、构建失败不启动旧exe、任意cwd/含空格路径的真实cmd参数。初次Windows测试调用引号错误保留，修测试调用后通过。真实isolated check与窗口打开期间再check两轮均构建+386全帧解码+Qt原生播放/seek/截图通过，board/joint/delete计数0。
- 桌面快捷方式真实启动的Qt PID27640、窗口标题/私有路径已核对，exe SHA等于当前native构建；保留另一会话同期打开的标准目录实时Qt PID43884，不停止该窗口或联合录制服务。证据[evidence/2026-10-26_qt_latest_launcher/](evidence/2026-10-26_qt_latest_launcher/)；直接改前源码SHA另存、全树非原子快照单列。不Git写、不改算法/原始数据、板端/驱动网络，不采集/训练/下模型/HR-09。


## 最新：2026-10-26 RK3588距离图真实ROS旁路验证通过（短时，验证后已退出）

- 用户授权后在slam-localization独立/tmp目录上传约248KB源码/方向表包，独立节点名/话题前缀运行限时旁路，未安装常驻服务或替换生产release。Python3.8.10/NumPy1.17.4真实运行，板端15项-B -W error回归全过；PC核心793项完成，1项实际ROS序列化用例本地跳过但板端通过。
- 首轮真实ROS发现rospy会将Image.header.seq改写为topic发布计数，四图虽收到但源帧完整身份无法关联，保留run01失败。修正为继承原Image线格式/type/md5的SourceImage，只关闭本地_has_header自动改写；新增实际序列化器及模拟改写回归，不修改ROS库/消息定义。修后真实30秒窗282收到/282处理，四图及state各282，源header完整关联282；抽14帧四图逐像素全一致，内部覆盖/失效/过期0。
- 板端预热后272帧，转换含消息适配+距离图+四图/RGB打包P50=23.788ms/P95=32.770ms/max69.995ms；本地接收至转换完成P95=32.976ms，发布调用P95=0.836ms，不含设备采集/网络/PC显示。源点云前/中/后9.662/9.651/9.664Hz、seq缺口0；短时能跟随源帧率，原P95≤20ms优化目标FAIL，长时稳定性和整条识别端到端UNKNOWN。
- 现有驱动/桥/识别PID及两份受查配置SHA前后保持，临时验证进程全退出，临时目录/证据保留；不宣称新链常驻或Qt/Web已接。既有识别前/中/后均unselected/unknown，原有处理慢及内部丢帧继续存在，不能用新转换零覆盖代替整链零丢帧。真实ROS连接存在ResourceWarning（预检即复现，析构Exception ignored），未抑制，运行无告警门未关闭。
- 证据[evidence/2026-10-26_range_live_board/](evidence/2026-10-26_range_live_board/)含两轮结果、像素检查/现场PNG、前后生产观察、源码SHA及ROS序列化根因；入口与计时见[RANGE_LIVE.md](RANGE_LIVE.md)。无Git写、bag/会话采集、原始数据删除/移动、模型/训练/HR-09或驱动/网络改动，未重启现有服务；人体/跌倒效果UNKNOWN。


## 最新：2026-10-26 板端网络 eth1 二层中转（接入 192.168.31.0/24）

- 3588 的 eth3（上行千兆）+ eth1（下行百兆）做进 br0，br0 持 192.168.31.58/24、默认路由 192.168.31.1、DNS .1，MAC 沿用 60:80:47:83:b5:7b；插 eth1 的设备由 192.168.31.1 直接 DHCP（实测 .69），与板端同网段二层互通，非 NAT。STP on、forward-delay 4 s（插线约 8–10 s 转发）。
- eth2 雷达 192.168.1.35、eth0、eth4（192.168.127.1 旧 NAT）、驱动/容器/服务未动；netplan 已持久化，回滚与验证见 [SUMMARY.md](evidence/2026-10-26_eth1_bridge/SUMMARY.md)，改动前备份 /root/netbridge-backup-20261026T132852。真实设备插 eth1 的物理链路/吞吐 UNKNOWN（当时该口无载波）；板端服务 8766/8936/8090/8765/8081/11311 与公网/DNS 正常。

## 最新：2026-10-26 RK3588 实时距离图旁路本地开发完成（未上板）

- 新增独立`range_image_node.py`，ROS1订阅原始PointCloud2，复用唯一ScanGrid；按字段偏移、字节序、点/行跨度适配驱动26字节点，不假设离线28字节布局，不过滤源行。Python3.8+NumPy，无新依赖/NPU/PNG主循环写盘。CMake仅登记脚本；启动参数及输出见[RANGE_LIVE.md](RANGE_LIVE.md)。
- 发布同源header的径向米制32FC1、原始点索引32SC1、有效mono8、可选RGB8，与离线v2统一旋转180度；JSON含标定SHA、转换细分耗时及计数。最新待处理帧容量1，转换前后检查0.5秒本地接收年龄；坏帧/过期/断流显式invalid/expired/stale，消费者需遮蔽旧图并按完整header匹配各topic。有效mask不是人体mask；不运行人体/跌倒推理。逐点时间仍按既有离线契约降为float32，帧header整数秒/纳秒保留，不能冒称物理同步。
- 核心791项（含新增13）、原距离图导出2项均-B -W error通过；ROS入口以消息/发布替身联测，3.8语法检查通过。386/780真实会话各3轮，共3498帧对照距离/索引/有效像素及历史预览PNG零差异；386按源节奏仿真386/386、内部队列覆盖0、逐帧零差异。源节奏PC转换含RGB/索引/有效图打包P50/P95=9.519/11.684ms，仅本地CPU，不含ROS序列化/网络/显示。串行每轮P95见CHECKS，早期与测试/基线哈希有并发，不宣称性能改善。
- 证据[evidence/2026-10-26_range_live/](evidence/2026-10-26_range_live/)；47047份跟踪及非忽略未跟踪文件区间SHA基线，153份已有包源码/规则核对仅CMake按计划改变，旧算法核心保持。未Git写、板端访问/部署/启停/真实采集/训练/下载模型/HR-09；原始会话只读。RK3588 Python3.8/NumPy1.17实际运行、ROS构建/真机收发、板端P95≤20ms目标及设备端到端仍NOT_RUN/UNKNOWN；Qt/Web实时接图未接线，人体/跌倒效果UNKNOWN。


## 最新：2026-10-26 Qt鼠标旋转/右键平移跳变修复

- 真实Qt鼠标事件复现：旧Main.qml每次按下未初始化previousX/Y，1像素移动竟转256.865°/俯仰60°；现在每次有效按下重置起点，并锁定本次主按键。左右键交叠不串手势，主键释放后不切入另一个仍按住的键；取消、失焦、切2D、切工具清手势和橡皮框，框选中滚轮先取消再缩放。
- main.cpp开发热重载保存并恢复yaw/pitch/distance/focusPoint；目标QML内容不变的目录事件不重载，坏QML恢复仍保留视角。新增CameraChecks.h与test_camera.py：向应用自身窗口发送真实Qt事件，无桌面指针模拟；QA窗口不抢焦点/不接收外部输入，破坏性恢复测试仅允许报告旁私有qml副本。
- 标准开发构建通过（-Wall -Wextra -Werror）；Python-B -W error下2项相机用例含13手势断言+4重载断言通过，含120次短拖、远处重新按下、右键平移、多键两种释放顺序、取消/隐藏/工具切换/滚轮；原回放500 seek/同帧ACK及真实点云框选2项通过。早期一次重载断言失败留存，补诊断/输入隔离后独立与标准目录复测通过，未把其瞬时原因编造为已证实。
- 当前标准Qt已重新打开cap_20261025_203653（85帧），保留原联合录制url；服务状态idle，仅GET快照，未发采集命令。computer-use实操两次不同起点短拖均为小角度连续旋转；右键为应用内真实Qt事件回归（桌面API不支持右键drag）。证据[evidence/2026-10-26_mouse_camera/](evidence/2026-10-26_mouse_camera/)（CHECKS、mouse_before、camera_standard_final、native_replay_pick、DESKTOP_DRAG与截图）。
- 修改前47010文件区间基线+直接改前源码SHA；63份会话文件、48个算法core文件及44593份历史evidence SHA保持。只修Qt输入/开发重载，未改算法、原始坐标、设备/网络/驱动；无Git写、部署、采集、训练/模型下载/HR-09。


## 最新：2026-10-25 LiDAR距离图显示/导出转正与持续躺倒几何分支

- 按用户“先识别已经跌倒的人、暂缓预测、先做LiDAR距离图显示与导出”推进；三只读子代理并行，主会话唯一写码。结构与技术栈见[DEPTH_FALL_ARCHITECTURE.md](DEPTH_FALL_ARCHITECTURE.md)：唯一ScanGrid投影，Python/NumPy算法，C#/Qt6/QML/Quick3D与React/TS/Three.js共用analysis，不重复实现判定。
- 新增range_posture独立旁路，顶部≤0.7m、横向跨度≥0.6m、非退化主轴竖直度≤0.5、≥15点、同目标连续≥1.5源秒才给lying_candidate；缺测/切换/跳帧/间隔重开，补0.3秒浮点边界。人体语义UNKNOWN、非跌倒事件，confirmed继续关闭。原动态状态与阈值不变，仅修f371“已见下降、持续不足”错误reason。合成原始射线→背景→组件→跟踪→静态候选→导出正例通过，明确是非人体长方体，不当人体效果证据。
- Qt/Web新增256×192同帧径向距离、毫米PNG16/preview/target mask/元数据导出。用户发现上下及左右反向后，v2全部PNG统一旋转180°，显式保存逆映射；原生RAW/跟踪坐标不动。旧v1只读显示兼容旋转，旧下载保持原生方向。Web算法关闭仍可查看图，切帧/会话/Qt实时切换清旧图，源/标定/文件SHA验证与路径限制齐全。
- 完整386/780帧各运行及消费序列复跑0差异；最终转正产物oriented386/oriented780，3498张PNG+1166份侧车逐字节SHA/CRC/逐像素核对通过，43,410,912有效像素、1,530,598目标像素精确对应来源行，量化误差≤0.5mm。原跟踪/规则特征/动态状态逐帧不变，仅386 f371诊断reason修正；新姿态386=269竖直表面+117unknown，780全unknown，无真实躺倒正例，人体跌倒效果UNKNOWN。
- 核心778、运行时/契约/距离图19、另1合成射线E2E、Web84/server9、原生5及780全帧差分1通过，Python均-B -W error。Qt/TS构建通过；当前另一个Qt/.NET进程锁住标准DLL，保留该进程，独立.tools/depth-fallen-*完整构建+测试。5原生联测含真实386、距图截图、mock实时/联合录制、坏路径/标定/SHA和缺失/错误ACK；新增10秒ACK超时/错误ACK退出。原性能门、实时距离图、真实USB同步/板端、R2与发行缺口仍未关闭；并发构建/测试期间回放，不据此宣称性能改善。
- 浏览器8943已切换v2转正结果，真实f105=37219有效/611目标、竖直表面、0.44m；算法关闭、mask切换、PNG16真实下载SHA通过，未保存/采用GT。Qt原生自截图已观察，未做桌面手工点击。最终源码及机器证据[evidence/2026-10-25_depth_fallen/](evidence/2026-10-25_depth_fallen/)（CHECKS/FULL_DEPTH_E2E_ORIENTED/BROWSER_ORIENTED/native_oriented/CONTINUITY）。
- 用户要求的OpenCode首轮实际opencode-go/gpt-6-luna#low、0工具事件，提出ACK无限等待，修复并故障测试通过；修后第二轮HTTP401 api_key_expired、无结论，明确未完成复审，未改凭据/切连接。属于静态附件审核，不是独立复跑。
- 修改前全树区间基线+55份既有会话文件SHA，结束时55文件及40,846份历史evidence SHA保持。原47个core文件仅fall_state.py诊断改变，新增range_posture.py；保留并兼容本轮期间另一会话写入的Qt热重载改动。并发出现8个新会话文件，不归本轮创建/修改。本会话未Git写、部署/真实采集/训练/模型下载/HR-09或驱动网络操作；完整人体跌倒项目没有宣告完成。


## 最新：2026-10-25 旧网页控制台删除、QML 热重载落地；板端离线真机实测阻塞

- 按用户确认删除旧网页版总控制台：桌面快捷方式、pc_apps/console 网页壳/Console.exe/plane01_pages（202MB→60K，git 跟踪删 32 文件）；仅保留 console_v2 联合录制后端 joint_capture 三件（14 回归通过）。AGENTS/CLAUDE/.gitignore 同步更新。
- 用户委托继续（真机联合录制实测）：预检发现板端离线——本机 192.168.31.111 与板端同网段，192.168.31.58 ping 全丢、HC :8766/相机 :8081/webui :8090 超时，/24 全扫零命中。未部署未采集；真机实测与"录制引擎是否移植 C#"决策挂起，待板端上线。
- QML 开发热重载落地（R5 界面开发模式第一块提前）：`app_dev.py run --qml-file <Main.qml>` 磁盘加载 + watcher 300ms 防抖仅重建 engine，Viewer/几何/管道不动；坏 QML 进程存活、保存即恢复。验证：qrc 回归 check PASS（截图 145,740B）、smoke-reload 正例退出 0（重载计数≥2 才退出）、broken 反例退出 2 无崩溃。改动 main.cpp/Program.cs/app_dev.py 三处；无 Git 写、无 publish、板端 0 调用。证据 [2026-10-25_console_v2_hot_reload](evidence/2026-10-25_console_v2_hot_reload/)。


## 最新：2026-10-25 Qt / Web / 距离图三线集成本地开发版（实机与效果未宣告）

- 按用户“三线并行、开发与审查分开”及Qt需实时目标锁定/会话回放/USB联合录制的要求推进；三个子代理只读分析，当前会话唯一写码。新增独立`console_v2/app/`与`app_dev.py`，保留R2 spike/旧单文件包。Qt6/QML/Quick3D呈现，C#读取真实完整会话、源时间播放/暂停/逐帧/seek/倍速；异步QLocalSocket+单槽共享内存，ACK前不复用，同帧RAW目标点/框/状态。
- Qt实时入口只读消费Foxglove ROS1原始点云与已部署节点state，严格匹配seq/秒/纳秒/frame_id，8帧/2秒缓存，空状态/超时清目标，显示实际automatic/manual模式；没有把新距离图链部署到板端。USB使用板端MJPEG，原生表单/本地预览/开始停止/完成后刷新会话，经显式`--joint-url`调用用户启动的本地服务；新增`joint_server.py`空闲启动不访问设备。旧录制后端改拒绝已有登记、独占新sid目录，异常也不覆盖旧joint/points，14项回归通过。写worker强隔离/真实设备链未验证。
- Web默认正式距离图结果适配，服务`--analysis`显式注册已完成结果；RAW米制框/同帧状态与算法建议分开，支持疑似区间采用及撤销。修旧meta/算法跨帧回写、加载旧帧、关闭后采用、跨会话草稿和坐标单位问题。真实浏览器f105核对g0_t0002/0.44m，采用来源保留、保存与3D共帧通过；草稿只写本轮独立测试store，没有写原始会话或既有GT。
- `runtime_replay.py`结束后生成`analysis.json`，三份账本SHA封存并绑定meta/points/config/source，导出逐帧RAW框、来源行、状态与疑似区间。核心47文件SHA保持、未调阈值；386前后完整tracking/rule差异0。串行386/780各处理全部帧、0丢弃、消费序列复算差异0，C#对两段全部原始/XYZ/目标SHA零容差。386为376 unknown+10低姿态未分类，780全部unknown，无疑似区间；不宣称真实跌倒效果。
- 最终测试：核心772、运行时13、共享契约4、Web84/server8、联合录制14、原生集成3通过，Python均-B -W error；原生含500条seek队列、同帧ACK SHA、模拟Foxglove自动锁定/空状态/错时间/超时、模拟录制开始停止及完成。最终原生与真实解码结果在`native_final/`，780独立NumPy差分在DIFFERENTIAL780。串行单次事件链P95 24.189/32.340ms，含读取/审计/显示/JSON/IO循环81.616/89.072ms，原G1/G2失败保持；非板端或设备端到端。
- 用户要求的OpenCode附件审查已跑三轮，实际opencode-go/gpt-6-luna#low、全部工具deny、0工具事件；区间中段不可见已修，NaN行错位首轮意见经代码/自检及修后审查确认误报；最终异步管道版未发现新具体缺陷。属于静态审核，不是审核方独立复跑。证据[evidence/2026-10-25_fall_integration/](evidence/2026-10-25_fall_integration/)，入口[Qt应用](../console_v2/app/README.md)、[Web](../pc_apps/annotator_v2/README.md)、[运行时](RANGE_RUNTIME.md)。
- 45份meta/points前后SHA保持、三个junction目标保持、原R2 exe SHA保持3029aaea…1708f。全树43128文件为区间非原子基线，另有修改前定向源码清单；相机文件未入本轮前清单，不声称54文件全量前后证明。未Git写、部署/真实采集/训练/模型下载/HR-09或驱动网络修改。Windows桌面PIN锁屏阻止追加原生手动点击检查，自动原生联测与应用内截图已完成，未尝试解锁。
- 当前仅本地开发版闭环，完整项目没有宣告完成：真实自动模式/联合录制/物理同步、人体与真实跌倒GT、无空场启动、性能、R2干净环境/真正冷机/旧启动异常和完整UI时序、发行/API兼容仍有缺口，confirmed保持关闭。Qt窗口已启动；Web预览使用127.0.0.1:8932，正式GT仍写annotator_v2默认独立store，历史测试草稿不作为GT。


## 最新：2026-10-25 ConsoleV2 以方便迭代为目标，统一开发入口已落地

- 用户补充重点为“控制台方便迭代”。产品按feature组织，Qt界面/渲染与C#用例分开，算法经适配器，旧API冻结、新能力走v2；不先搭插件框架或空工程。开发修改位置与当前能力边界见[DEVELOPMENT.md](console_v2/DEVELOPMENT.md)，不把产品规划当已实现。
- 已增加 `python -B -W error console_v2/dev.py build|check|run`：增量构建、目录运行、真实三帧差分与原生离线检查。日志每次独立存 `.tools/spike-evidence/dev/<id>`，从其他cwd启动实测通过；日常不publish、不改payload.zip或package-single已测exe。当前QML仍需增量构建重启，未实现热重载；R2未关闭项保持，未提前实现R3。
- 补当前服务的私有工作区报告根，移除历史evidence输出根；共享日志默认新私有目录、三个文件均独占创建。首跑AppData路径被C#拒绝的失败保留，固定到私有工作区后通过。最终check的三真帧×三模式零容差、4自检/4元数据反例/3参数反例、Qt原生自检/E2E通过，板端0。历史输出拒绝/命令记录竞争不覆盖通过，单文件exe SHA保持。
- OpenCode实际opencode-go/gpt-6-luna#low两次只读附件审核、0工具事件，首轮3项已修，修后未发现具体问题；非独立复跑。54份会话SHA/三个junction保持，R0—R2非忽略历史证据SHA保持；12张原已忽略PNG未入本轮前基线，单列不声称前后SHA证明。证据 [2026-10-25_console_v2_iteration](evidence/2026-10-25_console_v2_iteration/)；全树42889文件区间SHA在初稿/首跑后采集、非原子。未Git写、修改原始数据/旧控制台/设备/ML/驱动网络，未部署/采集/训练/下载模型。


## 最新：2026-10-25 ConsoleV2 R2 实测与 OpenCode 修正完成（完整门槛未宣告）

- 固定 Qml.Net0.11.0/WindowsBinaries0.11.0 的 .NET8 编译通过、实际加载失败，原生依赖 Qt5，按 ADR-001 选择 B（Qt6.5.3 C++ QML 宿主 + C# 服务），未用 C。新增只读 spike、可携 .NET8.0.426/GCC11.2/Qt 工具链及自包含单文件 exe；没有提前实现 R3—R9 业务或改旧 API。入口 [console_v2/README.md](../console_v2/README.md)，完整 [SPIKE.md](console_v2/SPIKE.md)。
- 指定 cap_20261018_110029 前三帧 stride28，XYZ/intensity/ring/timestamp 全字段及原始/5万/50万三模式逐帧 SHA 对 Python/NumPy 容差0通过；4项 C# 自检、4项畸形数据、3项参数拒绝及输出目录/覆盖拒绝通过。Qt 每次提交深拷贝，动态组三帧循环；50万是明确标识的合成平铺压力。映射前检查容量/三帧连续范围，内置 GUI 前后缀记账及布局正反例检查在24个最终原生进程中均通过。
- 当前最终包24轮，50万动态三轮133.97/132.65/131.75 FPS；5万最低168.82 FPS。GUI drain活动区间P99最高2.217ms，仅为回调内采样点之间的活动时间，尾段进入后续区间；完整outer-notify按帧UI预算NOT_RUN。10次新进程首帧P95 730.99ms、首次Qt解包1839.95ms；整组启动P95 1792.20ms/max1839.95ms。未清OS/QML/驱动缓存，真正全冷NOT_RUN；前一版8.683s启动异常（payload复核/解包约8.115s）保留，三次同缓存0.591–0.614s未复现，原因UNKNOWN，不宣称修复。
- exe 96,298,082B，Qt payload590文件/75,373,138B，正式运行PATH仅System32，DPR1/1.5/2原生PNG逐张检查布局通过。当前无VS/无SDK/无Qt的独立干净系统或VM NOT_RUN，不用本机依赖隔离冒称；包未签名/完整发行许可证与产品流程属R9。54份会话文件、11份受查旧源码、142份R0/R1机器证据SHA及三个junction保持；旧Python11项和四套JS/真实旧HTTP流式E2E通过，板端调用0。
- 用户指定OpenCode只读审核已跑四次，实际均opencode-go/gpt-6-luna#low、0工具事件。修正启动字段/UI摘要/参数验证、GUI活动前缀记账/映射前边界；第四次确认第三次唯一计时表述意见已解决，属于静态附件审核，未独立复跑。证据 [2026-10-24_console_v2_r2](evidence/2026-10-24_console_v2_r2/)（阶段24日开始、25日收尾）：RESULTS/FINAL、corrected_gui原始24轮、校验与四次审核；旧两版测量保留不混算。
- R2路线B已具可运行证据，完整通过未宣告。下一步补独立干净系统/真正冷机，处理旧启动异常及完整帧UI计时边界；之后R3数据层，不绕过R2门写业务。1GB首帧/1×零丢帧/seek/API Golden与人体/物理效果NOT_RUN/UNKNOWN。没有Git写、旧控制台/原始数据/历史evidence修改、部署/设备/采集/训练/模型下载/驱动网络变更；SDK首用生成未信任开发证书的副作用已记录，后续禁自动生成。


## 最新：2026-10-25 点云标注台 v2 首版完成（annotator_v2）

- 按规范十～十五节新建 `pc_apps/annotator_v2/`：React+TS strict+Three.js，2D 俯瞰+3D+时间轴，Pointer Events 显式工具模式，Worker 解码，LRU 帧缓存+代次防过期，gt_annotate/2 原子保存，算法适配入口（可禁用、显式采用）。运行：`python pc_apps/annotator_v2/server.py` → http://127.0.0.1:8902/（先 `npm run build`）。测试：`npm test`（73）+ `python -B -W error -m unittest test_server`（7）。
- 浏览器端到端 + 性能实测通过（指针→重绘 0.2ms、逐帧 0.1–0.7ms、播放无积压）；9 条交互反例中 7 条浏览器实测、反例 3/6 由单测覆盖。两个实测发现的 bug（stamp_nanosec 亚秒丢失、首存版本判定）已修并回归。证据 `docs/evidence/2026-10-25_annotator_v2/`；架构与修改入口见 `pc_apps/annotator_v2/ARCHITECTURE.md`。
- 旧 gt_annotator R1 与旧 gt_store 未动。标注内容的人体/动作语义仍 UNKNOWN（工具不判定真值）。8902 服务器仍在运行（重启：`python pc_apps/annotator_v2/server.py`）。


## 最新：2026-10-24 2D深度形状旁路首轮完成（规则未接入）

- 已补四个真实快照的点云/相机/距离图交互查看，证据`docs/evidence/2026-10-24_range_shape_view/`；126帧复算与旁路账本差异0，浏览器切换核验通过。仅展示，无识别或报警行为改变。

- 新增core/range_shape.py与tools/range_shape_shadow.py；详见[运行与字段说明](RANGE_SHAPE_SHADOW.md)。复用W1/W2当前目标来源行，输出2D形状、邻接无回波、边界和组件分布及连续变化比；不改目标、关联、规则或生产默认。完整/遮挡/人体语义保持UNKNOWN。
- docs/evidence/2026-10-24_range_shape_shadow/：386/780各基线+三轮，269/355帧可计算，原输出及描述子重跑差异0；独立120因果前缀一致，跳过真实f104后f105历史重开。46份原core SHA保持。新增旁路三轮P95约2.63—2.95ms（全部非预热帧），仅有目标帧约2.67—3.30ms；事件链加旁路P95约28.91—36.19ms，不含审计/显示/IO/发布，原性能门槛未通过状态保留。
- 126帧仅非因果探索：112帧有形状且0帧触表边，入画仍有44—103像素的局部目标；未触边不能放行完整度，未将任何新信号接入跌倒门限。核心全量771及最终定向10/入口3/原运行时13通过（有重叠），均-B -W error；3.8仅新增4文件语法通过，原本地3.8目录缺失，实际兼容运行NOT_RUN。
- 首轮计划1—3已完成，下一步分析质量信号的反例，再单因素接入；不以报警减少当收益。人体/跌倒/物理同步/板端仍UNKNOWN，f360及原G1/G2问题保留。无真实会话拟合、训练、采集、设备或Git写操作。


## 最新：2026-10-24 工作区数据清理（唯一点云数据为 data/sessions）

- 用户要求清理开发产生的多余点云与无用大文件，“只保留点云数据库里面的会话”。先出清单（path/bytes/sha256）再删：仓库未跟踪副产物 160,932 文件 / 86.293 GB，data 非会话 438 文件 / 42.918 GB（逐文件 SHA256）；两批 0 missing、0 size mismatch、0 error。工作区 153.0 GB → 23.84 GB（.git 5.0 GB 未动）。
- 删除：docs/**/evidence 的 jsonl/npz/npy/bin/打包 zip/exe、_archive 旧备份、console 构建产物、human_fusion_lab_next/pointset 研究点集、tmp；data/downloads 数据集压缩包（留 DOWNLOAD/REQUEST/manifest，含 URL+sha256 可重下）、data/leveled 配平产物（留 gt_store_backup 与 README_REGENERATION.md）。
- 保留：data/sessions 24 目录 6.80 GB（22 个有 meta 的会话 points.bin 与 meta 帧计数×stride 全一致；cap_20261017_141348 原缺 meta）、data/registration、pc_apps/human_replay/gt_store 标注、ML/models 1.4 GB、源码/文档正文/人工资料。captures 三个 junction 与目标均在，sessions 未写入。
- 证据 docs/evidence/2026-10-24_data_cleanup/（SUMMARY.md、ITEMS/DELETED/DATA_DELETED.jsonl、脚本、check_sessions.py）；human_capture Python 69 项与 capture_lib.test.js 33 项通过。不在 data/sessions 内的旧会话逐帧转储不可再生，已写明。未 commit/push/clean，未部署/采集/训练/下权重。

## 最新：2026-10-24 显式逐帧运行时、源节奏回放与同款动态页（本地完成，性能未过）

- 新增`core/range_runtime.py`及`pc_apps/range_fall/runtime_replay.py`，当前packed帧串起原W1/W2、FeatureExtractor、FallStateMachine；生产默认保持旧链。复用size-1 latest队列，单worker、完整覆盖账本和实际消费序列复核；无未来检测、无补点、无确认。时钟/来源变化停用背景，缺前缀不重新臆定空场；跳过输入帧显式重开规则连续观测段，不累积低位/下降证据。
- 同一`replay_template.html`动态接收；服务只绑定127.0.0.1，服务/浏览器各最多240帧，暂停/历史选择保留当前帧，跳帧只渲染。浏览器实测暂停源帧60、缓存继续到110后仍保持60，恢复到119，2884点绿框/1.13m中位高度；无同源相机如实显示缺失。当前有限离线会话地址`http://127.0.0.1:61100/`，重启方式与离线文件见[运行说明](RANGE_RUNTIME.md)；本地进程身份记在证据HTTP_CHECK。
- 证据`docs/evidence/2026-10-24_range_runtime/`：全帧386/780各三轮与旧绑定W2/来源归属/规则新增差异0，纯推理SHA保持c8ad205a…/3b165209…，120因果前缀逐值相同。1×源节奏386处理384/384/383、丢2/2/3；780处理778/778/778、各丢2；全部实际消费序列重放一致。386第三轮跳过309后相对全帧有2帧W2/11帧规则派生差异，不能当改进；220ms落后120帧处理76/丢44，完整记账。
- 正式三轮PC事件链P95：386 24.741/24.236/23.041ms，780 28.682/28.992/30.754ms；含来源核验/显示/JSON/IO/本地发布循环分别79.712/75.412/79.426与77.071/77.551/81.500ms。源节奏发布帧龄P95分别79.345/82.553/81.605与71.796/71.293/71.835ms，仅本地回放时钟。背景初始化首轮281.472ms导致50/51覆盖；第三轮frame308输出IO162.179ms导致309覆盖。详细阶段/预热/n/P50/P95/P99/max见PERFORMANCE；原G1c<10、G2<15及候选PC20ms未过，G1a原PASS/G1b5.448% FAIL保留。
- 单因素显示抽样由结构化三列排序改为字节记录去重，首次来源行与固定种子抽样逐点相同，120帧显示P95 41.680→14.988ms；386/780完整显示账本与优化前完全相同。未改几何/合并/关联门、原W1/W2 38项源码/测试SHA；来源核验保留，逐行Python类型检查仍为CPU热点，另有已定位输出IO尾延迟。
- 最终核心762（含range52）、新入口7、JS17，既有审计26/展示15通过，Python均-B -W error。实际本地3.8.10/1.17.4测试52+7与386/780完整CLI通过；测量/状态最大数值差8.88e-15。780 f716已拒绝组合的两项刚体诊断跨NumPy差0.008672/0.134862m，原W2的3.8完整运行同样复现且纯推理与新3.8逐帧相同；完整数值一致性仍记FAIL，不隐藏为全字段通过。CHECKS分列，原始失败日志保留。
- 没有对会话执行RANSAC、站姿或模型拟合；完整回归中的既有合成地面夹具单列。无设备/部署/采集/训练/权重/ML/Git写操作，数据/junction/历史证据不变。f360语义UNRESOLVED；人体/身份/真实跌倒/浴室/物理同步/设备端到端/新链ARM性能UNKNOWN，confirmed关闭。独立软件阶段完成，剩余为CPU与IO尾延迟优化、诊断数值稳定性及外部GT/物理同步/板端实测，不自动采集或部署。

## 最新：2026-10-24 最终界面目标已固定，同款展示已接已审计W2

- 用户指定`2026-10-23_single_person_fall_compare/index.html`为最终展示形态：左点云绿框、右相机、下高度曲线/状态/时间轴及报警联动。新增独立`pc_apps/range_fall/replay_compare.py`与`replay_template.html`，直接消费已保存样例或同源已审计W2/规则账本，不运行拟合、背景、跟踪或规则更新。说明`docs/RANGE_REPLAY_VIEW.md`；生产默认未接入。
- 新版`docs/evidence/2026-10-24_range_replay_view/complete/saved126/index.html`保留原126帧样例的112帧绿框、23个疑似帧及逐帧点/框/指标/状态，核验原CHECKS冻结SHA；非因果和来源行缺失明确保留，不冒认为因果评测。同目录causal386/causal780为已审计因果W2页（两段无相机，如实降级），120因果前缀一致；1,530,598个目标来源行计数匹配，38个既有W1/W2源码/测试和纯推理SHA保持。
- 修相机过期/加载错误与同图延迟回调、失锁未知/空测量、未知高度不画零、跨目标/代次/时钟/断档曲线分段、源时间轴和播放截止补偿、报警分段与断档色条。0.20s仅画面新鲜度预算，不是同步门槛。预览为同源数据绘图，非浏览器截图；浏览器file协议受限，未绕过。
- 新增15项Python/14项JS、既有range45/显示helper9/旧页面7通过；Python均`-B -W error`。本地3.8.10/1.17.4新增15项及126/386完整导出通过，显示数据与3.12逐值一致。首轮旧预览慢102.269s，定位7条含NaN屏幕坐标的网格线，独立预览加拒绝守卫及回归；初轮日志/部分输出/中断记录保留，最终CHECKS在complete/。
- 原G1/G2未通过、f360语义UNRESOLVED；人体/身份/跌倒/浴室/物理同步/新链板端UNKNOWN。本轮未拟合、未改原始数据/历史证据、ML、设备或Git，也未改W1/W2和旧生成器/模板；旧生成器外部清理及其它任务日志完整保留。展示契约已可复用，后续沿此形态推进运行时与CPU尾延迟，不能用页面效果翻绿原门槛。

## 最新：2026-10-23 W2与同步审计已合并为独立离线实验入口

- 合并任务“开始跌倒检测借鉴开发”的同步工具与本会话P0/W2，在同一工作树新增`tools/range_experiment.py`、26项测试及`docs/RANGE_EXPERIMENTS.md`。复核五源/标定/地面/provenance/配置/完整源码清单，缺项或源码变化标STALE；复算W1当前组件与W2互斥来源并集，既有规则只吃同帧实测目标，预测不带实测特征。没有新采样器、HMM、站姿或模型拟合；生产默认未接入。
- 386/780共1,551,691实测轨来源行守恒，无重复/外来/非法输出；120帧推理/来源/规则因果前缀相同。新跑386纯推理SHA保持`c8ad205a9b51c9f61a54f27c481e1e95fae59ffa26c356380a32e5f11bc64250`，780保持既有摘要；38个既有W1/W2源码/测试及同步工具SHA不变。规则386为unknown376/低姿态未分类10，780无同源地面全部unknown，不能算零误报或效果通过。
- 215952仅只读源审计，51雷达/69相机帧，points完整71,310,848B；原joint的failed和下载错误保留。2,546,816原始行=1,890,889有效+620,722零近拒绝+35,205重复回波；decode重复与输出造点分列。两次输出逐字节相同，重查UNCHANGED。缺双路锚，物理同步与实际采样丢帧UNKNOWN，不人为指定空场前缀或运行该段W2。
- 新增26/同步11/核心755/capture69/联合11均`-B -W error`通过；本地3.8.10/1.17.4运行新增26/同步11与实际386帧CLI通过，来源账本相同、规则最大差1.11e-15，非ARM。首次3.8隔离CLI工具导入失败已修且保留日志，清单缺项回归已补。最终证据`docs/evidence/2026-10-23_range_sync_integration/complete/CHECKS.json`，命令/失败/前件在父目录。
- 原G1a PASS，G1b/G1c及G2原15ms、候选PC20ms仍未稳定过；本轮审计不替代三轮性能实验。f360语义UNRESOLVED；人体点级/身份/倒地/浴室/物理同步/新链板端UNKNOWN。无Git写操作、数据或历史证据修改、设备操作、模型拟合/训练/下载或ML写入。独立合并开发已完成；下一步CPU尾延迟及独立锚/GT，停止重复核查外部缺口。期间其他任务新增下节单会话对比页及状态/日志，完整保留，不归本轮认领。

## 最新：2026-10-23 单会话“点云绿框 + 相机”对比页（离线展示）

- 新增 `pc_apps/range_fall/`（`session_compare.py` + `template.html` + `test_session_compare.py` + `test_page.js` + `README.md`），对 `data/sessions/cap_20261023_221125` 生成单页离线对比：左侧 192×256 标定点云（绿点+绿框 = 单个被跟踪目标），右侧相机最近帧，底部高度曲线/逐帧状态色条/报警区/时间轴，报警条在 `suspected` 帧变红。页面纯静态（无 CDN/three.js），可直接双击打开。
- 链路全部复用既有实现：`core.range_image.ScanGrid` → 离线逐射线 p98 背景 + `range_denoise` → `range_components` → `core.range_tracker.RangeTracker`（同一 track `g0_t0001`）→ `rebuild_candidate` → `core.features.FeatureExtractor` + `core.baseline.StanceBaselineCollector` + `core.fall_state.FallStateMachine`；未新增检测算法。地面由本会话点云 RANSAC 拟合（设备高 1.309 m、内点残差中位 12.6 mm、`physical_verified=false`）。
- 结果：单人绿框 112/126 帧（0.21–11.71 s）；`low_posture_unclassified` 4.87 s 起、`suspected` 6.43–8.71 s（23 帧，`measured_descent`+`sustained_low_posture`+`lying_pose_supported`）、`recovering` 9.33 s 起；`confirmed` 关闭、`events=[]`。自动站立基线未建成（进入后位置/高度不满足 3 s 稳定门），站立段显示 `unknown（未建立站立基线）`，不影响 `suspected`。相机 126 帧按接收时刻配对（|dt| 中位 23.7 ms、最大 69 ms，无硬件同步/无外参，故不投影点云）。
- 测试：新增 16 项 Python（`-B -W error`，含真实会话端到端）与 7 项页面 JS（`node test_page.js`）通过，页面脚本 `node --check` 通过，核心 755 项既有套件 `-B -W error` 通过。产物 `docs/evidence/2026-10-23_single_person_fall_compare/`（`index.html` + `data/frames.js` 4.6 MB + 123 张相机帧 + `PREVIEW.png` + `SUMMARY.json` + `FRAMES.jsonl` + `GROUND.json` + `README.md`）。
- 边界：背景非因果（生产 W1 仍要求显式空场前缀，本页不能替代）；无人工真值，人体语义/跌倒真值/召回误报/目标域/物理资格/板端性能 `UNKNOWN`；`suspected` 不是 `confirmed`。未部署、未采集、未训练、未改生产默认与数据/junction，无 Git 写操作。以下保留此前阶段状态。

## 独立工具：2026-10-23 联合录制离线同步审计

- 新增 `tools/sync_audit.py` 与说明 `docs/SYNC_AUDIT.md`，独立 CLI、无生产调用者；不改 W1/W2、纸飞机/单人框展示、控制台或采集流程。沿用 `LiDAR秒=视频秒+offset_s`，绑定五份源文件/锚文件/工具 SHA，保留自动建议、显式采用、来源与不确定度、双路原始锚及 fit/check 残差。文件/时钟/偏移改变后旧审计 STALE，不覆盖旧工件。
- 11项新增回归、capture69/联合录制11均 `-B -W error` 通过，新增工具/测试通过Python3.8语法解析。既有215952会话51雷达帧/69相机帧全量审计两次逐字节相同，重查UNCHANGED，JPEG首尾/索引字节范围通过；不是完整图像解码或物理同步通过。合成锚CLI验证参考时钟变更失效，不能作为该会话真值。
- 真实会话缺双路锚，偏移/实际采样丢帧/物理误差保持 UNKNOWN；提取器自报零丢帧另列，不能替代实际采样统计。证据 `docs/evidence/2026-10-23_sync_audit/verified/`，早期运行保留父目录。没有部署、采集、设备访问、模型或Git写操作。主线G1/G2未通过及后续计划仍以下节为准。

## 最新：2026-10-23 P0已诊断修补、P1显式离线W2已实现（G1/G2未通过）

- 完成原生192×256的P0逐行归因、同源ground/背景cache绑定、指标直接测试及三轮独立进程细分/无细分计时。开工五个W1源码与历史最终SHA一致；修后386帧全部保存数组/来源/组件/旧指标逐值保持，新序列化账本SHA `c7ad4134b09088505b5bfce229aabd31ac9745bdf95d065cd6b66ea92781d4b4`。
- f360旧2263=主片旧2100+其他存活121+去噪拒41+背景未知1（row34145前缀仅4观测）；主片新增21、未覆盖163。分散度121/2221、未覆盖163/2263、union2221/2263分别报告，语义尾部UNRESOLVED。历史merge扩张分清79总点数/67参考外新增行，不改既有规则。
- 新增range_tracker/range_features与replay_range_tracking，仅显式`--frontend range_v1`离线。复用测量几何/保守支撑组合；因果ray/空间关联、一对一及竞争unknown、三观测出生、预测空来源/特征、时间/绑定重置、无地面高度unknown/PCA退化。生产节点/配置/页面未接入，未写ML。
- 386/780各三轮确定，120帧因果前缀及无旧参考纯推理SHA一致；f360按f359实测支撑归组当前组件23+17共2308行=2221旧+87参考外，没有补造回波或按旧参考挑121行。独立XYZ/组件/特征审计1551691实测轨来源行通过，人体归属未知。
- 旧参考代理258帧中256有目标99.2248%，诊断组件行数加权交集99.9512%，f372/373未达97%全帧门。780的730非预热帧：W1有组件378/无352，W2有目标355/空375，软件输出有到无16次；完整性不算效果通过。
- G1a2402.5点PASS；G1b5.448% FAIL；G1c最终8.934/8.934/12.882ms仍未稳定<10。W1+W2含特征P95：386为23.521/18.952/22.025ms，780为27.600/21.895/23.771ms，原G2<15及候选PC≤20均未稳定过，更早慢轮保留，负载归因未解。板端30ms候选未运行。
- 核心755/capture69/标定2全部`-B -W error`通过；本地3.8.10/NumPy1.17.4定向45及386整段通过，最大差8.88e-15，非ARM。初次竞争回归和3.8相对路径摘要失败均修复、日志保留。证据`docs/evidence/2026-10-23_range_p0_w2/verified/{G1,G2}_DISPOSITION.json`；基线/逐行账本/失败在父目录，说明`docs/RANGE_TRACKING_W2.md`。
- 本会话未改data/junction/历史证据、ML/或设备，无Git写操作/部署/采集/拟合/训练/下权重/HR-09。真人身份/人体点级/倒地/浴室/物理资格/板端性能UNKNOWN。独立离线开发完成；下一步是CPU尾延迟归因和独立目标/身份/事件证据，不重复核查缺失GT。收尾发现其他会话追加了状态/日志及fetch下载修复，已保留并合并本节，范围外变化另列。

## 最新：2026-10-23 联合录制下载被代理/IDM 接管修复

- `cap_20261023_215952` 默认系统代理下载 points.bin 返回 HTTP 204/0B，设备直连返回 HTTP 200/71,310,848B；用户截图同时出现 IDM 重复下载框。原保存路径正确，`captures/remote` junction 解析为 `data/sessions`，不是协议或自动定位目录失效。
- `pc_apps/human_replay/fetch.py` 的控制面、HEAD、文件流统一用私有无代理 opener，并记录非200、长度不符与网络错误；不改系统代理/IDM设置。现有 dist/console_passthrough.ini 指向仓内源码，联合录制每次 runpy 加载新 fetch；回页面板已缓存模块时重开控制台生效，无需重打包。
- 已仅新增原会话缺失的 points.bin，51帧/71,310,848B/SHA256 `d4f7cc881c614af3ceeaf9ab81040833d4a9fdb049f49d7bc7b5d5340b9742c5`；本地meta与板端逐字节一致，原相机/索引/meta/joint失败记录均保持。板端登记未改；历史joint.json仍记录原失败，恢复结果另存证据RECOVERY.json。
- fetch15/联合录制11/控制台Python9与JS24/回放JS46通过，Python均`-B -W error`；当前运行8901本地目录/完整文件端到端SHA相同，真实51帧逐帧解码、69帧JPEG索引检查通过。证据 `docs/evidence/2026-10-23_joint_download/`，含全工作树含未跟踪文件基线、代理对照、恢复、回放和源码SHA。未采集/部署/启停板端或修改网络设置，无Git写操作。

## 最新：2026-10-23 外部跌倒项目借鉴精读（分析与验证）

- 新增 `docs/REFERENCE_ADOPTION_2026-10-23.md`，六仓库210个参考文件与远端提交逐份匹配。优先借同步审计、采样质量记录与隔离对照；现有地面/背景/秒制/人员隔离多已覆盖，不另建体素链或固定帧状态机。
- 修正调研：lcfall的min_hits是点计数且背景已NumPy；48为消息数。teguh逐帧p1可能抵消目标下降且预处理选参纳入测试分布；fusion为19类且主动躺下默认末姿态存在错标；RadmoX的3s是报警后维持；mmfall离线判定使用未来帧，不能据少正例断言更稳。
- 最终63项`-B -W error`通过，386帧全部历史共同字段逐值相同。10个新增诊断字段使当前完整账本SHA为`c7ad4134b09088505b5bfce229aabd31ac9745bdf95d065cd6b66ea92781d4b4`，两次当前回放一致；首次历史SHA断言失败保留。期间5个W1源码/测试出现本会话之外变更，来源UNKNOWN、保留不回滚；最终重跑盘点的378个现有源码文本SHA稳定，详`docs/evidence/2026-10-23_reference_adoption/CHECKS.json`。
- 本轮只写分析/记录/机器核对产物，未执行P0/W2开发，未改生产算法/配置/ML/数据/设备，未训练或部署。继续既有执行计划，不能将本轮共同字段对照或参考项目成绩当G1通过或人体效果；目标域与新链板端UNKNOWN。以下保留此前阶段状态，范围外源码进度不由本轮认领。

## 最新：2026-10-23 倒地执行计划与开工提示词修订（仅文档）

- 已完善 `docs/FALL_DETECTION_EXECUTION_PLAN_2026-10-23.md` 与 `docs/FALL_DETECTION_AI_PROMPT_2026-10-23.md`：保留原G1<10ms/G2<15ms，20/30ms仅候选整链预算；f360明确21 added/163 removed=121其他存活+42未存活，新增UNRESOLVED处置，未开展逐行归因或性能优化。
- 补跨帧source_rows不能当身份、缺测/地面/PCA/低姿态/因果秒制、候选复核不能测recall、事件匹配与FA暴露分母；不写ML、不默认拟合或连设备；缺真值不阻断独立软件，不新增人工审批。
- 本轮定向22项 `-B -W error` 通过，386帧完整CLI回放账本SHA仍 `6cb7da753dee47e6beb9685005ab624381cfc290ebd6e29f26cdb3dd257281b1`；468个已盘点源码文本SHA保持，8个本地文档链接通过。首次临时目录权限失败日志保留，工作区TEMP/TMP重跑通过。证据 `docs/evidence/2026-10-23_fall_plan_revision/verified/CHECKS.json`。
- 未实现P0/P1算法改动、未新增三轮性能证据，原G1尾部/延迟仍FAIL，目标域/新链板端效果UNKNOWN。下一步按修订提示词先做P0诊断和绑定/指标修补，再做显式离线W2；现有生产/现场版本不变。

## 最新：2026-10-23 W1 距离图前端离线实现（G1 未全过，未部署）

- 新增 `core/range_image.py`、`range_background.py`、`range_denoise.py`、`range_components.py` 与 `scripts/replay_range_frontend.py`；独立离线入口，显式前50帧开发空场前缀，逐射线中位/MAD、深度支撑去噪、8邻域分量与来源行，保守3D合并仅显式选项。节点、页面、控制台与默认生产配置未接入新路径，现场版本仍如下节。
- 修正规划前提：既有驱动方向表为192×256，非192×240等角网格；ring内仰角随列变化。386帧14,361,073个非零点按表唯一匹配、无碰撞，az/el最大误差0.0100043°/0.0100059°。旧近似投影每帧碰撞4对不同射线并丢34–36非零点；历史证据不改。点时间float32约15.625ms量化，不据7–8个存储值认定真实扫描档位。
- 386帧全数组/来源/分量逐行重建通过，range误差0；3次重复完整账本SHA均 `6cb7da753dee47e6beb9685005ab624381cfc290ebd6e29f26cdb3dd257281b1`，120帧因果前缀一致，本地隔离Python3.8.10/NumPy1.17.4的386帧账本完全一致。780帧完整运行，50预热/730 ready；22会话目录卡中20份可读中间帧、1缺meta、1缺points，保留缺失。
- 仅工程诊断：258个旧实测锁定参考帧中，最佳交集分量点数中位2402.5；前端总旧行保留率中位97.0892%，主分量96.8497%；旧行分散度中位0.2165%、P95 0.6976%、最坏f360为5.4480%。该帧两片最近8.3088cm，大于6cm合并门，不强行并集；合并消融收益小且67个参考帧成员扩张，默认关闭。旧参考非人体GT、最佳交集选择不是新目标检测器。
- **G1尚未通过**：最终串行3轮PC前端P95为15.911/19.307/15.829ms，未稳定低于10ms；写压缩数组的运行另列P95 15.039ms。早期单次8.99ms不作达标依据；最坏分散度也超5%。保留全部失败与逐阶段计时，下一步定位decode/内存开销，并以时序证据处理分裂，不能靠放宽合并门消掉失败。
- 核心732/capture69/标定2及本地3.8定向22项全部`-B -W error`通过；初次旧NumPy NaN比较警告失败已修并保留日志。旧完整感知链386帧SHA仍 `6aa6629066956d9949e4188d8c31b1ea69ed6214d0b4a112b1c8924359a21017`。说明 `docs/RANGE_FRONTEND_W1.md`，证据 `docs/evidence/2026-10-23_range_frontend/`。未改既有数据/junction/历史证据/设备，无部署、采集、训练、下载权重、HR-09或Git写操作；人体/跌倒效果、物理安装资格与板端性能UNKNOWN。
- 全文件SHA扫描另检测到范围外的`pc_apps/bathroom_demo/range_pipeline.py`由118cc0e2…变为01ebbcf4…，写入来源UNKNOWN，本会话未编辑/回滚它，也不将其纳入W1验证；首次完整性断言因此失败的日志保留。主线src/webui/console/replay既有源码仍保持。

## 最新：2026-10-23 总控制台集成与板端几何影子上线

- 用户先要求继续集成，随后明确“部署几何影子模式”。桌面总控制台EXE与分发ZIP已更新；“人体开发回放”接最新秒制几何，显示高度/倾角/速度/候选，原点集、跟踪、区域与状态保留。386帧×2变体×2坐标1544组旧API字段逐值相同，源码/冻结EXE/桌面目标自检及真实浏览器通过。原文件已备份，现有passthrough与快捷方式不改。
- 板端已发布 `60ce5d467478863c` / page `d8f87458b2f3` / run `20261023T035039Z_1500a566`。同一纯NumPy几何内核通过显式manifest开关加载，只追加state.event_geometry_shadow；无GRU/权重，不改原正式事件/持久化，confirmed关闭。用户从“板端与平台→实时锁定”可见新版本和“秒制几何影子”；当前核验时自动搜索、影子UNKNOWN，不能推断现场无人或零误报。
- 本地核心710/ML136/页面22、最终定向5及板端3.8.10/NumPy1.17.4原生5项通过。原生386帧旧发布/新关/新开原算法完整SHA相同33509fbe…，影子与PC最大差2.44e-12。最终原生离线测试循环（含校验/序列化）P95 88.377→89.215ms，非现场端到端性能。114项manifest/HTTP包字节/运行版本核对通过；核验至4729帧约8分钟，worker/postprocess错误0、重启0、队列累计丢帧0，场景/时长有限。
- 原驱动PID/启动时间/配置、boot、profile与会话登记SHA保持，前后录制false；只按原控制器重启人体node/capture/http，无新采集/训练/网络改动/Git写操作。旧95ebb0d9现场版与第一份未启用候选均保留，未触发回滚。旧板端临时测试xyz SHA异常已拒用，重建新副本与原记录一致后才验证；原临时文件不改，原因UNKNOWN。
- 操作说明 `docs/EVENT_GEOMETRY_SHADOW.md`；证据 `docs/evidence/2026-10-23_console_event_integration/`、`docs/evidence/2026-10-23_event_geometry_shadow/`。本次软件集成与几何影子发布已完成；真实事件真值、长时负例和训练模型效果仍待数据验证，人体/物理效果保持UNKNOWN。以下是此前阶段记录，当前现场运行版本以上节为准。

## 此前状态：blocked（2026-10-23，真实输入缺失）

- 连续3轮核查同一实质缺口：既有21份metaSHA未变、无新增完整会话、data/annotations不存在、data与ML/data无fall_events_v1。软件开发与数值/回放证据保留，整体目标未完成；缺独立IFW人员/事件/同步真值和长时负例，无法继续M3/M4及目标域M5评测，现场/原生板端工作也不能由本地夹具代替。
- 已通过目标工具将状态设为blocked，停止自动重复核查。恢复需要现存独立真值资料路径或新的现场数据；不会编造标签、将公开/合成分数替代目标域效果。最后核对 `docs/evidence/2026-10-23_fall_remaining_inputs_recheck3/RECHECK.json`。本轮没有算法/模型/原始数据/设备改动，未重复运行既有通过测试。

## 最新：2026-10-23 剩余里程碑与真实输入核对

- 按总计划重新核查M3–M6和事件指标；软件接口/本地兼容通过不足以完成目标。当前 `data/sessions/` 22个目录，21个meta声明总时长461.483696s，均无人编号、human_annotations均为空、无视频/时钟字段；`cap_20261017_141348`缺meta，保持原样。不能把约7.69分钟未标注数据算作已确认负例暴露。
- data与ML/data的JSON中未找到fall_events_v1；data/annotations不存在。工作区排除下载/历史生成证据/依赖后的3个视频，来源文档明确为点云跟踪渲染，不能作为独立视频真值。当前缺独立目标域人员/事件/时钟和长时真值，无法继续真实M3/M4/M5成绩；M6还需现场板端执行安排。公开集/合成/随机分数均不能填补此证据。
- 本轮只读输入核对，既有11个记录源码/文档SHA在更新本记录前匹配；相关标注/事件测试和一次既有解析合成CLI评测复跑通过，评测JSON逐值相同，非新效果结果。证据 `docs/evidence/2026-10-23_fall_remaining_inputs/INPUT_AUDIT.json`；无算法/模型/数据/设备改动。目标仍active，本次为进入真实输入阻塞的第1次连续核对；需要现存独立真值资料的位置或新的现场数据，不能靠再加接口解决。

## 最新：2026-10-23 事件GRU离线接口与数值兼容核对

- 新增 `ML/src/event_model_numpy.py` / `train_event_model.py`，8项地面相对实测特征+8个mask、秒制因果GRU和显式几何门控/纯时序模式；人员/代次/标定切换、断档、缺测打断上下文。未训练夹具强制禁止候选，confirmed关闭。旧RF/MIL类AST保持，通过factory接同一原始回放入口。
- 事件缓存补首次接触/可信度/时钟不确定度；正例仅开始到接触，负例仅明确非跌倒动作，未知/边界/0.5s预热不计算损失，所有事件保留audit。人员划分互斥、缓存SHA与重复检查；只有train数组用于监督/归一化，人员身份仅元数据声明。默认CLI只预检，显式拟合分支未执行、优化器/收敛/模型质量未验证，M5尚未完成。
- 最终ML136/核心705/capture69/标定2项-B -W error通过；解析合成账本→注释→缓存→CLI预检接通（train4正/9负帧，仅软件例）。512步、4次重置对PyTorch数值参考在本地3.12/NumPy1.26和3.8.10/NumPy1.17.4均通过，最大概率差1.11e-16，纯NumPy端未导入torch；另验证float32导出1e-6容差，非ARM/板端性能。
- IFW原始386帧新随机初始化旁路253帧诊断分数、旧MIL249窗口；两者开关感知完整SHA均6aa6629066956d9949e4188d8c31b1ea69ed6214d0b4a112b1c8924359a21017，514生产路径SHA保持。未训练0候选由状态禁止发报，不能当效果/误报成绩。说明 `ML/docs/fall_event_model_20261023.md`，证据 `docs/evidence/2026-10-23_fall_event_model/verified/` 与CHECKS.json。
- 本轮0优化器更新，无训练/部署/采集/下权重/HR-09/Git写操作。仍缺独立IFW事件真值、长时日常、真实拟合后的冻结模型对照和原生板端，目标域效果/物理资格/板端性能UNKNOWN；待现有真值输入可定位后推进，不把随机夹具当作模型实验完成。

## 最新：2026-10-23 显式事前参考接入，默认逐帧行为保持

- 新增 `ML/src/urfall_scene_reference.py`，绑定源/目标 ZIP 与时间表 SHA、相机、栅格、来源帧、共同时间/安装声明和地面候选。必须源前缀（含不确定度）严格早于目标；同一录制、缺时序、错参数、损坏栅格或地面未达原门限拒绝。声明仅为 metadata_declared，物理资格 false，不把片段编号/ZIP日期当共同时间证据。
- `urfall_raw_depth.py --scene-reference` 可在首帧使用已有地面/背景，指定无效参考时不回退；未指定时保持原路径。批量 `--scene-references` 要求每段自己的参考，缺失单列失败并保留分母。逐帧新增实际binding，兼容核对器支持新旧账本。地面数值参数复用同一常量，门限未改。
- 解析合成端到端：事前空场与0.1s开始下降的目标片段分开录制；外部参考40/40帧有目标、首帧76点、0.7s候选；片内预热无候选。重复包SHA相同，6帧前缀逐值一致；不是人体效果。外部参考40帧2510点在本地3.8.10/NumPy1.17.4核对通过，最大差1.42e-14，非ARM/板端性能。
- 真实70段11936帧默认路径重跑，所有原字段逐值相同、目标点缓存SHA逐份相同，仍28/30参考窗命中、1/40日常触发。现有UR时间表没有共同绝对时钟/空场资格，不为fall-10/fall-22编造真实参考；没有提高真实成绩。IFW原始386帧整链输出保持。
- ML123/核心705/capture69/标定2项 -B -W error通过；514生产路径SHA保持。说明 `ML/docs/fall_scene_reference_20261023.md`，证据 `docs/evidence/2026-10-23_fall_scene_reference/`。未部署/采集/训练/下权重/开HR-09或Git写操作，既有数据/junction/历史证据不改。目标域独立事件/长时真值、物理资格、模型对照和原生板端验证仍未完成，已询问现有真值文件路径，继续保留UNKNOWN。

## 最新：2026-10-23 原始深度全量链与测量连续性修复

- 完成 UR Fall 70 段原始 PNG16 的下载/CRC/SHA与全帧解码。新增 68 段 2,233,370,776 B 位于 `data/downloads/urfall_depth_20261023_v1/`，既有数据不改。`urfall_raw_depth.py` 提供显式标称内参、秒制预热、地面/背景、来源像素、组件与实测关联；`evaluate_urfall_raw.py` 推理完成后才读作者标签，全 30/40 分母保留。名义 f=580 来自原论文，主点/畸变未逐台核实，物理资格 false。
- 原始默认地面输入（下方40%）仅29/70地面通过、3859/11936帧有目标，参考窗11/30命中、日常0/40触发；零触发伴随大量无输入，不能当低误报。仅将地面拟合输入换为底部四分之一、验证门限不变后，62/70地面通过、8716/11936帧有目标，25/30+1/40。默认参数保留，变体由 `--ground-start-fraction .75` 显式选择，生产配置不动。
- 定位并修复 `fall_geometry.py` 的测量损失：主轴未知只遮蔽角度，保留高度/速度；近期2s高位参照不被下降中的直立帧覆盖；真实中间高度可提供过程证据；已建立低位后，角度缺测但实测高度/跨度仍低时维持保持。真实缺测、反向姿态、高度超界或绑定变化仍打断相应证据，未缩短0.3s保持/放宽高度下降门限。预计算特征不冒称角度证据。
- 同一点集的两因素消融：原25/30+1/40；仅高度过程26/30+1/40；仅低位保持27/30+1/40；合并28/30+1/40，最终重新跑完70段原始链确认。作者H/D/P40当前29/30+2/40（ADL-32/33），保留相对旧内核0/40的退化。两种表示均为开发对照，不能写成独立人员/精确事件/IFW192S召回。
- 保留失败：fall-10的初始人体被背景相减削掉，fall-22过渡从0.1s开始而预热至0.3s；不是把原始可见事件改称不可观测或从分母删除。原始唯一日常触发ADL-23的具体动作未知；ADL-37后20张深度没有时间戳，逐帧UNKNOWN。采集协议补充冻结地面/背景或无人前缀、动作前后文≥30s，并保留失败尝试。
- 最终ML119项 -B -W error 通过；本轮核心705/capture69/标定2通过且514个既有生产路径SHA保持。最终IFW192S原始386帧旁路开关完整SHA均6aa6629066956d9949e4188d8c31b1ea69ed6214d0b4a112b1c8924359a21017；最终90帧因果前缀逐值一致。fall-01的160帧138166点来源重建与核对图为下方40%诊断条件，不混接为最终变体指标。
- `check_fall_geometry_compat.py` 在本地隔离Python3.8.10/NumPy1.17.4重放386帧IFW目标点和160帧原始深度目标点，状态/事件均一致，最大数值差分别2.89e-12、4.07e-13；不是ARM/ROS原生或板端实时性能。缓存增加标注代码SHA，并验证角度mask不打断高度连续段。
- 说明 `ML/docs/urfall_raw_depth_20261023.md`；证据 `docs/evidence/2026-10-23_urfall_raw_depth/`，最终结果在 `verified/`，源码前件、逐帧消融、失败与下载均保留。未部署/采集/训练/下权重、未开HR-09或Git写操作。M2原始软件链已有全量证据，但逐台内参/物理资格、人体点级真值、M3/M4独立IFW事件与20h日常、M5时序模型对照和M6原生板端仍未完成；当前data/下未发现事件标注目录，真实效果保持UNKNOWN。下一步针对前缀/背景缺口与困难负例继续离线研究，再进入目标域模型对照。

## 最新：2026-10-23 秒制几何旁路与独立事件评测

- 用户要求开始开发，并明确允许联网查资料和下载资源。本轮本地实现，未部署/采集/训练/下载权重或开启 HR-09。
- 已修计划与协议：主指标是全部 confirmed 真值事件的端到端召回；observable 子集仅诊断，几何阈值不决定分母。缺下降的 Falling 不改负例，首次失败与重采都保留；20 h 长时任务单独排期，同步偏移须有双路可定位证据。
- 几何诊断修复跨时间断档假 OK、只看首个低姿态及坏输入问题，真实 LaserAct 30 条重跑仍 26 NEVER_UPRIGHT / 4 OK。新增 `ML/src/fall_geometry.py`、`replay_fall_geometry.py`、`prepare_fall_events.py`、`evaluate_fall_events.py`：显式地面和秒制因果下降/低位保持/恢复，全帧 NaN+mask/连续段缓存、SHA/时钟绑定，独立的一对一事件评测、重复/及时召回/负例小时/UNKNOWN 覆盖与人员分层。旧模型候选接口保持。
- 最终 ML 106、核心 705、capture 69、calibration 2 项 `-B -W error` 通过；真实 386 帧旁路开关完整输出 SHA 均 `6aa6629066956d9949e4188d8c31b1ea69ed6214d0b4a112b1c8924359a21017`，128 UNKNOWN / 256 upright / 2 transition、无候选，不是零误报证明。514 个既有 src/webui/pc_apps/tools 文件 SHA 保持；新代码通过 Python 3.8 语法检查，未板端原生验证。合成事件→缓存→CLI 评测端到端通过，重复缓存 SHA 相同。
- 官方 UR Fall 下载 75 文件共 64,405,496 B 到 `data/downloads/urfall_20261023_v1/`，含特征、70 份同步表、预选 fall-01/adl-01 深度 ZIP（CRC/16位灰度头通过）。`urfall_geometry_proxy.py` 固定规则使用作者 H/D/P40：11,916 个同步帧、11,544 特征行；30 fall 中 29 条姿态过渡参考窗命中，40 ADL 中 0 条触发。不是原始深度/独立人员/IFW192S 效果；标签及可能含未来参照的 HHmaxRatio 不作为输入。
- 失败保留：adl-37 有 20 行缺时间，首次严格运行拒绝，后续逐行 UNKNOWN；fall-21 低位仅剩 0.233 s，不足 0.3 s 保持，保留漏检与 low_hold_pending。初次/最终代理候选时刻一致，未按结果调参。说明 `ML/docs/fall_geometry_20261023.md`；证据 `docs/evidence/2026-10-23_fall_event_geometry/`，最终产物在 final_checks / final_synthetic_e2e。
- **尚未完成**：M2 原始深度内参/地面/点集提取验证，M3/M4 独立人员 IFW192S 真实事件与长时真值、M5 时序模型训练对照、M6 板端原生运行。IFW192S 效果、物理有效性、新链板端性能保持 UNKNOWN。下一步继续原始深度适配与输入差异，再决定学习表示。

## 最新：2026-10-23 历史开发路线补入雷达树

- 按用户要求回查10-10至10-22的当前日志、旧只读归档和研究说明，将44条已有尝试/设计挂入输入、获取跟踪、几何姿态、动作模型、跌倒候选、板端性能六个节点；每条写尝试、结果、停止原因与来源。更新桌面原HTML与 `docs/diagrams/雷达数据流-完整路线与卡点.html`，历史清单为 `docs/diagrams/radar_flow_history.json`。
- 纳入最新事件输入审计与数据闸门/标注计划，修正8/14为Falling标签片段触发而非跌倒事件召回；纳入已发布旧几何链的板端性能退化，不将早期4Hz冒充当前版本。可靠事件识别仍未完成，IFW192S效果与ML候选原生板端性能UNKNOWN。
- 82项ML回归-B -W error通过，浏览器端到端六组展开、44条历史记录与Markov/ROI/准入闸门可见性验证通过，JS语法通过。证据 `docs/evidence/2026-10-23_radar_flow_history/`，含前版HTML、来源与产物SHA、日志及页面证据。本轮只改图和记录，未操作数据/设备/模型或Git写操作。

## 最新：2026-10-22 跌倒数据总计划与准入闸门落地

- 新增 [FALL_DATA_PLAN.md](FALL_DATA_PLAN.md)：数据来源（自采为唯一验收来源，公开集只做开发，合成只做预训练）、处理链、事件级观测口径、文件级代码改动、M0–M6 里程碑与闸门；配套 [FALL_CAPTURE_PROTOCOL.md](FALL_CAPTURE_PROTOCOL.md) 给出 ≥10 人 / ≥60 事件 / ≥20 h 日常的采集协议、动作清单与采后 QA。
- 新增 `ML/src/fall_dataset_gate.py`：几何准入闸门（直立 ≤30°、倒地 ≥65° 且垂直跨度 ≤1.10 m、下降过程须被真实采样、断档不跨），输出 `OK / NEVER_UPRIGHT / NEVER_LOW / EVENT_IN_GAP / TOO_SHORT`。在 LaserAct 30 条真实 Falling 上复核为 **NEVER_UPRIGHT 26 / OK 4**，与本轮人工分析一致。
- 新增 `ML/src/fall_annotation.py`：`fall_events_v1` 事件级标注（起止/落地点/类型/可信度/可观测/时钟偏移），含校验、秒制事件窗口与 CLI；标注落在 `data/annotations/<session>.json`。
- 口径写死：召回分母只算可观测事件、不可观测单列；误报按小时；人员隔离划分预注册；时间用秒不用帧；观测质量进特征不补零。ML 82 项 `-B -W error` 通过。
- 未改生产代码/配置/模型/阈值，未部署/采集/训练/下载，无 Git 写操作；IFW192S 真实效果、物理有效性与板端性能仍 UNKNOWN。

## 最新：2026-10-22 完整雷达路线树与点子分支

- 已更新桌面 `雷达数据流-ROS到跟踪开始.html`，仓库同版为 `docs/diagrams/雷达数据流-完整路线与卡点.html`。保留原17步折叠细节，扩展几何/动作/跌倒候选路线及各实验停止位置；新增浏览器本地保存、JSON导入导出的点子分支，不改事实结论。
- 最终卡点仍为人体语义/有效观测、真实人员泛化及目标域效果与板端实时验证缺口；未把运行器通过解释为可靠识别完成，confirmed关闭。54项ML测试通过，页面新增/刷新保留/安全文本/删除端到端检查通过；新证据 `docs/evidence/2026-10-22_radar_flow_tree/`。本轮只改图和记录，未训练/下载/部署/采集或改生产配置。

## 最新：2026-10-22 跌倒正例输入归属：多数 Falling 片段不含下降过程

- 按「先查输入损失」重建公开 person 包逐帧账本（2341 段 × 每帧，Velodyne/Cepton 各一份，整包 SHA `2c2229a9…` 两次全量读取核对）。新入口 `ML/src/fall_observation_ledger.py`、`ML/src/analyse_fall_observations.py`。
- 姿态指标（主轴夹角 ≤30° 为直立；夹角 ≥65° 且该帧垂直跨度 ≤1.10 m 为在地面）先对照验证：Standing 100% 直立/0% 低姿态（各片中位 7.3°）、Stumbling 100%/4%（8.2°）、Bowing 100%/0%（7.6°）、Sit_Down 70.6%/7.8%（32.3°）、Lying 0%/100%（87.3°）；12 个 session 的 Standing 中位 2.0–10.5°。跨度判据不可省：双人互动类 `Cheers` 37 段裁剪横跨两人，不加判据会 100% 误判为低姿态。
- 关键结果：Velodyne 30 条 Falling 中 **26 条（87%）整段无直立帧**、100% 有卧姿（这 26 条整片最大垂直跨度仅 0.38–1.07 m，站立同包 1.56–1.69 m），仅 4 条含连续「直立→卧倒」（跨度 1.08–1.68 m）；**测试 14 条中只有 `S07A09T02` 一条有直立帧，也正是主实验检出的那一条**。Cepton 同向（0.172 vs Lying 0、Standing 1）。因此上一轮「检出 8/14」实际测的是卧姿外观，不是跌倒事件；唯一误触发是 Lying 与此一致。同 session 对照：`S12A09T01`（Falling 漏检）夹角 78.5–82.0° 恒定 → 0.087，`S12A20T02`（Lying 误触发）85.2–87.3° 恒定 → 0.994。
- 两条无有效窗口性质不同：`S06A09T03` 前 8 帧含 54.5°→84.5° 的真实下降后半段，是被 10 帧下限挡掉；`S09A09T01` 第一帧已 76.0°，任何下限都无事件可看。零帧来自作者裁剪（三路同时丢），本地无全场景点云，「原始雷达是否仍看到人体」保持 UNKNOWN。
- 因此评测协议需先改（正例=含可观测下降的事件窗口），第 2 步几何+时序链的验证集换成含下降过程的片段（公开集仅 4 条，合成集 451 条），第 3 步独立人员数据优先级提高。新增 20 项回归，ML 54 项 `-B -W error` 通过。证据 `docs/evidence/2026-10-22_fall_observation_ledger/`，说明 `ML/docs/fall_observation_20261022.md`。未改生产代码/配置/模型/阈值，未部署/采集/训练/下载，无 Git 写操作；IFW192S 真实效果、物理有效性、板端性能仍 UNKNOWN。

## 最新：2026-10-22 跌倒训练三项消融均无人员泛化收益

- 审查P2已修：`validate_fall_mil.py`复用候选运行器校验模型清单/权重SHA，按显式schema构窗，拒绝不支持的上下文和空校验。39项ML测试通过；原对照及3变体共20份权重、每变体33,894个训练侧留出窗口重校验通过，0.2/0.5/0.8阈值判断一致；有序P01特征矩阵SHA确认不再走旧公式。原模型/清单SHA全部不变，未重训/重测官方测试人员/部署/采集。新证据 `docs/evidence/2026-10-22_fall_schema_fix/`；历史审查证据保留只读。

- 仅用 LaserAct 官方训练5人1430序列做LOPO，未重测官方测试人员。连续三窗正例监督检出3/16、负片段触发4/1403；仅动态63维0/16、3/1403；六段有序114维3/16、4/1403，均未替换原模型。原bag-max对照重跑3/16、4/1403，5份数值权重SHA逐份复现。
- 新增训练 `bag_sustained`、`motion_only` 消融与显式 `sequence_ordered_xyz_v1` 训练/流式schema；无效帧断窗，默认旧schema不改。37项ML/705核心/69capture测试通过，三个变体均完成386帧原始整链回放，249就绪窗口且完整输出SHA一致。464个既有生产路径SHA保持。
- 证据 `docs/evidence/2026-10-22_fall_sustained/`；研究说明 `ML/docs/fall_training_ablation_20261022.md`。本轮仍为开发集探索，不是独立最终验证；可靠跌倒识别尚未完成，IFW192S真实效果UNKNOWN。下一步检验更充分的时间表示与独立人员数据，部署/采集继续关闭。

## 最新：2026-10-22 跌倒候选链与真实人员留出：可靠识别尚未完成

- 用户要求持续开发直到跌倒识别完成，并已明确授权“允许公开数据下载和本地训练；不部署、不采集”。当前新增工作只在 PC 离线进行，不改变现场版本或 confirmed。
- 二分类候选运行器已接通身份/代际/标定、因果缓存、事件去重与恢复，模型/配置 SHA 绑定事件；支持纯 NumPy RF 和弱监督 MIL。原整段模型滑窗明显退化，新增短窗 RF 误报较多，MIL 使用整段 bag-max 监督，未把每个正序列窗口强写为跌倒帧。
- 已完成合成集 900 序列/65,473 帧原包重建与原父动作目录 5 折：固定 30 帧旧模型事件检出349/451、非跌倒触发0/449；积累上下文探索447/451、0/449；专门短窗RF437/451、112/449；MIL450/451、12/449。以上不是人员隔离或真人/IFW192S效果，动画谱系/逐帧起点仍UNKNOWN；各失败版本保留，没有自动采用模型。
- LaserAct完整person包4,602,081,280B，作者SHA `2c2229a9…`通过，位于 `data/downloads/fall_recognition_20261022/laseract_person_r2.tar`。Velodyne主实验MIL检出8/14条Falling，非跌倒触发1/889可观测片段；2条正例无法形成窗口、另4条未触发。RF固定候选规则0/14。主模型人员差异P04=2/5、P05=6/6、P06=0/2、P09=0/1，不能用99%总体accuracy称完成。
- 后续同事件跨视图探索：Cepton6/14、2/886非跌倒触发；Livox正确三包因果聚合后7/14、1/893。Livox单包路径连续有效帧最多2帧，首次因无有效正例训练停止，失败保留；已修正包→扫描模式适配并记录原始跨度/时间，非新增独立人员/事件成绩。
- 训练5人内部LOPO仅3/16正例检出；21组预设规则均未满足本次研究设定的逐人负片段触发预算，输出NO_SUPPORTED_RULE，未发布校准规则，也未放宽测试阈值。该研究预算不是项目验收门；可靠识别未完成的主要证据是漏检、人员泛化不足和缺失观测。
- ML34/核心705/capture69均-B -W error通过，多个候选对原始386帧整链回放，完整result/baseline SHA一致（`6aa66290…`），最小10帧上下文249就绪窗口；生产点集/跟踪/区域/姿态/跌倒状态与旧模型保持。新证据 `docs/evidence/2026-10-22_fall_candidate/`、说明 `ML/docs/fall_recognition_20261022.md`。所有部分包、失败和旧权重保留；未部署、采集、改设备/生产核心/confirmed或Git写操作。IFW192S真实跌倒、物理标定、原生板端性能持续UNKNOWN，不能宣称总体目标完成。

## 最新：2026-10-22 人体点集接口与坐标缺口

- 接续“继续设计开发”，新增 `ML/src/human_pointset.py`、`prepare_human_pointset.py`、`replay_human_pointset.py` 与测试：显式关节→LiDAR 刚体变换、逐帧包络裁剪/原始行账本、256 点固定 seed 采样、仅实测锁定目标的 30 帧因果缓存。非法/预测/换身份代际标定/时间断档清空，不用整场景填补空裁剪。
- 先固定四环境首位受试者的 A01/A12/A27，共 12 序列/3,564 帧，直接恒等坐标裁剪全部 0 点。现有 GT 与 LiDAR 不可直接混用坐标，真实外参未核实；未生成训练缓存。prepare 要求有 SHA 绑定证据的显式已核实外参声明，且任何帧不足 10 点阻止整份缓存发布；软件绑定不等于物理标定认证。
- ML 19 项测试全部 `-B -W error` 通过。真实 cap_20261018_110029 原始文件完整 386 帧对照回放，258 帧实测目标/229 个可推理窗口；加入点集旁路前后完整 result/baseline SHA 相同（`6aa66290…`）。用冻结整场景 v2 fold0 只验证接口，不把输出当有效动作或报告准确率。
- 证据 `docs/evidence/2026-10-22_human_pointset/`，说明 `ML/docs/human_pointset_20261022.md`。下一步先解决外参/单位/帧绑定，再做 GT 裁剪 oracle 消融与无 GT 输入差异；E04 已观察，后续是探索性复测。环境几何依赖仍是假设，跨环境时人员同时变化，不能写成唯一因果解释。
- 未启动新实验训练/模型数据下载，未改生产核心/现场版本/confirmed、未部署采集或 Git 写操作。IFW192S 动作/跌倒、人体点级 GT、传感器对齐与板端性能均 UNKNOWN。

## 最新：2026-10-22 深度 v2、跨环境塌缩与多环境训练

- 先修正上一轮未收敛的深度基线：登记后只改每帧 64→256 点、固定 10→40 轮。E01 人员 5 折窗口 accuracy 24.10%→89.22%（macro-F1 0.8915），序列聚合 31.85%→95.56%（0.9557），五次留出 90.47/89.85/84.29/90.60/90.88%，固定末轮不选轮；同轮 RF 为 63.28%/65.93%。提升来自点/训练预算，结构未变。
- 冻结 v2 跨环境推理：E02 11.14%/11.48%、E03 4.61%/4.07%、E04 3.95%/4.07%（随机 3.70%），E03/E04 分别只输出 3/2 个类别。冻结 RF 在 E03/E04 为 15.82%/17.04%、10.78%/10.37%，退化较轻。同房间 95.56% 主要来自环境几何，不能当动作能力或上线依据。
- 多环境训练 E01+E02+E03（30 人/21,870 窗口/24 轮）→E04 仍只有窗口 4.01%/序列 3.70%（训练集自测 95.74%/97.53%）；同协议 RF →E04 14.49%/15.19%（原 10.78%/10.37%）。新增 2 环境/5.3 GB/160,380 帧没有解决整场景 XYZ 的跨房间迁移；下一步先做人体点集与尺度/背景归一化。
- 新取得 E03/E04（2,706,265,418 B SHA `5eded03b…`；2,637,307,802 B SHA `a053da6b…`，各 80,460 成员 CRC 通过）。E04 首次下载被 runner 崩溃中断，旧文件保留、完整包在 `e04_r1/`。
- 变长序列实现：短序列单窗口、批量补零按最后有效帧预测，20 帧 MoMo 样本验证补零批与单条差 5.5e-10；14 项 ML 测试 `-B -W error` 通过。标签置换对照因双射无效已标注，独立随机标签对照 3.1–4.5%，未见串折泄漏。
- 证据 `docs/evidence/2026-10-22_deep_lidar_v2/`，说明 `ML/docs/deep_lidar_v2_20261022.md`；模型 `ML/models/deep_lidar_20261022_v2/`、`deep_lidar_multi_20261022_v1/`、`rf_multi_20261022_v1/`（旧模型保留）。未部署/采集/改生产核心或现场版本/confirmed/驱动网络，未 Git 写操作；IFW192S 动作/跌倒、点级 GT、跨传感器轴对齐与板端性能仍 UNKNOWN。

## 最新：2026-10-22 因果窗口训练、E02独立测试与本地RF候选

- 点云预览补充：已从原始ZIP按SHA核对E01/S01、S02与E02/S11、S15的A12深蹲，选取各环境整段聚合正确/错误各1段，生成可旋转/播放的真实点云与30帧窗口概率对照。4段共124显示帧，108份冻结窗口预测，显示每10帧采样、每帧至多600原始行、量化误差≤0.000501原始坐标单位；不是总体成绩或逐帧GT。浏览器切换/暖机/播放至末帧/概率更新核对通过、无console error/warn，8项ML回归-B -W error通过。生成入口ML/src/preview_public_lidar.py、public_lidar_preview.html；证据docs/evidence/2026-10-22_lidar_preview/。没有重训或改数据/旧模型。

- 已完成10/20/30/60帧窗口RF与原完整序列RF的人员5折对照，参数/XYZ特征不变，重叠窗口同人同折。主要30帧：首窗口accuracy63.33%→66.67%；全时段窗口61.39%→63.28%，macro-F1=0.6265；序列概率聚合69.26%→65.93%（macro-F1=0.6518），退化保留。窗口仅继承序列动作标签，未冒充逐帧动作/跌倒GT。四种窗口配置与权重先冻结，再取得E02，不根据E02换窗口或调参。
- E01 S01–S10与E02 S11–S20各270序列/80,190帧；E02原始LiDAR+关节共80,460成员CRC全部通过，HTTP Range/磁盘/逐成员SHA留存，派生ZIP SHA44c6c8024fa2a11805c240abe2e4f14aff8f480933089c2e991cd9721bb9cefc。E01→E02主要30帧窗口accuracy=35.78%、macro-F1=0.3193，序列聚合37.41%/0.3382；原完整训练模型对应30.77%/0.2982、36.30%/0.3328，直接完整序列35.19%/0.3305。环境与人员共同变化，泛化退化明显；E02未参与本轮训练/选型，E03/E04保留。
- NumPy RF导出与因果缓存已实现，身份/代际/选择/标定/时间epoch改变、断档或非法输入清历史；8项ML/705核心/69capture测试均-B -W error通过。30帧全部E01留出/E02窗口、阈值边界、重载与原始回放类别一致、概率误差≤2.23e-16。纯运行模块无sklearn/joblib依赖，3.8语法通过；原生板端3.8/NumPy1.17执行仍UNKNOWN。
- cap_20261018_110029原始文件386帧完整链+只读模型旁路8次回放，229预测/次，完整几何result/baseline SHA与基线一致；30帧连续目标暖机3.006秒。PC三轮推理P95 0.375–0.544ms，加入模型的读文件/解码/整链P95 24.577–36.054ms，基线24.906–41.399ms；负载波动明显，不声称整链提速或板端实时。目标域20段4,425帧原始文件SHA/时间结构核对，另1段meta的47帧缺points.bin；21段human_annotations均空，历史对象GT不移绑。
- 新模型ML/models/causal_lidar_20261022_v2/，失败v1保留；证据docs/evidence/2026-10-22_causal_lidar/；研究说明及复现命令ML/docs/causal_lidar_20261022.md、causal_lidar_reproduce.ps1，下一步已更新。未改生产核心/现场版本/confirmed、未部署/采集/启停服务/驱动网络/Git写操作。IFW192S动作/真实跌倒、跨传感器轴对齐、人体/物理有效性、板端性能均UNKNOWN。

## 最新：2026-10-22 ML 下一步计划与前缀验证

- 已只读盘点当前21会话/4,472帧：无相邻动作标签文件。工作台9份选定非e2e GT文件SHA与manifest相符，历史对象记录为FURNITURE1520/BACKGROUND304/PERSON546；未发现结构化动作/姿态/跌倒字段，且对应源录制不在当前会话根目录，不能用于当前模型跌倒效果评估。范围与绑定缺口见 docs/evidence/2026-10-22_ml_next_steps/TARGET_LABEL_INVENTORY.json，未把对象类别升级为动作GT。
- 冻结首轮5折MM-Fi模型，270条序列全部按原留出人员对应模型做前缀推理：10/20/30/60/297帧的整段动作类别预测accuracy分别0.440741/0.603704/0.633333/0.662963/0.662963；宏F1分别0.427536/0.599619/0.628893/0.652071/0.653919。完整297帧预测与首轮逐条相同，未来扰动不影响前缀特征。这是提前预测完整动作类别，不是逐帧跌倒成绩，也未把帧数强行换算成秒。
- 下一步已写入 ML/docs/NEXT_STEPS.md：短窗口专门训练与完整序列基线对照 → 冻结E01后E02跨环境测试 → 与现存IFW192S录制绑定的独立标签/效果评估 → NumPy/Python3.8推理候选及本地整链性能。当前21会话缺动作GT不阻断前两项。本轮5项训练回归-B -W error通过，前缀回放1350次预测完成；没有新增训练/下载/设备操作或生产代码修改。

## 最新：2026-10-22 公开 LiDAR 数据离线训练（独立 ML 实验）

合成包补充核对：65,487 个 CSV 中有 14 个 `(1)` 同帧副本，均与对应原帧逐字节一致；实际模型输入为 65,473 帧，副本保留在原包、逐对 SHA 清单见 SYNTHETIC_EXCLUDED_NAMES.json。

- 用户明确要求下载核对后开始训练。本轮取回 MM-Fi E01 的 80,190 帧 LiDAR + 270 份关节标注（10 人/27 动作，80,460 成员 CRC 与原 ZIP 目录一致，逐成员 SHA 留存），及 Synthetic Fall 原包 673,216,404 B（作者 MD5/ZIP CRC 通过）。后者实际是 900 条/65,487 帧、451 fall/449 nonfall，非网页标称 1000×60。下载包位于 data/downloads/public_lidar_20261022/；未动已有会话和 junction。
- 两套 CPU 随机森林分开训练，仅以 XYZ 生成 114 维完整序列特征。MM-Fi 按受试者 5 折 accuracy=0.662963、macro-F1=0.653919；合成数据按 18 个父动作目录分组 5 折 accuracy=0.996667、macro-F1=0.996667。完整候选与各折模型位于 ML/models/public_lidar_20261022/{mmfi,synthetic}/，保存/重载预测一致，旧模型未替换。合成源底层动画谱系仍 UNKNOWN，目录隔离不能排除近重复。
- 新测试 5 项与既有适配器 6 项均 -B -W error；两套折模型和全量候选分别完成历史 388 个预提取目标帧、22 个连续窗口的离线模型回放。不是原始点云整链或板端性能测试；MM-Fi 仅一个环境的动作分类，合成标签是完整序列类别，没有 IFW192S 对应真值，现场人体/跌倒效果、物理有效性、板端推理性能仍 UNKNOWN。未部署/采集/修改现场版本、驱动网络或 confirmed；本轮不写核心和页面。
- 记录 ML/docs/public_lidar_20261022.md；机器证据 docs/evidence/2026-10-22_public_lidar_training/（下载/CRC/SHA、实际数据审计、逐序列留出、模型、回放、测试、环境与源码绑定）。首次编排管道 ResourceWarning 已记录、修复并单独复测。同期其他工作对 5 个核心/测试文件的改动单列保留，不归入本轮。后续应先做目标域带真值评估和跨环境比较，再决定模型路线；不以公开集高分作为上线依据。

## 最新：2026-10-22 板端识别链审查与数值/运行记录修复（本地）

- 共享特征入口拒绝非有限/不可解析高度，返回 invalid_height、不提交坏样本并打断连续计时；躺姿支撑分别校验宽度与顶高，拒绝 +inf 宽度/-inf 顶高，宽度损坏不再阻断有效顶高。全部三个消费者（板端核心、ReplayPipeline、current FallRuntime）复用共享修复。正常候选生成已有有限值门，数值缺陷由故障注入证明，未声称现场已触发。
- RunRecorder 修正窗口丢帧增量基点，跨窗延续上窗末值；保留压缩前基点/首计数及独立实际处理帧数，防止超过4096样本后漏计。用 frame_count/process_finish_s 去重缓存性能块，状态刷新不再重复计入旧帧耗时。回归反例旧实现7次统计应为2帧；4101次累计丢帧因边界/压缩只统计2051，修后4101，处理帧总数4102。窗口新增 queue_dropped_delta_base；首窗以首次有效计数为基点，窗口间假设同一节点累计计数不重置。延迟分位仍为有界保留样本统计。
- 修前字节副本上运行校正后的5项新增回归，8个失败断言/2个异常；修后核心705/capture69/calibration2/current19（全部-B -W error）、UI21/preview55通过。591真人完整记录、10合成场景完整记录+基线/特征/区域、386/780完整Pipeline+基线、386×两区域全部逐值不变，共15项完整对照。26核心/15入口SHA、输入绑定和Python3.8语法核对通过。
- 开发current已绑定本轮真实重跑 docs/evidence/2026-10-22_runtime_fall_audit/current；现场仍为已发布95ebb0d9b6d6abda，本轮未部署/连接设备/采集。全树40182路径基线扫描含非忽略未跟踪文件，扫描跨修改边界的3个生产源SHA由字节前件校正并标注。证据、前后失败日志、SOURCE_DIFF、PARITY、INTEGRATION、FINAL都在同名证据根。
- 最后合理性复查：门限/配置/ROI/confirmed资格不变；数值修复恢复既有拒绝契约，日志修复不改变识别输出，已有输入无新增功能回退。未进行板端新版本性能验证，不宣称加速；现场+79.2% P95退化原因、低位目标与背景可区分性仍待处理。人体语义/点级GT/真人跌倒效果/物理有效性仍UNKNOWN。未改data/junction、驱动网络或历史证据，未执行Git写操作；未训练/下载/HR-09。


## 最新：2026-10-22 现场软件上线与整段核验

- 已按持续开发至上线指令完成现场软件发布：release `95ebb0d9b6d6abda` / page `26d5ca935685`，运行 `20261021T154237Z_b0937eca`，页面 `http://192.168.31.58:8936/human_fall/`。标准包SHA `9ff94a7dbd2c484aa2d0f22b6dcb83cd8a4b19fdcdf25e841830abcfa4d205ed`；板端111条manifest核对通过，HTTP页面/两个JS与包字节相同，浏览器连接、版本、状态渲染核验通过且控制台无error/warn。旧RC15目录保留，实际未触发回滚。
- 板端Python3.8.10/NumPy1.17.4原生25项组合测试通过；386帧完整Pipeline预热后串行交替3轮，修后各轮输出确定，和PC最终结果全部字段在1e-9容差内一致。对实际RC15，跟踪/身份/代际/预测标志/跌倒状态逐帧不变，成员仅f363/365/366分别+36/+30/+40实测行；这是RC15对照，不混用前轮代码作基线。此前最终源码700/69/2/19、591真人/10场景/386两区域/780及包内591+10完整回归仍有效，本轮无生产源码或算法配置改动。
- 性能退化明确保留：板端固定386输入完整step pooled P95 30.920→55.413ms（+79.2%），max58.451→112.486ms，修后1008计时帧中1帧超过103.664ms输入间隔；不能推广PC压力优化成板端整链加速。现场启动以来812个完整窗口、235431处理帧、24410.789秒（约6.78小时）：窗口处理P95范围52.312–155.024ms，receive-to-finish P95范围62.082–224.222ms，单帧process max224.389ms。两个窗口P95超过100ms且发生丢弃，后续窗口恢复。队列累计0→43；窗口delta合计42漏掉1次跨窗边界，必须使用累计差43，不能报告全程零丢帧。此次异常无同窗调用级profile，原因UNKNOWN；后续优先解决实时性能与计数边界。
- 最终health通过、状态新鲜、worker healthy，node/capture/http启动后进程指纹保持；无Traceback/[ERROR]/FATAL日志命中。现场当前自动搜索/unselected、fall unknown、baseline idle、无当前实测目标的区域明确拒绝，不沿用RC15旧目标。现场没有人体GT，不能把未选目标解释为场景无人或误锁已根治。
- 驱动PID/启动时间/配置、boot、profile/三份几何SHA、26条sessions registry及无活动录制状态前后一致；未采集/改驱动网络/data/junction/Git写操作/训练/下载/HR-09，ROI继续关闭。原profile physical_verified/runtime_eligible仍false、confirmed关闭；软件已运行不代表物理有效、人体语义、点级GT或真人跌倒效果通过，这些持续UNKNOWN。走动297–394仍182点及f558区域拒绝等成员边界保持。
- 证据 `docs/evidence/2026-10-21_release_field_validation/`（跨日继续同一发布运行）：原生回放/性能、CUTOVER、FINAL_BOARD/DETAILS/SUMMARY、LIVE_WINDOW_ANALYSIS、FINAL_RELEASE_CHECK、最终health/status、页面截图/DOM/console及SHA。开发current继续指向已真实运行的gap_tail/final_runs/current；现场绑定是本次run，二者分开记录。下一步按TRACKING_NEXT_STEPS处理实测性能退化和低位背景可区分性，不据上线抹去算法/人体边界。

以下是此前阶段记录；当前现场版本与性能结论以上节为准。


## 最新：2026-10-21 全点间隙核查尾部优化

- 共享`support_composition._verified_gap`保留全部实测点与原距离/0.25m门；当两片都超过128点时，按最长轴递归划分为至多64点的空间块，批量计算AABB距离下界，跳过不可能改善已知上界的块（含等值块）。小片继续原路径。无策略阈值/配置/ROI修改，无采样补点。空间块额外存储为线性规模，距离临时块仍受限；理论最坏计算仍可能二次，不能声称硬实时上界。
- 保留的实验：单轴排序在30000×30000点斜面仍约382ms；第一版空间分块在8000×8000重复点仍约832ms，加入等值下界剪枝后实验约11ms。最终独立压力运行：30000×30000斜面12.782s→176.5ms、重复点14.995s→50.9ms，精确距离逐值相同；修后tracemalloc新增峰值约2.05MB（不含输入，不是进程内存）。这些是固定合成输入单次测量，非场景P95或板端性能。
- 最终完整回归：591真人完整state/snapshot/区域/事件，10场景全部字段及完整基线/特征/区域，386×orientation/partition完整记录，386/780完整Pipeline+baseline均逐值不变；原因码和历史也相同。独立59点簇/非成员混入/组合非并集违规0，先前低位背景冲突、真人f558区域拒绝和780 f755原因码均保持。新增暴力距离/重复点/坐标排列/行排列/分块保全/0.25m及nextafter边界回归，核心700/capture69/calibration2/current19全部-B -W error，UI21/55、包内Python3.8语法通过。
- PC整链串行预热后交替3轮P50 12.041→12.994ms、P95 23.673→24.970ms（观察值+5.5%），各轮P95前26.42/15.08/15.26ms、后26.23/25.17/14.58ms，波动显著。profile显示本386输入新大点集分支调用0次；不把压力核查收益推广成整链提速，也不据此归因所有整链差异。板端实时性继续UNKNOWN。
- current已更新到`docs/evidence/2026-10-21_gap_tail/final_runs/current`，15入口/26核心绑定和current19项通过。新本地候选release `95ebb0d9b6d6abda`/page `26d5ca935685`，111 manifest条目，tar SHA `9ff94a7dbd2c484aa2d0f22b6dcb83cd8a4b19fdcdf25e841830abcfa4d205ed`；重复构建/manifest/3.8语法通过，包内591+10场景11次回放再次与最终工作树逐值相同。上一候选保留，不混用新旧核心SHA。
- 证据`docs/evidence/2026-10-21_gap_tail/`（原源码/前件、5输入重新核SHA、失败/中间计算变体、暴力核查测试、初版及final_runs完整回归、PARITY、KERNEL_FINAL、TIMING_SERIAL/profile、候选包/包内回放与绑定）。持续上线目标active，尚需目标板环境/真实开销与发布生命周期验证；本轮未连接板端/部署/采集，未动data/junction/驱动网络，未Git写操作/训练/下载/HR-09。人体语义/点级GT/真人跌倒/物理有效性与板端性能仍UNKNOWN。

## 最新补充：2026-10-21 背景碰撞核查与本地发布候选

- 接续持续开发至上线目标，未将本地回放完成当作上线完成。对走动f297被背景排除的109行核查：共21个冻结体素，93行所在体素在录制前50帧再次观测到，70行所在体素在50帧持续出现；同体素最近参考点距离≤0.01/0.03/0.05m的分别9/42/61行。原现场背景只有cell集合，原始2455095点未保留，到原背景点的真实最近距离仍UNKNOWN。录制前缀只是独立参考，不替换原背景、不作为在线新输入；不能据此保护全部旧支撑或把被扣行判成人体，未采用背景放宽。
- 已构建本地候选 `docs/evidence/2026-10-21_background_collision/release_candidate.tar`：release `c621597f50f31410`、page `26d5ca935685`，111个manifest条目，SHA `4b7b960cab5372886ccd5a47577e61e65b598754460661f621cf3fcc324a2475`；重复构建字节相同，全部manifest和包内Python3.8语法核验通过。源码来自本轮已验证工作树，没有改默认配置；包内默认v1解析后的获取/组合等完整参数与已测试v3相同。
- 已从解包目录实际导入core/node/region/decoder，逐模块核对来源。包内591真人全部state/snapshot/baseline_ack/event（含区域）与工作树完整逐值相同；10合成场景全部已有逐帧字段逐值相同，low/suspected首次时刻与掉锁行为保持。发布集成28项、bundle3项均-B -W error通过。它们是本地发布证据，不证明板端Python3.8/NumPy1.17运行性能或现场效果。
- 无新生产算法/配置修改；current仍绑定上一轮真实运行。证据 `docs/evidence/2026-10-21_background_collision/`（BASELINE、COLLISION逐行、PREFIX_CELL_POINTS、BUILD、候选tar/重复tar、PACKAGE_BINDING、11次包内回放、PACKAGE_PARITY、测试日志）。持续目标仍active；剩余：低位背景/成员可区分性、全点补核极限尾部成本、板端运行与发布生命周期。现场仍RC15，未部署/连接板端/采集，未改data/junction/驱动网络，未commit/训练/下载/开HR-09；人体/点级GT/真人跌倒/物理有效性/板端性能仍UNKNOWN。

## 最新：2026-10-21 成员完整性闭环

- **采用修复**：共享 `support_composition._fragment_gaps` 不再用采样最小距离这个上界证明断开。`connectivity/evaluate` 在采样超0.25 m时，用128×128距离块和AABB下界核查当前实测全点；采样已证明有边时保持原结果。门、配置、ROI关闭及历史资格不变，无补点。新增2项反例旧实现均失败，新实现与既有负例通过。固定块内存，最坏工作量仍随片对点数乘积增长，板端实时上界UNKNOWN。
- **成员变化**：591真人仅f232/550/553/558分别+102/+35/+36/+97实测行；780会话仅f517/752/754分别+195/+32/+90行，无移除。f232全点间隙0.124690 m、旧采样0.269194 m。真人f243全点0.464167 m、f312为0.349515 m，780会话f522为0.309902 m，继续拒绝；f244–247另片在历史分离后作为竞争来源，不能吞回旧支撑。
- **走动段根因与边界**：原1267行ReferenceBody/注入保持。f297高度门排除881行（其中470行在原注入后位于地面以下）；高度门后386行、主组件382，背景再扣109行后才形成182/95两片。全点间隙确为0.38654265 m，f298–394保持182点单片。分裂最早发生在背景阶段，是过滤后的真实缺面，不是已证明的原始传感器空洞。原模拟不含地面碰撞约束，不能当物理人体漏检证明；现证据不足以区分低位目标与冻结背景占格，未放宽高度/背景/连通门。
- **区域与下游**：f232恢复END_A/LOWER_A（23/36行支撑）；f243/246/247的END/LOWER缺支撑继续明确拒绝，全部按当前成员重算。f558+97行使主轴对地法向绝对余弦0.67908→0.34740，低于原0.6门，全部区域明确OUTSIDE_UPRIGHT_GROUND_CONTRACT；新增1帧区域不可用已保留。591真人完整基线/身份/跌倒状态不变。780完整ReplayPipeline的f755下降率0.347436→0.355985 m/s跨0.35门，仅原因码改变，低姿态状态/事件/基线不变；数值与历史并非逐值不变。
- **完整回归/current**：10场景low/suspected首次时刻、身份/事件、完整基线保持；20次配对完整区域回放的有效性变化仅共同前缀f232，动作段无新增有效性退化。场景成员除共同前缀f232外仅walking_25的f247+33；walking_20无变化。已知独立59点簇混入/非成员混入/非并集违规0。591/395/780账本每帧恰好1次历史提交，386 profile commit也恰好386次。386 current两变体目标/姿态/区域全值保持，仅f363/365间隙诊断改变；独立ReplayPipeline入口另f363/365/366+36/+30/+30行，入口不同不冒充等价。LATEST已指向本轮真实current，15入口/26核心SHA及Store/current19项通过。
- **测试/性能**：697核心/69capture/2calibration/19current全部-B -W error，UI21/55、核心Python3.8语法通过。PC同输入预热、串行交替3轮完整step P50 12.117→12.687 ms、P95 14.788→15.989 ms（+8.1%）。修后独立profile总5.423 s：snapshot3.549、历史analyze/commit0.316/0.265、采样排序0.189、组合0.344、全点补核0.00394 s/6次；累计值有嵌套不能相加。快照仍是主要成本，不能把整段增量全归排序/补核；绝对值不与上轮机器状态直接比较，不声称性能提升。
- **证据/下一步**：`docs/evidence/2026-10-21_member_completeness/`（源码前件、39040路径扫描及跨修改校正、5输入SHA、逐行去向/间隙/原参考过滤、完整配对回放、失败日志、串行性能与绑定）。区域支撑以REGION_CAUSES_VERIFIED.json为准，保留首次提取键名错误记录。下一步按TRACKING_NEXT_STEPS先研究低位背景冲突可区分证据，再处理性能尾部。人体语义/点级GT、真人跌倒效果、物理有效性和板端性能仍UNKNOWN。ROI关闭、现场仍RC15，未部署/采集/连接板端；未动data/junction/驱动网络/冻结配置，未commit/训练/下载/开HR-09。

以下为前次状态记录，本轮以本节为准。

更新：2026-10-21（三项审查缺陷已修复：ICP 累计变换、断开组合硬拒绝、首次截样前规范排序。695/69/2/19 项 Python 测试通过，591 真人/10 合成场景判定保持，386×两区域变体完整载荷不变；点集与区域变化已单列。开发 current 指向本次真实重跑；ROI 关闭。PC 串行 P95 本轮约 +10.7%，不声称性能提升，板端仍 UNKNOWN。现场仍 RC15，未部署。下一步见 TRACKING_NEXT_STEPS.md。）

## 当前：组合缺陷修复后继续检查成员完整性

- **实现与反例**：`support_composition.rigid_fit` 累计 moved→matches 的旋转和平移增量；`evaluate` 对不连通并集返回 `fragment_gap_exceeded`，不再把多个带锚点分量默认为同一观测；共享 `sample_points` 在前驱首次 768 点上限前按 XYZ 排序。新增 6 项回归，旧实现出现 7 个失败断言、修复后全部通过；三因素分别隔离计算，确认各自修掉对应反例。保持原配置字节和每帧一次历史提交。
- **完整回归**：核心 695、capture 69、calibration 2、current 19（全部 `-B -W error`），fall UI 21 / preview UI 55 JS 通过；修改核心的 Python 3.8 语法通过。591 帧真人的 track/ID/generation、完整 baseline、fall_status、observability 逐帧相同；10 合成场景 track/ID/baseline/fall/event 逐帧相同，low/suspected 首次时刻不变、全部无新增掉锁/事件。395 帧原失败走动段仍恢复，独立静态簇混入、非成员行混入、组合非并集均为 0。
- **明确的点集/区域变化**：真人 7 帧减少 34–102 个实测行（无新增）；第 232、243、246、247 帧 END/LOWER 区域有效性变化，区域总体 observed/reason 不变，但区域数值和历史统计并非逐值不变。走动合成段第 297–394 帧从原 277 点组合变成 182 点单片：原 0.3865 m 空隙过不了 0.25 m 门，普通关联仍连续；不能据此声称完整人体点集。另一会话 780 帧的 357 锁定帧缺失 P95=0、max≈3.73%，无新增掉锁/lost/ambiguous/ID、无低于有效最小点数帧。
- **current 与性能**：386 帧 orientation/partition 完整载荷与前次 round8_current 一致；LATEST 绑定 `docs/evidence/2026-10-21_fragment_roi_fix/current`，RUN 的 15 个入口来源与 26 个核心来源 SHA 已核对，Store 测试通过。同输入、预热、串行交替 3 轮 PC 完整 step：P50 23.98→24.95 ms（约 +4.0%）、P95 35.24→38.99 ms（约 +10.7%）；保留每轮值，首次与比较任务重叠的探索计时不作性能结论。新增排序成本与尾部负载仍需定位，不以此前 ROI 数字证明本次性能。
- **下一步**：[TRACKING_NEXT_STEPS.md](TRACKING_NEXT_STEPS.md)：先做连续窗口逐行去向/各片运动账本，再决定稀疏碎片策略；解释区域有效性变化，扩展已有负例，最后本地集成/热点性能。不开新的 ROI 调参循环，不放宽连通门凑回旧点数。
- **边界与证据**：未 commit/部署/采集/连接板端，未动 data/junction/驱动/网络、冻结配置或历史 evidence；未训练/下载/开 HR-09。人体语义/点级 GT、真人跌倒效果、板端性能和物理效果仍 UNKNOWN。机器产物 `docs/evidence/2026-10-21_fragment_roi_fix/`（BASELINE/SOURCE_BEFORE、各反例/因素日志、PARITY、逐场景成员、HOLDOUT_COMPARE、INTEGRATION、TIMING_SERIAL、测试与 SHA）。


## 支撑碎片组合修复与动态 ROI 消融（2026-10-21，前次结果；本轮修正见上）

- **阶段一（已修复）**：原失败 `fall_fast_walking` 在 30.292645945/30.292645942 s 的 420/482 双碎片 + 独立 59 点簇不再掉锁；组合由“已实测锁定目标的前驱支撑锚点 + 并集覆盖 + 新增上限 + 单刚体残差（有界 ICP）+ 人体包络 + 间隙连通 + 竞争排除”共同判定，通过后用实际接受行号并集经 `rebuild_candidate` 重建全部几何，历史每帧只提交一次，`g0000` 仅标识本帧组合。修复后目标点集 902→893→822→847→729→277，30.5043 s 低姿态、32.0550 s `suspected`，confirmed/事件仍 0。独立 59 点簇在 395 帧中从未被纳入（`MEMBERSHIP_VERIFY.json`）。
- **阶段一回归**：591 帧真人录制的 track/fall/baseline/observability 逐帧 0 变化（388/28/1/174，fall 433/152/6）；变化仅在 10 帧实测点集（各自新增 34–115 个目标自身碎片行，均为实测行）。固定 386 帧 current orientation/partition 除新增 `acquisition.composition` 诊断外逐字节一致；`current/LATEST.json` 已按真实重跑更新到 `docs/evidence/2026-10-21_split_fragment_repair/round8_current`（`round8_current/RUN.json` 的 source/core SHA 与磁盘一致，Store 契约测试通过）。10 个合成场景中 9 个逐值不变（7 个可疑似时刻相同、2 个深蹲不疑似），原失败场景恢复。
- **阶段一冻结基线**：`docs/evidence/2026-10-21_split_fragment_repair/BASELINE_FROZEN.json` 绑定 branch/HEAD、源码（含新增 `core/support_composition.py`、`config/perception_single_target_v3.yaml`）、输入与完整输出；`default/geometry/perception/v1/v2/prod` 配置字节未变，新增 v3 命名变体。
- **阶段二（ROI 消融）**：新增 `core/roi.py`、`build_snapshot(roi=,timings=)`、`ReplayPipeline` 独立 `roi` 段、`scripts/roi_ablation.py`、`scripts/roi_timing.py`、`config/perception_roi_v1.yaml`（默认 `enabled:false`）；node_runtime 不读 ROI，current 未因 ROI 修改。预注册规则后先在开发集（386 帧）跑 A/C 与变体、冻结 C2（margin 0.5），再只在留出集（780 帧）跑 A/C2。
  - G1 通过（ROI 关闭与无 roi 段逐帧载荷一致；无排除字段）；G2 通过（留出 357 锁定帧缺失率 P95/max = 0/0，无低于最小点数帧，掩码对目标行排除 0/916,813）；G3 通过（0 新增掉锁/lost/ambiguous/track_id）；G5 通过（10 场景躺姿 P95/max = 0/0，无新增掉锁，low/suspected 时刻不变）；G6 通过（组合与 ROI 负例单测）。
  - **G4 未通过**：留出集 C2 完整 step P95 39.83→32.67 ms（−18.0%，<25%），开发集 C2 +5.1%、默认 C +36.1%，P50 基本不变；原因是目标靠近传感器、2.2–2.5 m ROI 仅裁掉约 6.6%（P50）掩码输入点，控制器+掩码约 1.4 ms/帧，与被裁工作量同量级。**结论：不建议采用**（`docs/evidence/2026-10-21_dynamic_roi_ablation/CONCLUSION.json`）。B 臂（固定 RAW 盒，离线先验）点集/跟踪与 A 一致，但依赖完整 A 轨迹，不能在线部署。
- **测试**：核心 689、capture 69、calibration 2、current 19 全部 `-B -W error` 通过；fall UI 21、preview UI 55 JS 通过。板端性能、人体语义/点级 GT、真人跌倒效果仍 UNKNOWN；未部署、未采集、未连接板端、未改驱动/网络、未训练/下载、未开 HR-09。证据：`docs/evidence/2026-10-21_split_fragment_repair/`、`docs/evidence/2026-10-21_dynamic_roi_ablation/`。


## 人体框定修复开发首轮（2026-10-21，入口修复已落地，碎裂掉锁未解决）

- 用户已明确“开始开发”。完成共享观测契约与入口假运动修复：node/ReplayPipeline 自动模式直接消费 acquisition 的权威 observed，保留手动回查和无效/非锁定/预测清空；current 原有直接消费保持。CandidateHistory 明确 source_rows 为会话行、evidence_indices 为提供数组的局部行，修非零 offset；拆出无副作用 analyze，step 每帧提交一次；候选全部几何复用公共重建函数，未启用自动归并。
- 入口新增有界实测支撑残差：最多 512 点/历史帧、64 帧窗口，在中心位移过门后比较静止解释与平移解释。静止残差 ≤0.1 m 或平移未改善时拒绝；0.1 m 为可配置开发容差，命名配置 perception_single_target_v2.yaml，旧 v1/default/geometry/prod 字节未变。这只是几何运动线索，不能识别人。固定 XYZ、仅变可见成员的水平/竖向反例从 f16/t1.6 s 锁定变为全程不获取；有限密度/边界扰动、行排列、重复与因果前缀通过。截断谱系拒绝，原未解谱系保留诊断，没有全局开启保持严门。
- 曾尝试入口拒绝全部未解谱系，造成 591 帧全程不获取，已撤掉并保留 entry_person 失败产物；支撑改善阈值过严造成 386 首次获取延后一帧，也已修正并保留 current_entry。最终 591 帧除 acquisition 诊断外所有 state 字段 0 差异（仍 388 locked/28 occluded/1 lost）；386×orientation/partition 除新增诊断/行域字段外全部字段 0 差异（258/12/116），历史去掉新增 row_domain 后完全相同。10 个合成场景与冻结 RC16 repo_* 所有逐帧记录完全相同：7 个疑似保留、两深蹲不新增疑似、30 s 原失败仍失败；不是人体/跌倒效果指标。
- **C2 未完成**：30.292645942 s 分簇仍 ambiguous。292 帧 420 点片仅 10.34% 自身支撑覆盖前驱、只覆盖前驱 4.14%，482 点片为 60.81%/31.03%；前驱 h000074 仍带 h000021/h000022/h000037 未解谱系，其出现早于获取（144–155 帧），未清洗。相同 XYZ/时间/候选可对应“单对象两表面”或“自始粘连双对象”，同前驱+互斥行不能区分；未把通用归并接入生产，也未改 tracker ambiguous。下一步继续研究前驱支撑组织与可区分的关联证据；不得把入口反例修好宣称整条跟踪已修好。
- 页面默认突出实际目标，增加“几何候选诊断”切换；选人模式仍可看候选，列表始终保留候选数/拒绝原因，目标标注实测或预测。离线 Chrome 用已有录制 f174 状态快照、stub WebSocket 验证显示切换不改状态、2 个候选仍可查、无 JS 错误；未接现场点云，不把显示改动计为误获取修复。
- 验证：最终核心 649、capture69、calibration2、current19（Python -B -W error）；fall UI21/preview55/capture UI33、console23 JS+9 Py、replay/panel/detect/pipe JS 全通过。PC 合成入口基准（含锁定前/后）稳态 P50/P95/max≈0.73/5.46/6.45 ms（原≈0.66/0.78/5.57 ms），新增核查有成本；优化前同候选 P95≈18.6 ms，距离矩阵优化后峰值 traced 内存约6.71 MB。591 帧状态额外序列化最多220字节、29帧有变化；不是板端性能或完整进程内存上界。
- 完成新回放绑定 current/LATEST.json → docs/evidence/2026-10-21_tracking_repair_dev/release_current；它只采用本轮等价业务结果和入口修复，不表示 C2 完成。标准包 release 2932010e1b9347a8 / page 26d5ca935685，105 成员、2,150,400 B、SHA 1ccc052772ebf20c51ed7217181e3e57671f07c7fdf92b928d5a9f98b6dc90ce；重复构建一致、全部 manifest 与包内 Python3.8 语法通过。现场仍 RC15，不声称已有服务加载新源码。
- 证据 docs/evidence/2026-10-21_tracking_repair_dev/：新全树 SHA/源码前件、静物 before/after、支撑/谱系诊断、保留的失败尝试、PARITY_FINAL/BUILD_FINAL/PERFORMANCE_FINAL、完整回放/10场景/测试/离线页面截图。未部署/采集/启停现场、未动 data/junction、驱动/网络、冻结配置或历史 evidence，无 Git 写操作/训练/下载/HR-09。截图对应实际误锁原因、人体识别/点级 GT、真人跌倒与物理配平继续 UNKNOWN，confirmed 关闭。


## 用户截图所示“乱锁定”的计划范围修订（2026-10-21，仅核查与补计划）

- 按当前绘制代码，截图黄色 c000* d= 为几何候选，实际目标按 track_id 另绘，通常为 t000*。裁剪图缺少同帧目标状态/时间/版本，不能单据此确定后台是否锁错；未联系现场或采集点云。
- 原计划主要修保持时碎片掉锁，不足以保证消除初次误获取，现已将入口误获取与候选/目标显示区分置于归并之前，详见 [TRACKING_REPAIR_PLAN.md §0](TRACKING_REPAIR_PLAN.md)。先查同帧实际选取/入口证据和背景适用性，再区分真实位移与成员变化引起的假运动；正常进入、重获与竞争行为必须保留。
- 本轮合成入口反例：固定 XYZ、只改变可见成员，水平/竖向两种均在 1.6 s 获得 t0001；证明中位中心运动门存在可见性歧义，不证明截图即由此造成。37 项入口/获取/身份测试及 fall UI 20 项通过；591 帧原真人回放仍与冻结 RC15 判定 0 差异、0疑似。未实施修复，计划、项目记录和新证据以外未改动。
- 证据 docs/evidence/2026-10-21_false_lock_plan_scope/：新全仓 SHA/前件、原截图及哈希、显示语义定位、两种静物可见性反例、测试与回放。真实移动非人体的普遍区分仍 UNKNOWN，不能以隐藏候选框当误锁修复。

## 人体框定与跟踪完善修复计划（2026-10-21，本轮仅制定）

- 具体设计与执行顺序见 [TRACKING_REPAIR_PLAN.md](TRACKING_REPAIR_PLAN.md)：固定反例 → 先统一三入口观测/行域契约并证明等价 → 共享层受限碎片归并 → 完整正负闭环 → 时间/性能 → 本地回归与打包。现场 RC15、工作树 RC16 与控制台集成记录均保留，未执行部署。
- 本轮代码核查新增三项关键边界：node_runtime/ReplayPipeline 当前丢弃 acquisition 返回的 observed；current 的 evidence_indices 与 source_rows 分属不同数组域；CandidateHistory 不能同帧调用两次。拟采用原始 snapshot 保留、组合实测单独发布并带组件映射、历史每帧一次提交。
- 同前驱+当前行互斥不足以证明同一人体：两个自始粘连物体分裂能得到同样关系，10% overlap 只是拓扑连边。归并须研究唯一已锁前驱、双向支撑覆盖/新增丢失、空间连续性和竞争排除；信息不足仍 UNKNOWN，不放宽 ambiguous。30.29 s 后的 293 帧也必须在新历史下重新计算，不能只修一帧。
- 本轮相关 95 项测试通过；原 fall_fast_walking 场景 395 帧重新回放，再现 30.292645942 s 掉锁、0 疑似；新合成反例证明原简化归并条件不充分。证据 docs/evidence/2026-10-21_tracking_repair_plan_detail/（全仓新 SHA 基线、前件、CODE_FACTS、测试日志、失败回放、RULE_COUNTEREXAMPLE、SHA）。仅增加完善计划与项目记录，未实施生产算法/参数/LATEST 修改，也未联系现场。

## 总控制台集成「实时锁定」现场页面（2026-10-21，当前）

- **授权/范围**：用户直派「把实时锁定项目 webui 集成进去」，对象是桌面 `总控制台.lnk` → `pc_apps/console/dist/Console.exe`。只改控制台壳页/启动器/用例/说明并重打包；未改算法、参数、LATEST、profile 或板端，未部署/重启现场。
- **入口**：`console.html` 新增「实时锁定」卡片（分组 板端与平台、该组第一张），直连 `http://<board>:8936/human_fall/`——页面按 `location.hostname` 连 `ws://<board>:8765`，不能走本地代理；沿用 no-cors 探活（板端离线时提示「当前不在内网，无法连接板端实时页面」），跨域仍不读 iframe location。板端换 IP 用 `INNO_BOARD_HOST`（`console_gui.py` 拼进壳页 `board_host=`，只接受主机名/IPv4 形状，非法值回落 `192.168.31.58`）。
- **测试**：板端/本地入口断言从固定下标改为按名字取卡片（只有「会话回放 = 0」是契约）；JS 23 项、Python 9 项通过。`?board_host` 覆盖、非法回落、探活成功/失败两条路径都有用例。
- **验证**：headless 壳页 DOM 断言 `ok`（选中「实时锁定」、iframe 指向板端页面、错误层隐藏、板端 `hf-page-version` 与 `runtime.js.page_version` 同为 `90ba082709c8`）；打包后从 exe 内 CArchive 取出的 `console.html` 与源码 SHA 相同（`052f5b7d…`）；`--check-startup` 的 `real_fall_ok`/`plane_pages_ok` 通过（`ok=false` 仅因旧 pointset 数据不在本工作区，旧 exe 同样为 false）；**真实 WebView2 实拍**：首页出现「实时锁定」，点击后在控制台窗口内渲染实时页面（ws 8765、显示流 9.8 Hz / 呈现 10.0 Hz、抽样 12000/49075 帧、IMU 227 Hz、release `666ad0eb40a64d4d`、场景 `scene_lab_a_v2`、页面 `90ba082709c8`、run `20261020T141659Z_c6ef6080 · 记录 1438`、配平「配平候选 · 未物理验证」）。
- **边界**：截图只证明页面嵌入与 bridge 连接，不是配平或人体效果验证；「新窗口」按钮与既有卡片同受 pywebview 吞 `window.open` 的限制。证据 `docs/evidence/2026-10-21_console_live_integration/`（README、VERIFY.json、BUILD.json、DOM dump、3 张截图、两份启动自检、2 份测试日志、可复现脚本）。未动 data/junction、历史证据、驱动/网络，无 Git 写操作或训练/下载/HR-09。

## 稳定框定能力与下一步开发计划（2026-10-21，本轮只核查和制定计划）

- **当前能做什么**：同一现场单人“进入→走动→站稳→举手→离场”录制共 591 帧；本轮重新运行工作树完整点云链，18.0714–58.1811 s 连续 388 帧实测锁定同一 `t0001`，随后 28 帧 occluded、最后 1 帧 lost；前 174 帧 unselected 包括获取前的时段，不能拿 388/591 当人体识别率。原始 MCAP SHA 重新核对为 `d79c8cfb…`。上一轮“框定不变量通过”证明实测框与所选点集一致，不能证明点集全部是人体或跨场景身份正确。可称“该现场录制的单人基础动作已连续框定”，通用人体识别率/点级人体 GT 仍 UNKNOWN。
- **已知缺口**：`fall_fast_walking` 30.0 s 注入在 30.2926 s 分成 420/482 两簇，继而 ambiguous→unselected，整段无疑似，尚未修复。它是基于真实场景的合成运动反例，不是真人跌倒。线上与冷启动离线的 51 条状态转移值只有 37 条一致，其余为基线相关差异；线上丢帧、回调时间和前史缺失，不能声称完整线上逐帧等价。已记录的 lock/occluded/lost 转移时刻相同。
- **下一步 1，先修候选碎裂**：围绕 30.29 s 连续窗口，追踪 `CandidateHistory → TargetAcquisition → TargetTracker`。在进入跟踪关联前，研究合并“唯一来自此前已锁、未受竞争污染目标”的当前实测碎片；同前驱+当前 source_rows 互斥只是必要线索，不足以证明同一对象。必须检查前驱支撑分配、空间连续性、同帧/同来源/同 epoch/同标定绑定，并拒绝已知非目标、多前驱或未解谱系。保持 ambiguous 身份策略；不得让跟踪器在近等距候选之间任选。合并后从并集实测行重新计算中心、框和特征，核心/区域/API/页面共用同一成员，不只把显示框拼大。归并可行性和阈值仍待实现对照验证。
- **下一步 2，稳定性回归**：先保留 30 s 原失败，再跑全部 10 个既有合成跌倒/深蹲场景；成功信号是有支撑的目标连续性恢复、原失败可进入疑似，既有 7 个可疑似场景及持续深蹲拒绝不退化。同时跑真人 591 帧和固定 386 帧，逐帧解释目标新增/移除行、track_id、区域、基线/跌倒变化；用明确标注的合成负例覆盖真正双目标竞争、家具粘连、重叠/多前驱、短遮挡、长失锁重获、坏时间和换标定。缺真实场景的项目继续标 UNKNOWN，不等人工标注、不把合成负例当真人效果。
- **下一步 3，运行连续性**：按已有时间戳/可用掉帧记录检查帧间隔、过期观测和基线重置；关联稳定后再定位实际耗时热点。分别报告 PC 与板端，旧板端观测不能冒充新候选性能；本轮没有联系现场。
- **下一步 4，再推进跌倒区分**：可信框定/保持恢复后，再利用可用录制研究坐下、弯腰、深蹲、主动躺下、跪倒/靠墙与跌倒；无真实 GT 的召回/精确率、物理配平继续 UNKNOWN，confirmed 保持关闭。先用已有数据完成软件闭环；新增现场部署、采集、训练/下载均不在本轮计划核查的执行范围。
- **本轮验证与产物**：核心 640、current 19 均 `-B -W error` 通过；591 帧完整回放与冻结 RC15 的跟踪/基线/跌倒判定 0 差异、0 suspected，离场 558 帧原因码沿用 RC16 的躺姿门变化。证据 `docs/evidence/2026-10-21_tracking_next_plan/`（BASELINE、PLAN、TRACKING_AUDIT、TEST_RUNS、full_replay、SHA）。本轮仅更新项目记录；未改算法、参数、LATEST、历史证据或设备，RC16 未部署。


## 跌倒识别闭环验收与躺姿证据门（2026-10-20，工作树最新，未部署）

- **前件**：现场仍是 RC15；591 帧真人录制（`ifw192s_20261020_222555.mcap`，走 15 s→走动约 20 s→站稳→举手→离场，无跌倒）已核对框定不变量并通过。本轮不部署、不重启，只改工作树并出包。
- **方法**：同一 MCAP 的静态场景与时间戳，只替换被跟踪者点集为合成刚体下跌（绕脚部水平轴 0.4/0.8/2.5 s 转到躺平）或压到 50% 高度的深蹲，喂给同版本 RC15 核心与同一地面/冻结背景/`perception_single_target_v1.yaml`；对照跑冻结 RC15 与工作树两套代码。**合成运动不是真人跌倒 GT**。
- **检测**：站姿快/极快/慢滑倒、基线未 ready、走动中 20/25/35 s（其中两次仅 30–41 点可见）均可达 `suspected`，注入→疑似约 1.8–2.1 s；confirmed/事件恒 0。`descending` 状态在落地那帧已被低位分支覆盖，实际不出现。
- **本轮改动**：`low_min_duration_s` 到点后还要求躺姿证据——`horizontal_extent_m ≥ 0.6 m` 或实测顶部 `height_m.max ≤ 0.7 m`；缺失几何不算证据。修复前“持续深蹲（下降 0.55 m、保持 >1.5 s）”会被判疑似（顶部 0.92/跨度 0.16），修复后为 `low_posture_unclassified` + `low_posture_without_lying_pose`；躺倒（顶部 0.21–0.36/跨度 0.07–1.28）与部分可见仍通过。阈值在 `config/perception.yaml` 与现场变体 v1；新增原因码与 `lying_pose_required_for_suspected` 限制。
- **已知未修跟踪缺陷**：30.0 s 注入的走动跌倒在 30.29 s 身体裂成 420/482 两簇（同前驱、`support_conflict`），跟踪器按近等距双候选判 `ambiguous` 并释放锁定→`unselected`，整段无提示；其余四个相位正常。按既有身份策略未放宽 ambiguous；正确修法是在候选层合并“同前驱+互不重叠支撑”的碎片（组件级拆分，仍缺点级 GT）。
- **回归/采用**：核心 640（+4 躺姿用例）、capture 69、calibration 2、current 19、fall UI 20 通过；固定 386 帧回放重跑并采用为 `current/LATEST.json`（`docs/evidence/2026-10-20_fall_scenario_chain/adopted`），判定逐帧不变（258/12/116、unknown171/upright209/low6），字节差异只有 limitations 多一条与 368–370 三帧原因码更准确。
- **待部署包**：`bundle/human_perception_release_rc16.tar`，105 成员 / 2,150,400 B，SHA `9ae2f86e316b0840c0e84c39b94aeebc013c404f38feea6296a94f5f589577f0`，release `541e70fa3dc8899a`，page 仍 `90ba082709c8`；包内 Python 3.8 语法通过，未做板端运行。证据 `docs/evidence/2026-10-20_fall_scenario_chain/`。未知：真人跌倒召回/精确率、躺下与跪倒/靠墙区分、点级 GT、物理配平（全部 UNKNOWN）。未动 data/junction、历史证据、驱动/网络/固件，无 Git 写操作、训练/下载/HR-09。

## 配平修正版现场应用（2026-10-20，现场正在运行）

- **授权/前件**：用户明确要求“部署修正版、创建修正后的 profile，并重启现场服务”。branch/HEAD 未变；所有 runtime 组件重新构建的包与上一轮待部署包字节相同，SHA `4a8b2f13f0b40b08733369b86cdc0a958e3b3a6e85f5fec0c2603411b704775e`；引用上一轮 37,808 路径 SHA 基线并保存本轮项目记录前件，证据 `docs/evidence/2026-10-20_display_ground_binding_deploy/`。
- **现场版本**：RC15 `releases/20261020T141358Z_666ad0eb`，release `666ad0eb40a64d4d`、page `90ba082709c8`，105 tar 成员/103 组件，selected=running。新 run `20261020T141659Z_c6ef6080`，node/capture/http PID `54688/54696/54708`；health OK、input `live_lidar`，无循环证据，capture 未录制、登记表仍 28 会话。驱动 PID102/命令行保留，config SHA 仍 `bd428a1e…`。
- **profile**：`profiles/site_lab_20261020_v2_displayfix_r1/profile.json`，scene 仍 `scene_lab_a_v2`。地面 `730c5826…` 与背景 `64b71b1c…` 逐字节复制旧 v2，只修显示 `calibration_id` 为实际节点派生值 `ground-only-4a6062deb6a80d1d`，R/t 保留；新显示文件 SHA `bd4954e8dab663d8be210cdee546f341bb2a51e21aced1f3599206008333ff87`。板端 Python3.8/NumPy1.17 下 profile 26 项通过；physical_verified/runtime_eligible 与 confirmed 均 false。没有重新采样/拟合地面或背景。
- **切换/保留**：先 stage（旧服务未动）→独立验证新 profile→在 current 仍指 RC14 时 stop，采集优雅关闭并释放端口→原子更新 profile pointer→RC15 preflight/activate/start。旧 RC14、旧 v2 profile 保留，旧/新 release 全 manifest 复查通过，旧 profile 的三工件 SHA 不变。初次 profile 准备被本地预览与板端 JSON 整数/浮点字节格式差异的预期 SHA 拒绝；数值相同经核对，新建 `_r1` 后按板端实际 SHA 验证，未激活的初次目录保留，没有覆盖旧 profile。
- **生效验证**：HTTP 页面/runtime/display 为新绑定且 no-cache；实时同源 RAW/state/抽样显示帧按 `visualization.wire_seq` 映射匹配，生产 JS 对全量/抽样的帧关联与配平均 true；97 条状态约 10 s，worker 全 healthy、queue_dropped 增量 0。浏览器自动检查因 debugger 未连接/超时未成功，无自动截图证据；**用户刷新后直接确认“配平候选 · 未物理验证”**，记为用户观察，不冒充独立视觉验证。物理配平与真人效果仍 UNKNOWN。
- **回归/范围**：本轮发布集成 28、fall UI 20 再跑通过（Python -B -W error）；前轮核心636/capture69/calibration2及386帧回放证据沿用，本轮另有实际部署端到端绑定检查。只读检查保留状态/帧头，不存点云负载；本轮未原始录制或真人动作测试。未动 data/junction、历史 evidence、驱动/网络/固件，未 Git 写操作或训练/下载/HR-09。下一步保持现场不变，协调单人基础测试的开始时刻并在明确录制指令后记录。

## 显示配平绑定修复（2026-10-20，本地完成，尚未部署）

- **前件**：branch `master` / HEAD `c9c4ee421cb0c8a3e4590b8f5730828b093c759a`；全仓 tracked + 非忽略 untracked 37,808 文件逐文件 SHA（11,928,106,442 B，5 个既有缺失路径；未遍历 data/junction），4 个源码/测试与项目记录前件保存在 `docs/evidence/2026-10-20_display_ground_binding_fix/preimages/`。不依赖 HEAD 识别实际源码版本。
- **实测根因**：HTTP 显示工件 ID 为 `ground-only-730c58260781f29d`，只读 state 中实际节点 ID 为 `ground-only-4a6062deb6a80d1d`；ground/source/传感器均有效、平面参数在显示匹配容差内一致。`freeze_scene.py` 误用带缩进/换行的文件字节 SHA 作标定 ID；节点 `derive_ground_calibration` 使用规范紧凑 JSON 内容哈希。页面严格匹配正确拒绝该错误绑定，全量模式及 `physical_verified=false` 均不是拒绝原因。
- **修复**：冻结器复用 `derive_ground_calibration`；`ground_sha256` 仍是原始文件 SHA；显式 `--calibration-id` 只允许断言实际节点 ID，错值在写工件前拒绝。JSON 固定 LF，修掉 Windows 写盘换行与返回 SHA 不一致。`release_config.check_profile_data` 复用 `FallNodeCore` 的实际启动绑定（包括显式 calibration 优先级），检查显示 ID/地面 SHA/source frame/R/t 与 schema/单位/目标坐标；profile 创建与发布前检查共享该逻辑。节点算法、前端严格绑定规则和冻结配置语义未变。
- **验证**：新增 5 个发布回归（总 28）；旧实现产生 8 处断言失败，修复后通过。核心 636、capture 69、calibration 2、fall UI 20 全通过（Python `-B -W error`）；最终 metadata 守卫补充后再次跑完发布 28 项。包内所有 Python 源通过 Python 3.8 语法解析，尚未在板端运行新包。
- **完整回放**：固定 `cap_20261018_110029`、空场前缀 50 帧，orientation/partition 各 386 帧与 adopted 的 frames/summary 逐字节一致：258 locked / 12 occluded / 116 unselected，baseline ready 227；帧 SHA `a879a68f…` / `21cb6da1…`。现场 state 快照的离线 JS 守卫对照为旧文件 false、修正 ID 后 true、错 frame false；这不是修复上线后的浏览器验证或人体效果验证。
- **待应用工件**：标准包 `bundle/human_perception_release_rc15.tar`，release `666ad0eb40a64d4d`，105 成员 / 2,140,160 B，SHA `4a8b2f13f0b40b08733369b86cdc0a958e3b3a6e85f5fec0c2603411b704775e`，重复构建字节相同；page 仍 `90ba082709c8`。另有 `corrected_display_ground.json`（ID `ground-only-4a6062deb6a80d1d`，SHA `6f342fdf53f73dad8a241c7ed7c3c2c60e8472ed4d9cb8484a0a101863550cfb`）；应用时需基于现有地面/背景建立新的不可变 profile，旧 profile 不覆盖，不重新采样地面。
- **现场边界**：本轮只有 HTTP/WebSocket 只读状态检查，没有部署、启停现场服务或原始采集；现场仍为 RC14。物理验证标志及 confirmed 均保持 false，既有运行通知不作为本轮真人效果证据。下一步在用户明确要求部署/重启后应用新 release 与修正版 profile，核对页面配平生效，再协调单人基础测试。未改 data/junction、历史 evidence、驱动/网络，未执行 Git 写操作或训练/下载/HR-09。

## 现场试用版发布整合（2026-10-20，最新）

- **起点/前件**：branch `master` / HEAD `c9c4ee421cb0c8a3e4590b8f5730828b093c759a`（只记录，不用 HEAD 判断版本）；`docs/evidence/2026-10-20_release_integration/BASELINE.json` 对 `src/webui/pc_apps/tools/sidequests/hfus_tcms_02` 758 个路径重算 SHA（`sidequests/human_fusion_lab_next` 16GB 研究树不属本轮，未纳入也未修改），18 个将改文件的前件存 `preimages/`。
- **唯一打包器**：`prepare_single_target_bundle.py` 产出 repo 相对布局的确定性 tar（105 个 tar 成员 = 103 组件 + RELEASE.json + MANIFEST.json，2,140,160 B，`307fec8514835c854b8552bfdf9ff13a4ccb79cf5db40636133029ca60bb11b9`，`release_id 01a8d2b9df8cfcd8`，`page_version 90ba082709c8`）。纳入 fall core/scripts/config/launch、human_follow_calibration 解码、current 区域与 r08/骨架/参数、human_capture（含并发清理与关闭修复）、human_fall 页面与 `ui.css/three.min.js/OrbitControls.js`、`record_session.py`；`RELEASE.json` 记算法配置 SHA 与 `mode_verified/allow_confirmed/confirmed_enabled=false`。重复构建字节一致；页面 `?v=` 改写为内容哈希并写 `hf-page-version`，缺资源/缺标签直接打包失败。`deploy_human_fall.sh` 不再维护第二套复制清单。
- **生命周期**：`stage/preflight/activate/start/restart/stop/status/version/health/rollback/runs` + `profile-init/verify-input/probe-scene`。`current` 是唯一生效开关，代码与页面同一绑定；暂存不切页面。重复 `start` 拒绝；pidfile 命令行不符拒绝 kill；`stop` 先 HTTP 停录、按 `15+5+8≈28 s` 预算 SIGTERM，再查录制子进程与 8766 端口，残留则报 `stop INCOMPLETE`；每个 run 独立 `runs/<run_id>/`，node.log 20 MiB×3、`run_events.jsonl` 8 MiB×4 轮转。控制器从 release tar 自举并校验自身 SHA；另有 `freeze-scene`（空场重冻结地面/背景并生成新 profile）。
- **现场 profile/来源**：`profiles/site_lab_20261020_v2/` 由空场 50 帧重冻结（`freeze_scene.py`：地面拟合 0.62 inlier、静止窗覆盖 0.9952、背景 10,368 体素、冻结后同窗前景 0/0），三工件 SHA 校验通过，`physical_verified/runtime_eligible=false`、未知项列明；旧 `site_lab_20261020` 保留为历史对照；`init_site_profile.py` 拒绝把软件检查升级成物理验证。`verify_input_source.py` 读驱动进程/YAML SHA/打开的 pcap/rosnode：本现场 **`live_lidar`**（`msg_source=1`、无 pcap 打开、`/innolidar_points` 由 `inno_lidar_node` PID102 发布，config SHA `bd428a1e…`）；仓库默认 `msg_source:2` 未被当作现场事实。节点 `SourceWatch` 报告重复/回退帧，`loop_suspected=false`。
- **配置/页面一致性**：`release_config.py` 从 profile 生成 `effective_node.yaml`/`effective_capture.yaml`/`runtime.js`，采集 `record_script` 指向本 release；页面 `runtime.js` 提供 prefix/points/state/ground/source_mode/release/page_version，操作员不用拼参数；页面把 `meta hf-page-version` 与运行时 page/release 比对，不一致红字要求刷新；新增“运行版本/输入来源/运行记录/疑似提示”行与区域拒绝原因、基线样本数。
- **页面实测（真实浏览器）**：用 Windows Chrome headless + CDP 打开固定入口（自动连接），DOM 与截图证明：3D 点云 12,000/49,108 抽样渲染、显示流 9.8 Hz/呈现 10.0 Hz、IMU 227 Hz、设备状态 71、`runtime.js` 绑定 `scene_lab_a_v2`、运行版本=页面绑定=`01a8d2b9df8cfcd8`、输入来源“实时雷达 · 已观测 2302 帧”、运行记录 `run 20261020T104753Z_3526a166 · 记录 15`、区域原因 `NO_CURRENT_MEASURED_TARGET`。证据 `docs/evidence/2026-10-20_release_integration/browser/`。
- **页面缓存与自动连接**：新增 `serve_webui.py`（所有响应 `Cache-Control: no-cache, must-revalidate`），页面打开即自动连接（手动“断开”仍停止重连）；页面版本与运行版本不一致时用带 `?v=` 的地址自动重载一次（sessionStorage 防循环）。浏览器实测抓到并修复两个真实缺陷：自动连接早于 `human_fall.js` 导致 HF 话题未被分发（改为晚绑定 `message:` 派发）；节点把 release 目录名当 `release_id` 与页面内容 id 不一致（改为发送 `RELEASE.json` 的内容 id，目录名另存 `HF_RELEASE_DIR`）。
- **耐久/故障观测（进行中）**：板端只读采样器每 10 s 记录，计划 2 h；前 42.9 min 258 个样本、`queue_dropped` 恒 0、worker 全 healthy、无记录写失败、node RSS 58–68 MB、capture 31.6–32.5 MB；空档只出现在我主动重启的窗口。另做三项现场联调：①浏览器保持打开、真实执行 `restart` 后页面自动重连，run id 从 `cffb0074` 切到 `25f6601c` 且未重复提示；②录制中并发下载 64.6 MB 旧会话（0.7 s）并继续录制，重复起录返回 409，停止后 extracting→ready（16 帧/22 MB）；③`rollback` 往返 RC13↔RC14 时 `binding.json` 与 `runtime.json` 现在同步改写（修掉回滚后 binding 滞后的问题）。**一工作日耐久仍未完成**。
- **运行记录**：`core/run_record.py` 把目标/基线/跌倒/可观测性/原因/输入来源/worker 变化、`suspected_notification`（start/end，单调 `notification_id`）与 30 s 性能窗口写入 `run_events.jsonl`，绑定 run/release/scene/session/track/epoch/source；写失败上报不抛出。算法事件语义未变（仍只有 confirmed 产生事件）。
- **测试**：核心 631（599+32：release/freeze/server 23 + run_record 9）、capture 69（66+3）、calibration 2、current 19、fetch 13、console JS 21/Python 8、fall UI 20、preview UI 55、capture UI 33，全部 `-B -W error`/通过。新增 `test_run_record.py`(9)、`test_release_integration.py`(23：包完整/确定性/仓库外解包导入/fall 与 capture core 不串用/错 profile/错 SHA/错话题/页面绑定/提示去重/关闭 flush/场景探针判定/冻结变换与静止窗守卫)。
- **逐帧一致**：固定输入/背景/地面/参数重跑 386 帧：`orientation/partition` frames+summary 与 `2026-10-20_concurrency_continuity_fix/adopted` **字节相同**（`a879a68f…`/`21cb6da1…`，258 locked/12 occluded/116 unselected），计时文件只做结构比较（实测更快），见 `REPLAY_PARITY.json`。
- **板端**：容器 Python 3.8.10/NumPy 1.17.4/PyYAML 5.3.1；旧 `/tmp/.../background_dense_20261020_7eddd07c` 节点 PID36427、旧采集 PID26094、旧 8936 PID32002 已按记录的命令行核对后停止（`state/legacy_cutover.json`）。release 三件套 PID 53172/53180/53192 起于 `runs/20261020T104753Z_3526a166`；`health` OK、state 0.9 s、worker healthy、`queue_dropped` 增量 0、空场 9.6 Hz。运行记录 32 个 30 s 窗口（962 s / 9277 帧）：`process_s` P50 36 ms、P95 59 ms（最差窗口 P95 62 ms）；`receive_to_finish` P50 46 ms、P95 69 ms；`queue_age` P50 10 ms、P95 15 ms；`queue_dropped` 累计 0；帧率 9.54–9.66 Hz。重冻结前 90 s 锁定窗（105 点低目标，`low_posture_unclassified`，基线 failed）process P50/P95≈40/57 ms、`receive_to_finish` P50/P95≈49/64 ms、丢帧 0；该目标**不是**已验证的人。重冻结后同一场景 `track=None`，不再锁定该低目标。
- **生命周期实测**：沙箱 stage/preflight/activate；篡改文件→manifest 拒绝；pid1 伪 pid→拒绝且不 kill；重复 start→拒绝；`rollback 20261004T144415Z --legacy`→停净、明确打印能力差异与手动命令；`rollback <新release>`→恢复并启动。采集：录制→SIGINT→extracting→ready（85 帧/8.7 s、47 帧各一次）；录制中 `stop`→先停录（rc=130）→SIGTERM→shutdown_state 全清→端口释放→重启后续抽取为 ready；`--config null` 缺陷已定位并修复（平铺 YAML 把 `null` 当字符串）。
- **场景适用性与重冻结**：重冻结前 `probe-scene` 30 帧判 `REVIEW`（地面对齐仍好：支撑 17.7%、残差 P95 4.0 cm；但持续前景约 770 点/2 候选）→ 旧背景不再描述当前场景。用户确认空场后，`freeze-scene` 用 50 帧（约 5 s）重拟合地面并冻结背景：地面 `valid`、inlier 0.62、法向 `[-0.4204,-0.0125,0.9073]`、offset 1.2963（与 2026-10-19 的 `[-0.4212,-0.0155,0.9068]`/1.3097 基本一致，说明是背景陈旧而非安装变化）；静止守卫后半窗覆盖 0.9952，冻结后同窗前景 0/0。新 profile `site_lab_20261020_v2`/`scene_lab_a_v2` 已激活并重启，重冻结后 `probe-scene` 40 帧判 **`CONSISTENT`**（前景中位 21 点、0 问题）。旧 20261019 工件与旧 profile 全部保留，未在线学习有人场景。
- **未知/未达**：真人锁定性能与站姿基线、身份正确率/真实跌倒效果、一工作日耐久与容器重启恢复、物理配平与点级 GT 全部 UNKNOWN；`suspected_notification` 只有单测、尚未由真人触发；浏览器只验证了空场状态（有人/提示/断流未验）。证据根 `docs/evidence/2026-10-20_release_integration/`（`BOARD_RUN.json`、`REPLAY_PARITY.json`、`bundle/`、`tests/`、`page_check.json`、`browser/`、`scene_probe*`、`live_observation.json`、`locked_observation.json`、`durability_sample.jsonl`、`current_run/`、`rb_*`/`stop_*` 日志）。未改驱动/网络/固件、未删改 data/junction、未 commit/push/reset/checkout/clean、未训练/下载/NPU/HR-09。

## 并发清理与基线连续性修复（2026-10-20，前一轮）

- **基线及前件**：branch `master` / HEAD `c9c4ee421cb0c8a3e4590b8f5730828b093c759a`；`2026-10-20_concurrency_continuity_fix/BASELINE.json`完整重算37,507路径（含非忽略未跟踪源码，排除data/junction和本轮输出），相对审查清单16处差异仅在文档/审查产物，生产源码无后续变化。`preimages/`保留修改前生产源码、测试、项目记录及旧LATEST；不能只凭HEAD回退。
- **清理协议**：FIFO与HTTP DELETE共用`SessionStore.cleanup`。每会话线程锁+OS文件锁覆盖实际作业和状态迁移；清理在数据库锁内重新读状态、持久化`cleanup_pending`、白名单删除、提交purged/删除登记。录制、抽取、传输状态先返回busy，持锁后再检查；实际HTTP文件流、抽取以及从Popen到收尾的同一录制看护线程全程持会话锁，无请求线程→看护线程的锁交接空窗。其他会话的长作业不持数据库锁。POST只允许新登记并拒绝内部清理字段/purged，PATCH不能绕过清理直接置purged，extra更新不再用无锁旧快照覆盖状态。
- **清理失败**：部分unlink失败或崩溃前已落盘的清理意图保留登记，抽取/传输不能再启动；FIFO优先重试待清理项，不受keep/盘水位门影响，已不存在的白名单文件可重复清理。目录symlink/junction防护保留；失败不返回成功。所有删除验证只使用TemporaryDirectory，包括真实Windows junction与子进程锁交错；没有清理真实会话。
- **关闭**：先通知extractor/FIFO停止，再逐项执行Recorder、extractor join、FIFO join、HTTP socket关闭；累计`close_errors`并抛出最早异常。Recorder独立保留看护线程句柄，起录/看护由同一线程持锁，关闭禁止新录制；重复close继续join。保留原有有界等待，超时通过`shutdown_state`逐项记录仍存活线程/录制sid/socket状态。同步extract不能强制取消：超时可仍活着并持锁完成当前会话，不能称已退出；socket和其他清理仍完成，后续close可再次回收。
- **基线连续性**：共享collector使用`max_gap_s=0.3`（来源为HF-06实测动作history默认契约），三个入口不各写策略。pending按相邻实际源时间比较，严格正增且差值≤门限才连续；大于门限重置，当前有效帧成为新段首样本；非法/重复/倒退时间不累计，binding变化废弃旧基线。ROS入口先按整数纳秒编码，另用nextafter覆盖collector浮点边界。显式缺测重置pending，手动路径清空采样或以observation_gap失败并保留原request_id的ack；ready同binding继续支持静止、低姿态和短遮挡。0.4s反例旧6.5s ready/28样本，新6.5s pending/14样本；延长同一输入后8.3s ready，延后1.8s/18帧pending（未把collector样本数量冒充人体效果）。
- **恢复诊断及代价**：只区分残差超门、候选竞争、关联拒绝及实际正在累计验证帧；固定同一修复后collector的313组旧/新恢复裁定扫描逐帧证明跟踪/实测/绑定/基线决定零变化，仅1248帧拒绝诊断纠正。0.8m是相对预测位置的欧氏残差，恢复窗口内≤0.8可验证，nextafter超门/0.81不能；≤0.5s短缺口仍走既有普通关联门。普通样本0.6/1s缺口在返回后0.2s、第3次观测成为新t0002/generation2，前2次未实测；新稳定站姿基线分别7.2/7.6s建立。2.8s缺口仍可能验证完，2.9/3s附近已可能赶不上lost超时；静止/低姿态/31点局部支撑超时后可能整个10s观察窗都无法重获，持续运动可重新满足入口门（合成示例7.9s新t0002/generation4），但持续运动本身不能建立稳定站姿基线。恢复窗口可接受低姿态/局部支撑几何，新身份却不能继承旧基线；低姿态或31点也不能自动建立新的站姿基线。已知非目标记忆与多候选竞争保护未放宽。
- **完整回放/采用**：两变体各386帧逐字段/逐字节零变化：258 locked / 12 occluded / 116 unselected；ready227；upright209 / unknown171 / low_posture_unclassified6。首锁f116/12.025035s，首ready f159/16.482590s，与旧结果延迟差0、unknown增量0。相邻源帧0.103664–0.103665s，没有触发0.3s门；缺口收益由定向反例证明。partition SHA `21cb6da1b1438b80bbda40e0f06ec3dc9fa651782c74f8d43d7bc40d66326ef6`，orientation SHA `a879a68feff9f75ce5fd88eb1175008c12d233a1cd21644c84c8f2d715cca984`。旧`identity_reliability/final_adopted`全部保留；新LATEST仅重绑修复后的源码SHA及同一输入/地面，旧指针和源码回退前件见`ADOPTION.json`。
- **验证/证据**：核心599、capture66、calibration2、current19、fetch13均`-B -W error`；console JS21/Python8、capture UI33、fall UI20、preview UI55通过；两变体全部386帧来源行/区域坐标与120帧因果前缀通过。固定533帧元数据保持263原实测，765帧元数据保持279实测并拒绝31点单帧；没有原始XYZ，不冒充完整物理验证。证据根`docs/evidence/2026-10-20_concurrency_continuity_fix/`含新回归的旧实现失败日志、完整回放、FRAME_COMPARE、RECOVERY_BEFORE/AFTER/COMPARE、BASELINE_COUNTEREXAMPLE、GEOMETRY_INTEGRATION、测试日志、ADOPTION。Python3.8语法检查通过；本机没有执行板端NumPy1.17环境验证。
- **下一步独立工作**：核对板端有效输入来源及真实场景。驱动仓库默认仍为`msg_source:2` / `pcap_repeat:true`，板端当前来源未核实；不把软件几何恢复、全部测试通过或更多locked写成人体召回率/身份正确率。人体/物理效果UNKNOWN。没有改data/junction、历史证据、驱动/网络，没有部署/采集/训练/下载/NPU/HR-09或Git写操作。

## 身份可靠性轮次（2026-10-20，前一轮）

- **阶段1 采集/部署链**：FIFO 现在删除 `<staging>/<sid>/points.bin`、`meta.json`、`<sid>.bag.active` 等白名单产物并拒绝重定向；`server_close` 停录并 join；`Popen` 失败把会话转 `failed`；DELETE 对 `extracting` 返回 409。四项故障先在本地临时目录复现（3F+1E），修复后 capture 49 项通过。生产链保持 null ground/background 的诚实降级；演示 wrapper/配置/ground/background 已整理进仓库（`scripts/single_target_node.py`、`config/single_target_scene_v1.yaml`、`config/single_target_scene_20261019/`），只入库未部署。驱动默认 `msg_source:2`、`pcap_repeat:true`，`ros1_start.launch` 未覆盖；实时评测前必须核对板端有效配置。
- **阶段2 身份裁定**：a 已证实：无前驱新 history 不再直接成为旧 track 实测；0.5–3 s 缺口内需 0.2 s/3 帧且残差≤0.8 m，通过后新 id、新 action generation、旧基线不继承。b 已证实：已知非目标消失一帧后由 3 s/0.5 m 有限空间记忆继续拒绝，过期后可重新获取。c 已证实：默认 tracker `size_m=None`，尺寸门实际未生效；“ratio=3 只是偏宽”不准确；接入真实 size 后 386 帧逐字节无变化，但 ratio=3 会拒绝 0.5→0.1 m 局部支撑，故不恢复。d 预测门膨胀已加恢复期 0.8 m 边界，≤0.5 s 短缺口仍保留正常门；31 点反例 280→279 locked。e 三入口统一共享基线 3 s/15、位置 spread≤0.25 m、高度 std≤0.12 m、垂直 span≥0.4 m；代价是固定回放 36 帧 upright→unknown，跟踪仍 258 locked。f 在线解码 `preserve_rows=True`，原始 PointCloud2 行映射保留。
- **阶段3 采用/淘汰**：采用 A1 有限非目标空间记忆、A2 恢复验证+新 binding、A4 基线统一；淘汰 A3 严格尺寸门（无收益、会伤局部支撑）；路线 B 组件级成员拆分因缺点级 GT 未实施。固定 263/208 元数据保持 263 locked（历史实现 471）；31 点反例 279 locked（旧 280）；物理身份仍 UNKNOWN。
- **完整回放**：386 帧 `final_adopted/`（与 `final_verified/` 逐字节相同）partition/orientation SHA `21cb6da1…` / `a879a68f…`；`strict_size/` 逐字节相同；`before/` 为 `35cb3d…` / `496a8241…`。跟踪/获取/区域不变，变化集中在 baseline/fall 字段。固定反例没有原始 XYZ，只有元数据重放。
- **阶段4 PC 分段计时**：真实 386 帧 locked 258 帧接收→发布接受 P50/P95/P99/max=45.713/70.254/76.855/82.456 ms；候选+背景 23.770/35.189/39.242/40.976 ms；regions 11.289/19.915/22.019/23.221 ms；解码 1.831/2.770/3.495/4.786 ms。同步消费者，queue wait 近似 0；设备时间未锚定，不能算端到端。板端未重新测量。
- **阶段5 模型**：可定位雷达点集模型是 256×3 person/furniture PointNet shadow（ONNX/PT，SHADOW_ONLY，CPU PyTorch/ONNX 同输入 max_abs_error=4.53e-06，RKNN NOT_RUN）；RF/XGB 是表格 CPU 模型；没有可运行的雷达倒地权重/scaler/RKNN。未训练/下载/调用 NPU；RGB YOLO 不是雷达模型。
- **证据**：`docs/evidence/2026-10-20_identity_reliability/`（WORKLOG、ADJUDICATIONS、DEPLOYMENT_CHAINS 在 `docs/human_fall/`、PC_PROFILE_SUMMARY、MODEL_INVENTORY、完整回放、测试日志、bundle）。

## 身份可靠性边界核查（2026-10-20）

- 本次仅评价核查，未修生产源码、未改 LATEST。重新运行核心586、capture49、current19项全部通过（`-B -W error`）；完整386帧两变体与 `final_adopted` 逐字节/SHA一致，258 locked / 12 occluded / 116 unselected、baseline ready227。
- 核查时尚未修复（现已由上方并发清理与连续性轮次解决）：FIFO使用旧状态快照，合法的ready→extracting可与删除交错，已在临时目录复现bag与points被删后状态purged（既有竞态，本轮扩大到抽取产物）；`recorder.close()`超时异常会跳过extractor/FIFO/socket关闭；共享自动基线未检查相邻源时间，0.4s无回调缺口跨段累计后仍ready。
- 报告需纠正：>0.8m是相对预测位置的残差门，超门候选不会因持续3帧自动建立新binding；超时后重新要求高度和近期运动，合成静止目标可持续无法获取，代价不止“3帧+3s基线”。这些为软件反例，不构成人体效果指标。
- 证据：`docs/evidence/2026-10-20_identity_reliability_audit/BASELINE.json`（37493路径，含未跟踪非忽略文件）与 `docs/evidence/2026-10-20_identity_reliability_audit_replay/`（BOUNDARY_PROBES、可运行探针、TEST_RUNS、完整回放、SHA_COMPARE）。下一步优先解决删除并发、异常关闭与基线时间连续性，再评估真实恢复代价；板端来源与人体效果仍UNKNOWN。

## 在做什么

主线是人体识别 / 跟踪 / 跌倒（HFUS-TCMS-02）。真实现场会话 `cap_20261018_110029`（386 帧），开发入口：

**最终产品硬件只有一个 LiDAR 和一块 RK3588 开发板。** 人体判断、目标点集、跟踪、区域/姿态与跌倒必须在板端仅靠雷达数据完成，不依赖相机、PC、云端 agent 或人工选择。agent 判读和已有 RGB 记录仅作可选离线开发辅助；相机标定不属于产品前置条件。纯雷达路线见 [HUMAN_POINTSET_METHOD.md](HUMAN_POINTSET_METHOD.md)。

完整开发调试方法见 [DEVELOPMENT_DEBUGGING.md](DEVELOPMENT_DEBUGGING.md)。当前是**接口已接通、生命周期有软件回归，265/267 个实测帧恢复几何区域；目标成员/人体身份仍未验证**，不能概括为“单目标链路已经完成”。按整条链持续定位和回归，不等用户逐项派工。

- `sidequests/hfus_tcms_02/realdev/current/` — `run.py` 逐帧跑 `project_regions.estimate`（PCA 分区区域）+ `project_fall.FallRuntime`（跌倒状态机，confirmed 关闭，最高 `suspected`），`server.py` 回放服务，`index.html` / `app.js` 页面。
- 生产链 `src/human_fall_detection/` — 几何候选 → 单目标跟踪 → 跌倒状态机；阈值在 `config/perception.yaml`。
- `core/target_acquisition.py` 已接入 current、`FallNodeCore` 和 `ReplayPipeline`：首次获取默认要求地面相对高度P90在0.8–2.2m、同一测量历史最近1.2s至少5帧的稳健净位移≥0.3m，再由唯一合格候选持续至少0.6s/5帧才锁定。断流不累计；已锁定后不再要求直立高度或运动，静止/蹲倒继续关联；超时/歧义后须重新满足获取门。
- `core/candidate_history.py` 在三个自动入口内维护因果历史：只用上一帧实际观测、按0.1m支撑体素与中心连续性关联，绑定session/时间/epoch/坐标/地面SHA/帧序号/来源行；candidate_id只在本帧有效。成员/结构仍作诊断，不当人体分类；新获取门用同history的来源点中位中心建立有限运动窗，未用终身累计位移。初始静物保持semantic=unknown，不在线吸入背景；持有不强制history_id不变。合并/分裂成员增删仍对全部直接前驱取并集。
- current 默认区域契约 `target_ground_v1`：以同一绑定地面法向判直立，以目标自身 PCA 分区，不再用旧会话绝对 RAW ROI 拒绝整帧；输出仍是实际 RAW 来源行中位数。`--region-contract legacy_raw_roi` 保留旧域对照，点数/退化/短支撑/冲突门未放宽，低姿态不补区域。
- 输入范围与区域契约分开记录：foreground 始终使用历史账本/ROI；raw 的 `historical_roi_applied=false` 仅表示没有使用该历史 ROI，自定义 `--search-bounds` 仍会裁剪并独立记录在 RUN.search_bounds，不能把它读成“无任何输入范围限制”。
- current 原始帧入口和 `scripts/fall_replay.py` 默认自动模式。`FallNodeCore(..., target_mode='automatic')` 可无选择请求离线运行；核心旧调用默认保留 manual。板端自动临时入口已按用户授权激活，生产默认配置未改。

## 怎么跑

```powershell
# 回放服务（当前入口）
python -B -W error sidequests/hfus_tcms_02/realdev/current/server.py --port 8935

# 逐帧运行（输出必须落在证据目录）
python -B -W error sidequests/hfus_tcms_02/realdev/current/run.py --out docs/evidence/<date>_<topic>/raw --empty-prefix-frames 50

# Python 测试
python -B -W error -m unittest discover -s src/human_fall_detection/tests

# PC 总控制台
pc_apps/console/open_console.bat
```

`--empty-prefix-frames 50` 显式使用旧记录声明为空场的前 50 帧，逐帧消费完才冻结体素背景；它是开发输入假设，不是新 GT。默认不猜空场，未提供背景可能因静态场景竞争而拒绝锁定。可用 `--session`、`--ground`、`--background`、`--search-bounds`、`--candidate-settings` 指定绑定；默认搜索为新命名变体 `single_target_geometry_v2.json` 的传感器量程/离地高度范围，不再用旧 ROI。历史账本仅在 `--pipeline foreground` 对照路径读取。

## 冻结背景精确占据查询与第二次真人验证（2026-10-20）

- prepare_background仅对私有冻结cells预编译≤800万bool格占据表，实际现场背景4,348,182字节。量化仍float64/floor/int64，先判query范围再减偏移；负边界、nextafter、极端query与背景坐标、空集、普通可变cells/替换cells/cell_m变化均保持原结果，超大范围/超int64背景回退原集合。背景内容/候选门限未改，不在线学习静物。
- 同记录f160/f341配现场冻结背景，板端Python3.8/NumPy1.17交替：23492/23301点背景查询P50 13.81/12.84→2.97/2.95ms；完整候选32.45/32.55→21.63/22.64ms，逐点mask及snapshot字典相同。PC候选17.74/19.11→14.34/15.41ms。输入非本轮现场原始帧，不据此宣称现场吞吐提升的全部归因。
- 574核心、18current、console HTTP通过；板端6项背景定向通过，-B -W error。初版测试误要求NaN转换在各NumPy都报warning，1.17可返回mask；已改为在同运行时比较原/新结果或异常。两模式×两变体各386帧账本SHA均与上一轮相同，1544来源/1544对坐标显示及120帧前缀通过。deepcopy/pickle仍数值相同但NumPy可能使私有缓存数组可写，生产无此消费路径，不将该边界称严格深拷贝冻结。
- 新60文件7eddd07c包仅改lidar_candidates源码，临时根`/tmp/ldiar_single_target_live_20261019_1622/background_dense_20261020_7eddd07c`，PID36427，旧36126可回滚；源SHA/ROS注册/绑核及driver/bridge/HTTP、地面/背景/显示地面不变。首次20秒193帧均unselected、P50/P95 31.30/34.37ms、增丢0，仅运行集成。
- 用户再次完成走动、站稳、离场；80秒765处理帧：435unselected/280locked/49occluded/1lost。首锁P90 1.637m、近1.14s/12帧实测净移0.661m；279帧连续实测后末段遮挡，无known_non_target误伤前段近身碎片的证据。第280次实测为遮挡2.28s后无前驱31点高簇（P90 1.865m），相近固定位置曾有独立小簇，物理身份UNKNOWN，单独列出，不计作正常人体恢复。随后释放，用户完成后另6秒58/58 unselected、队列不增长；全程suspected/confirmed/事件0。765候选/显示wire与764共同RAW头绑定通过，基线/区域来源无失败；精确动作时刻、点级GT与人体效果UNKNOWN。
- 全280锁定process P50/P95/max=76.49/130.41/143.94ms，receive→finish=119.93/181.15/256.79ms；首连续279/286源帧约9.410Hz，增丢7，不能用掺2.28s遮挡的8.77Hz当吞吐。相邻繁忙间隙（发布+下一解码等）P50/P95=17.50/31.83ms，既有process_s不含它们，下一步分段定位。与上轮263实测/46丢为不同动作/输入，只作现场对照；本轮P95<150ms但零丢帧仍未达标。
- 证据`docs/evidence/2026-10-20_background_dense_lookup/`含37167路径派生baseline、源码前件/随机与fallback测试、PC/BOARD配对样本、四回放/INTEGRATION、包/切换/观测/PERSON_ANALYSIS及SHA。候选history的removed临时列表仅省约0.075ms PC、JSON紧凑化仅省字节不省CPU，未加入无效改造。无原始会话录制、训练/下载/NPU或HR-09。

## 真人离场后的低物体接管修复（2026-10-20）

- 用户声明本轮全程走动/站立、结束已离开视野，没有跌倒；精确动作时刻及点级人体GT仍UNKNOWN。60秒533处理帧中，前263个原目标实测后遮挡11帧，seq12170504开始同一t0001接上早已独立存在的低候选h000143，继续208帧，其中193帧suspected；另5秒用户离场后49/49仍锁定该低物体，confirmed与事件均未开启。
- 根因是遮挡预测门随时间扩张：原目标末次与h143中心距3.489m，1.244s后预测残差3.675m小于3.910m门，原基线/下降episode因同ID被带给不同支撑。不是近地时长跨缺口复发；首次恢复已正确observation_gap=True、near_ground=0、descent=None。
- 共享TargetAcquisition在成功实测时记录其他历史：已观测至少5帧、当前来源点中位中心与目标在地面切向距离>1.5m，作为当前目标的已知独立支撑；沿现有merge/split谱系传播，持有/遮挡时拒绝接管。失锁重新获取时清标签，重新满足高度+近期运动门；不对已锁目标强加直立或运动要求，不强制history_id永不变。
- 固定现场候选/真实history摘要重放先精确复现旧533帧决定（0差），修复保留全部263原测量、取消208次h143续接，无新增测量。没有录原始XYZ，不能把该决策重放称新XYZ整链跌倒验证。最初“所有并存簇都标负”的方案误伤人体碎片，已保留失败产物并改用1.5m切向分离；新增近身/沿法向分裂、低物体接管、标签退役及混合谱系回归。
- 两模式×两变体完整386帧回放、1544来源核验/1544对RAW-ground显示及120帧前缀通过。默认两份SHA逐字节相同；变化保持两份仅获取拒绝诊断/簇disposition投影变化，其余跟踪、历史、成员、区域、标定、跌倒逐值相同。572核心、17定向、18current、console HTTP及板端Python3.8/NumPy1.17的17项通过，均-B -W error。
- a3d72335包仅替换target_acquisition源码；临时根`/tmp/ldiar_single_target_live_20261019_1622/non_target_guard_20261020_a3d72335`，PID36126，60文件SHA/实际ROS节点/绑核4–7核验。旧e67a6f8d入口保留，driver/bridge/HTTP启动身份和地面/背景/显示地面SHA不变。随后20秒189处理帧全部unselected、无suspected，新增丢帧4；场景已变化且重启清历史，该窗口只证明运行集成，不单独证明接管修复或无人吞吐达标。
- 性能分段纠正：471个locked混合统计77/150ms包含208帧仅40点中位的错误物体。原目标263帧处理P50/P95 88.64/163.05ms、接收到完成144.58/239.98ms、8.206Hz，46次丢帧均在原目标段；process_s不含解码/发布，需继续优化。人体识别与移动椅子效果UNKNOWN；无前驱的新history、1.5m内独立物体仍未解决，混合谱系可能保守失锁。至少5是历史总实测数，距离门只在当前帧判断，不称连续5帧分离。
- 证据`docs/evidence/2026-10-20_human_entry_person/`与`docs/evidence/2026-10-20_non_target_history_guard/`，保留用户动作声明、现场分段、固定候选对照、失败初版、完整回放/字段归因、包/切换/观测/测试/SHA。无原始会话录制、训练/下载/NPU调用或HR-09；下一项是解码/背景查询与发布开销的固定输入性能对照。

## 首次获取需高度与近期实测运动（2026-10-20）

- 用户要求先框定人体高度、确认在动再锁定。新默认human_entry_gate使用绑定地面的height_m.p90∈[0.8,2.2]m；只对首次/重新获取生效，保留整份目标点集，不裁去人体低处点。初始静止或已处低位的目标不会新建锁，这是本策略的边界；高度+运动仍不是人体身份GT，semantic保持unknown。
- 近期运动窗1.2s/最多64个同history实测中心，至少5帧，首3/末3中心中位数距离≥0.3m；再满足原0.6s/5帧持久性。无运动时没有唯一静物fallback；旧位移会过期，坏高度、断流、绑定/历史换代重开证据。中心复用CandidateHistory已从source_rows重算的median，候选元数据单独漂移不能伪造运动。锁定/预测保持分支不施加初始高度或运动门，允许站稳和低姿态。
- 新旧各背景/变化保持两输入×orientation/partition，共8份386帧最终账本。legacy四SHA与上一轮逐字节相同；new背景首锁f107→116（11.092→12.025s）、实测267→258，无背景变化保持f122→124（12.647→12.854s）、实测240→238。前景/簇来源成员不变，共同实测目标点集/包围盒/中心/区域nodes零差异，1544条来源核验/1544对RAW-ground显示核验及120帧因果前缀通过。背景f370–373的406/319/222/32点低位部分可见帧仍同ID实测，不能解释为真实蹲倒GT。
- 获取延后使基线ready背景f115→123、变化保持f129→131，首次有效标定分别f128→130、f136→138。共同帧当前边measurement零差，r08字典的累计历史不同已单独核验；原节点测量按新获取/reset调度重放可复现新标定，未改r08或区域门。共同帧额外unknown仅为基线尚未ready阶段，未隐藏这部分等待。
- 568项核心、13项新门定向、18项current、console HTTP通过（-B -W error）；板端Python3.8/NumPy1.17的13项定向通过。上轮现场元数据的单候选反事实回放中，两组低候选旧规则各333帧locked、新规则0；这是元数据软件对照，无物体/人体GT。
- 继续既有临时入口授权，激活新目录 `/tmp/ldiar_single_target_live_20261019_1622/human_motion_20261020_e67a6f8d`，/single_target_live PID35611、绑核4–7；60文件包SHA `e67a6f8d9c3e7ef5f552d8444484c3f6cac3365715ef0473ae30ab28d3d75829`，perception_human_motion_v1显式记录参数。现场30秒290帧均unselected/no_qualified_candidate，三个低候选被高度或原支撑跨度拒绝；源约9.65Hz，process P50/P95 41.95/97.22ms、queue_dropped增量0、suppressed0，区域/特征不泄漏。驱动/bridge/HTTP启动身份、地面/背景/显示地面SHA未变；有人锁定性能、移动椅子及人体效果仍UNKNOWN。
- 证据 `docs/evidence/2026-10-20_human_entry_gate/`：BASELINE、前件与diff、最终8份回放/比较/标定归因、低候选反事实、新profile与包、板端探针/切换/观测、测试及console。`--legacy-geometric-acquisition`仅保留旧流程对照，正式自动默认采用新门；未训练/下载/调用NPU或开启HR-09，confirmed关闭。

## 板端优化激活与辅助流取时修复（2026-10-20）

- 用户明确答复“切换临时入口并验证”。先激活已验证的df32674e包，再将辅助流取时修复打为3b1e4eb5包；该轮目录 `/tmp/ldiar_single_target_live_20261019_1622/optimized_clock_20261020_3b1e4eb5`、节点PID35319现由上节新门版本接替并保留回滚。原wrapper给main传入的remap不会进入rospy，已以实际进程argv指定 `__name:=single_target_live`，话题不变。
- 最新35秒/339个唯一源帧：均 unselected，3个几何候选持续竞争；源跨度速率9.6465Hz，处理P50/P95 43.03/98.52ms，接收到完成P95 115.18ms，queue_dropped增量0、suppressed 0。切换前12秒116帧亦无锁定、处理58.24/119.24ms；这是相邻现场窗口，不能当固定输入微基准。优化后锁定耗时、人体/移动家具效果仍UNKNOWN，不以空目标吞吐宣称有人达标。
- 修复worker解码前取now、辅助回调在解码期间更新造成的负age/假stale：process/status_state以可注入now_fn在同一core锁内取时；watchdog替换旧的流freshness理由。显式回放时间不变，timebase对负age/真实超时的拒绝不变。首次优化窗口339帧中IMU331/device141次负age；修复后各339/339 fresh、负age/旧stale码均0。
- 555项核心、27项定向、18项current及console HTTP通过（-B -W error），板端Python3.8/NumPy1.17两项定向回归通过；默认/变化保持×两变体四份386帧回放SHA仍与原运行一致。现场339/339候选与显示wire header绑定通过，338条共同覆盖RAW帧头匹配；未保存原始点云，未重新验证实时XYZ中位数或浏览器渲染。
- 60文件源码包SHA `3b1e4eb53d6438936386eaa8793cdcc82aa1442b28d1a06ffa86b3d53a2f44bf`。驱动PID102、bridge105、HTTP174/32002启动身份未变；地面、背景和显示地面SHA未变，默认release/驱动/网络未改。页面仍用下方8936入口。
- 证据 `docs/evidence/2026-10-20_optimized_live_switch/` 与 `docs/evidence/2026-10-20_locked_clock_freshness/`：部署清单/回执、前后观测/显示帧头、CLOCK_REPRO、回放SHA、测试与console核验。现场没有锁定帧；已提出可选单人进入验证，未获动作输入，不要求人工标注或复核。没有可直接调用的雷达倒地权重/scaler，NPU未调用，confirmed仍关闭。

## 连续实测证据与回放基线修复（2026-10-20）

- 修复三项确定性软件缺陷：FeatureExtractor 保留有限实测历史，但预测/无候选/无地面/无高度/非法时钟或超过0.3s观测缺口后重开连续段；拟合与近地时长不跨段。普通缺口只触发 observation_gap，不当作换人/epoch重置，FallStateMachine 重置连续计时并保留 episode 去重。恢复高度中途不达门也会清恢复计时；ReplayPipeline 补传 selection_version / calibration_version，让匹配基线能被两个消费者使用。
- 合成对照：预测缺口恢复的近地时长0.4→0s；未回调1.8s的缺口不再直接suspected；1.1→0.8→1.1m的恢复中断不再提前upright；同绑定ready基线从被拒绝变为可消费。不宣称这些合成输入代表人体准确率；confirmed仍关闭。
- 553项核心、27项定向、18项current及console HTTP通过（-B -W error）；板端Python3.8.10/NumPy1.17.4内存24项逻辑回归通过，无文件落盘、无模型调用、无服务切换。四份386帧完整回放SHA与CPU优化前相同；该开发会话没有短缺口后恢复，修复效果由新增合成反例证明，整段用于无回退对照。1544条来源审计/1544对双坐标检查通过。
- 证据 `docs/evidence/2026-10-20_observation_continuity/`：temporal_before/after、BOARD_LOGIC_PROBE、REPLAY_PARITY、INTEGRATION、测试日志、LOCAL_BUNDLE（60文件/952320字节，SHA df32674ecfd7db25e987d95116872f6f7bf35765c4386d34a126b6fdad954e69）。该包随后已按用户明确授权切换，当前又叠加辅助流取时修复，见上节；原证据保留本地准备时的状态。
- 本地与板端只读盘点均未找到可直接运行的雷达倒地权重；板上只有YOLOv8n图像模型资产，资料里的DGCNN-GRU缺权重及scaler，PointNet shadow非倒地。仍可自主尝试替代方法，但不借此自动训练/下载或开启HR-09。下一步需实际实时队列/有人场景验证及匹配模型；不能把当前软件回归当成项目效果已完成。

## CPU 链路持续优化（2026-10-19—20）

- 显示连续布局用整点字节视图抽样，padding 仍走原逐行路径；候选来源行使用 ndarray.tolist，复用已算高度分位数。空间组件在 ≥1024 点时将必连通的 2×2×2 原体素块合并遍历，以 8 位占据掩码严格检查原 26 邻接；小输入和超大整数键保留原路径，分组/排序不变。
- 冻结背景通过显式 prepare_background 在 core 构造、ReplayPipeline 背景赋值及 current 加载/冻结时准备一次；私有不可变体素集合免除逐帧重建。原 JSON、空背景语义、普通可变输入 API 和替换背景行为保留，不在线学习背景。
- RK3588 Python3.8.10 / NumPy1.17.4 只读配对探针：7400 点区域+r08 P50 95.77→28.76 ms（含上一轮区域数组优化）；49100 点连续显示抽样 4.62→0.220 ms；记录 f160/f341 候选完整处理 42.04/41.69→30.72/32.82 ms。区域/标定、候选快照、组件、显示字节均逐值一致。输入来自旧记录与合成区域点集，无 ROS 采集、无部署或服务切换；不能代替现场队列/发布年龄结论。
- 最终两模式×两变体共1544条记录的四份 SHA 与原 default_final/change_hold_final 相同，1544条来源行审计和1544对 RAW/ground 显示检查通过。核心546项（-B -W error），边界 oracle、float32、超大键、背景脱离/替换和显示尾字节检查通过。证据 `docs/evidence/2026-10-19_pipeline_continuation/`，最终回放 `default_prepared/` / `change_hold_prepared/`，核验在 `prepared_validation/`。
- 本地算法静态盘点：有 DGCNN-GRU 雷达时序倒地源码（20帧×369点XYZ），但资料树无对应已训练权重/RKNN；现有 PointNet ONNX 是256点整簇 person/furniture，RF 也是 CPU 研究对照，不能当现成 NPU 倒地模型。未训练/下载/开启HR-09。用户已要求效果不好可尝试替代方法；下一增量先修观测缺口被计入持续低位的软件问题，人体/物理效果仍 UNKNOWN，confirmed 关闭。

## 区域链路性能优化（2026-10-19，本地完成）

- `project_regions.estimate` 直接向冻结 normalize 传 float64 local 数组，并将返回的 `norm['xyz']` 一次转 ndarray，13 次 observe 共用；不改冻结 S07F、r08、门限、区域契约、候选/背景/地面与跌倒规则。
- PC 同输入交替微基准（包含 r08 更新）：7400 点 P50 22.79→7.84 ms（2.91×）；四个记录目标点集 2578–2999 点 10.81–12.60→4.51–4.60 ms（2.39–2.79×），区域/标定逐值一致。这不是 RK3588 或在线队列结果。
- 默认显式背景和无背景变化+保持两模式，各 386 帧×orientation/partition，共四份逐帧文件 SHA 与原运行完全相同；1544 条来源行/绑定审计、1544 对 RAW/ground API 显示坐标检查通过。共享核心 542、current 18、WebUI 20/55、console 21 JS / 8 Python 通过，Python 均 -B -W error。冻结参考三个关键文件 SHA 未变。
- LATEST 与新启动 console 已采用上述新 default；console HTTP frame341 仍 2337 目标点、13 区域、1 已标定连接。自动审批以 `blocked by policy` 拦截了 PC 8935 重启（未执行命令），现有 8935 仍缓存 `2026-10-19_single_target_live/default_final`；其数值与新运行逐帧 SHA 相同，但不能声称服务已加载优化源码。
- 证据 `docs/evidence/2026-10-19_region_array_fastpath/`：REPLAY_PARITY、PC_BENCHMARK、INTEGRATION、FROZEN_SHA、CONSOLE_CHECK 与测试日志。板端 bundle 未替换、未现场采集；优化后板端锁定帧耗时、9.65 Hz 下 queue_dropped 与移动椅子反例仍待实测，人体/物理效果 UNKNOWN，confirmed 关闭。

## 单目标实时临时入口（2026-10-19）

- 用户要求跑单人实时，随后明确空场、要求配平并复用以前算法。板端 `192.168.31.58` / `slam-localization` 中从 `/innolidar_points` 实时读取，临时根 `/tmp/ldiar_single_target_live_20261019_1622`；初始节点 PID 33396，当前优化节点见上节，HTTP PID 32002未变。未改驱动、其它既有发布服务、不可变 release 或默认配置。
- 页面：<http://192.168.31.58:8936/leveled/?prefix=/single_target_live/&points=/single_target_live/display_points&ground=display_ground.json&v=live-reuse-final>。已在用户原标签页重载并连接；按钮为“配平候选 · 未物理验证”，不再等待绑定。脚本带内容版本，修复缓存旧脚本问题。
- 复用共享候选/固定背景、TargetAcquisition、候选历史、单目标跟踪、生产 StanceBaselineCollector 和跌倒状态机；以同一实测目标来源行调用原 `project_regions.estimate` / `target_ground_v1` 与 `r08 CalibrationLayer`，13 区域/12 连接在同一显示变换下呈现。无目标、预测、失效、断流或绑定换代不输出区域证据。区域为点集统计，不是人体关节；confirmed 关闭。生产基线仍是既有 3 s / 15 观测，current 回放基线是既有 0.6 s / 8 观测，不宣称两入口整链数值相同。
- 根据用户空场声明，用既有 build_background 冻结 50 帧、2,455,449 点的体素背景；未保存原始帧会话，不在线吸收静止物体。背景 SHA `3563e8643a2cbc507c08641fb6aca06eae2988f501e3c822da3a622f01d7ef8a`，两个实验门均关闭。独立后续 20 s / 194 帧与最终 15 s / 145 帧均全部 unselected、0 候选、0 锁定；最终 145 帧无区域输出，处理约 9.60 Hz、P50 45.3 ms / P95 99.9 ms、接收到完成 P95 116.4 ms，队列丢帧 0。只证明这两个声明空场窗口，人体效果 UNKNOWN。
- 沿用现有地面拟合与 ground_derived_basis，仅从 RAW z<0 选择拟合输入、原有效性门不变。独立四帧地面支撑显示残差 P95 ≤2.71 cm，法向差 ≤0.219°；显示平面绑定 live calibration/source，物理水平与人体 GT 均 UNKNOWN。显示变换不写为运行可用 ground_derived 标定。
- 542 核心、17 current、20 WebUI 测试通过（Python -B -W error）；默认和变化+保持两种完整回放共四份逐帧文件 SHA 与原运行相同。145/145 state 与候选协议、地面绑定通过；原页无 console error，console --check-real-fall 和 PC 8935 API 通过。源码 guard 包含新的共享 region_runtime。
- 首轮用户配合单人进出场观测已记录（17:21–17:22，`docs/evidence/2026-10-19_single_target_live_person/`）：60 s / 486 个唯一源帧；锁定窗口只有 t0002，67 locked / 28 occluded / 1 lost，失锁后 272 帧、28.093 s 保持 unselected。基线锁定后 3.836 s / 15 样本 ready，53 实测帧 ready、52 帧特征已绑定；区域 64/67 帧有支撑、9 帧 13/13，26 帧有本帧有效已标定连接（最多 2 条）。绑定与来源行子集审计 0 失配，预测/非锁定不泄漏点集或区域，事件 0、confirmed 关闭。精确动作时间与人体/点级 GT 仍 UNKNOWN。
- 现场性能尚不达源速率：锁定段相邻实测间隔约 4.03 Hz，处理 P50/P95 220.6/303.3 ms、接收到完成 P95 406.6 ms，队列累计增丢 93 帧；27 个相邻实测间隔 >0.3 s，同一 t0002 对应 34 个 history_id（evidence_only）。下一优先项是定位/优化有人时板端热点并复测历史连续；不能用空场 9.6 Hz 或整窗口中位数宣称有人实时达标。末帧只剩 81 点，区域拒绝；4 帧 low_posture_unclassified 不解释成真实蹲下/跌倒。本轮未改算法/阈值/背景/地面/运行进程；未录原始点云会话。页面末态 DOM 读取超时，本轮不宣称新增 UI 验证。
- 证据：`docs/evidence/2026-10-19_single_target_live/`，见 SUMMARY / LIVE_CHECK_FINAL / REPLAY_PARITY_FINAL / PAGE_ORIGINAL_FIXED / SOURCE_CHANGE。已补一段用户配合单人进出场软件输出检查；家具移动、多人、完整遮挡与真实跌倒效果仍未验证，人体识别效果 UNKNOWN。未 commit/push/reset/checkout/clean，未动 data/junction，未训练/下载权重/开 HR-09。
- 点云显示模式可选（18:00–18:05）：页面新增“点云 抽样/全量”按钮，全量接 `/innolidar_points`（每帧 49100–49123 点全下发，约 11.9–14.8 MB/s），抽样仍为节点显示流（12000/49100 s4）；切换即换订阅话题并重连 bridge（新流首帧约 1–3 s），模式记 localStorage、刷新保持，换流清按话题缓存。只读板端 4 s 采样：全量 bridge 24.0% 单核 / 节点 85.2%，抽样 bridge 18.5% / 节点 87.8%，算法输入输出与节点 PID 33396 未变。同时修掉切换暴露的既有缺陷（重连后首帧早于 state 到达时 `hfApplyDisplayGround` 读 null lastState 抛异常丢帧）。差异、读数与复现脚本见 `docs/evidence/2026-10-19_point_stream_toggle/`；验证窗口为空场，真人目标框/区域在全量流下的对齐未实测。

## 最新人体范围调查（探针，尚未接入生产获取）

此前用户授权调用 RK3588 资源寻找人体点范围判断方法，完成了以下开发探针。后续硬件澄清已将相机限定为已有离线辅助材料；下列 RGB 结果不构成产品路线。实施路线与具体边界见 [HUMAN_POINTSET_METHOD.md](HUMAN_POINTSET_METHOD.md)，探针证据根 `docs/evidence/2026-10-19_human_membership_probe/`。

- RK3588 现有 USB 相机、YOLOv8n RKNN 模型和 NPU 可用；通过 stdin 输入已有 JPEG，16 个样本中 12 个有 person 输出，单次推理约 62.6–108.2 ms。这不是人体准确率或整链实时结论，模型 SHA 和版本警告已保留。
- 两段已有 RGB 联合会话 cap_20261015_224744 / cap_20261015_224823 有相机字节流和接收时间。没有现成相机内参/雷达外参，真实捕获偏差与时钟偏差未知；时间最近的相机框不能直接变成雷达点标签。当前主会话没有 RGB。
- 由 agent 查看无算法框叠层的 RAW 多视点，记录 f160/f341 保守身体核心弱标签 621/315 点，包络内另外 1711/1997 点为 UNCERTAIN，来源行审计通过。明确 blind=false、完整人体=false、独立真值=false；不报告 purity/recall，不把包络外自动当背景。
- 仅消费过去返回的角格可见性变化 cue 已在 386+178+48=612 帧运行，不声明空场，不将静止目标吸收为背景；量化抖动与传感器运动未排除，静止目标不持续产生 cue，故未接入自动获取或当人体掩码。
- 36 项 AI 工具测试、current 14 项均以 -B -W error 通过；完整 386 帧×2变体回放文件 SHA 与 raw_reviewfix 相同。未修改算法默认/原始数据/板端服务；现有 snapshot 接口会返回 idle 缓存的风险已记录，未把缓存当现场。
- 后续实质工作：雷达人体判别、共享的因果候选历史与获取、静止目标保持、目标成员归属、区域唯一支撑和跨场景回归；开机即静止是必须覆盖的反例。纯几何若不足以区分家具，需要评估雷达专用语义能力，不能以运动筛选替代人体识别。模型训练/下载/HR-09不因本次澄清自动开启。新工具与弱标签不是整条人体链完成证明，也不新增用户逐点标注前置条件。

## 当前采用结果（开发数据，无人体真值）

- 行为参考证据根：`docs/evidence/2026-10-19_change_acquisition/`；LATEST / 新启动 console 现绑定 `docs/evidence/2026-10-20_identity_reliability/final_adopted/`（显式空场背景，实验门关闭；跟踪/获取/区域与 `identity_only` 相同，baseline/fall 因三入口统一而改变 36 帧）。既有 PC 8935 仍缓存旧运行，不能声称已加载本轮源码。前一轮成员账本与可分性证据仍在 `docs/evidence/2026-10-19_novelty_acquisition/`。
- 行为变化：API/页面逐帧显示 `candidate_history` 的 history id、观测帧数、跨度、关联状态、支撑冲突数、结构/高度分层及实际来源行；history id 不再复用每帧重排的 `candidate_id`。历史为 `evidence_only`，目标获取/跟踪/区域/姿态/跌倒数值与显式背景基线逐值相同（核心与历史非成员字段 0 变化）。显式背景最长连续历史 27.78 s；无背景 25.81 s。
- 成员账本修复：合并/分裂时 `membership.added_source_rows` / `removed_source_rows` 现在对全部直接前驱的支撑并集计算；新增 `compared_history_ids` 和更明确的 `comparison`。显式背景 280 个历史记录、无背景 3766 个历史的成员字段变化；逐帧核心输出 0 变化。完整 386 帧重复回放 SHA 相同，前 120 帧与完整回放前缀逐字段一致。
- 显式背景（前 50 帧声明空场）仍是 frame 107 / 11.092058 s 首次锁定，267 locked / 12 occluded / 107 unselected；区域仍为 265/267 实测帧有支撑，341 帧 13/13 区域、1/12 已标定连接。该背景是开发输入假设，不是人体 GT；不能偷偷带入无背景方案。
- 无背景同输入仍 386/386 `ambiguous`，没有自动锁定。候选历史能稳定关联已观测表面，但仅凭持续存在、点数和形状不能安全回答“是不是人”。
- 固定背景边界（A/B，开发实验，非人体 GT）：用声明空场 0–49 帧建背景，参考目标在 190–330 帧 141/141 全部保留、340–373 帧 34/34 保留；改用人已在场的 140–189 帧建背景后，190–330 帧参考目标平均只保留 3.66%，0/141 帧保留超过 50%，平均前景仅约 122 点。残留的 48–59 点小碎片仍可能 100% 落在目标行内，若只按“候选是否像目标”判断会把碎片当人。结论：固定背景只能做前景隔离/显式对照，不能识别人；人在背景学习期间在场会被吸收。证据 `docs/evidence/2026-10-19_fixed_background_boundary/`。
- 无背景变化获取（实验，默认关闭）：新增共享 `--change-acquisition`（唯一持续运动历史作为获取线索）和 `--history-hold-gate`（锁定后只接受同一 history id 的观测）。无背景 386 帧：仅变化门 f122 锁定、264 locked，但退出后 12 帧误锁静态家具（f374–385 目标行 1334–1350）；变化门+历史保持门 f122 锁定、240 locked / 24 occluded，所有已观测帧与显式背景参考目标重叠 100%，退出后 0 帧误锁家具，代价是 f365 起因历史身份冲突转遮挡。显式背景加两个门仍 267 locked / 12 occluded、frame 107 锁定，逐帧核心输出与采用运行一致。该模式仍是几何获取，不是人体识别，移动家具/椅子同样可能被获取；未采用为默认。证据 `docs/evidence/2026-10-19_change_acquisition/`。
- 人体/家具可分性检查（单会话、非独立真值）：267 个有参考目标的帧中，266 帧能在无背景候选中找到与显式背景目标重叠 ≥50% 的候选；其余 2338 个候选观测里，229 个能通过一组宽松的“类目标”形状条件。单特征池化 AUC 最高 0.963（scattering），但逐帧 top-1 最高也只有 244/266。一个更窄的三条件规则（1500–5000 点、scattering ≤0.05、至少 5 个高度层）命中 256 个目标帧，但仍有 6 个非目标观测命中（5 个在显式目标出现前，1 个在 f369 仅 36.9% 目标重叠），并漏掉 11 个入场/退场目标帧；其绝对点数下限会排除更远或更小的静止人体。未采用，避免把单会话阈值当人体分类器。
- 场景检查：f0–385 有静态家具/多候选竞争；f101–120 行走进入；f140–165 进入后静止；f180–330 原地抬臂等动作；f340–373 离场/局部可见；f374–385 无实测目标。f372/373 只是离场局部可见，不是已验证蹲下/跌倒。缺真实开机即静止人体、已验证低姿态、双人竞争、完整遮挡。
- 性能：本轮 PC 串行回放 P50 72.5–79.3 ms / P95 138.6–150.5 ms / max 0.44–1.02 s；源帧间隔约 103.664 ms，P95 仍超间隔。板端整链性能 UNKNOWN，未把 PC 数字当板端结论。
- 测试：共享核心 537 项、current 14 项、WebUI 18/55 项、console 21 项 JS + 8 项 Python 通过（Python 均 `-B -W error`）；Store 772 帧×变体双坐标、HTTP 样本、实页 341 与 console `--check-real-fall` 通过。仍未知：人体/点级 GT、真实身份与跌倒效果、物理配平与板端性能；confirmed 保持关闭。

## 上一轮自动链路基线（只读对照）

- 证据根：`docs/evidence/2026-10-18_single_target_auto/`；页面 LATEST 绑定 `raw_final_v2/`，PC 服务 `http://127.0.0.1:8935/`。
- 386 帧 × 2 变体：首次获取 frame 107 / 11.092058 s；searching 101 / acquiring 6 / locked 267 / occluded 12；单一 `t0001`，本会话无重获。重复完整回放逐帧一致，前 120 帧不访问未来帧且结果与完整回放前缀一致。
- RAW 三维 5 cm / 26 邻域连通簇是共享候选点集，页面不再独立挑最大簇；每帧保留全部前景、全部簇及排除原因、目标来源行、版本、实测/预测标记。框、特征、区域输入绑定同一来源行，预测没有目标点。
- 341 帧：水平聚类误并离散残留曾使框宽 **2.195 m**；三维连通修正后 **0.954 m**（2337 / 2462 前景点，125 未选点、64 簇）；160 帧 0.674 m，183 帧 0.708 m。旧 run_04 的 0.91 m 来自不同 ROI/背景输入，不能当新目标点的 GT，也不再以“看着合理”证明是人体。
- 现有区域模块有固定研究域，新目标超域的 267 帧明确 `OUTSIDE_REGION_DEVELOPMENT_DOMAIN`、区域 UNKNOWN，不裁剪目标来凑旧域。姿态输出 upright 253 / unknown 127 / low_posture_unclassified 6；confirmed 关闭、事件 0，均非效果指标。
- 软件证据：生产 517 项 / current 10 项单测、JS/console 回归、772 个帧×变体双坐标 API 检查、148 帧合成生产核心/ReplayPipeline 生命周期、run_04 全帧数值对照、24 个已有会话元数据只读盘点。未提供背景的完整 386 帧均因竞争保持 ambiguous，无强选。详见 `final_validation/`、`spatial_validation/` 和 `TESTS_SPATIAL.json`。
- PC 串行回放 `raw_spatial_perf/partition_timings.json`：P50 79.6 ms / P95 116.2 ms / max 552.8 ms（包含背景冻结等开销）；源帧间隔约 103.664 ms。尚不满足“已证明实时”的结论，板端性能 UNKNOWN。
- 地面变换沿用开发产物，`physical_verified=false / runtime_eligible=false` 不变；真实原始会话回放与合成生产核心测试分开记录，不把研究配平提升为板端物理认证。

## 上一版基线（只读对照）

- 绑定运行：`docs/evidence/2026-10-18_hfus_project_dev/run_04`（386 帧 × 2 变体，默认 partition，ground/RAW 可切）。
- 跟踪 / 跌倒：单一 `t0001`（locked 267 / occluded 15 / unselected 104）；upright 258 / unknown 127 / low_posture 1；suspected 0、confirmed 0、事件 0；`confirmed_enabled=false`。
- 目标连接标定：210/386 帧有标定，最大 10/12；`UPPER_A|OUTER_A`、`UPPER_B|OUTER_B` 从未达标，服务端标 `short_sparse`。
- 前景 / 背景 / 支撑行可逐帧重建，0 帧失配；点级 GT 缺失 → purity/recall 为 UNKNOWN。
- 主体框 = RAW 中最大连通前景簇（5 cm 体素，26 邻域）经同一地面变换；全部前景范围另存 `bbox_foreground` / `outlier_points`。341 帧框宽 1.65 m → 0.91 m。
- 测试：`test_coordinates` 2/2、`test_regions` 3/3、`test_fall` 4/4、`point_membership` 7/7、console 8/8 + 21/21。
- 证据：`docs/evidence/2026-10-18_hfus_project_dev/`（`BODY_BOX.json`、`API_CHAIN.json`、`PAGE_CHECK.json`、截图、`TESTS.json`、`CONSOLE_*`）。

## 已知阻塞 / 待办

初始 [SINGLE_TARGET_PLAN.md](SINGLE_TARGET_PLAN.md) 中的接口和生命周期已有实现与离线证据；这没有解决全部目标点集与产品行为问题。后续统一按 [DEVELOPMENT_DEBUGGING.md](DEVELOPMENT_DEBUGGING.md) 连续执行：固定输入/功能对照 → 整段症状概览 → 最早根因定位 → 共享核心修复 → 完整场景/功能/性能回归 → 自动采用并继续。没有工单、人工标注前置或复审关卡。

重点反例：仅修显示框会让计算仍混入背景；水平连通簇也会并入空间分离残留。已有特定反例在共享来源点集处修复，但三维连通不证明同一对象，0.954 m 不证明框内都是人体。后续追溯极值点、连接路径、跨帧来源和新增回退，不能继续只靠框宽或测试数量报成功。

上一轮 267 帧区域 UNKNOWN 已定位为旧绝对域门并恢复其中 265 帧；剩余 2 帧短支撑仍拒绝，区域稳定性仍需持续检查。当前最主要的效果未知是目标成员/人体身份未验证，无显式背景仍无法自动排除竞争；候选历史已能记录静态/进入/停止/分裂/合并，但持续性和单帧形状都不足以命名人体。PC P95 仍超源间隔，板端证据 UNKNOWN。不能把本轮历史接入或成员账本修复视为整个人体链完成。

1. 缺有独立真值的真实竞争/分裂粘连/遮挡身份/低姿态场景；只读盘点不凭文件名替场景贴标签，清单见 `SESSION_INVENTORY.json`。自动模式不要求人工重选。
2. 区域稳定性：UPPER/OUTER 分支仍需空间单一支撑 / 唯一连通判据（RESEARCH）。规则网格并列分位数边界有浮点敏感性，未通过改门掩盖；无区域真值，不把新域可运行等同人体/解剖验证。
3. 点级/人体 GT 缺失：precision/recall、误锁率、身份切换率保持 UNKNOWN；标签只是可选测评输入，不阻塞开发。
4. 无带 GT 的跌倒会话：`confirmed` 保持关闭，交付上限 `suspected`。
5. `--check-startup` 缺 pointset MANIFEST：数据缺失，不修。
6. 无背景竞争：候选历史只做证据，不参与默认裁决；已记录一个单会话可分但不可泛化的窄规则，以及变化门+历史保持门的实验（无背景 f122 锁定、240 帧 100% 参考重叠、退出后不误锁家具，但 f365 起因合并/分裂转遮挡），均未部署为默认。下一步需要真实静态人体（开机即静止）、家具/多人/遮挡反例和跨场景绑定地面，再判断是否需要雷达专用逐点语义；当前不训练/不下载权重/不开 HR-09。


## 独立重构：2026-10-24 ConsoleV2 R0完成

- docs/console_v2/FACTS.md与API_CONTRACT.md为当前事实和候选兼容契约，尚无V2业务实现。旧delete直接删除、rename/annotations写meta与新安全约束冲突，R1必须明确；默认8901与旧服务占用、独立联合录制端口也须设计，不能默认为同端口并行。
- 旧Python11项、4组JS及真实会话只读HTTP/三帧解码通过，54份会话文件与11份受查旧源码SHA保持。用户要求的OpenCode审核已完成并核对5项修正，无R0阻断；完整机器证据与两次未完成尝试在docs/evidence/2026-10-24_console_v2_r0/，审查不替代测试。
- 下一轮R1架构与ADR，再到R2技术门；真实386帧最大49,124点，50万压力不得冒充真实单帧。新栈渲染/打包/性能UNKNOWN，V2 Golden与新服务旧页面验证NOT_RUN。未操作设备、Git、ML或真实数据写入；现有生产链状态不变。


## 独立重构：2026-10-24 ConsoleV2 R1设计交付（修后独立复核未完成）

- docs/console_v2/ARCHITECTURE.md与ADR/ADR-001..006给出六程序集、Host/Api边界、查询facade与Gate内部执行链、显式帧句柄/Qt副本归还、A/B进程和R2性能门。尚无V2业务代码。API_CONTRACT保持候选，C1-C5删除/meta写/远程/确认/GET副作用冲突未获准为例外。
- 旧Python11项、4组JS、真实只读HTTP+三帧解码通过并与R0一致；54份会话文件/11份受查源码/69份R0证据保持。证据docs/evidence/2026-10-24_console_v2_r1/。OpenCode首轮完成后已修设计问题；修后复核401 api_key_expired，没有结论，不能称独立复核通过；详见BLOCKER和原始日志。
- 下一轮只读R2技术spike可继续：当前dotnet有8.0.14运行时，SDK列表为空；Qt工具链待盘点，A绑定/渲染/打包均UNKNOWN。初版仅环回，未验证强隔离时写worker禁用，R6/R8隔离与字节续传未实现；不以设计或旧测试翻绿后续门。未Git写、设备操作/采集/部署、模型操作或真实数据写入。


本轮身体部位链路收尾补充（2026-10-26）：自动建议刷新保留已有手工/传播区域，手工修改通过derivedFrom保留先前来源；整人框变化可显式重新过滤，实际范围快照始终保存。最终Web94项。完整50,829文件区间对照缺失0、差异14（8项外部video/Qt/joint与其日志，未归本轮）；3,610份原核心/共享range/目标骨架证据定向SHA及两会话meta/points完整SHA保持。基线非原子且server.py/DepthView.tsx扫描前已修改，不能当严格全树修改前快照。最终证据以body_mapping/CHECKS_FINAL.json、SOURCE_SHA256_FINAL.json、CONTINUITY_FINAL_SUMMARY.json、frame453_sealed_pair.png为准。

## 2026-10-27 板端识别与实时配平接线

当前板端 PID 64149，识别 release `7530fd08938238d1003abb54576310007197db41754388315c57e1b81566ff90`（tar SHA `123981fc72629a6576d3d47e3050a56a80fee1f1dc3966e987b8ebfdd3d0d584`），实例 `live_range_808475d422244c9c8b619417786fce04`。共享 current 保持旧 release，未动 capture、页面、驱动和 Foxglove；单一规范话题发布者。识别进程通过 nohup 常驻，未配置或验证重启自恢复；重启后内存背景丢失，不得未经空场确认自动学习。用户再次确认空场后 50 帧背景 ready，当前地面拟合与逐帧支撑几何门通过，物理地面真值 UNKNOWN；地面版本 `4b0c1700d43bf1599695f2e433f1ce53f158bcc522ccfd4d4bff38264afdd3c9`。confirmed 关闭。

修复服务传递同帧地面法向及 Qt 对会话、地面版本、源 frame 和有效期的校验；真实 Qt 直连并实际点击配平按钮，levelActive=true，法向旋转后残差 0°，画面显示“已配平”和地面版本。原始画面保持未配平标记；数据和判定仍使用原坐标。此前另一 Qt 窗口灰色的原因未确定。客户端关闭重开后服务实例、背景配置和地面版本不变；无活动报警历史，不能证明报警历史保持。修复后 15 秒窗口 142 对 ROS 原始序列化消息与 Foxglove SHA 一致，0 不匹配；143 个采样处理耗时中位 41.54ms/P95 56.86ms，源接收至处理完成中位 47.00ms/P95 65.10ms，不是 GPU 端到端延迟，窗口无新增覆盖。初始化发生一次覆盖，最早原因 UNKNOWN；旧实例累计 53 次和历史 103 帧竞争/15 次覆盖原因未查明。用户当时无法走动；候选不是人体，人体跟踪、物理地面和跌倒效果 UNKNOWN。

测试：核心 838（1 跳过）、真实原生 Qt TTL 和地面版本错配拒绝、386/780 同输入回放零差异；真实板端配平点击证据 `docs/evidence/2026-10-27_board_live_validation/LEVEL_LABEL_LIVE_LEVEL.json` 与截图。旧识别回滚配置保存在 `/root/catkin_ws/human_fall_deploy/runs/rollback_range_01bdd510_20261027/effective_node.yaml`，SHA `d8ac6fbff157cb01dd94467776604c1f7ccb11d5389129f822b4b6c65f2a7fa1`；回滚脚本见本轮 evidence。未验证实际断流恢复、活动报警历史和真实跌倒 GT。

## 2026-10-27 回放自动配平与本地分析入口

Qt 开发启动入口 `console_v2/start_latest.cmd` / `start_integrated_preview.cmd` 现在自动启动空闲本地 joint 服务（不会自行连接相机或录制），USB 页面通过“开启相机预览”明确连接输入地址；关闭或离开页面停止请求，旧预览地址失效时不复用旧图。地址配置在录制期间拒绝更改；真实相机未访问，本地模拟相机/停流/回放并发测试通过。

会话回放启动与切换时自动为该会话拟合地面并校验源绑定，成功后默认配平；失败显示原因并保持原始视图，拟合/留出要求至少4帧，并按 head→spread→wide 依次尝试（2026-10-28 修改，见顶部）。回放保留“配平视图/已配平”切换，地面几何通过不等于物理真值。算法提供开启/关闭、重新计算，未注册结果时需要用户确认该会话前50帧确为空场；运行现有 `runtime_replay.py` 的后台全帧任务，产物写 `.tools/local-analysis/<sid>/<id>`，不改原始会话。地面拟合后要重新计算算法才能让新分析使用该地面；已有结果仍有其原绑定。生成的分析在重开对应会话时经输入与内容 SHA 校验后可自动恢复；地面仍在当前进程内使用，重启后重新拟合。

新入口为每会话自动一次拟合，不是持续自适应更新：板端当前也是一次拟合与逐帧支撑监视；`core/adaptive_ground` 控制器尚未接入实际运行。真实 Qt 双会话自动配平/切换、不跨会话套地面、算法开启/关闭和过期边界通过；386帧回放与现有同输入结果的ID/来源行/高度/状态一致。相关证据 `docs/evidence/2026-10-27_offline_2d3d_review/`；本轮未操作板端，人体/物理地面/跌倒真值 UNKNOWN。

## 2026-10-27 126帧会话未注册原因与离线对比恢复

`cap_20261023_221125` 输入126帧、时间及点数据连续，没有可声明的空场前缀。旧展示 `2026-10-23_single_person_fall_compare` 使用全段每射线 p98 背景（非因果）和单会话 RANSAC 地面（未物理验证、不具备运行资格），112帧几何目标、23帧动态 suspected；不是确认跌倒或真人/跌倒真值。新空场前缀链不能直接复用该假设，且新版 ROI 地面在原帧窗因 INSUFFICIENT_CLEAN_ROI_SUPPORT 失败，三个替代帧窗同样失败；不能仅靠放宽门或改声明让其通过。

修复 Qt 未注册状态固定显示为已注册，以及运行后重启不恢复分析的问题：只对源和内容 SHA 均通过 SessionReader 校验的本地结果恢复注册。增加“打开整段离线对比”，在新目录复用旧版离线预览并显示非因果/非确认边界；这是独立网页，不伪称 Qt 当前已有因果结果或同源2D目标。长任务状态显示所属会话，地面失败显示原因。真实 Qt 该会话从地面拒绝到离线预览入口通过，重启恢复386帧已生成分析并核对 f200 2449目标点；session_compare 16项通过且该会话重跑聚合与历史一致。证据 `docs/evidence/2026-10-27_unregistered_session/`；人体/地面/跌倒GT均 UNKNOWN，旧实验不可当板端实时效果。

## 2026-10-27 离线/在线收敛到同一 core 算法

检测/跟踪/特征/状态机现在只有一份实现：`core/range_runtime.RangeRuntime`。在线 `RangeEngine`、Qt 离线分析 `runtime_replay.py`、旧整段对比 `session_compare.py` 都调用它；差别只在显式声明的输入——在线用空场前缀背景与站点地面，离线分析用显式前缀+绑定地面，整段对比用 `core/range_offline.QuantileBackground`（整段 p98，`non_causal=True`，用到未来帧）与 `fit_declared_plane`（`offline_only=True/runtime_eligible=False/physical_verified=False`）。

`RangeRuntime(background=...)` 只接受带 `non_causal`+声明的离线模型，绑定不匹配或与空场前缀同时给都拒绝；离线声明背景不因时间跳变被重学，来源/标定改变仍失效。`session_compare` 不再自建前景/跟踪/特征/状态/基线装配，SUMMARY 记录 `pipeline.module`、背景声明与地面非运行资格；页面边界文字不变（整段 p98 非因果、地面未物理验证、confirmed 关闭）。

验证：126 帧与收敛前 `legacy_preview` 逐帧（含 reason_codes）0 差异，112 目标/23 suspected 保持；386 帧 prefix 模式 config SHA 与改前相同、逐帧决策/规则 0 差异、软件 PASS；同一 `analysis.json` 经 ROS 消息替身服务 386/386 0 差异（目标行/ID/高度/状态/preview/wire/地面提示）→ 离线与在线同一条 core。core 846（1 skip）、`range_fall` 69、`session_compare` 17 通过。G2 仍 FAIL（P95 17.73ms，改前 17.91ms），非本轮引入。证据 `docs/evidence/2026-10-27_offline_online_core_unify/`；未访问板端，人体/物理地面/跌倒真值仍 UNKNOWN，confirmed 关闭。

## 2026-10-28 下一次现场验证清单（计划，未执行）

新增 [BOARD_LIVE_WINDOW_CHECKLIST.md](BOARD_LIVE_WINDOW_CHECKLIST.md) 和 `docs/evidence/2026-10-28_board_live_window_plan/VALIDATION_PLAN.json`：60 秒单窗口动作脚本、逐帧最小字段、P0–P5 判定口径与产物命名，回答“有人走动时能否连续锁定几何目标、高度是否随姿态变化、v1 低位提示是否在躺倒区间触发”。

计划明确区分几何锁定与跌倒检测：`confirmed` 仍关闭，准确率/召回率、人体身份、物理地面 UNKNOWN；垫子/保护员须在背景初始化时已存在，开窗后引入的静态物单独标记。本轮无设备访问、无部署/启停/采集、无生产代码改动；`check_plan.py` 26 项结构校验全过，见 `PLAN_CHECK.json`。板端仍引用 2026-10-27 只读证据（release `7530fd08…`、PID 64149），执行前必须重新核验实例、背景和地面版本。

## 2026-10-28 Qt 当前源码回归检查（已修复，见下节）

当前源码 `console_v2/app` 全集 **51 项、6 失败、6 跳过（369.802 s）**；上一轮 16:25 的 39 项 OK/skip 6 已是旧源码。失败集中在 `Main.qml:472` 的 `levelAvailable`：`ground.normal` 缺失时 `true && undefined` 得到 `undefined`，产生 QML bool 赋值告警，让 5 个 native stderr 用例失败；tour 另有 6 项配平检查失败，原因是应用离线地面时自动 `levelView=true`（`Main.qml:26`），测试仍按“先未配平、点按钮后配平”断言，不是配平功能不可用。另有过滤清除（8 条未恢复 12）、analysis badge、status 字段、坐标轴刷新 4 类 tour 失败未逐一归因。未改代码，功能面完整但当前版本不能称成熟/可交付；证据 `docs/evidence/2026-10-28_qt_maturity_check/`。

## 2026-10-28 配平修复、Qt 全绿与实时低位链路

已修 `Main.qml:472`：`levelAvailable` 外层加 `!!(...)`，无地面时安静返回 `false`，不再报 `Unable to assign [undefined] to bool`。tour 适配回放“应用离线地面后自动配平”的行为：先验证自动配平，再手动关/开/再关；配平关闭后再验证坐标轴；`--no-restore-local` 让巡检不被本机可恢复分析影响；过滤清除后等一次事件循环；坐标轴刷新阈值 18→80（整轮实测 53，逐帧会 ≥386）。`test_ui_tour.py` 的配平检查键名同步更新。

结果：`console_v2/app` 全集 **51 项 OK、skip 6、365.489 s**；`--tour-report` **115/115 PASS**；`app_dev.py build` 通过。板端只读复核（未重启/部署）：PID 4166027，release `7530fd08…`，background ready，ground SHA `4b0c1700…`，输入 receiving；当前锁着一个 20 源行、1.19 m 的静止小目标，`ground_alert_v1` inactive。明天使用步骤见 [REALTIME_LOW_POSTURE_RUNBOOK.md](REALTIME_LOW_POSTURE_RUNBOOK.md)，证据 `docs/evidence/2026-10-28_qt_live_alert_fix/`。仍无真人现场测试；`confirmed` 关闭，准确率/召回率 UNKNOWN。

## 2026-10-28 Qt 与旧 Web 3D 同会话对照

- `cap_20261018_110029` 386 帧的 Qt 离线 worker 与 `human_replay` 旧自动 3D 管线已分别跑完，Qt 269 帧目标、旧 Web 247 帧几何候选；同帧最近簇中心比较及输入条件见 `docs/evidence/2026-10-28_qt_web_3d_compare/SUMMARY.json`。旧 Web 为整段非因果背景，手动应用与 Qt 相同平面的配平变换；两边事件定义不同、没有人体/跌倒真值，不能据此判准确率或同一人。两套 UI 渲染本轮未验证。

## 2026-10-28 Qt 配平框及动作状态展示

- 配平显示下目标框按同帧目标点的配平世界坐标重算，未配平仍使用原框；界面区分“目标已跟踪”和“动作未判定”，解释站立基线未建立。实际动作状态仍未知，非人体或跌倒确认；验证和源码 SHA 见 `docs/evidence/2026-10-28_qt_box_state_fix/`。

## 最新诊断：2026-10-28 实时配平与识别状态耦合（未完成）

识别失效会清空 `local_range` 和 Qt 当前 `result`，导致配平显示丢失；旧协议失效心跳不包含独立地面 SHA，尚不能安全判断绑定是否变化。截图同期地面状态 UNKNOWN。生产代码未修复，后续须建立独立地面绑定状态并验证超时与身份变化边界；结果与失败日志见 `docs/PROGRESS.md` 和 `docs/evidence/2026-10-28_live_ground_contract_diagnosis/`。

## 最新：2026-10-28 实时配平显示与识别解耦（本地完成，板端未部署）

服务独立发布可校验地面显示绑定；识别失效清目标/高度/报警但在同会话同 SHA 且心跳有效时保留配平旋转，`supportCurrent=false` 明确支撑检查非当前观测。绑定变化、状态流沉默和服务停止清除；Qt 原生18项通过。386帧同输入预览开关对照、服务回归、候选包SHA及局限见 `docs/PROGRESS.md` 和 `docs/evidence/2026-10-28_live_ground_decoupling/`。新协议需新识别服务与新Qt配合；旧服务无独立绑定时失效仍清显示。未部署，截图同期地面和现场效果仍 UNKNOWN。

总体目标仍在开发：当前 RangeRuntime 未接站立基线，低位提示不是跌倒确认，人体/跌倒准确性及板端实时性能无充分证据。后续优先开发并验证目标绑定的自动站立基线和动态候选，保留未经验证的 confirmed 关闭。

## 2026-10-28 阶段进度快照与暂停状态

用户已要求暂停实时开发；随后只进行源码阅读与阶段文档整理，没有恢复实现、部署或采集。已完成、未完成、验证范围与恢复后的工作顺序见 [STAGE_PROGRESS_2026-10-28.md](STAGE_PROGRESS_2026-10-28.md)。联合录制曾在真机成功，设备当前在线及可录状态本次未核实；自动站立基线尚未接入当前主链。

## 2026-10-28 四段 demo 数据：诊断中，尚未达到展示目标

四段已做完整离线候选回放和相机抽样，证据 `docs/evidence/2026-10-28_demo_four_sessions/`；后倒和慢倒未产生跌倒疑似，慢倒多轨迹、后倒存在空场误选。严格地面拟合前三段失败，离线 RANSAC 不是已验证配平。尚需逐帧核对和修正人体目标、同帧距离图到 3D 对应、点支持区域骨架和点云中心，以及结合负样本验证报警；切勿把会话名称或人工事件标签伪装成实时算法结果。详见 PROGRESS 最新条。
严格拟合最终结果：四段均未通过；鞋带/弯腰三个窗口均因干净地面支持不足被拒绝。

## 2026-10-28 多视角离线展示入口

`pc_apps/demo_viewer/index.html` 可切换四段、视角和相机画面；生成脚本与验证见 `docs/PROGRESS.md` 和 `docs/evidence/2026-10-28_demo_multiview/`。这是现有结果的展示层，后倒/慢倒漏报及目标误选未修，2D 到 3D、骨架和重心仍未完成。

## 2026-10-28 四会话视频

`pc_apps/demo_viewer/人体跌倒四会话演示_最终.mp4` 为四段完整离线回放的连续视频；正面、侧面点云及近邻相机同屏，真实状态原样展示。数据与检测边界及逐帧验证见 PROGRESS 最新条。

## 2026-10-28 完整点云与两阶段离线视频

最终视频 `pc_apps/demo_viewer/跌倒演示_完整点云_两阶段报警.mp4` 包含原始完整场景点云、两种投影和相机，三段跌倒回放有疑似与规则确认、鞋带弯腰无告警；规则仅为四段上调试的离线演示，人体和物理地面有效性及泛化效果 UNKNOWN。证据与限制见 PROGRESS 最新条。

## 2026-10-28 标签与坐标演示

`pc_apps/demo_viewer/人体标签_坐标_状态演示.mp4` 增加候选标签、当前配平坐标和状态；以往报警输出逐帧不变。坐标为候选点集中心估计而非人体真实质心，目标误选和物理地面有效性仍未解决；详情见 PROGRESS 最新条。

## 2026-10-28 人体检测亮色展示

`pc_apps/demo_viewer/人体检测_亮色展示.mp4` 固定“人体”标签，暖白/陶土色，四段点云与相机、坐标及两阶段提示均沿用原结果；固定文案不等于跟踪身份已修复。见 PROGRESS 最新条。

## 2026-10-28 简洁展示视频

`pc_apps/demo_viewer/人体检测_简洁展示.mp4` 删除底部进度说明，沿用亮色版结果。误选与规则确认的限制仍见 PROGRESS。

## 2026-10-29 本机四会话伪实时动作与 2D/3D

- `python -B pc_apps/demo_viewer/pseudo_live.py --port 8899` 启动本机回放，再打开 `http://127.0.0.1:8899/`，选四会话并点击开始；支持暂停/重播、3D 旋转与缩放。该程序在本地预计算整段背景/地面，随后按源时间近似节拍逐帧调用共享 `RangeRuntime`、组合姿态与低位提示并生成同帧 2D 距离图和 3D 点云。
- 三个倒地演示首个持续低位提示为 83/159/120 帧，弯腰段无；四段与旧逐帧目标 ID、原状态及低位等级一致。后倒 169 帧包括可视化生成的 PC 无节拍 P95 87 ms（不含浏览器）。没有动作或人体 GT；整段背景非因果、拟合地面未经物理验证、误选仍在，不可推断真实在线或跌倒效果。数据、对照、测试及截图见 `docs/evidence/2026-10-29_pseudolive_actions/`。

## 2026-10-29 伪实时坐标、判定依据及补充候选

- 本机 `python -B pc_apps/demo_viewer/pseudo_live.py --port 8899`：页面显示同帧目标框、配平坐标、数据流与实际状态机依据；疑似时默认暂停。原目标白/绿色，较宽松前景且与原目标连通的独立补充候选为橙色，竞争轨迹或尺寸异常时不补充。补充不进入原动作判定或坐标；可能包含环境，完整性仍 UNKNOWN。
- 后倒 f83 原403点、橙色补充335点；四段 905 帧原目标/状态/几何均与补充前一致。没有逐帧人体 GT，不能将增加点数当准确率提高或证明人体选全；整段背景非因果、地面未物理验证。逐帧、测试、耗时及截图见 `docs/evidence/2026-10-29_pseudolive_coordinates/`。

## 2026-10-29 小腿和脚的宽松探索层

- 本机伪实时页面新增蓝色宽松候选层（原目标种子、0.15m背景差分、排除新增近地<0.10m点），与白/绿原目标和橙色0.20m补充分开显示；竞争轨迹冲突或过大即拒绝，均不改动作判定/坐标。后倒f83原403点、橙色335点、蓝色再增293点，显示范围向外扩展。贴地脚可能被高度门排除，候选可能包含场景，人体完整性未知。
- 四段905帧原目标、坐标、状态与橙色层逐帧不变；后倒 suspected 33帧，前倒/慢倒为低位提示而非 suspected，弯腰段无低位提示。无点级或动作真值，不能报告准确率/召回；离线非因果背景、未物理验证地面和误选限制不变。证据 `docs/evidence/2026-10-29_lower_leg_probe/`。


## 2026-10-29 逐阶段诊断入口

- 本机执行 `python -B -W error pc_apps/demo_viewer/pseudo_live.py --batch <新目录> --trace` 可生成四会话逐帧阶段来源账本；现有交互入口仍为 `python -B pc_apps/demo_viewer/pseudo_live.py --port 8899`。账本和对照见 `docs/evidence/2026-10-29_stage_trace/`。
- 当前尚不能可靠合并橙/蓝探索候选至坐标或事件链；前倒姿态跨度收缩与慢倒 f104 碎片切轨仍需解决，人体身份、点集完整性、真实跌倒、物理地面及在线性能均 UNKNOWN。服务包只作本地候选，不能把离线背景和拟合地面用于在线部署。


## 2026-10-29 识别发布与 Qt 伪实时现状

- 板端 192.168.31.58 当前观测到 recognition release `7b3e379c0235d10d74da5d2505e75b2d7b1ca7e8424b4386717059c8ccd1df09`、PID 65803，独立run `range_7b3e379c_20261029_5c1198bb`；背景ready但地面拟合质量拒绝，地面/高度/低位候选不可用。状态是该次检查快照，不能假设之后不变。地面失败详情、候选包和只切识别进程的回滚步骤见 `docs/evidence/2026-10-29_tracking_release/`。旧服务版本保留但其RAM背景不能跨进程恢复；回滚或重新拟合需要核验当前现场和空场。
- 当前源码增加短歧义下碎片切换保护；慢倒与负例逐帧变化和限制见 PROGRESS。前倒碎片组合竞争尚未解决。`console_v2/start_latest.cmd` 的「伪实时演示（独立 Qt 窗口）」打开现有四会话演示；也可运行 `python -B pc_apps/demo_viewer/qt_pseudo_live.py`。此Qt窗口依赖本机PySide6 WebEngine，显示使用非因果整段背景和未物理验证地面，不能等同板端在线链。


## 2026-10-29 地面质量重试

- 经再次空场授权，同版本识别重启为 PID 66132，run `range_7b3e379c_retry_20261029_0f837fcb`；背景 ready 但25+3地面拟合再次因RANSAC区域4及留出 RMS 超限被拒绝。此为当时状态快照；有效地面、高度和低位提示仍不可用。未放宽质量门或混用旧会话地面。
- `pc_apps/range_fall/ground_refinement_probe.py` 仅作离线影子实验；证据 `docs/evidence/2026-10-29_ground_quality/` 显示内点TLS精修可掩盖原始RANSAC与TLS的分歧，不能用于当前板端。现场拟合未保存原始点，无法对失败输入精确复跑。


## 2026-10-29 现场地面失败已取得可复现原始输入

- 诊断证据 `docs/evidence/2026-10-29_ground_scene_diagnosis/`：3组×28连续帧完整wire/解码行+24张USB图，`SCENE_AND_DEPTH.png`与逐源行选区图；PC入口 `pc_apps/range_fall/ground_scene_probe.py` / `ground_scene_analysis.py`。84帧字节解码一致；未发现字段/非法ring/角表映射异常，零回波保留缺测。相机外参/硬件同步UNKNOWN，不能以RGB给点云赋人体真值。
- 第2组复现原RANSAC第4区及三留出RMS超3cm，而TLS/SVD通过；原861三点候选中排名第3仅少8支持点（16335 vs16343），第4区RMS3.083→1.949cm，未精修/放宽阈值，拟合帧选候选后独立留出与完整28帧质量/稳定性通过。定位为全域支持数评分与分区RMS门的目标不一致；候选方案只作离线影子验证，详 `analysis_02_final/full_shadow_site.json`。三组新点用冻结旧RANSAC在旧第4区仍约3.50–3.53cm、旧TLS约2.02–2.05cm，支持稳定估计偏差；旧失败原始28帧仍无法追溯。
- 第3组同时抓到人员近场使旧第3区域出现非地面前景（旧TLS残差约45.5cm），这是场景遮挡/选区适用性问题；新自动选区通过。不能归因地面坏了或雷达移动。核心913(skip1)、range_fall83、同源84帧E2E及完整影子通过；ROS订阅退出ignored ResourceWarning有日志。板端仍原PID66132/release7b3e379c、背景保持、confirmed关闭，线上地面仍不可用，本轮未部署或安装影子地面。


## 2026-10-29 地面拟合修复已在板端运行

- 当前识别服务：release `7a60c64d02a040fff64df6c6c0ef869159bd27deeb3bffaf962535d156763d67`、PID66684、run `range_groundfix_20261029_2f82e4e0`（本轮观测快照）。按用户空场声明重新建立50帧背景；现场地面bound/current_patch_support，输入receiving，confirmed关闭。仅切识别进程，旧7b3e379c版本/运行目录和失败候选包保留，current/驱动/capture/Foxglove/网络不变；重启自启动未验证。
- site使用 `raw_fit_frame_regions_no_refinement_v1`：在原861个三点假设中检查25拟合帧的100个帧×分区组及原聚合区质量，再按原支持率/median挑选；不TLS精修、不用3留出选候选、不放宽门限。只检查聚合区和minimax平均区的两个失败影子版本均未上线。最终9组前后无通过→拒绝，保存的现场失败输入由拒绝变通过，其余结论保持；四会话905帧非计时输出与旧版一致。
- 现场选区点整体RMS2.034cm/P953.788cm/支持率99.37%；RANSAC第4区1.706cm、三个独立留出1.747/1.665/1.551cm；法向[-0.4641303384,-0.0301047945,0.8852551781]、offset1.3579520169m。28条原始ROS消息SHA匹配并重放同平面，独立100/100点云帧（含拟合后44帧）及后续8秒78/78状态地面可用。现场当前28帧旧算法也能过，修复效果应引用固定失败输入成对对照，不能归因于跨次现场采样变化。
- 入口与证据 `docs/evidence/2026-10-29_ground_region_fix/`：`LIVE_LEVELING_RESULT.json`、`FINAL_HEALTH.json`、`PAIRED_COMPARISON.json`、`LEVELING_BEFORE_AFTER.png`、exact_fit_input及immutable包；最终核心919(skip1)/range_fall84通过。一次性ROS探针退出ResourceWarning已留日志；物理姿态/高度真值、人体与跌倒效果UNKNOWN，几何通过不等于物理/人体准确率。


## 2026-10-30 上线准备：共享服务回放收口（进行中）

- 承接“解释项目中的 RANSAC 残差”中断开发；改前 master/HEAD 与2003个跟踪及非忽略未跟踪文件SHA已保存（非原子，排除受保护数据及历史证据）。共享初始化已接入ROS/PC；修复PC另生成距离图绕过发布预览状态，改为消费服务原始PNG、缺失留空；批处理在建目录前拒绝data/captures，并拒绝覆盖既有输出。
- 核心改前919项OK(skip1)，演示改后24项OK，Qt独立构建通过；历史四段905帧基线及共享服务977帧回放完成，现场72帧背景/地面可初始化，四动作无空场声明保持UNKNOWN。服务回放为请求驱动，不能当板端拥塞/时延验证。
- 只读板端10秒观察236条状态/87个不同源帧，仍为7a60c64d/PID66684，唯一发布者、背景ready、末帧地面current_patch_support、confirmed关闭。未部署/重启/采集原始数据。前倒组件归属根因已定位，但候选修复尚未完成对照，未修改跟踪策略；最终部署、恢复策略与真实Qt整链验证仍待完成。证据docs/evidence/2026-10-30_release_readiness/。


## 2026-10-30 共享初始化版本板端部署与Qt真机检查

- 用户当前确认空场后，仅切换识别PID66684→66952，release 1be292b6d7d01ba241b3fb3e71a23e8f4fb9e974d4f187d155deedc8d3b02863，独立run range_shared_20261030_a4c7cdb7。80源文件目标环境哈希/导入通过，旧版本保留，驱动/capture/Foxglove/共享current及网络未改。50帧背景ready、25+3拟合成功并bound，confirmed=false。
- 初始化观察97个不同源帧含预热及拟合阶段，45帧地面可用；随后稳态观察96个不同源帧中96帧地面可用。现场平面normal [-0.4626004754,-0.0317954710,0.8859965283]、offset1.3557325232m；物理真值UNKNOWN。
- Qt先重新构建并完成全帧解码/原生窗口检查，再以真实Foxglove连接45秒，进程正常退出、run.status=PASS，末期流统计424帧、约9.65Hz、源跳号0；保存2D/3D/配平截图及完整run。ACK不是GPU性能证明，当前空场不证明人体/跌倒效果。
- 部署的是共享初始化和现有已测算法；前倒组件归属候选尚未采用，设备重启自启动/RAM背景恢复尚未实现，不能称无人值守最终完成。证据docs/evidence/2026-10-30_release_readiness/FINAL_DEPLOYMENT.json、activation_binding、board_fit、qt_live。


## 2026-10-30 Qt事件接口第一步

- 查阅Qt6.5属性变化信号/性能文档与QGroundControl Fact.cc的变化才通知策略；将页面切换从150ms轮询改为QML→Viewer.activateSection→sectionActivated事件，进入标注页立即同步当前帧。取消常驻页面轮询，已有逐帧/隐藏页点云规则不变；尚未测GPU帧率改善，不宣称整体流畅度已优化完成。
- 独立Qt构建通过，真实原生test_ui_tour（完整回放/切页/快捷键/标注惰性拷贝）及test_workspace各1项通过。首次信号放错类导致构建失败、一次编码读取失败、普通runtime文件占用及旧runtime巡检失败均保留；最终使用明确新构建路径运行。
- 基线含跟踪及非忽略未跟踪文件SHA；证据docs/evidence/2026-10-30_qt_interaction/。未改板端或数据。后续仍需测量GUI逐帧耗时、收敛拖动seek请求并检查C#任务调度，当前仅完成事件接口这一项。


## 2026-10-30 Qt拖动合并与会话通知分离

- 进度条保留最新位置、50ms定时预览、松手立即提交；按住时隔离旧回包对滑块值的覆盖；显式命令取消未发送预览，切会话/模式清空。真实测试发现generation随每次seek更新，不能用于取消同会话的新拖动；已修复并保留改前失败。ACK/保存/录制等命令不合并，C#有界队列/同帧校验保持。
- Viewer.sessions改用独立sessionsChanged及setSessions内容比较，逐帧snapshot不再通知整个会话列表。原生自检100次帧通知产生0次列表通知，两次内容更改准确通知2次。QML节点/调用边界写入console_v2/app/README.md。
- JS实际QML函数6类契约通过（500更新→1请求）；PySide Qt6.11真实滑块2项通过（120快速鼠标移动→1最终请求，含旧generation回包、模式切换）；生产Qt6.5独立构建、真实完整回放/切页tour与workspace各1项通过。没有配对GPU基准；既有实连422个ACK的GUI处理P50/P95/max=7.708/9.539/11.894ms仅作历史定位。
- 失败日志保留：一次重叠构建造成临时对象归档错误，串行重建恢复；初版通知测试直接扰动真实窗口造成两项自检失败，改用独立Viewer测通知后真实窗口全通过。证据docs/evidence/2026-10-30_qt_seek/含基线SHA、失败及最终日志、真实窗口报告/截图。未修改板端、算法或原始数据。

## 2026-11-03 控制台板端地址

- Qt 控制台三个默认板端服务共用 `welcomtech.local`，当前名称解析与端口连通通过；更换网络后的 mDNS 可用性未验证，详见 `docs/PROGRESS.md`。

## 2026-11-03 实时连接重试

- 控制台连接按钮重新创建实时连接，修复失败后无法重试；需重启控制台加载新服务。重复点击和板端数据流尚未实测。

## 2026-11-03 Qt 观测模式

- 实时页默认仅订阅原始点云，板端算法结果可选；构建通过，原始订阅及板端实流仍待验证，界面 tour 报告缺失详见 PROGRESS。

## 2026-11-05 人体识别已暂停

- 用户授权后停止slam-localization中人体range_service_node（PID66952），保留容器/雷达驱动/Foxglove；实际ROS订阅收到49126点。当前可继续订阅/innolidar_points用于鸟类识别开发。恢复需重新初始化背景和地面，未修改启动配置，重启行为未验证；详见PROGRESS及docs/evidence/2026-11-05_pause_recognition/。

## 2026-11-16 当前实连与地面状态快照

Qt实时页恢复默认订阅板端算法，新窗口实际显示目标框及几何骨架候选。板端现有PID125268/release 1be292b6/run range_restart_20261116T0600Z持续发布，但本次地面拟合existing_quality_rejected（TLS/SVD独立留出区域P95=5.02853cm>5cm），当前高度/姿态/跌倒不可用；此前成功不代表新进程已绑定。配平恢复尚未完成，未操作板端服务或声明空场。离线UI+实时流3项OK；证据docs/evidence/2026-11-16_live_restore/。


## 2026-11-16 实时链路低带宽补丁与实际阻塞

Qt新增默认低带宽模式：完整源帧收到后取消点云订阅，250 ms后恢复；算法状态持续订阅，同帧source-row/SHA与500 ms TTL不放宽。命令行普通实连同样默认启用；全速模式保留，采样跨帧不再标成接收丢帧。已构建，专项模拟桥接测试通过。实际实连未恢复：独立Python WebSocket首帧7.11 s、次帧15.516 s（各约1.28 MB）；SSH读1 MiB耗时8.25 s。说明严重大包吞吐问题跨越Qt/Foxglove，具体网卡/USB/线缆/网络根因UNKNOWN，不能仅凭百兆协商判定。地面仍未加载。未改网络/驱动、未启停或部署板端。证据 docs/evidence/2026-11-16_live_bandwidth/；完整回归结果见PROGRESS。

RSC临时关闭实测1 MiB 4.03秒；原配置已恢复（IPv4/IPv6 enabled，operational false）。实测不足以解释或解决链路慢，建议更换千兆网卡/线缆并重新实测。

2026-11-16：按用户要求板端range_service_node已停止，驱动与Foxglove仍运行；本机桥接启动因自动审批被拒绝，用户已声明空场但尚未建立背景，实时识别未运行。详见PROGRESS。
