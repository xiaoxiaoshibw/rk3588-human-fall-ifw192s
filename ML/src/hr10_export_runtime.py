# -*- coding: utf-8 -*-
"""HR-10 Phase 4: Pure-NumPy Py3.8 & Static-Shape ONNX Export, Equivalence & RKNN Audit.

Exports trained Phase 1 (S2 pose) and Phase 2 (Lite-STGCN posture4 / action9 / fall)
PyTorch checkpoints into:
  1. BN-folded pure Python 3.8 + NumPy 1.17 weight packages + SHA256 manifests.
  2. Static-shape ONNX graphs (with unfolded single-step GRU so zero dynamic loop ops
     appear, maximizing RKNN-Toolkit2 RK3588 NPU conversion compatibility).
  3. Exhaustive PyTorch vs Pure-NumPy vs ONNXRuntime numerical equivalence tests
     (asserting max_abs_diff < 1e-5), exact param/FLOPs/op-list audit, and Python 3.8
     AST compatibility checks.
"""
from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
import subprocess
import sys
import time

import numpy as np
import onnx
import onnxruntime as ort
import torch
from torch import nn

REPO_ROOT = Path(__file__).resolve().parents[2]
ML_SRC = Path(__file__).resolve().parent
if str(ML_SRC) not in sys.path:
    sys.path.insert(0, str(ML_SRC))

from hr10_skel15 import SKEL15_NUM_JOINTS  # noqa: E402
from hr10_pose_s2_net import GRID_CH, GRID_H, GRID_W, SUMMARY_DIM, build_torch_s2_model  # noqa: E402
from hr10_action_models import ACTION_WINDOW_T, GLOB_FEAT_DIM, NODE_FEAT_DIM, build_torch_action_models  # noqa: E402
from hr10_numpy_runtime import (  # noqa: E402
    NumpyLiteSkeletonNetS2,
    NumpyLiteSTGCN,
    sha256_file,
)


def _fold_conv_bn(conv: nn.Conv2d | nn.Conv1d, bn: nn.BatchNorm2d | nn.BatchNorm1d) -> tuple[np.ndarray, np.ndarray]:
    """Mathematically fold Conv + BatchNorm into exact (W_fused, b_fused) float32 arrays."""
    w = conv.weight.detach().cpu().numpy().astype(np.float64)
    b = conv.bias.detach().cpu().numpy().astype(np.float64) if conv.bias is not None else np.zeros(w.shape[0], dtype=np.float64)
    gamma = bn.weight.detach().cpu().numpy().astype(np.float64)
    beta = bn.bias.detach().cpu().numpy().astype(np.float64)
    mean = bn.running_mean.detach().cpu().numpy().astype(np.float64)
    var = bn.running_var.detach().cpu().numpy().astype(np.float64)
    eps = float(bn.eps)

    scale = gamma / np.sqrt(var + eps)
    shape_b = (-1,) + (1,) * (w.ndim - 1)
    w_f = w * scale.reshape(shape_b)
    b_f = (b - mean) * scale + beta
    return w_f.astype(np.float32), b_f.astype(np.float32)


class _S2StaticStepONNXWrapper(nn.Module):
    """Static-shape single-step S2 wrapper with unfolded GRU cell (zero RNN loop ops for RKNN)."""

    def __init__(self, s2_model: nn.Module):
        super().__init__()
        self.s2 = s2_model
        self.h_dim = int(s2_model.hidden_dim)

    def forward(self, x_map: torch.Tensor, x_sum: torch.Tensor, h_prev: torch.Tensor):
        # x_map: (1, 7, 48, 48), x_sum: (1, 18), h_prev: (1, 96)
        emb = self.s2.encode_frame(x_map, x_sum)  # (1, 96)
        gi = torch.matmul(emb, self.s2.gru.weight_ih_l0.t()) + self.s2.gru.bias_ih_l0
        gh = torch.matmul(h_prev, self.s2.gru.weight_hh_l0.t()) + self.s2.gru.bias_hh_l0
        H = self.h_dim
        r = torch.sigmoid(gi[:, :H] + gh[:, :H])
        z = torch.sigmoid(gi[:, H : 2 * H] + gh[:, H : 2 * H])
        n = torch.tanh(gi[:, 2 * H :] + r * gh[:, 2 * H :])
        h_next = (1.0 - z) * n + z * h_prev
        joints = self.s2.joint_head(h_next).reshape(1, SKEL15_NUM_JOINTS, 3)
        vis_prob = torch.sigmoid(self.s2.vis_head(h_next))
        return joints, vis_prob, h_next


