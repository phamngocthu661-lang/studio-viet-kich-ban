# -*- coding: utf-8 -*-
"""
Tiện ích chuẩn hóa & kiểm định ảnh Nhân Vật Nền Xanh 9:16 (`THUMBNAIL-NENXANH.png`, `1080x1920`, `#00FF00`)
dành riêng cho `APP_VIET_KICH_BAN_MEXICO` (thuần Pillow/NumPy + DeepLabV3 tùy chọn, không phụ thuộc FFmpeg).
"""

from __future__ import annotations

import hashlib
import io
import threading
from pathlib import Path
from typing import Any, Dict, Tuple

GREEN_PLATE_ENGINE_STAMP = "GREEN_PLATE_FULL_BODY_SOLO_9_16_V1_0_28"

_IMAGE_VALID_CACHE_LOCK = threading.Lock()
_GREEN_PLATE_VALID_CACHE: Dict[str, Tuple[int, int, Tuple[Tuple[int, int], ...], bool]] = {}
_DEEPLAB_CACHE: Dict[str, Any] = {}


def _get_person_segmentation_model():
    """Tải mô hình DeepLabV3-ResNet50 (nếu máy có cài torch + torchvision và đã cache weights)."""
    if "model" in _DEEPLAB_CACHE:
        return _DEEPLAB_CACHE["model"], _DEEPLAB_CACHE["preprocess"], _DEEPLAB_CACHE["device"]
    import torch
    from torchvision.models.segmentation import DeepLabV3_ResNet50_Weights, deeplabv3_resnet50

    weights = DeepLabV3_ResNet50_Weights.DEFAULT
    model = deeplabv3_resnet50(weights=weights)
    model.eval()
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model = model.to(device)
    _DEEPLAB_CACHE["model"] = model
    _DEEPLAB_CACHE["preprocess"] = weights.transforms()
    _DEEPLAB_CACHE["device"] = device
    return model, _DEEPLAB_CACHE["preprocess"], device


def _is_placeholder_rgb_small(arr_rgb: Any) -> Tuple[bool, str]:
    import numpy as np

    non_green = ~((arr_rgb[:, :, 0] <= 25) & (arr_rgb[:, :, 1] >= 210) & (arr_rgb[:, :, 2] <= 25))
    fg = arr_rgb[non_green]
    if fg.shape[0] < 200:
        return True, "EMPTY_FOREGROUND"

    r = fg[:, 0].astype(np.int16)
    g = fg[:, 1].astype(np.int16)
    b = fg[:, 2].astype(np.int16)
    dark_mask = (r < 22) & (g < 22) & (b < 22)
    blue_mask = (b > r + 42) & (r < 135) & (g <= b + 8)
    warm_or_light_mask = (r > 140) | ((r > 80) & (g > 80) & (b < 180))

    dark_ratio = float(np.mean(dark_mask))
    blue_ratio = float(np.mean(blue_mask))
    dark_or_blue_ratio = float(np.mean(dark_mask | blue_mask))
    warm_or_light_ratio = float(np.mean(warm_or_light_mask))

    if dark_ratio >= 0.18 and blue_ratio >= 0.14 and dark_or_blue_ratio >= 0.84 and warm_or_light_ratio < 0.06:
        return True, f"CHATGPT_BLUE_PLACEHOLDER (dark={dark_ratio:.2f}, blue={blue_ratio:.2f})"
    if dark_ratio > 0.92 and float(np.std(fg.astype(np.float32))) < 4.0:
        return True, "BLANK_BLACK_FRAME"
    return False, ""


def is_chatgpt_placeholder_image_bytes(img_bytes: bytes) -> Tuple[bool, str]:
    if not img_bytes or len(img_bytes) < 4_000:
        return True, "INVALID_OR_TOO_SMALL"
    try:
        import numpy as np
        from PIL import Image

        with Image.open(io.BytesIO(img_bytes)) as im_raw:
            w, h = im_raw.size
            if w < 256 or h < 256:
                return True, f"TOO_SMALL_{w}x{h}"
            im_small = im_raw.convert("RGB").resize((160, 160), Image.Resampling.BILINEAR)
        arr = np.asarray(im_small, dtype=np.uint8)
        return _is_placeholder_rgb_small(arr)
    except Exception:
        return True, "UNREADABLE_IMAGE"


def _write_green_plate_stamp(target_path: Path) -> None:
    try:
        target_path = Path(target_path)
        if target_path.parent.exists():
            (target_path.parent / "green_plate_version.txt").write_text(GREEN_PLATE_ENGINE_STAMP, encoding="utf-8")
    except Exception:
        pass


