# -*- coding: utf-8 -*-
"""
Dọn dẹp & đóng gói tối giản cho APP_VIET_KICH_BAN_MEXICO (Key Ông Già `padre_mx`):
- Sau khi viết xong Kịch bản + SEO + `THUMBNAIL-NENXANH.png`:
  giữ ĐÚNG 5 nhóm file cần dùng chuyển sang máy Render:
    1) `script_clean.txt`
    2) `00_TIEU_DE_VA_SEO_YOUTUBE.txt`
    3) `THUMBNAIL-NENXANH.png` (+ `green_plate_version.txt` nếu có)
    4) `idea_info.json`
    5) `dau_van_tay_noi_dung.json` / `dau_van_tay_dan_y.json` / `candidate_v52.json` / `outline_sha256.txt`
  (xóa `part_a/b/c.txt`, `step2/3/5`, `seo_publish_pack.txt`, bản sao trong `renders/`, thư mục `renders/` rỗng).
- Đảm bảo không bao giờ tạo hay đòi `THUMBNAIL.png` 16:9.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import unicodedata
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

VIDEO_DONE_MARKER = "VIDEO_DONE.json"


def _pure_char_count(text: str) -> int:
    norm = unicodedata.normalize("NFC", text or "")
    return sum(1 for ch in norm if unicodedata.category(ch)[0] in {"L", "N"})


def _file_pure_chars(p: Path) -> int:
    try:
        return _pure_char_count(p.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return 0


def _safe_unlink(p: Path, removed: List[str]) -> int:
    try:
        if p.exists() and p.is_file():
            sz = p.stat().st_size
            p.unlink()
            removed.append(str(p))
            return sz
    except Exception:
        pass
    return 0


def _safe_rmtree(p: Path, removed: List[str]) -> int:
    try:
        if p.exists() and p.is_dir():
            sz = sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
            shutil.rmtree(p, ignore_errors=True)
            removed.append(str(p))
            return sz
    except Exception:
        pass
    return 0


def _same_dir(a: Optional[Path], b: Optional[Path]) -> bool:
    if a is None or b is None:
        return True
    try:
        return a.resolve() == b.resolve()
    except Exception:
        return str(a) == str(b)


def read_video_done_marker(proj_dir: Path) -> Optional[Dict[str, Any]]:
    f = Path(proj_dir) / VIDEO_DONE_MARKER
    if not f.exists():
        return None
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"done": True}
    except Exception:
        return {"done": True}


def write_video_done_marker(proj_dir: Path, ma_id: str, mp4_path: Optional[Path] = None, **extra: Any) -> None:
    proj_dir = Path(proj_dir)
    if not proj_dir.exists():
        return
    data = read_video_done_marker(proj_dir) or {}
    data.update({"ma_id": ma_id, "done": True, "completed_at": data.get("completed_at") or time.strftime("%Y-%m-%d %H:%M:%S")})
    if mp4_path is not None:
        data["video_mp4_path"] = str(mp4_path)
    for k, v in extra.items():
        if v is not None:
            data[k] = v
    tmp = proj_dir / f"{VIDEO_DONE_MARKER}.tmp.{os.getpid()}"
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, proj_dir / VIDEO_DONE_MARKER)
    except Exception:
        pass


def has_legacy_video_done_evidence(proj_dir: Path, ma_id: str) -> bool:
    proj_dir = Path(proj_dir)
    r_dir = proj_dir / "renders"
    return any(p.exists() and p.is_file() and p.stat().st_size > 500_000 for p in (proj_dir / f"{ma_id}_master.mp4", r_dir / f"{ma_id}_master.mp4"))


def clear_video_done_marker(proj_dir: Path, ma_id: str = "") -> None:
    try:
        m = Path(proj_dir) / VIDEO_DONE_MARKER
        if m.exists():
            m.unlink()
    except Exception:
        pass


def cleanup_empty_renders_dir(proj_dir: Path) -> Tuple[int, List[str]]:
    r_dir = Path(proj_dir) / "renders"
    removed: List[str] = []
    if not r_dir.exists() or not r_dir.is_dir():
        return 0, removed
    try:
        # Di chuyển THUMBNAIL-NENXANH.png ra thư mục chính nếu còn kẹt trong renders/
        g_in_r = r_dir / "THUMBNAIL-NENXANH.png"
        g_outer = Path(proj_dir) / "THUMBNAIL-NENXANH.png"
        if g_in_r.is_file() and not g_outer.exists():
            shutil.copy2(g_in_r, g_outer)
            _safe_unlink(g_in_r, removed)
        has_files = any(p.is_file() for p in r_dir.rglob("*"))
        if not has_files:
            sz = _safe_rmtree(r_dir, removed)
            return sz, removed
    except Exception:
        pass
    return 0, removed


def cleanup_after_script(
    proj_dir: Path,
    ma_id: str,
    min_pure_chars: int = 58000,
    remove_outline_files: bool = True,
) -> Tuple[int, List[str]]:
    """
    Sau khi viết xong Kịch bản + SEO + (tùy chọn `THUMBNAIL-NENXANH.png`):
    giữ ĐÚNG 5 nhóm file chuyển sang máy Render:
      1) `script_clean.txt`
      2) `00_TIEU_DE_VA_SEO_YOUTUBE.txt`
      3) `THUMBNAIL-NENXANH.png` (+ `green_plate_version.txt`)
      4) `idea_info.json`
      5) `dau_van_tay_noi_dung.json` / `dau_van_tay_dan_y.json` / `candidate_v52.json` / `outline_sha256.txt`
    """
    proj_dir = Path(proj_dir)
    removed: List[str] = []
    sc = proj_dir / "script_clean.txt"
    if not sc.exists():
        return 0, removed
    sc_chars = _file_pure_chars(sc)
    if sc_chars < int(min_pure_chars):
        return 0, removed

    # Bảo đảm THUMBNAIL-NENXANH.png không nằm trong renders/ trước khi dọn renders/
    r_green = proj_dir / "renders" / "THUMBNAIL-NENXANH.png"
    outer_green = proj_dir / "THUMBNAIL-NENXANH.png"
    if r_green.is_file() and not outer_green.exists():
        try:
            shutil.copy2(r_green, outer_green)
        except Exception:
            pass

    part_files = [proj_dir / f"part_{x}.txt" for x in ("a", "b", "c")]
    parts_total = sum(_file_pure_chars(p) for p in part_files if p.exists())
    freed = 0
    if parts_total == 0 or sc_chars >= int(parts_total * 0.96):
        for p in part_files:
            freed += _safe_unlink(p, removed)
    for p in proj_dir.glob("part_*.short_backup.txt"):
        freed += _safe_unlink(p, removed)

    for kb_cand in (proj_dir / "renders" / f"{ma_id}_KICH_BAN.txt", proj_dir / f"{ma_id}_KICH_BAN.txt"):
        if kb_cand.exists() and _file_pure_chars(kb_cand) <= sc_chars:
            freed += _safe_unlink(kb_cand, removed)

    master_seo = proj_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt"
    if not (master_seo.exists() and master_seo.stat().st_size > 80):
        for seo_src in (
            proj_dir / "renders" / f"{ma_id}_SEO.txt",
            proj_dir / f"{ma_id}_SEO.txt",
            proj_dir / "seo_publish_pack.txt",
            proj_dir / "step6_seo_pack.txt",
        ):
            if seo_src.exists() and seo_src.is_file() and seo_src.stat().st_size > 80:
                try:
                    shutil.copy2(seo_src, master_seo)
                    break
                except Exception:
                    pass

    if master_seo.exists() and master_seo.stat().st_size > 80:
        redundant_files = [
            proj_dir / "seo_publish_pack.txt",
            proj_dir / "step2_title_thumbnail.txt",
            proj_dir / "step2_prompt_ready.txt",
            proj_dir / "step5_audit_report.txt",
            proj_dir / "step6_seo_pack.txt",
            proj_dir / "title_handoff_22_fields.txt",
            proj_dir / f"{ma_id}_SEO.txt",
            proj_dir / "renders" / f"{ma_id}_SEO.txt",
            proj_dir / "renders" / "THUMBNAIL-NENXANH.png",
            proj_dir / "kiem_tra_the.json",
            proj_dir / "kiem_tra_dan_y.json",
            proj_dir / "kiem_tra_loi_viet.json",
            proj_dir / "card_check.json",
            proj_dir / "blueprint_check.json",
            proj_dir / "script_style_selected.json",
            proj_dir / "script_length_check.json",
        ]
        if remove_outline_files:
            redundant_files.append(proj_dir / "step3_architecture.txt")
            redundant_files.extend(proj_dir.glob("step3_bi_loai_lan*.txt"))
        for rf in redundant_files:
            freed += _safe_unlink(rf, removed)

    # Xóa script_green_images/ nếu trùng bản sao (Render tự tách/tạo lại rất nhanh từ THUMBNAIL-NENXANH.png)
    sg_dir = proj_dir / "script_green_images"
    if sg_dir.is_dir():
        freed += _safe_rmtree(sg_dir, removed)

    freed_r, rem_r = cleanup_empty_renders_dir(proj_dir)
    freed += freed_r
    removed.extend(rem_r)
    return freed, removed


def cleanup_after_render(
    proj_dir: Path,
    ma_id: str,
    min_pure_chars: int = 300,
    final_proj_dir: Optional[Path] = None,
) -> Tuple[int, List[str]]:
    return cleanup_after_script(proj_dir, ma_id, min_pure_chars=min_pure_chars, remove_outline_files=False)