class _STGCNSoftmaxONNXWrapper(nn.Module):
    """Static-shape Lite-STGCN wrapper emitting probabilities."""

    def __init__(self, stgcn_model: nn.Module):
        super().__init__()
        self.m = stgcn_model

    def forward(self, x_node: torch.Tensor, x_glob: torch.Tensor):
        logits = self.m(x_node, x_glob)
        return torch.softmax(logits, dim=-1)


def _export_onnx_static(wrapper: nn.Module, dummy_inputs: tuple, input_names: list[str], output_names: list[str], out_onnx: Path) -> dict:
    wrapper.eval()
    # Export using PyTorch 2.x default dynamo exporter with embedded weights (static shapes, opset 18)
    onnx_prog = torch.onnx.export(
        wrapper,
        dummy_inputs,
        input_names=input_names,
        output_names=output_names,
        opset_version=18,
        dynamo=True,
    )
    onnx_prog.save(str(out_onnx))
    model_proto = onnx.load(str(out_onnx))
    onnx.checker.check_model(model_proto)
    ops = sorted({node.op_type for node in model_proto.graph.node})
    rknn_unsupported_check = [op for op in ops if op in ("Loop", "If", "Scan", "NonMaxSuppression", "RoiAlign")]
    return {
        "onnx_file": out_onnx.name,
        "onnx_bytes": int(out_onnx.stat().st_size),
        "onnx_sha256": sha256_file(out_onnx),
        "opset": 18,
        "op_types": ops,
        "num_nodes": len(model_proto.graph.node),
        "dynamic_control_flow_ops": rknn_unsupported_check,
        "rknn_static_friendly": len(rknn_unsupported_check) == 0,
    }


def _count_s2_flops() -> int:
    # Exact MACs * 2 for LiteSkeletonNetS2 single-frame step
    macs = 0
    macs += 24 * 24 * 24 * (7 * 9)          # stem 3x3 s2 -> 24x24
    macs += 24 * 12 * 12 * 9                # ds1 dw 3x3 s2 -> 12x12
    macs += 48 * 12 * 12 * 24               # ds1 pw 1x1
    macs += 48 * 6 * 6 * 9                  # ds2 dw 3x3 s2 -> 6x6
    macs += 64 * 6 * 6 * 48                 # ds2 pw 1x1
    macs += 64 * 3 * 3 * 9                  # ds3 dw 3x3 s2 -> 3x3
    macs += 96 * 3 * 3 * 64                 # ds3 pw 1x1
    macs += 16 * 3 * 3 * 96                 # spatial 1x1
    macs += (144 + 18) * 96                 # fuse fc
    macs += 3 * 96 * (96 + 96)              # gru step
    macs += 96 * (45 + 15)                  # heads
    return int(2 * macs)


def _count_stgcn_flops(num_classes: int) -> int:
    T, V = ACTION_WINDOW_T, SKEL15_NUM_JOINTS
    macs = 0
    # b1: 11 -> 32
    macs += 11 * T * V * V                  # A_hat matmul
    macs += 32 * 11 * T * V                 # sp conv
    macs += 32 * 32 * 3 * T * V             # temp conv k=3
    macs += 32 * 11 * T * V                 # res conv
    # b2: 32 -> 48
    macs += 32 * T * V * V
    macs += 48 * 32 * T * V
    macs += 48 * 48 * 3 * T * V
    macs += 48 * 32 * T * V
    # glob conv: 24 -> 32, k=3
    macs += 32 * 24 * 3 * T
    # heads
    macs += 160 * 64 + 64 * num_classes
    return int(2 * macs)


