/* Offline Three.js r128 3D Spatial Human Recognition, Posture Detection & Fall Monitoring Frontend.
 * Zero external CDN dependencies. Uses window.HumanS3Lib for pure logic & formatting.
 * Consumes:
 *   - SSE /events (real-time frames + per-person real measured voxels + 2D depth PNG + HR-09 / HR-10 shadow)
 *   - GET /api/env_map?since_version=N, /api/sources, /api/diagnostics, /api/camera/frame
 *   - POST /api/env_map/{rebuild,freeze,save}, /api/source/switch, /api/playback, /api/hr09/toggle,
 *     /api/hr10/toggle, /reset-background, /api/clear
 */
(function () {
  "use strict";

  const Lib = window.HumanS3Lib;
  const MAX_TRACK_OVERLAYS = 12;
  const MAX_HUMAN_VOXELS = 4096;
  const MAX_SKEL_BONES = MAX_TRACK_OVERLAYS * 14;
  const MAX_SKEL_JOINTS = MAX_TRACK_OVERLAYS * 15;
  const MAX_TRAIL_PTS = 120;

  const state = {
    inputStatus: "waiting",
    inputMode: "foxglove",
    device: {},
    latest: null,
    plane: null,
    envStatus: null,
    hr09Status: null,
    hr10Status: null,
    sourcesCatalog: null,
    activeSourceId: null,
    liveCameraUrl: null,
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
      skeleton: true,
      bbox: true,
      trail: true,
      ring: true,
      rangeRings: true,
      labels: true,
      fov: true,
    },
    voxelColorMode: "state", // state | height | semantic
    radarTab: "depth2d",     // depth2d | topdown | perf
    eventFilter: "all",      // all | alert | track | env
    presentationMode: false,
    autoOrbit: false,
    audioEnabled: false,
    cameraPipVisible: false,
    cameraPipUserToggled: false,
    cameraLastUrl: null,
    cameraInFlight: false,
    selectedTrackId: null,
    cameraPreset: "iso",
    trails: {},
    kinematics: {},
    historyEpoch: null,
    events: [],
    webglOk: false,
    renderedHumanVoxels: 0,
    renderedSkeletons: 0,
    preview2dReady: false,
    preview2dMeta: { w: 128, h: 96, min_m: 0.3, max_m: 7.5 },
    waveHoverIdx: null,
    gridHoverPt: null,
    lastFallAlertKey: null,
    diagData: null,
  };

  const $ = (id) => document.getElementById(id);
  const waveCanvas = $("waveCanvas");
  const gridCanvas = $("gridCanvas");
  const topdownCanvas = $("topdownCanvas");
  const timelineCanvas = $("timelineCanvas");
  const gizmoCanvas = $("axisGizmoCanvas");
  const vpCanvas = $("viewport3dCanvas");
  const vpLabels = $("viewport3dLabels");
  const vpWrap = $("viewport3dWrap");

  // Offscreen canvas for fast pixel-perfect 2D depth heatmap drawing & hover range sampling
  const previewImg = new Image();
  const previewOffscreen = document.createElement("canvas");
  previewOffscreen.width = 128;
  previewOffscreen.height = 96;
  const previewOffCtx = previewOffscreen.getContext("2d", { willReadFrequently: true });
  let previewDecodeToken = 0;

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

  // Unified world (wx=fwd, wy=left, wz=up) -> Three.js right-handed (+Y up): (wx, wz, -wy)
  function sensorToWorldFallback(xyz, pitchDeg) {
    const p = ((Number(pitchDeg) || 26.0) * Math.PI) / 180.0;
    const cp = Math.cos(p);
    const sp = Math.sin(p);
    const sx = xyz[0] || 0;
    const sy = xyz[1] || 0;
    const sz = xyz[2] || 0;
    const wx = cp * sx + sp * sz;
    const wy = sy;
    const wz = -sp * sx + cp * sz + 1.3;
    return [wx, wy, wz];
  }

  function trackWorldCenter(t) {
    if (Array.isArray(t.world_xyz_m) && t.world_xyz_m.length === 3) {
      return t.world_xyz_m;
    }
    return sensorToWorldFallback(t.xyz_m || [0, 0, 0], state.device.mount_pitch_deg);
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

  // ==================== Three.js 3D Engine ====================
  const threeCtx = {
    renderer: null,
    scene: null,
    camera: null,
    controls: null,
    sensorGroup: null,
    rangeRingsGroup: null,
    envGroup: null,
    floorMesh: null,
    wallMesh: null,
    furnMesh: null,
    humanMesh: null,
    skelBoneMesh: null,
    skelJointMesh: null,
    overlays: [],
    dummyObj: null,
    tmpColor: null,
    tmpProj: null,
    tmpQuat: null,
    tmpVecA: null,
    tmpVecB: null,
    tmpDir: null,
    tmpMid: null,
    upAxis: null,
    tween: null,
  };

  function createEnvInstancedMesh(colorHex, opacity, capacity) {
    const geom = new THREE.BoxGeometry(1, 1, 1);
    const mat = new THREE.MeshLambertMaterial({
      color: colorHex,
      transparent: true,
      opacity: opacity,
      depthWrite: opacity >= 0.45,
    });
    const mesh = new THREE.InstancedMesh(geom, mat, Math.max(1, capacity));
    mesh.count = 0;
    mesh.frustumCulled = false;
    return mesh;
  }

  function buildRangeRingsGroup() {
    const grp = new THREE.Group();
    for (let r = 1; r <= 6; r++) {
      const segs = 72;
      const pts = [];
      for (let i = 0; i <= segs; i++) {
        // Semicircle in front of sensor (angle from -75 deg to +75 deg around +X)
        const ang = ((-75 + (150 * i) / segs) * Math.PI) / 180.0;
        pts.push(new THREE.Vector3(Math.cos(ang) * r, 0.008, -Math.sin(ang) * r));
      }
      const geom = new THREE.BufferGeometry().setFromPoints(pts);
      const mat = new THREE.LineBasicMaterial({
        color: r % 2 === 0 ? 0x38d9f5 : 0x2a4f78,
        transparent: true,
        opacity: r % 2 === 0 ? 0.28 : 0.16,
      });
      grp.add(new THREE.Line(geom, mat));
    }
    return grp;
  }

  function initThree() {
    if (typeof THREE === "undefined" || !vpCanvas) {
      $("webglStatus").textContent = "Three.js 未加载";
      return;
    }
    try {
      const renderer = new THREE.WebGLRenderer({
        canvas: vpCanvas,
        antialias: true,
        alpha: true,
        powerPreference: "high-performance",
      });
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
      const rect = vpWrap.getBoundingClientRect();
      renderer.setSize(Math.max(320, rect.width), Math.max(240, rect.height), false);

      const scene = new THREE.Scene();
      scene.fog = new THREE.FogExp2(0x060b14, 0.040);

      const camera = new THREE.PerspectiveCamera(
        48,
        Math.max(1, rect.width) / Math.max(1, rect.height),
        0.05,
        65
      );
      camera.position.set(-1.5, 3.25, 3.55);

      const controls = new THREE.OrbitControls(camera, vpCanvas);
      controls.enableDamping = true;
      controls.dampingFactor = 0.08;
      controls.minDistance = 0.8;
      controls.maxDistance = 24.0;
      controls.maxPolarAngle = Math.PI * 0.495;
      controls.target.set(3.0, 0.85, 0.0);
      controls.update();

      // Studio 3-point lighting for genuine 3D voxel depth
      scene.add(new THREE.HemisphereLight(0xc2daff, 0x1a273a, 0.96));
      const dir1 = new THREE.DirectionalLight(0xffffff, 0.88);
      dir1.position.set(5, 9, 6);
      scene.add(dir1);
      const dir2 = new THREE.DirectionalLight(0x58a6ff, 0.38);
      dir2.position.set(-4, 4, -5);
      scene.add(dir2);

      // Reference floor grid at world z = 0 (Three.js y = 0)
      const grid = new THREE.GridHelper(14, 28, 0x264162, 0x121e31);
      grid.position.set(3.5, 0.0, 0.0);
      scene.add(grid);

      // Metric concentric range arcs (1m..6m)
      const rangeRingsGroup = buildRangeRingsGroup();
      scene.add(rangeRingsGroup);

      // Origin axis helper
      const axes = new THREE.AxesHelper(0.50);
      axes.position.set(0, 0.012, 0);
      scene.add(axes);

      // LiDAR sensor mount marker + FOV frustum rays
      const sensorGroup = new THREE.Group();
      const cone = new THREE.Mesh(
        new THREE.ConeGeometry(0.11, 0.24, 4),
        new THREE.MeshLambertMaterial({ color: 0x38d9f5, emissive: 0x0c3445 })
      );
      cone.rotation.z = -Math.PI / 2;
      sensorGroup.add(cone);

      const fovPts = [];
      const fovDist = 6.2;
      const corners = [
        [fovDist, -1.2, -2.8],
        [fovDist, -1.2, 2.8],
        [fovDist, 1.5, 2.8],
        [fovDist, 1.5, -2.8],
      ];
      for (const c of corners) fovPts.push(0, 0, 0, c[0], c[1], c[2]);
      const fovGeom = new THREE.BufferGeometry();
      fovGeom.setAttribute("position", new THREE.Float32BufferAttribute(fovPts, 3));
      const fovLines = new THREE.LineSegments(
        fovGeom,
        new THREE.LineBasicMaterial({ color: 0x38d9f5, transparent: true, opacity: 0.22 })
      );
      sensorGroup.add(fovLines);
      sensorGroup.position.set(0, 1.32, 0);
      scene.add(sensorGroup);

      // Static environment layered group
      const envGroup = new THREE.Group();
      scene.add(envGroup);

      // Real measured multi-person human voxels InstancedMesh
      // CRITICAL (Three.js r128): setColorAt MUST be called while count === MAX_HUMAN_VOXELS
      // so instanceColor is allocated for full capacity before setting count = 0.
      const hGeom = new THREE.BoxGeometry(1, 1, 1);
      const hMat = new THREE.MeshPhongMaterial({
        color: 0xffffff,
        emissive: 0x16222d,
        shininess: 52,
      });
      const humanMesh = new THREE.InstancedMesh(hGeom, hMat, MAX_HUMAN_VOXELS);
      humanMesh.setColorAt(0, new THREE.Color(0x2ee59d));
      humanMesh.instanceColor.needsUpdate = true;
      humanMesh.count = 0;
      humanMesh.frustumCulled = false;
      scene.add(humanMesh);

      // Volumetric 3D SKEL15 bones (cylinders) & joints (spheres) rendered cleanly through human voxels
      const skelBoneGeom = new THREE.CylinderGeometry(0.017, 0.017, 1.0, 8);
      const skelBoneMat = new THREE.MeshBasicMaterial({
        color: 0xffffff,
        transparent: true,
        opacity: 0.93,
        depthTest: false,
        depthWrite: false,
      });
      const skelBoneMesh = new THREE.InstancedMesh(skelBoneGeom, skelBoneMat, MAX_SKEL_BONES);
      skelBoneMesh.setColorAt(0, new THREE.Color(0xffd166));
      skelBoneMesh.instanceColor.needsUpdate = true;
      skelBoneMesh.count = 0;
      skelBoneMesh.frustumCulled = false;
      skelBoneMesh.renderOrder = 21;
      scene.add(skelBoneMesh);

      const skelJointGeom = new THREE.SphereGeometry(1.0, 10, 8);
      const skelJointMat = new THREE.MeshBasicMaterial({
        color: 0xffffff,
        transparent: true,
        opacity: 0.97,
        depthTest: false,
        depthWrite: false,
      });
      const skelJointMesh = new THREE.InstancedMesh(skelJointGeom, skelJointMat, MAX_SKEL_JOINTS);
      skelJointMesh.setColorAt(0, new THREE.Color(0xf8fbff));
      skelJointMesh.instanceColor.needsUpdate = true;
      skelJointMesh.count = 0;
      skelJointMesh.frustumCulled = false;
      skelJointMesh.renderOrder = 22;
      scene.add(skelJointMesh);

      // Pre-allocate reusable per-person 3D overlay groups (bbox, ground ring, danger pulse ring, trail, optional skeleton)
      const boxEdgesGeom = new THREE.EdgesGeometry(new THREE.BoxGeometry(1, 1, 1));
      const ringGeom = new THREE.RingGeometry(0.28, 0.36, 36);
      ringGeom.rotateX(-Math.PI / 2);
      const pulseGeom = new THREE.RingGeometry(0.38, 0.48, 36);
      pulseGeom.rotateX(-Math.PI / 2);

      const overlays = [];
      for (let i = 0; i < MAX_TRACK_OVERLAYS; i++) {
        const grp = new THREE.Group();
        grp.visible = false;

        const bboxMat = new THREE.LineBasicMaterial({ color: 0x2ee59d });
        const bbox = new THREE.LineSegments(boxEdgesGeom, bboxMat);
        grp.add(bbox);

        const ringMat = new THREE.MeshBasicMaterial({
          color: 0x2ee59d,
          side: THREE.DoubleSide,
          transparent: true,
          opacity: 0.80,
        });
        const ring = new THREE.Mesh(ringGeom, ringMat);
        grp.add(ring);

        const pulseMat = new THREE.MeshBasicMaterial({
          color: 0xff4d6d,
          side: THREE.DoubleSide,
          transparent: true,
          opacity: 0.0,
        });
        const pulseRing = new THREE.Mesh(pulseGeom, pulseMat);
        pulseRing.visible = false;
        grp.add(pulseRing);

        const trailGeom = new THREE.BufferGeometry();
        const trailArr = new Float32Array(MAX_TRAIL_PTS * 3);
        trailGeom.setAttribute("position", new THREE.BufferAttribute(trailArr, 3));
        trailGeom.setDrawRange(0, 0);
        const trailMat = new THREE.LineBasicMaterial({
          color: 0x38d9f5,
          transparent: true,
          opacity: 0.78,
        });
        const trail = new THREE.Line(trailGeom, trailMat);
        trail.frustumCulled = false;
        grp.add(trail);

        const skelGeom = new THREE.BufferGeometry();
        const skelArr = new Float32Array(64 * 3);
        const skelColArr = new Float32Array(64 * 3);
        skelGeom.setAttribute("position", new THREE.BufferAttribute(skelArr, 3));
        skelGeom.setAttribute("color", new THREE.BufferAttribute(skelColArr, 3));
        skelGeom.setDrawRange(0, 0);
        const skelMat = new THREE.LineBasicMaterial({
          vertexColors: true,
          transparent: true,
          opacity: 0.95,
          depthTest: false,
          depthWrite: false,
        });
        const skel = new THREE.LineSegments(skelGeom, skelMat);
        skel.visible = false;
        skel.frustumCulled = false;
        skel.renderOrder = 20;
        grp.add(skel);

        scene.add(grp);

        const labelEl = document.createElement("div");
        labelEl.className = "hud-label";
        labelEl.style.display = "none";
        labelEl.addEventListener("click", (ev) => {
          ev.stopPropagation();
          const tid = labelEl.dataset.tid;
          if (tid) {
            state.selectedTrackId = tid;
            renderAll();
          }
        });
        vpLabels.appendChild(labelEl);

        overlays.push({
          group: grp,
          bbox,
          bboxMat,
          ring,
          ringMat,
          pulseRing,
          pulseMat,
          trail,
          trailGeom,
          trailArr,
          trailMat,
          skel,
          skelGeom,
          skelArr,
          skelColArr,
          hasSkeleton: false,
          labelEl,
          anchor: new THREE.Vector3(),
          isSuspected: false,
          baseRingScale: 1.0,
        });
      }

      threeCtx.renderer = renderer;
      threeCtx.scene = scene;
      threeCtx.camera = camera;
      threeCtx.controls = controls;
      threeCtx.sensorGroup = sensorGroup;
      threeCtx.rangeRingsGroup = rangeRingsGroup;
      threeCtx.envGroup = envGroup;
      threeCtx.humanMesh = humanMesh;
      threeCtx.skelBoneMesh = skelBoneMesh;
      threeCtx.skelJointMesh = skelJointMesh;
      threeCtx.overlays = overlays;
      threeCtx.dummyObj = new THREE.Object3D();
      threeCtx.tmpColor = new THREE.Color();
      threeCtx.tmpProj = new THREE.Vector3();
      threeCtx.tmpQuat = new THREE.Quaternion();
      threeCtx.tmpVecA = new THREE.Vector3();
      threeCtx.tmpVecB = new THREE.Vector3();
      threeCtx.tmpDir = new THREE.Vector3();
      threeCtx.tmpMid = new THREE.Vector3();
      threeCtx.upAxis = new THREE.Vector3(0, 1, 0);
      state.webglOk = true;

      controls.addEventListener("start", () => {
        threeCtx.tween = null;
        if (state.autoOrbit) {
          state.autoOrbit = false;
          controls.autoRotate = false;
          $("btnAutoOrbit").classList.remove("active");
        }
      });
    } catch (err) {
      state.webglOk = false;
      $("webglStatus").textContent = "WebGL 不可用: " + (err && err.message ? err.message : String(err));
    }
  }

  function applyLayerAndMaterialSettings() {
    if (!state.webglOk) return;
    const L = state.layers;
    const op = state.envOpacity;
    if (threeCtx.floorMesh) {
      threeCtx.floorMesh.visible = L.floor;
      threeCtx.floorMesh.material.opacity = 0.50 * op;
      threeCtx.floorMesh.material.depthWrite = 0.50 * op >= 0.40;
    }
    if (threeCtx.wallMesh) {
      threeCtx.wallMesh.visible = L.wall;
      threeCtx.wallMesh.material.opacity = 0.36 * op;
      threeCtx.wallMesh.material.depthWrite = false;
    }
    if (threeCtx.furnMesh) {
      threeCtx.furnMesh.visible = L.furn;
      threeCtx.furnMesh.material.opacity = 0.72 * op;
      threeCtx.furnMesh.material.depthWrite = 0.72 * op >= 0.40;
    }
    if (threeCtx.humanMesh) {
      threeCtx.humanMesh.visible = L.human;
      const xrayMode = Boolean(L.skeleton && state.renderedSkeletons > 0);
      const mat = threeCtx.humanMesh.material;
      if (Boolean(mat.transparent) !== xrayMode) {
        mat.transparent = xrayMode;
        mat.depthWrite = !xrayMode;
        mat.needsUpdate = true;
      }
      mat.opacity = xrayMode ? 0.54 : 1.0;
    }
    if (threeCtx.skelBoneMesh) threeCtx.skelBoneMesh.visible = L.skeleton;
    if (threeCtx.skelJointMesh) threeCtx.skelJointMesh.visible = L.skeleton;
    if (threeCtx.sensorGroup) threeCtx.sensorGroup.visible = L.fov;
    if (threeCtx.rangeRingsGroup) threeCtx.rangeRingsGroup.visible = L.rangeRings;
    for (let i = 0; i < threeCtx.overlays.length; i++) {
      const ov = threeCtx.overlays[i];
      ov.bbox.visible = L.bbox;
      ov.trail.visible = L.trail;
      ov.ring.visible = L.ring;
      ov.skel.visible = Boolean(ov.hasSkeleton && L.skeleton);
    }
  }

  function rebuildStaticEnvMeshes(ijk, classes, voxelSize) {
    if (!state.webglOk || !threeCtx.envGroup) return;
    const envGroup = threeCtx.envGroup;
    for (const key of ["floorMesh", "wallMesh", "furnMesh"]) {
      if (threeCtx[key]) {
        envGroup.remove(threeCtx[key]);
        threeCtx[key].geometry.dispose();
        threeCtx[key].material.dispose();
        threeCtx[key] = null;
      }
    }

    const n = classes.length;
    if (n === 0) return;

    let nFloor = 0, nWall = 0, nFurn = 0;
    for (let i = 0; i < n; i++) {
      if (classes[i] === 0) nFloor++;
      else if (classes[i] === 1) nWall++;
      else nFurn++;
    }

    const op = state.envOpacity;
    const floorMesh = nFloor > 0 ? createEnvInstancedMesh(0x305882, 0.50 * op, nFloor) : null;
    const wallMesh = nWall > 0 ? createEnvInstancedMesh(0x6394c7, 0.36 * op, nWall) : null;
    const furnMesh = nFurn > 0 ? createEnvInstancedMesh(0xc2935e, 0.72 * op, nFurn) : null;

    const dummy = threeCtx.dummyObj;
    const v = voxelSize;
    const boxScale = v * 0.94;
    dummy.rotation.set(0, 0, 0);
    dummy.scale.set(boxScale, boxScale, boxScale);

    let iF = 0, iW = 0, iU = 0;
    for (let i = 0; i < n; i++) {
      const wx = (ijk[i * 3 + 0] + 0.5) * v;
      const wy = (ijk[i * 3 + 1] + 0.5) * v;
      const wz = (ijk[i * 3 + 2] + 0.5) * v;
      dummy.position.set(wx, wz, -wy);
      dummy.updateMatrix();
      const cls = classes[i];
      if (cls === 0 && floorMesh) floorMesh.setMatrixAt(iF++, dummy.matrix);
      else if (cls === 1 && wallMesh) wallMesh.setMatrixAt(iW++, dummy.matrix);
      else if (furnMesh) furnMesh.setMatrixAt(iU++, dummy.matrix);
    }

    if (floorMesh) {
      floorMesh.count = iF;
      floorMesh.instanceMatrix.needsUpdate = true;
      envGroup.add(floorMesh);
      threeCtx.floorMesh = floorMesh;
    }
    if (wallMesh) {
      wallMesh.count = iW;
      wallMesh.instanceMatrix.needsUpdate = true;
      envGroup.add(wallMesh);
      threeCtx.wallMesh = wallMesh;
    }
    if (furnMesh) {
      furnMesh.count = iU;
      furnMesh.instanceMatrix.needsUpdate = true;
      envGroup.add(furnMesh);
      threeCtx.furnMesh = furnMesh;
    }
    applyLayerAndMaterialSettings();
  }

  function updateHuman3DScene() {
    if (!state.webglOk || !threeCtx.humanMesh) return;

    if (threeCtx.sensorGroup && state.plane && Number.isFinite(state.plane.effective_offset_m)) {
      const sh = state.plane.offset_available ? state.plane.effective_offset_m : 1.32;
      threeCtx.sensorGroup.position.set(0, Math.max(0.2, sh), 0);
    }

    const tracks = (state.latest && state.latest.state === "active" && Array.isArray(state.latest.tracks))
      ? state.latest.tracks
      : [];

    const humanMesh = threeCtx.humanMesh;
    const dummy = threeCtx.dummyObj;
    const col = threeCtx.tmpColor;
    dummy.rotation.set(0, 0, 0);

    let voxCursor = 0;
    for (let ti = 0; ti < tracks.length; ti++) {
      const t = tracks[ti];
      if (t.voxels_ijk_b64 && t.voxel_count > 0) {
        const ijk = Lib.decodeInt16Triples(t.voxels_ijk_b64);
        const v = Number(t.voxel_size_m) || 0.045;
        const sc = v * 0.96;
        dummy.scale.set(sc, sc, sc);
        const nVox = Math.floor(ijk.length / 3);
        for (let k = 0; k < nVox && voxCursor < MAX_HUMAN_VOXELS; k++) {
          const wx = (ijk[k * 3 + 0] + 0.5) * v;
          const wy = (ijk[k * 3 + 1] + 0.5) * v;
          const wz = (ijk[k * 3 + 2] + 0.5) * v;
          dummy.position.set(wx, wz, -wy);
          dummy.updateMatrix();
          humanMesh.setMatrixAt(voxCursor, dummy.matrix);

          const baseHex = Lib.resolveVoxelColorHex(t, state.voxelColorMode, wz);
          col.setHex(baseHex);
          if (state.voxelColorMode !== "height") {
            const shade = 0.78 + 0.28 * Math.max(0, Math.min(1, wz / 1.75));
            col.multiplyScalar(shade);
          }
          humanMesh.setColorAt(voxCursor, col);
          voxCursor++;
        }
      }
    }
    humanMesh.count = voxCursor;
    state.renderedHumanVoxels = voxCursor;
    humanMesh.instanceMatrix.needsUpdate = true;
    if (humanMesh.instanceColor) humanMesh.instanceColor.needsUpdate = true;

    const used = Math.min(tracks.length, MAX_TRACK_OVERLAYS);
    const skelBoneMesh = threeCtx.skelBoneMesh;
    const skelJointMesh = threeCtx.skelJointMesh;
    const vecA = threeCtx.tmpVecA;
    const vecB = threeCtx.tmpVecB;
    const dirV = threeCtx.tmpDir;
    const midV = threeCtx.tmpMid;
    const upAxis = threeCtx.upAxis;
    const quat = threeCtx.tmpQuat;
    let boneCursor = 0;
    let jointCursor = 0;
    let renderedSkels = 0;

    for (let i = 0; i < MAX_TRACK_OVERLAYS; i++) {
      const ov = threeCtx.overlays[i];
      if (i >= used) {
        ov.group.visible = false;
        ov.hasSkeleton = false;
        ov.skel.visible = false;
        ov.labelEl.style.display = "none";
        ov.isSuspected = false;
        continue;
      }
      const t = tracks[i];
      const isSelected = String(t.id) === String(state.selectedTrackId);
      const hex = Lib.resolveVoxelColorHex(t, state.voxelColorMode === "semantic" ? "semantic" : "state", t.height_m || 1.0);
      const wc = trackWorldCenter(t);

      let bmin = t.world_bbox_min;
      let bmax = t.world_bbox_max;
      if (!Array.isArray(bmin) || bmin.length !== 3 || !Array.isArray(bmax) || bmax.length !== 3) {
        const hw = Math.max(0.22, (t.horiz_m || 0.5) * 0.5);
        const hh = Math.max(0.20, (t.height_m || 1.6) * 0.5);
        bmin = [wc[0] - hw, wc[1] - hw, Math.max(0, wc[2] - hh)];
        bmax = [wc[0] + hw, wc[1] + hw, wc[2] + hh];
      }
      const sx = Math.max(0.18, bmax[0] - bmin[0]);
      const sy = Math.max(0.18, bmax[2] - bmin[2]);
      const sz = Math.max(0.18, bmax[1] - bmin[1]);
      const cx = 0.5 * (bmin[0] + bmax[0]);
      const cy = 0.5 * (bmin[2] + bmax[2]);
      const cz = -0.5 * (bmin[1] + bmax[1]);

      ov.bbox.position.set(cx, cy, cz);
      ov.bbox.scale.set(sx, sy, sz);
      ov.bboxMat.color.setHex(isSelected ? 0xffffff : hex);

      ov.ring.position.set(cx, 0.016, cz);
      const ringScale = Math.max(0.75, Math.min(2.2, (t.horiz_m || 0.55) * 1.4));
      ov.baseRingScale = ringScale;
      ov.ring.scale.set(ringScale, 1, ringScale);
      ov.ringMat.color.setHex(hex);

      ov.isSuspected = t.fall_state === "FALL_SUSPECTED";
      ov.pulseRing.position.set(cx, 0.022, cz);
      ov.pulseRing.visible = ov.isSuspected && state.layers.ring;

      const pts = state.trails[String(t.id)] || [];
      const nPts = Math.min(pts.length, MAX_TRAIL_PTS);
      for (let p = 0; p < nPts; p++) {
        const item = pts[pts.length - nPts + p];
        const pw = (Array.isArray(item.world_xyz_m) && item.world_xyz_m.length === 3)
          ? item.world_xyz_m
          : sensorToWorldFallback(item.xyz_m || [0, 0, 0], state.device.mount_pitch_deg);
        ov.trailArr[p * 3 + 0] = pw[0];
        ov.trailArr[p * 3 + 1] = 0.04;
        ov.trailArr[p * 3 + 2] = -pw[1];
      }
      ov.trailGeom.attributes.position.needsUpdate = true;
      ov.trailGeom.setDrawRange(0, nPts);
      ov.trailMat.color.setHex(hex);

      const hr10Allowed = !(state.hr10Status && state.hr10Status.available && !state.hr10Status.enabled);
      if (hr10Allowed && Array.isArray(t.skeleton_3d) && t.skeleton_3d.length >= 2) {
        const segs = Math.min(t.skeleton_3d.length, 64);
        const nBones = Math.floor(segs / 2);
        for (let b = 0; b < nBones; b++) {
          const p0 = t.skeleton_3d[b * 2];
          const p1 = t.skeleton_3d[b * 2 + 1];
          const x0 = Number(p0 && p0[0]) || 0;
          const y0 = Number(p0 && p0[2]) || 0;
          const z0 = -(Number(p0 && p0[1]) || 0);
          const x1 = Number(p1 && p1[0]) || 0;
          const y1 = Number(p1 && p1[2]) || 0;
          const z1 = -(Number(p1 && p1[1]) || 0);

          const v0 = b * 2;
          const v1 = b * 2 + 1;
          ov.skelArr[v0 * 3 + 0] = x0;
          ov.skelArr[v0 * 3 + 1] = y0;
          ov.skelArr[v0 * 3 + 2] = z0;
          ov.skelArr[v1 * 3 + 0] = x1;
          ov.skelArr[v1 * 3 + 1] = y1;
          ov.skelArr[v1 * 3 + 2] = z1;

          const bHex = Lib.skel15BoneHex(b);
          col.setHex(bHex);
          ov.skelColArr[v0 * 3 + 0] = col.r;
          ov.skelColArr[v0 * 3 + 1] = col.g;
          ov.skelColArr[v0 * 3 + 2] = col.b;
          ov.skelColArr[v1 * 3 + 0] = col.r;
          ov.skelColArr[v1 * 3 + 1] = col.g;
          ov.skelColArr[v1 * 3 + 2] = col.b;

          if (skelBoneMesh && boneCursor < MAX_SKEL_BONES) {
            vecA.set(x0, y0, z0);
            vecB.set(x1, y1, z1);
            dirV.subVectors(vecB, vecA);
            const len = dirV.length();
            if (len > 1e-4) {
              midV.addVectors(vecA, vecB).multiplyScalar(0.5);
              dirV.multiplyScalar(1.0 / len);
              if (dirV.y < -0.9999) {
                quat.setFromAxisAngle(new THREE.Vector3(1, 0, 0), Math.PI);
              } else {
                quat.setFromUnitVectors(upAxis, dirV);
              }
              dummy.position.copy(midV);
              dummy.quaternion.copy(quat);
              const radScale = (b <= 1 ? 1.25 : 1.0) * (isSelected ? 1.15 : 1.0);
              dummy.scale.set(radScale, len, radScale);
              dummy.updateMatrix();
              skelBoneMesh.setMatrixAt(boneCursor, dummy.matrix);
              skelBoneMesh.setColorAt(boneCursor, col);
              boneCursor++;
            }
          }
        }
        ov.skelGeom.attributes.position.needsUpdate = true;
        ov.skelGeom.attributes.color.needsUpdate = true;
        ov.skelGeom.setDrawRange(0, nBones * 2);
        ov.hasSkeleton = true;
        ov.skel.visible = state.layers.skeleton;
        renderedSkels++;

        if (skelJointMesh) {
          const jList = Array.isArray(t.skeleton_joints_3d) && t.skeleton_joints_3d.length > 0
            ? t.skeleton_joints_3d
            : t.skeleton_3d;
          const jVis = Array.isArray(t.skeleton_joint_vis) ? t.skeleton_joint_vis : null;
          dummy.quaternion.identity();
          for (let j = 0; j < jList.length && jointCursor < MAX_SKEL_JOINTS; j++) {
            const jp = jList[j];
            if (!jp || jp.length < 3) continue;
            const vis = jVis && j < jVis.length ? Number(jVis[j]) : 0.85;
            const r = j === 2 ? 0.056 : (j <= 1 ? 0.036 : 0.029);
            dummy.position.set(Number(jp[0]) || 0, Number(jp[2]) || 0, -(Number(jp[1]) || 0));
            dummy.scale.set(r, r, r);
            dummy.updateMatrix();
            skelJointMesh.setMatrixAt(jointCursor, dummy.matrix);
            if (j === 2) {
              col.setHex(vis >= 0.50 ? 0xfff3c4 : 0xffb84d);
            } else {
              col.setHex(vis >= 0.55 ? 0xe8f9ff : 0xffb84d);
            }
            skelJointMesh.setColorAt(jointCursor, col);
            jointCursor++;
          }
        }
      } else {
        ov.hasSkeleton = false;
        ov.skel.visible = false;
      }

      ov.anchor.set(cx, bmax[2] + 0.17, cz);
      const stInfo = Lib.fallStateInfo(t.fall_state);
      const spd = Number.isFinite(t.horiz_speed_mps) ? t.horiz_speed_mps.toFixed(2) : "0.00";
      const semInfo = t.semantic_label && t.semantic_label !== "unknown" ? Lib.semanticInfo(t.semantic_label) : null;
      const semPart = semInfo
        ? ` · ${semInfo.shortLabel}${Number.isFinite(t.semantic_confidence) ? Math.round(t.semantic_confidence * 100) + "%" : ""}`
        : ` · ${Lib.inferKinematicActivity(t).label}`;
      ov.labelEl.dataset.tid = String(t.id);
      ov.labelEl.textContent = `#${t.id} ${stInfo.shortLabel}${semPart} · H=${(t.height_m || 0).toFixed(2)}m · ${spd}m/s`;
      ov.labelEl.className = "hud-label " + (t.fall_state || "UNKNOWN") + (isSelected ? " selected" : "");
      ov.group.visible = true;
    }

    state.renderedSkeletons = renderedSkels;
    if (skelBoneMesh) {
      skelBoneMesh.count = boneCursor;
      skelBoneMesh.instanceMatrix.needsUpdate = true;
      if (skelBoneMesh.instanceColor) skelBoneMesh.instanceColor.needsUpdate = true;
    }
    if (skelJointMesh) {
      skelJointMesh.count = jointCursor;
      skelJointMesh.instanceMatrix.needsUpdate = true;
      if (skelJointMesh.instanceColor) skelJointMesh.instanceColor.needsUpdate = true;
    }
    applyLayerAndMaterialSettings();
  }

  function computeCameraPreset(preset) {
    const b = state.envMap.bounds || { min: [0, -3, 0], max: [6, 3, 2.5] };
    const midX = 0.5 * ((b.min[0] || 0) + (b.max[0] || 6));
    const midY = 0.5 * ((b.min[1] || -2) + (b.max[1] || 2));
    const span = Math.max(3.6, (b.max[0] || 6) - (b.min[0] || 0), (b.max[1] || 2) - (b.min[1] || -2));
    const tx = Number.isFinite(midX) && midX > 0.5 ? midX : 3.0;
    const tz = Number.isFinite(midY) ? -midY : 0.0;

    if (preset === "overview") {
      return {
        pos: new THREE.Vector3(tx - span * 0.92, span * 0.82, tz + span * 0.90),
        target: new THREE.Vector3(tx, 0.78, tz),
      };
    }
    if (preset === "front") {
      return {
        pos: new THREE.Vector3(-0.35, 1.55, tz),
        target: new THREE.Vector3(Math.max(2.8, tx), 0.92, tz),
      };
    }
    if (preset === "side") {
      return {
        pos: new THREE.Vector3(tx, 1.65, tz + Math.max(4.4, span * 0.85)),
        target: new THREE.Vector3(tx, 0.85, tz),
      };
    }
    if (preset === "top") {
      return {
        pos: new THREE.Vector3(tx, Math.max(6.8, span * 1.42), tz + 0.02),
        target: new THREE.Vector3(tx, 0.0, tz),
      };
    }
    if (preset === "follow") {
      const tracks = (state.latest && state.latest.tracks) || [];
      const chosen = tracks.find((t) => String(t.id) === String(state.selectedTrackId)) || tracks[0];
      if (chosen) {
        const wc = trackWorldCenter(chosen);
        return {
          pos: new THREE.Vector3(wc[0] - 2.3, Math.max(1.8, wc[2] + 1.4), -wc[1] + 2.0),
          target: new THREE.Vector3(wc[0], Math.max(0.5, wc[2]), -wc[1]),
        };
      }
    }
    return {
      pos: new THREE.Vector3(-1.45, 3.22, 3.45),
      target: new THREE.Vector3(tx, 0.82, tz),
    };
  }

  function setCameraPreset(preset) {
    state.cameraPreset = preset;
    document.querySelectorAll("#cameraPresetGroup button[data-preset]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.preset === preset);
    });
    if (!state.webglOk) return;
    const goal = computeCameraPreset(preset);
    threeCtx.tween = {
      startMs: performance.now(),
      durMs: 420,
      fromPos: threeCtx.camera.position.clone(),
      toPos: goal.pos,
      fromTgt: threeCtx.controls.target.clone(),
      toTgt: goal.target,
    };
  }

  function drawAxisGizmo() {
    if (!gizmoCanvas || !state.webglOk || !threeCtx.camera) return;
    const ctx = gizmoCanvas.getContext("2d");
    const w = gizmoCanvas.width;
    const h = gizmoCanvas.height;
    ctx.clearRect(0, 0, w, h);

    const cx = w * 0.5;
    const cy = h * 0.5;
    const r = 26;

    // Subtle dark circular backdrop
    ctx.fillStyle = "rgba(8, 14, 24, 0.72)";
    ctx.strokeStyle = "rgba(52, 82, 122, 0.65)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.arc(cx, cy, 34, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();

    // World axes in Three.js coords: X_fwd=(1,0,0), Y_left=(0,0,-1), Z_up=(0,1,0)
    const invQ = threeCtx.tmpQuat.copy(threeCtx.camera.quaternion).invert();
    const axes = [
      { vec: new THREE.Vector3(1, 0, 0).applyQuaternion(invQ), color: "#ff647c", label: "X前" },
      { vec: new THREE.Vector3(0, 0, -1).applyQuaternion(invQ), color: "#2ee59d", label: "Y左" },
      { vec: new THREE.Vector3(0, 1, 0).applyQuaternion(invQ), color: "#38d9f5", label: "Z上" },
    ];
    axes.sort((a, b) => a.vec.z - b.vec.z);
    for (const ax of axes) {
      const ex = cx + ax.vec.x * r;
      const ey = cy - ax.vec.y * r;
      ctx.strokeStyle = ax.color;
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(cx, cy);
      ctx.lineTo(ex, ey);
      ctx.stroke();

      ctx.fillStyle = ax.color;
      ctx.beginPath();
      ctx.arc(ex, ey, 3, 0, Math.PI * 2);
      ctx.fill();

      ctx.font = "bold 9px sans-serif";
      ctx.fillText(ax.label, ex + (ax.vec.x >= 0 ? 4 : -18), ey + 3);
    }
  }

  function animateThree(nowMs) {
    requestAnimationFrame(animateThree);
    if (!state.webglOk || !threeCtx.renderer) return;

    if (state.cameraPreset === "follow" && !threeCtx.tween) {
      const tracks = (state.latest && state.latest.tracks) || [];
      const chosen = tracks.find((t) => String(t.id) === String(state.selectedTrackId)) || tracks[0];
      if (chosen) {
        const wc = trackWorldCenter(chosen);
        const tgtGoal = new THREE.Vector3(wc[0], Math.max(0.55, wc[2]), -wc[1]);
        const posGoal = new THREE.Vector3(wc[0] - 2.3, Math.max(1.8, wc[2] + 1.35), -wc[1] + 1.9);
        threeCtx.controls.target.lerp(tgtGoal, 0.08);
        threeCtx.camera.position.lerp(posGoal, 0.06);
      }
    }

    if (threeCtx.tween) {
      const tw = threeCtx.tween;
      const frac = Math.min(1, (nowMs - tw.startMs) / tw.durMs);
      const ease = 1 - Math.pow(1 - frac, 3);
      threeCtx.camera.position.lerpVectors(tw.fromPos, tw.toPos, ease);
      threeCtx.controls.target.lerpVectors(tw.fromTgt, tw.toTgt, ease);
      if (frac >= 1) threeCtx.tween = null;
    }

    // Animate expanding fall-alert shockwave rings
    const pulsePhase = (nowMs % 1200) / 1200.0;
    for (let i = 0; i < threeCtx.overlays.length; i++) {
      const ov = threeCtx.overlays[i];
      if (ov.isSuspected && ov.group.visible && state.layers.ring) {
        const s = ov.baseRingScale * (1.0 + pulsePhase * 1.45);
        ov.pulseRing.scale.set(s, 1, s);
        ov.pulseMat.opacity = (1.0 - pulsePhase) * 0.72;
        ov.pulseRing.visible = true;
      } else {
        ov.pulseRing.visible = false;
      }
    }

    threeCtx.controls.update();
    threeCtx.renderer.render(threeCtx.scene, threeCtx.camera);
    drawAxisGizmo();

    // Project 3D floating HUD labels to screen pixels with priority-based anti-overlap
    const w = vpWrap.clientWidth;
    const h = vpWrap.clientHeight;
    const proj = threeCtx.tmpProj;
    const placed = [];
    const candidates = [];
    for (let i = 0; i < threeCtx.overlays.length; i++) {
      const ov = threeCtx.overlays[i];
      if (!ov.group.visible || !state.layers.labels) {
        ov.labelEl.style.display = "none";
        continue;
      }
      proj.copy(ov.anchor).project(threeCtx.camera);
      if (proj.z < -1 || proj.z > 1) {
        ov.labelEl.style.display = "none";
        continue;
      }
      const sx = (proj.x * 0.5 + 0.5) * w;
      const sy = (-proj.y * 0.5 + 0.5) * h;
      if (sx < 20 || sx > w - 20 || sy < 30 || sy > h - 20) {
        ov.labelEl.style.display = "none";
        continue;
      }
      const prio = ov.isSuspected ? 3 : (ov.labelEl.classList.contains("FALLING") ? 2 : 1);
      candidates.push({ ov, sx, sy, prio });
    }
    candidates.sort((a, b) => (b.prio - a.prio) || (a.sy - b.sy));
    for (let i = 0; i < candidates.length; i++) {
      const c = candidates[i];
      const estW = Math.min(260, Math.max(120, c.ov.labelEl.textContent.length * 7.2));
      const estH = 24;
      let y = c.sy;
      for (let tries = 0; tries < 5; tries++) {
        let hit = false;
        for (let j = 0; j < placed.length; j++) {
          const p = placed[j];
          if (Math.abs(c.sx - p.x) < 0.5 * (estW + p.w) + 6 && Math.abs(y - p.y) < estH + 3) {
            y = p.y - estH - 4;
            hit = true;
            break;
          }
        }
        if (!hit) break;
      }
      y = Math.max(54, y);
      placed.push({ x: c.sx, y, w: estW });
      c.ov.labelEl.style.display = "block";
      c.ov.labelEl.style.left = c.sx.toFixed(1) + "px";
      c.ov.labelEl.style.top = y.toFixed(1) + "px";
    }
  }

  // ==================== Static Env Map & Source Catalog Sync ====================
  function maybeFetchEnvMap(force) {
    if (state.envFetching) return;
    const serverVer = state.envStatus && Number.isFinite(state.envStatus.map_version)
      ? state.envStatus.map_version
      : null;
    if (!force && serverVer !== null && serverVer === state.envMap.version) {
      return;
    }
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
          rebuildStaticEnvMeshes(ijk, classes, state.envMap.voxelSize);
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

  function applySourcesCatalog(cat) {
    if (!cat || !Array.isArray(cat.sources)) return;
    state.sourcesCatalog = cat;
    state.activeSourceId = cat.active_source_id;
    if (cat.hr09_shadow) state.hr09Status = cat.hr09_shadow;
    if (cat.hr10_shadow) state.hr10Status = cat.hr10_shadow;
    if (cat.live_camera_url) state.liveCameraUrl = cat.live_camera_url;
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
      btn.classList.remove("active");
      btn.disabled = true;
      btn.title = "未挂载 HR-09 v2 纯 NumPy 模型，仅运行 C++17 纯几何运动学链";
      return;
    }
    btn.disabled = false;
    btn.classList.toggle("active", Boolean(h.enabled));
    btn.textContent = h.enabled ? "HR-09 语义: 开" : "HR-09 语义: 关";
  }

  function updateHr10Button() {
    const btn = $("btnHr10Toggle");
    if (!btn) return;
    const h = state.hr10Status;
    if (!h || !h.available) {
      btn.textContent = "HR-10 未挂载";
      btn.classList.remove("active");
      btn.disabled = true;
      btn.title = "未挂载 HR-10 SKEL15 纯 NumPy 导出模型";
      return;
    }
    btn.disabled = false;
    btn.classList.toggle("active", Boolean(h.enabled));
    btn.textContent = h.enabled ? "HR-10 骨架: 开" : "HR-10 骨架: 关";
    btn.title = h.enabled
      ? "HR-10 SKEL15 3D 骨架记忆与动作影子已开启（只读影子，confirmed=false，real_MPJPE=UNKNOWN）"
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
    freezeBtn.classList.toggle("active", isFrozen);

    const pl = state.plane || {};
    const rmsMm = pl.quality && Number.isFinite(pl.quality.rms_m)
      ? `RMS ${(pl.quality.rms_m * 1000).toFixed(1)}mm`
      : "精修中";
    const stageStr = pl.stage === "refined_plane"
      ? `refined_plane (${rmsMm})`
      : (pl.stage || "gravity_only");
    const statusStr = isFrozen ? "已冻结" : (es.converged ? "已收敛" : "建模中");
    $("envProgressMeta").textContent =
      `环境: ${statusStr} · ${es.frames_ingested || 0}帧 · ${counts.total || 0}体素 · ${stageStr} · v${es.map_version || 0}`;

    const offsetTxt = pl.offset_available && Number.isFinite(pl.offset_m)
      ? `H=${pl.offset_m.toFixed(2)}m`
      : "待零点";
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

    // Auto-open PiP for sessions that have synchronized RGB camera unless user explicitly closed it
    if (pb && pb.kind === "session" && pb.has_camera && !state.cameraPipUserToggled) {
      state.cameraPipVisible = true;
    } else if (!camUrl && !state.cameraPipUserToggled) {
      state.cameraPipVisible = false;
    }

    pip.classList.toggle("visible", state.cameraPipVisible);
    vpWrap.classList.toggle("pip-open", state.cameraPipVisible);
    btn.classList.toggle("active", state.cameraPipVisible);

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
    if (spSel && pb.speed != null) {
      spSel.value = String(pb.speed);
    }
    $("pbCounter").textContent = `f${String(pb.frame_idx || 0).padStart(3, "0")} / ${pb.total_frames}`;
    drawTimeline();
  }

  function drawTimeline() {
    const pb = state.playback;
    if (!timelineCanvas || !pb || !pb.total_frames) return;
    const { ctx, w, h } = resizeCanvas2D(timelineCanvas);
    if (w < 20 || h < 8) return;
    ctx.clearRect(0, 0, w, h);

    const n = pb.total_frames;
    const tl = Array.isArray(pb.timeline) ? pb.timeline : [];
    const bw = w / Math.max(1, n);

    for (let i = 0; i < n; i++) {
      const code = i < tl.length ? tl[i] : -1;
      if (code === 3) ctx.fillStyle = "rgba(255, 84, 112, 0.88)";
      else if (code === 2) ctx.fillStyle = "rgba(255, 184, 77, 0.78)";
      else if (code === 1) ctx.fillStyle = "rgba(46, 229, 157, 0.52)";
      else if (code === 0) ctx.fillStyle = "rgba(56, 92, 138, 0.42)";
      else ctx.fillStyle = "rgba(20, 32, 50, 0.45)";
      ctx.fillRect(i * bw, 3, Math.max(1, bw + 0.4), h - 6);
    }

    // Playhead cursor
    const px = ((pb.frame_idx || 0) / Math.max(1, n - 1)) * w;
    ctx.strokeStyle = "#ffffff";
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(px, 0);
    ctx.lineTo(px, h);
    ctx.stroke();
  }

  // ==================== Header, Alert Strip, KPIs & Sidebar ====================
  function resizeCanvas2D(c) {
    const dpr = window.devicePixelRatio || 1;
    const rect = c.getBoundingClientRect();
    const w = Math.max(1, Math.round(rect.width * dpr));
    const h = Math.max(1, Math.round(rect.height * dpr));
    if (c.width !== w || c.height !== h) {
      c.width = w;
      c.height = h;
    }
    const ctx = c.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, w: rect.width, h: rect.height };
  }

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

      // Performance tab numbers & stacked bar
      const dMs = Number(f.materialize_ms) || 0;
      const tMs = Number(f.tracker_ms) || 0;
      const eMs = Number(f.env_ms) || 0;
      const pMs = Number(f.preview_ms) || 0;
      const hMs = Number(f.hr09_ms) || 0;
      const h10Ms = Number(f.hr10_ms) || 0;
      const tot = Math.max(0.1, dMs + tMs + eMs + pMs + hMs + h10Ms);
      $("mMat").textContent = `${dMs.toFixed(1)} ms`;
      $("mTrk").textContent = `${tMs.toFixed(1)} ms`;
      $("mEnvMs").textContent = `${eMs.toFixed(1)} ms`;
      $("mPrevMs").textContent = `${pMs.toFixed(1)} ms`;
      $("mHr09Ms").textContent = `${hMs.toFixed(1)} ms`;
      if ($("mHr10Ms")) $("mHr10Ms").textContent = `${h10Ms.toFixed(1)} ms`;
      $("mCellsSeed").textContent = `${f.valid_cells || 0} / ${f.fg_seeds || 0}`;
      $("segDecode").style.width = `${(dMs / tot) * 100}%`;
      $("segTracker").style.width = `${(tMs / tot) * 100}%`;
      $("segEnv").style.width = `${(eMs / tot) * 100}%`;
      $("segPreview").style.width = `${(pMs / tot) * 100}%`;
      $("segHr09").style.width = `${(hMs / tot) * 100}%`;
      if ($("segHr10")) $("segHr10").style.width = `${(h10Ms / tot) * 100}%`;
      $("perfBudgetNote").textContent = `合计 ${tot.toFixed(1)} ms · 目标 ≤ 35 ms`;
    }

    // Global posture KPI summary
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

    // Alert bar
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
    if (!Array.isArray(tracks) || tracks.length === 0) return null;
    if (state.selectedTrackId != null) {
      const hit = tracks.find((t) => String(t.id) === String(state.selectedTrackId));
      if (hit) return hit;
    }
    // Prefer any FALL_SUSPECTED or FALLING target automatically when nothing is explicitly locked
    const sus = tracks.find((t) => t.fall_state === "FALL_SUSPECTED");
    if (sus) {
      state.selectedTrackId = String(sus.id);
      return sus;
    }
    state.selectedTrackId = String(tracks[0].id);
    return tracks[0];
  }

  function updateInspectorCard() {
    const tracks = (state.latest && Array.isArray(state.latest.tracks)) ? state.latest.tracks : [];
    const t = pickSelectedTrack(tracks);

    const s0 = $("fsmStep0");
    const s1 = $("fsmStep1");
    const s2 = $("fsmStep2");
    s0.className = "fsm-step";
    s1.className = "fsm-step";
    s2.className = "fsm-step";

    const barsEl = $("postureBars");
    const hr10Strip = $("hr10SkelStrip");
    if (!t) {
      $("inspTitle").textContent = "状态侦测与跌倒状态机";
      $("inspBadge").textContent = "等待目标";
      $("inspBadge").className = "badge";
      barsEl.innerHTML = '<div class="empty" style="padding:8px 4px">走入雷达视野或切换场景后，实时展示姿态概率分布与跌倒状态机</div>';
      if (hr10Strip) hr10Strip.style.display = "none";
      $("inspKinLine").textContent = "峰值下坠速度 -- · 峰值加速度 --";
      $("inspTruthTag").textContent = "confirmed=false · 非真值";
      return;
    }

    const stInfo = Lib.fallStateInfo(t.fall_state);
    const act = Lib.inferKinematicActivity(t);
    $("inspTitle").textContent = `目标 #${t.id} · ${act.label}`;
    $("inspBadge").textContent = stInfo.shortLabel + (t.baseline_ready ? " · 基线就绪" : " · 基线建立中");
    $("inspBadge").className = "badge " + (t.fall_state === "FALL_SUSPECTED" ? "err" : (t.fall_state === "FALLING" ? "warn" : "ok"));

    if (t.fall_state === "UPRIGHT") s0.classList.add("active-upright");
    else if (t.fall_state === "FALLING") s1.classList.add("active-falling");
    else if (t.fall_state === "FALL_SUSPECTED") s2.classList.add("active-suspected");

    const probs = t.posture_probs && typeof t.posture_probs === "object" ? t.posture_probs : null;
    const hasShadowProbs = Boolean(probs && Object.keys(probs).length > 0 && t.semantic_label && t.semantic_label !== "unknown");
    const isHr10Shared = t.semantic_source === "hr10";

    if (hasShadowProbs) {
      const pUp = Number(probs.upright) || 0;
      const pSit = Number(probs.sit_squat_bend) || 0;
      const pLow = Number(probs.low_on_floor) || 0;
      const fProb = Number.isFinite(t.fall_event_prob) ? t.fall_event_prob : 0;
      const rows = [
        { lbl: "站立 upright", val: pUp, col: "#2ee59d" },
        { lbl: "坐蹲弯腰 sit/bend", val: pSit, col: "#ffb84d" },
        { lbl: "低位倒地 low_floor", val: pLow, col: "#ff5470" },
        {
          lbl: "时序跌倒 fall_prob",
          val: fProb,
          col: t.fall_candidate_state === "fall_candidate_active" ? "#ff3b6b" : "#7aa7ff",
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
      $("inspTruthTag").textContent = isHr10Shared
        ? `HR-10 骨架影子: ${Lib.hr09StateZh(t.fall_candidate_state)} · 非真值`
        : `HR-09 影子: ${Lib.hr09StateZh(t.fall_candidate_state)} · 非真值`;
    } else {
      // Pure geometric kinematics gauges (never fabricate ML probabilities)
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
      $("inspTruthTag").textContent = "纯几何运动学特征 · confirmed=false";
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
          `<span><span class="h10-tag">HR-10 SKEL15</span> · 记忆身高 <strong>${Lib.escapeHtml(hTxt)}</strong> · 可见度 <strong>${Lib.escapeHtml(visTxt)}</strong></span>` +
          `<span>骨架体态 <strong>${Lib.escapeHtml(pTxt)}</strong> · <span class="h10-muted" title="纯仿真训练 9 类动作提示，非真实真值">仿真提示 ${Lib.escapeHtml(a9Txt)}</span></span>`;
        hr10Strip.style.display = "flex";
      } else {
        hr10Strip.style.display = "none";
      }
    }

    const pv = Number.isFinite(t.peak_down_vel) ? t.peak_down_vel.toFixed(2) : "0.00";
    const pa = Number.isFinite(t.peak_down_acc) ? t.peak_down_acc.toFixed(2) : "0.00";
    $("inspKinLine").textContent = `峰值下坠 ${pv} m/s · 峰加 ${pa} m/s² · 触发 ${Lib.fallReasonZh(t.fall_reason)}`;
  }

  function updatePersonCards() {
    const tracks = (state.latest && Array.isArray(state.latest.tracks)) ? state.latest.tracks : [];
    $("tableMeta").textContent = `${tracks.length} 名锁定人体 · 距上次续期实时更新`;
    const list = $("personList");
    if (tracks.length === 0) {
      const text = state.inputStatus === "streaming" && state.latest && state.latest.state === "active"
        ? "当前视野无锁定人体目标（静态房间环境持续渲染中）"
        : "暂无实时识别结果";
      list.innerHTML = `<div class="empty">${text}</div>`;
      return;
    }

    pickSelectedTrack(tracks);

    // Sort highest severity first so FALL_SUSPECTED / FALLING always stay visible on top
    const sorted = tracks.slice().sort((a, b) => {
      const sa = Lib.fallStateInfo(a.fall_state).severity;
      const sb = Lib.fallStateInfo(b.fall_state).severity;
      if (sb !== sa) return sb - sa;
      return (a.id || 0) - (b.id || 0);
    });

    list.innerHTML = sorted.map((t) => {
      const wc = trackWorldCenter(t);
      const hexStr = "#" + Lib.stateHex(t.fall_state, t.id).toString(16).padStart(6, "0");
      const sel = String(t.id) === String(state.selectedTrackId) ? " selected" : "";
      const spd = Number.isFinite(t.horiz_speed_mps) ? t.horiz_speed_mps.toFixed(2) : "0.00";
      const still = Number.isFinite(t.still_sec) ? t.still_sec.toFixed(1) : "—";
      const stSafe = Lib.escapeHtml(t.fall_state || "UNKNOWN");
      const stZh = Lib.escapeHtml(Lib.fallStateInfo(t.fall_state).shortLabel);
      const tidSafe = Lib.escapeHtml(t.id);
      const semInfo = t.semantic_label && t.semantic_label !== "unknown" ? Lib.semanticInfo(t.semantic_label) : null;
      const semPill = semInfo
        ? `<span class="pill sem">${Lib.escapeHtml(semInfo.shortLabel)} ${Number.isFinite(t.semantic_confidence) ? Math.round(t.semantic_confidence * 100) + "%" : ""}</span>`
        : `<span class="pill UNKNOWN">${Lib.escapeHtml(Lib.inferKinematicActivity(t).label)}</span>`;
      const skInfo = Lib.summarizeSkeletonTrack(t);
      const skelPill = skInfo.active
        ? `<span class="pill skel" title="HR-10 SKEL15 3D 骨架记忆（real_MPJPE=UNKNOWN）">骨架${skInfo.heightM != null ? " " + skInfo.heightM.toFixed(2) + "m" : ""}</span> `
        : "";
      return `<div class="person-card ${stSafe}${sel}" data-tid="${tidSafe}">
        <div class="pc-top">
          <span class="pc-id"><i class="pc-dot" style="background:${hexStr}"></i>人体 #${tidSafe}</span>
          <span>${skelPill}${semPill} <span class="pill ${stSafe}">${stZh}</span></span>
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
      card.addEventListener("click", () => {
        state.selectedTrackId = card.dataset.tid;
        renderAll();
      });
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

  // ==================== 2D Analytical Charts ====================
  function decodePreview2d(preview) {
    if (!preview || !preview.png_b64) return;
    state.preview2dMeta = {
      w: preview.w || 128,
      h: preview.h || 96,
      min_m: preview.min_m != null ? preview.min_m : 0.3,
      max_m: preview.max_m != null ? preview.max_m : 7.5,
    };
    const tok = ++previewDecodeToken;
    const tmp = new Image();
    tmp.onload = () => {
      if (tok !== previewDecodeToken) return;
      if (previewOffscreen.width !== tmp.width || previewOffscreen.height !== tmp.height) {
        previewOffscreen.width = tmp.width;
        previewOffscreen.height = tmp.height;
      }
      previewOffCtx.drawImage(tmp, 0, 0);
      previewImg.src = tmp.src;
      state.preview2dReady = true;
      if (state.radarTab === "depth2d") drawScanGrid();
    };
    tmp.src = "data:image/png;base64," + preview.png_b64;
  }

  function drawScanGrid() {
    if (state.radarTab !== "depth2d") return;
    const { ctx, w, h } = resizeCanvas2D(gridCanvas);
    if (w < 30 || h < 30) return;
    ctx.clearRect(0, 0, w, h);

    const padL = 8;
    const padT = 8;
    const padR = 30;
    const padB = 10;
    const gw = Math.max(40, w - padL - padR);
    const gh = Math.max(40, h - padT - padB);

    // Draw real-time 2D Turbo range heatmap when available
    if (state.preview2dReady && previewOffscreen.width > 0) {
      ctx.save();
      ctx.imageSmoothingEnabled = false;
      ctx.drawImage(previewOffscreen, padL, padT, gw, gh);
      ctx.restore();
    } else {
      ctx.fillStyle = "#080d16";
      ctx.fillRect(padL, padT, gw, gh);
    }

    // Subtle 4x4 grid overlay
    ctx.strokeStyle = "rgba(88,166,255,0.16)";
    ctx.lineWidth = 1;
    ctx.strokeRect(padL, padT, gw, gh);
    for (let i = 1; i < 4; i++) {
      ctx.beginPath();
      ctx.moveTo(padL + (gw * i) / 4, padT);
      ctx.lineTo(padL + (gw * i) / 4, padT + gh);
      ctx.moveTo(padL, padT + (gh * i) / 4);
      ctx.lineTo(padL + gw, padT + (gh * i) / 4);
      ctx.stroke();
    }

    // Mini right-edge depth colorbar (0.3 m -> 7.5 m)
    const barX = padL + gw + 6;
    const barW = 8;
    const grad = ctx.createLinearGradient(0, padT, 0, padT + gh);
    grad.addColorStop(0.0, "#ff705c");
    grad.addColorStop(0.22, "#ffc248");
    grad.addColorStop(0.45, "#36e8a2");
    grad.addColorStop(0.70, "#2ecef5");
    grad.addColorStop(1.0, "#1c3670");
    ctx.fillStyle = grad;
    ctx.fillRect(barX, padT, barW, gh);
    ctx.fillStyle = "#8499b5";
    ctx.font = "9px monospace";
    ctx.fillText("近", barX - 1, padT + 8);
    ctx.fillText("远", barX - 1, padT + gh - 2);

    // Track bounding boxes
    const tracks = (state.latest && Array.isArray(state.latest.tracks)) ? state.latest.tracks : [];
    for (const t of tracks) {
      const [c0, r0, c1, r1] = t.box || [0, 0, 0, 0];
      const x = padL + (c0 / 256) * gw;
      const y = padT + (r0 / 192) * gh;
      const bw = Math.max(4, ((c1 - c0 + 1) / 256) * gw);
      const bh = Math.max(4, ((r1 - r0 + 1) / 192) * gh);
      const col = Lib.stateCss(t.fall_state);
      const isSel = String(t.id) === String(state.selectedTrackId);
      ctx.fillStyle = col + "22";
      ctx.fillRect(x, y, bw, bh);
      ctx.strokeStyle = isSel ? "#ffffff" : col;
      ctx.lineWidth = isSel ? 2.2 : 1.6;
      ctx.strokeRect(x, y, bw, bh);

      const tag = `#${t.id} ${(t.height_m || 0).toFixed(2)}m`;
      ctx.font = "bold 10.5px sans-serif";
      const tw = ctx.measureText(tag).width + 6;
      const ty = Math.max(padT + 12, y - 3);
      ctx.fillStyle = "rgba(6, 11, 20, 0.82)";
      ctx.fillRect(x, ty - 11, tw, 13);
      ctx.fillStyle = "#f2f7ff";
      ctx.fillText(tag, x + 3, ty - 1);
    }

    // Hover readout
    const hoverEl = $("gridHover");
    const hp = state.gridHoverPt;
    if (hp && hp.x >= padL && hp.x <= padL + gw && hp.y >= padT && hp.y <= padT + gh) {
      const u = (hp.x - padL) / gw;
      const v = (hp.y - padT) / gh;
      const col256 = Math.min(255, Math.max(0, Math.floor(u * 256)));
      const row192 = Math.min(191, Math.max(0, Math.floor(v * 192)));
      let distTxt = "无回波";
      if (state.preview2dReady) {
        const px = Math.min(previewOffscreen.width - 1, Math.floor(u * previewOffscreen.width));
        const py = Math.min(previewOffscreen.height - 1, Math.floor(v * previewOffscreen.height));
        const pix = previewOffCtx.getImageData(px, py, 1, 1).data;
        const rng = Lib.estimateRangeFromRgb(pix[0], pix[1], pix[2], state.preview2dMeta.min_m, state.preview2dMeta.max_m);
        if (rng != null) distTxt = `${rng.toFixed(2)} m`;
      }
      hoverEl.textContent = `格 (r${row192}, c${col256}) · 距离 ${distTxt}`;
      hoverEl.style.display = "block";
    } else if (hoverEl) {
      hoverEl.style.display = "none";
    }
  }

  function drawTopDownRadar() {
    if (state.radarTab !== "topdown" || !topdownCanvas) return;
    const { ctx, w, h } = resizeCanvas2D(topdownCanvas);
    if (w < 30 || h < 30) return;
    ctx.clearRect(0, 0, w, h);

    // Sensor at bottom-center, +X upward (0..6.5 m), +Y left (-3.5..+3.5 m)
    const maxRange = 6.5;
    const cx = w * 0.5;
    const cy = h - 14;
    const scale = Math.min((h - 24) / maxRange, (w - 24) / 7.2);

    const toPx = (wx, wy) => [cx - wy * scale, cy - wx * scale];

    // Range arcs
    ctx.strokeStyle = "rgba(56, 217, 245, 0.22)";
    ctx.lineWidth = 1;
    ctx.font = "9.5px monospace";
    ctx.fillStyle = "#6f87a6";
    for (let r = 1; r <= 6; r++) {
      ctx.beginPath();
      ctx.arc(cx, cy, r * scale, -Math.PI * 0.92, -Math.PI * 0.08);
      ctx.stroke();
      ctx.fillText(`${r}m`, cx + 4, cy - r * scale + 10);
    }

    // FOV rays
    ctx.strokeStyle = "rgba(56, 217, 245, 0.30)";
    for (const deg of [-55, 55]) {
      const rad = (deg * Math.PI) / 180;
      const [ex, ey] = toPx(Math.cos(rad) * maxRange, Math.sin(rad) * maxRange);
      ctx.beginPath();
      ctx.moveTo(cx, cy);
      ctx.lineTo(ex, ey);
      ctx.stroke();
    }

    // Static room bounds outline if available
    const b = state.envMap && state.envMap.bounds;
    if (b && Array.isArray(b.min) && Array.isArray(b.max) && b.max[0] > b.min[0]) {
      const [x1, y1] = toPx(b.max[0], b.max[1]);
      const [x2, y2] = toPx(b.min[0], b.min[1]);
      ctx.strokeStyle = "rgba(108, 158, 209, 0.45)";
      ctx.setLineDash([4, 4]);
      ctx.strokeRect(Math.min(x1, x2), Math.min(y1, y2), Math.abs(x2 - x1), Math.abs(y2 - y1));
      ctx.setLineDash([]);
    }

    // Trails
    Object.keys(state.trails).forEach((tid) => {
      const pts = state.trails[tid] || [];
      if (pts.length < 2) return;
      ctx.strokeStyle = "rgba(56, 217, 245, 0.55)";
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      pts.forEach((pt, idx) => {
        const w3 = Array.isArray(pt.world_xyz_m) && pt.world_xyz_m.length === 3
          ? pt.world_xyz_m
          : sensorToWorldFallback(pt.xyz_m || [0, 0, 0], state.device.mount_pitch_deg);
        const [px, py] = toPx(w3[0], w3[1]);
        if (idx === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      });
      ctx.stroke();
    });

    // Current locked humans
    const tracks = (state.latest && Array.isArray(state.latest.tracks)) ? state.latest.tracks : [];
    for (const t of tracks) {
      const wc = trackWorldCenter(t);
      const [px, py] = toPx(wc[0], wc[1]);
      const col = Lib.stateCss(t.fall_state);
      const isSel = String(t.id) === String(state.selectedTrackId);
      ctx.fillStyle = col;
      ctx.beginPath();
      ctx.arc(px, py, isSel ? 7 : 5.5, 0, Math.PI * 2);
      ctx.fill();
      if (isSel) {
        ctx.strokeStyle = "#fff";
        ctx.lineWidth = 1.8;
        ctx.stroke();
      }
      ctx.fillStyle = "#eef5ff";
      ctx.font = "bold 10.5px sans-serif";
      ctx.fillText(`#${t.id}`, px + 8, py + 3);
    }

    // Sensor dot
    ctx.fillStyle = "#38d9f5";
    ctx.beginPath();
    ctx.arc(cx, cy, 4.5, 0, Math.PI * 2);
    ctx.fill();
  }

  function drawWaveforms() {
    const { ctx, w, h } = resizeCanvas2D(waveCanvas);
    if (w < 30 || h < 30) return;
    ctx.clearRect(0, 0, w, h);

    const tracks = (state.latest && Array.isArray(state.latest.tracks)) ? state.latest.tracks : [];
    let primaryId = null;
    if (state.selectedTrackId != null && state.kinematics[String(state.selectedTrackId)]) {
      primaryId = String(state.selectedTrackId);
    } else if (tracks.length > 0) {
      primaryId = String(tracks[0].id);
    } else {
      const keys = Object.keys(state.kinematics);
      if (keys.length > 0) primaryId = keys[keys.length - 1];
    }
    const samples = primaryId ? (state.kinematics[primaryId] || []) : [];
    const lastS = samples.length > 0 ? samples[samples.length - 1] : null;
    $("waveTarget").textContent = primaryId && lastS
      ? `#${primaryId} · H=${lastS.h.toFixed(2)}m · drop=${lastS.drop.toFixed(2)}m · v=${lastS.v.toFixed(2)}m/s`
      : "当前无锁定目标";

    const padL = 34;
    const padR = 10;
    const midY = h * 0.50;
    const topY0 = 18;
    const topY1 = midY - 6;
    const botY0 = midY + 18;
    const botY1 = h - 6;
    const plotW = Math.max(20, w - padL - padR);

    // State background shading (FALLING amber / FALL_SUSPECTED red)
    if (samples.length >= 2) {
      const stepX = plotW / (samples.length - 1);
      for (let i = 0; i < samples.length; i++) {
        const st = samples[i].state;
        if (st === "FALL_SUSPECTED") ctx.fillStyle = "rgba(255, 84, 112, 0.16)";
        else if (st === "FALLING") ctx.fillStyle = "rgba(255, 184, 77, 0.12)";
        else continue;
        ctx.fillRect(padL + i * stepX - stepX * 0.5, topY0, stepX + 1, botY1 - topY0);
      }
    }

    // Panel divider & Y ticks
    ctx.strokeStyle = "rgba(88,166,255,0.20)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(padL, midY);
    ctx.lineTo(w - padR, midY);
    ctx.stroke();

    ctx.fillStyle = "#7c94b3";
    ctx.font = "9.5px monospace";
    ctx.fillText("2.2m", 3, topY0 + 6);
    ctx.fillText("0.55", 3, topY1 - (0.55 / 2.2) * (topY1 - topY0) + 3);
    ctx.fillText("0.0m", 3, topY1);
    ctx.fillText("+4", 10, botY0 + 6);
    ctx.fillText(" 0", 10, 0.5 * (botY0 + botY1) + 3);
    ctx.fillText("-4", 10, botY1);

    ctx.fillStyle = "#8da5c4";
    ctx.font = "10px sans-serif";
    ctx.fillText("高度 H (绿) · 落差 drop (黄) · 红虚线=低位门限 0.55m", padL + 2, 12);
    ctx.fillText("垂向速度 v (青, ±4m/s) · 加速度 a (红, ±12m/s²)", padL + 2, midY + 12);

    // Threshold guides: H=0.55m & v=-0.70m/s
    ctx.save();
    ctx.setLineDash([4, 4]);
    const hThrY = topY1 - (0.55 / 2.2) * (topY1 - topY0);
    ctx.strokeStyle = "rgba(255, 84, 112, 0.55)";
    ctx.beginPath();
    ctx.moveTo(padL, hThrY);
    ctx.lineTo(w - padR, hThrY);
    ctx.stroke();

    const vZeroY = botY1 - ((0 - (-4)) / 8) * (botY1 - botY0);
    ctx.strokeStyle = "rgba(138, 156, 182, 0.28)";
    ctx.beginPath();
    ctx.moveTo(padL, vZeroY);
    ctx.lineTo(w - padR, vZeroY);
    ctx.stroke();

    const vThrY = botY1 - ((-0.70 - (-4)) / 8) * (botY1 - botY0);
    ctx.strokeStyle = "rgba(56, 217, 245, 0.42)";
    ctx.beginPath();
    ctx.moveTo(padL, vThrY);
    ctx.lineTo(w - padR, vThrY);
    ctx.stroke();
    ctx.restore();

    if (samples.length < 2) return;
    const n = samples.length;
    const xOf = (i) => padL + (i / Math.max(1, n - 1)) * plotW;
    const plotLine = (color, getter, yMin, yMax, yTop, yBot) => {
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.65;
      ctx.beginPath();
      samples.forEach((s, i) => {
        const val = Math.max(yMin, Math.min(yMax, Number(getter(s)) || 0));
        const frac = (val - yMin) / (yMax - yMin);
        const y = yBot - frac * (yBot - yTop);
        if (i === 0) ctx.moveTo(xOf(i), y);
        else ctx.lineTo(xOf(i), y);
      });
      ctx.stroke();
    };
    plotLine("#2ee59d", (s) => s.h, 0, 2.2, topY0, topY1);
    plotLine("#ffb84d", (s) => s.drop, 0, 2.2, topY0, topY1);
    plotLine("#38d9f5", (s) => s.v, -4.0, 4.0, botY0, botY1);
    plotLine("#ff5470", (s) => s.a, -12.0, 12.0, botY0, botY1);

    // Interactive hover cursor
    const hoverEl = $("waveHover");
    if (state.waveHoverIdx != null && state.waveHoverIdx >= 0 && state.waveHoverIdx < n) {
      const idx = state.waveHoverIdx;
      const sx = xOf(idx);
      const s = samples[idx];
      ctx.strokeStyle = "rgba(255, 255, 255, 0.55)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(sx, topY0);
      ctx.lineTo(sx, botY1);
      ctx.stroke();
      hoverEl.textContent = `样本 ${idx + 1}/${n} · H=${s.h.toFixed(2)}m · drop=${s.drop.toFixed(2)}m · v=${s.v.toFixed(2)} · a=${s.a.toFixed(1)} · ${Lib.fallStateInfo(s.state).shortLabel}`;
      hoverEl.style.display = "block";
    } else if (hoverEl) {
      hoverEl.style.display = "none";
    }
  }

  // ==================== Diagnostics Modal ====================
  function openDiagnosticsModal() {
    $("diagModal").classList.add("open");
    refreshDiagnostics();
  }

  function closeDiagnosticsModal() {
    $("diagModal").classList.remove("open");
  }

  function refreshDiagnostics() {
    $("diagJsonPre").textContent = "正在拉取 /api/diagnostics …";
    fetch("/api/diagnostics")
      .then((r) => r.json())
      .then((d) => {
        state.diagData = d;
        const h = d.health || {};
        const tm = d.timings || {};
        const pl = h.plane || {};
        const em = h.env_map || {};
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
            v: hr.available ? (hr.enabled ? `已开启 (${hr.shadow_ms || 0} ms)` : "已暂停") : "未挂载 (纯几何)",
          },
          {
            k: "HR-10 SKEL15 3D 骨架影子",
            v: hr10.available
              ? (hr10.enabled ? `已开启 (${hr10.shadow_ms || 0} ms · ${hr10.active_skeletons || 0}具 · MPJPE 未知)` : "已暂停")
              : "未挂载",
          },
        ];
        $("diagSummaryGrid").innerHTML = cards.map((c) => `
          <div class="diag-box">
            <span class="dk">${Lib.escapeHtml(c.k)}</span>
            <span class="dv mono">${Lib.escapeHtml(c.v)}</span>
          </div>`).join("");
        $("diagJsonPre").textContent = JSON.stringify(d, null, 2);
      })
      .catch((err) => {
        $("diagJsonPre").textContent = "拉取 /api/diagnostics 失败: " + String(err);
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
      renderedHumanVoxels: state.renderedHumanVoxels,
      renderedSkeletons: state.renderedSkeletons,
      envMapVersion: state.envMap.version,
      envCounts: state.envMap.counts,
      envFrozen: state.envMap.frozen,
      planeStage: state.plane ? state.plane.stage : null,
      cameraPreset: state.cameraPreset,
      voxelColorMode: state.voxelColorMode,
      radarTab: state.radarTab,
      presentationMode: state.presentationMode,
      preview2dReady: state.preview2dReady,
      cameraPipVisible: state.cameraPipVisible,
      hr09Enabled: Boolean(state.hr09Status && state.hr09Status.enabled),
      hr10Enabled: Boolean(state.hr10Status && state.hr10Status.enabled),
      skeletonLayerVisible: Boolean(state.layers.skeleton),
      playback: state.playback ? {
        frame_idx: state.playback.frame_idx,
        total_frames: state.playback.total_frames,
        paused: state.playback.paused,
      } : null,
      tracks: tracks.map((t) => ({
        id: t.id,
        fall_state: t.fall_state,
        semantic_label: t.semantic_label || null,
        has_skeleton_3d: Array.isArray(t.skeleton_3d) && t.skeleton_3d.length === 28,
        hr10_posture_label: t.hr10_posture_label || null,
        hr10_height_m: t.hr10_height_m != null ? t.hr10_height_m : null,
        hr10_height_locked: Boolean(t.hr10_height_locked),
        height_m: t.height_m,
        voxel_count: t.voxel_count || 0,
      })),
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
    updateHuman3DScene();
    drawScanGrid();
    drawTopDownRadar();
    drawWaveforms();
    publishDebugState();
  }

  function applyFrame(frame) {
    if (frame.history_epoch !== state.historyEpoch) {
      state.trails = {};
      state.kinematics = {};
      state.selectedTrackId = null;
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
    state.latest = frame;
    if (frame.device) state.device = frame.device;
    if (frame.plane) state.plane = frame.plane;
    if (frame.hr09_shadow) state.hr09Status = frame.hr09_shadow;
    if (frame.hr10_shadow) state.hr10Status = frame.hr10_shadow;
    if (frame.playback) {
      state.playback = frame.playback;
      if (frame.playback.source_id) {
        state.activeSourceId = frame.playback.source_id;
      }
    }
    if (frame.preview_2d) decodePreview2d(frame.preview_2d);
    if (frame.env_map) {
      state.envStatus = frame.env_map;
      if (frame.env_map.map_version !== state.envMap.version) {
        maybeFetchEnvMap(false);
      }
    }
    if (Array.isArray(frame.events_head)) state.events = frame.events_head;

    if (frame.state === "active" && Array.isArray(frame.tracks)) {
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
          state: t.fall_state,
          sem: t.semantic_label || null,
        });
        if (state.kinematics[tid].length > 120) state.kinematics[tid].shift();
      }
    }
    renderAll();
  }

  // ==================== Event Bindings & Keyboard Shortcuts ====================
  function resize3D() {
    if (state.webglOk && threeCtx.renderer && vpWrap) {
      const rect = vpWrap.getBoundingClientRect();
      const w = Math.max(320, rect.width);
      const h = Math.max(240, rect.height);
      threeCtx.camera.aspect = w / h;
      threeCtx.camera.updateProjectionMatrix();
      threeCtx.renderer.setSize(w, h, false);
    }
    drawScanGrid();
    drawTopDownRadar();
    drawWaveforms();
    drawTimeline();
  }

  function togglePresentationMode() {
    state.presentationMode = !state.presentationMode;
    document.body.classList.toggle("presentation-mode", state.presentationMode);
    $("btnPresent").classList.toggle("active", state.presentationMode);
    $("btnPresent").textContent = state.presentationMode ? "退出展示" : "展示模式";
    setTimeout(resize3D, 40);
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
        }
      })
      .catch(() => {});
  }

  function bindControls() {
    // Camera presets
    document.querySelectorAll("#cameraPresetGroup button[data-preset]").forEach((btn) => {
      btn.addEventListener("click", () => setCameraPreset(btn.dataset.preset));
    });

    // Auto-orbit turntable toggle
    $("btnAutoOrbit").addEventListener("click", () => {
      state.autoOrbit = !state.autoOrbit;
      $("btnAutoOrbit").classList.toggle("active", state.autoOrbit);
      if (threeCtx.controls) {
        threeCtx.controls.autoRotate = state.autoOrbit;
        threeCtx.controls.autoRotateSpeed = 1.4;
      }
      showToast(state.autoOrbit ? "已开启 3D 自动环绕展示" : "已关闭自动环绕");
    });

    // 3D PNG Snapshot
    $("btnSnapshot").addEventListener("click", () => {
      if (!state.webglOk || !threeCtx.renderer) return;
      threeCtx.renderer.render(threeCtx.scene, threeCtx.camera);
      const url = vpCanvas.toDataURL("image/png");
      const a = document.createElement("a");
      a.href = url;
      a.download = `rk3588_3d_seq${state.latest && state.latest.seq != null ? state.latest.seq : 0}.png`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      showToast("已导出 3D 视口 PNG 截图");
    });

    // Human voxel color mode
    document.querySelectorAll("#voxelColorGroup button").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.voxelColorMode = btn.dataset.color || "state";
        document.querySelectorAll("#voxelColorGroup button").forEach((b) =>
          b.classList.toggle("active", b === btn)
        );
        updateHuman3DScene();
        publishDebugState();
      });
    });

    // Layer popover
    const pop = $("layerPopover");
    $("btnLayers").addEventListener("click", (ev) => {
      ev.stopPropagation();
      const open = pop.classList.toggle("open");
      $("btnLayers").classList.toggle("active", open);
    });
    $("btnCloseLayers").addEventListener("click", () => {
      pop.classList.remove("open");
      $("btnLayers").classList.remove("active");
    });
    document.addEventListener("click", (ev) => {
      if (pop.classList.contains("open") && !pop.contains(ev.target) && ev.target !== $("btnLayers")) {
        pop.classList.remove("open");
        $("btnLayers").classList.remove("active");
      }
    });

    const layerMap = {
      layFloor: "floor",
      layWall: "wall",
      layFurn: "furn",
      layHuman: "human",
      laySkeleton: "skeleton",
      layBbox: "bbox",
      layTrail: "trail",
      layRing: "ring",
      layRangeRings: "rangeRings",
      layLabels: "labels",
      layFov: "fov",
    };
    Object.keys(layerMap).forEach((elId) => {
      const el = $(elId);
      if (!el) return;
      el.addEventListener("change", (ev) => {
        state.layers[layerMap[elId]] = Boolean(ev.target.checked);
        applyLayerAndMaterialSettings();
        publishDebugState();
      });
    });

    $("rngEnvOpacity").addEventListener("input", (ev) => {
      const pct = Math.max(10, Math.min(100, Number(ev.target.value) || 68));
      state.envOpacity = pct / 100.0;
      $("envOpacityVal").textContent = `${pct}%`;
      applyLayerAndMaterialSettings();
    });

    // Environment lifecycle buttons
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

    // Source Switcher
    $("sourceSelect").addEventListener("change", (ev) => {
      const targetId = ev.target.value;
      if (!targetId) return;
      state.selectedTrackId = null;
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

    // HR-09 shadow toggle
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
          showToast(d.enabled ? "HR-09 v2 影子姿态推理已启用 (confirmed=false)" : "HR-09 影子语义已暂停");
        })
        .catch(() => {});
    });

    // HR-10 SKEL15 3D skeleton shadow toggle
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
            updateHuman3DScene();
            publishDebugState();
            showToast(d.enabled ? "HR-10 SKEL15 3D骨架影子已开启 (real_MPJPE=UNKNOWN)" : "HR-10 3D骨架影子已暂停");
          })
          .catch(() => {});
      });
    }

    // Camera PiP toggle
    $("btnCamToggle").addEventListener("click", () => {
      state.cameraPipUserToggled = true;
      state.cameraPipVisible = !state.cameraPipVisible;
      state.cameraLastUrl = null;
      updateCameraPip();
      publishDebugState();
    });
    $("btnClosePip").addEventListener("click", () => {
      state.cameraPipUserToggled = true;
      state.cameraPipVisible = false;
      updateCameraPip();
      publishDebugState();
    });

    // Presentation mode, diagnostics, audio, reset bg, clear
    $("btnPresent").addEventListener("click", togglePresentationMode);
    $("btnDiag").addEventListener("click", openDiagnosticsModal);
    $("btnCloseDiag").addEventListener("click", closeDiagnosticsModal);
    $("btnRefreshDiag").addEventListener("click", refreshDiagnostics);
    $("btnDownloadDiag").addEventListener("click", () => {
      if (state.diagData) downloadJsonFile("rk3588_human_s3_diagnostics.json", state.diagData);
    });
    $("diagModal").addEventListener("click", (ev) => {
      if (ev.target === $("diagModal")) closeDiagnosticsModal();
    });

    $("btnAudio").addEventListener("click", () => {
      state.audioEnabled = !state.audioEnabled;
      $("btnAudio").classList.toggle("active", state.audioEnabled);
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
    $("btnPbStep").addEventListener("click", () => postPlayback({ action: "step" }));
    $("btnPbRestart").addEventListener("click", () => postPlayback({ action: "restart" }));
    $("selPbSpeed").addEventListener("change", (ev) => postPlayback({ action: "speed", speed: Number(ev.target.value) }));

    $("timelineWrap").addEventListener("click", (ev) => {
      const pb = state.playback;
      if (!pb || !pb.total_frames) return;
      const rect = $("timelineWrap").getBoundingClientRect();
      const frac = Math.max(0, Math.min(1, (ev.clientX - rect.left) / Math.max(1, rect.width)));
      const targetIdx = Math.round(frac * (pb.total_frames - 1));
      postPlayback({ action: "seek", frame_idx: targetIdx });
    });

    // Bottom right tabs (depth2d / topdown / perf)
    document.querySelectorAll("#radarTabGroup button").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.radarTab = btn.dataset.tab || "depth2d";
        document.querySelectorAll("#radarTabGroup button").forEach((b) =>
          b.classList.toggle("active", b === btn)
        );
        $("tabDepth2d").style.display = state.radarTab === "depth2d" ? "block" : "none";
        $("tabTopdown").style.display = state.radarTab === "topdown" ? "block" : "none";
        $("tabPerf").classList.toggle("active", state.radarTab === "perf");
        drawScanGrid();
        drawTopDownRadar();
        publishDebugState();
      });
    });

    // Event log filter & export
    document.querySelectorAll("#evFilterGroup button").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.eventFilter = btn.dataset.filter || "all";
        document.querySelectorAll("#evFilterGroup button").forEach((b) =>
          b.classList.toggle("active", b === btn)
        );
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

    // Interactive hover on waveform & 2D scan grid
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
      drawWaveforms();
    });
    waveCanvas.addEventListener("mouseleave", () => {
      state.waveHoverIdx = null;
      drawWaveforms();
    });

    gridCanvas.addEventListener("mousemove", (ev) => {
      const rect = gridCanvas.getBoundingClientRect();
      state.gridHoverPt = { x: ev.clientX - rect.left, y: ev.clientY - rect.top };
      drawScanGrid();
    });
    gridCanvas.addEventListener("mouseleave", () => {
      state.gridHoverPt = null;
      drawScanGrid();
    });

    // Keyboard shortcuts (ignore when typing in select/input)
    window.addEventListener("keydown", (ev) => {
      const tag = ev.target && ev.target.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (ev.key === "Escape") {
        closeDiagnosticsModal();
        pop.classList.remove("open");
        $("btnLayers").classList.remove("active");
        return;
      }
      if (ev.key === "1") setCameraPreset("iso");
      else if (ev.key === "2") setCameraPreset("overview");
      else if (ev.key === "3") setCameraPreset("front");
      else if (ev.key === "4") setCameraPreset("side");
      else if (ev.key === "5") setCameraPreset("top");
      else if (ev.key === "6") setCameraPreset("follow");
      else if (ev.key === "f" || ev.key === "F") togglePresentationMode();
      else if (ev.key === "s" || ev.key === "S") $("btnSnapshot").click();
      else if (ev.code === "Space" && state.playback && state.playback.total_frames > 0) {
        ev.preventDefault();
        postPlayback({ action: "toggle" });
      } else if (ev.key === "ArrowRight" && state.playback && state.playback.total_frames > 0) {
        ev.preventDefault();
        postPlayback({ action: "step" });
      }
    });

    window.addEventListener("resize", resize3D);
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
      if (snap.hr09_shadow) state.hr09Status = snap.hr09_shadow;
      if (snap.hr10_shadow) state.hr10Status = snap.hr10_shadow;
      if (snap.live_camera_url) state.liveCameraUrl = snap.live_camera_url;
      if (snap.sources) applySourcesCatalog(snap.sources);
      state.trails = snap.trails || {};
      state.kinematics = snap.kinematics || {};
      state.historyEpoch = snap.history_epoch;
      state.events = snap.events || [];
      if (state.latest && state.latest.preview_2d) decodePreview2d(state.latest.preview_2d);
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
      const cat = JSON.parse(ev.data);
      applySourcesCatalog(cat);
      renderAll();
    });
    es.addEventListener("hr09_status", (ev) => {
      state.hr09Status = JSON.parse(ev.data);
      updateHr09Button();
      updateInspectorCard();
    });
    es.addEventListener("hr10_status", (ev) => {
      state.hr10Status = JSON.parse(ev.data);
      updateHr10Button();
      updateInspectorCard();
      updateHuman3DScene();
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

  initThree();
  bindControls();
  fetchSourcesCatalog();
  connectSSE();
  renderAll();
  requestAnimationFrame(animateThree);
})();
