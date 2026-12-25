/* Pure logic library for RK3588 3D Human Recognition, Posture Detection & Fall Monitoring WebUI.
 * Dual-environment UMD module: works in browser (window.HumanS3Lib) and Node.js (require).
 * Zero external dependencies. Semantic honesty: confirmed_enabled=false, semantic_truth=UNKNOWN.
 */
(function (root, factory) {
  if (typeof module !== "undefined" && module.exports) {
    module.exports = factory();
  } else {
    root.HumanS3Lib = factory();
  }
})(typeof globalThis !== "undefined" ? globalThis : window, function () {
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

  const FALL_STATE_INFO = {
    UPRIGHT: { label: "直立正常", shortLabel: "直立", css: "#2ee59d", hex: 0x2ee59d, severity: 0 },
    FALLING: { label: "下降 / 低位监测", shortLabel: "下降中", css: "#ffb84d", hex: 0xffb84d, severity: 1 },
    FALL_SUSPECTED: { label: "疑似跌倒告警", shortLabel: "疑似跌倒", css: "#ff5470", hex: 0xff4d6d, severity: 2 },
    UNKNOWN: { label: "状态未知", shortLabel: "未知", css: "#8a9cb6", hex: 0x8a9cb6, severity: -1 },
  };

  const FALL_REASON_ZH = {
    NONE: "常规监测",
    FAST_KINEMATIC: "快速运动学坍塌",
    SLOW_DESCENT: "缓慢倒地低位保持",
  };

  const SEMANTIC_LABEL_INFO = {
    upright: { label: "站立 / 直立", shortLabel: "站立", css: "#2ee59d", hex: 0x2ee59d },
    sit_squat_bend: { label: "坐姿 / 蹲姿 / 弯腰", shortLabel: "坐蹲弯腰", css: "#ffb84d", hex: 0xffb84d },
    low_on_floor: { label: "低位 / 倒地", shortLabel: "低位倒地", css: "#ff5470", hex: 0xff4d6d },
    none: { label: "无有效人体", shortLabel: "无人体", css: "#8a9cb6", hex: 0x8a9cb6 },
    unknown: { label: "未启用 / 未知", shortLabel: "纯几何", css: "#8a9cb6", hex: 0x8a9cb6 },
  };

  const HR09_CAND_STATE_ZH = {
    fall_candidate_active: "时序跌倒候选触发 (非真值)",
    nonfall_candidate: "非跌倒动作",
    uncertain: "过渡观测中",
    posture_only: "仅瞬时姿态",
    fov_truncated: "FOV边缘截断保护 (已抑制误锁)",
    unknown: "影子模型未激活",
  };

  const MACRO_POSTURE_INFO = {
    upright: { label: "直立姿态", shortLabel: "直立", css: "#2ee59d", hex: 0x2ee59d },
    bend_forward: { label: "前倾弯腰", shortLabel: "弯腰前倾", css: "#ffb84d", hex: 0xffb84d },
    sit_squat: { label: "坐姿 / 蹲姿", shortLabel: "坐蹲", css: "#38d9f5", hex: 0x38d9f5 },
    lying_low: { label: "倒地 / 水平贴地", shortLabel: "水平贴地", css: "#ff5470", hex: 0xff4d6d },
    unknown: { label: "宏体态待估", shortLabel: "待估", css: "#8a9cb6", hex: 0x8a9cb6 },
  };

  // SKEL15 14-bone anatomical color palette (matches ML/src/hr10_skel15.py SKEL15_BONES order)
  const SKEL15_BONE_HEX = [
    0xffd166, // 0: pelvis -> chest (spine)
    0xffd166, // 1: chest -> head
    0x38d9f5, // 2: chest -> l_shoulder
    0x38d9f5, // 3: l_shoulder -> l_elbow
    0x38d9f5, // 4: l_elbow -> l_wrist
    0xf472b6, // 5: chest -> r_shoulder
    0xf472b6, // 6: r_shoulder -> r_elbow
    0xf472b6, // 7: r_elbow -> r_wrist
    0x2ee59d, // 8: pelvis -> l_hip
    0x2ee59d, // 9: l_hip -> l_knee
    0x2ee59d, // 10: l_knee -> l_ankle
    0xa78bfa, // 11: pelvis -> r_hip
    0xa78bfa, // 12: r_hip -> r_knee
    0xa78bfa, // 13: r_knee -> r_ankle
  ];

  // 9 synthetic training action classes (explicitly marked as sim-trained hint in UI)
  const HR10_ACTION9_ZH = {
    stand: "站立",
    walk: "行走",
    sit: "坐姿",
    squat: "深蹲",
    bend_tie_shoe: "弯腰/系鞋带",
    lying_controlled: "受控躺卧",
    fall_backward: "后倒姿态",
    fall_forward: "前倒姿态",
    fall_slow: "缓慢倒伏",
  };

  // Exact same depth colormap stops as rk3588_container/preview_2d.py
  const DEPTH_STOPS = [
    [0.00, [255, 112, 92]],
    [0.18, [255, 194, 72]],
    [0.38, [54, 232, 162]],
    [0.58, [46, 206, 245]],
    [0.80, [54, 122, 224]],
    [1.00, [28, 54, 112]],
  ];

  function buildDepthPaletteLut() {
    const lut = new Uint8Array(256 * 3);
    lut[0] = 8;
    lut[1] = 13;
    lut[2] = 22;
    for (let idx = 1; idx < 256; idx++) {
      const t = (idx - 1) / 254.0;
      for (let k = 0; k < DEPTH_STOPS.length - 1; k++) {
        const t0 = DEPTH_STOPS[k][0];
        const c0 = DEPTH_STOPS[k][1];
        const t1 = DEPTH_STOPS[k + 1][0];
        const c1 = DEPTH_STOPS[k + 1][1];
        if (t <= t1 || k === DEPTH_STOPS.length - 2) {
          const frac = t1 <= t0 ? 0 : Math.max(0, Math.min(1, (t - t0) / (t1 - t0)));
          lut[idx * 3 + 0] = Math.round(c0[0] + frac * (c1[0] - c0[0]));
          lut[idx * 3 + 1] = Math.round(c0[1] + frac * (c1[1] - c0[1]));
          lut[idx * 3 + 2] = Math.round(c0[2] + frac * (c1[2] - c0[2]));
          break;
        }
      }
    }
    return lut;
  }

  const DEPTH_PALETTE_LUT = buildDepthPaletteLut();

  function estimateRangeFromRgb(r, g, b, minM, maxM) {
    const lo = Number.isFinite(minM) ? minM : 0.30;
    const hi = Number.isFinite(maxM) ? maxM : 7.50;
    // Check background index 0
    const bgDist = Math.abs(r - DEPTH_PALETTE_LUT[0]) + Math.abs(g - DEPTH_PALETTE_LUT[1]) + Math.abs(b - DEPTH_PALETTE_LUT[2]);
    if (bgDist <= 12) return null;
    let bestIdx = 1;
    let bestErr = 1e9;
    for (let idx = 1; idx < 256; idx++) {
      const dr = r - DEPTH_PALETTE_LUT[idx * 3 + 0];
      const dg = g - DEPTH_PALETTE_LUT[idx * 3 + 1];
      const db = b - DEPTH_PALETTE_LUT[idx * 3 + 2];
      const err = dr * dr + dg * dg + db * db;
      if (err < bestErr) {
        bestErr = err;
        bestIdx = idx;
      }
    }
    if (bestErr > 1200) return null;
    const frac = (bestIdx - 1) / 254.0;
    return lo + frac * (hi - lo);
  }

  function fallStateInfo(st) {
    return FALL_STATE_INFO[st] || FALL_STATE_INFO.UNKNOWN;
  }

  function fallReasonZh(reason) {
    return FALL_REASON_ZH[reason] || String(reason || "NONE");
  }

  function semanticInfo(label) {
    if (!label) return SEMANTIC_LABEL_INFO.unknown;
    return SEMANTIC_LABEL_INFO[label] || {
      label: String(label),
      shortLabel: String(label),
      css: "#58a6ff",
      hex: 0x58a6ff,
    };
  }

  function hr09StateZh(st) {
    return HR09_CAND_STATE_ZH[st] || String(st || "未知");
  }

  function action9Zh(label) {
    if (!label) return "-";
    return HR10_ACTION9_ZH[label] || String(label);
  }

  function skel15BoneHex(boneIdx) {
    if (boneIdx >= 0 && boneIdx < SKEL15_BONE_HEX.length) {
      return SKEL15_BONE_HEX[boneIdx];
    }
    return 0x38d9f5;
  }

  function mapMacroPostureTo3Class(rawLabel) {
    if (rawLabel === "lying_low") return "low_on_floor";
    if (rawLabel === "bend_forward" || rawLabel === "sit_squat") return "sit_squat_bend";
    if (rawLabel === "upright") return "upright";
    return null;
  }

  function semanticSourceLabelZh(src) {
    if (src === "hr10") return "HR-10 骨架";
    if (src === "hr09") return "HR-09 RF51";
    if (src === "macro_body") return "物理宏体态";
    return "纯几何";
  }

  function macroPostureInfo(label) {
    if (!label) return MACRO_POSTURE_INFO.unknown;
    return MACRO_POSTURE_INFO[label] || MACRO_POSTURE_INFO.unknown;
  }

  function tiltColorHex(tiltDeg) {
    const deg = Number(tiltDeg);
    if (!Number.isFinite(deg)) return 0x38d9f5;
    if (deg >= 58.0) return 0xff4d6d;
    if (deg >= 26.0) return 0xffb84d;
    return 0x2ee59d;
  }

  function summarizeMacroBody(track) {
    const mb = track && track.macro_body && typeof track.macro_body === "object" ? track.macro_body : null;
    if (!mb || !Array.isArray(mb.head_xyz) || !Array.isArray(mb.torso_xyz) || !Array.isArray(mb.base_xyz)) {
      return { active: false };
    }
    const rawLbl = mb.posture_label || "unknown";
    const info = macroPostureInfo(rawLbl);
    const posture3Class = mb.posture_3class || mapMacroPostureTo3Class(rawLbl);
    return {
      active: true,
      tiltDeg: Number.isFinite(mb.tilt_deg) ? mb.tilt_deg : 0.0,
      tiltVelDps: Number.isFinite(mb.tilt_vel_dps) ? mb.tilt_vel_dps : 0.0,
      peakTiltVelDps: Number.isFinite(mb.peak_tilt_vel_dps) ? mb.peak_tilt_vel_dps : 0.0,
      postureLabel: rawLbl,
      posture3Class,
      postureShort: info.shortLabel,
      postureCss: info.css,
      heightM: Number.isFinite(mb.locked_height_m) ? mb.locked_height_m : null,
      heightLocked: Boolean(mb.height_locked),
      heightRatio: Number.isFinite(mb.height_ratio) ? mb.height_ratio : null,
      floorRatio: Number.isFinite(mb.floor_contact_ratio) ? mb.floor_contact_ratio : 0.0,
      elongation: Number.isFinite(mb.elongation) ? mb.elongation : 0.0,
      horizMajorSpanM: Number.isFinite(mb.horiz_major_span_m) ? mb.horiz_major_span_m : null,
      hvAspectRatio: Number.isFinite(mb.hv_aspect_ratio) ? mb.hv_aspect_ratio : null,
      collapseScore: Number.isFinite(mb.collapse_score) ? mb.collapse_score : 0.0,
      fovTruncated: Boolean(mb.fov_truncated),
      observabilityOk: mb.observability_ok !== false,
      observabilityReason: mb.observability_reason || "ok",
    };
  }

  function summarizeSkeletonTrack(track) {
    if (!track || typeof track !== "object") {
      return { active: false, vertices: 0, bones: 0, heightM: null, locked: false, visMean: null };
    }
    const pts = Array.isArray(track.skeleton_3d) ? track.skeleton_3d : [];
    const active = pts.length >= 2;
    const visArr = Array.isArray(track.skeleton_joint_vis) ? track.skeleton_joint_vis : null;
    let visMean = Number.isFinite(track.hr10_vis_mean) ? track.hr10_vis_mean : null;
    if (visMean === null && visArr && visArr.length > 0) {
      let s = 0;
      for (let i = 0; i < visArr.length; i++) s += Number(visArr[i]) || 0;
      visMean = s / visArr.length;
    }
    return {
      active,
      vertices: pts.length,
      bones: Math.floor(pts.length / 2),
      heightM: Number.isFinite(track.hr10_height_m) ? track.hr10_height_m : null,
      locked: Boolean(track.hr10_height_locked),
      visMean,
      postureLabel: track.hr10_posture_label || null,
      postureConf: Number.isFinite(track.hr10_posture_confidence) ? track.hr10_posture_confidence : null,
      action9Label: track.hr10_action9_label || null,
      fallProb: Number.isFinite(track.hr10_fall_event_prob) ? track.hr10_fall_event_prob : null,
    };
  }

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
    return fallStateInfo(st).css;
  }

  function inferKinematicActivity(track) {
    if (!track || typeof track !== "object") {
      return { code: "unknown", label: "无观测", css: "#8a9cb6", pureGeometry: true };
    }
    const st = track.fall_state || "UNKNOWN";
    const h = Number(track.height_m) || 0;
    const drop = Number(track.drop_m) || 0;
    const spd = Number(track.horiz_speed_mps) || 0;
    const still = Number(track.still_sec) || 0;
    if (st === "FALL_SUSPECTED") {
      return { code: "fall_suspected", label: "疑似跌倒", css: "#ff5470", pureGeometry: true };
    }
    if (st === "FALLING") {
      if (h > 0.58 && drop < 0.85) {
        return { code: "low_bend", label: "弯腰 / 下蹲", css: "#ffb84d", pureGeometry: true };
      }
      return { code: "descending", label: "快速下降 / 低位", css: "#ffb84d", pureGeometry: true };
    }
    if (h > 0.0 && h < 1.05 && drop >= 0.35) {
      return { code: "crouch_sit", label: "低姿 / 坐蹲", css: "#f59e0b", pureGeometry: true };
    }
    if (spd >= 0.45) {
      return { code: "walking", label: "行走移动", css: "#38d9f5", pureGeometry: true };
    }
    if (spd >= 0.14) {
      return { code: "stepping", label: "缓步移动", css: "#2ee59d", pureGeometry: true };
    }
    if (still >= 2.0) {
      return { code: "standing_still", label: "静止站立", css: "#4ade80", pureGeometry: true };
    }
    return { code: "upright", label: "直立在场", css: "#2ee59d", pureGeometry: true };
  }

  function heightGradientHex(wzM) {
    const t = Math.max(0, Math.min(1, (Number(wzM) || 0) / 1.85));
    // 0.0m: cyan (56,217,245) -> 0.5: emerald (46,229,157) -> 1.0: warm gold (255,196,77)
    let r, g, b;
    if (t < 0.5) {
      const f = t * 2.0;
      r = Math.round(56 + f * (46 - 56));
      g = Math.round(217 + f * (229 - 217));
      b = Math.round(245 + f * (157 - 245));
    } else {
      const f = (t - 0.5) * 2.0;
      r = Math.round(46 + f * (255 - 46));
      g = Math.round(229 + f * (196 - 229));
      b = Math.round(157 + f * (77 - 157));
    }
    return (r << 16) | (g << 8) | b;
  }

  function resolveVoxelColorHex(track, colorMode, wzM, semanticPref) {
    if (colorMode === "height") {
      return heightGradientHex(wzM);
    }
    if (colorMode === "semantic") {
      const lbl = semanticPref
        ? resolveSemanticDisplay(track, semanticPref).primaryLabel
        : (track && track.semantic_label && track.semantic_label !== "unknown"
            ? track.semantic_label
            : resolveSemanticDisplay(track, "auto").primaryLabel);
      if (lbl && lbl !== "unknown") {
        return semanticInfo(lbl).hex;
      }
      const act = inferKinematicActivity(track);
      if (act.code === "fall_suspected") return 0xff4d6d;
      if (act.code === "descending" || act.code === "low_bend" || act.code === "crouch_sit") return 0xffb84d;
      if (act.code === "walking") return 0x38d9f5;
      return 0x2ee59d;
    }
    return stateHex(track ? track.fall_state : "UNKNOWN", track ? track.id : 0);
  }

  function summarizeTracks(tracks) {
    const list = Array.isArray(tracks) ? tracks : [];
    const out = {
      total: list.length,
      upright: 0,
      falling: 0,
      suspected: 0,
      unknown: 0,
      sitSquat: 0,
      lowOnFloor: 0,
      walking: 0,
      standing: 0,
      totalVoxels: 0,
      totalPoints: 0,
    };
    for (let i = 0; i < list.length; i++) {
      const t = list[i];
      const st = t.fall_state || "UNKNOWN";
      if (st === "FALL_SUSPECTED") out.suspected++;
      else if (st === "FALLING") out.falling++;
      else if (st === "UPRIGHT") out.upright++;
      else out.unknown++;

      const sem = t.semantic_label;
      if (sem === "sit_squat_bend") out.sitSquat++;
      else if (sem === "low_on_floor") out.lowOnFloor++;

      const act = inferKinematicActivity(t);
      if (act.code === "walking" || act.code === "stepping") out.walking++;
      else if (act.code === "standing_still" || act.code === "upright") out.standing++;

      out.totalVoxels += Number(t.voxel_count) || 0;
      out.totalPoints += Number(t.points) || 0;
    }
    return out;
  }

  function gradeLatency(ms) {
    if (!Number.isFinite(ms)) return { level: "muted", label: "-" };
    if (ms <= 35.0) return { level: "ok", label: "实时流畅" };
    if (ms <= 75.0) return { level: "warn", label: "负载偏高" };
    return { level: "err", label: "超实时预算" };
  }

  function filterEvents(events, filterKey) {
    const list = Array.isArray(events) ? events : [];
    if (!filterKey || filterKey === "all") return list;
    if (filterKey === "alert") {
      return list.filter((e) => e.kind === "fall" || e.kind === "warn");
    }
    if (filterKey === "track") {
      return list.filter((e) => e.kind === "lock" || (e.kind === "info" && String(e.text || "").indexOf("ID #") >= 0));
    }
    if (filterKey === "env") {
      return list.filter(
        (e) =>
          e.kind === "status" ||
          String(e.text || "").indexOf("环境") >= 0 ||
          String(e.text || "").indexOf("HR-09") >= 0 ||
          String(e.text || "").indexOf("HR-10") >= 0
      );
    }
    return list;
  }

  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatTime(ms) {
    if (!ms) return "--:--:--";
    const d = new Date(ms);
    return d.toTimeString().slice(0, 8) + "." + String(d.getMilliseconds()).padStart(3, "0");
  }

  function formatDuration(sec) {
    if (!Number.isFinite(sec) || sec < 0) return "--";
    const m = Math.floor(sec / 60);
    const s = sec - m * 60;
    return m > 0 ? `${m}m ${s.toFixed(1)}s` : `${s.toFixed(1)}s`;
  }

  function decodeBase64ToBytes(b64) {
    if (!b64) return new Uint8Array(0);
    if (typeof atob === "function") {
      const bin = atob(b64);
      const len = bin.length;
      const out = new Uint8Array(len);
      for (let i = 0; i < len; i++) out[i] = bin.charCodeAt(i);
      return out;
    }
    return new Uint8Array(Buffer.from(b64, "base64"));
  }

  function decodeInt16Triples(b64) {
    const bytes = decodeBase64ToBytes(b64);
    if (bytes.byteLength < 6) return new Int16Array(0);
    return new Int16Array(bytes.buffer, bytes.byteOffset, Math.floor(bytes.byteLength / 2));
  }

  function resolveSemanticDisplay(track, pref) {
    const mode = pref || "auto";
    if (!track || typeof track !== "object") {
      return {
        primaryLabel: null,
        primaryConf: null,
        primaryProbs: null,
        primaryFallProb: null,
        primaryFallState: "unknown",
        primarySource: "geom",
        hr09: null,
        hr10: null,
        macro: null,
        consensus: "geom_only",
        postureConsensus: "none",
        fovGuarded: false,
      };
    }
    const hasHr09 = Boolean(track.hr09_posture_label && track.hr09_posture_label !== "unknown");
    const hasHr10 = Boolean(track.hr10_posture_label && track.hr10_posture_label !== "unknown");
    const hr09 = hasHr09
      ? {
          label: track.hr09_posture_label,
          conf: Number.isFinite(track.hr09_posture_confidence) ? track.hr09_posture_confidence : null,
          probs: track.hr09_posture_probs || null,
          fallProb: Number.isFinite(track.hr09_fall_event_prob) ? track.hr09_fall_event_prob : null,
          fallState: track.hr09_fall_candidate_state || "posture_only",
        }
      : null;
    const hr10 = hasHr10
      ? {
          label: track.hr10_posture_label,
          conf: Number.isFinite(track.hr10_posture_confidence) ? track.hr10_posture_confidence : null,
          probs: track.hr10_posture_probs || null,
          fallProb: Number.isFinite(track.hr10_fall_event_prob) ? track.hr10_fall_event_prob : null,
          fallState: track.hr10_fall_candidate_state || "posture_only",
          action9: track.hr10_action9_label || null,
        }
      : null;

    const mbRaw =
      track.macro_posture_label != null
        ? track.macro_posture_label
        : (track.macro_body && typeof track.macro_body === "object" ? track.macro_body.posture_label : null);
    const mb3 = mapMacroPostureTo3Class(mbRaw);
    const mbObj = track.macro_body && typeof track.macro_body === "object" ? track.macro_body : null;
    const macro = mb3
      ? {
          label: mb3,
          rawLabel: mbRaw,
          rawShort: macroPostureInfo(mbRaw).shortLabel,
          conf: null,
          probs: null,
          fallProb: null,
          fallState: "unknown",
          tiltDeg: mbObj && Number.isFinite(mbObj.tilt_deg) ? mbObj.tilt_deg : (Number.isFinite(track.macro_tilt_deg) ? track.macro_tilt_deg : null),
          observabilityOk: mbObj ? mbObj.observability_ok !== false : true,
          observabilityReason: mbObj ? (mbObj.observability_reason || "ok") : "ok",
        }
      : null;

    // Legacy dual-shadow consensus field
    let consensus = null;
    if (hr09 && hr10) consensus = hr09.label === hr10.label ? "agree" : "conflict";
    else if (hr10) consensus = "hr10_only";
    else if (hr09) consensus = "hr09_only";
    else if (macro) consensus = "macro_only";
    else consensus = "geom_only";

    // Unified 3-class posture consensus across all active sources (HR-10, HR-09, MacroBody)
    const activeLabels = [];
    if (hr10) activeLabels.push(hr10.label);
    if (hr09) activeLabels.push(hr09.label);
    if (macro) activeLabels.push(macro.label);
    let postureConsensus = "none";
    if (activeLabels.length >= 2) {
      const first = activeLabels[0];
      postureConsensus = activeLabels.every((l) => l === first) ? "agree" : "conflict";
    } else if (activeLabels.length === 1) {
      postureConsensus = "single_source";
    }

    // Deterministic per-track source selection (matches perception_pipeline.py annotate_dual_shadow_consensus)
    let chosen = null;
    let chosenSource = "geom";
    if (mode === "geom") {
      chosen = null;
      chosenSource = "geom";
    } else if (mode === "macro_body") {
      if (macro) {
        chosen = macro;
        chosenSource = "macro_body";
      }
    } else if (mode === "hr10") {
      if (hr10) {
        chosen = hr10;
        chosenSource = "hr10";
      }
    } else if (mode === "hr09") {
      if (hr09) {
        chosen = hr09;
        chosenSource = "hr09";
      }
    } else {
      // Auto mode: keep ML-first priority; fall back to macro_body ONLY when neither ML shadow has a valid posture
      if (hr10 && hr09) {
        if (hr10.label !== hr09.label && (hr10.conf || 0) >= (hr09.conf || 0)) {
          chosen = hr10;
          chosenSource = "hr10";
        } else {
          chosen = hr09;
          chosenSource = "hr09";
        }
      } else if (hr10) {
        chosen = hr10;
        chosenSource = "hr10";
      } else if (hr09) {
        chosen = hr09;
        chosenSource = "hr09";
      } else if (macro) {
        chosen = macro;
        chosenSource = "macro_body";
      } else if (track.semantic_label && track.semantic_label !== "unknown" && track.semantic_source !== "geom") {
        chosen = {
          label: track.semantic_label,
          conf: Number.isFinite(track.semantic_confidence) ? track.semantic_confidence : null,
          probs: track.posture_probs || null,
          fallProb: Number.isFinite(track.fall_event_prob) ? track.fall_event_prob : null,
          fallState: track.fall_candidate_state || "posture_only",
        };
        chosenSource = track.semantic_source || "geom";
      }
    }

    return {
      primaryLabel: chosen ? chosen.label : null,
      primaryConf: chosen && chosenSource !== "macro_body" ? chosen.conf : null,
      primaryProbs: chosen && chosenSource !== "macro_body" ? chosen.probs : null,
      primaryFallProb: chosen && chosenSource !== "macro_body" ? chosen.fallProb : null,
      primaryFallState: chosen && chosenSource !== "macro_body" ? chosen.fallState : "unknown",
      primarySource: chosenSource,
      hr09,
      hr10,
      macro,
      consensus,
      postureConsensus,
      fovGuarded: Boolean(track.hr10_fov_edge_truncated),
    };
  }

  function pickAutoFocusTrackId(tracks, currentSelectedId, userPinnedId, prevSuspectedSet) {
    const list = Array.isArray(tracks) ? tracks : [];
    if (list.length === 0) return null;
    const prevSet = prevSuspectedSet instanceof Set ? prevSuspectedSet : new Set();

    // Auto-focus any newly entering FALL_SUSPECTED track immediately
    const newlySus = list.find(
      (t) => t.fall_state === "FALL_SUSPECTED" && !prevSet.has(String(t.id))
    );
    if (newlySus) return String(newlySus.id);

    // If user explicitly pinned a track and it's still locked, keep it
    if (userPinnedId != null) {
      const pinned = list.find((t) => String(t.id) === String(userPinnedId));
      if (pinned) return String(pinned.id);
    }

    // Otherwise prefer any active FALL_SUSPECTED track over upright targets
    const anySus = list.find((t) => t.fall_state === "FALL_SUSPECTED");
    if (anySus) return String(anySus.id);

    if (currentSelectedId != null) {
      const cur = list.find((t) => String(t.id) === String(currentSelectedId));
      if (cur) return String(cur.id);
    }
    const anyFalling = list.find((t) => t.fall_state === "FALLING");
    if (anyFalling) return String(anyFalling.id);
    return String(list[0].id);
  }

  function findAlertFrameInTimeline(timeline, currentIdx, direction) {
    const tl = Array.isArray(timeline) ? timeline : [];
    if (tl.length === 0) return null;
    const cur = Number.isFinite(currentIdx) ? currentIdx : 0;
    let indices = [];
    for (let i = 0; i < tl.length; i++) {
      if (tl[i] >= 3) indices.push(i);
    }
    if (indices.length === 0) {
      for (let i = 0; i < tl.length; i++) {
        if (tl[i] >= 2) indices.push(i);
      }
    }
    if (indices.length === 0) return null;
    if (direction === "prev") {
      for (let i = indices.length - 1; i >= 0; i--) {
        if (indices[i] < cur) return indices[i];
      }
      return indices[indices.length - 1];
    }
    for (let i = 0; i < indices.length; i++) {
      if (indices[i] > cur) return indices[i];
    }
    return indices[0];
  }

  function buildArchitectureViewModel(frame, archData, hr09Status, hr10Status, envStatus, plane) {
    const f = frame || {};
    const arch = archData || {};
    const nodeMap = {};
    if (Array.isArray(arch.nodes)) {
      for (let i = 0; i < arch.nodes.length; i++) {
        nodeMap[arch.nodes[i].id] = arch.nodes[i];
      }
    }
    const stg = f.pipeline_stages || {};
    const budgetMs = Number(arch.frame_budget_ms) || 100.0;
    const decodeMs = Number.isFinite(stg.decode_ms) ? stg.decode_ms : (Number(f.materialize_ms) || 0);
    const trackerMs = Number.isFinite(stg.tracker_ms) ? stg.tracker_ms : (Number(f.tracker_ms) || 0);
    const envMs = Number.isFinite(stg.env_ms) ? stg.env_ms : (Number(f.env_ms) || 0);
    const previewMs = Number.isFinite(stg.preview_ms) ? stg.preview_ms : (Number(f.preview_ms) || 0);
    const macroMs = Number.isFinite(stg.macro_ms) ? stg.macro_ms : (Number(f.macro_ms) || 0);
    const hr09Ms = Number.isFinite(stg.hr09_ms) ? stg.hr09_ms : (Number(f.hr09_ms) || 0);
    const hr10Ms = Number.isFinite(stg.hr10_ms) ? stg.hr10_ms : (Number(f.hr10_ms) || 0);
    const totalMs = Number.isFinite(stg.total_ms)
      ? stg.total_ms
      : (decodeMs + trackerMs + envMs + previewMs + macroMs + hr09Ms + hr10Ms);

    const locked = Number(f.locked) || 0;
    const sus = Number(f.fall_suspected) || 0;
    const macroStatus = f.macro_body || (nodeMap.macro_body && nodeMap.macro_body.status === "active" ? { enabled: true } : null);
    const macroOn = Boolean(macroStatus ? macroStatus.enabled !== false : true);
    const hr09On = Boolean(hr09Status && hr09Status.enabled);
    const hr10On = Boolean(hr10Status && hr10Status.enabled);
    const envTot = envStatus && envStatus.counts ? (envStatus.counts.total || 0) : 0;
    const plStage = plane && plane.stage ? plane.stage : "init";
    const skelCnt = hr10Status && Number.isFinite(hr10Status.active_skeletons) ? hr10Status.active_skeletons : 0;
    const macroCnt = f.macro_body && Number.isFinite(f.macro_body.active_bodies) ? f.macro_body.active_bodies : locked;

    function mk(id, fallbackTitle, shortTitle, group, ms, status, sub) {
      const srv = nodeMap[id] || {};
      const effMs = Number.isFinite(ms) ? ms : (Number.isFinite(srv.last_ms) ? srv.last_ms : null);
      return {
        id,
        title: srv.title || fallbackTitle,
        short: srv.short || shortTitle,
        group,
        status: status || srv.status || "active",
        ms: effMs,
        p50: Number.isFinite(srv.p50_ms) ? srv.p50_ms : null,
        p95: Number.isFinite(srv.p95_ms) ? srv.p95_ms : null,
        sharePct: effMs != null && totalMs > 0.01 ? Math.round((effMs / totalMs) * 100) : 0,
        impl: srv.impl || "",
        detail: sub || srv.detail || "",
        sha: srv.model_sha256 || null,
      };
    }

    const nodes = [
      mk("ingest_grid", "IFW192S 球面网格编码", "C++17 LUT", "primary", decodeMs, "active", `${f.valid_cells || 0} 单元`),
      mk("cpp17_tracker", "C++17 多人追踪与规则链", "主规则链", "primary", trackerMs, sus > 0 ? "alert" : "active", `锁定 ${locked}/12 · 疑似 ${sus}`),
      mk("ground_env", "静默地平面 + 静态3D环境", "防鬼影房间", "primary", envMs, envStatus && envStatus.converged ? "active" : "warming", `${plStage} · ${envTot}体素`),
      mk("preview_2d", "2D 深度热图编码", "128×96 PNG", "aux", previewMs, "active", "2× 下采样 Turbo"),
      mk("macro_body", "物理宏体态 (3锚点+主轴椭球)", "物理宏体态", "primary", macroOn ? macroMs : 0, macroOn ? "active" : "standby", macroOn ? `${macroCnt} 体态 · 零肢体臆测` : "已暂停"),
      mk("hr09_shadow", "HR-09 v2 体素 RF51 影子", "HR-09 影子", "shadow", hr09On ? hr09Ms : 0, hr09On ? "active" : "standby", hr09On ? "只读影子 · confirmed=false" : "已暂停"),
      mk("hr10_shadow", "HR-10 SKEL15 + 增量 STGCN", "HR-10 3D骨架", "shadow", hr10On ? hr10Ms : 0, hr10On ? "active" : "standby", hr10On ? `${skelCnt} 具骨架 · FOV保护` : "已暂停"),
      mk("rgb_reference", "RGB 视觉参考通道", "隔离 · 仅对照", "isolated", null, f.playback && f.playback.has_camera ? "active" : "standby", "绝不进入检测/骨架/告警算法"),
    ];

    return {
      totalMs,
      budgetMs,
      budgetPct: Math.min(999, Math.round((totalMs / budgetMs) * 1000) / 10),
      maxHz: totalMs > 0.05 ? Math.round((1000 / totalMs) * 10) / 10 : null,
      nodes,
      cache: arch.cache || null,
      contracts: arch.contracts || {
        confirmed_enabled: false,
        semantic_truth: "UNKNOWN",
        real_human_mpjpe_mm: "UNKNOWN",
        camera_enters_algorithm: false,
      },
    };
  }

  return {
    PERSON_PALETTE,
    FALL_STATE_INFO,
    FALL_REASON_ZH,
    SEMANTIC_LABEL_INFO,
    MACRO_POSTURE_INFO,
    HR09_CAND_STATE_ZH,
    SKEL15_BONE_HEX,
    HR10_ACTION9_ZH,
    DEPTH_PALETTE_LUT,
    estimateRangeFromRgb,
    fallStateInfo,
    fallReasonZh,
    semanticInfo,
    mapMacroPostureTo3Class,
    semanticSourceLabelZh,
    macroPostureInfo,
    tiltColorHex,
    summarizeMacroBody,
    hr09StateZh,
    action9Zh,
    skel15BoneHex,
    summarizeSkeletonTrack,
    stateHex,
    stateCss,
    inferKinematicActivity,
    heightGradientHex,
    resolveVoxelColorHex,
    summarizeTracks,
    gradeLatency,
    filterEvents,
    escapeHtml,
    formatTime,
    formatDuration,
    decodeBase64ToBytes,
    decodeInt16Triples,
    resolveSemanticDisplay,
    pickAutoFocusTrackId,
    findAlertFrameInTimeline,
    buildArchitectureViewModel,
  };
});
