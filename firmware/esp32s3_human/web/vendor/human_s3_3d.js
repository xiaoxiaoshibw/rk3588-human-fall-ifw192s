/* Offline Three.js r128 3D Spatial Human + Static Environment Voxel Fusion Frontend
 * Zero external CDN dependencies. Consumes:
 *   - SSE /events (lightweight real-time frames + per-person real measured voxels)
 *   - GET /api/env_map?since_version=N (compact static env voxels pulled only on version change)
 *   - POST /api/env_map/{rebuild,freeze,save}, POST /api/clear
 */
(function () {
  "use strict";

  const PERSON_PALETTE = [
    0x2ee59d, // emerald
    0x38d9f5, // cyan
    0x60a5fa, // sky
    0xa78bfa, // violet
    0x34d399, // mint
    0xf472b6, // rose
    0x4ade80, // lime
    0x22d3ee, // aqua
  ];

  const MAX_TRACK_OVERLAYS = 12;
  const MAX_HUMAN_VOXELS = 4096;
  const MAX_TRAIL_PTS = 120;

  const state = {
    inputStatus: "waiting",
    inputMode: "foxglove",
    device: {},
    latest: null,
    plane: null,
    envStatus: null,
    envMap: {
      version: -1,
      voxelSize: 0.06,
      counts: { total: 0, floor: 0, wall: 0, furniture: 0 },
      bounds: { min: [0, -3, 0], max: [6, 3, 2.5] },
      frozen: false,
      converged: false,
    },
    envFetching: false,
    envVisible: true,
    envOpacity: 0.70,
    selectedTrackId: null,
    cameraPreset: "iso",
    trails: {},
    kinematics: {},
    historyEpoch: null,
    events: [],
    webglOk: false,
    renderedHumanVoxels: 0,
  };

  const $ = (id) => document.getElementById(id);
  const waveCanvas = $("waveCanvas");
  const gridCanvas = $("gridCanvas");
  const vpCanvas = $("viewport3dCanvas");
  const vpLabels = $("viewport3dLabels");
  const vpWrap = $("viewport3dWrap");

  function stateHex(st, idNum) {
    if (st === "FALL_SUSPECTED") return 0xff4d6d;
    if (st === "FALLING") return 0xffb84d;
    if (st === "UPRIGHT") {
      const idx = Math.abs(Number(idNum) || 0) % PERSON_PALETTE.length;
      return PERSON_PALETTE[idx];
    }
    return 0x8a9cb6;
  }

  function stateCss(st) {
    if (st === "FALL_SUSPECTED") return "#ff5470";
    if (st === "FALLING") return "#ffb84d";
    if (st === "UPRIGHT") return "#2ee59d";
    return "#8a9cb6";
  }

  function formatTime(ms) {
    if (!ms) return "--:--:--";
    const d = new Date(ms);
    return d.toTimeString().slice(0, 8) + "." + String(d.getMilliseconds()).padStart(3, "0");
  }

  function decodeBase64ToBytes(b64) {
    if (!b64) return new Uint8Array(0);
    const bin = atob(b64);
    const len = bin.length;
    const out = new Uint8Array(len);
    for (let i = 0; i < len; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  function decodeInt16Triples(b64) {
    const bytes = decodeBase64ToBytes(b64);
    if (bytes.byteLength < 6) return new Int16Array(0);
    return new Int16Array(bytes.buffer, bytes.byteOffset, Math.floor(bytes.byteLength / 2));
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
    envGroup: null,
    floorMesh: null,
    wallMesh: null,
    furnMesh: null,
    humanMesh: null,
    overlays: [],
    dummyObj: null,
    tmpColor: null,
    tmpProj: null,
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
      scene.fog = new THREE.FogExp2(0x070c14, 0.045);

      const camera = new THREE.PerspectiveCamera(
        48,
        Math.max(1, rect.width) / Math.max(1, rect.height),
        0.05,
        60
      );
      camera.position.set(-1.6, 3.3, 3.6);

      const controls = new THREE.OrbitControls(camera, vpCanvas);
      controls.enableDamping = true;
      controls.dampingFactor = 0.08;
      controls.minDistance = 0.8;
      controls.maxDistance = 24.0;
      controls.maxPolarAngle = Math.PI * 0.495;
      controls.target.set(3.0, 0.85, 0.0);
      controls.update();

      // Studio 3-point lighting for genuine 3D depth on voxels
      scene.add(new THREE.HemisphereLight(0xbcd6ff, 0x1a2638, 0.92));
      const dir1 = new THREE.DirectionalLight(0xffffff, 0.85);
      dir1.position.set(5, 9, 6);
      scene.add(dir1);
      const dir2 = new THREE.DirectionalLight(0x58a6ff, 0.35);
      dir2.position.set(-4, 4, -5);
      scene.add(dir2);

      // Reference floor grid at world z = 0 (Three.js y = 0)
      const grid = new THREE.GridHelper(12, 24, 0x2a4566, 0x152236);
      grid.position.set(3.5, 0.0, 0.0);
      scene.add(grid);

      // Subtle axis indicator near origin (X fwd red, Y up green, Z right blue)
      const axes = new THREE.AxesHelper(0.55);
      axes.position.set(0, 0.01, 0);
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
      for (const c of corners) {
        fovPts.push(0, 0, 0, c[0], c[1], c[2]);
      }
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
      // so instanceColor is allocated for the full capacity before setting count = 0.
      const hGeom = new THREE.BoxGeometry(1, 1, 1);
      const hMat = new THREE.MeshPhongMaterial({
        color: 0xffffff,
        emissive: 0x16222b,
        shininess: 48,
      });
      const humanMesh = new THREE.InstancedMesh(hGeom, hMat, MAX_HUMAN_VOXELS);
      const initCol = new THREE.Color(0x2ee59d);
      humanMesh.setColorAt(0, initCol);
      humanMesh.instanceColor.needsUpdate = true;
      humanMesh.count = 0;
      humanMesh.frustumCulled = false;
      scene.add(humanMesh);

      // Pre-allocate reusable per-person 3D overlay groups (bbox, floor ring, trail, optional skeleton)
      const boxEdgesGeom = new THREE.EdgesGeometry(new THREE.BoxGeometry(1, 1, 1));
      const ringGeom = new THREE.RingGeometry(0.28, 0.36, 32);
      ringGeom.rotateX(-Math.PI / 2);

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
          opacity: 0.78,
        });
        const ring = new THREE.Mesh(ringGeom, ringMat);
        grp.add(ring);

        const trailGeom = new THREE.BufferGeometry();
        const trailArr = new Float32Array(MAX_TRAIL_PTS * 3);
        trailGeom.setAttribute("position", new THREE.BufferAttribute(trailArr, 3));
        trailGeom.setDrawRange(0, 0);
        const trailMat = new THREE.LineBasicMaterial({
          color: 0x38d9f5,
          transparent: true,
          opacity: 0.75,
        });
        const trail = new THREE.Line(trailGeom, trailMat);
        trail.frustumCulled = false;
        grp.add(trail);

        const skelGeom = new THREE.BufferGeometry();
        const skelArr = new Float32Array(64 * 3);
        skelGeom.setAttribute("position", new THREE.BufferAttribute(skelArr, 3));
        skelGeom.setDrawRange(0, 0);
        const skelMat = new THREE.LineBasicMaterial({ color: 0xffffff });
        const skel = new THREE.LineSegments(skelGeom, skelMat);
        skel.visible = false;
        grp.add(skel);

        scene.add(grp);

        const labelEl = document.createElement("div");
        labelEl.className = "hud-label";
        labelEl.style.display = "none";
        vpLabels.appendChild(labelEl);

        overlays.push({
          group: grp,
          bbox,
          bboxMat,
          ring,
          ringMat,
          trail,
          trailGeom,
          trailArr,
          trailMat,
          skel,
          skelGeom,
          skelArr,
          labelEl,
          anchor: new THREE.Vector3(),
        });
      }

      threeCtx.renderer = renderer;
      threeCtx.scene = scene;
      threeCtx.camera = camera;
      threeCtx.controls = controls;
      threeCtx.sensorGroup = sensorGroup;
      threeCtx.envGroup = envGroup;
      threeCtx.humanMesh = humanMesh;
      threeCtx.overlays = overlays;
      threeCtx.dummyObj = new THREE.Object3D();
      threeCtx.tmpColor = new THREE.Color();
      threeCtx.tmpProj = new THREE.Vector3();
      state.webglOk = true;

      controls.addEventListener("start", () => {
        threeCtx.tween = null;
      });
    } catch (err) {
      state.webglOk = false;
      $("webglStatus").textContent = "WebGL 不可用: " + (err && err.message ? err.message : String(err));
    }
  }

  function applyEnvMaterialSettings() {
    if (!threeCtx.envGroup) return;
    threeCtx.envGroup.visible = state.envVisible;
    const op = state.envOpacity;
    if (threeCtx.floorMesh) {
      threeCtx.floorMesh.material.opacity = 0.50 * op;
      threeCtx.floorMesh.material.depthWrite = 0.50 * op >= 0.40;
    }
    if (threeCtx.wallMesh) {
      threeCtx.wallMesh.material.opacity = 0.36 * op;
      threeCtx.wallMesh.material.depthWrite = false;
    }
    if (threeCtx.furnMesh) {
      threeCtx.furnMesh.material.opacity = 0.72 * op;
      threeCtx.furnMesh.material.depthWrite = 0.72 * op >= 0.40;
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
      const ix = ijk[i * 3 + 0];
      const iy = ijk[i * 3 + 1];
      const iz = ijk[i * 3 + 2];
      const wx = (ix + 0.5) * v;
      const wy = (iy + 0.5) * v;
      const wz = (iz + 0.5) * v;
      dummy.position.set(wx, wz, -wy);
      dummy.updateMatrix();
      const cls = classes[i];
      if (cls === 0 && floorMesh) {
        floorMesh.setMatrixAt(iF++, dummy.matrix);
      } else if (cls === 1 && wallMesh) {
        wallMesh.setMatrixAt(iW++, dummy.matrix);
      } else if (furnMesh) {
        furnMesh.setMatrixAt(iU++, dummy.matrix);
      }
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
    applyEnvMaterialSettings();
  }

  function updateHuman3DScene() {
    if (!state.webglOk || !threeCtx.humanMesh) return;

    // Update sensor height marker from ground plane offset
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
      const baseHex = stateHex(t.fall_state, t.id);
      if (t.voxels_ijk_b64 && t.voxel_count > 0) {
        const ijk = decodeInt16Triples(t.voxels_ijk_b64);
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

          // Subtle vertical luminance shading so head/torso/legs read crisply in 3D
          col.setHex(baseHex);
          const shade = 0.78 + 0.28 * Math.max(0, Math.min(1, wz / 1.75));
          col.multiplyScalar(shade);
          humanMesh.setColorAt(voxCursor, col);
          voxCursor++;
        }
      }
    }
    humanMesh.count = voxCursor;
    state.renderedHumanVoxels = voxCursor;
    humanMesh.instanceMatrix.needsUpdate = true;
    if (humanMesh.instanceColor) {
      humanMesh.instanceColor.needsUpdate = true;
    }

    // Update per-person 3D bounding box, ground projection ring, motion trail, and HUD label
    const used = Math.min(tracks.length, MAX_TRACK_OVERLAYS);
    for (let i = 0; i < MAX_TRACK_OVERLAYS; i++) {
      const ov = threeCtx.overlays[i];
      if (i >= used) {
        ov.group.visible = false;
        ov.labelEl.style.display = "none";
        continue;
      }
      const t = tracks[i];
      const hex = stateHex(t.fall_state, t.id);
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
      ov.bboxMat.color.setHex(hex);

      ov.ring.position.set(cx, 0.015, cz);
      const ringScale = Math.max(0.75, Math.min(2.2, (t.horiz_m || 0.55) * 1.4));
      ov.ring.scale.set(ringScale, 1, ringScale);
      ov.ringMat.color.setHex(hex);

      // 3D motion trail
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

      // Reserved optional NPU skeleton_3d hook
      if (Array.isArray(t.skeleton_3d) && t.skeleton_3d.length >= 2) {
        const segs = Math.min(t.skeleton_3d.length, 64);
        for (let k = 0; k < segs; k++) {
          const pt = t.skeleton_3d[k];
          ov.skelArr[k * 3 + 0] = pt[0] || 0;
          ov.skelArr[k * 3 + 1] = pt[2] || 0;
          ov.skelArr[k * 3 + 2] = -(pt[1] || 0);
        }
        ov.skelGeom.attributes.position.needsUpdate = true;
        ov.skelGeom.setDrawRange(0, segs);
        ov.skel.visible = true;
      } else {
        ov.skel.visible = false;
      }

      ov.anchor.set(cx, bmax[2] + 0.16, cz);
      const spd = Number.isFinite(t.horiz_speed_mps) ? t.horiz_speed_mps.toFixed(2) : "0.00";
      const semTag = t.semantic_label ? ` · ${t.semantic_label}` : "";
      ov.labelEl.textContent = `#${t.id} · H=${(t.height_m || 0).toFixed(2)}m · ${spd}m/s · ${t.fall_state}${semTag}`;
      ov.labelEl.className = "hud-label " + (t.fall_state || "UNKNOWN");
      ov.group.visible = true;
    }
  }

  function computeCameraPreset(preset) {
    const b = state.envMap.bounds || { min: [0, -3, 0], max: [6, 3, 2.5] };
    const midX = 0.5 * ((b.min[0] || 0) + (b.max[0] || 6));
    const midY = 0.5 * ((b.min[1] || -2) + (b.max[1] || 2));
    const span = Math.max(3.5, (b.max[0] || 6) - (b.min[0] || 0), (b.max[1] || 2) - (b.min[1] || -2));
    const tx = Number.isFinite(midX) && midX > 0.5 ? midX : 3.0;
    const tz = Number.isFinite(midY) ? -midY : 0.0;

    if (preset === "overview") {
      return {
        pos: new THREE.Vector3(tx - span * 0.95, span * 0.85, tz + span * 0.92),
        target: new THREE.Vector3(tx, 0.75, tz),
      };
    }
    if (preset === "front") {
      return {
        pos: new THREE.Vector3(-0.35, 1.55, tz),
        target: new THREE.Vector3(Math.max(2.8, tx), 0.95, tz),
      };
    }
    if (preset === "top") {
      return {
        pos: new THREE.Vector3(tx, Math.max(6.8, span * 1.45), tz + 0.02),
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
    // Default: iso (斜俯视)
    return {
      pos: new THREE.Vector3(-1.4, 3.25, 3.45),
      target: new THREE.Vector3(tx, 0.82, tz),
    };
  }

  function setCameraPreset(preset) {
    state.cameraPreset = preset;
    document.querySelectorAll("#cameraPresetGroup button").forEach((btn) => {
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

  function animateThree(nowMs) {
    requestAnimationFrame(animateThree);
    if (!state.webglOk || !threeCtx.renderer) return;

    // Follow-target mode continuously tracks selected human gently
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

    threeCtx.controls.update();
    threeCtx.renderer.render(threeCtx.scene, threeCtx.camera);

    // Project 3D floating HUD labels to screen pixels
    const w = vpWrap.clientWidth;
    const h = vpWrap.clientHeight;
    const proj = threeCtx.tmpProj;
    for (let i = 0; i < threeCtx.overlays.length; i++) {
      const ov = threeCtx.overlays[i];
      if (!ov.group.visible) {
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
      ov.labelEl.style.display = "block";
      ov.labelEl.style.left = sx.toFixed(1) + "px";
      ov.labelEl.style.top = sy.toFixed(1) + "px";
    }
  }

  // ==================== Static Env Map Sync ====================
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
          const ijk = decodeInt16Triples(data.ijk_b64 || "");
          const classes = decodeBase64ToBytes(data.classes_b64 || "");
          rebuildStaticEnvMeshes(ijk, classes, state.envMap.voxelSize);
        }
        updateEnvHud();
      })
      .catch(() => {})
      .finally(() => {
        state.envFetching = false;
      });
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
    freezeBtn.textContent = isFrozen ? "解冻环境" : "冻结环境";
    freezeBtn.classList.toggle("active", isFrozen);

    const pl = state.plane || {};
    const rmsMm = pl.quality && Number.isFinite(pl.quality.rms_m)
      ? `RMS ${(pl.quality.rms_m * 1000).toFixed(1)}mm`
      : "精修中";
    const stageStr = pl.stage === "refined_plane"
      ? `refined_plane (${rmsMm})`
      : (pl.stage || "gravity_only");
    const statusStr = isFrozen
      ? "已冻结"
      : (es.converged ? "已收敛" : "建模中");
    $("envProgressMeta").textContent =
      `环境建模: ${statusStr} · ${es.frames_ingested || 0}帧 · ${counts.total || 0}体素 · ${stageStr} · v${es.map_version || 0}`;

    const offsetTxt = pl.offset_available && Number.isFinite(pl.offset_m)
      ? `高度 ${pl.offset_m.toFixed(2)}m`
      : "等待零点";
    const imuTxt = pl.imu_samples > 0 ? `IMU ${pl.imu_samples}帧` : "标称倾角";
    $("planeSummaryNote").textContent =
      `地面配平: ${stageStr} · ${offsetTxt} · ${imuTxt} · confirmed 关闭 · 语义真值 UNKNOWN`;
  }

  // ==================== 2D Analytical Charts & Sidebar ====================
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
    $("mProfile").textContent = dev.profile || "-";
    const modeMap = {
      foxglove: "Foxglove C++17",
      serial: "ESP32-S3 串口",
      session: "离线会话回放",
      demo: "离线 3D 演示",
      replay: "JSONL 回放",
    };
    $("modeBadge").textContent = modeMap[dev.input_mode || state.inputMode] || "3D 实景空间";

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

    if (f) {
      $("mSeq").textContent = f.seq != null ? f.seq : "-";
      $("mFps").textContent = f.fps != null ? `${f.fps.toFixed(2)} Hz` : "-";
      $("mLat").textContent = f.latency_ms != null ? `${f.latency_ms.toFixed(1)} ms` : "-";
      $("mMat").textContent = f.materialize_ms != null ? `${f.materialize_ms.toFixed(1)} ms` : "-";
      $("mTrk").textContent = f.tracker_ms != null ? `${f.tracker_ms.toFixed(1)} ms` : "-";
      $("mLocked").textContent = f.locked != null ? f.locked : 0;
      $("mCand").textContent = `${f.candidates || 0}/${f.tentative || 0}`;
      $("mHumanVox").textContent = String(f.human_voxels_total || state.renderedHumanVoxels || 0);
      $("gridMeta").textContent = `有效格/种子: ${f.valid_cells || 0} / ${f.fg_seeds || 0}`;
    }

    if (dev.internal_free != null && dev.psram_free != null) {
      $("mMem").textContent = `${(dev.internal_free / 1024).toFixed(0)}K/${(dev.psram_free / 1048576).toFixed(1)}M`;
    } else if (dev.workspace_bytes != null) {
      $("mMem").textContent = `${(dev.workspace_bytes / 1024).toFixed(0)}KB WS`;
    }

    const tracks = (f && f.tracks) ? f.tracks : [];
    const suspected = tracks.filter((t) => t.fall_state === "FALL_SUSPECTED");
    const falling = tracks.filter((t) => t.fall_state === "FALLING");
    const bar = $("alertBar");
    const title = $("alertTitle");
    const detail = $("alertDetail");
    const pitch = dev.mount_pitch_deg != null ? dev.mount_pitch_deg.toFixed(1) : "26.0";

    if (state.inputStatus !== "streaming" || !f || f.state !== "active") {
      bar.className = "alert-bar normal";
      title.textContent = "暂无实时识别结果";
      detail.textContent = "等待有效扫描帧";
    } else if (suspected.length > 0) {
      const t = suspected[0];
      bar.className = "alert-bar suspected";
      title.textContent = `⚠ 疑似跌倒告警 (FALL_SUSPECTED) · ID #${t.id} (共 ${tracks.length} 人在场)`;
      detail.textContent = `原因: ${t.fall_reason} · 高度 ${t.height_m.toFixed(2)}m · 落差 ${t.drop_m.toFixed(2)}m · 低位 ${t.low_sec.toFixed(1)}s`;
    } else if (falling.length > 0) {
      const t = falling[0];
      bar.className = "alert-bar falling";
      title.textContent = `下降 / 低位监测中 (FALLING) · ID #${t.id} (共 ${tracks.length} 人在场)`;
      detail.textContent = `高度 ${t.height_m.toFixed(2)}m · 落差 ${t.drop_m.toFixed(2)}m · 垂向速度 ${t.vel_mps.toFixed(2)} m/s`;
    } else {
      bar.className = "alert-bar normal";
      title.textContent = tracks.length > 0
        ? `监测正常 · 已并发锁定 ${tracks.length} 名人体目标`
        : "状态正常 · 当前视野无锁定人体";
      const transport = dev.transport || `W5500 ${dev.spi_mhz || 80} MHz`;
      detail.textContent = `无空场直出 · 标称倾角 ${pitch}° · ${transport}`;
    }
  }

  function updatePersonCards() {
    const tracks = (state.latest && state.latest.tracks) ? state.latest.tracks : [];
    $("tableMeta").textContent = `${tracks.length} 名锁定人体 · 距上次续期实时更新`;
    const list = $("personList");
    if (tracks.length === 0) {
      const text = state.inputStatus === "streaming" && state.latest && state.latest.state === "active"
        ? "当前视野无锁定人体目标（静态房间环境持续渲染中）"
        : "暂无实时识别结果";
      list.innerHTML = `<div class="empty">${text}</div>`;
      return;
    }

    if (state.selectedTrackId != null && !tracks.some((t) => String(t.id) === String(state.selectedTrackId))) {
      state.selectedTrackId = String(tracks[0].id);
    }

    list.innerHTML = tracks.map((t) => {
      const wc = trackWorldCenter(t);
      const hexStr = "#" + stateHex(t.fall_state, t.id).toString(16).padStart(6, "0");
      const sel = String(t.id) === String(state.selectedTrackId) ? " selected" : "";
      const spd = Number.isFinite(t.horiz_speed_mps) ? t.horiz_speed_mps.toFixed(2) : "0.00";
      const still = Number.isFinite(t.still_sec) ? t.still_sec.toFixed(1) : "—";
      const sem = t.semantic_label || "纯几何 (UNKNOWN)";
      return `<div class="person-card ${t.fall_state || ""}${sel}" data-tid="${t.id}">
        <div class="pc-top">
          <span class="pc-id"><i class="pc-dot" style="background:${hexStr}"></i>人体 #${t.id}</span>
          <span><span class="pill ${t.fall_state}">${t.fall_state}</span> <span style="color:var(--muted);font-size:10.5px">${t.fall_reason}</span></span>
        </div>
        <div class="pc-grid">
          <span>身高 <strong>${(t.height_m || 0).toFixed(2)} m</strong></span>
          <span>步速 <strong>${spd} m/s</strong></span>
          <span>低位时长 <strong>${(t.low_sec || 0).toFixed(2)} s</strong></span>
          <span>距离 <strong>${(t.range_m || 0).toFixed(2)} m</strong></span>
          <span>落差 <strong>${(t.drop_m || 0).toFixed(2)} m</strong></span>
          <span>距上次续期 <strong>${still} s</strong></span>
          <span>体素数 <strong>${t.voxel_count || 0}</strong></span>
          <span>原始点 <strong>${t.points || 0}</strong></span>
          <span>高宽比 <strong>${(t.aspect || 0).toFixed(2)}</strong></span>
        </div>
        <div class="pc-foot">
          <span>世界坐标 (${wc[0].toFixed(2)}, ${wc[1].toFixed(2)}, ${wc[2].toFixed(2)}) m</span>
          <span>语义: ${sem}</span>
        </div>
      </div>`;
    }).join("");

    list.querySelectorAll(".person-card").forEach((card) => {
      card.addEventListener("click", () => {
        state.selectedTrackId = card.dataset.tid;
        updatePersonCards();
        drawWaveforms();
      });
    });
  }

  function updateEvents() {
    const list = $("eventsList");
    $("evCount").textContent = `${state.events.length} 条`;
    if (state.events.length === 0) {
      list.innerHTML = '<div class="empty">暂无事件</div>';
      return;
    }
    list.innerHTML = state.events.slice(0, 30).map((ev) => {
      const cls = ev.kind === "fall"
        ? "ev-fall"
        : (ev.kind === "warn" ? "ev-warn" : (ev.kind === "lock" ? "ev-lock" : "ev-info"));
      return `<div class="ev-row"><span class="ev-time">${formatTime(ev.wall_ms)}</span><span class="${cls}">${ev.text}</span></div>`;
    }).join("");
  }

  function drawScanGrid() {
    const { ctx, w, h } = resizeCanvas2D(gridCanvas);
    ctx.clearRect(0, 0, w, h);

    const pad = 10;
    const gw = w - pad * 2;
    const gh = h - pad * 2;
    ctx.strokeStyle = "rgba(88,166,255,0.18)";
    ctx.strokeRect(pad, pad, gw, gh);

    for (let i = 1; i < 4; i++) {
      ctx.beginPath();
      ctx.moveTo(pad + (gw * i) / 4, pad);
      ctx.lineTo(pad + (gw * i) / 4, pad + gh);
      ctx.moveTo(pad, pad + (gh * i) / 4);
      ctx.lineTo(pad + gw, pad + (gh * i) / 4);
      ctx.stroke();
    }

    const tracks = (state.latest && state.latest.tracks) ? state.latest.tracks : [];
    for (const t of tracks) {
      const [c0, r0, c1, r1] = t.box || [0, 0, 0, 0];
      const x = pad + (c0 / 256) * gw;
      const y = pad + (r0 / 192) * gh;
      const bw = Math.max(4, ((c1 - c0 + 1) / 256) * gw);
      const bh = Math.max(4, ((r1 - r0 + 1) / 192) * gh);
      const col = stateCss(t.fall_state);
      ctx.fillStyle = col + "28";
      ctx.fillRect(x, y, bw, bh);
      ctx.strokeStyle = col;
      ctx.lineWidth = 1.8;
      ctx.strokeRect(x, y, bw, bh);
      ctx.fillStyle = "#e6eef9";
      ctx.font = "bold 11px sans-serif";
      ctx.fillText(`#${t.id} H=${(t.height_m || 0).toFixed(2)}m`, x + 2, Math.max(pad + 11, y - 3));
    }
  }

  function drawWaveforms() {
    const { ctx, w, h } = resizeCanvas2D(waveCanvas);
    ctx.clearRect(0, 0, w, h);

    const tracks = (state.latest && state.latest.tracks) ? state.latest.tracks : [];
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
    $("waveTarget").textContent = primaryId
      ? `目标 #${primaryId} (${samples.length} 帧)`
      : "当前无锁定目标";

    const midY = h * 0.5;
    ctx.strokeStyle = "rgba(88,166,255,0.2)";
    ctx.beginPath();
    ctx.moveTo(0, midY);
    ctx.lineTo(w, midY);
    ctx.stroke();

    ctx.fillStyle = "#8a9cb6";
    ctx.font = "10.5px sans-serif";
    ctx.fillText("高度 H (绿, 0-2.2m) / 落差 drop (黄)", 8, 13);
    ctx.fillText("垂向速度 v (青, ±4m/s) / 加速度 a (红, ±12m/s²)", 8, midY + 13);

    const padX = 10;
    const topH = midY - 20;
    const threshY = midY - 5 - (0.55 / 2.2) * topH;
    ctx.save();
    ctx.setLineDash([4, 4]);
    ctx.strokeStyle = "rgba(255,84,112,0.45)";
    ctx.beginPath();
    ctx.moveTo(padX, threshY);
    ctx.lineTo(w - padX, threshY);
    ctx.stroke();
    ctx.restore();

    if (samples.length < 2) return;
    const n = samples.length;
    const xOf = (i) => padX + (i / Math.max(1, n - 1)) * (w - padX * 2);
    const plotLine = (color, getter, yMin, yMax, yTop, yBot) => {
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      samples.forEach((s, i) => {
        const val = Math.max(yMin, Math.min(yMax, getter(s)));
        const frac = (val - yMin) / (yMax - yMin);
        const y = yBot - frac * (yBot - yTop);
        if (i === 0) ctx.moveTo(xOf(i), y);
        else ctx.lineTo(xOf(i), y);
      });
      ctx.stroke();
    };
    plotLine("#2ee59d", (s) => s.h, 0, 2.2, 18, midY - 5);
    plotLine("#ffb84d", (s) => s.drop, 0, 2.2, 18, midY - 5);
    plotLine("#38d9f5", (s) => s.v, -4.0, 4.0, midY + 18, h - 6);
    plotLine("#ff5470", (s) => s.a, -12.0, 12.0, midY + 18, h - 6);
  }

  function publishDebugState() {
    const tracks = (state.latest && state.latest.tracks) ? state.latest.tracks : [];
    window.__HUMAN_S3_DEBUG__ = {
      webglOk: state.webglOk,
      inputStatus: state.inputStatus,
      inputMode: state.inputMode,
      seq: state.latest ? state.latest.seq : null,
      locked: tracks.length,
      renderedHumanVoxels: state.renderedHumanVoxels,
      envMapVersion: state.envMap.version,
      envCounts: state.envMap.counts,
      envFrozen: state.envMap.frozen,
      planeStage: state.plane ? state.plane.stage : null,
      cameraPreset: state.cameraPreset,
      tracks: tracks.map((t) => ({
        id: t.id,
        fall_state: t.fall_state,
        height_m: t.height_m,
        voxel_count: t.voxel_count || 0,
      })),
    };
  }

  function renderAll() {
    updateHeaderAndAlert();
    updateEnvHud();
    updatePersonCards();
    updateEvents();
    updateHuman3DScene();
    drawScanGrid();
    drawWaveforms();
    publishDebugState();
  }

  function applyFrame(frame) {
    if (frame.history_epoch !== state.historyEpoch) {
      state.trails = {};
      state.kinematics = {};
      state.historyEpoch = frame.history_epoch;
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
    if (frame.env_map) {
      state.envStatus = frame.env_map;
      if (frame.env_map.map_version !== state.envMap.version) {
        maybeFetchEnvMap(false);
      }
    }
    if (frame.events_head) state.events = frame.events_head;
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
        });
        if (state.kinematics[tid].length > 120) state.kinematics[tid].shift();
      }
    }
    renderAll();
  }

  // ==================== Event Bindings & SSE ====================
  function bindControls() {
    document.querySelectorAll("#cameraPresetGroup button").forEach((btn) => {
      btn.addEventListener("click", () => setCameraPreset(btn.dataset.preset));
    });

    $("chkEnvVisible").addEventListener("change", (ev) => {
      state.envVisible = Boolean(ev.target.checked);
      applyEnvMaterialSettings();
    });

    $("rngEnvOpacity").addEventListener("input", (ev) => {
      state.envOpacity = Math.max(0.1, Math.min(1.0, Number(ev.target.value) / 100.0));
      applyEnvMaterialSettings();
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
          if (d.ok) {
            showToast(`已保存 ${d.counts.total} 个静态体素 (${(d.bytes / 1024).toFixed(1)} KB)`);
          } else {
            showToast("保存失败: " + (d.error || "unknown"));
          }
        })
        .catch(() => showToast("保存请求失败"));
    });

    $("btnClear").addEventListener("click", () => {
      fetch("/api/clear", { method: "POST" }).catch(() => {});
    });

    window.addEventListener("resize", () => {
      if (state.webglOk && threeCtx.renderer && vpWrap) {
        const rect = vpWrap.getBoundingClientRect();
        const w = Math.max(320, rect.width);
        const h = Math.max(240, rect.height);
        threeCtx.camera.aspect = w / h;
        threeCtx.camera.updateProjectionMatrix();
        threeCtx.renderer.setSize(w, h, false);
      }
      drawScanGrid();
      drawWaveforms();
    });
  }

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
      state.trails = snap.trails || {};
      state.kinematics = snap.kinematics || {};
      state.historyEpoch = snap.history_epoch;
      state.events = snap.events || [];
      maybeFetchEnvMap(true);
      renderAll();
    });
    es.addEventListener("status", (ev) => {
      const msg = JSON.parse(ev.data);
      state.inputStatus = msg.status || "waiting";
      if (msg.device) state.device = msg.device;
      renderAll();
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
  connectSSE();
  renderAll();
  requestAnimationFrame(animateThree);
})();
