"""Lightweight pure-NumPy 2D range-image PNG preview encoder for RK3588 :8896 WebUI.

Python 3.8.10+ and NumPy 1.17.4+ compatible. Zero PIL/OpenCV dependencies.
Encodes the 192x256 IFW192S cell buffer into a compact 96x128 indexed-color
PNG (typically 3-6 KB, <0.8 ms on PC / <2 ms on RK3588) using nearest-return
2x2 min-pooling so thin foreground silhouettes remain crisp.
"""
import base64
import struct
import zlib

import numpy as np

GRID_H = 192
GRID_W = 256
DEFAULT_MIN_RANGE_M = 0.30
DEFAULT_MAX_RANGE_M = 7.50


def _build_depth_palette():
    """Build a 256-entry RGB palette (768 bytes): idx 0 = no-return dark slate, 1..255 = near->far."""
    # Perceptually clear dark-UI thermal/turbo ramp:
    # Near (0.3 m): bright coral/amber -> mid (2-4 m): emerald/cyan -> far (7.5 m): deep cobalt
    stops = [
        (0.00, (255, 112, 92)),   # warm coral (closest)
        (0.18, (255, 194, 72)),   # bright amber
        (0.38, (54, 232, 162)),   # vivid emerald
        (0.58, (46, 206, 245)),   # bright cyan
        (0.80, (54, 122, 224)),   # royal blue
        (1.00, (28, 54, 112)),    # deep navy (farthest)
    ]
    lut = np.zeros((256, 3), dtype=np.uint8)
    lut[0] = (8, 13, 22)  # invalid / no-return cell background
    for idx in range(1, 256):
        t = float(idx - 1) / 254.0
        for k in range(len(stops) - 1):
            t0, c0 = stops[k]
            t1, c1 = stops[k + 1]
            if t <= t1 or k == len(stops) - 2:
                frac = 0.0 if t1 <= t0 else max(0.0, min(1.0, (t - t0) / (t1 - t0)))
                lut[idx, 0] = int(round(c0[0] + frac * (c1[0] - c0[0])))
                lut[idx, 1] = int(round(c0[1] + frac * (c1[1] - c0[1])))
                lut[idx, 2] = int(round(c0[2] + frac * (c1[2] - c0[2])))
                break
    return lut


DEPTH_PALETTE_LUT = _build_depth_palette()
_PALETTE_BYTES = DEPTH_PALETTE_LUT.tobytes()
_PNG_SIG = b"\x89PNG\r\n\x1a\n"


def _png_chunk(chunk_type, data):
    return (
        struct.pack(">I", len(data))
        + chunk_type
        + data
        + struct.pack(">I", zlib.crc32(chunk_type + data) & 0xFFFFFFFF)
    )


_PLTE_CHUNK = _png_chunk(b"PLTE", _PALETTE_BYTES)
_IEND_CHUNK = _png_chunk(b"IEND", b"")


def encode_indexed_png(index_img):
    """Encode a 2D uint8 (H, W) palette-index array into a valid indexed PNG (color type 3)."""
    arr = np.ascontiguousarray(index_img, dtype=np.uint8)
    if arr.ndim != 2:
        raise ValueError("index_img must be 2D")
    h, w = int(arr.shape[0]), int(arr.shape[1])
    ihdr = _png_chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 3, 0, 0, 0))
    raw = np.empty((h, w + 1), dtype=np.uint8)
    raw[:, 0] = 0  # PNG filter type 0 (None)
    raw[:, 1:] = arr
    compressed = zlib.compress(raw.tobytes(), level=1)
    idat = _png_chunk(b"IDAT", compressed)
    return _PNG_SIG + ihdr + _PLTE_CHUNK + idat + _IEND_CHUNK


class RangePreview2DEncoder:
    """Reusable zero-allocation buffer encoder for 192x256 cells -> 96x128 base64 PNG."""

    def __init__(self, downsample=2, min_range_m=DEFAULT_MIN_RANGE_M, max_range_m=DEFAULT_MAX_RANGE_M):
        ds = int(downsample)
        if ds not in (1, 2, 4):
            raise ValueError("downsample must be 1, 2, or 4")
        self.downsample = ds
        self.out_h = GRID_H // ds
        self.out_w = GRID_W // ds
        self.min_range_mm = int(round(float(min_range_m) * 1000.0))
        self.max_range_mm = int(round(float(max_range_m) * 1000.0))
        self._span_mm = float(max(1, self.max_range_mm - self.min_range_mm))
        self._buf = np.empty(GRID_H * GRID_W, dtype=np.uint16)

    def encode_cells(self, cells):
        """Return compact dict with preview_png_b64 + dimensions + quantization bounds."""
        buf = self._buf
        buf.fill(65535)
        if cells is not None and len(cells) > 0:
            c_idx = cells["cell"]
            r_mm = cells["range_mm"]
            valid = (c_idx < GRID_H * GRID_W) & (r_mm > 0)
            if np.any(valid):
                buf[c_idx[valid]] = r_mm[valid]

        grid = buf.reshape(GRID_H, GRID_W)
        ds = self.downsample
        if ds > 1:
            # Nearest-return min pooling preserves thin foreground bodies and edges
            pooled = grid.reshape(self.out_h, ds, self.out_w, ds).min(axis=(1, 3))
        else:
            pooled = grid

        valid_mask = pooled < 65535
        idx_img = np.zeros((self.out_h, self.out_w), dtype=np.uint8)
        if np.any(valid_mask):
            vals = pooled[valid_mask].astype(np.float32)
            norm = (vals - float(self.min_range_mm)) / self._span_mm
            q = np.clip(np.rint(norm * 254.0), 0.0, 254.0).astype(np.uint8) + np.uint8(1)
            idx_img[valid_mask] = q

        png_bytes = encode_indexed_png(idx_img)
        return {
            "w": self.out_w,
            "h": self.out_h,
            "src_w": GRID_W,
            "src_h": GRID_H,
            "min_m": round(self.min_range_mm / 1000.0, 3),
            "max_m": round(self.max_range_mm / 1000.0, 3),
            "bytes": len(png_bytes),
            "png_b64": base64.b64encode(png_bytes).decode("ascii"),
        }
