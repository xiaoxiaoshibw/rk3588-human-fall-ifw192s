"use strict";

const assert = require("assert");
const lib = require("./vendor/human_s3_lib.js");

function run() {
  // 1. Fall state & reason Chinese mapping
  assert.strictEqual(lib.fallStateInfo("UPRIGHT").label, "直立正常");
  assert.strictEqual(lib.fallStateInfo("FALLING").label, "下降 / 低位监测");
  assert.strictEqual(lib.fallStateInfo("FALL_SUSPECTED").label, "疑似跌倒告警");
  assert.strictEqual(lib.fallStateInfo("NON_EXISTENT").label, "状态未知");
  assert.strictEqual(lib.fallReasonZh("FAST_KINEMATIC"), "快速运动学坍塌");
  assert.strictEqual(lib.fallReasonZh("SLOW_DESCENT"), "缓慢倒地低位保持");

  // 2. Semantic label & HR-09 candidate state mapping
  assert.strictEqual(lib.semanticInfo("sit_squat_bend").shortLabel, "坐蹲弯腰");
  assert.strictEqual(lib.semanticInfo("low_on_floor").shortLabel, "低位倒地");
  assert.strictEqual(lib.semanticInfo(null).shortLabel, "纯几何");
  assert.strictEqual(lib.hr09StateZh("fall_candidate_active"), "时序跌倒候选触发 (非真值)");

  // 3. Kinematic pure-geometry activity inference
  assert.strictEqual(
    lib.inferKinematicActivity({ fall_state: "FALL_SUSPECTED", height_m: 0.30, drop_m: 1.35 }).code,
    "fall_suspected"
  );
  assert.strictEqual(
    lib.inferKinematicActivity({ fall_state: "FALLING", height_m: 0.72, drop_m: 0.65 }).code,
    "low_bend"
  );
  assert.strictEqual(
    lib.inferKinematicActivity({ fall_state: "UPRIGHT", height_m: 1.70, horiz_speed_mps: 0.65 }).code,
    "walking"
  );
  assert.strictEqual(
    lib.inferKinematicActivity({ fall_state: "UPRIGHT", height_m: 1.70, horiz_speed_mps: 0.02, still_sec: 3.5 }).code,
    "standing_still"
  );
  assert.strictEqual(lib.inferKinematicActivity({ fall_state: "UPRIGHT" }).pureGeometry, true);

  // 4. Depth palette roundtrip estimation (matches preview_2d.py palette)
  assert.strictEqual(lib.estimateRangeFromRgb(8, 13, 22, 0.3, 7.5), null);
  const idxNear = 1;
  const nearEst = lib.estimateRangeFromRgb(
    lib.DEPTH_PALETTE_LUT[idxNear * 3],
    lib.DEPTH_PALETTE_LUT[idxNear * 3 + 1],
    lib.DEPTH_PALETTE_LUT[idxNear * 3 + 2],
    0.3,
    7.5
  );
  assert.ok(Math.abs(nearEst - 0.3) < 0.05, "near estimate mismatch: " + nearEst);
  const idxMid = 128;
  const midEst = lib.estimateRangeFromRgb(
    lib.DEPTH_PALETTE_LUT[idxMid * 3],
    lib.DEPTH_PALETTE_LUT[idxMid * 3 + 1],
    lib.DEPTH_PALETTE_LUT[idxMid * 3 + 2],
    0.3,
    7.5
  );
  assert.ok(Math.abs(midEst - 3.9) < 0.08, "mid estimate mismatch: " + midEst);

  // 5. Voxel coloring modes (state / height / semantic)
  const trFall = { id: 2, fall_state: "FALL_SUSPECTED", semantic_label: "low_on_floor" };
  const trBend = { id: 4, fall_state: "UPRIGHT", semantic_label: "sit_squat_bend" };
  assert.strictEqual(lib.resolveVoxelColorHex(trFall, "state", 0.3), 0xff4d6d);
  assert.strictEqual(lib.resolveVoxelColorHex(trBend, "semantic", 0.9), 0xffb84d);
  const hLow = lib.resolveVoxelColorHex(trBend, "height", 0.0);
  const hHigh = lib.resolveVoxelColorHex(trBend, "height", 1.85);
  assert.notStrictEqual(hLow, hHigh);

  // 6. Track summary aggregation
  const summary = lib.summarizeTracks([
    { id: 1, fall_state: "UPRIGHT", horiz_speed_mps: 0.6, voxel_count: 300, points: 1000, semantic_label: "upright" },
    { id: 2, fall_state: "FALL_SUSPECTED", horiz_speed_mps: 0.1, voxel_count: 250, points: 800, semantic_label: "low_on_floor" },
    { id: 3, fall_state: "FALLING", horiz_speed_mps: 0.05, voxel_count: 200, points: 600, semantic_label: "sit_squat_bend" },
  ]);
  assert.strictEqual(summary.total, 3);
  assert.strictEqual(summary.upright, 1);
  assert.strictEqual(summary.falling, 1);
  assert.strictEqual(summary.suspected, 1);
  assert.strictEqual(summary.sitSquat, 1);
  assert.strictEqual(summary.lowOnFloor, 1);
  assert.strictEqual(summary.totalVoxels, 750);

  // 7. Latency grading & event filtering
  assert.strictEqual(lib.gradeLatency(18.5).level, "ok");
  assert.strictEqual(lib.gradeLatency(52.0).level, "warn");
  assert.strictEqual(lib.gradeLatency(92.0).level, "err");

  const evs = [
    { kind: "fall", text: "ID #1 状态 FALLING -> FALL_SUSPECTED" },
    { kind: "lock", text: "锁定目标 ID #1" },
    { kind: "info", text: "静态环境已持久化保存" },
    { kind: "status", text: "切换展示数据源 -> demo6" },
  ];
  assert.strictEqual(lib.filterEvents(evs, "all").length, 4);
  assert.strictEqual(lib.filterEvents(evs, "alert").length, 1);
  assert.strictEqual(lib.filterEvents(evs, "track").length, 1);
  assert.strictEqual(lib.filterEvents(evs, "env").length, 2);

  // 8. Binary int16 base64 decoder & HTML escaping
  const buf = Buffer.alloc(6);
  buf.writeInt16LE(-12, 0);
  buf.writeInt16LE(34, 2);
  buf.writeInt16LE(56, 4);
  const triples = lib.decodeInt16Triples(buf.toString("base64"));
  assert.deepStrictEqual(Array.from(triples), [-12, 34, 56]);
  assert.strictEqual(lib.escapeHtml('<script>"x"</script>'), "&lt;script&gt;&quot;x&quot;&lt;/script&gt;");

  // 9. HR-10 SKEL15 bone palette, action9 labels, skeleton summary & HR-10 event filter
  assert.strictEqual(lib.SKEL15_BONE_HEX.length, 14);
  assert.strictEqual(lib.skel15BoneHex(0), 0xffd166);
  assert.strictEqual(lib.skel15BoneHex(2), 0x38d9f5);
  assert.strictEqual(lib.skel15BoneHex(99), 0x38d9f5);
  assert.strictEqual(lib.action9Zh("bend_tie_shoe"), "弯腰/系鞋带");
  assert.strictEqual(lib.action9Zh("fall_backward"), "后倒姿态");
  assert.strictEqual(lib.action9Zh(null), "-");

  const fakeSkel28 = Array.from({ length: 28 }, (_, i) => [i * 0.01, 0, 1.0]);
  const skSum = lib.summarizeSkeletonTrack({
    skeleton_3d: fakeSkel28,
    skeleton_joint_vis: Array(15).fill(0.8),
    hr10_height_m: 1.73,
    hr10_height_locked: true,
    hr10_posture_label: "low_on_floor",
    hr10_posture_confidence: 0.96,
    hr10_action9_label: "fall_backward",
    hr10_fall_event_prob: 0.82,
  });
  assert.strictEqual(skSum.active, true);
  assert.strictEqual(skSum.vertices, 28);
  assert.strictEqual(skSum.bones, 14);
  assert.strictEqual(skSum.heightM, 1.73);
  assert.strictEqual(skSum.locked, true);
  assert.ok(Math.abs(skSum.visMean - 0.8) < 1e-6);
  assert.strictEqual(lib.summarizeSkeletonTrack({ id: 1 }).active, false);

  const evsHr10 = evs.concat([{ kind: "info", text: "HR-10 SKEL15 3D骨架影子已启用 (confirmed=false)" }]);
  assert.strictEqual(lib.filterEvents(evsHr10, "env").length, 3);

  // 10. Dual-shadow semantic display resolution, conflict detection & FOV guard
  const dualTrack = {
    id: 5,
    fall_state: "UPRIGHT",
    semantic_label: "upright",
    semantic_confidence: 0.49,
    semantic_source: "hr09",
    hr09_posture_label: "upright",
    hr09_posture_confidence: 0.49,
    hr09_posture_probs: { upright: 0.49, sit_squat_bend: 0.41, low_on_floor: 0.10 },
    hr09_fall_candidate_state: "nonfall_candidate",
    hr10_posture_label: "sit_squat_bend",
    hr10_posture_confidence: 0.88,
    hr10_posture_probs: { upright: 0.08, sit_squat_bend: 0.88, low_on_floor: 0.04 },
    hr10_fall_candidate_state: "fov_truncated",
    hr10_fov_edge_truncated: true,
  };
  const dAuto = lib.resolveSemanticDisplay(dualTrack, "auto");
  assert.strictEqual(dAuto.consensus, "conflict");
  assert.strictEqual(dAuto.primarySource, "hr10");
  assert.strictEqual(dAuto.primaryLabel, "sit_squat_bend");
  assert.strictEqual(dAuto.fovGuarded, true);
  assert.strictEqual(lib.resolveSemanticDisplay(dualTrack, "hr09").primaryLabel, "upright");
  assert.strictEqual(lib.resolveSemanticDisplay(dualTrack, "geom").primaryLabel, null);
  assert.strictEqual(lib.hr09StateZh("fov_truncated"), "FOV边缘截断保护 (已抑制误锁)");

  // 11. Auto-focus newly entering FALL_SUSPECTED track while respecting user pin
  const sixTracks = [
    { id: 1, fall_state: "UPRIGHT" },
    { id: 2, fall_state: "UPRIGHT" },
    { id: 3, fall_state: "FALL_SUSPECTED" },
  ];
  assert.strictEqual(lib.pickAutoFocusTrackId(sixTracks, "2", "2", new Set()), "3");
  assert.strictEqual(lib.pickAutoFocusTrackId(sixTracks, "2", "2", new Set(["3"])), "2");
  assert.strictEqual(lib.pickAutoFocusTrackId(sixTracks, "2", null, new Set(["3"])), "3");

  // 12. Timeline alert jump (next / prev wrap)
  const tl = [0, 1, 1, 2, 3, 3, 1, 3, 1];
  assert.strictEqual(lib.findAlertFrameInTimeline(tl, 0, "next"), 4);
  assert.strictEqual(lib.findAlertFrameInTimeline(tl, 4, "next"), 5);
  assert.strictEqual(lib.findAlertFrameInTimeline(tl, 7, "next"), 4);
  assert.strictEqual(lib.findAlertFrameInTimeline(tl, 7, "prev"), 5);
  assert.strictEqual(lib.findAlertFrameInTimeline([0, 1, 1], 0, "next"), null);

  // 13. Algorithm Architecture DAG view-model builder (8 live nodes incl. macro_body)
  const vm = lib.buildArchitectureViewModel(
    { locked: 6, fall_suspected: 1, valid_cells: 15000, macro_body: { enabled: true, active_bodies: 6 }, pipeline_stages: { decode_ms: 1.8, tracker_ms: 0.7, macro_ms: 0.4, env_ms: 0.2, preview_ms: 1.0, hr09_ms: 2.1, hr10_ms: 8.5, total_ms: 14.7 } },
    null,
    { enabled: true },
    { enabled: true, active_skeletons: 6 },
    { converged: true, counts: { total: 9400 } },
    { stage: "refined_plane" }
  );
  assert.strictEqual(vm.nodes.length, 8);
  assert.ok(vm.nodes.some((n) => n.id === "macro_body" && n.ms === 0.4));
  assert.strictEqual(vm.budgetMs, 100.0);
  assert.ok(vm.budgetPct > 14 && vm.budgetPct < 15.5);
  assert.strictEqual(vm.contracts.confirmed_enabled, false);
  assert.strictEqual(vm.contracts.camera_enters_algorithm, false);

  // 14. Macro-Body physical pose summary & tilt color grading
  assert.strictEqual(lib.tiltColorHex(12), 0x2ee59d);
  assert.strictEqual(lib.tiltColorHex(40), 0xffb84d);
  assert.strictEqual(lib.tiltColorHex(82), 0xff4d6d);
  assert.strictEqual(lib.macroPostureInfo("lying_low").shortLabel, "水平贴地");
  const mbEmpty = lib.summarizeMacroBody({ id: 1 });
  assert.strictEqual(mbEmpty.active, false);
  const mbFull = lib.summarizeMacroBody({
    id: 3,
    macro_body: {
      head_xyz: [2.5, 0.0, 0.22],
      torso_xyz: [2.1, 0.0, 0.18],
      base_xyz: [1.7, 0.0, 0.14],
      tilt_deg: 84.2,
      tilt_vel_dps: 95.0,
      posture_label: "lying_low",
      locked_height_m: 1.68,
      height_locked: true,
      height_ratio: 0.17,
      floor_contact_ratio: 0.88,
      elongation: 0.74,
      collapse_score: 0.91,
      fov_truncated: false,
    },
  });
  assert.strictEqual(mbFull.active, true);
  assert.strictEqual(mbFull.postureLabel, "lying_low");
  assert.strictEqual(mbFull.posture3Class, "low_on_floor");
  assert.strictEqual(mbFull.heightLocked, true);
  assert.ok(mbFull.tiltDeg > 80);

  // 15. P2: macro_body unified 3-class mapping, auto fallback, explicit selection, per-track consensus & zero prob leakage
  assert.strictEqual(lib.mapMacroPostureTo3Class("upright"), "upright");
  assert.strictEqual(lib.mapMacroPostureTo3Class("bend_forward"), "sit_squat_bend");
  assert.strictEqual(lib.mapMacroPostureTo3Class("sit_squat"), "sit_squat_bend");
  assert.strictEqual(lib.mapMacroPostureTo3Class("lying_low"), "low_on_floor");
  assert.strictEqual(lib.mapMacroPostureTo3Class("unknown"), null);
  assert.strictEqual(lib.mapMacroPostureTo3Class(null), null);

  // Track A: ML shadows active + macro_body active -> auto keeps ML priority, explicit macro_body switches cleanly
  const trackAll = {
    id: 1,
    fall_state: "UPRIGHT",
    hr09_posture_label: "upright",
    hr09_posture_confidence: 0.91,
    hr09_posture_probs: { upright: 0.91, sit_squat_bend: 0.08, low_on_floor: 0.01 },
    hr10_posture_label: "upright",
    hr10_posture_confidence: 0.88,
    hr10_posture_probs: { upright: 0.88, sit_squat_bend: 0.10, low_on_floor: 0.02 },
    macro_posture_label: "bend_forward",
    macro_collapse_score: 0.42,
    macro_body: {
      head_xyz: [2.0, 0, 1.1],
      torso_xyz: [2.0, 0, 0.7],
      base_xyz: [2.0, 0, 0.2],
      tilt_deg: 36.0,
      posture_label: "bend_forward",
      collapse_score: 0.42,
      observability_ok: true,
    },
  };
  const rAutoAll = lib.resolveSemanticDisplay(trackAll, "auto");
  assert.strictEqual(rAutoAll.primarySource, "hr09");
  assert.strictEqual(rAutoAll.primaryLabel, "upright");
  assert.strictEqual(rAutoAll.consensus, "agree");
  assert.strictEqual(rAutoAll.postureConsensus, "conflict"); // ML upright vs macro sit_squat_bend

  const rMacroExp = lib.resolveSemanticDisplay(trackAll, "macro_body");
  assert.strictEqual(rMacroExp.primarySource, "macro_body");
  assert.strictEqual(rMacroExp.primaryLabel, "sit_squat_bend");
  assert.strictEqual(rMacroExp.primaryConf, null);
  assert.strictEqual(rMacroExp.primaryProbs, null);
  assert.strictEqual(rMacroExp.primaryFallProb, null);
  assert.strictEqual(rMacroExp.macro.rawLabel, "bend_forward");
  assert.strictEqual(lib.resolveVoxelColorHex(trackAll, "semantic", 0.9, "macro_body"), 0xffb84d);

  // Track B: Both ML shadows off -> auto falls back to macro_body
  const trackMacroOnly = {
    id: 2,
    fall_state: "FALL_SUSPECTED",
    macro_posture_label: "lying_low",
    macro_collapse_score: 0.98,
    macro_body: {
      head_xyz: [2.5, 0, 0.2],
      torso_xyz: [2.0, 0, 0.18],
      base_xyz: [1.5, 0, 0.14],
      tilt_deg: 84.0,
      posture_label: "lying_low",
      collapse_score: 0.98,
      observability_ok: true,
    },
  };
  const rFallback = lib.resolveSemanticDisplay(trackMacroOnly, "auto");
  assert.strictEqual(rFallback.primarySource, "macro_body");
  assert.strictEqual(rFallback.primaryLabel, "low_on_floor");
  assert.strictEqual(rFallback.consensus, "macro_only");
  assert.strictEqual(rFallback.postureConsensus, "single_source");
  assert.strictEqual(rFallback.primaryProbs, null);
  assert.strictEqual(rFallback.primaryFallProb, null);
  assert.strictEqual(lib.resolveSemanticDisplay(trackMacroOnly, "hr10").primarySource, "geom");
  assert.strictEqual(lib.resolveSemanticDisplay(trackMacroOnly, "geom").primarySource, "geom");

  // Track C: MacroBody truncated (unknown) & ML shadows off -> both auto & macro_body fall back to geom
  const trackUnk = {
    id: 3,
    fall_state: "UPRIGHT",
    macro_posture_label: "unknown",
    macro_body: {
      head_xyz: [2.0, 0, 0.45],
      torso_xyz: [2.0, 0, 0.25],
      base_xyz: [2.0, 0, 0.08],
      tilt_deg: 20.0,
      posture_label: "unknown",
      observability_ok: false,
      observability_reason: "fov_progressive_loss",
      collapse_score: 0.0,
    },
  };
  assert.strictEqual(lib.resolveSemanticDisplay(trackUnk, "auto").primarySource, "geom");
  assert.strictEqual(lib.resolveSemanticDisplay(trackUnk, "macro_body").primarySource, "geom");
  assert.strictEqual(lib.summarizeMacroBody(trackUnk).observabilityOk, false);
  assert.strictEqual(lib.summarizeMacroBody(trackUnk).posture3Class, null);

  console.log("human_s3_lib.test.js: ALL 15 ASSERTION GROUPS PASSED");
}

run();
