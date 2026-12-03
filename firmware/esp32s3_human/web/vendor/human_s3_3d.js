/* Slim Frontend Orchestrator for RK3588 3D Human Recognition, Posture Detection & Fall Monitoring WebUI.
 * Composes:
 *   - window.HumanS3Lib   (pure logic, dual-shadow semantic resolution, DAG view-model)
 *   - window.HumanS3Scene (Three.js r128 3D scene, raycast selection, SKEL15 skeletons)
 *   - window.HumanS3Charts (kinematics waveforms, 2D depth/topdown, live Architecture DAG, timeline)
 * Zero external CDN dependencies. confirmed_enabled=false; semantic_truth=UNKNOWN.
 */
(function () {
  "use strict";

  const Lib = window.HumanS3Lib;
  const SceneMod = window.HumanS3Scene;
  const ChartsMod = window.HumanS3Charts;
  const MAX_TRAIL_PTS = 120;

  const state = {
    inputStatus: "waiting",
    inputMode: "foxglove",
    device: {},
    latest: null,
    plane: null,
    envStatus: null,
    macroStatus: null,
    hr09Status: null,
    hr10Status: null,
    archData: null,
    sourcesCatalog: null,
    activeSourceId: null,
    liveCameraUrl: null,
    semanticSourcePref: "auto",
    playback: null,
    envMap: {
      version: -1,
      voxelSize: 0.06,
      counts: { total: 0, floor: 0, wall: 0, furniture: 0 },
      bounds: { min: [0, -3, 0], max: [6, 3, 2.5] },
      frozen: false,
      converged: false,
    },
    envFetching: false,
    envOpacity: 0.68,
    layers: {
      floor: true,
      wall: true,
      furn: true,
      human: true,
      macroBody: true,
      skeleton: false,
      bbox: true,
      trail: true,
      ring: true,
      rangeRings: true,
      labels: true,
      fov: true,
    },
    bodyVizMode: "macro", // macro | skel15 | both | none
    voxelColorMode: "state",
    radarTab: "depth2d", // depth2d | topdown | arch | perf
    selectedArchNode: "cpp17_tracker",
    lastDagNodeCount: 0,
    eventFilter: "all",
    presentationMode: false,
    autoOrbit: false,
    audioEnabled: false,
    cameraPipVisible: false,
    cameraPipCompact: false,
    cameraPipUserToggled: false,
    cameraLastUrl: null,
    cameraInFlight: false,
    selectedTrackId: null,
    userPinnedTrackId: null,
    prevSuspectedIds: new Set(),
    cameraPreset: "iso",
    trails: {},
    kinematics: {},
    historyEpoch: null,
    events: [],
    webglOk: false,
    renderedHumanVoxels: 0,
    renderedMacroBodies: 0,
    renderedSkeletons: 0,
    preview2dReady: false,
    preview2dMeta: { w: 128, h: 96, min_m: 0.3, max_m: 7.5 },
    waveHoverIdx: null,
    gridHoverPt: null,
    timelineHoverIdx: null,
    lastFallAlertKey: null,
    lastCacheHit: false,
    diagData: null,
  };

  const $ = (id) => document.getElementById(id);
  const vpWrap = $("viewport3dWrap");

  function setPressed(el, on) {
    if (!el) return;
    el.setAttribute("aria-pressed", on ? "true" : "false");
    el.classList.toggle("active", Boolean(on));
  }

  let toastTimer = null;
  function showToast(msg) {
    const el = $("toastMsg");
    if (!el) return;
    el.textContent = msg;
    el.classList.add("show");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("show"), 2600);
  }

  // Web Audio subtle alert chime (strictly opt-in via button)
  let audioCtx = null;
  function playFallChime() {
    if (!state.audioEnabled) return;
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      if (!audioCtx) audioCtx = new AC();
      if (audioCtx.state === "suspended") audioCtx.resume();
      const now = audioCtx.currentTime;
      [660, 880].forEach((freq, idx) => {
        const osc = audioCtx.createOscillator();
        const gain = audioCtx.createGain();
        osc.type = "triangle";
        osc.frequency.setValueAtTime(freq, now + idx * 0.14);
        gain.gain.setValueAtTime(0.001, now + idx * 0.14);
        gain.gain.exponentialRampToValueAtTime(0.11, now + idx * 0.14 + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.001, now + idx * 0.14 + 0.13);
        osc.connect(gain);
        gain.connect(audioCtx.destination);
        osc.start(now + idx * 0.14);
        osc.stop(now + idx * 0.14 + 0.14);
      });
    } catch (_e) {}
  }

  function selectTrack(tid, userPin) {
    state.selectedTrackId = tid != null ? String(tid) : null;
    if (userPin) state.userPinnedTrackId = state.selectedTrackId;
    renderAll();
  }

  const sceneCtrl = SceneMod.createSceneController({
    lib: Lib,
    state,
    vpCanvas: $("viewport3dCanvas"),
    vpLabels: $("viewport3dLabels"),
    vpWrap,
    gizmoCanvas: $("axisGizmoCanvas"),
    statusEl: $("webglStatus"),
    onSelectTrack: (tid, pin) => selectTrack(tid, pin),
    onOrbitCancel: () => setPressed($("btnAutoOrbit"), false),
  });

  const chartsCtrl = ChartsMod.createChartsController({
    lib: Lib,
    state,
    waveCanvas: $("waveCanvas"),
    gridCanvas: $("gridCanvas"),
    topdownCanvas: $("topdownCanvas"),
    timelineCanvas: $("timelineCanvas"),
    waveHoverEl: $("waveHover"),
    waveTargetEl: $("waveTarget"),
    gridHoverEl: $("gridHover"),
    archDagEl: $("archDagWrap"),
    archDetailEl: $("archDetailBar"),
    sensorToWorldFallback: SceneMod.sensorToWorldFallback,
    trackWorldCenter: SceneMod.trackWorldCenter,
    onSelectTrack: (tid, pin) => selectTrack(tid, pin),
  });

  // ==================== Static Env Map, Architecture & Source Catalog ====================
  function maybeFetchEnvMap(force) {
    if (state.envFetching) return;
    const serverVer = state.envStatus && Number.isFinite(state.envStatus.map_version)
      ? state.envStatus.map_version
      : null;
    if (!force && serverVer !== null && serverVer === state.envMap.version) return;
    state.envFetching = true;
    const qs = !force && state.envMap.version >= 0 ? `?since_version=${state.envMap.version}` : "";
    fetch("/api/env_map" + qs)
      .then((r) => r.json())
      .then((data) => {
        if (!data || !data.ok) return;
        if (data.plane) state.plane = data.plane;
        if (data.stats) {
          state.envStatus = data.stats;
          state.envMap.frozen = Boolean(data.stats.frozen);
          state.envMap.converged = Boolean(data.stats.converged);
          if (data.stats.counts) state.envMap.counts = data.stats.counts;
          if (data.stats.bounds_m) state.envMap.bounds = data.stats.bounds_m;
        }
        if (!data.unchanged) {
          state.envMap.version = Number(data.map_version || 0);
          state.envMap.voxelSize = Number(data.voxel_size_m || 0.06);
          const ijk = Lib.decodeInt16Triples(data.ijk_b64 || "");
          const classes = Lib.decodeBase64ToBytes(data.classes_b64 || "");
          sceneCtrl.rebuildStaticEnvMeshes(ijk, classes, state.envMap.voxelSize);
        }
        updateEnvHud();
        publishDebugState();
      })
      .catch(() => {})
      .finally(() => {
        state.envFetching = false;
        const latestVer = state.envStatus && Number.isFinite(state.envStatus.map_version)
          ? state.envStatus.map_version
          : null;
        if (latestVer !== null && latestVer !== state.envMap.version) {
          maybeFetchEnvMap(false);
        }
      });
  }

  function fetchArchitectureData() {
    return fetch("/api/architecture")
      .then((r) => r.json())
      .then((d) => {
        if (d && d.ok) {
          state.archData = d;
          if (state.radarTab === "arch") chartsCtrl.renderArchitectureDag();
        }
        return d;
      })
      .catch(() => null);
  }

  function applySourcesCatalog(cat) {
    if (!cat || !Array.isArray(cat.sources)) return;
    state.sourcesCatalog = cat;
    state.activeSourceId = cat.active_source_id;
    if (cat.hr09_shadow) state.hr09Status = cat.hr09_shadow;
    if (cat.hr10_shadow) state.hr10Status = cat.hr10_shadow;
    if (cat.live_camera_url) state.liveCameraUrl = cat.live_camera_url;
    if (cat.semantic_source_pref) {
      state.semanticSourcePref = cat.semantic_source_pref;
      if ($("selSemSource")) $("selSemSource").value = cat.semantic_source_pref;
    }
    if (cat.playback) state.playback = Object.assign({}, state.playback || {}, cat.playback);

    const sel = $("sourceSelect");
    if (!sel) return;
    const byCat = new Map();
    for (const s of cat.sources) {
      const c = s.category || "场景";
      if (!byCat.has(c)) byCat.set(c, []);
      byCat.get(c).push(s);
    }
    let html = "";
    byCat.forEach((items, catName) => {
      html += `<optgroup label="${Lib.escapeHtml(catName)}">`;
      for (const s of items) {
        const camTag = s.has_camera ? " [RGB]" : "";
        const framesTag = s.frame_count ? ` · ${s.frame_count}f` : "";
        const selectedAttr = s.source_id === cat.active_source_id ? " selected" : "";
        html += `<option value="${Lib.escapeHtml(s.source_id)}"${selectedAttr}>${Lib.escapeHtml(s.title)}${framesTag}${camTag}</option>`;
      }
      html += "</optgroup>";
    });
    sel.innerHTML = html;
    sel.disabled = !cat.switchable || cat.sources.length <= 1;
    updateHr09Button();
    updateHr10Button();
    updatePlaybackBar();
  }

  function fetchSourcesCatalog() {
    fetch("/api/sources")
      .then((r) => r.json())
      .then((cat) => applySourcesCatalog(cat))
      .catch(() => {});
  }

  function updateHr09Button() {
    const btn = $("btnHr09Toggle");
    if (!btn) return;
    const h = state.hr09Status;
    if (!h || !h.available) {
      btn.textContent = "纯几何模式";
      setPressed(btn, false);
      btn.disabled = true;
      btn.title = "未挂载 HR-09 v2 纯 NumPy 模型，仅运行 C++17 纯几何运动学链";
      return;
    }
    btn.disabled = false;
    setPressed(btn, Boolean(h.enabled));
    btn.textContent = h.enabled ? "HR-09: 开" : "HR-09: 关";
  }

  function updateHr10Button() {
    const btn = $("btnHr10Toggle");
    if (!btn) return;
    const h = state.hr10Status;
    if (!h || !h.available) {
      btn.textContent = "HR-10 未挂载";
      setPressed(btn, false);
      btn.disabled = true;
      return;
    }
    btn.disabled = false;
    setPressed(btn, Boolean(h.enabled));
    btn.textContent = h.enabled ? "HR-10: 开" : "HR-10: 关";
    btn.title = h.enabled
      ? "HR-10 SKEL15 3D 骨架记忆与增量 Lite-STGCN 已开启（只读影子，confirmed=false，real_MPJPE=UNKNOWN）"
      : "点击开启 HR-10 SKEL15 3D 骨架反推与动作影子";
  }

  function updateEnvHud() {
    const es = state.envStatus || {};
    const counts = es.counts || state.envMap.counts || { total: 0, floor: 0, wall: 0, furniture: 0 };
    $("mEnvVox").textContent = String(counts.total || 0);
    $("cntFloor").textContent = String(counts.floor || 0);
    $("cntWall").textContent = String(counts.wall || 0);
    $("cntFurn").textContent = String(counts.furniture || 0);

    const freezeBtn = $("btnEnvFreeze");
    const isFrozen = Boolean(es.frozen);
    freezeBtn.textContent = isFrozen ? "解冻" : "冻结";
    setPressed(freezeBtn, isFrozen);

    const pl = state.plane || {};
    const rmsMm = pl.quality && Number.isFinite(pl.quality.rms_m)
      ? `RMS ${(pl.quality.rms_m * 1000).toFixed(1)}mm`
      : "精修中";
    const stageStr = pl.stage === "refined_plane" ? `refined_plane (${rmsMm})` : (pl.stage || "gravity_only");
    const statusStr = isFrozen ? "已冻结" : (es.converged ? "已收敛" : "建模中");
    $("envProgressMeta").textContent =
      `环境: ${statusStr} · ${es.frames_ingested || 0}帧 · ${counts.total || 0}体素 · ${stageStr} · v${es.map_version || 0}`;

    const offsetTxt = pl.offset_available && Number.isFinite(pl.offset_m) ? `H=${pl.offset_m.toFixed(2)}m` : "待零点";
    const imuTxt = pl.imu_samples > 0 ? `IMU ${pl.imu_samples}帧` : "标称倾角";
    $("planeSummaryNote").textContent =
      `配平: ${stageStr} · ${offsetTxt} · ${imuTxt} · confirmed 关闭 · 语义真值 UNKNOWN`;
  }

  // ==================== Camera Visual Reference PiP ====================
  function updateCameraPip() {
    const pip = $("cameraPip");
    const img = $("camPipImg");
    const empty = $("camPipEmpty");
    const btn = $("btnCamToggle");
    const pb = state.playback;
    const camUrl = (pb && pb.camera_url) || (state.inputMode === "foxglove" ? state.liveCameraUrl : null);

    if (pb && pb.kind === "session" && pb.has_camera && !state.cameraPipUserToggled) {
      state.cameraPipVisible = true;
    } else if (!camUrl && !state.cameraPipUserToggled) {
      state.cameraPipVisible = false;
    }

    pip.classList.toggle("visible", state.cameraPipVisible);
    pip.classList.toggle("compact", state.cameraPipCompact);
    vpWrap.classList.toggle("pip-open", state.cameraPipVisible);
    vpWrap.classList.toggle("pip-compact", state.cameraPipCompact);
    setPressed(btn, state.cameraPipVisible);
    if ($("btnPipSize")) $("btnPipSize").textContent = state.cameraPipCompact ? "放大" : "小窗";

    if (!state.cameraPipVisible) return;
    if (!camUrl) {
      img.style.display = "none";
      empty.style.display = "block";
      empty.textContent = "当前场景无同步摄像头记录";
      $("camPipTitle").textContent = "RGB 视觉对照画面";
      $("camPipDelta").textContent = "dt --";
      return;
    }

    const title = pb && pb.title ? `RGB 对照 · ${pb.title} f${String(pb.frame_idx || 0).padStart(3, "0")}` : "RGB 实时视觉对照";
    $("camPipTitle").textContent = title;

    if (camUrl === state.cameraLastUrl) return;
    if (camUrl.indexOf("/api/camera/frame") === 0) {
      if (state.cameraInFlight) return;
      state.cameraInFlight = true;
      state.cameraLastUrl = camUrl;
      fetch(camUrl)
        .then((resp) => {
          if (!resp.ok) throw new Error("cam_http_" + resp.status);
          const dt = resp.headers.get("X-Camera-Delta-Ms");
          $("camPipDelta").textContent = dt != null ? `dt ${Number(dt) >= 0 ? "+" : ""}${dt}ms` : "dt --";
          return resp.blob();
        })
        .then((blob) => {
          const prevObjUrl = img.dataset.objUrl;
          const objUrl = URL.createObjectURL(blob);
          img.src = objUrl;
          img.dataset.objUrl = objUrl;
          img.style.display = "block";
          empty.style.display = "none";
          if (prevObjUrl) URL.revokeObjectURL(prevObjUrl);
        })
        .catch(() => {
          img.style.display = "none";
          empty.style.display = "block";
          empty.textContent = "同步图像读取失败";
        })
        .finally(() => {
          state.cameraInFlight = false;
          const latestUrl = (state.playback && state.playback.camera_url) || null;
          if (state.cameraPipVisible && latestUrl && latestUrl !== state.cameraLastUrl) {
            updateCameraPip();
          }
        });
    } else {
      state.cameraLastUrl = camUrl;
      img.src = camUrl;
      img.style.display = "block";
      empty.style.display = "none";
      $("camPipDelta").textContent = "LIVE MJPEG";
    }
  }

  // ==================== Interactive Playback Bar ====================
  function updatePlaybackBar() {
    const bar = $("playbackBar");
    const pb = state.playback;
    const show = Boolean(pb && (pb.kind === "session" || pb.kind === "demo" || pb.kind === "demo6") && pb.total_frames > 0);
    bar.classList.toggle("visible", show);
    if (!show) return;

    const btnPlay = $("btnPbPlay");
    btnPlay.textContent = pb.paused ? "播放" : "暂停";
    btnPlay.classList.toggle("primary", pb.paused);
    const spSel = $("selPbSpeed");
    if (spSel && pb.speed != null) spSel.value = String(pb.speed);
    const hitTag = pb.cache_hit ? " ⚡" : "";
    $("pbCounter").textContent = `f${String(pb.frame_idx || 0).padStart(3, "0")} / ${pb.total_frames}${hitTag}`;
    chartsCtrl.drawTimeline();
  }

  // ==================== Header, Alert Strip, Inspector & Cards ====================
  function updateHeaderAndAlert() {
    const f = state.latest;
    const dev = state.device || {};
    const mode = dev.input_mode || state.inputMode || "foxglove";
    $("mProfile").textContent = dev.profile || "-";

    const modeMap = {
      foxglove: "RK3588 Foxglove 实时",
      serial: "ESP32-S3 串口实时",
      session: "实采会话回放",
      demo: "3人3D演示",
      demo6: "6人并发演示",
      replay: "JSONL 回放",
    };
    $("modeBadge").textContent = modeMap[mode] || "3D 实景空间";
    $("pageTitle").textContent = mode === "serial"
      ? "ESP32-S3 无空场人体运动学与跌倒监控"
      : "RK3588 纯雷达 3D 人体识别 · 状态侦测与跌倒监控";

    const badge = $("connBadge");
    if (state.inputStatus === "streaming" && f && f.state === "active") {
      badge.textContent = "LIVE · ACTIVE";
      badge.className = "badge ok";
    } else if (state.inputStatus === "waiting") {
      badge.textContent = "等待连接";
      badge.className = "badge warn";
    } else {
      badge.textContent = "断开 / 重连中";
      badge.className = "badge err";
    }

    if (dev.internal_free != null && dev.psram_free != null) {
      $("mMem").textContent = `${(dev.internal_free / 1024).toFixed(0)}K/${(dev.psram_free / 1048576).toFixed(1)}M`;
    } else if (dev.workspace_bytes != null) {
      $("mMem").textContent = `${(dev.workspace_bytes / 1024).toFixed(0)}KB WS`;
    }

    const tracks = (f && Array.isArray(f.tracks)) ? f.tracks : [];
    const sum = Lib.summarizeTracks(tracks);

    if (f) {
      $("mSeq").textContent = f.seq != null ? f.seq : "-";
      $("mFps").textContent = f.fps != null ? `${f.fps.toFixed(1)} Hz` : "-";
      const latEl = $("mLat");
      if (f.latency_ms != null) {
        const g = Lib.gradeLatency(f.latency_ms);
        latEl.textContent = `${f.latency_ms.toFixed(1)} ms`;
        $("mFps").className = "k-val mono " + g.level;
      } else {
        latEl.textContent = "-";
      }
      $("mLocked").textContent = String(f.locked != null ? f.locked : tracks.length);
      $("mCand").textContent = `${f.candidates || 0}/${f.tentative || 0}`;
      $("mHumanVox").textContent = String(f.human_voxels_total || state.renderedHumanVoxels || 0);
      $("gridMeta").textContent = `有效格/种子: ${f.valid_cells || 0} / ${f.fg_seeds || 0}`;

      const dMs = Number(f.materialize_ms) || 0;
      const tMs = Number(f.tracker_ms) || 0;
      const mbMs = Number(f.macro_ms) || 0;
      const eMs = Number(f.env_ms) || 0;
      const pMs = Number(f.preview_ms) || 0;
      const hMs = Number(f.hr09_ms) || 0;
      const h10Ms = Number(f.hr10_ms) || 0;
      const tot = Math.max(0.1, dMs + tMs + mbMs + eMs + pMs + hMs + h10Ms);
      $("mMat").textContent = `${dMs.toFixed(1)} ms`;
      $("mTrk").textContent = `${tMs.toFixed(1)} ms`;
      if ($("mMacroMs")) $("mMacroMs").textContent = `${mbMs.toFixed(2)} ms`;
      $("mEnvMs").textContent = `${eMs.toFixed(1)} ms`;
      $("mPrevMs").textContent = `${pMs.toFixed(1)} ms`;
      $("mHr09Ms").textContent = `${hMs.toFixed(1)} ms`;
      if ($("mHr10Ms")) $("mHr10Ms").textContent = `${h10Ms.toFixed(1)} ms`;
      $("mCellsSeed").textContent = `${f.valid_cells || 0} / ${f.fg_seeds || 0}`;
      $("segDecode").style.width = `${(dMs / tot) * 100}%`;
      $("segTracker").style.width = `${(tMs / tot) * 100}%`;
      if ($("segMacro")) $("segMacro").style.width = `${(mbMs / tot) * 100}%`;
      $("segEnv").style.width = `${(eMs / tot) * 100}%`;
      $("segPreview").style.width = `${(pMs / tot) * 100}%`;
      $("segHr09").style.width = `${(hMs / tot) * 100}%`;
      if ($("segHr10")) $("segHr10").style.width = `${(h10Ms / tot) * 100}%`;
      $("perfBudgetNote").textContent = `合计 ${tot.toFixed(1)} ms · 10Hz 预算 100ms`;
    }

    const kpiPosture = $("kpiPosture");
    if (sum.total === 0) {
      kpiPosture.textContent = "空场待机";
      kpiPosture.className = "k-val";
    } else {
      const parts = [];
      if (sum.suspected > 0) parts.push(`疑似${sum.suspected}`);
      if (sum.falling > 0) parts.push(`下降${sum.falling}`);
      if (sum.sitSquat > 0) parts.push(`坐蹲${sum.sitSquat}`);
      if (sum.upright > 0) parts.push(`直立${sum.upright}`);
      kpiPosture.textContent = parts.join(" · ");
      kpiPosture.className = "k-val " + (sum.suspected > 0 ? "err" : (sum.falling > 0 ? "warn" : "ok"));
    }

    const suspected = tracks.filter((t) => t.fall_state === "FALL_SUSPECTED");
    const falling = tracks.filter((t) => t.fall_state === "FALLING");
    const bar = $("alertBar");
    const title = $("alertTitle");
    const detail = $("alertDetail");
    const pitch = dev.mount_pitch_deg != null ? Number(dev.mount_pitch_deg).toFixed(1) : "26.0";

    if (state.inputStatus !== "streaming" || !f || f.state !== "active") {
      bar.className = "command-strip normal";
      title.textContent = "暂无实时识别结果";
      detail.textContent = "等待有效扫描帧或切换演示场景";
    } else if (suspected.length > 0) {
      const t = suspected[0];
      bar.className = "command-strip suspected";
      title.textContent = `⚠ 疑似跌倒告警 (FALL_SUSPECTED) · ID #${t.id} (共 ${tracks.length} 人在场)`;
      detail.textContent = `触发: ${Lib.fallReasonZh(t.fall_reason)} · 高度 ${t.height_m.toFixed(2)}m · 落差 ${t.drop_m.toFixed(2)}m · 低位保持 ${t.low_sec.toFixed(1)}s`;
      const alertKey = `${state.historyEpoch}:${t.id}`;
      if (state.lastFallAlertKey !== alertKey) {
        state.lastFallAlertKey = alertKey;
        playFallChime();
      }
    } else if (falling.length > 0) {
      const t = falling[0];
      bar.className = "command-strip falling";
      title.textContent = `下降 / 低位监测中 (FALLING) · ID #${t.id} (共 ${tracks.length} 人在场)`;
      detail.textContent = `高度 ${t.height_m.toFixed(2)}m · 落差 ${t.drop_m.toFixed(2)}m · 垂向速度 ${t.vel_mps.toFixed(2)} m/s`;
    } else {
      bar.className = "command-strip normal";
      title.textContent = tracks.length > 0
        ? `监测正常 · 已并发锁定 ${tracks.length} 名人体目标`
        : "状态正常 · 当前视野无锁定人体";
      const transport = dev.transport || `W5500 ${dev.spi_mhz || 80} MHz`;
      detail.textContent = `无空场直出 · 标称倾角 ${pitch}° · ${transport}`;
    }
  }

  function pickSelectedTrack(tracks) {
    const id = Lib.pickAutoFocusTrackId(
      tracks,
      state.selectedTrackId,
      state.userPinnedTrackId,
      state.prevSuspectedIds
    );
    state.selectedTrackId = id;
    if (!id) return null;
    return tracks.find((t) => String(t.id) === id) || null;
  }

  function updateInspectorCard() {
    const tracks = (state.latest && Array.isArray(state.latest.tracks)) ? state.latest.tracks : [];
    const t = pickSelectedTrack(tracks);

    const s0 = $("fsmStep0");
    const s1 = $("fsmStep1");
    const s2 = $("fsmStep2");
    const barsEl = $("postureBars");
    const macroStrip = $("macroBodyStrip");
    const hr10Strip = $("hr10SkelStrip");
    const dualStrip = $("dualShadowStrip");
    if (!t) {
      if (s0.className !== "fsm-step") s0.className = "fsm-step";
      if (s1.className !== "fsm-step") s1.className = "fsm-step";
      if (s2.className !== "fsm-step") s2.className = "fsm-step";
      $("inspTitle").textContent = "状态侦测与跌倒状态机";
      $("inspBadge").textContent = "等待目标";
      $("inspBadge").className = "badge";
      barsEl.innerHTML = '<div class="empty" style="padding:8px 4px">走入雷达视野或切换场景后，实时展示姿态概率分布与跌倒状态机</div>';
      if (macroStrip) macroStrip.style.display = "none";
      if (hr10Strip) hr10Strip.style.display = "none";
      if (dualStrip) dualStrip.style.display = "none";
      $("inspKinLine").textContent = "峰值下坠 -- · 峰值加速度 --";
      $("inspTruthTag").textContent = "confirmed=false · 语义真值 UNKNOWN";
      return;
    }

    const stInfo = Lib.fallStateInfo(t.fall_state);
    const act = Lib.inferKinematicActivity(t);
    $("inspTitle").textContent = `目标 #${t.id} · ${act.label}`;
    $("inspBadge").textContent = stInfo.shortLabel + (t.baseline_ready ? " · 基线就绪" : " · 基线中");
    $("inspBadge").className = "badge " + (t.fall_state === "FALL_SUSPECTED" ? "err" : (t.fall_state === "FALLING" ? "warn" : "ok"));

    const c0 = t.fall_state === "UPRIGHT" ? "fsm-step active-upright" : "fsm-step";
    const c1 = t.fall_state === "FALLING" ? "fsm-step active-falling" : "fsm-step";
    const c2 = t.fall_state === "FALL_SUSPECTED" ? "fsm-step active-suspected" : "fsm-step";
    if (s0.className !== c0) s0.className = c0;
    if (s1.className !== c1) s1.className = c1;
    if (s2.className !== c2) s2.className = c2;

    const sem = Lib.resolveSemanticDisplay(t, state.semanticSourcePref);
    const mb = Lib.summarizeMacroBody(t);
    const hasProbs = Boolean(
      sem.primarySource !== "macro_body" &&
      sem.primaryProbs &&
      Object.keys(sem.primaryProbs).length > 0 &&
      sem.primaryLabel
    );

    if (hasProbs) {
      const probs = sem.primaryProbs;
      const pUp = Number(probs.upright) || 0;
      const pSit = Number(probs.sit_squat_bend) || 0;
      const pLow = Number(probs.low_on_floor) || 0;
      const fProb = Number.isFinite(sem.primaryFallProb) ? sem.primaryFallProb : 0;
      const srcTag = Lib.semanticSourceLabelZh(sem.primarySource);
      const rows = [
        { lbl: "站立 upright", val: pUp, col: "#2ee59d" },
        { lbl: "坐蹲弯腰 sit/bend", val: pSit, col: "#ffb84d" },
        { lbl: "低位倒地 low_floor", val: pLow, col: "#ff5470" },
        {
          lbl: "时序跌倒 fall_prob",
          val: fProb,
          col: sem.primaryFallState === "fall_candidate_active" ? "#ff3b6b" : "#7aa7ff",
        },
      ];
      barsEl.innerHTML = rows.map((r) => {
        const pct = Math.max(0, Math.min(100, r.val * 100));
        return `<div class="pb-row">
          <span class="pb-lbl">${r.lbl}</span>
          <div class="pb-track"><div class="pb-fill" style="width:${pct.toFixed(1)}%;background:${r.col}"></div></div>
          <span class="pb-val mono">${pct.toFixed(0)}%</span>
        </div>`;
      }).join("");
      const fovNote = sem.fovGuarded ? " · FOV边缘保护" : "";
      $("inspTruthTag").textContent = `${srcTag}: ${Lib.hr09StateZh(sem.primaryFallState)}${fovNote} · confirmed=false · 非真值`;
    } else if (sem.primarySource === "macro_body" && mb.active && sem.primaryLabel) {
      // Pure-physics macro-body display (zero training, non-probabilistic physical metrics only)
      const tiltFrac = Math.max(0, Math.min(1, (mb.tiltDeg || 0) / 90.0));
      const hrFrac = Math.max(0, Math.min(1, mb.heightRatio != null ? mb.heightRatio : 0));
      const flrFrac = Math.max(0, Math.min(1, mb.floorRatio || 0));
      const eloFrac = Math.max(0, Math.min(1, mb.elongation || 0));
      const semInfo = Lib.semanticInfo(sem.primaryLabel);
      const rows = [
        { lbl: "主轴倾角 θ", frac: tiltFrac, txt: `${mb.tiltDeg.toFixed(1)}°`, col: mb.postureCss },
        { lbl: "相对身高 H/H₀", frac: hrFrac, txt: mb.heightRatio != null ? `${Math.round(mb.heightRatio * 100)}%` : "--", col: "#2ee59d" },
        { lbl: "贴地占比 floor", frac: flrFrac, txt: `${Math.round(flrFrac * 100)}%`, col: "#ff5470" },
        { lbl: "主轴伸长 elo", frac: eloFrac, txt: mb.elongation.toFixed(2), col: "#38d9f5" },
      ];
      barsEl.innerHTML = rows.map((r) => `
        <div class="pb-row">
          <span class="pb-lbl">${r.lbl}</span>
          <div class="pb-track"><div class="pb-fill" style="width:${(r.frac * 100).toFixed(1)}%;background:${r.col}"></div></div>
          <span class="pb-val mono">${r.txt}</span>
        </div>`).join("");
      $("inspTruthTag").textContent = `物理宏体态: ${semInfo.shortLabel} (${mb.postureShort}) · 零训练非概率 · confirmed=false · 语义真值 UNKNOWN`;
    } else {
      const hFrac = Math.max(0, Math.min(1, (t.height_m || 0) / 1.85));
      const dropFrac = Math.max(0, Math.min(1, (t.drop_m || 0) / 1.40));
      const lowFrac = Math.max(0, Math.min(1, (t.low_sec || 0) / 1.20));
      const spdFrac = Math.max(0, Math.min(1, (t.horiz_speed_mps || 0) / 2.0));
      const rows = [
        { lbl: "头顶高度 H", frac: hFrac, txt: `${(t.height_m || 0).toFixed(2)}m`, col: "#2ee59d" },
        { lbl: "高度落差 drop", frac: dropFrac, txt: `${(t.drop_m || 0).toFixed(2)}m`, col: "#ffb84d" },
        { lbl: "低位保持/1.2s", frac: lowFrac, txt: `${(t.low_sec || 0).toFixed(2)}s`, col: "#ff5470" },
        { lbl: "水平步速 v_xy", frac: spdFrac, txt: `${(t.horiz_speed_mps || 0).toFixed(2)}m/s`, col: "#38d9f5" },
      ];
      barsEl.innerHTML = rows.map((r) => `
        <div class="pb-row">
          <span class="pb-lbl">${r.lbl}</span>
          <div class="pb-track"><div class="pb-fill" style="width:${(r.frac * 100).toFixed(1)}%;background:${r.col}"></div></div>
          <span class="pb-val mono">${r.txt}</span>
        </div>`).join("");
      const reasonNote = mb.active && !mb.observabilityOk ? ` · 物理待观测(${mb.observabilityReason})` : "";
      $("inspTruthTag").textContent = `纯几何运动学特征${reasonNote} · confirmed=false · 语义真值 UNKNOWN`;
    }

    if (macroStrip) {
      if (mb.active) {
        const hRatioTxt = mb.heightRatio != null ? `${Math.round(mb.heightRatio * 100)}%` : "--";
        const h0Txt = mb.heightM != null ? `${mb.heightM.toFixed(2)}m${mb.heightLocked ? "锁" : "估"}` : "--";
        const velTxt = `${mb.tiltVelDps >= 0 ? "+" : ""}${Math.round(mb.tiltVelDps)}°/s`;
        const obsTxt = mb.observabilityOk ? mb.postureShort : `待观测(${mb.observabilityReason})`;
        macroStrip.innerHTML =
          `<span><span class="mb-tag">物理主轴</span> · 倾角 <strong style="color:${mb.postureCss}">${mb.tiltDeg.toFixed(0)}°</strong> (${Lib.escapeHtml(velTxt)}) · <strong>${Lib.escapeHtml(obsTxt)}</strong></span>` +
          `<span>身高比 <strong>${hRatioTxt}</strong>/${Lib.escapeHtml(h0Txt)} · 贴地 <strong>${Math.round(mb.floorRatio * 100)}%</strong> · 伸长 <strong>${mb.elongation.toFixed(2)}</strong></span>`;
        macroStrip.style.display = "flex";
      } else {
        macroStrip.style.display = "none";
      }
    }

    if (hr10Strip) {
      const hr10Allowed = !(state.hr10Status && state.hr10Status.available && !state.hr10Status.enabled);
      const sk = hr10Allowed ? Lib.summarizeSkeletonTrack(t) : { active: false };
      if (sk.active) {
        const hTxt = sk.heightM != null ? `${sk.heightM.toFixed(2)}m${sk.locked ? "锁定" : "估计"}` : "--";
        const visTxt = sk.visMean != null ? `${Math.round(sk.visMean * 100)}%` : "--";
        const pInfo = sk.postureLabel ? Lib.semanticInfo(sk.postureLabel) : null;
        const pTxt = pInfo
          ? `${pInfo.shortLabel}${sk.postureConf != null ? Math.round(sk.postureConf * 100) + "%" : ""}`
          : "--";
        const a9Txt = sk.action9Label ? Lib.action9Zh(sk.action9Label) : "--";
        hr10Strip.innerHTML =
          `<span><span class="h10-tag">HR-10 SKEL15</span> · 身高 <strong>${Lib.escapeHtml(hTxt)}</strong> · 可见 <strong>${Lib.escapeHtml(visTxt)}</strong></span>` +
          `<span>体态 <strong>${Lib.escapeHtml(pTxt)}</strong> · <span class="h10-muted">仿真提示 ${Lib.escapeHtml(a9Txt)}</span></span>`;
        hr10Strip.style.display = "flex";
      } else {
        hr10Strip.style.display = "none";
      }
    }

    if (dualStrip) {
      const parts = [];
      if (sem.hr10) {
        const l10 = Lib.semanticInfo(sem.hr10.label).shortLabel;
        const c10 = sem.hr10.conf != null ? ` ${Math.round(sem.hr10.conf * 100)}%` : "";
        parts.push(`HR-10 <strong>${Lib.escapeHtml(l10 + c10)}</strong>`);
      }
      if (sem.hr09) {
        const l09 = Lib.semanticInfo(sem.hr09.label).shortLabel;
        const c09 = sem.hr09.conf != null ? ` ${Math.round(sem.hr09.conf * 100)}%` : "";
        parts.push(`HR-09 <strong>${Lib.escapeHtml(l09 + c09)}</strong>`);
      }
      if (sem.macro) {
        const lmb = Lib.semanticInfo(sem.macro.label).shortLabel;
        parts.push(`物理 <strong>${Lib.escapeHtml(lmb)}</strong>`);
      }
      if (parts.length >= 2) {
        const isDiff = sem.postureConsensus === "conflict";
        const prefix = (sem.hr09 && sem.hr10 && !sem.macro) ? "双影子对照" : "多源姿态对照";
        const okBadge = (sem.hr09 && sem.hr10 && !sem.macro) ? "双影子一致" : "多源一致";
        dualStrip.className = "dual-shadow-strip mono" + (isDiff ? " conflict" : "");
        dualStrip.innerHTML =
          `<span>${prefix}: ${parts.join(" · ")}</span>` +
          `<span class="ds-badge">${isDiff ? "姿态分歧" : okBadge}</span>`;
        dualStrip.style.display = "flex";
      } else {
        dualStrip.style.display = "none";
      }
    }

    const pv = Number.isFinite(t.peak_down_vel) ? t.peak_down_vel.toFixed(2) : "0.00";
    const pa = Number.isFinite(t.peak_down_acc) ? t.peak_down_acc.toFixed(2) : "0.00";
    $("inspKinLine").textContent = `峰值下坠 ${pv} m/s · 峰加 ${pa} m/s² · 触发 ${Lib.fallReasonZh(t.fall_reason)}`;
  }

  function updatePersonCards() {
    const tracks = (state.latest && Array.isArray(state.latest.tracks)) ? state.latest.tracks : [];
    $("tableMeta").textContent = `${tracks.length} 名锁定人体`;
    const list = $("personList");
    if (tracks.length === 0) {
      const text = state.inputStatus === "streaming" && state.latest && state.latest.state === "active"
        ? "当前视野无锁定人体目标（静态房间环境持续渲染中）"
        : "暂无实时识别结果";
      list.innerHTML = `<div class="empty">${text}</div>`;
      return;
    }

    pickSelectedTrack(tracks);

    const sorted = tracks.slice().sort((a, b) => {
      const sa = Lib.fallStateInfo(a.fall_state).severity;
      const sb = Lib.fallStateInfo(b.fall_state).severity;
      if (sb !== sa) return sb - sa;
      return (a.id || 0) - (b.id || 0);
    });

    const pitchDeg = state.device.mount_pitch_deg;
    list.innerHTML = sorted.map((t) => {
      const wc = SceneMod.trackWorldCenter(t, pitchDeg);
      const hexStr = "#" + Lib.stateHex(t.fall_state, t.id).toString(16).padStart(6, "0");
      const sel = String(t.id) === String(state.selectedTrackId) ? " selected" : "";
      const spd = Number.isFinite(t.horiz_speed_mps) ? t.horiz_speed_mps.toFixed(2) : "0.00";
      const still = Number.isFinite(t.still_sec) ? t.still_sec.toFixed(1) : "—";
      const stSafe = Lib.escapeHtml(t.fall_state || "UNKNOWN");
      const stZh = Lib.escapeHtml(Lib.fallStateInfo(t.fall_state).shortLabel);
      const tidSafe = Lib.escapeHtml(t.id);
      const semDisp = Lib.resolveSemanticDisplay(t, state.semanticSourcePref);
      const semInfo = semDisp.primaryLabel ? Lib.semanticInfo(semDisp.primaryLabel) : null;
      let semPill = "";
      if (semInfo && semDisp.primarySource === "macro_body") {
        semPill = `<span class="pill sem" data-sem-source="macro_body" data-sem-label="${Lib.escapeHtml(semDisp.primaryLabel)}">物理·${Lib.escapeHtml(semInfo.shortLabel)}</span>`;
      } else if (semInfo) {
        const pctTxt = semDisp.primaryConf != null ? " " + Math.round(semDisp.primaryConf * 100) + "%" : "";
        semPill = `<span class="pill sem" data-sem-source="${Lib.escapeHtml(semDisp.primarySource)}" data-sem-label="${Lib.escapeHtml(semDisp.primaryLabel)}">${Lib.escapeHtml(semInfo.shortLabel + pctTxt)}</span>`;
      } else {
        semPill = `<span class="pill UNKNOWN" data-sem-source="geom" data-sem-label="">${Lib.escapeHtml(Lib.inferKinematicActivity(t).label)}</span>`;
      }
      const diffPill = semDisp.postureConsensus === "conflict"
        ? ` <span class="pill diff" title="多源统一三类姿态预测存在分歧，点击卡片查看对照">分歧</span>`
        : "";
      const mbInfo = Lib.summarizeMacroBody(t);
      const macroPill = mbInfo.active
        ? `<span class="pill macro" title="物理宏体态：3锚点 + 躯干主轴倾角 (${mbInfo.postureShort} · 贴地 ${Math.round(mbInfo.floorRatio * 100)}%)">主轴 ${Math.round(mbInfo.tiltDeg)}°</span> `
        : "";
      const skInfo = Lib.summarizeSkeletonTrack(t);
      const skelPill = skInfo.active && state.bodyVizMode === "skel15"
        ? `<span class="pill skel" title="HR-10 SKEL15 3D 骨架记忆（real_MPJPE=UNKNOWN）">骨架${skInfo.heightM != null ? " " + skInfo.heightM.toFixed(2) + "m" : ""}</span> `
        : "";
      return `<div class="person-card ${stSafe}${sel}" data-tid="${tidSafe}">
        <div class="pc-top">
          <span class="pc-id"><i class="pc-dot" style="background:${hexStr}"></i>人体 #${tidSafe}</span>
          <span>${macroPill}${skelPill}${semPill}${diffPill} <span class="pill ${stSafe}">${stZh}</span></span>
        </div>
        <div class="pc-grid">
          <span>身高 <strong>${(t.height_m || 0).toFixed(2)} m</strong></span>
          <span>步速 <strong>${spd} m/s</strong></span>
          <span>低位 <strong>${(t.low_sec || 0).toFixed(2)} s</strong></span>
          <span>距离 <strong>${(t.range_m || 0).toFixed(2)} m</strong></span>
          <span>落差 <strong>${(t.drop_m || 0).toFixed(2)} m</strong></span>
          <span>距上次续期 <strong>${still} s</strong></span>
          <span>体素 <strong>${t.voxel_count || 0}</strong></span>
          <span>点数 <strong>${t.points || 0}</strong></span>
          <span>高宽比 <strong>${(t.aspect || 0).toFixed(2)}</strong></span>
        </div>
        <div class="pc-foot">
          <span>坐标 (${wc[0].toFixed(2)}, ${wc[1].toFixed(2)}, ${wc[2].toFixed(2)}) m</span>
          <span>${Lib.escapeHtml(Lib.fallReasonZh(t.fall_reason))}</span>
        </div>
      </div>`;
    }).join("");

    list.querySelectorAll(".person-card").forEach((card) => {
      card.addEventListener("click", () => selectTrack(card.dataset.tid, true));
    });
  }

  function updateEvents() {
    const list = $("eventsList");
    const filtered = Lib.filterEvents(state.events, state.eventFilter);
    $("evCount").textContent = `${filtered.length} 条`;
    if (filtered.length === 0) {
      list.innerHTML = '<div class="empty">暂无匹配事件</div>';
      return;
    }
    list.innerHTML = filtered.slice(0, 40).map((ev) => {
      const cls = ev.kind === "fall"
        ? "ev-fall"
        : (ev.kind === "warn" ? "ev-warn" : (ev.kind === "lock" ? "ev-lock" : "ev-info"));
      return `<div class="ev-row"><span class="ev-time">${Lib.formatTime(ev.wall_ms)}</span><span class="${cls}">${Lib.escapeHtml(ev.text)}</span></div>`;
    }).join("");
  }

  // ==================== Native <dialog> Diagnostics Modal ====================
  function openDiagnosticsModal() {
    const dlg = $("diagModal");
    if (!dlg) return;
    if (typeof dlg.showModal === "function") {
      if (!dlg.open) dlg.showModal();
    } else {
      dlg.setAttribute("open", "");
    }
    refreshDiagnostics();
  }

  function closeDiagnosticsModal() {
    const dlg = $("diagModal");
    if (!dlg) return;
    if (typeof dlg.close === "function") {
      if (dlg.open) dlg.close();
    } else {
      dlg.removeAttribute("open");
    }
  }

  function refreshDiagnostics() {
    $("diagJsonPre").textContent = "正在拉取 /api/diagnostics 与 /api/architecture …";
    Promise.all([
      fetch("/api/diagnostics").then((r) => r.json()),
      fetchArchitectureData(),
    ])
      .then(([d, arch]) => {
        state.diagData = { diagnostics: d, architecture: arch };
        const h = d.health || {};
        const tm = d.timings || {};
        const pl = h.plane || {};
        const hr = h.hr09_shadow || {};
        const hr10 = h.hr10_shadow || {};
        const dev = h.device || {};
        const cards = [
          {
            k: "运行引擎与实时帧率",
            v: `${h.runtime || "-"} · ${h.fps != null ? h.fps.toFixed(2) : "-"} Hz`,
          },
          {
            k: "端到端延迟 (P50 / P95)",
            v: `${tm.total_p50_ms != null ? tm.total_p50_ms.toFixed(1) : "-"} / ${tm.total_p95_ms != null ? tm.total_p95_ms.toFixed(1) : "-"} ms`,
          },
          {
            k: "C++17 零堆内存预算",
            v: dev.workspace_bytes ? `WS ${(dev.workspace_bytes / 1024).toFixed(0)} KB · Trk ${dev.tracker_bytes || "-"} B` : "-",
          },
          {
            k: "地面配平与 IMU",
            v: `${pl.stage || "-"} · H=${pl.offset_m != null ? pl.offset_m.toFixed(2) + "m" : "-"} · IMU ${pl.imu_samples || 0}`,
          },
          {
            k: "HR-09 v2 影子姿态",
            v: hr.available ? (hr.enabled ? `已开启 · ${hr.shadow_ms || 0} ms` : "已暂停") : "未挂载 (纯几何)",
          },
          {
            k: "HR-10 SKEL15 3D骨架",
            v: hr10.available
              ? (hr10.enabled ? `已开启 · ${hr10.shadow_ms || 0} ms · ${hr10.active_skeletons || 0}具 · MPJPE未知` : "已暂停")
              : "未挂载",
          },
        ];
        $("diagSummaryGrid").innerHTML = cards.map((c) => `
          <div class="diag-box">
            <span class="dk">${Lib.escapeHtml(c.k)}</span>
            <span class="dv mono">${Lib.escapeHtml(c.v)}</span>
          </div>`).join("");
        chartsCtrl.renderDiagVisualBreakdown($("diagStageBreakdown"), d, arch);
        $("diagJsonPre").textContent = JSON.stringify(state.diagData, null, 2);
      })
      .catch((err) => {
        $("diagJsonPre").textContent = "拉取自检接口失败: " + String(err);
      });
  }

  function downloadJsonFile(filename, dataObj) {
    const blob = new Blob([JSON.stringify(dataObj, null, 2)], { type: "application/json;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  // ==================== Debug State & Master Render ====================
  function publishDebugState() {
    const tracks = (state.latest && Array.isArray(state.latest.tracks)) ? state.latest.tracks : [];
    window.__HUMAN_S3_DEBUG__ = {
      webglOk: state.webglOk,
      inputStatus: state.inputStatus,
      inputMode: state.inputMode,
      activeSourceId: state.activeSourceId,
      seq: state.latest ? state.latest.seq : null,
      locked: tracks.length,
      selectedTrackId: state.selectedTrackId,
      semanticSourcePref: state.semanticSourcePref,
      bodyVizMode: state.bodyVizMode,
      renderedHumanVoxels: state.renderedHumanVoxels,
      renderedMacroBodies: state.renderedMacroBodies,
      renderedSkeletons: state.renderedSkeletons,
      envMapVersion: state.envMap.version,
      envCounts: state.envMap.counts,
      envFrozen: state.envMap.frozen,
      planeStage: state.plane ? state.plane.stage : null,
      cameraPreset: state.cameraPreset,
      voxelColorMode: state.voxelColorMode,
      radarTab: state.radarTab,
      architectureTabReady: state.lastDagNodeCount >= 7,
      dagNodeCount: state.lastDagNodeCount,
      presentationMode: state.presentationMode,
      preview2dReady: state.preview2dReady,
      cameraPipVisible: state.cameraPipVisible,
      macroLayerVisible: Boolean(state.layers.macroBody),
      hr09Enabled: Boolean(state.hr09Status && state.hr09Status.enabled),
      hr10Enabled: Boolean(state.hr10Status && state.hr10Status.enabled),
      skeletonLayerVisible: Boolean(state.layers.skeleton),
      lastCacheHit: state.lastCacheHit,
      playback: state.playback ? {
        frame_idx: state.playback.frame_idx,
        total_frames: state.playback.total_frames,
        paused: state.playback.paused,
        cache_hit: Boolean(state.playback.cache_hit),
      } : null,
      tracks: tracks.map((t) => {
        const sd = Lib.resolveSemanticDisplay(t, state.semanticSourcePref);
        return {
          id: t.id,
          fall_state: t.fall_state,
          semantic_label: t.semantic_label || null,
          semantic_source: t.semantic_source || null,
          resolved_source: sd.primarySource,
          resolved_label: sd.primaryLabel,
          semantic_consensus: t.semantic_consensus || null,
          posture_consensus: sd.postureConsensus,
          has_macro_body: Boolean(t.macro_body),
          macro_tilt_deg: t.macro_tilt_deg != null ? t.macro_tilt_deg : null,
          macro_posture_label: t.macro_posture_label || null,
          macro_posture_3class: t.macro_posture_3class || null,
          macro_height_ratio: t.macro_height_ratio != null ? t.macro_height_ratio : null,
          has_skeleton_3d: Array.isArray(t.skeleton_3d) && t.skeleton_3d.length === 28,
          hr10_posture_label: t.hr10_posture_label || null,
          hr10_height_m: t.hr10_height_m != null ? t.hr10_height_m : null,
          hr10_height_locked: Boolean(t.hr10_height_locked),
          hr10_fov_edge_truncated: Boolean(t.hr10_fov_edge_truncated),
          height_m: t.height_m,
          voxel_count: t.voxel_count || 0,
        };
      }),
    };
  }

  function renderAll() {
    updateHeaderAndAlert();
    updateEnvHud();
    updateHr09Button();
    updateHr10Button();
    updateInspectorCard();
    updatePersonCards();
    updateEvents();
    updateCameraPip();
    updatePlaybackBar();
    sceneCtrl.updateHumans();
    chartsCtrl.drawScanGrid();
    chartsCtrl.drawTopDownRadar();
    chartsCtrl.renderArchitectureDag();
    chartsCtrl.drawWaveforms();
    publishDebugState();
  }

  function applyFrame(frame) {
    if (frame.history_epoch !== state.historyEpoch) {
      state.trails = {};
      state.kinematics = {};
      state.selectedTrackId = null;
      state.userPinnedTrackId = null;
      state.prevSuspectedIds = new Set();
      state.historyEpoch = frame.history_epoch;
      state.lastFallAlertKey = null;
    }
    if (Array.isArray(frame.history_ids)) {
      const keep = new Set(frame.history_ids);
      for (const cache of [state.trails, state.kinematics]) {
        for (const tid of Object.keys(cache)) {
          if (!keep.has(tid)) delete cache[tid];
        }
      }
    }
    const prevLatest = state.latest;
    const isSameSeqReannotate = Boolean(
      prevLatest &&
      prevLatest.seq != null &&
      frame.seq === prevLatest.seq &&
      prevLatest.history_epoch === frame.history_epoch
    );
    state.latest = frame;
    if (frame.device) state.device = frame.device;
    if (frame.plane) state.plane = frame.plane;
    if (frame.macro_body) state.macroStatus = frame.macro_body;
    if (frame.hr09_shadow) state.hr09Status = frame.hr09_shadow;
    if (frame.hr10_shadow) state.hr10Status = frame.hr10_shadow;
    if (frame.playback) {
      state.playback = frame.playback;
      state.lastCacheHit = Boolean(frame.playback.cache_hit);
      if (frame.playback.source_id) state.activeSourceId = frame.playback.source_id;
    }
    if (frame.preview_2d) chartsCtrl.decodePreview2d(frame.preview_2d);
    if (frame.env_map) {
      state.envStatus = frame.env_map;
      if (frame.env_map.map_version !== state.envMap.version) maybeFetchEnvMap(false);
    }
    if (Array.isArray(frame.events_head)) state.events = frame.events_head;

    if (!isSameSeqReannotate && frame.state === "active" && Array.isArray(frame.tracks)) {
      const nowMs = frame.host_wall_ms || Date.now();
      for (const t of frame.tracks) {
        const tid = String(t.id);
        if (!state.trails[tid]) state.trails[tid] = [];
        state.trails[tid].push({
          seq: frame.seq,
          xyz_m: t.xyz_m,
          world_xyz_m: t.world_xyz_m,
          fall_state: t.fall_state,
        });
        if (state.trails[tid].length > MAX_TRAIL_PTS) state.trails[tid].shift();

        if (!state.kinematics[tid]) state.kinematics[tid] = [];
        state.kinematics[tid].push({
          t_ms: nowMs,
          h: t.height_m,
          drop: t.drop_m,
          v: t.vel_mps,
          a: t.acc_mps2,
          tilt: Number.isFinite(t.macro_tilt_deg) ? t.macro_tilt_deg : null,
          state: t.fall_state,
          sem: t.semantic_label || null,
        });
        if (state.kinematics[tid].length > 120) state.kinematics[tid].shift();
      }
    }
    renderAll();

    // Update previous suspected set AFTER pickSelectedTrack has auto-focused any newly suspected track
    const nextSus = new Set();
    if (frame.state === "active" && Array.isArray(frame.tracks)) {
      for (const t of frame.tracks) {
        if (t.fall_state === "FALL_SUSPECTED") nextSus.add(String(t.id));
      }
    }
    state.prevSuspectedIds = nextSus;
  }

  // ==================== Event Bindings, Roving Tabindex & Shortcuts ====================
  function resizeAll() {
    sceneCtrl.resize();
    chartsCtrl.drawScanGrid();
    chartsCtrl.drawTopDownRadar();
    chartsCtrl.drawWaveforms();
    chartsCtrl.drawTimeline();
  }

  function togglePresentationMode() {
    state.presentationMode = !state.presentationMode;
    document.body.classList.toggle("presentation-mode", state.presentationMode);
    setPressed($("btnPresent"), state.presentationMode);
    $("btnPresent").textContent = state.presentationMode ? "退出展示" : "展示模式";
    setTimeout(resizeAll, 40);
    publishDebugState();
  }

  function postPlayback(payload) {
    fetch("/api/playback", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    })
      .then((r) => r.json())
      .then((d) => {
        if (d.ok && state.playback) {
          state.playback.paused = Boolean(d.paused);
          state.playback.speed = d.speed;
          updatePlaybackBar();
        } else if (d && !d.ok && d.error === "no_alert_frame_in_timeline") {
          showToast("当前已播放区间暂无跌倒告警帧");
        }
      })
      .catch(() => {});
  }

  function initToolbarRovingTabindex() {
    if ("focusGroup" in HTMLElement.prototype) return;
    document.querySelectorAll('[role="toolbar"]').forEach((tb) => {
      const getItems = () =>
        Array.from(tb.querySelectorAll('button:not([disabled]), select:not([disabled])'));
      const items = getItems();
      items.forEach((el, i) => { el.tabIndex = i === 0 ? 0 : -1; });
      tb.addEventListener("keydown", (ev) => {
        if (ev.key !== "ArrowRight" && ev.key !== "ArrowLeft" && ev.key !== "Home" && ev.key !== "End") return;
        const list = getItems();
        const cur = list.indexOf(document.activeElement);
        if (cur < 0) return;
        ev.preventDefault();
        let next = cur;
        if (ev.key === "ArrowRight") next = (cur + 1) % list.length;
        else if (ev.key === "ArrowLeft") next = (cur - 1 + list.length) % list.length;
        else if (ev.key === "Home") next = 0;
        else if (ev.key === "End") next = list.length - 1;
        list[cur].tabIndex = -1;
        list[next].tabIndex = 0;
        list[next].focus();
      });
    });
  }

  function initDialogLightDismissFallback() {
    if ("closedBy" in HTMLDialogElement.prototype) return;
    const dlg = $("diagModal");
    if (!dlg) return;
    let downOutside = false;
    const isOutside = (ev) => {
      const r = dlg.getBoundingClientRect();
      return ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom;
    };
    dlg.addEventListener("pointerdown", (ev) => { downOutside = ev.target === dlg && isOutside(ev); });
    dlg.addEventListener("pointerup", (ev) => {
      if (downOutside && ev.target === dlg && isOutside(ev)) dlg.close();
      downOutside = false;
    });
  }

  function bindControls() {
    // Camera presets
    document.querySelectorAll("#cameraPresetGroup button[data-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const preset = btn.dataset.preset;
        document.querySelectorAll("#cameraPresetGroup button[data-preset]").forEach((b) =>
          setPressed(b, b.dataset.preset === preset)
        );
        sceneCtrl.setCameraPreset(preset);
      });
    });

    $("btnAutoOrbit").addEventListener("click", () => {
      state.autoOrbit = !state.autoOrbit;
      setPressed($("btnAutoOrbit"), state.autoOrbit);
      sceneCtrl.setAutoOrbit(state.autoOrbit);
      showToast(state.autoOrbit ? "已开启 3D 自动环绕展示" : "已关闭自动环绕");
    });

    $("btnSnapshot").addEventListener("click", () => {
      const url = sceneCtrl.takeSnapshotDataUrl();
      if (!url) return;
      const a = document.createElement("a");
      a.href = url;
      a.download = `rk3588_3d_seq${state.latest && state.latest.seq != null ? state.latest.seq : 0}.png`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      showToast("已导出 3D 视口 PNG 截图");
    });

    function setBodyVizMode(mode) {
      const m = (mode === "skel15" || mode === "both" || mode === "none") ? mode : "macro";
      state.bodyVizMode = m;
      state.layers.macroBody = (m === "macro" || m === "both");
      state.layers.skeleton = (m === "skel15" || m === "both");
      if ($("layMacroBody")) $("layMacroBody").checked = state.layers.macroBody;
      if ($("laySkeleton")) $("laySkeleton").checked = state.layers.skeleton;
      document.querySelectorAll("#bodyVizGroup button").forEach((b) =>
        setPressed(b, b.dataset.viz === m)
      );
      sceneCtrl.applyLayerAndMaterialSettings();
      updatePersonCards();
      publishDebugState();
    }

    document.querySelectorAll("#bodyVizGroup button").forEach((btn) => {
      btn.addEventListener("click", () => {
        const mode = btn.dataset.viz || "macro";
        setBodyVizMode(mode);
        const desc = mode === "macro"
          ? "物理主轴 + 3锚点 + 3D朝向椭球（单雷达实测推荐）"
          : (mode === "both" ? "物理主轴与 HR-10 15关节骨架同屏叠加对比" : "HR-10 SKEL15 15关节骨架参考视图");
        showToast("体态视图: " + desc);
      });
    });

    document.querySelectorAll("#voxelColorGroup button").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.voxelColorMode = btn.dataset.color || "state";
        document.querySelectorAll("#voxelColorGroup button").forEach((b) => setPressed(b, b === btn));
        sceneCtrl.updateHumans();
        publishDebugState();
      });
    });

    const pop = $("layerPopover");
    const closeLayerPop = () => {
      pop.classList.remove("open");
      setPressed($("btnLayers"), false);
      $("btnLayers").setAttribute("aria-expanded", "false");
    };
    $("btnLayers").addEventListener("click", (ev) => {
      ev.stopPropagation();
      const open = pop.classList.toggle("open");
      setPressed($("btnLayers"), open);
      $("btnLayers").setAttribute("aria-expanded", open ? "true" : "false");
    });
    $("btnCloseLayers").addEventListener("click", closeLayerPop);
    document.addEventListener("click", (ev) => {
      if (pop.classList.contains("open") && !pop.contains(ev.target) && ev.target !== $("btnLayers")) {
        closeLayerPop();
      }
    });

    const layerMap = {
      layFloor: "floor", layWall: "wall", layFurn: "furn", layHuman: "human",
      layMacroBody: "macroBody", laySkeleton: "skeleton", layBbox: "bbox", layTrail: "trail",
      layRing: "ring", layRangeRings: "rangeRings", layLabels: "labels", layFov: "fov",
    };
    Object.keys(layerMap).forEach((elId) => {
      const el = $(elId);
      if (!el) return;
      el.addEventListener("change", (ev) => {
        state.layers[layerMap[elId]] = Boolean(ev.target.checked);
        if (elId === "layMacroBody" || elId === "laySkeleton") {
          const mb = state.layers.macroBody;
          const sk = state.layers.skeleton;
          state.bodyVizMode = mb && sk ? "both" : (mb ? "macro" : (sk ? "skel15" : "none"));
          document.querySelectorAll("#bodyVizGroup button").forEach((b) =>
            setPressed(b, b.dataset.viz === state.bodyVizMode)
          );
        }
        sceneCtrl.applyLayerAndMaterialSettings();
        publishDebugState();
      });
    });

    $("rngEnvOpacity").addEventListener("input", (ev) => {
      const pct = Math.max(10, Math.min(100, Number(ev.target.value) || 68));
      state.envOpacity = pct / 100.0;
      $("envOpacityVal").textContent = `${pct}%`;
      sceneCtrl.applyLayerAndMaterialSettings();
    });

    $("btnEnvRebuild").addEventListener("click", () => {
      fetch("/api/env_map/rebuild", { method: "POST" })
        .then((r) => r.json())
        .then((d) => {
          showToast("已开始重建静态环境 (v" + (d.map_version || 0) + ")");
          state.envMap.version = -1;
          maybeFetchEnvMap(true);
        })
        .catch(() => showToast("重建请求失败"));
    });

    $("btnEnvFreeze").addEventListener("click", () => {
      const nextFrozen = !(state.envStatus && state.envStatus.frozen);
      fetch("/api/env_map/freeze", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ frozen: nextFrozen }),
      })
        .then((r) => r.json())
        .then((d) => {
          if (state.envStatus) state.envStatus.frozen = Boolean(d.frozen);
          state.envMap.frozen = Boolean(d.frozen);
          updateEnvHud();
          showToast(d.frozen ? "静态环境已冻结" : "静态环境已解冻继续吸收");
        })
        .catch(() => showToast("冻结请求失败"));
    });

    $("btnEnvSave").addEventListener("click", () => {
      fetch("/api/env_map/save", { method: "POST" })
        .then((r) => r.json())
        .then((d) => {
          if (d.ok) showToast(`已保存 ${d.counts.total} 个静态体素 (${(d.bytes / 1024).toFixed(1)} KB)`);
          else showToast("保存失败: " + (d.error || "unknown"));
        })
        .catch(() => showToast("保存请求失败"));
    });

    $("sourceSelect").addEventListener("change", (ev) => {
      const targetId = ev.target.value;
      if (!targetId) return;
      state.selectedTrackId = null;
      state.userPinnedTrackId = null;
      state.prevSuspectedIds = new Set();
      state.cameraPipUserToggled = false;
      state.cameraLastUrl = null;
      state.preview2dReady = false;
      fetch("/api/source/switch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source_id: targetId }),
      })
        .then((r) => r.json())
        .then((d) => {
          if (d.ok) {
            state.envMap.version = -1;
            showToast("正在切换至: " + (d.title || targetId));
          } else {
            showToast("切换失败: " + (d.error || "unknown"));
          }
        })
        .catch(() => showToast("数据源切换请求失败"));
    });

    if ($("selSemSource")) {
      $("selSemSource").addEventListener("change", (ev) => {
        const src = ev.target.value || "auto";
        state.semanticSourcePref = src;
        fetch("/api/semantic/source", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ source: src }),
        }).catch(() => {});
        renderAll();
      });
    }

    $("btnHr09Toggle").addEventListener("click", () => {
      const next = !(state.hr09Status && state.hr09Status.enabled);
      fetch("/api/hr09/toggle", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: next }),
      })
        .then((r) => r.json())
        .then((d) => {
          state.hr09Status = d;
          updateHr09Button();
          updateInspectorCard();
          chartsCtrl.renderArchitectureDag();
          showToast(d.enabled ? "HR-09 v2 影子姿态推理已启用 (confirmed=false)" : "HR-09 影子语义已暂停");
        })
        .catch(() => {});
    });

    if ($("btnHr10Toggle")) {
      $("btnHr10Toggle").addEventListener("click", () => {
        const next = !(state.hr10Status && state.hr10Status.enabled);
        fetch("/api/hr10/toggle", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled: next }),
        })
          .then((r) => r.json())
          .then((d) => {
            state.hr10Status = d;
            updateHr10Button();
            updateInspectorCard();
            sceneCtrl.updateHumans();
            chartsCtrl.renderArchitectureDag();
            publishDebugState();
            showToast(d.enabled ? "HR-10 SKEL15 3D骨架影子已开启 (real_MPJPE=UNKNOWN)" : "HR-10 3D骨架影子已暂停");
          })
          .catch(() => {});
      });
    }

    $("btnCamToggle").addEventListener("click", () => {
      state.cameraPipUserToggled = true;
      state.cameraPipVisible = !state.cameraPipVisible;
      state.cameraLastUrl = null;
      updateCameraPip();
      publishDebugState();
    });
    if ($("btnPipSize")) {
      $("btnPipSize").addEventListener("click", () => {
        state.cameraPipCompact = !state.cameraPipCompact;
        updateCameraPip();
      });
    }
    $("btnClosePip").addEventListener("click", () => {
      state.cameraPipUserToggled = true;
      state.cameraPipVisible = false;
      updateCameraPip();
      publishDebugState();
    });

    $("btnPresent").addEventListener("click", togglePresentationMode);
    $("btnDiag").addEventListener("click", openDiagnosticsModal);
    $("btnCloseDiag").addEventListener("click", closeDiagnosticsModal);
    $("btnRefreshDiag").addEventListener("click", refreshDiagnostics);
    $("btnDownloadDiag").addEventListener("click", () => {
      if (state.diagData) downloadJsonFile("rk3588_human_s3_diagnostics.json", state.diagData);
    });

    $("btnAudio").addEventListener("click", () => {
      state.audioEnabled = !state.audioEnabled;
      setPressed($("btnAudio"), state.audioEnabled);
      $("btnAudio").textContent = state.audioEnabled ? "告警音:开" : "静音";
      if (state.audioEnabled) showToast("已开启疑似跌倒提示音");
    });

    $("btnResetBg").addEventListener("click", () => {
      fetch("/reset-background", { method: "POST" })
        .then(() => showToast("已重置自适应背景与锁定状态"))
        .catch(() => showToast("背景重置失败"));
    });

    $("btnClear").addEventListener("click", () => {
      fetch("/api/clear", { method: "POST" }).catch(() => {});
    });

    // Playback transport controls
    $("btnPbPlay").addEventListener("click", () => postPlayback({ action: "toggle" }));
    if ($("btnPbStepBack")) {
      $("btnPbStepBack").addEventListener("click", () => postPlayback({ action: "step_back" }));
    }
    $("btnPbStep").addEventListener("click", () => postPlayback({ action: "step" }));
    if ($("btnPbJumpAlert")) {
      $("btnPbJumpAlert").addEventListener("click", () => postPlayback({ action: "jump_alert", direction: "next" }));
    }
    $("btnPbRestart").addEventListener("click", () => postPlayback({ action: "restart" }));
    $("selPbSpeed").addEventListener("change", (ev) => postPlayback({ action: "speed", speed: Number(ev.target.value) }));

    const tlWrap = $("timelineWrap");
    tlWrap.addEventListener("click", (ev) => {
      const pb = state.playback;
      if (!pb || !pb.total_frames) return;
      const rect = tlWrap.getBoundingClientRect();
      const frac = Math.max(0, Math.min(1, (ev.clientX - rect.left) / Math.max(1, rect.width)));
      postPlayback({ action: "seek", frame_idx: Math.round(frac * (pb.total_frames - 1)) });
    });
    tlWrap.addEventListener("mousemove", (ev) => {
      const pb = state.playback;
      if (!pb || !pb.total_frames) return;
      const rect = tlWrap.getBoundingClientRect();
      const frac = Math.max(0, Math.min(1, (ev.clientX - rect.left) / Math.max(1, rect.width)));
      const fi = Math.round(frac * (pb.total_frames - 1));
      state.timelineHoverIdx = fi;
      const tag = $("timelineHoverTag");
      if (tag) {
        const code = Array.isArray(pb.timeline) && fi < pb.timeline.length ? pb.timeline[fi] : -1;
        const lbl = code === 3 ? "疑似跌倒" : (code === 2 ? "下降" : (code === 1 ? "直立" : ""));
        tag.textContent = `f${String(fi).padStart(3, "0")}${lbl ? " · " + lbl : ""}`;
        tag.style.display = "block";
      }
      chartsCtrl.drawTimeline();
    });
    tlWrap.addEventListener("mouseleave", () => {
      state.timelineHoverIdx = null;
      if ($("timelineHoverTag")) $("timelineHoverTag").style.display = "none";
      chartsCtrl.drawTimeline();
    });

    // Bottom right tabs (depth2d / topdown / arch / perf)
    document.querySelectorAll("#radarTabGroup button").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.radarTab = btn.dataset.tab || "depth2d";
        document.querySelectorAll("#radarTabGroup button").forEach((b) =>
          b.classList.toggle("active", b === btn)
        );
        $("tabDepth2d").style.display = state.radarTab === "depth2d" ? "block" : "none";
        $("tabTopdown").style.display = state.radarTab === "topdown" ? "block" : "none";
        $("tabArch").classList.toggle("active", state.radarTab === "arch");
        $("tabPerf").classList.toggle("active", state.radarTab === "perf");
        if (state.radarTab === "arch") {
          chartsCtrl.renderArchitectureDag();
          fetchArchitectureData();
        }
        chartsCtrl.drawScanGrid();
        chartsCtrl.drawTopDownRadar();
        publishDebugState();
      });
    });

    document.querySelectorAll("#evFilterGroup button").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.eventFilter = btn.dataset.filter || "all";
        document.querySelectorAll("#evFilterGroup button").forEach((b) => b.classList.toggle("active", b === btn));
        updateEvents();
      });
    });
    $("btnExportEvents").addEventListener("click", () => {
      downloadJsonFile("rk3588_human_s3_events.json", {
        exported_at: new Date().toISOString(),
        source: state.activeSourceId,
        events: state.events,
      });
    });

    const waveCanvas = $("waveCanvas");
    waveCanvas.addEventListener("mousemove", (ev) => {
      const rect = waveCanvas.getBoundingClientRect();
      const x = ev.clientX - rect.left;
      const tracks = (state.latest && state.latest.tracks) || [];
      const pid = state.selectedTrackId && state.kinematics[state.selectedTrackId]
        ? state.selectedTrackId
        : (tracks[0] ? String(tracks[0].id) : Object.keys(state.kinematics)[0]);
      const samples = pid ? (state.kinematics[pid] || []) : [];
      if (samples.length < 2) {
        state.waveHoverIdx = null;
        return;
      }
      const plotW = Math.max(20, rect.width - 44);
      const frac = Math.max(0, Math.min(1, (x - 34) / plotW));
      state.waveHoverIdx = Math.round(frac * (samples.length - 1));
      chartsCtrl.drawWaveforms();
    });
    waveCanvas.addEventListener("mouseleave", () => {
      state.waveHoverIdx = null;
      chartsCtrl.drawWaveforms();
    });

    const gridCanvas = $("gridCanvas");
    gridCanvas.addEventListener("mousemove", (ev) => {
      const rect = gridCanvas.getBoundingClientRect();
      state.gridHoverPt = { x: ev.clientX - rect.left, y: ev.clientY - rect.top };
      chartsCtrl.drawScanGrid();
    });
    gridCanvas.addEventListener("mouseleave", () => {
      state.gridHoverPt = null;
      chartsCtrl.drawScanGrid();
    });

    // Global shortcuts (native <dialog> handles its own Escape)
    window.addEventListener("keydown", (ev) => {
      const tag = ev.target && ev.target.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if ($("diagModal") && $("diagModal").open) return;
      if (ev.key === "Escape") {
        closeLayerPop();
        return;
      }
      if (ev.key === "1") { setCameraPresetBtn("iso"); }
      else if (ev.key === "2") { setCameraPresetBtn("overview"); }
      else if (ev.key === "3") { setCameraPresetBtn("front"); }
      else if (ev.key === "4") { setCameraPresetBtn("side"); }
      else if (ev.key === "5") { setCameraPresetBtn("top"); }
      else if (ev.key === "6") { setCameraPresetBtn("follow"); }
      else if (ev.key === "f" || ev.key === "F") togglePresentationMode();
      else if (ev.key === "s" || ev.key === "S") $("btnSnapshot").click();
      else if (ev.key === "a" || ev.key === "A") {
        if (state.playback && state.playback.total_frames > 0) postPlayback({ action: "jump_alert", direction: "next" });
      } else if (ev.key === "?") {
        showToast("快捷键: 1-6 视角 · F 展示 · S 截图 · Space 播/停 · ←/→ 逐帧 · A 跳告警");
      } else if (ev.code === "Space" && state.playback && state.playback.total_frames > 0) {
        ev.preventDefault();
        postPlayback({ action: "toggle" });
      } else if (ev.key === "ArrowRight" && state.playback && state.playback.total_frames > 0) {
        ev.preventDefault();
        postPlayback({ action: "step" });
      } else if (ev.key === "ArrowLeft" && state.playback && state.playback.total_frames > 0) {
        ev.preventDefault();
        postPlayback({ action: "step_back" });
      }
    });

    initToolbarRovingTabindex();
    initDialogLightDismissFallback();
    window.addEventListener("resize", resizeAll);
  }

  function setCameraPresetBtn(preset) {
    document.querySelectorAll("#cameraPresetGroup button[data-preset]").forEach((b) =>
      setPressed(b, b.dataset.preset === preset)
    );
    sceneCtrl.setCameraPreset(preset);
  }

  // ==================== SSE Connection ====================
  function connectSSE() {
    const es = new EventSource("/events");
    es.addEventListener("init", (ev) => {
      const snap = JSON.parse(ev.data);
      state.inputStatus = snap.input_status || "waiting";
      state.inputMode = snap.input_mode || "foxglove";
      state.device = snap.device || {};
      state.latest = snap.latest || null;
      state.plane = snap.plane || (snap.latest ? snap.latest.plane : null);
      state.envStatus = snap.env_map || (snap.latest ? snap.latest.env_map : null);
      if (snap.macro_body) state.macroStatus = snap.macro_body;
      if (snap.hr09_shadow) state.hr09Status = snap.hr09_shadow;
      if (snap.hr10_shadow) state.hr10Status = snap.hr10_shadow;
      if (snap.live_camera_url) state.liveCameraUrl = snap.live_camera_url;
      if (snap.semantic_source_pref) {
        state.semanticSourcePref = snap.semantic_source_pref;
        if ($("selSemSource")) $("selSemSource").value = snap.semantic_source_pref;
      }
      if (snap.sources) applySourcesCatalog(snap.sources);
      state.trails = snap.trails || {};
      state.kinematics = snap.kinematics || {};
      state.historyEpoch = snap.history_epoch;
      state.events = snap.events || [];
      if (state.latest && state.latest.preview_2d) chartsCtrl.decodePreview2d(state.latest.preview_2d);
      if (state.latest && state.latest.playback) state.playback = state.latest.playback;
      state.envMap.version = -1;
      maybeFetchEnvMap(true);
      renderAll();
    });
    es.addEventListener("status", (ev) => {
      const msg = JSON.parse(ev.data);
      state.inputStatus = msg.status || "waiting";
      if (msg.device) state.device = msg.device;
      renderAll();
    });
    es.addEventListener("sources", (ev) => {
      applySourcesCatalog(JSON.parse(ev.data));
      renderAll();
    });
    es.addEventListener("semantic_source", (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.source) {
        state.semanticSourcePref = msg.source;
        if ($("selSemSource")) $("selSemSource").value = msg.source;
        renderAll();
      }
    });
    es.addEventListener("seek_progress", (ev) => {
      const msg = JSON.parse(ev.data);
      if ($("pbCounter")) {
        $("pbCounter").textContent = `跳转 ${msg.frame_idx}/${msg.target_idx}`;
      }
    });
    es.addEventListener("macro_body_status", (ev) => {
      state.macroStatus = JSON.parse(ev.data);
      updateInspectorCard();
      updatePersonCards();
      sceneCtrl.updateHumans();
      chartsCtrl.renderArchitectureDag();
      publishDebugState();
    });
    es.addEventListener("hr09_status", (ev) => {
      state.hr09Status = JSON.parse(ev.data);
      updateHr09Button();
      updateInspectorCard();
      updatePersonCards();
      sceneCtrl.updateHumans();
      chartsCtrl.renderArchitectureDag();
      publishDebugState();
    });
    es.addEventListener("hr10_status", (ev) => {
      state.hr10Status = JSON.parse(ev.data);
      updateHr10Button();
      updateInspectorCard();
      updatePersonCards();
      sceneCtrl.updateHumans();
      chartsCtrl.renderArchitectureDag();
      publishDebugState();
    });
    es.addEventListener("env_status", (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.plane) state.plane = msg.plane;
      if (msg.env_map) state.envStatus = msg.env_map;
      maybeFetchEnvMap(false);
      updateEnvHud();
    });
    es.onmessage = (ev) => {
      const frame = JSON.parse(ev.data);
      state.inputStatus = "streaming";
      applyFrame(frame);
    };
    es.onerror = () => {
      state.inputStatus = "closed";
      state.latest = null;
      state.trails = {};
      state.kinematics = {};
      renderAll();
    };
  }

  sceneCtrl.init();
  bindControls();
  fetchSourcesCatalog();
  fetchArchitectureData();
  connectSSE();
  renderAll();
  requestAnimationFrame(sceneCtrl.animate);
})();