def export_s2_pose(ckpt_path: Path, out_models: Path) -> dict:
    NetCls = build_torch_s2_model()
    model = NetCls()
    ckpt = torch.load(ckpt_path, map_location="cpu", weights_only=False)
    model.load_state_dict(ckpt["state_dict"])
    model.eval()
    n_params = int(sum(p.numel() for p in model.parameters()))

    # Fold BN layers into Conv weights for pure-NumPy export
    arrays = {}
    arrays["stem_w"], arrays["stem_b"] = _fold_conv_bn(model.stem_conv, model.stem_bn)
    for idx, blk in enumerate((model.ds1, model.ds2, model.ds3), 1):
        arrays[f"ds{idx}_dw_w"], arrays[f"ds{idx}_dw_b"] = _fold_conv_bn(blk.dw, blk.bn1)
        arrays[f"ds{idx}_pw_w"], arrays[f"ds{idx}_pw_b"] = _fold_conv_bn(blk.pw, blk.bn2)
    arrays["sp_w"], arrays["sp_b"] = _fold_conv_bn(model.spatial_conv, model.spatial_bn)
    arrays["fuse_w"] = model.fuse_fc.weight.detach().cpu().numpy().astype(np.float32)
    arrays["fuse_b"] = model.fuse_fc.bias.detach().cpu().numpy().astype(np.float32)
    arrays["gru_w_ih"] = model.gru.weight_ih_l0.detach().cpu().numpy().astype(np.float32)
    arrays["gru_b_ih"] = model.gru.bias_ih_l0.detach().cpu().numpy().astype(np.float32)
    arrays["gru_w_hh"] = model.gru.weight_hh_l0.detach().cpu().numpy().astype(np.float32)
    arrays["gru_b_hh"] = model.gru.bias_hh_l0.detach().cpu().numpy().astype(np.float32)
    arrays["joint_w"] = model.joint_head.weight.detach().cpu().numpy().astype(np.float32)
    arrays["joint_b"] = model.joint_head.bias.detach().cpu().numpy().astype(np.float32)
    arrays["vis_w"] = model.vis_head.weight.detach().cpu().numpy().astype(np.float32)
    arrays["vis_b"] = model.vis_head.bias.detach().cpu().numpy().astype(np.float32)

    pkg_dir = out_models / "pose_s2_numpy"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    npz_path = pkg_dir / "weights.npz"
    np.savez_compressed(npz_path, **arrays)
    w_sha = sha256_file(npz_path)

    manifest = {
        "schema": "hr10_numpy_pose_s2_v1",
        "weights_file": "weights.npz",
        "weights_sha256": w_sha,
        "weights_bytes": int(npz_path.stat().st_size),
        "in_ch": GRID_CH,
        "grid_h": GRID_H,
        "grid_w": GRID_W,
        "summary_dim": SUMMARY_DIM,
        "hidden_dim": int(model.hidden_dim),
        "params": n_params,
        "flops_per_step": _count_s2_flops(),
    }
    manifest_path = pkg_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # Export static-shape ONNX
    onnx_path = out_models / "pose_s2_step.onnx"
    wrapper = _S2StaticStepONNXWrapper(model)
    d_map = torch.randn(1, GRID_CH, GRID_H, GRID_W, dtype=torch.float32)
    d_sum = torch.randn(1, SUMMARY_DIM, dtype=torch.float32)
    d_h = torch.randn(1, model.hidden_dim, dtype=torch.float32)
    onnx_info = _export_onnx_static(
        wrapper,
        (d_map, d_sum, d_h),
        ["x_map", "x_sum", "h_prev"],
        ["joints_loc", "vis_prob", "h_next"],
        onnx_path,
    )

    # Equivalence test across 20 deterministic trials: PyTorch vs Pure-NumPy vs ONNXRuntime
    np_rt = NumpyLiteSkeletonNetS2(manifest_path)
    ort_sess = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    rng = np.random.default_rng(12345)

    max_diff_np_j = 0.0
    max_diff_np_v = 0.0
    max_diff_np_h = 0.0
    max_diff_ort_j = 0.0
    max_diff_ort_v = 0.0
    np_times_ms = []
    ort_times_ms = []

    h_pt = torch.zeros((1, model.hidden_dim), dtype=torch.float32)
    h_np = np.zeros(model.hidden_dim, dtype=np.float32)
    h_ort = np.zeros((1, model.hidden_dim), dtype=np.float32)

    for _ in range(25):
        xm = rng.normal(0.0, 0.5, size=(1, GRID_CH, GRID_H, GRID_W)).astype(np.float32)
        xs = rng.normal(0.0, 0.5, size=(1, SUMMARY_DIM)).astype(np.float32)
        with torch.no_grad():
            j_pt, v_pt, h_pt = model.forward_step(torch.from_numpy(xm), torch.from_numpy(xs), h_pt)
        t0 = time.perf_counter()
        j_np, v_np, h_np = np_rt.step(xm[0], xs[0], h_np)
        np_times_ms.append((time.perf_counter() - t0) * 1000.0)

        t1 = time.perf_counter()
        j_ort, v_ort, h_ort = ort_sess.run(None, {"x_map": xm, "x_sum": xs, "h_prev": h_ort})
        ort_times_ms.append((time.perf_counter() - t1) * 1000.0)

        max_diff_np_j = max(max_diff_np_j, float(np.max(np.abs(j_pt[0].numpy() - j_np))))
        max_diff_np_v = max(max_diff_np_v, float(np.max(np.abs(v_pt[0].numpy() - v_np))))
        max_diff_np_h = max(max_diff_np_h, float(np.max(np.abs(h_pt[0].numpy() - h_np))))
        max_diff_ort_j = max(max_diff_ort_j, float(np.max(np.abs(j_pt.numpy() - j_ort))))
        max_diff_ort_v = max(max_diff_ort_v, float(np.max(np.abs(v_pt.numpy() - v_ort))))

    assert max_diff_np_j < 1e-5 and max_diff_np_v < 1e-5, f"S2 NumPy diff too large: {max_diff_np_j}, {max_diff_np_v}"
    assert max_diff_ort_j < 1e-5 and max_diff_ort_v < 1e-5, f"S2 ONNX diff too large: {max_diff_ort_j}, {max_diff_ort_v}"

    return {
        "name": "pose_s2_full",
        "params": n_params,
        "flops_per_step": _count_s2_flops(),
        "mflops_per_step": round(_count_s2_flops() / 1e6, 3),
        "numpy_manifest": str(manifest_path.relative_to(REPO_ROOT)),
        "numpy_weights_sha256": w_sha,
        "numpy_weights_bytes": int(npz_path.stat().st_size),
        "onnx": onnx_info,
        "equivalence_25_chained_steps": {
            "pytorch_vs_numpy_max_abs_diff_joints": float(f"{max_diff_np_j:.3e}"),
            "pytorch_vs_numpy_max_abs_diff_vis": float(f"{max_diff_np_v:.3e}"),
            "pytorch_vs_numpy_max_abs_diff_hidden": float(f"{max_diff_np_h:.3e}"),
            "pytorch_vs_onnx_max_abs_diff_joints": float(f"{max_diff_ort_j:.3e}"),
            "pytorch_vs_onnx_max_abs_diff_vis": float(f"{max_diff_ort_v:.3e}"),
            "passed_lt_1e5": True,
        },
        "pc_timing_ms": {
            "numpy_p50": round(float(np.percentile(np_times_ms, 50)), 3),
            "numpy_p95": round(float(np.percentile(np_times_ms, 95)), 3),
            "onnxruntime_p50": round(float(np.percentile(ort_times_ms, 50)), 3),
            "rk3588_board_ms": "UNKNOWN",
        },
    }


