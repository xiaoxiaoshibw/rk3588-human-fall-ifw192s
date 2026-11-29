"""Read-only IFW192S session catalog and synchronized RGB camera frame reader.

Strictly read-only on data/ and captures/. Never modifies, deletes, or creates
any file inside session directories. Python 3.8.10+ compatible.
"""
from bisect import bisect_left
import json
from pathlib import Path
import threading


# Curated Chinese presentation metadata for known recorded IFW192S sessions.
KNOWN_SESSION_META = {
    "cap_20261028_houdao": {
        "title": "后倒与起身恢复 (实采)",
        "category": "跌倒演示",
        "highlight": "单人快速后倒触发疑似跌倒并同ID直立恢复",
        "priority": 10,
    },
    "cap_20261028_qiandao": {
        "title": "前倒与起身恢复 (实采)",
        "category": "跌倒演示",
        "highlight": "单人向前跌倒触发疑似跌倒并同ID恢复",
        "priority": 11,
    },
    "cap_20261028_huanmandiedao": {
        "title": "缓慢跌倒与恢复 (实采)",
        "category": "跌倒演示",
        "highlight": "低速缓慢倒地与低位持续保持检测",
        "priority": 12,
    },
    "cap_20261028_jixiedaiwanyao": {
        "title": "弯腰系鞋带 · 零误报对照 (实采)",
        "category": "姿态对照",
        "highlight": "深弯腰/蹲姿高难度负样本，跌倒 0 误报",
        "priority": 20,
    },
    "cap_20261023_221125": {
        "title": "低姿活动对照 (实采)",
        "category": "姿态对照",
        "highlight": "室内低姿活动与连续锁定跟踪",
        "priority": 21,
    },
    "cap_20261015_224823": {
        "title": "空场静止 · 零误报对照 (实采)",
        "category": "空场对照",
        "highlight": "无人空场环境建模与 0 误锁验证",
        "priority": 25,
    },
    "cap_20261018_110029": {
        "title": "常规室内行走与动作 386帧 (实采)",
        "category": "常规活动",
        "highlight": "标准单人进出、站停与原地动作",
        "priority": 30,
    },
    "cap_20261013_082717": {
        "title": "受控侧向躺下与起身 (实采)",
        "category": "姿态对照",
        "highlight": "受控躺倒与起身恢复全过程",
        "priority": 32,
    },
    "cap_20261013_083044": {
        "title": "坐姿起身解锁 A (实采)",
        "category": "坐蹲起身",
        "highlight": "开机人在场坐姿起身初锁验证",
        "priority": 40,
    },
    "cap_20261013_083120": {
        "title": "坐姿起身解锁 B (实采)",
        "category": "坐蹲起身",
        "highlight": "坐姿起身连续单ID跟踪",
        "priority": 41,
    },
    "cap_20261013_083218": {
        "title": "蹲姿起身解锁 C (实采)",
        "category": "坐蹲起身",
        "highlight": "低位蹲起解锁与后台地面收敛",
        "priority": 42,
    },
    "cap_20261013_083254": {
        "title": "侧面蹲起解锁 D (实采)",
        "category": "坐蹲起身",
        "highlight": "垂向伸展关节运动初锁验证",
        "priority": 43,
    },
    "cap_20261017_113516": {
        "title": "室内综合活动 126帧 (实采)",
        "category": "常规活动",
        "highlight": "常规单人无误报回归会话",
        "priority": 50,
    },
}


def is_safe_session_id(sid):
    if not isinstance(sid, str) or not sid:
        return False
    if "/" in sid or "\\" in sid or ".." in sid or sid.startswith("."):
        return False
    return True