def compose_chatgpt_9_16_green_portrait_to_plate(raw_green_bytes: bytes, part_index: int = 1) -> bytes:
    """Chuẩn hóa ảnh nhân vật 9:16 thành khung dọc `1080x1920`, phông `#00FF00` thuần khiết và khử ám xanh."""
    import numpy as np
    from PIL import Image
    from PIL.PngImagePlugin import PngInfo

    im_in = Image.open(io.BytesIO(raw_green_bytes)).convert("RGB")
    w_in, h_in = im_in.size

    out_w, out_h = 1080, 1920
    scale_in = min(out_w / max(1, w_in), out_h / max(1, h_in))
    resized_w = max(1, min(out_w, int(round(w_in * scale_in))))
    resized_h = max(1, min(out_h, int(round(h_in * scale_in))))
    im_res = im_in.resize((resized_w, resized_h), Image.Resampling.LANCZOS)

    arr = np.zeros((out_h, out_w, 3), dtype=np.uint8)
    arr[:, :, 1] = 255
    pad_x = (out_w - resized_w) // 2
    pad_y = out_h - resized_h
    arr[pad_y : pad_y + resized_h, pad_x : pad_x + resized_w, :] = np.asarray(im_res, dtype=np.uint8)

    ch_raw, cw_raw, _ = arr.shape
    crop_green_bg = (arr[:, :, 1].astype(int) > 140) & (
        (arr[:, :, 1].astype(int) - np.maximum(arr[:, :, 0], arr[:, :, 2]).astype(int)) > 32
    )
    col_black_ratio = np.mean((arr[:, :, 0] < 14) & (arr[:, :, 1] < 14) & (arr[:, :, 2] < 14), axis=0)
    edge_cols = (np.arange(cw_raw) < int(cw_raw * 0.06)) | (np.arange(cw_raw) >= int(cw_raw * 0.94))
    crop_black_edge = np.broadcast_to(((col_black_ratio > 0.80) & edge_cols)[None, :], (ch_raw, cw_raw))

    probs_full = None
    try:
        import torch

        model, preprocess, device = _get_person_segmentation_model()
        work_arr = arr.copy()
        work_arr[crop_green_bg | crop_black_edge] = (128, 128, 128)
        inp = preprocess(Image.fromarray(work_arr, mode="RGB")).unsqueeze(0).to(device)
        with torch.no_grad():
            out = model(inp)["out"][0]
        probs_raw = torch.softmax(out, dim=0)[15].detach().cpu().numpy()
        probs_full = np.asarray(
            Image.fromarray(probs_raw.astype(np.float32), mode="F").resize((cw_raw, ch_raw), Image.Resampling.BICUBIC),
            dtype=np.float32,
        )
    except Exception:
        probs_full = None

    has_green_screen = float(np.mean(crop_green_bg)) >= 0.12
    if probs_full is not None and float(np.mean(probs_full >= 0.35)) >= 0.08:
        yy_grid = np.arange(ch_raw)[:, None]
        thresh_map = np.where(yy_grid < int(ch_raw * 0.65), 0.46, 0.30)
        fg_bool = (probs_full >= thresh_map) & (~crop_green_bg) & (~crop_black_edge)
        if has_green_screen:
            fg_bool = fg_bool | ((yy_grid >= int(ch_raw * 0.58)) & (~crop_green_bg) & (~crop_black_edge))
    else:
        fg_bool = (~crop_green_bg) & (~crop_black_edge)

    try:
        from scipy import ndimage as ndi

        fg_bool = ndi.binary_fill_holes(fg_bool)
        labels, num_labels = ndi.label(fg_bool, structure=np.ones((3, 3), dtype=np.int32))
        if num_labels > 0:
            counts = np.bincount(labels.ravel())
            counts[0] = 0
            fg_bool = labels == int(np.argmax(counts))
    except Exception:
        pass

    ys, xs = np.where(fg_bool)
    if len(xs) >= 40 and len(ys) >= 40:
        x1, x2 = int(xs.min()), int(xs.max())
        y1, y2 = int(ys.min()), int(ys.max())
        char_rgb = arr[y1 : y2 + 1, x1 : x2 + 1].copy()
        char_a = fg_bool[y1 : y2 + 1, x1 : x2 + 1]
    else:
        char_rgb = arr.copy()
        char_a = fg_bool

    r_ch = char_rgb[:, :, 0].astype(np.int16)
    g_ch = char_rgb[:, :, 1].astype(np.int16)
    b_ch = char_rgb[:, :, 2].astype(np.int16)
    max_rb = np.maximum(r_ch, b_ch)
    char_rgb[:, :, 1] = np.where(g_ch > max_rb, max_rb + ((g_ch - max_rb) // 5), g_ch).astype(np.uint8)

    ch_c, cw_c = char_a.shape
    scale_out = min((out_w * 0.96) / max(1, cw_c), (out_h * 0.94) / max(1, ch_c))
    new_w = max(1, min(out_w, int(round(cw_c * scale_out))))
    new_h = max(1, min(out_h, int(round(ch_c * scale_out))))

    char_rgb_res = np.asarray(Image.fromarray(char_rgb, mode="RGB").resize((new_w, new_h), Image.Resampling.LANCZOS), dtype=np.uint8)
    char_a_res = np.asarray(
        Image.fromarray((char_a.astype(np.uint8)) * 255, mode="L").resize((new_w, new_h), Image.Resampling.BILINEAR),
        dtype=np.uint8,
    )
    hard_mask = char_a_res >= 140

    canvas_arr = np.zeros((out_h, out_w, 3), dtype=np.uint8)
    canvas_arr[:, :, 1] = 255
    paste_x = max(0, (out_w - new_w) // 2)
    paste_y = max(0, out_h - new_h)
    roi = canvas_arr[paste_y : paste_y + new_h, paste_x : paste_x + new_w]
    for c_i in range(3):
        roi[:, :, c_i] = np.where(hard_mask, char_rgb_res[:, :, c_i], roi[:, :, c_i])
    canvas_arr[paste_y : paste_y + new_h, paste_x : paste_x + new_w] = roi

    meta = PngInfo()
    meta.add_text("green_plate_engine", GREEN_PLATE_ENGINE_STAMP)
    out_buf = io.BytesIO()
    Image.fromarray(canvas_arr, mode="RGB").save(out_buf, format="PNG", pnginfo=meta, optimize=True)
    return out_buf.getvalue()


def _is_green_plate_clean_and_large(plate_path: Path) -> bool:
    if not plate_path:
        return False
    try:
        plate_path = Path(plate_path)
        if not plate_path.exists():
            return False
        st = plate_path.stat()
        if st.st_size < 5_000:
            return False
        stamp_candidates = (plate_path.parent / "green_plate_version.txt",)
        stamp_sig = tuple((sc.stat().st_mtime_ns, sc.stat().st_size) if sc.exists() else (0, 0) for sc in stamp_candidates)
        cache_key = str(plate_path.resolve())
        with _IMAGE_VALID_CACHE_LOCK:
            cached = _GREEN_PLATE_VALID_CACHE.get(cache_key)
            if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size and cached[2] == stamp_sig:
                return cached[3]

        import numpy as np
        from PIL import Image

        def _store(val: bool) -> bool:
            with _IMAGE_VALID_CACHE_LOCK:
                if len(_GREEN_PLATE_VALID_CACHE) >= 2048:
                    _GREEN_PLATE_VALID_CACHE.clear()
                _GREEN_PLATE_VALID_CACHE[cache_key] = (st.st_mtime_ns, st.st_size, stamp_sig, val)
            return val

        raw_bytes = plate_path.read_bytes()
        with Image.open(io.BytesIO(raw_bytes)) as im_raw:
            w, h = im_raw.size
            if h <= w or w < 720 or h < 1200:
                return _store(False)
            png_stamp = str(im_raw.info.get("green_plate_engine", "")).strip()
            has_stamp = (png_stamp == GREEN_PLATE_ENGINE_STAMP) or any(
                sc.exists() and sc.read_text(encoding="utf-8", errors="ignore").strip() == GREEN_PLATE_ENGINE_STAMP
                for sc in stamp_candidates
            )
            if not has_stamp:
                return _store(False)
            im_small = im_raw.convert("RGB").resize((160, 240), Image.Resampling.BILINEAR)

        arr = np.asarray(im_small, dtype=np.uint8)
        is_ph, _ = _is_placeholder_rgb_small(arr)
        if is_ph:
            return _store(False)
        is_green = (arr[:, :, 0] <= 20) & (arr[:, :, 1] >= 220) & (arr[:, :, 2] <= 20)
        green_ratio = float(np.mean(is_green))
        if green_ratio < 0.08 or (1.0 - green_ratio) < 0.08:
            return _store(False)
        return _store(True)
    except Exception:
        return False
