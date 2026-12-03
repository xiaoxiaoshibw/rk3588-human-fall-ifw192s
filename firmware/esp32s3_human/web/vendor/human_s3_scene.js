/* Modular Three.js r128 3D Spatial Scene Controller for RK3588 :8896 WebUI.
 * Handles static environment voxel meshes, multi-person real measured voxels,
 * SKEL15 3D volumetric skeletons, raycast click-to-select on humans, camera presets,
 * mini axis orientation gizmo, and priority-based anti-overlap 3D HUD labels.
 * Zero external CDN dependencies.
 */
(function (root) {
  "use strict";

  const MAX_TRACK_OVERLAYS = 12;
  const MAX_HUMAN_VOXELS = 4096;
  const MAX_SKEL_BONES = MAX_TRACK_OVERLAYS * 14;
  const MAX_SKEL_JOINTS = MAX_TRACK_OVERLAYS * 15;
  const MAX_MACRO_ANCHORS = MAX_TRACK_OVERLAYS * 3;
  const MAX_MACRO_SPINES = MAX_TRACK_OVERLAYS * 2;
  const MAX_TRAIL_PTS = 120;

  function sensorToWorldFallback(xyz, pitchDeg) {
    const p = ((Number(pitchDeg) || 26.0) * Math.PI) / 180.0;
    const cp = Math.cos(p);
    const sp = Math.sin(p);
    const sx = xyz[0] || 0;
    const sy = xyz[1] || 0;
    const sz = xyz[2] || 0;
    return [cp * sx + sp * sz, sy, -sp * sx + cp * sz + 1.3];
  }

  function trackWorldCenter(t, pitchDeg) {
    if (Array.isArray(t.world_xyz_m) && t.world_xyz_m.length === 3) {
      return t.world_xyz_m;
    }
    return sensorToWorldFallback(t.xyz_m || [0, 0, 0], pitchDeg);
  }

  function createSceneController(opts) {
    const Lib = opts.lib;
    const state = opts.state;
    const vpCanvas = opts.vpCanvas;
    const vpLabels = opts.vpLabels;
    const vpWrap = opts.vpWrap;
    const gizmoCanvas = opts.gizmoCanvas;
    const statusEl = opts.statusEl;
    const onSelectTrack = opts.onSelectTrack;
    const onOrbitCancel = opts.onOrbitCancel;

    const ctx = {
      renderer: null,
      scene: null,
      camera: null,
      controls: null,
      raycaster: null,
      ndc: null,
      sensorGroup: null,
      rangeRingsGroup: null,
      envGroup: null,
      floorMesh: null,
      wallMesh: null,
      furnMesh: null,
      humanMesh: null,
      skelBoneMesh: null,
      skelJointMesh: null,
      macroSpineMesh: null,
      macroAnchorMesh: null,
      macroTipMesh: null,
      overlays: [],
      pickTargets: [],
      dummyObj: null,
      tmpColor: null,
      tmpProj: null,
      tmpQuat: null,
      tmpMat4: null,
      tmpVecA: null,
      tmpVecB: null,
      tmpVecC: null,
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

    function init() {
      if (typeof THREE === "undefined" || !vpCanvas) {
        if (statusEl) statusEl.textContent = "Three.js 未加载";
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

        scene.add(new THREE.HemisphereLight(0xc2daff, 0x1a273a, 0.96));
        const dir1 = new THREE.DirectionalLight(0xffffff, 0.88);
        dir1.position.set(5, 9, 6);
        scene.add(dir1);
        const dir2 = new THREE.DirectionalLight(0x58a6ff, 0.38);
        dir2.position.set(-4, 4, -5);
        scene.add(dir2);

        const grid = new THREE.GridHelper(14, 28, 0x264162, 0x121e31);
        grid.position.set(3.5, 0.0, 0.0);
        scene.add(grid);

        const rangeRingsGroup = buildRangeRingsGroup();
        scene.add(rangeRingsGroup);

        const axes = new THREE.AxesHelper(0.50);
        axes.position.set(0, 0.012, 0);
        scene.add(axes);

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
        sensorGroup.add(new THREE.LineSegments(
          fovGeom,
          new THREE.LineBasicMaterial({ color: 0x38d9f5, transparent: true, opacity: 0.22 })
        ));
        sensorGroup.position.set(0, 1.32, 0);
        scene.add(sensorGroup);

        const envGroup = new THREE.Group();
        scene.add(envGroup);

        // CRITICAL (Three.js r128): call setColorAt before setting count = 0
        const humanMesh = new THREE.InstancedMesh(
          new THREE.BoxGeometry(1, 1, 1),
          new THREE.MeshPhongMaterial({ color: 0xffffff, emissive: 0x16222d, shininess: 52 }),
          MAX_HUMAN_VOXELS
        );
        humanMesh.setColorAt(0, new THREE.Color(0x2ee59d));
        humanMesh.instanceColor.needsUpdate = true;
        humanMesh.count = 0;
        humanMesh.frustumCulled = false;
        scene.add(humanMesh);

        const skelBoneMesh = new THREE.InstancedMesh(
          new THREE.CylinderGeometry(0.017, 0.017, 1.0, 8),
          new THREE.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.93, depthTest: false, depthWrite: false }),
          MAX_SKEL_BONES
        );
        skelBoneMesh.setColorAt(0, new THREE.Color(0xffd166));
        skelBoneMesh.instanceColor.needsUpdate = true;
        skelBoneMesh.count = 0;
        skelBoneMesh.frustumCulled = false;
        skelBoneMesh.renderOrder = 21;
        scene.add(skelBoneMesh);

        const skelJointMesh = new THREE.InstancedMesh(
          new THREE.SphereGeometry(1.0, 10, 8),
          new THREE.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.97, depthTest: false, depthWrite: false }),
          MAX_SKEL_JOINTS
        );
        skelJointMesh.setColorAt(0, new THREE.Color(0xf8fbff));
        skelJointMesh.instanceColor.needsUpdate = true;
        skelJointMesh.count = 0;
        skelJointMesh.frustumCulled = false;
        skelJointMesh.renderOrder = 22;
        scene.add(skelJointMesh);

        // Pure-physics Macro-Body instanced meshes (3 anchors + 2 spine segments + axis tip cone)
        const macroSpineMesh = new THREE.InstancedMesh(
          new THREE.CylinderGeometry(0.024, 0.024, 1.0, 10),
          new THREE.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.94, depthTest: false, depthWrite: false }),
          MAX_MACRO_SPINES
        );
        macroSpineMesh.setColorAt(0, new THREE.Color(0x2ee59d));
        macroSpineMesh.instanceColor.needsUpdate = true;
        macroSpineMesh.count = 0;
        macroSpineMesh.frustumCulled = false;
        macroSpineMesh.renderOrder = 23;
        scene.add(macroSpineMesh);

        const macroAnchorMesh = new THREE.InstancedMesh(
          new THREE.SphereGeometry(1.0, 14, 10),
          new THREE.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.98, depthTest: false, depthWrite: false }),
          MAX_MACRO_ANCHORS
        );
        macroAnchorMesh.setColorAt(0, new THREE.Color(0x38d9f5));
        macroAnchorMesh.instanceColor.needsUpdate = true;
        macroAnchorMesh.count = 0;
        macroAnchorMesh.frustumCulled = false;
        macroAnchorMesh.renderOrder = 24;
        scene.add(macroAnchorMesh);

        const macroTipMesh = new THREE.InstancedMesh(
          new THREE.ConeGeometry(0.055, 0.14, 10),
          new THREE.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.96, depthTest: false, depthWrite: false }),
          MAX_TRACK_OVERLAYS
        );
        macroTipMesh.setColorAt(0, new THREE.Color(0xc084fc));
        macroTipMesh.instanceColor.needsUpdate = true;
        macroTipMesh.count = 0;
        macroTipMesh.frustumCulled = false;
        macroTipMesh.renderOrder = 25;
        scene.add(macroTipMesh);

        const ellipsoidGeom = new THREE.SphereGeometry(1.0, 16, 12);

        const boxUnitGeom = new THREE.BoxGeometry(1, 1, 1);
        const boxEdgesGeom = new THREE.EdgesGeometry(boxUnitGeom);
        const pickMat = new THREE.MeshBasicMaterial({ visible: false });
        const ringGeom = new THREE.RingGeometry(0.28, 0.36, 36);
        ringGeom.rotateX(-Math.PI / 2);
        const pulseGeom = new THREE.RingGeometry(0.38, 0.48, 36);
        pulseGeom.rotateX(-Math.PI / 2);

        const overlays = [];
        const pickTargets = [];
        for (let i = 0; i < MAX_TRACK_OVERLAYS; i++) {
          const grp = new THREE.Group();
          grp.visible = false;

          const bboxMat = new THREE.LineBasicMaterial({ color: 0x2ee59d });
          const bbox = new THREE.LineSegments(boxEdgesGeom, bboxMat);
          grp.add(bbox);

          // Invisible raycast proxy box matching bbox for crisp 3D click-to-select
          const pickBox = new THREE.Mesh(boxUnitGeom, pickMat);
          pickBox.userData = { tid: null };
          grp.add(pickBox);
          pickTargets.push(pickBox);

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
          const trailMat = new THREE.LineBasicMaterial({ color: 0x38d9f5, transparent: true, opacity: 0.78 });
          const trail = new THREE.Line(trailGeom, trailMat);
          trail.frustumCulled = false;
          grp.add(trail);

          const skelGeom = new THREE.BufferGeometry();
          const skelArr = new Float32Array(64 * 3);
          const skelColArr = new Float32Array(64 * 3);
          skelGeom.setAttribute("position", new THREE.BufferAttribute(skelArr, 3));
          skelGeom.setAttribute("color", new THREE.BufferAttribute(skelColArr, 3));
          skelGeom.setDrawRange(0, 0);
          const skel = new THREE.LineSegments(
            skelGeom,
            new THREE.LineBasicMaterial({
              vertexColors: true,
              transparent: true,
              opacity: 0.95,
              depthTest: false,
              depthWrite: false,
            })
          );
          skel.visible = false;
          skel.frustumCulled = false;
          skel.renderOrder = 20;
          grp.add(skel);

          // Oriented 3D PCA Body Ellipsoid wireframe (truthful physical envelope)
          const ellipMat = new THREE.MeshBasicMaterial({
            color: 0x38d9f5,
            wireframe: true,
            transparent: true,
            opacity: 0.34,
            depthWrite: false,
          });
          const ellipsoid = new THREE.Mesh(ellipsoidGeom, ellipMat);
          ellipsoid.visible = false;
          ellipsoid.frustumCulled = false;
          ellipsoid.renderOrder = 18;
          grp.add(ellipsoid);

          scene.add(grp);

          const labelEl = document.createElement("button");
          labelEl.type = "button";
          labelEl.className = "hud-label";
          labelEl.style.display = "none";
          labelEl.addEventListener("click", (ev) => {
            ev.stopPropagation();
            const tid = labelEl.dataset.tid;
            if (tid && onSelectTrack) onSelectTrack(tid, true);
          });
          vpLabels.appendChild(labelEl);

          overlays.push({
            group: grp,
            bbox,
            bboxMat,
            pickBox,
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
            ellipsoid,
            ellipMat,
            hasMacroBody: false,
            labelEl,
            anchor: new THREE.Vector3(),
            isSuspected: false,
            baseRingScale: 1.0,
          });
        }

        ctx.renderer = renderer;
        ctx.scene = scene;
        ctx.camera = camera;
        ctx.controls = controls;
        ctx.raycaster = new THREE.Raycaster();
        ctx.ndc = new THREE.Vector2();
        ctx.sensorGroup = sensorGroup;
        ctx.rangeRingsGroup = rangeRingsGroup;
        ctx.envGroup = envGroup;
        ctx.humanMesh = humanMesh;
        ctx.skelBoneMesh = skelBoneMesh;
        ctx.skelJointMesh = skelJointMesh;
        ctx.macroSpineMesh = macroSpineMesh;
        ctx.macroAnchorMesh = macroAnchorMesh;
        ctx.macroTipMesh = macroTipMesh;
        ctx.overlays = overlays;
        ctx.pickTargets = pickTargets;
        ctx.dummyObj = new THREE.Object3D();
        ctx.tmpColor = new THREE.Color();
        ctx.tmpProj = new THREE.Vector3();
        ctx.tmpQuat = new THREE.Quaternion();
        ctx.tmpMat4 = new THREE.Matrix4();
        ctx.tmpVecA = new THREE.Vector3();
        ctx.tmpVecB = new THREE.Vector3();
        ctx.tmpVecC = new THREE.Vector3();
        ctx.tmpDir = new THREE.Vector3();
        ctx.tmpMid = new THREE.Vector3();
        ctx.upAxis = new THREE.Vector3(0, 1, 0);
        state.webglOk = true;

        // 3D raycast click-to-select on humans (distinguish click vs OrbitControls drag)
        let downPt = null;
        vpCanvas.addEventListener("pointerdown", (ev) => {
          if (ev.button === 0) downPt = { x: ev.clientX, y: ev.clientY };
        });
        vpCanvas.addEventListener("pointerup", (ev) => {
          if (!downPt || ev.button !== 0 || !ctx.raycaster) return;
          const dx = ev.clientX - downPt.x;
          const dy = ev.clientY - downPt.y;
          downPt = null;
          if (dx * dx + dy * dy > 25) return; // dragged to orbit
          const r = vpCanvas.getBoundingClientRect();
          ctx.ndc.x = ((ev.clientX - r.left) / Math.max(1, r.width)) * 2 - 1;
          ctx.ndc.y = -((ev.clientY - r.top) / Math.max(1, r.height)) * 2 + 1;
          ctx.raycaster.setFromCamera(ctx.ndc, ctx.camera);
          const activeProxies = [];
          for (let i = 0; i < ctx.overlays.length; i++) {
            if (ctx.overlays[i].group.visible && ctx.overlays[i].pickBox.userData.tid) {
              activeProxies.push(ctx.overlays[i].pickBox);
            }
          }
          if (activeProxies.length === 0) return;
          const hits = ctx.raycaster.intersectObjects(activeProxies, false);
          if (hits.length > 0 && hits[0].object.userData.tid && onSelectTrack) {
            onSelectTrack(hits[0].object.userData.tid, true);
          }
        });

        controls.addEventListener("start", () => {
          ctx.tween = null;
          if (state.autoOrbit) {
            state.autoOrbit = false;
            controls.autoRotate = false;
            if (onOrbitCancel) onOrbitCancel();
          }
        });
      } catch (err) {
        state.webglOk = false;
        if (statusEl) statusEl.textContent = "WebGL 不可用: " + (err && err.message ? err.message : String(err));
      }
    }

    function applyLayerAndMaterialSettings() {
      if (!state.webglOk) return;
      const L = state.layers;
      const op = state.envOpacity;
      if (ctx.floorMesh) {
        ctx.floorMesh.visible = L.floor;
        ctx.floorMesh.material.opacity = 0.50 * op;
        ctx.floorMesh.material.depthWrite = 0.50 * op >= 0.40;
      }
      if (ctx.wallMesh) {
        ctx.wallMesh.visible = L.wall;
        ctx.wallMesh.material.opacity = 0.36 * op;
        ctx.wallMesh.material.depthWrite = false;
      }
      if (ctx.furnMesh) {
        ctx.furnMesh.visible = L.furn;
        ctx.furnMesh.material.opacity = 0.72 * op;
        ctx.furnMesh.material.depthWrite = 0.72 * op >= 0.40;
      }
      if (ctx.humanMesh) {
        ctx.humanMesh.visible = L.human;
        const showMacro = Boolean(L.macroBody && state.renderedMacroBodies > 0);
        const showSkel = Boolean(L.skeleton && state.renderedSkeletons > 0);
        const xrayMode = showMacro || showSkel;
        const mat = ctx.humanMesh.material;
        if (Boolean(mat.transparent) !== xrayMode) {
          mat.transparent = xrayMode;
          mat.depthWrite = !xrayMode;
          mat.needsUpdate = true;
        }
        mat.opacity = xrayMode ? 0.54 : 1.0;
      }
      if (ctx.skelBoneMesh) ctx.skelBoneMesh.visible = Boolean(L.skeleton);
      if (ctx.skelJointMesh) ctx.skelJointMesh.visible = Boolean(L.skeleton);
      if (ctx.macroSpineMesh) ctx.macroSpineMesh.visible = Boolean(L.macroBody);
      if (ctx.macroAnchorMesh) ctx.macroAnchorMesh.visible = Boolean(L.macroBody);
      if (ctx.macroTipMesh) ctx.macroTipMesh.visible = Boolean(L.macroBody);
      if (ctx.sensorGroup) ctx.sensorGroup.visible = L.fov;
      if (ctx.rangeRingsGroup) ctx.rangeRingsGroup.visible = L.rangeRings;
      for (let i = 0; i < ctx.overlays.length; i++) {
        const ov = ctx.overlays[i];
        ov.bbox.visible = L.bbox;
        ov.trail.visible = L.trail;
        ov.ring.visible = L.ring;
        ov.skel.visible = Boolean(ov.hasSkeleton && L.skeleton);
        if (ov.ellipsoid) ov.ellipsoid.visible = Boolean(ov.hasMacroBody && L.macroBody);
      }
    }

    function rebuildStaticEnvMeshes(ijk, classes, voxelSize) {
      if (!state.webglOk || !ctx.envGroup) return;
      const envGroup = ctx.envGroup;
      for (const key of ["floorMesh", "wallMesh", "furnMesh"]) {
        if (ctx[key]) {
          envGroup.remove(ctx[key]);
          ctx[key].geometry.dispose();
          ctx[key].material.dispose();
          ctx[key] = null;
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

      const dummy = ctx.dummyObj;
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
        ctx.floorMesh = floorMesh;
      }
      if (wallMesh) {
        wallMesh.count = iW;
        wallMesh.instanceMatrix.needsUpdate = true;
        envGroup.add(wallMesh);
        ctx.wallMesh = wallMesh;
      }
      if (furnMesh) {
        furnMesh.count = iU;
        furnMesh.instanceMatrix.needsUpdate = true;
        envGroup.add(furnMesh);
        ctx.furnMesh = furnMesh;
      }
      applyLayerAndMaterialSettings();
    }

    function updateHumans() {
      if (!state.webglOk || !ctx.humanMesh) return;

      if (ctx.sensorGroup && state.plane && Number.isFinite(state.plane.effective_offset_m)) {
        const sh = state.plane.offset_available ? state.plane.effective_offset_m : 1.32;
        ctx.sensorGroup.position.set(0, Math.max(0.2, sh), 0);
      }

      const tracks = (state.latest && state.latest.state === "active" && Array.isArray(state.latest.tracks))
        ? state.latest.tracks
        : [];
      const pitchDeg = state.device.mount_pitch_deg;

      const humanMesh = ctx.humanMesh;
      const dummy = ctx.dummyObj;
      const col = ctx.tmpColor;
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

            const baseHex = Lib.resolveVoxelColorHex(t, state.voxelColorMode, wz, state.semanticSourcePref);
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
      const skelBoneMesh = ctx.skelBoneMesh;
      const skelJointMesh = ctx.skelJointMesh;
      const macroSpineMesh = ctx.macroSpineMesh;
      const macroAnchorMesh = ctx.macroAnchorMesh;
      const macroTipMesh = ctx.macroTipMesh;
      const vecA = ctx.tmpVecA;
      const vecB = ctx.tmpVecB;
      const vecC = ctx.tmpVecC;
      const dirV = ctx.tmpDir;
      const midV = ctx.tmpMid;
      const upAxis = ctx.upAxis;
      const quat = ctx.tmpQuat;
      const mat4 = ctx.tmpMat4;
      let boneCursor = 0;
      let jointCursor = 0;
      let renderedSkels = 0;
      let macroSpineCursor = 0;
      let macroAnchorCursor = 0;
      let macroTipCursor = 0;
      let renderedMacro = 0;

      for (let i = 0; i < MAX_TRACK_OVERLAYS; i++) {
        const ov = ctx.overlays[i];
        if (i >= used) {
          ov.group.visible = false;
          ov.pickBox.userData.tid = null;
          ov.hasSkeleton = false;
          ov.skel.visible = false;
          ov.hasMacroBody = false;
          if (ov.ellipsoid) ov.ellipsoid.visible = false;
          ov.labelEl.style.display = "none";
          ov.isSuspected = false;
          continue;
        }
        const t = tracks[i];
        const isSelected = String(t.id) === String(state.selectedTrackId);
        const hex = Lib.resolveVoxelColorHex(
          t,
          state.voxelColorMode === "semantic" ? "semantic" : "state",
          t.height_m || 1.0,
          state.semanticSourcePref
        );
        const wc = trackWorldCenter(t, pitchDeg);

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

        ov.pickBox.position.set(cx, cy, cz);
        ov.pickBox.scale.set(Math.max(0.42, sx), Math.max(0.42, sy), Math.max(0.42, sz));
        ov.pickBox.userData.tid = String(t.id);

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
            : sensorToWorldFallback(item.xyz_m || [0, 0, 0], pitchDeg);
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
              col.setHex(j === 2 ? (vis >= 0.50 ? 0xfff3c4 : 0xffb84d) : (vis >= 0.55 ? 0xe8f9ff : 0xffb84d));
              skelJointMesh.setColorAt(jointCursor, col);
              jointCursor++;
            }
          }
        } else {
          ov.hasSkeleton = false;
          ov.skel.visible = false;
        }

        // Pure-physics Macro-Body (3 measured anchors + principal torso axis + 3D oriented ellipsoid)
        const mb = t.macro_body && typeof t.macro_body === "object" ? t.macro_body : null;
        if (mb && Array.isArray(mb.head_xyz) && Array.isArray(mb.torso_xyz) && Array.isArray(mb.base_xyz)) {
          const tiltHex = Lib.tiltColorHex(mb.tilt_deg);
          const hx = Number(mb.head_xyz[0]) || 0, hy = Number(mb.head_xyz[2]) || 0, hz = -(Number(mb.head_xyz[1]) || 0);
          const tx = Number(mb.torso_xyz[0]) || 0, ty = Number(mb.torso_xyz[2]) || 0, tz = -(Number(mb.torso_xyz[1]) || 0);
          const bx = Number(mb.base_xyz[0]) || 0, by = Number(mb.base_xyz[2]) || 0, bz = -(Number(mb.base_xyz[1]) || 0);

          // 2 thick spine segments: base -> torso -> head
          const segPairs = [[bx, by, bz, tx, ty, tz], [tx, ty, tz, hx, hy, hz]];
          col.setHex(tiltHex);
          for (let s = 0; s < 2 && macroSpineMesh && macroSpineCursor < MAX_MACRO_SPINES; s++) {
            const p = segPairs[s];
            vecA.set(p[0], p[1], p[2]);
            vecB.set(p[3], p[4], p[5]);
            dirV.subVectors(vecB, vecA);
            const len = dirV.length();
            if (len > 1e-3) {
              midV.addVectors(vecA, vecB).multiplyScalar(0.5);
              dirV.multiplyScalar(1.0 / len);
              if (dirV.y < -0.9999) {
                quat.setFromAxisAngle(new THREE.Vector3(1, 0, 0), Math.PI);
              } else {
                quat.setFromUnitVectors(upAxis, dirV);
              }
              dummy.position.copy(midV);
              dummy.quaternion.copy(quat);
              const rad = isSelected ? 1.25 : 1.0;
              dummy.scale.set(rad, len, rad);
              dummy.updateMatrix();
              macroSpineMesh.setMatrixAt(macroSpineCursor, dummy.matrix);
              macroSpineMesh.setColorAt(macroSpineCursor, col);
              macroSpineCursor++;
            }
          }

          // 3 measured anchor spheres (head=gold-cyan, torso=white, base=emerald/coral)
          if (macroAnchorMesh) {
            const anchors = [
              { x: hx, y: hy, z: hz, r: isSelected ? 0.072 : 0.062, c: 0xfff3c4 },
              { x: tx, y: ty, z: tz, r: isSelected ? 0.060 : 0.052, c: 0xffffff },
              { x: bx, y: by, z: bz, r: isSelected ? 0.052 : 0.046, c: (mb.floor_contact_ratio || 0) >= 0.40 ? 0xff758f : 0x38d9f5 },
            ];
            dummy.quaternion.identity();
            for (let a = 0; a < 3 && macroAnchorCursor < MAX_MACRO_ANCHORS; a++) {
              const an = anchors[a];
              dummy.position.set(an.x, an.y, an.z);
              dummy.scale.set(an.r, an.r, an.r);
              dummy.updateMatrix();
              macroAnchorMesh.setMatrixAt(macroAnchorCursor, dummy.matrix);
              col.setHex(an.c);
              macroAnchorMesh.setColorAt(macroAnchorCursor, col);
              macroAnchorCursor++;
            }
          }

          // Principal axis directional cone at head end
          if (macroTipMesh && macroTipCursor < MAX_TRACK_OVERLAYS && Array.isArray(mb.axis_vec) && mb.axis_vec.length === 3) {
            dirV.set(Number(mb.axis_vec[0]) || 0, Number(mb.axis_vec[2]) || 0, -(Number(mb.axis_vec[1]) || 0));
            if (dirV.lengthSq() > 1e-6) {
              dirV.normalize();
              if (dirV.y < -0.9999) {
                quat.setFromAxisAngle(new THREE.Vector3(1, 0, 0), Math.PI);
              } else {
                quat.setFromUnitVectors(upAxis, dirV);
              }
              dummy.position.set(hx + dirV.x * 0.11, hy + dirV.y * 0.11, hz + dirV.z * 0.11);
              dummy.quaternion.copy(quat);
              dummy.scale.set(1, 1, 1);
              dummy.updateMatrix();
              macroTipMesh.setMatrixAt(macroTipCursor, dummy.matrix);
              col.setHex(tiltHex);
              macroTipMesh.setColorAt(macroTipCursor, col);
              macroTipCursor++;
            }
          }

          // Oriented 3D PCA Body Ellipsoid (exact right-handed world -> Three basis)
          if (
            ov.ellipsoid &&
            Array.isArray(mb.center_xyz) &&
            Array.isArray(mb.ellipsoid_radii) &&
            Array.isArray(mb.axis_vec) &&
            Array.isArray(mb.axis2_vec) &&
            Array.isArray(mb.axis3_vec)
          ) {
            ov.ellipsoid.position.set(
              Number(mb.center_xyz[0]) || cx,
              Number(mb.center_xyz[2]) || cy,
              -(Number(mb.center_xyz[1]) || -cz)
            );
            vecA.set(Number(mb.axis2_vec[0]) || 1, Number(mb.axis2_vec[2]) || 0, -(Number(mb.axis2_vec[1]) || 0)).normalize();
            vecB.set(Number(mb.axis_vec[0]) || 0, Number(mb.axis_vec[2]) || 1, -(Number(mb.axis_vec[1]) || 0)).normalize();
            vecC.set(Number(mb.axis3_vec[0]) || 0, Number(mb.axis3_vec[2]) || 0, -(Number(mb.axis3_vec[1]) || 1)).normalize();
            mat4.makeBasis(vecA, vecB, vecC);
            ov.ellipsoid.quaternion.setFromRotationMatrix(mat4);
            ov.ellipsoid.scale.set(
              Math.max(0.07, Number(mb.ellipsoid_radii[0]) || 0.22),
              Math.max(0.14, Number(mb.ellipsoid_radii[1]) || 0.55),
              Math.max(0.07, Number(mb.ellipsoid_radii[2]) || 0.18)
            );
            ov.ellipMat.color.setHex(isSelected ? 0xc084fc : tiltHex);
            ov.ellipMat.opacity = isSelected ? 0.44 : 0.30;
            ov.hasMacroBody = true;
            ov.ellipsoid.visible = Boolean(state.layers.macroBody);
          } else {
            ov.hasMacroBody = false;
            if (ov.ellipsoid) ov.ellipsoid.visible = false;
          }
          renderedMacro++;
        } else {
          ov.hasMacroBody = false;
          if (ov.ellipsoid) ov.ellipsoid.visible = false;
        }

        ov.anchor.set(cx, bmax[2] + 0.17, cz);
        const stInfo = Lib.fallStateInfo(t.fall_state);
        const spd = Number.isFinite(t.horiz_speed_mps) ? t.horiz_speed_mps.toFixed(2) : "0.00";
        const semDisp = Lib.resolveSemanticDisplay(t, state.semanticSourcePref);
        const semInfo = semDisp.primaryLabel ? Lib.semanticInfo(semDisp.primaryLabel) : null;
        let semPart = "";
        if (semInfo && semDisp.primarySource === "macro_body") {
          semPart = ` · 物理:${semInfo.shortLabel}`;
        } else if (semInfo) {
          semPart = ` · ${semInfo.shortLabel}${semDisp.primaryConf != null ? Math.round(semDisp.primaryConf * 100) + "%" : ""}`;
        } else {
          semPart = ` · ${Lib.inferKinematicActivity(t).label}`;
        }
        const tiltPart = mb && Number.isFinite(mb.tilt_deg) ? ` · θ=${Math.round(mb.tilt_deg)}°` : "";
        ov.labelEl.dataset.tid = String(t.id);
        ov.labelEl.dataset.semSource = semDisp.primarySource;
        ov.labelEl.dataset.semLabel = semDisp.primaryLabel || "";
        ov.labelEl.textContent = `#${t.id} ${stInfo.shortLabel}${semPart}${tiltPart} · H=${(t.height_m || 0).toFixed(2)}m · ${spd}m/s`;
        ov.labelEl.className = "hud-label " + (t.fall_state || "UNKNOWN") + (isSelected ? " selected" : "");
        ov.group.visible = true;
      }

      state.renderedSkeletons = renderedSkels;
      state.renderedMacroBodies = renderedMacro;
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
      if (macroSpineMesh) {
        macroSpineMesh.count = macroSpineCursor;
        macroSpineMesh.instanceMatrix.needsUpdate = true;
        if (macroSpineMesh.instanceColor) macroSpineMesh.instanceColor.needsUpdate = true;
      }
      if (macroAnchorMesh) {
        macroAnchorMesh.count = macroAnchorCursor;
        macroAnchorMesh.instanceMatrix.needsUpdate = true;
        if (macroAnchorMesh.instanceColor) macroAnchorMesh.instanceColor.needsUpdate = true;
      }
      if (macroTipMesh) {
        macroTipMesh.count = macroTipCursor;
        macroTipMesh.instanceMatrix.needsUpdate = true;
        if (macroTipMesh.instanceColor) macroTipMesh.instanceColor.needsUpdate = true;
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
          const wc = trackWorldCenter(chosen, state.device.mount_pitch_deg);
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
      if (!state.webglOk) return;
      const goal = computeCameraPreset(preset);
      ctx.tween = {
        startMs: performance.now(),
        durMs: 420,
        fromPos: ctx.camera.position.clone(),
        toPos: goal.pos,
        fromTgt: ctx.controls.target.clone(),
        toTgt: goal.target,
      };
    }

    function setAutoOrbit(enabled) {
      if (ctx.controls) {
        ctx.controls.autoRotate = Boolean(enabled);
        ctx.controls.autoRotateSpeed = 1.4;
      }
    }

    function drawAxisGizmo() {
      if (!gizmoCanvas || !state.webglOk || !ctx.camera) return;
      const gctx = gizmoCanvas.getContext("2d");
      const w = gizmoCanvas.width;
      const h = gizmoCanvas.height;
      gctx.clearRect(0, 0, w, h);

      const cx = w * 0.5;
      const cy = h * 0.5;
      const r = 26;

      gctx.fillStyle = "rgba(8, 14, 24, 0.72)";
      gctx.strokeStyle = "rgba(52, 82, 122, 0.65)";
      gctx.lineWidth = 1;
      gctx.beginPath();
      gctx.arc(cx, cy, 34, 0, Math.PI * 2);
      gctx.fill();
      gctx.stroke();

      const invQ = ctx.tmpQuat.copy(ctx.camera.quaternion).invert();
      const axes = [
        { vec: new THREE.Vector3(1, 0, 0).applyQuaternion(invQ), color: "#ff647c", label: "X前" },
        { vec: new THREE.Vector3(0, 0, -1).applyQuaternion(invQ), color: "#2ee59d", label: "Y左" },
        { vec: new THREE.Vector3(0, 1, 0).applyQuaternion(invQ), color: "#38d9f5", label: "Z上" },
      ];
      axes.sort((a, b) => a.vec.z - b.vec.z);
      for (const ax of axes) {
        const ex = cx + ax.vec.x * r;
        const ey = cy - ax.vec.y * r;
        gctx.strokeStyle = ax.color;
        gctx.lineWidth = 2;
        gctx.beginPath();
        gctx.moveTo(cx, cy);
        gctx.lineTo(ex, ey);
        gctx.stroke();

        gctx.fillStyle = ax.color;
        gctx.beginPath();
        gctx.arc(ex, ey, 3, 0, Math.PI * 2);
        gctx.fill();

        gctx.font = "bold 9px sans-serif";
        gctx.fillText(ax.label, ex + (ax.vec.x >= 0 ? 4 : -18), ey + 3);
      }
    }

    function animate(nowMs) {
      requestAnimationFrame(animate);
      if (!state.webglOk || !ctx.renderer) return;

      if (state.cameraPreset === "follow" && !ctx.tween) {
        const tracks = (state.latest && state.latest.tracks) || [];
        const chosen = tracks.find((t) => String(t.id) === String(state.selectedTrackId)) || tracks[0];
        if (chosen) {
          const wc = trackWorldCenter(chosen, state.device.mount_pitch_deg);
          const tgtGoal = new THREE.Vector3(wc[0], Math.max(0.55, wc[2]), -wc[1]);
          const posGoal = new THREE.Vector3(wc[0] - 2.3, Math.max(1.8, wc[2] + 1.35), -wc[1] + 1.9);
          ctx.controls.target.lerp(tgtGoal, 0.08);
          ctx.camera.position.lerp(posGoal, 0.06);
        }
      }

      if (ctx.tween) {
        const tw = ctx.tween;
        const frac = Math.min(1, (nowMs - tw.startMs) / tw.durMs);
        const ease = 1 - Math.pow(1 - frac, 3);
        ctx.camera.position.lerpVectors(tw.fromPos, tw.toPos, ease);
        ctx.controls.target.lerpVectors(tw.fromTgt, tw.toTgt, ease);
        if (frac >= 1) ctx.tween = null;
      }

      const pulsePhase = (nowMs % 1200) / 1200.0;
      for (let i = 0; i < ctx.overlays.length; i++) {
        const ov = ctx.overlays[i];
        if (ov.isSuspected && ov.group.visible && state.layers.ring) {
          const s = ov.baseRingScale * (1.0 + pulsePhase * 1.45);
          ov.pulseRing.scale.set(s, 1, s);
          ov.pulseMat.opacity = (1.0 - pulsePhase) * 0.72;
          ov.pulseRing.visible = true;
        } else {
          ov.pulseRing.visible = false;
        }
      }

      ctx.controls.update();
      ctx.renderer.render(ctx.scene, ctx.camera);
      drawAxisGizmo();

      const w = vpWrap.clientWidth;
      const h = vpWrap.clientHeight;
      const proj = ctx.tmpProj;
      const placed = [];
      const candidates = [];
      for (let i = 0; i < ctx.overlays.length; i++) {
        const ov = ctx.overlays[i];
        if (!ov.group.visible || !state.layers.labels) {
          ov.labelEl.style.display = "none";
          continue;
        }
        proj.copy(ov.anchor).project(ctx.camera);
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

    function resize() {
      if (state.webglOk && ctx.renderer && vpWrap) {
        const rect = vpWrap.getBoundingClientRect();
        const w = Math.max(320, rect.width);
        const h = Math.max(240, rect.height);
        ctx.camera.aspect = w / h;
        ctx.camera.updateProjectionMatrix();
        ctx.renderer.setSize(w, h, false);
      }
    }

    function takeSnapshotDataUrl() {
      if (!state.webglOk || !ctx.renderer) return null;
      ctx.renderer.render(ctx.scene, ctx.camera);
      return vpCanvas.toDataURL("image/png");
    }

    return {
      init,
      applyLayerAndMaterialSettings,
      rebuildStaticEnvMeshes,
      updateHumans,
      setCameraPreset,
      setAutoOrbit,
      animate,
      resize,
      takeSnapshotDataUrl,
      sensorToWorldFallback,
      trackWorldCenter,
    };
  }

  root.HumanS3Scene = {
    createSceneController,
    sensorToWorldFallback,
    trackWorldCenter,
  };
})(window);
