# -*- coding: utf-8 -*-
"""HR-10 Phase 1: Train Route S2 (Full & No-Delta) and Run Complete S1 vs S2 Ablation.

Compares on the strictly disjoint held-out test split (54 clips / 2,592 frames,
unseen subjects/statures/pitches/viewpoints, 27 clips with unilateral occlusion):
  1. S1 (Pure Geometry + SkeletonMemoryBank)
  2. S2 (Raw, No-Memory)
  3. S2 (No-Delta, Raw) & S2 (No-Delta + Memory)  -- isolates delta-z / delta-r gain
  4. S2 (Full: Lite CNN+GRU + delta-z/delta-r + SkeletonMemoryBank)

Saves checkpoints to ML/models/hr10_skeleton/ and ablation JSON to
docs/evidence/2026-11-29_hr10_skeleton_memory/PHASE1_POSE_ABLATION.json.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys
import time

import numpy as np
import torch
from torch import nn

REPO_ROOT = Path(__file__).resolve().parents[2]
ML_SRC = Path(__file__).resolve().parent
if str(ML_SRC) not in sys.path:
    sys.path.insert(0, str(ML_SRC))

from hr10_skel15 import (  # noqa: E402
    ACTION9_CLASSES,
    ARM_INDICES,
    LEG_INDICES,
    LIMB_INDICES,
    SKEL15_BONES,
    SKEL15_NUM_BONES,
    SKEL15_NUM_JOINTS,
    TORSO_HEAD_INDICES,
    compute_bone_lengths,
)
from hr10_skeleton_memory import IndividualSkeletonState, SkeletonMemoryBank  # noqa: E402
from hr10_pose_s1_geom import GeometricSkeletonEstimatorS1  # noqa: E402
from hr10_pose_s2_net import (  # noqa: E402
    GRID_CH,
    GRID_H,
    GRID_W,
    SUMMARY_DIM,
    build_torch_s2_model,
    extract_s2_frame_features,
    local_body_to_world,
    world_to_local_body,
)

_BONE_P_IDX = [b[0] for b in SKEL15_BONES]
_BONE_C_IDX = [b[1] for b in SKEL15_BONES]


def load_sim_split(data_dir: Path, split: str) -> tuple[list[dict], dict]:
    meta = json.loads((data_dir / f"{split}_meta.json").read_text(encoding="utf-8"))
    with np.load(data_dir / f"{split}_clips.npz", allow_pickle=False) as d:
        arrays = {k: d[k].copy() for k in d.files}
    return meta, arrays


def precompute_clip_tensors(
    meta: list[dict],
    arrays: dict,
    *,
    include_deltas: bool = True,
    use_causal_height_memory: bool = True,
) -> dict:
    """Extract causal 48x48x7 feature maps, 18-dim summaries, local GT targets, and anchors."""
    n_clips = len(meta)
    n_frames = int(meta[0]["n_frames"])

    X_map = np.zeros((n_clips, n_frames, GRID_CH, GRID_H, GRID_W), dtype=np.float32)
    X_sum = np.zeros((n_clips, n_frames, SUMMARY_DIM), dtype=np.float32)
    Y_loc = np.zeros((n_clips, n_frames, SKEL15_NUM_JOINTS, 3), dtype=np.float32)
    Y_vis = np.zeros((n_clips, n_frames, SKEL15_NUM_JOINTS), dtype=np.float32)
    Y_world = np.zeros((n_clips, n_frames, SKEL15_NUM_JOINTS, 3), dtype=np.float32)
    occ_jmask = np.zeros((n_clips, n_frames, SKEL15_NUM_JOINTS), dtype=np.bool_)
    anchors = np.zeros((n_clips, n_frames, 6), dtype=np.float32)  # cx, cy, urx, ury, ulx, uly
    valid_mask = np.zeros((n_clips, n_frames), dtype=np.bool_)

    vox_pts = arrays["vox_points"]
    vox_offs = arrays["vox_offsets"]
    joints_gt = arrays["joints_gt"]
    vis_gt = arrays["joint_vis_gt"]
    occ_gt = arrays["occluded_joint_mask"]

    for ci, cm in enumerate(meta):
        f0 = int(cm["frame_start"])
        st_mem = IndividualSkeletonState(cm["clip_id"], default_height_m=1.70)
        prev_map5 = None
        prev_stats = None
        for fi in range(n_frames):
            gidx = f0 + fi
            pts = vox_pts[vox_offs[gidx] : vox_offs[gidx + 1]]
            j_w = joints_gt[gidx]
            Y_world[ci, fi] = j_w
            Y_vis[ci, fi] = vis_gt[gidx]
            occ_jmask[ci, fi] = occ_gt[gidx]
            if len(pts) < 5:
                prev_map5 = None
                prev_stats = None
                continue
            if use_causal_height_memory:
                st_mem.update_stature_from_points(pts)
                h_hint = st_mem.height_m
            else:
                h_hint = 1.70

            fmap, fsum, map5, stats, (cx, cy, u_r, u_lat) = extract_s2_frame_features(
                pts,
                prev_map5=prev_map5,
                prev_stats=prev_stats,
                height_hint_m=h_hint,
                include_deltas=include_deltas,
            )
            prev_map5 = map5
            prev_stats = stats
            X_map[ci, fi] = fmap
            X_sum[ci, fi] = fsum
            Y_loc[ci, fi] = world_to_local_body(j_w, cx, cy, u_r, u_lat)
            anchors[ci, fi] = [cx, cy, float(u_r[0]), float(u_r[1]), float(u_lat[0]), float(u_lat[1])]
            valid_mask[ci, fi] = True

    return {
        "X_map": X_map,
        "X_sum": X_sum,
        "Y_loc": Y_loc,
        "Y_vis": Y_vis,
        "Y_world": Y_world,
        "occ_jmask": occ_jmask,
        "anchors": anchors,
        "valid_mask": valid_mask,
    }


def _flip_lateral_augment(x_map: torch.Tensor, x_sum: torch.Tensor, y_loc: torch.Tensor, y_vis: torch.Tensor):
    """Exact horizontal mirror augmentation in sensor-centric frame (flips s_lat & L/R joints)."""
    # Flip width dim (last dim) of feature map & negate ch4 (dx_lat)
    xm = torch.flip(x_map, dims=[-1]).clone()
    xm[:, :, 4] = -xm[:, :, 4]
    xs = x_sum.clone()
    xs[:, :, 9] = -xs[:, :, 9]    # lean_lat
    xs[:, :, 17] = -xs[:, :, 17]  # dlat_step
    yl = y_loc.clone()
    yl[:, :, :, 0] = -yl[:, :, :, 0]  # negate s_lat
    yv = y_vis.clone()
    # Swap left/right joints (3,4,5 <-> 6,7,8) and (9,10,11 <-> 12,13,14)
    perm = [0, 1, 2, 6, 7, 8, 3, 4, 5, 12, 13, 14, 9, 10, 11]
    yl = yl[:, :, perm, :]
    yv = yv[:, :, perm]
    return xm, xs, yl, yv


def train_s2_model(
    tr_data: dict,
    va_data: dict,
    *,
    epochs: int = 36,
    batch_size: int = 12,
    lr: float = 2.5e-3,
    seed: int = 42,
    tag: str = "s2_full",
) -> tuple[nn.Module, dict]:
    """Train LiteSkeletonNetS2 on CPU with joint MPJPE + bone + velocity + visibility losses."""
    torch.manual_seed(seed)
    np.random.seed(seed)
    n_threads = min(12, max(4, (torch.get_num_threads() or 4)))
    torch.set_num_threads(n_threads)

    NetCls = build_torch_s2_model()
    model = NetCls()
    n_params = sum(p.numel() for p in model.parameters())

    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=epochs, eta_min=1.5e-4)

    # Slightly emphasize torso/head stability while training all 15 joints accurately
    j_weights = torch.tensor(
        [1.35, 1.35, 1.40, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.05, 1.05, 1.0, 1.05, 1.05, 1.0],
        dtype=torch.float32,
    ).reshape(1, 1, SKEL15_NUM_JOINTS)
    bce = nn.BCEWithLogitsLoss(reduction="none")

    X_map_tr = torch.from_numpy(tr_data["X_map"])
    X_sum_tr = torch.from_numpy(tr_data["X_sum"])
    Y_loc_tr = torch.from_numpy(tr_data["Y_loc"])
    Y_vis_tr = torch.from_numpy(tr_data["Y_vis"])
    M_tr = torch.from_numpy(tr_data["valid_mask"])

    X_map_va = torch.from_numpy(va_data["X_map"])
    X_sum_va = torch.from_numpy(va_data["X_sum"])
    Y_loc_va = torch.from_numpy(va_data["Y_loc"])
    M_va = torch.from_numpy(va_data["valid_mask"])

    n_clips = X_map_tr.shape[0]
    best_val_mm = 1e9
    best_state = None
    rng = np.random.default_rng(seed)
    t0 = time.perf_counter()

    for ep in range(1, epochs + 1):
        model.train()
        order = rng.permutation(n_clips)
        ep_loss = 0.0
        n_b = 0
        for s in range(0, n_clips, batch_size):
            idx = order[s : s + batch_size]
            xm = X_map_tr[idx]
            xs = X_sum_tr[idx]
            yl = Y_loc_tr[idx]
            yv = Y_vis_tr[idx]
            vm = M_tr[idx]

            # 50% lateral mirror augmentation
            if rng.random() < 0.5:
                xm, xs, yl, yv = _flip_lateral_augment(xm, xs, yl, yv)

            pred_j, pred_vis, _ = model(xm, xs)
            vm_f = vm.float().unsqueeze(-1)  # (B, T, 1)

            # 1) Weighted 3D joint Euclidean / Smooth-L1 loss
            diff = pred_j - yl
            dist_j = torch.sqrt(torch.sum(diff * diff, dim=-1) + 1e-6)  # (B, T, 15)
            loss_j = torch.sum(dist_j * j_weights * vm_f) / (torch.sum(vm_f) * SKEL15_NUM_JOINTS + 1e-6)

            # 2) Bone-length consistency loss
            pred_b = torch.sqrt(torch.sum((pred_j[:, :, _BONE_C_IDX] - pred_j[:, :, _BONE_P_IDX]) ** 2, dim=-1) + 1e-6)
            gt_b = torch.sqrt(torch.sum((yl[:, :, _BONE_C_IDX] - yl[:, :, _BONE_P_IDX]) ** 2, dim=-1) + 1e-6)
            loss_bone = torch.sum(torch.abs(pred_b - gt_b) * vm_f) / (torch.sum(vm_f) * SKEL15_NUM_BONES + 1e-6)

            # 3) Temporal velocity consistency loss
            vel_p = pred_j[:, 1:] - pred_j[:, :-1]
            vel_g = yl[:, 1:] - yl[:, :-1]
            vm_v = (vm[:, 1:] & vm[:, :-1]).float().unsqueeze(-1)
            loss_vel = torch.sum(torch.sqrt(torch.sum((vel_p - vel_g) ** 2, dim=-1) + 1e-6) * vm_v) / (torch.sum(vm_v) * SKEL15_NUM_JOINTS + 1e-6)

            # 4) Visibility BCE loss
            loss_vis = torch.sum(bce(pred_vis, yv) * vm_f) / (torch.sum(vm_f) * SKEL15_NUM_JOINTS + 1e-6)

            loss = loss_j + 0.35 * loss_bone + 0.30 * loss_vel + 0.12 * loss_vis
            opt.zero_grad()
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), 4.0)
            opt.step()
            ep_loss += float(loss.item())
            n_b += 1

        sched.step()

        # Validation MPJPE
        model.eval()
        with torch.no_grad():
            vp, _, _ = model(X_map_va, X_sum_va)
            vdist = torch.sqrt(torch.sum((vp - Y_loc_va) ** 2, dim=-1))
            val_mm = float(vdist[M_va].mean().item() * 1000.0)
        if val_mm < best_val_mm:
            best_val_mm = val_mm
            best_state = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
        if ep in (1, 10, 20, 30, epochs):
            print(f"[{tag}] ep {ep:02d}/{epochs} | loss={ep_loss/max(1,n_b):.4f} | val_mpjpe={val_mm:.1f}mm (best {best_val_mm:.1f}mm)", flush=True)

    assert best_state is not None
    model.load_state_dict(best_state)
    model.eval()
    return model, {
        "tag": tag,
        "params": int(n_params),
        "epochs": int(epochs),
        "best_val_mpjpe_mm": round(best_val_mm, 2),
        "train_elapsed_s": round(time.perf_counter() - t0, 2),
    }


def predict_s2_world_sequences(
    model: nn.Module,
    meta: list[dict],
    arrays: dict,
    data: dict,
    *,
    use_memory: bool = True,
    fps: float = 9.6,
) -> tuple[np.ndarray, np.ndarray, list[float]]:
    """Run causal S2 inference clip-by-clip (with or without SkeletonMemoryBank)."""
    model.eval()
    n_clips = len(meta)
    n_frames = int(meta[0]["n_frames"])
    preds_w = np.zeros((n_clips, n_frames, SKEL15_NUM_JOINTS, 3), dtype=np.float32)
    vis_out = np.zeros((n_clips, n_frames, SKEL15_NUM_JOINTS), dtype=np.float32)
    step_ms = []

    vox_pts = arrays["vox_points"]
    vox_offs = arrays["vox_offsets"]
    dt = 1.0 / fps

    with torch.no_grad():
        for ci, cm in enumerate(meta):
            f0 = int(cm["frame_start"])
            mem = SkeletonMemoryBank(default_height_m=1.70)
            h_prev = torch.zeros((1, model.hidden_dim), dtype=torch.float32)
            for fi in range(n_frames):
                gidx = f0 + fi
                pts = vox_pts[vox_offs[gidx] : vox_offs[gidx + 1]]
                if not data["valid_mask"][ci, fi] or len(pts) < 5:
                    h_prev = torch.zeros((1, model.hidden_dim), dtype=torch.float32)
                    continue
                t0 = time.perf_counter()
                xm = torch.from_numpy(data["X_map"][ci, fi : fi + 1])
                xs = torch.from_numpy(data["X_sum"][ci, fi : fi + 1])
                j_loc_t, v_prob_t, h_prev = model.forward_step(xm, xs, h_prev)
                j_loc = j_loc_t[0].numpy()
                v_prob = v_prob_t[0].numpy()

                cx, cy, urx, ury, ulx, uly = data["anchors"][ci, fi]
                j_w = local_body_to_world(
                    j_loc,
                    float(cx),
                    float(cy),
                    np.array([urx, ury], dtype=np.float32),
                    np.array([ulx, uly], dtype=np.float32),
                )
                if use_memory:
                    res = mem.refine(
                        cm["clip_id"],
                        j_w,
                        pts,
                        fi * dt,
                        raw_vis=v_prob,
                        observed=True,
                        enable_bone_lock=True,
                        enable_temporal_filter=True,
                        enable_flip_guard=True,
                    )
                    preds_w[ci, fi] = res["joints_3d"].astype(np.float32)
                    vis_out[ci, fi] = res["joint_vis"].astype(np.float32)
                else:
                    preds_w[ci, fi] = j_w.astype(np.float32)
                    vis_out[ci, fi] = v_prob.astype(np.float32)
                step_ms.append((time.perf_counter() - t0) * 1000.0)

    return preds_w, vis_out, step_ms


def predict_s1_world_sequences(meta: list[dict], arrays: dict, fps: float = 9.6) -> tuple[np.ndarray, np.ndarray, list[float]]:
    """Run causal S1 (pure geometric kinematics + SkeletonMemoryBank) clip-by-clip."""
    n_clips = len(meta)
    n_frames = int(meta[0]["n_frames"])
    preds_w = np.zeros((n_clips, n_frames, SKEL15_NUM_JOINTS, 3), dtype=np.float32)
    vis_out = np.zeros((n_clips, n_frames, SKEL15_NUM_JOINTS), dtype=np.float32)
    step_ms = []

    vox_pts = arrays["vox_points"]
    vox_offs = arrays["vox_offsets"]
    dt = 1.0 / fps

    for ci, cm in enumerate(meta):
        f0 = int(cm["frame_start"])
        est = GeometricSkeletonEstimatorS1(default_height_m=1.70)
        for fi in range(n_frames):
            gidx = f0 + fi
            pts = vox_pts[vox_offs[gidx] : vox_offs[gidx + 1]]
            if len(pts) < 10:
                est.step_track(cm["clip_id"], None, fi * dt, observed=False)
                continue
            t0 = time.perf_counter()
            res = est.step_track(cm["clip_id"], pts, fi * dt, observed=True)
            step_ms.append((time.perf_counter() - t0) * 1000.0)
            if res is not None:
                preds_w[ci, fi] = res["joints_3d"].astype(np.float32)
                vis_out[ci, fi] = res["joint_vis"].astype(np.float32)

    return preds_w, vis_out, step_ms


def evaluate_predictions(
    preds_w: np.ndarray,
    gt_w: np.ndarray,
    valid_mask: np.ndarray,
    occ_jmask: np.ndarray,
    meta: list[dict],
    step_ms: list[float],
    fps: float = 9.6,
) -> dict:
    """Compute comprehensive Phase 1.3 metrics on held-out test split."""
    dt = 1.0 / fps
    err_m = np.linalg.norm(preds_w - gt_w, axis=-1)  # (C, T, 15)

    v_err = err_m[valid_mask]  # (N_valid, 15)
    overall_mm = float(np.mean(v_err) * 1000.0)
    torso_mm = float(np.mean(v_err[:, list(TORSO_HEAD_INDICES)]) * 1000.0)
    limbs_mm = float(np.mean(v_err[:, list(LIMB_INDICES)]) * 1000.0)
    arms_mm = float(np.mean(v_err[:, list(ARM_INDICES)]) * 1000.0)
    legs_mm = float(np.mean(v_err[:, list(LEG_INDICES)]) * 1000.0)

    # Bone-length violation vs true subject bone lengths (>5% rel error) and frame-to-frame bone stability
    viol_gt_list = []
    rel_err_gt_list = []
    floor_pen_cnt = 0
    floor_tot_cnt = 0
    jitter_vals = []
    occ_joint_errs = []
    occ_frame_errs = []
    non_occ_frame_errs = []
    per_action_errs = {a: [] for a in ACTION9_CLASSES}

    for ci, cm in enumerate(meta):
        bones_gt = np.asarray(cm["bone_lengths_gt"], dtype=np.float64)
        vm_c = valid_mask[ci]
        if not np.any(vm_c):
            continue
        p_c = preds_w[ci, vm_c]
        b_pred = compute_bone_lengths(p_c)  # (Tv, 14)
        rel_e = np.abs(b_pred - bones_gt[None, :]) / np.maximum(bones_gt[None, :], 1e-6)
        viol_gt_list.append(rel_e > 0.05)
        rel_err_gt_list.append(rel_e)

        floor_pen_cnt += int(np.sum(p_c[:, :, 2] < 0.0))
        floor_tot_cnt += int(p_c.shape[0] * SKEL15_NUM_JOINTS)

        # Inter-frame acceleration jitter (m/s^2) on consecutive valid triplets
        for fi in range(1, preds_w.shape[1] - 1):
            if vm_c[fi - 1] and vm_c[fi] and vm_c[fi + 1]:
                acc = (preds_w[ci, fi + 1] - 2.0 * preds_w[ci, fi] + preds_w[ci, fi - 1]) / (dt * dt)
                jitter_vals.append(float(np.mean(np.linalg.norm(acc, axis=-1))))

        # Unilateral occlusion metrics
        occ_f = cm.get("occ_frames")
        for fi in range(preds_w.shape[1]):
            if not vm_c[fi]:
                continue
            per_action_errs[cm["action"]].append(float(np.mean(err_m[ci, fi]) * 1000.0))
            in_occ_seg = bool(occ_f is not None and occ_f[0] <= fi <= occ_f[1])
            if in_occ_seg:
                occ_frame_errs.append(float(np.mean(err_m[ci, fi]) * 1000.0))
                om = occ_jmask[ci, fi]
                if np.any(om):
                    occ_joint_errs.extend((err_m[ci, fi, om] * 1000.0).tolist())
            else:
                non_occ_frame_errs.append(float(np.mean(err_m[ci, fi]) * 1000.0))

    viol_cat = np.vstack(viol_gt_list)
    rel_cat = np.vstack(rel_err_gt_list)

    # Also compute within-clip bone length CV (stability of skeleton lengths across actions)
    cv_list = []
    for ci in range(len(meta)):
        vm_c = valid_mask[ci]
        if int(vm_c.sum()) >= 5:
            b_pred = compute_bone_lengths(preds_w[ci, vm_c])
            cv_list.append(float(np.mean(np.std(b_pred, axis=0) / np.maximum(np.mean(b_pred, axis=0), 1e-6))))

    return {
        "mpjpe_mm": round(overall_mm, 2),
        "torso_head_pelvis_mpjpe_mm": round(torso_mm, 2),
        "limbs_mpjpe_mm": round(limbs_mm, 2),
        "arms_mpjpe_mm": round(arms_mm, 2),
        "legs_mpjpe_mm": round(legs_mm, 2),
        "bone_length_rel_err_pct": round(float(np.mean(rel_cat) * 100.0), 2),
        "bone_length_violation_rate_gt5pct": round(float(np.mean(viol_cat)), 4),
        "bone_length_temporal_cv_pct": round(float(np.mean(cv_list) * 100.0), 3) if cv_list else None,
        "floor_penetration_rate": round(floor_pen_cnt / max(1, floor_tot_cnt), 5),
        "accel_jitter_mps2": round(float(np.mean(jitter_vals)), 3) if jitter_vals else None,
        "unilateral_occ_occluded_joints_mpjpe_mm": round(float(np.mean(occ_joint_errs)), 2) if occ_joint_errs else None,
        "unilateral_occ_segment_all_joints_mpjpe_mm": round(float(np.mean(occ_frame_errs)), 2) if occ_frame_errs else None,
        "non_occ_frames_mpjpe_mm": round(float(np.mean(non_occ_frame_errs)), 2) if non_occ_frame_errs else None,
        "per_action_mpjpe_mm": {a: round(float(np.mean(v)), 2) for a, v in per_action_errs.items() if v},
        "pc_step_ms_p50": round(float(np.percentile(step_ms, 50)), 3) if step_ms else None,
        "pc_step_ms_p95": round(float(np.percentile(step_ms, 95)), 3) if step_ms else None,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", type=Path, default=REPO_ROOT / "ML" / "data" / "hr10_skeleton")
    ap.add_argument("--models-dir", type=Path, default=REPO_ROOT / "ML" / "models" / "hr10_skeleton")
    ap.add_argument("--evidence-dir", type=Path, default=REPO_ROOT / "docs" / "evidence" / "2026-11-29_hr10_skeleton_memory")
    ap.add_argument("--epochs", type=int, default=36)
    ap.add_argument("--eval-only", action="store_true")
    args = ap.parse_args()

    t_all = time.perf_counter()
    args.models_dir.mkdir(parents=True, exist_ok=True)
    args.evidence_dir.mkdir(parents=True, exist_ok=True)

    tr_meta, tr_arr = load_sim_split(args.data_dir, "train")
    va_meta, va_arr = load_sim_split(args.data_dir, "val")
    te_meta, te_arr = load_sim_split(args.data_dir, "test")

    print("[Phase 1] Precomputing causal 48x48x7 feature maps (with delta-z/delta-r)...", flush=True)
    tr_full = precompute_clip_tensors(tr_meta, tr_arr, include_deltas=True, use_causal_height_memory=True)
    va_full = precompute_clip_tensors(va_meta, va_arr, include_deltas=True, use_causal_height_memory=True)
    te_full = precompute_clip_tensors(te_meta, te_arr, include_deltas=True, use_causal_height_memory=True)
    # Also prepare raw-no-memory test inputs (no stature hint)
    te_raw_nomem = precompute_clip_tensors(te_meta, te_arr, include_deltas=True, use_causal_height_memory=False)

    print("[Phase 1] Precomputing ablation inputs (no delta-z/delta-r channels)...", flush=True)
    tr_nodelta = precompute_clip_tensors(tr_meta, tr_arr, include_deltas=False, use_causal_height_memory=True)
    va_nodelta = precompute_clip_tensors(va_meta, va_arr, include_deltas=False, use_causal_height_memory=True)
    te_nodelta = precompute_clip_tensors(te_meta, te_arr, include_deltas=False, use_causal_height_memory=True)

    # 1) Train or load S2 Full (with delta-z/delta-r)
    if args.eval_only and (args.models_dir / "s2_pose_full.pt").is_file() and (args.models_dir / "s2_pose_nodelta.pt").is_file():
        NetCls = build_torch_s2_model()
        ck_f = torch.load(args.models_dir / "s2_pose_full.pt", map_location="cpu", weights_only=False)
        model_full = NetCls()
        model_full.load_state_dict(ck_f["state_dict"])
        model_full.eval()
        info_full = ck_f["info"]

        ck_n = torch.load(args.models_dir / "s2_pose_nodelta.pt", map_location="cpu", weights_only=False)
        model_nodelta = NetCls()
        model_nodelta.load_state_dict(ck_n["state_dict"])
        model_nodelta.eval()
        info_nodelta = ck_n["info"]
        print("[Phase 1] Loaded existing checkpoints for eval-only ablation.", flush=True)
    else:
        model_full, info_full = train_s2_model(tr_full, va_full, epochs=args.epochs, seed=42, tag="S2_full")
        torch.save(
            {"state_dict": model_full.state_dict(), "info": info_full, "include_deltas": True},
            args.models_dir / "s2_pose_full.pt",
        )

        # 2) Train S2 No-Delta (without delta-z/delta-r)
        model_nodelta, info_nodelta = train_s2_model(tr_nodelta, va_nodelta, epochs=args.epochs, seed=42, tag="S2_nodelta")
        torch.save(
            {"state_dict": model_nodelta.state_dict(), "info": info_nodelta, "include_deltas": False},
            args.models_dir / "s2_pose_nodelta.pt",
        )

    # 3) Evaluate all routes on strictly held-out test split (54 clips / 2,592 frames)
    print("[Phase 1] Evaluating S1 (Pure Geometry + Memory) on held-out test split...", flush=True)
    s1_pred, s1_vis, s1_ms = predict_s1_world_sequences(te_meta, te_arr)
    m_s1 = evaluate_predictions(s1_pred, te_full["Y_world"], te_full["valid_mask"], te_full["occ_jmask"], te_meta, s1_ms)

    print("[Phase 1] Evaluating S2 variants on held-out test split...", flush=True)
    s2_nomem_pred, s2_nomem_vis, s2_nomem_ms = predict_s2_world_sequences(model_full, te_meta, te_arr, te_raw_nomem, use_memory=False)
    m_s2_nomem = evaluate_predictions(s2_nomem_pred, te_full["Y_world"], te_full["valid_mask"], te_full["occ_jmask"], te_meta, s2_nomem_ms)

    s2_nodelta_raw_pred, _, s2_nd_raw_ms = predict_s2_world_sequences(model_nodelta, te_meta, te_arr, te_nodelta, use_memory=False)
    m_s2_nodelta_raw = evaluate_predictions(s2_nodelta_raw_pred, te_full["Y_world"], te_full["valid_mask"], te_full["occ_jmask"], te_meta, s2_nd_raw_ms)

    s2_nodelta_mem_pred, _, s2_nd_mem_ms = predict_s2_world_sequences(model_nodelta, te_meta, te_arr, te_nodelta, use_memory=True)
    m_s2_nodelta_mem = evaluate_predictions(s2_nodelta_mem_pred, te_full["Y_world"], te_full["valid_mask"], te_full["occ_jmask"], te_meta, s2_nd_mem_ms)

    s2_full_mem_pred, s2_full_mem_vis, s2_full_ms = predict_s2_world_sequences(model_full, te_meta, te_arr, te_full, use_memory=True)
    m_s2_full_mem = evaluate_predictions(s2_full_mem_pred, te_full["Y_world"], te_full["valid_mask"], te_full["occ_jmask"], te_meta, s2_full_ms)

    # Also cache causal S2+Memory predictions on train/val/test for Phase 2 action classifier training
    print("[Phase 1] Generating causal S2+Memory skeleton caches for Phase 2...", flush=True)
    tr_pred, tr_vis, _ = predict_s2_world_sequences(model_full, tr_meta, tr_arr, tr_full, use_memory=True)
    va_pred, va_vis, _ = predict_s2_world_sequences(model_full, va_meta, va_arr, va_full, use_memory=True)
    np.savez_compressed(
        args.data_dir / "phase1_s2_pred_splits.npz",
        train_joints=tr_pred,
        train_vis=tr_vis,
        train_valid=tr_full["valid_mask"],
        val_joints=va_pred,
        val_vis=va_vis,
        val_valid=va_full["valid_mask"],
        test_joints=s2_full_mem_pred,
        test_vis=s2_full_mem_vis,
        test_valid=te_full["valid_mask"],
        test_s1_joints=s1_pred,
        test_s1_vis=s1_vis,
    )

    ablation_report = {
        "schema": "hr10_phase1_pose_ablation_v1",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_s": round(time.perf_counter() - t_all, 2),
        "test_split": {
            "clips": len(te_meta),
            "frames": int(te_full["valid_mask"].shape[0] * te_full["valid_mask"].shape[1]),
            "valid_frames": int(te_full["valid_mask"].sum()),
            "unseen_subjects": sorted({c["subject_id"] for c in te_meta}),
            "unseen_heights_m": sorted({c["height_m"] for c in te_meta}),
            "clips_with_unilateral_occlusion": sum(1 for c in te_meta if c["has_unilateral_occlusion"]),
        },
        "training_info": {
            "s2_full": info_full,
            "s2_nodelta": info_nodelta,
        },
        "ablation_results": {
            "S1_geom_plus_memory": m_s1,
            "S2_raw_no_memory": m_s2_nomem,
            "S2_nodelta_raw": m_s2_nodelta_raw,
            "S2_nodelta_plus_memory": m_s2_nodelta_mem,
            "S2_full_plus_memory": m_s2_full_mem,
        },
        "delta_and_memory_gains": {
            "memory_gain_mpjpe_mm": round(m_s2_nomem["mpjpe_mm"] - m_s2_full_mem["mpjpe_mm"], 2),
            "memory_gain_bone_viol_delta": round(m_s2_nomem["bone_length_violation_rate_gt5pct"] - m_s2_full_mem["bone_length_violation_rate_gt5pct"], 4),
            "memory_gain_jitter_mps2": round((m_s2_nomem["accel_jitter_mps2"] or 0.0) - (m_s2_full_mem["accel_jitter_mps2"] or 0.0), 3),
            "memory_gain_occ_joints_mpjpe_mm": round((m_s2_nomem["unilateral_occ_occluded_joints_mpjpe_mm"] or 0.0) - (m_s2_full_mem["unilateral_occ_occluded_joints_mpjpe_mm"] or 0.0), 2),
            "delta_channel_gain_with_memory_mpjpe_mm": round(m_s2_nodelta_mem["mpjpe_mm"] - m_s2_full_mem["mpjpe_mm"], 2),
            "delta_channel_gain_raw_mpjpe_mm": round(m_s2_nodelta_raw["mpjpe_mm"] - m_s2_nomem["mpjpe_mm"], 2),
        },
        "semantic_honesty": {
            "sim_mpjpe_is_synthetic_only": True,
            "real_human_mpjpe_mm": "UNKNOWN",
            "rk3588_board_latency_ms": "UNKNOWN",
        },
    }

    out_json = args.evidence_dir / "PHASE1_POSE_ABLATION.json"
    out_json.write_text(json.dumps(ablation_report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== Phase 1 Held-Out Test Split Ablation Summary ===", flush=True)
    for name, res in ablation_report["ablation_results"].items():
        print(
            f"  {name:24s} | MPJPE={res['mpjpe_mm']:6.1f}mm (torso={res['torso_head_pelvis_mpjpe_mm']:5.1f}, limbs={res['limbs_mpjpe_mm']:5.1f}) "
            f"| bone_viol={res['bone_length_violation_rate_gt5pct']:.3f} | jitter={res['accel_jitter_mps2']:5.2f} "
            f"| occ_j={res['unilateral_occ_occluded_joints_mpjpe_mm']}mm | p50={res['pc_step_ms_p50']}ms",
            flush=True,
        )
    print(f"Wrote -> {out_json}", flush=True)


if __name__ == "__main__":
    main()