def export_stgcn(ckpt_path: Path, pkg_name: str, onnx_name: str, out_models: Path) -> dict:
    LiteSTGCN, _, _ = build_torch_action_models()
    ckpt = torch.load(ckpt_path, map_location="cpu", weights_only=False)
    classes = list(ckpt["classes"])
    model = LiteSTGCN(num_classes=len(classes))
    model.load_state_dict(ckpt["state_dict"])
    model.eval()
    n_params = int(sum(p.numel() for p in model.parameters()))

    arrays = {}
    for prefix, blk in (("b1", model.b1), ("b2", model.b2)):
        arrays[f"{prefix}_a_hat"] = blk.a_hat.detach().cpu().numpy().astype(np.float32)
        arrays[f"{prefix}_sp_w"], arrays[f"{prefix}_sp_b"] = _fold_conv_bn(blk.spatial_conv, blk.bn1)
        arrays[f"{prefix}_tc_w"], arrays[f"{prefix}_tc_b"] = _fold_conv_bn(blk.temp_conv, blk.bn2)
        if blk.res_conv is not None:
            arrays[f"{prefix}_res_w"], arrays[f"{prefix}_res_b"] = _fold_conv_bn(blk.res_conv, blk.res_bn)
    arrays["glob_w"], arrays["glob_b"] = _fold_conv_bn(model.glob_conv, model.glob_bn)
    arrays["fc1_w"] = model.head_fc1.weight.detach().cpu().numpy().astype(np.float32)
    arrays["fc1_b"] = model.head_fc1.bias.detach().cpu().numpy().astype(np.float32)
    arrays["fc2_w"] = model.head_fc2.weight.detach().cpu().numpy().astype(np.float32)
    arrays["fc2_b"] = model.head_fc2.bias.detach().cpu().numpy().astype(np.float32)

    pkg_dir = out_models / pkg_name
    pkg_dir.mkdir(parents=True, exist_ok=True)
    npz_path = pkg_dir / "weights.npz"
    np.savez_compressed(npz_path, **arrays)
    w_sha = sha256_file(npz_path)

    manifest = {
        "schema": "hr10_numpy_lite_stgcn_v1",
        "weights_file": "weights.npz",
        "weights_sha256": w_sha,
        "weights_bytes": int(npz_path.stat().st_size),
        "classes": classes,
        "win_t": ACTION_WINDOW_T,
        "node_dim": NODE_FEAT_DIM,
        "glob_dim": GLOB_FEAT_DIM,
        "params": n_params,
        "flops_per_step": _count_stgcn_flops(len(classes)),
    }
    manifest_path = pkg_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # Export static-shape ONNX
    onnx_path = out_models / onnx_name
    wrapper = _STGCNSoftmaxONNXWrapper(model)
    d_n = torch.randn(1, ACTION_WINDOW_T, SKEL15_NUM_JOINTS, NODE_FEAT_DIM, dtype=torch.float32)
    d_g = torch.randn(1, ACTION_WINDOW_T, GLOB_FEAT_DIM, dtype=torch.float32)
    onnx_info = _export_onnx_static(
        wrapper,
        (d_n, d_g),
        ["x_node", "x_glob"],
        ["probs"],
        onnx_path,
    )

    np_rt = NumpyLiteSTGCN(manifest_path)
    ort_sess = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    rng = np.random.default_rng(54321)

    max_diff_np = 0.0
    max_diff_ort = 0.0
    np_times_ms = []
    ort_times_ms = []
    for _ in range(25):
        xn = rng.normal(0.0, 0.5, size=(1, ACTION_WINDOW_T, SKEL15_NUM_JOINTS, NODE_FEAT_DIM)).astype(np.float32)
        xg = rng.normal(0.0, 0.5, size=(1, ACTION_WINDOW_T, GLOB_FEAT_DIM)).astype(np.float32)
        with torch.no_grad():
            p_pt = torch.softmax(model(torch.from_numpy(xn), torch.from_numpy(xg)), dim=-1).numpy()
        t0 = time.perf_counter()
        p_np = np_rt.predict_probs(xn[0], xg[0])
        np_times_ms.append((time.perf_counter() - t0) * 1000.0)

        t1 = time.perf_counter()
        (p_ort,) = ort_sess.run(None, {"x_node": xn, "x_glob": xg})
        ort_times_ms.append((time.perf_counter() - t1) * 1000.0)

        max_diff_np = max(max_diff_np, float(np.max(np.abs(p_pt[0] - p_np))))
        max_diff_ort = max(max_diff_ort, float(np.max(np.abs(p_pt - p_ort))))

    assert max_diff_np < 1e-5, f"{pkg_name} NumPy diff too large: {max_diff_np}"
    assert max_diff_ort < 1e-5, f"{pkg_name} ONNX diff too large: {max_diff_ort}"

    return {
        "name": pkg_name,
        "classes": classes,
        "params": n_params,
        "flops_per_step": _count_stgcn_flops(len(classes)),
        "mflops_per_step": round(_count_stgcn_flops(len(classes)) / 1e6, 3),
        "numpy_manifest": str(manifest_path.relative_to(REPO_ROOT)),
        "numpy_weights_sha256": w_sha,
        "numpy_weights_bytes": int(npz_path.stat().st_size),
        "onnx": onnx_info,
        "equivalence_25_trials": {
            "pytorch_vs_numpy_max_abs_diff": float(f"{max_diff_np:.3e}"),
            "pytorch_vs_onnx_max_abs_diff": float(f"{max_diff_ort:.3e}"),
            "passed_lt_1e5": True,
        },
        "pc_timing_ms": {
            "numpy_p50": round(float(np.percentile(np_times_ms, 50)), 3),
            "numpy_p95": round(float(np.percentile(np_times_ms, 95)), 3),
            "onnxruntime_p50": round(float(np.percentile(ort_times_ms, 50)), 3),
            "rk3588_board_ms": "UNKNOWN",
        },
    }


