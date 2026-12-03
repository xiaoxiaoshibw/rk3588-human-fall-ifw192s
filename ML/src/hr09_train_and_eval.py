# -*- coding: utf-8 -*-
"""HR-09 v2 training, 17-fold Leave-One-Session-Out evaluation & pure-NumPy export.

Reproduces HR-08 cross-domain baseline, executes HR-09 v2 classic 51-dim RF
(Task 1A/1B/1C) with pc_apps/human_ml/frame_feature.py untouched, trains & compares
causal temporal fall-vs-lying models (Causal Temporal RF & Masked GRU) against
the existing rule-based InstantHumanTracker and ML/src/fall_geometry.py, and
exports verified Python 3.8 + NumPy 1.17 pure-NumPy models.

Strictly READ-ONLY on data/ and captures/. Zero test-set leakage.
"""
from __future__ import annotations

import argparse
from collections import deque
import json
import math
from pathlib import Path
import sys
import time

import joblib
import numpy as np
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import (
    accuracy_score,
    average_precision_score,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
)
import torch
from torch import nn

REPO_ROOT = Path(__file__).resolve().parents[2]
ML_SRC = Path(__file__).resolve().parent
HUMAN_ML = REPO_ROOT / "pc_apps" / "human_ml"
for _p in (str(ML_SRC), str(HUMAN_ML)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from frame_feature import FEAT_DIM, FEAT_NAMES  # noqa: E402
from fall_geometry import FallGeometryRuntime  # noqa: E402
from hr09_numpy_runtime import (  # noqa: E402
    POSTURE4_CLASSES,
    TEMPORAL_FEAT_NAMES,
    NumpyDecisionForest,
    NumpyTemporalGRU,
    compute_causal_window_features,
    pack_sklearn_forest,
    sha256_file,
)


POSTURE4_MAP = {
    "none": 0,
    "upright": 1,
    "sit_squat_bend": 2,
    "lying_controlled": 3,
    "fall_descent": 2,   # transitional mid-height posture
    "fall_floor": 3,     # horizontal low-on-floor posture
}


class MaskedTemporalGRU(nn.Module):
    def __init__(self, raw_dim=14, hidden_size=12):
        super().__init__()
        self.gru = nn.GRU(2 * raw_dim, hidden_size, batch_first=True)
        self.head = nn.Linear(hidden_size, 1)

    def forward(self, x, hidden=None):
        out, hidden = self.gru(x, hidden)
        return self.head(out).squeeze(-1), hidden


def load_hr09_dataset(data_root: Path) -> tuple[dict, list[dict]]:
    catalog = json.loads((data_root / "DATASET_CATALOG.json").read_text(encoding="utf-8"))
    sessions = []
    for entry in catalog["sessions"]:
        sid = entry["sid"]
        lbl = json.loads((data_root / "labels" / f"{sid}.json").read_text(encoding="utf-8"))
        with np.load(data_root / "caches" / f"{sid}.npz", allow_pickle=False) as d:
            cache = {k: d[k].copy() for k in d.files}
        sessions.append({
            "sid": sid,
            "meta_name": entry["meta_name"],
            "hr09_category": entry["hr09_category"],
            "evidence_source": entry["evidence_source"],
            "subject_group": entry["subject_group"],
            "fall_event": lbl.get("fall_event"),
            "plane": lbl.get("plane"),
            "cache": cache,
        })
    return catalog, sessions


def _safe_metrics_binary(y_true: np.ndarray, y_pred: np.ndarray, y_prob: np.ndarray | None = None) -> dict:
    cm = confusion_matrix(y_true, y_pred, labels=[0, 1])
    tn, fp, fn, tp = (int(cm[0, 0]), int(cm[0, 1]), int(cm[1, 0]), int(cm[1, 1]))
    out = {
        "n": int(len(y_true)),
        "pos": int((y_true == 1).sum()),
        "neg": int((y_true == 0).sum()),
        "acc": round(float(accuracy_score(y_true, y_pred)), 4),
        "precision": round(float(precision_score(y_true, y_pred, zero_division=0)), 4),
        "recall": round(float(recall_score(y_true, y_pred, zero_division=0)), 4),
        "f1": round(float(f1_score(y_true, y_pred, zero_division=0)), 4),
        "cm": [[tn, fp], [fn, tp]],
    }
    if y_prob is not None and len(np.unique(y_true)) == 2:
        out["pr_auc"] = round(float(average_precision_score(y_true, y_prob)), 4)
    else:
        out["pr_auc"] = None
    return out


def eval_hr08_control(sessions: list[dict], model_path: Path) -> dict:
    """Experiment 0: reproduce HR-08 LI-DATA RF v0 failure on IFW192S sessions."""
    if not model_path.is_file():
        return {"available": False, "reason": "rf_v0_lidata.joblib not found"}
    clf = joblib.load(model_path)
    per_session = {}
    empty_total = 0
    empty_fp = 0
    all_total = 0
    all_fall_pred = 0
    for s in sessions:
        c = s["cache"]
        valid = c["roi_valid"]
        X = c["roi_rf51"][valid]
        probs = clf.predict_proba(X)[:, 1]
        preds = (probs >= 0.5).astype(np.int32)
        n_fall = int(preds.sum())
        n_tot = int(len(preds))
        all_total += n_tot
        all_fall_pred += n_fall
        if s["hr09_category"] == "none":
            empty_total += n_tot
            empty_fp += n_fall
        per_session[s["sid"]] = {
            "category": s["hr09_category"],
            "n_frames": n_tot,
            "pred_fall": n_fall,
            "pred_fall_rate": round(n_fall / max(1, n_tot), 4),
            "avg_prob_fall": round(float(probs.mean()), 4),
        }
    return {
        "available": True,
        "model_path": str(model_path.relative_to(REPO_ROOT)),
        "model_sha256": sha256_file(model_path),
        "total_frames": all_total,
        "total_pred_fall": all_fall_pred,
        "total_pred_fall_rate": round(all_fall_pred / max(1, all_total), 4),
        "empty_scene_frames": empty_total,
        "empty_scene_fp": empty_fp,
        "empty_scene_fp_rate": round(empty_fp / max(1, empty_total), 4),
        "per_session": per_session,
    }


def run_rf51_loso_binary(
    sessions: list[dict],
    target_fn,
    *,
    use_causal_stream: bool = False,
    task_name: str = "",
) -> dict:
    """Strict 17-fold Leave-One-Session-Out CV using untouched 51-dim frame features."""
    X_list, y_list, sid_list = [], [], []
    for s in sessions:
        c = s["cache"]
        if use_causal_stream:
            mask = c["causal_obs"]
            X = c["causal_rf51"][mask]
        else:
            mask = c["roi_valid"]
            X = c["roi_rf51"][mask]
        if len(X) == 0:
            continue
        fine = c["fine_labels"][mask]
        y = np.asarray([int(target_fn(str(lb))) for lb in fine], dtype=np.int32)
        X_list.append(X)
        y_list.append(y)
        sid_list.extend([s["sid"]] * len(y))

    X_all = np.vstack(X_list)
    y_all = np.concatenate(y_list)
    sid_arr = np.asarray(sid_list)

    oof_prob = np.zeros(len(y_all), dtype=np.float64)
    oof_pred = np.zeros(len(y_all), dtype=np.int32)
    feat_imp = np.zeros(FEAT_DIM, dtype=np.float64)
    per_session = {}

    unique_sids = [s["sid"] for s in sessions if np.any(sid_arr == s["sid"])]
    for hold_sid in unique_sids:
        te = sid_arr == hold_sid
        tr = ~te
        clf = RandomForestClassifier(
            n_estimators=120,
            max_depth=16,
            min_samples_leaf=2,
            class_weight="balanced",
            n_jobs=1,
            random_state=42,
        )
        clf.fit(X_all[tr], y_all[tr])
        prob = clf.predict_proba(X_all[te])[:, 1]
        pred = (prob >= 0.5).astype(np.int32)
        oof_prob[te] = prob
        oof_pred[te] = pred
        feat_imp += clf.feature_importances_
        per_session[hold_sid] = _safe_metrics_binary(y_all[te], pred, prob)

    feat_imp /= max(1, len(unique_sids))
    overall = _safe_metrics_binary(y_all, oof_pred, oof_prob)
    empty_sids = [s["sid"] for s in sessions if s["hr09_category"] == "none"]
    empty_mask = np.isin(sid_arr, empty_sids)
    empty_fp = int((oof_pred[empty_mask] == 1).sum()) if np.any(empty_mask) else 0
    empty_n = int(empty_mask.sum())

    top15 = [
        {"feature": name, "importance": round(float(imp), 4)}
        for name, imp in sorted(zip(FEAT_NAMES, feat_imp), key=lambda kv: -kv[1])[:15]
    ]
    return {
        "task": task_name,
        "stream": "causal_tracker_target" if use_causal_stream else "offline_roi_rf51",
        "folds": len(unique_sids),
        "overall": overall,
        "macro_session_acc": round(float(np.mean([v["acc"] for v in per_session.values()])), 4),
        "empty_scene_frames": empty_n,
        "empty_scene_fp": empty_fp,
        "empty_scene_fp_rate": round(empty_fp / max(1, empty_n), 4) if empty_n else 0.0,
        "top15_features": top15,
        "per_session": per_session,
    }


def run_posture4_loso(sessions: list[dict], *, use_causal_stream: bool = False) -> tuple[dict, dict[str, np.ndarray], RandomForestClassifier]:
    """4-class instantaneous semantic posture RF (LOSO) returning OOF probs per session."""
    X_list, y_list, sid_list, idx_list = [], [], [], []
    for s in sessions:
        c = s["cache"]
        mask = c["causal_obs"] if use_causal_stream else c["roi_valid"]
        X = (c["causal_rf51"] if use_causal_stream else c["roi_rf51"])[mask]
        if len(X) == 0:
            continue
        fine = c["fine_labels"][mask]
        y = np.asarray([POSTURE4_MAP[str(lb)] for lb in fine], dtype=np.int32)
        X_list.append(X)
        y_list.append(y)
        sid_list.extend([s["sid"]] * len(y))
        idx_list.append((s["sid"], np.flatnonzero(mask)))

    X_all = np.vstack(X_list)
    y_all = np.concatenate(y_list)
    sid_arr = np.asarray(sid_list)
    n_classes = len(POSTURE4_CLASSES)

    oof_probs_all = np.zeros((len(y_all), n_classes), dtype=np.float64)
    oof_pred_all = np.zeros(len(y_all), dtype=np.int32)
    per_session = {}

    unique_sids = [s["sid"] for s in sessions if np.any(sid_arr == s["sid"])]
    for hold_sid in unique_sids:
        te = sid_arr == hold_sid
        tr = ~te
        clf = RandomForestClassifier(
            n_estimators=120,
            max_depth=16,
            min_samples_leaf=2,
            class_weight="balanced",
            n_jobs=1,
            random_state=42,
        )
        clf.fit(X_all[tr], y_all[tr])
        raw_p = clf.predict_proba(X_all[te])
        full_p = np.zeros((int(te.sum()), n_classes), dtype=np.float64)
        for col_i, cls_id in enumerate(clf.classes_):
            full_p[:, int(cls_id)] = raw_p[:, col_i]
        oof_probs_all[te] = full_p
        oof_pred_all[te] = np.argmax(full_p, axis=1)
        per_session[hold_sid] = {
            "n": int(te.sum()),
            "acc": round(float(accuracy_score(y_all[te], oof_pred_all[te])), 4),
        }

    # Map OOF probabilities back to full frame arrays for leak-free temporal training
    oof_by_sid = {}
    cursor = 0
    for sid, frame_idxs in idx_list:
        s_len = next(len(s["cache"]["timestamps_s"]) for s in sessions if s["sid"] == sid)
        arr = np.zeros((s_len, n_classes), dtype=np.float64)
        arr[:, 0] = 1.0  # default none when unobserved
        k = len(frame_idxs)
        arr[frame_idxs] = oof_probs_all[cursor : cursor + k]
        cursor += k
        oof_by_sid[sid] = arr
    for s in sessions:
        if s["sid"] not in oof_by_sid:
            s_len = len(s["cache"]["timestamps_s"])
            arr = np.zeros((s_len, n_classes), dtype=np.float64)
            arr[:, 0] = 1.0
            oof_by_sid[s["sid"]] = arr

    cm = confusion_matrix(y_all, oof_pred_all, labels=list(range(n_classes)))
    per_class = {}
    for cid, cname in enumerate(POSTURE4_CLASSES):
        yt = (y_all == cid).astype(np.int32)
        yp = (oof_pred_all == cid).astype(np.int32)
        if yt.sum() == 0 and yp.sum() == 0:
            per_class[cname] = {"support": 0, "precision": None, "recall": None, "f1": None}
        else:
            per_class[cname] = {
                "support": int(yt.sum()),
                "precision": round(float(precision_score(yt, yp, zero_division=0)), 4),
                "recall": round(float(recall_score(yt, yp, zero_division=0)), 4),
                "f1": round(float(f1_score(yt, yp, zero_division=0)), 4),
            }

    # Train final model on all sessions for export
    final_clf = RandomForestClassifier(
        n_estimators=120,
        max_depth=16,
        min_samples_leaf=2,
        class_weight="balanced",
        n_jobs=1,
        random_state=42,
    )
    final_clf.fit(X_all, y_all)

    report = {
        "stream": "causal_tracker_target" if use_causal_stream else "offline_roi_rf51",
        "classes": list(POSTURE4_CLASSES),
        "n_frames": int(len(y_all)),
        "overall_acc": round(float(accuracy_score(y_all, oof_pred_all)), 4),
        "macro_f1": round(float(f1_score(y_all, oof_pred_all, average="macro", zero_division=0)), 4),
        "confusion_matrix": cm.tolist(),
        "per_class": per_class,
        "per_session": per_session,
    }
    return report, oof_by_sid, final_clf


def build_causal_temporal_features_for_session(session: dict, posture_probs: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Compute leak-free 24-dim causal window features & 14-dim GRU inputs for one session."""
    c = session["cache"]
    times = c["timestamps_s"]
    kin = c["causal_kin"]
    obs = c["causal_obs"]
    tids = c["causal_track_ids"]
    fine = c["fine_labels"]
    n = len(times)

    X_win = np.zeros((n, len(TEMPORAL_FEAT_NAMES)), dtype=np.float32)
    X_gru = np.full((n, 14), np.nan, dtype=np.float64)
    # Positive label for fall event: active fall_descent + early fall_floor (first 2.0 s after impact)
    # Wait: in staged falls, fall_descent + fall_floor represent the fall event state;
    # all controlled_lying / initial_lying / sit / squat / bend / upright / none are 0!
    y_fall = np.asarray([1 if str(lb) in ("fall_descent", "fall_floor") else 0 for lb in fine], dtype=np.int32)
    segments = np.full(n, -1, dtype=np.int32)

    history = deque()
    prev_t = None
    prev_tid = None
    seg_id = -1

    for i in range(n):
        t = float(times[i])
        tid = str(tids[i])
        dt_s = (t - prev_t) if prev_t is not None else np.nan
        gap = (prev_t is not None) and (dt_s <= 0.0 or dt_s > 0.5)
        if not obs[i] or tid != prev_tid or gap:
            history.clear()
        if obs[i]:
            if not history:
                seg_id += 1
            segments[i] = seg_id
            ch, top_h, bot_h, vspan, horiz, aspect, inc, ax_v, vc, vt, at, lpts, _dt, _o = kin[i]
            p_low = float(posture_probs[i, 3])
            p_up = float(posture_probs[i, 1])
            p_sit = float(posture_probs[i, 2])
            has_vel = bool(math.isfinite(vt) and math.isfinite(vc))
            rec = {
                "t": t,
                "centroid_h": float(ch),
                "top_h": float(top_h),
                "bot_h": float(bot_h),
                "vspan": float(vspan),
                "horiz": float(horiz),
                "aspect": float(aspect),
                "inclination": float(inc) if math.isfinite(inc) else 45.0,
                "axis_valid": float(ax_v),
                "vel_c": float(vc) if math.isfinite(vc) else 0.0,
                "vel_t": float(vt) if math.isfinite(vt) else 0.0,
                "acc_t": float(at) if math.isfinite(at) else 0.0,
                "has_vel": has_vel,
                "p_low": p_low,
                "p_upright": p_up,
                "p_sit_squat": p_sit,
            }
            history.append(rec)
            while history and (t - history[0]["t"] > 4.0):
                history.popleft()
            X_win[i] = compute_causal_window_features(history)
            X_gru[i] = [
                float(ch), float(top_h), float(bot_h), float(vspan), float(horiz), float(aspect),
                float(inc) if math.isfinite(inc) else 45.0, float(ax_v),
                float(vc) if math.isfinite(vc) else np.nan,
                float(vt) if math.isfinite(vt) else np.nan,
                float(at) if math.isfinite(at) else np.nan,
                float(lpts),
                float(dt_s) if (math.isfinite(dt_s) and 0 < dt_s <= 0.5) else np.nan,
                p_low,
            ]
        prev_t = t
        prev_tid = tid if obs[i] else None

    return X_win, X_gru, y_fall, segments


def run_latch_on_session(times: np.ndarray, obs: np.ndarray, probs: np.ndarray, *, high=0.55, low=0.20, positive_s=0.25, release_s=0.50, max_gap_s=0.50) -> list[dict]:
    events = []
    pos_since = None
    neg_since = None
    active = False
    prev_t = None
    for i in range(len(times)):
        t = float(times[i])
        if prev_t is not None and (t <= prev_t or t - prev_t > max_gap_s):
            pos_since = None
            neg_since = None
        prev_t = t
        if not obs[i]:
            pos_since = None
            neg_since = None
            continue
        p = float(probs[i])
        if p >= high:
            if pos_since is None:
                pos_since = t
            neg_since = None
            if (t - pos_since + 1e-9 >= positive_s) and not active:
                active = True
                events.append({"frame": int(i), "t_s": t, "prob": round(p, 4)})
        else:
            pos_since = None
            if p <= low:
                if neg_since is None:
                    neg_since = t
                if t - neg_since + 1e-9 >= release_s:
                    active = False
            else:
                neg_since = None
    return events


def evaluate_event_list(sessions: list[dict], alarms_by_sid: dict[str, list[dict]]) -> dict:
    """Event-level metrics per docs/FALL_DATA_PLAN.md §3."""
    pos_hits_timely = 0
    pos_hits_window = 0
    pos_total = 0
    neg_sessions_fp = 0
    neg_total_alarms = 0
    neg_sessions = 0
    neg_hours = 0.0
    details = {}

    for s in sessions:
        sid = s["sid"]
        times = s["cache"]["timestamps_s"]
        dur_s = float(times[-1] - times[0]) if len(times) >= 2 else 0.0
        alarms = alarms_by_sid.get(sid, [])
        fe = s["fall_event"]
        if fe is not None:
            pos_total += 1
            t_on = float(times[fe["onset_frame"]])
            t_imp = float(times[fe["impact_frame"]])
            t_end = float(times[fe["floor_end_frame"]])
            in_strict = [a for a in alarms if t_on <= a["t_s"] <= t_imp + 1.5]
            in_floor = [a for a in alarms if t_on <= a["t_s"] <= t_end]
            extra_outside = [a for a in alarms if not (t_on <= a["t_s"] <= t_end)]
            hit_strict = len(in_strict) > 0
            hit_floor = len(in_floor) > 0
            if hit_strict:
                pos_hits_timely += 1
            if hit_floor:
                pos_hits_window += 1
            first_hit = in_floor[0] if in_floor else None
            latency_s = round(first_hit["t_s"] - t_on, 3) if first_hit else None
            details[sid] = {
                "is_fall_session": True,
                "category": s["hr09_category"],
                "hit_within_impact_plus_1_5s": hit_strict,
                "hit_within_fall_window": hit_floor,
                "latency_from_onset_s": latency_s,
                "alarms": len(alarms),
                "alarms_outside_fall_window": len(extra_outside),
                "first_alarm_frame": first_hit["frame"] if first_hit else None,
            }
        else:
            neg_sessions += 1
            neg_hours += dur_s / 3600.0
            if len(alarms) > 0:
                neg_sessions_fp += 1
                neg_total_alarms += len(alarms)
            details[sid] = {
                "is_fall_session": False,
                "category": s["hr09_category"],
                "meta_name": s["meta_name"],
                "false_alarms": len(alarms),
                "alarm_frames": [a["frame"] for a in alarms],
            }

    return {
        "staged_fall_sessions": pos_total,
        "event_recall_impact_plus_1_5s": f"{pos_hits_timely}/{pos_total}",
        "event_recall_fall_window": f"{pos_hits_window}/{pos_total}",
        "non_fall_sessions": neg_sessions,
        "non_fall_sessions_with_fp": neg_sessions_fp,
        "non_fall_total_false_alarms": neg_total_alarms,
        "non_fall_monitored_minutes": round(neg_hours * 60.0, 2),
        "per_session": details,
    }


def eval_fall_geometry_baseline(sessions: list[dict]) -> dict:
    """Evaluate existing ML/src/fall_geometry.py::FallGeometryRuntime on 17 causal streams."""
    alarms_by_sid = {}
    for s in sessions:
        sid = s["sid"]
        c = s["cache"]
        times = c["timestamps_s"]
        kin = c["causal_kin"]
        obs = c["causal_obs"]
        tids = c["causal_track_ids"]
        rt = FallGeometryRuntime()
        alarms = []
        for i in range(len(times)):
            if not obs[i]:
                rt.push(None, float(times[i]), "none", 0, "cal", observed=False)
                continue
            ch, _top, _bot, vspan, _hor, _asp, inc, ax_v, _vc, _vt, _at, _lp, _dt, _o = kin[i]
            ang = float(inc) if (ax_v > 0.5 and math.isfinite(inc)) else None
            upright = bool(ang is not None and ang <= 30.0)
            low_h = bool(vspan <= 1.10 and ch <= 0.80)
            low = bool(low_h and ((ang is not None and ang >= 65.0) or (ang is None and rt.low_since is not None)))
            middle = bool(ang is not None and 30.0 < ang < 65.0)
            meas = dict(valid=True, centroid_height_m=float(ch), vertical_span_m=float(vspan),
                        inclination_deg=ang, upright=upright, low=low, middle=middle)
            res = rt.push(None, float(times[i]), str(tids[i]), 0, "cal", observed=True, measurements=meas)
            if res.get("new_event") is not None:
                alarms.append({"frame": int(i), "t_s": float(times[i]), "prob": 1.0})
        alarms_by_sid[sid] = alarms
    return evaluate_event_list(sessions, alarms_by_sid)


def eval_rule_baseline(sessions: list[dict]) -> dict:
    """Evaluate current production rule-based InstantHumanTracker on 17 causal streams."""
    alarms_by_sid = {}
    for s in sessions:
        sid = s["sid"]
        c = s["cache"]
        times = c["timestamps_s"]
        susp = c["causal_rule_susp"]
        alarms = []
        active = False
        for i in range(len(times)):
            if susp[i] and not active:
                active = True
                alarms.append({"frame": int(i), "t_s": float(times[i]), "prob": 1.0})
            elif not susp[i]:
                active = False
        alarms_by_sid[sid] = alarms
    return evaluate_event_list(sessions, alarms_by_sid)


def fit_gru_fold(train_records: list[dict], epochs: int = 45, hidden_size: int = 12, seed: int = 42) -> tuple[MaskedTemporalGRU, np.ndarray, np.ndarray]:
    """Fit masked single-layer GRU strictly on training sessions."""
    raw_rows = np.vstack([r["X_gru"][r["obs"]] for r in train_records if np.any(r["obs"])])
    mean = np.zeros(raw_rows.shape[1], dtype=np.float64)
    scale = np.ones(raw_rows.shape[1], dtype=np.float64)
    for j in range(raw_rows.shape[1]):
        vis = raw_rows[:, j][np.isfinite(raw_rows[:, j])]
        if len(vis):
            mean[j] = float(vis.mean())
            scale[j] = max(float(vis.std()), 1e-6)

    def _enc(raw):
        mask = np.isfinite(raw)
        normed = np.zeros_like(raw, dtype=np.float64)
        normed[mask] = ((np.where(mask, raw, mean) - mean) / scale)[mask]
        return np.concatenate((normed, mask.astype(np.float64)), axis=-1).astype(np.float32)

    pos_n = sum(int((r["y"][r["obs"]] == 1).sum()) for r in train_records)
    neg_n = sum(int((r["y"][r["obs"]] == 0).sum()) for r in train_records)
    pos_weight = torch.tensor([min(12.0, max(1.0, neg_n / max(1, pos_n)))], dtype=torch.float32)

    torch.set_num_threads(1)
    torch.manual_seed(seed)
    model = MaskedTemporalGRU(raw_dim=raw_rows.shape[1], hidden_size=hidden_size)
    opt = torch.optim.AdamW(model.parameters(), lr=3e-3, weight_decay=1e-2)
    loss_fn = nn.BCEWithLogitsLoss(pos_weight=pos_weight)

    # Pre-encode contiguous segments
    segs_data = []
    for r in train_records:
        enc = _enc(r["X_gru"])
        segs = r["segments"]
        y = r["y"]
        for sid_seg in sorted(set(int(v) for v in segs if v >= 0)):
            idxs = np.flatnonzero(segs == sid_seg)
            if len(idxs) < 3:
                continue
            segs_data.append((
                torch.from_numpy(enc[idxs][None]),
                torch.from_numpy(y[idxs].astype(np.float32)),
            ))

    model.train()
    for _ in range(epochs):
        for x_seq, y_seq in segs_data:
            logits, _ = model(x_seq)
            loss = loss_fn(logits[0], y_seq)
            opt.zero_grad()
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), 5.0)
            opt.step()

    model.eval()
    return model, mean, scale


def predict_gru_session(model: MaskedTemporalGRU, mean: np.ndarray, scale: np.ndarray, rec: dict) -> np.ndarray:
    n = len(rec["y"])
    probs = np.zeros(n, dtype=np.float64)
    raw = rec["X_gru"]
    segs = rec["segments"]
    mask = np.isfinite(raw)
    normed = np.zeros_like(raw, dtype=np.float64)
    normed[mask] = ((np.where(mask, raw, mean) - mean) / scale)[mask]
    enc = np.concatenate((normed, mask.astype(np.float64)), axis=-1).astype(np.float32)
    with torch.no_grad():
        for sid_seg in sorted(set(int(v) for v in segs if v >= 0)):
            idxs = np.flatnonzero(segs == sid_seg)
            logits, _ = model(torch.from_numpy(enc[idxs][None]))
            p = torch.sigmoid(logits[0]).numpy().astype(np.float64)
            probs[idxs] = p
    return probs


def export_gru_npz(model: MaskedTemporalGRU, mean: np.ndarray, scale: np.ndarray, out_npz: Path) -> str:
    state = model.state_dict()
    arrays = dict(
        mean=np.asarray(mean, dtype=np.float64),
        scale=np.asarray(scale, dtype=np.float64),
        weight_ih=state["gru.weight_ih_l0"].detach().cpu().numpy().astype(np.float64),
        weight_hh=state["gru.weight_hh_l0"].detach().cpu().numpy().astype(np.float64),
        bias_ih=state["gru.bias_ih_l0"].detach().cpu().numpy().astype(np.float64),
        bias_hh=state["gru.bias_hh_l0"].detach().cpu().numpy().astype(np.float64),
        head_weight=state["head.weight"].detach().cpu().numpy().astype(np.float64),
        head_bias=state["head.bias"].detach().cpu().numpy().astype(np.float64),
    )
    np.savez_compressed(out_npz, **arrays)
    return sha256_file(out_npz)


def run_temporal_loso(sessions: list[dict], oof_posture_by_sid: dict[str, np.ndarray]) -> tuple[dict, RandomForestClassifier, tuple]:
    """Experiment 4: 17-fold LOSO comparison of Causal Temporal RF & Masked GRU."""
    records = []
    for s in sessions:
        sid = s["sid"]
        X_win, X_gru, y_fall, segs = build_causal_temporal_features_for_session(s, oof_posture_by_sid[sid])
        records.append({
            "sid": sid,
            "session": s,
            "X_win": X_win,
            "X_gru": X_gru,
            "y": y_fall,
            "obs": s["cache"]["causal_obs"],
            "times": s["cache"]["timestamps_s"],
            "segments": segs,
        })

    # Fixed pre-registered latch thresholds (never tuned on held-out folds)
    LATCH = dict(high=0.55, low=0.20, positive_s=0.25, release_s=0.50, max_gap_s=0.50)

    rf_alarms = {}
    gru_alarms = {}
    rf_y_all, rf_p_all, gru_p_all = [], [], []

    for hold_rec in records:
        hold_sid = hold_rec["sid"]
        train_recs = [r for r in records if r["sid"] != hold_sid]

        # --- Causal Temporal RF ---
        X_tr = np.vstack([r["X_win"][r["obs"]] for r in train_recs if np.any(r["obs"])])
        y_tr = np.concatenate([r["y"][r["obs"]] for r in train_recs if np.any(r["obs"])])
        clf = RandomForestClassifier(
            n_estimators=150,
            max_depth=10,
            min_samples_leaf=3,
            class_weight="balanced",
            n_jobs=1,
            random_state=42,
        )
        clf.fit(X_tr, y_tr)
        p_rf = np.zeros(len(hold_rec["y"]), dtype=np.float64)
        if np.any(hold_rec["obs"]):
            p_rf[hold_rec["obs"]] = clf.predict_proba(hold_rec["X_win"][hold_rec["obs"]])[:, 1]
        rf_alarms[hold_sid] = run_latch_on_session(hold_rec["times"], hold_rec["obs"], p_rf, **LATCH)

        # --- Causal Masked GRU ---
        gru_m, g_mean, g_scale = fit_gru_fold(train_recs, epochs=45, hidden_size=12, seed=42)
        p_gru = predict_gru_session(gru_m, g_mean, g_scale, hold_rec)
        gru_alarms[hold_sid] = run_latch_on_session(hold_rec["times"], hold_rec["obs"], p_gru, **LATCH)

        if np.any(hold_rec["obs"]):
            rf_y_all.append(hold_rec["y"][hold_rec["obs"]])
            rf_p_all.append(p_rf[hold_rec["obs"]])
            gru_p_all.append(p_gru[hold_rec["obs"]])

    y_cat = np.concatenate(rf_y_all)
    p_rf_cat = np.concatenate(rf_p_all)
    p_gru_cat = np.concatenate(gru_p_all)

    # Also train full models on all 17 sessions for pure-NumPy export & shadow parity
    X_full = np.vstack([r["X_win"][r["obs"]] for r in records if np.any(r["obs"])])
    y_full = np.concatenate([r["y"][r["obs"]] for r in records if np.any(r["obs"])])
    final_rf = RandomForestClassifier(
        n_estimators=150,
        max_depth=10,
        min_samples_leaf=3,
        class_weight="balanced",
        n_jobs=1,
        random_state=42,
    )
    final_rf.fit(X_full, y_full)
    top_temp_imp = [
        {"feature": name, "importance": round(float(imp), 4)}
        for name, imp in sorted(zip(TEMPORAL_FEAT_NAMES, final_rf.feature_importances_), key=lambda kv: -kv[1])[:12]
    ]
    final_gru = fit_gru_fold(records, epochs=45, hidden_size=12, seed=42)

    report = {
        "protocol": {
            "cv": "17-fold Leave-One-Session-Out (OOF posture probs, zero leakage)",
            "latch": LATCH,
            "gru_hyperparams": {"hidden_size": 12, "epochs": 45, "seed": 42, "raw_dim": 14},
        },
        "causal_temporal_rf": {
            "frame_metrics_observed": _safe_metrics_binary(y_cat, (p_rf_cat >= LATCH["high"]).astype(np.int32), p_rf_cat),
            "event_metrics": evaluate_event_list(sessions, rf_alarms),
            "top12_features": top_temp_imp,
        },
        "causal_masked_gru": {
            "frame_metrics_observed": _safe_metrics_binary(y_cat, (p_gru_cat >= LATCH["high"]).astype(np.int32), p_gru_cat),
            "event_metrics": evaluate_event_list(sessions, gru_alarms),
        },
        "baselines_on_identical_17_causal_streams": {
            "production_rule_instant_tracker": eval_rule_baseline(sessions),
            "ml_fall_geometry_runtime": eval_fall_geometry_baseline(sessions),
        },
        "records_for_parity": {
            "X_win_full": X_full,
            "records": records,
        },
    }
    return report, final_rf, final_gru


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, default=REPO_ROOT / "ML" / "data" / "hr09_ifw192s_v2")
    ap.add_argument("--models-out", type=Path, default=REPO_ROOT / "ML" / "models" / "hr09_ifw192s_v2")
    ap.add_argument("--evidence-out", type=Path, default=REPO_ROOT / "docs" / "evidence" / "2026-11-28_hr09_ifw192s_ml")
    args = ap.parse_args()

    t0 = time.perf_counter()
    catalog, sessions = load_hr09_dataset(args.data)
    print(f"Loaded {len(sessions)} sessions ({catalog['total_frames']} frames) from {args.data}")

    # Exp 0: HR-08 LI-DATA RF v0 control
    exp0 = eval_hr08_control(sessions, REPO_ROOT / "ML" / "models" / "rf_v0_lidata.joblib")
    print(
        f"[Exp 0 HR-08 LI-DATA Control] total_fall_pred={exp0.get('total_pred_fall')}/{exp0.get('total_frames')} "
        f"empty_fp={exp0.get('empty_scene_fp')}/{exp0.get('empty_scene_frames')} ({exp0.get('empty_scene_fp_rate')})"
    )

    # Exp 1: HR-09 v2 Classic 51-dim RF (Task 1A: low_on_floor = fall_floor + lying_controlled)
    exp1_low = run_rf51_loso_binary(
        sessions,
        lambda lb: lb in ("fall_floor", "lying_controlled"),
        use_causal_stream=False,
        task_name="hr09_v2_rf51_low_on_floor_vs_non_floor",
    )
    print(
        f"[Exp 1A RF-51 low_on_floor LOSO] acc={exp1_low['overall']['acc']} f1={exp1_low['overall']['f1']} "
        f"pr_auc={exp1_low['overall']['pr_auc']} empty_fp={exp1_low['empty_scene_fp']}/{exp1_low['empty_scene_frames']}"
    )

    # Exp 2: HR-09 v2 Classic 51-dim RF (Task 1B: strict staged fall vs all others incl. controlled lying)
    exp2_strict = run_rf51_loso_binary(
        sessions,
        lambda lb: lb in ("fall_descent", "fall_floor"),
        use_causal_stream=False,
        task_name="hr09_v2_rf51_strict_staged_fall_vs_all_other",
    )
    print(
        f"[Exp 1B RF-51 strict_fall LOSO] acc={exp2_strict['overall']['acc']} f1={exp2_strict['overall']['f1']} "
        f"prec={exp2_strict['overall']['precision']} rec={exp2_strict['overall']['recall']} "
        f"empty_fp={exp2_strict['empty_scene_fp']}/{exp2_strict['empty_scene_frames']}"
    )

    # Exp 3: 4-class Semantic Posture RF (both Offline ROI & 100% Causal Tracker Stream)
    exp3_roi, _oof_roi, clf_posture_roi = run_posture4_loso(sessions, use_causal_stream=False)
    exp3_causal, oof_posture_causal, clf_posture_causal = run_posture4_loso(sessions, use_causal_stream=True)
    print(
        f"[Exp 3 Posture-4 LOSO] offline_roi acc={exp3_roi['overall_acc']} macro_f1={exp3_roi['macro_f1']} | "
        f"causal_tracker acc={exp3_causal['overall_acc']} macro_f1={exp3_causal['macro_f1']}"
    )

    # Exp 4: Causal Temporal Fall-vs-Lying Comparison (LOSO on 100% causal streams)
    exp4, final_temp_rf, (final_gru_model, gru_mean, gru_scale) = run_temporal_loso(sessions, oof_posture_causal)
    parity_buf = exp4.pop("records_for_parity")
    print(
        f"[Exp 4 Temporal LOSO] Rule={exp4['baselines_on_identical_17_causal_streams']['production_rule_instant_tracker']['event_recall_fall_window']} "
        f"(FP={exp4['baselines_on_identical_17_causal_streams']['production_rule_instant_tracker']['non_fall_sessions_with_fp']}) | "
        f"Geom={exp4['baselines_on_identical_17_causal_streams']['ml_fall_geometry_runtime']['event_recall_fall_window']} "
        f"(FP={exp4['baselines_on_identical_17_causal_streams']['ml_fall_geometry_runtime']['non_fall_sessions_with_fp']}) | "
        f"TempRF={exp4['causal_temporal_rf']['event_metrics']['event_recall_fall_window']} "
        f"(FP={exp4['causal_temporal_rf']['event_metrics']['non_fall_sessions_with_fp']}) | "
        f"GRU={exp4['causal_masked_gru']['event_metrics']['event_recall_fall_window']} "
        f"(FP={exp4['causal_masked_gru']['event_metrics']['non_fall_sessions_with_fp']})"
    )

    # Export pure-NumPy Python 3.8 models + <1e-6 parity checks
    models_out = args.models_out
    for sub in ("posture_rf_v2", "temporal_rf_v2", "temporal_gru_v2"):
        (models_out / sub).mkdir(parents=True, exist_ok=True)

    # 1. Posture-4 RF (trained on causal tracker target points + empty frames for live/shadow parity)
    p_npz = models_out / "posture_rf_v2" / "weights.npz"
    p_sha = pack_sklearn_forest(clf_posture_causal, p_npz)
    p_np = NumpyDecisionForest(p_npz)
    X_causal_all = np.vstack([s["cache"]["causal_rf51"][s["cache"]["causal_obs"]] for s in sessions if np.any(s["cache"]["causal_obs"])])
    sk_p = clf_posture_causal.predict_proba(X_causal_all)
    np_p = p_np.predict_proba(X_causal_all)
    posture_max_diff = float(np.max(np.abs(sk_p - np_p)))
    assert posture_max_diff < 1e-6, f"Posture RF parity failed: {posture_max_diff}"

    p_manifest = {
        "schema": "hr09_numpy_model_v2",
        "task": "hr09_ifw192s_posture4_causal",
        "model_format": "numpy_forest_v2",
        "model": "weights.npz",
        "model_sha256": p_sha,
        "feature_dim": FEAT_DIM,
        "feature_names": FEAT_NAMES,
        "class_ids": [int(c) for c in clf_posture_causal.classes_],
        "class_names": [POSTURE4_CLASSES[int(c)] for c in clf_posture_causal.classes_],
        "parity_max_abs_diff": posture_max_diff,
        "confirmed_enabled": False,
        "semantic_truth": "UNKNOWN",
        "dataset_catalog_sha256": sha256_file(args.data / "DATASET_CATALOG.json"),
        "frame_feature_sha256": sha256_file(HUMAN_ML / "frame_feature.py"),
    }
    (models_out / "posture_rf_v2" / "manifest.json").write_text(json.dumps(p_manifest, indent=2), encoding="utf-8")

    # 2. Causal Temporal RF
    t_npz = models_out / "temporal_rf_v2" / "weights.npz"
    t_sha = pack_sklearn_forest(final_temp_rf, t_npz)
    t_np = NumpyDecisionForest(t_npz)
    X_win_full = parity_buf["X_win_full"]
    sk_t = final_temp_rf.predict_proba(X_win_full)
    np_t = t_np.predict_proba(X_win_full)
    temp_rf_max_diff = float(np.max(np.abs(sk_t - np_t)))
    assert temp_rf_max_diff < 1e-6, f"Temporal RF parity failed: {temp_rf_max_diff}"

    t_manifest = {
        "schema": "hr09_numpy_model_v2",
        "task": "hr09_ifw192s_causal_temporal_fall_rf",
        "model_format": "numpy_forest_v2",
        "model": "weights.npz",
        "model_sha256": t_sha,
        "feature_dim": len(TEMPORAL_FEAT_NAMES),
        "feature_names": list(TEMPORAL_FEAT_NAMES),
        "classes": [0, 1],
        "episode": exp4["protocol"]["latch"],
        "parity_max_abs_diff": temp_rf_max_diff,
        "confirmed_enabled": False,
        "semantic_truth": "UNKNOWN",
        "dataset_catalog_sha256": sha256_file(args.data / "DATASET_CATALOG.json"),
    }
    (models_out / "temporal_rf_v2" / "manifest.json").write_text(json.dumps(t_manifest, indent=2), encoding="utf-8")

    # 3. Causal Masked GRU
    g_npz = models_out / "temporal_gru_v2" / "weights.npz"
    g_sha = export_gru_npz(final_gru_model, gru_mean, gru_scale, g_npz)
    g_np = NumpyTemporalGRU(g_npz)
    gru_max_diff = 0.0
    for rec in parity_buf["records"]:
        torch_p = predict_gru_session(final_gru_model, gru_mean, gru_scale, rec)
        segs = rec["segments"]
        raw = rec["X_gru"]
        for sid_seg in sorted(set(int(v) for v in segs if v >= 0)):
            idxs = np.flatnonzero(segs == sid_seg)
            h = None
            for idx in idxs:
                np_prob, h = g_np.step(raw[idx], h)
                gru_max_diff = max(gru_max_diff, abs(np_prob - float(torch_p[idx])))
    assert gru_max_diff < 1e-6, f"Temporal GRU parity failed: {gru_max_diff}"

    g_manifest = {
        "schema": "hr09_numpy_model_v2",
        "task": "hr09_ifw192s_causal_temporal_fall_gru",
        "model_format": "numpy_gru_v2",
        "gate_order": "rzn",
        "model": "weights.npz",
        "model_sha256": g_sha,
        "raw_dim": int(len(gru_mean)),
        "hidden_size": int(g_np.hidden_size),
        "episode": exp4["protocol"]["latch"],
        "parity_max_abs_diff": gru_max_diff,
        "confirmed_enabled": False,
        "semantic_truth": "UNKNOWN",
        "dataset_catalog_sha256": sha256_file(args.data / "DATASET_CATALOG.json"),
    }
    (models_out / "temporal_gru_v2" / "manifest.json").write_text(json.dumps(g_manifest, indent=2), encoding="utf-8")

    print(
        f"[NumPy Parity OK] posture_rf={posture_max_diff:.2e} | temporal_rf={temp_rf_max_diff:.2e} | "
        f"temporal_gru={gru_max_diff:.2e} (elapsed={time.perf_counter()-t0:.1f}s)"
    )

    ev_out = args.evidence_out
    ev_out.mkdir(parents=True, exist_ok=True)
    full_report = {
        "schema": "hr09_ifw192s_v2_evaluation",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "confirmed_enabled": False,
        "semantic_truth": "UNKNOWN",
        "frame_feature_py_untouched_sha256": sha256_file(HUMAN_ML / "frame_feature.py"),
        "dataset_catalog_sha256": sha256_file(args.data / "DATASET_CATALOG.json"),
        "exp0_hr08_lidata_control": exp0,
        "exp1a_hr09_rf51_low_on_floor_loso": exp1_low,
        "exp1b_hr09_rf51_strict_fall_loso": exp2_strict,
        "exp3_posture4_offline_roi_loso": exp3_roi,
        "exp3_posture4_causal_target_loso": exp3_causal,
        "exp4_causal_temporal_comparison_loso": exp4,
        "numpy_export_parity": {
            "posture_rf_v2": {"max_abs_diff": posture_max_diff, "weights_sha256": p_sha},
            "temporal_rf_v2": {"max_abs_diff": temp_rf_max_diff, "weights_sha256": t_sha},
            "temporal_gru_v2": {"max_abs_diff": gru_max_diff, "weights_sha256": g_sha},
        },
    }
    (ev_out / "HR09_TRAIN_EVAL_REPORT.json").write_text(
        json.dumps(full_report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"Wrote report -> {ev_out / 'HR09_TRAIN_EVAL_REPORT.json'}")


if __name__ == "__main__":
    main()