def discover_sessions(sessions_dir):
    """Discover readable IFW192S sessions under sessions_dir (strictly read-only)."""
    if sessions_dir is None:
        return []
    root = Path(sessions_dir)
    if not root.is_dir():
        return []

    found = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        if not entry.is_dir() or not is_safe_session_id(entry.name):
            continue
        meta_path = entry / "meta.json"
        pts_path = entry / "points.bin"
        if not (meta_path.is_file() and pts_path.is_file()):
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            frames = meta.get("frames")
            if not isinstance(frames, list) or len(frames) == 0:
                continue
        except Exception:
            continue

        sid = entry.name
        has_cam = (entry / "camera.mjpeg").is_file() and (entry / "camera_frames.jsonl").is_file()
        known = KNOWN_SESSION_META.get(sid, {})
        dur = meta.get("duration_sec")
        found.append({
            "sid": sid,
            "source_id": "session:{}".format(sid),
            "title": known.get("title", sid),
            "category": known.get("category", "实采会话"),
            "highlight": known.get("highlight", "{} 帧实采雷达会话".format(len(frames))),
            "priority": int(known.get("priority", 90)),
            "frame_count": len(frames),
            "duration_sec": round(float(dur), 2) if isinstance(dur, (int, float)) else None,
            "has_camera": has_cam,
            "path": str(entry),
        })

    found.sort(key=lambda item: (item["priority"], item["sid"]))
    return found


class SessionCameraCache:
    """Thread-safe read-only synchronized JPEG frame lookup for recorded sessions."""

    def __init__(self, sessions_dir):
        self._sessions_dir = Path(sessions_dir) if sessions_dir else None
        self._lock = threading.Lock()
        self._meta_cache = {}
        self._cam_cache = {}

    def _resolve_session_dir(self, sid):
        if self._sessions_dir is None or not is_safe_session_id(sid):
            return None
        cand = (self._sessions_dir / sid).resolve()
        root = self._sessions_dir.resolve()
        try:
            cand.relative_to(root)
        except ValueError:
            return None
        return cand if cand.is_dir() else None

    def _load_indices(self, sid):
        with self._lock:
            if sid in self._cam_cache:
                return self._cam_cache[sid], self._meta_cache.get(sid)
        sdir = self._resolve_session_dir(sid)
        if sdir is None:
            return None, None
        mjpeg_path = sdir / "camera.mjpeg"
        idx_path = sdir / "camera_frames.jsonl"
        meta_path = sdir / "meta.json"
        if not (mjpeg_path.is_file() and idx_path.is_file() and meta_path.is_file()):
            return None, None

        cam_rows = []
        cam_times = []
        with idx_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                row = json.loads(line)
                cam_rows.append((int(row["offset"]), int(row["length"])))
                cam_times.append(int(row["recv_unix_ns"]))

        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        frames = meta.get("frames") or []
        bag_times_ns = [
            round(float(fr["bag_time_sec"]) * 1_000_000_000) if fr.get("bag_time_sec") is not None else None
            for fr in frames
        ]

        cam_info = {
            "mjpeg_path": mjpeg_path,
            "rows": cam_rows,
            "times_ns": cam_times,
        }
        meta_info = {
            "bag_times_ns": bag_times_ns,
            "frame_count": len(frames),
        }
        with self._lock:
            self._cam_cache[sid] = cam_info
            self._meta_cache[sid] = meta_info
        return cam_info, meta_info

    def get_synced_jpeg(self, sid, frame_idx):
        """Return (jpeg_bytes, delta_ms, cam_idx, cam_total) or None if unavailable."""
        cam_info, meta_info = self._load_indices(sid)
        if not cam_info or not meta_info or not cam_info["rows"]:
            return None
        n_frames = meta_info["frame_count"]
        if n_frames <= 0:
            return None
        fi = max(0, min(n_frames - 1, int(frame_idx)))
        target_ns = meta_info["bag_times_ns"][fi]
        times_ns = cam_info["times_ns"]
        rows = cam_info["rows"]

        if target_ns is not None and times_ns:
            at = bisect_left(times_ns, target_ns)
            choices = [i for i in (at - 1, at) if 0 <= i < len(times_ns)]
            ci = min(choices, key=lambda i: abs(times_ns[i] - target_ns))
            delta_ms = round((times_ns[ci] - target_ns) / 1e6, 1)
        else:
            ci = min(len(rows) - 1, int(round(fi * (len(rows) - 1) / max(1, n_frames - 1))))
            delta_ms = 0.0

        off, length = rows[ci]
        with cam_info["mjpeg_path"].open("rb") as fh:
            fh.seek(off)
            jpeg = fh.read(length)
        return jpeg, delta_ms, ci, len(rows)
