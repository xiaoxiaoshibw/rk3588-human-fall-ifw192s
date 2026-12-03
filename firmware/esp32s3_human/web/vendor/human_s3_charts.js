/* Modular 2D Analytical Charts, Timeline & Live Algorithm Architecture DAG Renderer.
 * Zero external CDN dependencies. Uses window.HumanS3Lib for pure view-model helpers.
 */
(function (root) {
  "use strict";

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

  function createChartsController(opts) {
    const Lib = opts.lib;
    const state = opts.state;
    const waveCanvas = opts.waveCanvas;
    const gridCanvas = opts.gridCanvas;
    const topdownCanvas = opts.topdownCanvas;
    const timelineCanvas = opts.timelineCanvas;
    const waveHoverEl = opts.waveHoverEl;
    const waveTargetEl = opts.waveTargetEl;
    const gridHoverEl = opts.gridHoverEl;
    const archDagEl = opts.archDagEl;
    const archDetailEl = opts.archDetailEl;
    const sensorToWorldFallback = opts.sensorToWorldFallback;
    const trackWorldCenter = opts.trackWorldCenter;
    const onSelectTrack = opts.onSelectTrack;

    const previewOffscreen = document.createElement("canvas");
    previewOffscreen.width = 128;
    previewOffscreen.height = 96;
    const previewOffCtx = previewOffscreen.getContext("2d", { willReadFrequently: true });
    let previewDecodeToken = 0;
    let lastGridBoxes = [];
    let lastTopdownPts = [];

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
        state.preview2dReady = true;
        if (state.radarTab === "depth2d") drawScanGrid();
      };
      tmp.src = "data:image/png;base64," + preview.png_b64;
    }

    function drawScanGrid() {
      if (state.radarTab !== "depth2d" || !gridCanvas) return;
      const { ctx, w, h } = resizeCanvas2D(gridCanvas);
      if (w < 30 || h < 30) return;
      ctx.clearRect(0, 0, w, h);

      const padL = 8;
      const padT = 8;
      const padR = 30;
      const padB = 10;
      const gw = Math.max(40, w - padL - padR);
      const gh = Math.max(40, h - padT - padB);

      if (state.preview2dReady && previewOffscreen.width > 0) {
        ctx.save();
        ctx.imageSmoothingEnabled = false;
        ctx.drawImage(previewOffscreen, padL, padT, gw, gh);
        ctx.restore();
      } else {
        ctx.fillStyle = "#080d16";
        ctx.fillRect(padL, padT, gw, gh);
      }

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

      const tracks = (state.latest && Array.isArray(state.latest.tracks)) ? state.latest.tracks : [];
      lastGridBoxes = [];
      for (const t of tracks) {
        const [c0, r0, c1, r1] = t.box || [0, 0, 0, 0];
        const x = padL + (c0 / 256) * gw;
        const y = padT + (r0 / 192) * gh;
        const bw = Math.max(4, ((c1 - c0 + 1) / 256) * gw);
        const bh = Math.max(4, ((r1 - r0 + 1) / 192) * gh);
        lastGridBoxes.push({ id: String(t.id), x, y, bw, bh });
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

      const hp = state.gridHoverPt;
      if (gridHoverEl && hp && hp.x >= padL && hp.x <= padL + gw && hp.y >= padT && hp.y <= padT + gh) {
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
        gridHoverEl.textContent = `格 (r${row192}, c${col256}) · 距离 ${distTxt}`;
        gridHoverEl.style.display = "block";
      } else if (gridHoverEl) {
        gridHoverEl.style.display = "none";
      }
    }

    function drawTopDownRadar() {
      if (state.radarTab !== "topdown" || !topdownCanvas) return;
      const { ctx, w, h } = resizeCanvas2D(topdownCanvas);
      if (w < 30 || h < 30) return;
      ctx.clearRect(0, 0, w, h);

      const maxRange = 6.5;
      const cx = w * 0.5;
      const cy = h - 14;
      const scale = Math.min((h - 24) / maxRange, (w - 24) / 7.2);
      const toPx = (wx, wy) => [cx - wy * scale, cy - wx * scale];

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

      ctx.strokeStyle = "rgba(56, 217, 245, 0.30)";
      for (const deg of [-55, 55]) {
        const rad = (deg * Math.PI) / 180;
        const [ex, ey] = toPx(Math.cos(rad) * maxRange, Math.sin(rad) * maxRange);
        ctx.beginPath();
        ctx.moveTo(cx, cy);
        ctx.lineTo(ex, ey);
        ctx.stroke();
      }

      const b = state.envMap && state.envMap.bounds;
      if (b && Array.isArray(b.min) && Array.isArray(b.max) && b.max[0] > b.min[0]) {
        const [x1, y1] = toPx(b.max[0], b.max[1]);
        const [x2, y2] = toPx(b.min[0], b.min[1]);
        ctx.strokeStyle = "rgba(108, 158, 209, 0.45)";
        ctx.setLineDash([4, 4]);
        ctx.strokeRect(Math.min(x1, x2), Math.min(y1, y2), Math.abs(x2 - x1), Math.abs(y2 - y1));
        ctx.setLineDash([]);
      }

      const pitchDeg = state.device.mount_pitch_deg;
      Object.keys(state.trails).forEach((tid) => {
        const pts = state.trails[tid] || [];
        if (pts.length < 2) return;
        ctx.strokeStyle = "rgba(56, 217, 245, 0.55)";
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        pts.forEach((pt, idx) => {
          const w3 = Array.isArray(pt.world_xyz_m) && pt.world_xyz_m.length === 3
            ? pt.world_xyz_m
            : sensorToWorldFallback(pt.xyz_m || [0, 0, 0], pitchDeg);
          const [px, py] = toPx(w3[0], w3[1]);
          if (idx === 0) ctx.moveTo(px, py);
          else ctx.lineTo(px, py);
        });
        ctx.stroke();
      });

      const tracks = (state.latest && Array.isArray(state.latest.tracks)) ? state.latest.tracks : [];
      lastTopdownPts = [];
      for (const t of tracks) {
        const wc = trackWorldCenter(t, pitchDeg);
        const [px, py] = toPx(wc[0], wc[1]);
        lastTopdownPts.push({ id: String(t.id), px, py });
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

      ctx.fillStyle = "#38d9f5";
      ctx.beginPath();
      ctx.arc(cx, cy, 4.5, 0, Math.PI * 2);
      ctx.fill();
    }

    function drawWaveforms() {
      if (!waveCanvas) return;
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
      if (waveTargetEl) {
        const tiltTxt = lastS && Number.isFinite(lastS.tilt) ? ` · θ=${Math.round(lastS.tilt)}°` : "";
        waveTargetEl.textContent = primaryId && lastS
          ? `#${primaryId} · H=${lastS.h.toFixed(2)}m · drop=${lastS.drop.toFixed(2)}m${tiltTxt}`
          : "当前无锁定目标";
      }

      const padL = 34;
      const padR = 10;
      const midY = h * 0.50;
      const topY0 = 18;
      const topY1 = midY - 6;
      const botY0 = midY + 18;
      const botY1 = h - 6;
      const plotW = Math.max(20, w - padL - padR);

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
      ctx.fillText("高度 H (绿) · 落差 drop (黄) · 主轴倾角 θ (紫 0–90°) · 红线=0.55m", padL + 2, 12);
      ctx.fillText("垂向速度 v (青, ±4m/s) · 加速度 a (红, ±12m/s²)", padL + 2, midY + 12);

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
      if (samples.some((s) => Number.isFinite(s.tilt))) {
        plotLine("#c084fc", (s) => (Number.isFinite(s.tilt) ? s.tilt : 0), 0, 90, topY0, topY1);
      }
      plotLine("#38d9f5", (s) => s.v, -4.0, 4.0, botY0, botY1);
      plotLine("#ff5470", (s) => s.a, -12.0, 12.0, botY0, botY1);

      if (waveHoverEl && state.waveHoverIdx != null && state.waveHoverIdx >= 0 && state.waveHoverIdx < n) {
        const idx = state.waveHoverIdx;
        const sx = xOf(idx);
        const s = samples[idx];
        ctx.strokeStyle = "rgba(255, 255, 255, 0.55)";
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(sx, topY0);
        ctx.lineTo(sx, botY1);
        ctx.stroke();
        const thTxt = Number.isFinite(s.tilt) ? ` · θ=${Math.round(s.tilt)}°` : "";
        waveHoverEl.textContent = `样本 ${idx + 1}/${n} · H=${s.h.toFixed(2)}m · drop=${s.drop.toFixed(2)}m${thTxt} · v=${s.v.toFixed(2)} · a=${s.a.toFixed(1)} · ${Lib.fallStateInfo(s.state).shortLabel}`;
        waveHoverEl.style.display = "block";
      } else if (waveHoverEl) {
        waveHoverEl.style.display = "none";
      }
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
        if (code === 3) ctx.fillStyle = "rgba(255, 84, 112, 0.90)";
        else if (code === 2) ctx.fillStyle = "rgba(255, 184, 77, 0.80)";
        else if (code === 1) ctx.fillStyle = "rgba(46, 229, 157, 0.52)";
        else if (code === 0) ctx.fillStyle = "rgba(56, 92, 138, 0.42)";
        else ctx.fillStyle = "rgba(20, 32, 50, 0.45)";
        ctx.fillRect(i * bw, 4, Math.max(1, bw + 0.4), h - 8);
      }

      // Hover scrub preview tick
      if (state.timelineHoverIdx != null && state.timelineHoverIdx >= 0 && state.timelineHoverIdx < n) {
        const hx = (state.timelineHoverIdx / Math.max(1, n - 1)) * w;
        ctx.strokeStyle = "rgba(56, 217, 245, 0.85)";
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.moveTo(hx, 0);
        ctx.lineTo(hx, h);
        ctx.stroke();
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

    function renderArchitectureDag() {
      if (state.radarTab !== "arch" || !archDagEl) return;
      const vm = Lib.buildArchitectureViewModel(
        state.latest,
        state.archData,
        state.hr09Status,
        state.hr10Status,
        state.envStatus,
        state.plane
      );
      state.lastDagNodeCount = vm.nodes.length;

      // Fixed clean 3-column SVG DAG layout (8 live nodes, viewBox 560 x 154)
      const pos = {
        ingest_grid:   { x: 8,   y: 12,  w: 146, h: 50 },
        preview_2d:    { x: 8,   y: 90,  w: 146, h: 48 },
        cpp17_tracker: { x: 186, y: 12,  w: 166, h: 52 },
        ground_env:    { x: 186, y: 90,  w: 166, h: 48 },
        macro_body:    { x: 386, y: 3,   w: 166, h: 33 },
        hr10_shadow:   { x: 386, y: 40,  w: 166, h: 33 },
        hr09_shadow:   { x: 386, y: 77,  w: 166, h: 33 },
        rgb_reference: { x: 386, y: 118, w: 166, h: 32 },
      };

      const nodeById = {};
      for (const n of vm.nodes) nodeById[n.id] = n;
      const selId = state.selectedArchNode || "cpp17_tracker";

      const edges = [
        { from: "ingest_grid", to: "cpp17_tracker", d: "M 154 37 L 186 37", col: "#38d9f5", dash: "" },
        { from: "ingest_grid", to: "preview_2d",    d: "M 81 62 L 81 90",   col: "#60a5fa", dash: "" },
        { from: "cpp17_tracker", to: "ground_env",  d: "M 262 64 L 262 90", col: "#a78bfa", dash: "" },
        { from: "ground_env", to: "cpp17_tracker",  d: "M 282 90 L 282 64", col: "#2ee59d", dash: "3,2" },
        { from: "cpp17_tracker", to: "macro_body",  d: "M 352 24 C 370 24, 368 19, 386 19", col: "#c084fc", dash: "" },
        { from: "cpp17_tracker", to: "hr10_shadow", d: "M 352 38 C 370 38, 368 56, 386 56", col: "#f472b6", dash: "4,3" },
        { from: "cpp17_tracker", to: "hr09_shadow", d: "M 352 50 C 370 50, 368 93, 386 93", col: "#ffb84d", dash: "4,3" },
      ];

      let svg = `<svg class="arch-svg" viewBox="0 0 560 154" preserveAspectRatio="xMidYMid meet" role="img" aria-label="实时算法架构与数据流拓扑">
        <defs>
          <marker id="arrP" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="5" markerHeight="5" orient="auto"><path d="M0,1 L7,4 L0,7 Z" fill="#38d9f5"/></marker>
          <marker id="arrS" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="5" markerHeight="5" orient="auto"><path d="M0,1 L7,4 L0,7 Z" fill="#ffb84d"/></marker>
        </defs>`;

      for (const e of edges) {
        const mkEnd = e.dash ? "url(#arrS)" : "url(#arrP)";
        svg += `<path d="${e.d}" fill="none" stroke="${e.col}" stroke-width="1.5" ${e.dash ? `stroke-dasharray="${e.dash}"` : ""} marker-end="${mkEnd}" opacity="0.85"/>`;
      }

      // Isolation barrier line above RGB node
      svg += `<line x1="384" y1="114" x2="554" y2="114" stroke="#ff5470" stroke-width="1" stroke-dasharray="3,3" opacity="0.7"/>`;

      for (const id of Object.keys(pos)) {
        const p = pos[id];
        const n = nodeById[id];
        if (!n) continue;
        const isSel = id === selId;
        let stroke = "#34527a";
        let fill = "#101c30";
        if (n.status === "alert") { stroke = "#ff5470"; fill = "rgba(126,16,40,0.55)"; }
        else if (id === "macro_body") { stroke = "#c084fc"; fill = "rgba(32,18,52,0.58)"; }
        else if (n.group === "primary") { stroke = "#2ee59d"; }
        else if (n.group === "shadow") { stroke = n.status === "active" ? "#f472b6" : "#4b5f7a"; }
        else if (n.group === "isolated") { stroke = "#ff5470"; fill = "rgba(38,16,28,0.65)"; }
        if (isSel) stroke = "#ffffff";

        const msTxt = n.ms != null ? `${n.ms.toFixed(1)}ms` : (n.group === "isolated" ? "隔离" : "--");
        const badgeCol = n.status === "alert" ? "#ff5470" : (n.status === "standby" ? "#8499b5" : "#38d9f5");
        const yTitle = p.h <= 34 ? p.y + 13 : p.y + 16;
        const ySub = p.h <= 34 ? p.y + p.h - 6 : p.y + p.h - 8;
        svg += `<g class="arch-node" data-node="${id}" style="cursor:pointer">
          <rect x="${p.x}" y="${p.y}" width="${p.w}" height="${p.h}" rx="6" fill="${fill}" stroke="${stroke}" stroke-width="${isSel ? 2 : 1.2}" ${n.group === "shadow" || n.group === "isolated" ? 'stroke-dasharray="4,2"' : ""}/>
          <text x="${p.x + 7}" y="${yTitle}" fill="#eef5ff" font-size="10" font-weight="700">${Lib.escapeHtml(n.short)}</text>
          <text x="${p.x + p.w - 6}" y="${yTitle}" text-anchor="end" fill="${badgeCol}" font-size="9.5" font-family="monospace" font-weight="700">${Lib.escapeHtml(msTxt)}</text>
          <text x="${p.x + 7}" y="${ySub}" fill="#9ab0cc" font-size="8.5">${Lib.escapeHtml(n.detail.slice(0, 23))}</text>
        </g>`;
      }
      svg += "</svg>";
      archDagEl.innerHTML = svg;

      archDagEl.querySelectorAll(".arch-node").forEach((g) => {
        g.addEventListener("click", () => {
          state.selectedArchNode = g.dataset.node;
          renderArchitectureDag();
        });
      });

      if (archDetailEl) {
        const cur = nodeById[selId] || vm.nodes[1];
        const p50Str = cur.p50 != null
          ? `P50 ${cur.p50.toFixed(1)}ms`
          : (cur.ms != null ? `${cur.ms.toFixed(1)}ms` : "物理隔离");
        const budgetColor = vm.totalMs <= 35 ? "var(--green)" : (vm.totalMs <= 75 ? "var(--amber)" : "var(--red)");
        const shaPart = cur.sha ? ` · ${cur.sha.slice(0, 8)}` : "";
        archDetailEl.innerHTML =
          `<span title="${Lib.escapeHtml(cur.title)}"><strong>${Lib.escapeHtml(cur.short)}</strong> · <span class="mono">${Lib.escapeHtml(p50Str)}${Lib.escapeHtml(shaPart)}</span></span>` +
          `<span class="mono" style="color:${budgetColor}">合计 ${vm.totalMs.toFixed(1)}ms (${vm.budgetPct}%${vm.maxHz ? ` · ${vm.maxHz}Hz` : ""})</span>`;
      }
    }

    function renderDiagVisualBreakdown(containerEl, diagData, archData) {
      if (!containerEl) return;
      const tm = (diagData && diagData.timings) || {};
      const cache = (diagData && diagData.cache) || (archData && archData.cache) || null;
      const stages = [
        { k: "点云网格解码 (C++17 LUT)", v: tm.decode_p50_ms, col: "#38d9f5" },
        { k: "C++17 多人追踪与规则链", v: tm.tracker_p50_ms, col: "#2ee59d" },
        { k: "物理宏体态 (3锚点+主轴椭球)", v: tm.macro_p50_ms, col: "#c084fc" },
        { k: "静态 3D 环境建模", v: tm.env_p50_ms, col: "#a78bfa" },
        { k: "2D 深度热图编码", v: tm.preview_p50_ms, col: "#60a5fa" },
        { k: "HR-09 体素 RF51 影子", v: tm.hr09_p50_ms, col: "#ffb84d" },
        { k: "HR-10 SKEL15 + 增量 STGCN", v: tm.hr10_p50_ms, col: "#f472b6" },
      ];
      const maxV = Math.max(5.0, ...stages.map((s) => Number(s.v) || 0));
      const rowsHtml = stages.map((s) => {
        const val = Number.isFinite(s.v) ? s.v : 0;
        const pct = Math.min(100, (val / maxV) * 100);
        return `<div class="diag-stage-row">
          <span class="ds-k">${Lib.escapeHtml(s.k)}</span>
          <div class="ds-track"><div class="ds-fill" style="width:${pct.toFixed(1)}%;background:${s.col}"></div></div>
          <span class="ds-v mono">${Number.isFinite(s.v) ? s.v.toFixed(2) + " ms" : "--"}</span>
        </div>`;
      }).join("");
      const cacheStr = cache
        ? `回放因果 LRU 缓存: ${cache.cached_frames}/${cache.max_frames} 帧 · 命中 ${cache.hits} 次 / 未命中 ${cache.misses} 次`
        : "实时流模式 (无回放缓存)";
      containerEl.innerHTML =
        `<div class="diag-stage-head"><span>各阶段 P50 耗时拆解 (10Hz 帧预算 = 100 ms)</span><span class="mono">${Lib.escapeHtml(cacheStr)}</span></div>` +
        `<div class="diag-stage-list">${rowsHtml}</div>`;
    }

    // Bind 2D canvas interactive click-to-select on gridCanvas & topdownCanvas
    if (gridCanvas && onSelectTrack) {
      gridCanvas.addEventListener("click", (ev) => {
        const rect = gridCanvas.getBoundingClientRect();
        const x = ev.clientX - rect.left;
        const y = ev.clientY - rect.top;
        for (let i = 0; i < lastGridBoxes.length; i++) {
          const b = lastGridBoxes[i];
          if (x >= b.x && x <= b.x + b.bw && y >= b.y && y <= b.y + b.bh) {
            onSelectTrack(b.id, true);
            break;
          }
        }
      });
    }
    if (topdownCanvas && onSelectTrack) {
      topdownCanvas.addEventListener("click", (ev) => {
        const rect = topdownCanvas.getBoundingClientRect();
        const x = ev.clientX - rect.left;
        const y = ev.clientY - rect.top;
        let bestId = null;
        let bestD2 = 22 * 22;
        for (let i = 0; i < lastTopdownPts.length; i++) {
          const p = lastTopdownPts[i];
          const d2 = (x - p.px) * (x - p.px) + (y - p.py) * (y - p.py);
          if (d2 < bestD2) {
            bestD2 = d2;
            bestId = p.id;
          }
        }
        if (bestId) onSelectTrack(bestId, true);
      });
    }

    return {
      decodePreview2d,
      drawScanGrid,
      drawTopDownRadar,
      drawWaveforms,
      drawTimeline,
      renderArchitectureDag,
      renderDiagVisualBreakdown,
    };
  }

  root.HumanS3Charts = {
    createChartsController,
  };
})(window);