def check_py38_ast_and_zero_ml_deps() -> dict:
    """Verify Python 3.8 AST compatibility and zero torch/sklearn/onnx runtime imports."""
    runtime_files = [
        ML_SRC / "hr10_skel15.py",
        ML_SRC / "hr10_skeleton_memory.py",
        ML_SRC / "hr10_pose_s1_geom.py",
        ML_SRC / "hr10_pose_s2_net.py",
        ML_SRC / "hr10_action_models.py",
        ML_SRC / "hr10_numpy_runtime.py",
    ]
    ast_ok = {}
    for p in runtime_files:
        src = p.read_text(encoding="utf-8")
        ast.parse(src, filename=str(p), feature_version=(3, 8))
        ast_ok[p.name] = True

    # Verify in a clean subprocess that importing hr10_numpy_runtime never pulls in torch/sklearn/onnx/onnxruntime
    probe_code = (
        "import sys; sys.path.insert(0, r'" + str(ML_SRC) + "'); "
        "import hr10_numpy_runtime; "
        "banned = [m for m in ('torch', 'sklearn', 'onnx', 'onnxruntime', 'scipy', 'cv2', 'open3d') if m in sys.modules]; "
        "assert not banned, f'banned modules imported: {banned}'; "
        "print('ZERO_EXTERNAL_ML_DEPS_OK')"
    )
    res = subprocess.run([sys.executable, "-B", "-W", "error", "-c", probe_code], capture_output=True, text=True, check=True)
    assert "ZERO_EXTERNAL_ML_DEPS_OK" in res.stdout
    return {
        "py38_ast_checked_files": ast_ok,
        "all_py38_ast_passed": all(ast_ok.values()),
        "zero_external_ml_imports_in_numpy_runtime": True,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models-dir", type=Path, default=REPO_ROOT / "ML" / "models" / "hr10_skeleton")
    ap.add_argument("--evidence-dir", type=Path, default=REPO_ROOT / "docs" / "evidence" / "2026-11-29_hr10_skeleton_memory")
    args = ap.parse_args()

    t0 = time.perf_counter()
    args.evidence_dir.mkdir(parents=True, exist_ok=True)

    r_s2 = export_s2_pose(args.models_dir / "s2_pose_full.pt", args.models_dir)
    r_p4 = export_stgcn(args.models_dir / "posture4_real_lite_stgcn.pt", "posture4_stgcn_numpy", "posture4_stgcn.onnx", args.models_dir)
    r_a9 = export_stgcn(args.models_dir / "action9_lite_stgcn.pt", "action9_stgcn_numpy", "action9_stgcn.onnx", args.models_dir)
    r_fl = export_stgcn(args.models_dir / "fall_real_lite_stgcn.pt", "fall_stgcn_numpy", "fall_stgcn.onnx", args.models_dir)
    py38_audit = check_py38_ast_and_zero_ml_deps()

    total_params = r_s2["params"] + r_p4["params"] + r_fl["params"]
    total_mflops = round((r_s2["flops_per_step"] + r_p4["flops_per_step"] + r_fl["flops_per_step"]) / 1e6, 3)

    report = {
        "schema": "hr10_phase4_export_equivalence_v1",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "python38_and_dependency_audit": py38_audit,
        "combined_runtime_budget": {
            "pose_plus_posture4_plus_fall_params": total_params,
            "pose_plus_posture4_plus_fall_mflops": total_mflops,
            "rknn_toolkit2_static_friendly_all": all(r["onnx"]["rknn_static_friendly"] for r in (r_s2, r_p4, r_a9, r_fl)),
            "rk3588_board_npu_or_cpu_latency_ms": "UNKNOWN",
        },
        "models": {
            "pose_s2_full": r_s2,
            "posture4_stgcn": r_p4,
            "action9_stgcn": r_a9,
            "fall_stgcn": r_fl,
        },
    }
    out_json = args.evidence_dir / "PHASE4_EXPORT_AND_EQUIVALENCE.json"
    out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"[Phase 4 Export] ALL 4 models exported & verified (<1e-5) | "
        f"total={total_params} params / {total_mflops} MFLOPs | py38_ast=PASS | {report['elapsed_s']}s -> {out_json}",
        flush=True,
    )


if __name__ == "__main__":
    main()
