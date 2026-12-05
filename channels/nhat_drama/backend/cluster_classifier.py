"""
CHECK TRÙNG TOÀN BỘ KHO & PHÂN LOẠI THEO CỤM / HẠT GIỐNG TĂNG TIẾN.

Chức năng chính:
1. Quét toàn bộ kịch bản trong `projects_kho/` (gồm cả bài mới viết và bài cũ nhập thêm).
2. Tận dụng cache dấu vân tay (`dau_van_tay_noi_dung.json` theo SHA256) và cache điểm từng cặp
   (`lich_su_truyen/pair_scores_cache.json` theo cặp SHA256) để lần sau thêm bài mới KHÔNG phải chấm lại các cặp cũ.
3. Phân loại thành 3 tầng rõ ràng trong `KHO_PHAN_LOAI/` (chỉ COPY gói sạch, giữ nguyên kho gốc):
   - `01_HAT_GIONG_DOC_LAP_DUOI_{L}/`: Mỗi bài có mức trùng cao nhất <= low_threshold (VD <= 20%) đứng riêng 1 folder
     `NHOM_DOC_LAP_{ma_id}/{ma_id}/` (dù chỉ có 1 bài) để làm hạt giống cho các lần check sau.
   - `02_TRUNG_NHE_{L}_{H}/`: Các bài có mức trùng cao nhất nằm giữa low_threshold và cluster_threshold (VD 21%–35%),
     mỗi bài một folder riêng `NHOM_{ma_id}/{ma_id}/`.
   - `03_CUM_TRUNG_TREN_{H}/`: Các bài trùng nhau > cluster_threshold (VD > 35% hoặc > 40–50%) gom chung thành từng Cụm
     `CUM_{anchor}_{N}BAI_MAX_{PCT}PCT_{NHAN}/`, bên trong có file `_CHON_1_BAI_TOT_NHAT.txt` và toàn bộ các bài của cụm.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import threading
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

_STUDIO_ROOT = Path(__file__).resolve().parents[3]
if str(_STUDIO_ROOT) not in sys.path:
    sys.path.insert(0, str(_STUDIO_ROOT))

from shared import shared_dedup_funnel as df
from shared import shared_model_rotator as mr
from . import nine_router_client as nr
from . import story_diversity as sd
from .adas_script_engine import pure_char_count
from .logger_service import log_error, log_info, log_warn

sc = sd.sc

OUTLINE_FINGERPRINT_FILE = "dau_van_tay_dan_y.json"
OUTLINE_DEFAULT_THRESHOLD = 30.0
OUTLINE_MAX_COMPARE_SCRIPTS = 5000  # Bỏ cắt cụt 50 bài; 0 = đối chiếu 100% kho nhờ Phễu Embedding + TF-IDF
OUTLINE_SPLIT_DIRNAME = "DAN_Y_CHIA_FOLDER"
OUTLINE_SENT_DIRNAME = "03_DA_DUA_DI_TAO_KICH_BAN"


def _copy_project_bundle_files(
    src_dir: Path,
    dst_dir: Path,
    ma_id: str,
    renders_dir: Optional[Path] = None,
) -> bool:
    """
    Copy gói tệp cần dùng từ `src_dir` sang `dst_dir` (giữ nguyên kho gốc):
    - Đã có Kịch bản xong: chỉ giữ 4 nhóm cốt lõi (`script_clean.txt`, `00_TIEU_DE_VA_SEO_YOUTUBE.txt`, `idea_info.json`, `dau_van_tay_*.json`)
      và dọn bỏ bản sao trùng (`_KICH_BAN.txt`, `_SEO.txt`, `seo_publish_pack.txt`, `step2/3/5`, `renders/`).
    - Mới có Dàn ý chờ viết KB: giữ `step3_architecture.txt`, `idea_info.json`, `dau_van_tay_dan_y.json`, `title_handoff_22_fields.txt`.
    """
    src_path = Path(src_dir)
    dst_dir.mkdir(parents=True, exist_ok=True)
    copied_any = False
    has_sc = _find_script_file(src_path, ma_id) is not None

    if has_sc:
        keep_files = (
            "script_clean.txt",
            "00_TIEU_DE_VA_SEO_YOUTUBE.txt",
            "idea_info.json",
            "dau_van_tay_noi_dung.json",
            OUTLINE_FINGERPRINT_FILE,
        )
        for fname in keep_files:
            sf = src_path / fname
            if sf.exists() and sf.is_file():
                shutil.copy2(sf, dst_dir / fname)
                copied_any = True
        if not (dst_dir / "script_clean.txt").exists():
            sc_f = _find_script_file(src_path, ma_id)
            if sc_f is not None and sc_f.exists():
                shutil.copy2(sc_f, dst_dir / "script_clean.txt")
                copied_any = True
        if not (dst_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt").exists():
            seo_f = _find_seo_file(src_path, ma_id)
            if seo_f is not None and seo_f.exists():
                shutil.copy2(seo_f, dst_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt")
                copied_any = True
        for stale in (
            f"{ma_id}_KICH_BAN.txt",
            f"{ma_id}_SEO.txt",
            "seo_publish_pack.txt",
            "step2_title_thumbnail.txt",
            "step3_architecture.txt",
            "step5_audit_report.txt",
            "title_handoff_22_fields.txt",
        ):
            st_p = dst_dir / stale
            if st_p.exists() and st_p.is_file():
                try:
                    st_p.unlink()
                except Exception:
                    pass
    else:
        for fname in (
            "step3_architecture.txt",
            "idea_info.json",
            OUTLINE_FINGERPRINT_FILE,
            "title_handoff_22_fields.txt",
        ):
            sf = src_path / fname
            if sf.exists() and sf.is_file():
                shutil.copy2(sf, dst_dir / fname)
                copied_any = True
    return copied_any


def _remove_ma_from_pending_split_folders(classify_output_dir: Path, ma_id: str) -> None:
    """Xóa bản sao Dàn ý chờ tại 01_DAN_Y_DAT_* và 02_DAN_Y_TRUNG_* sau khi mã đã đưa đi tạo kịch bản."""
    split_root = Path(classify_output_dir).resolve() / OUTLINE_SPLIT_DIRNAME
    if not split_root.exists():
        return
    for sub in split_root.iterdir():
        if not sub.is_dir() or sub.name == OUTLINE_SENT_DIRNAME:
            continue
        if sub.name.startswith("01_DAN_Y_DAT_"):
            cand = sub / ma_id
            if cand.exists() and cand.is_dir():
                shutil.rmtree(cand, ignore_errors=True)
            for item in sub.iterdir():
                if item.is_dir() and item.name.startswith(f"{ma_id}_"):
                    shutil.rmtree(item, ignore_errors=True)
        elif sub.name.startswith("02_DAN_Y_TRUNG_"):
            for item in sub.iterdir():
                if not item.is_dir():
                    continue
                if item.name == f"TRUNG_{ma_id}" or item.name.startswith(f"TRUNG_{ma_id}_vs_"):
                    shutil.rmtree(item, ignore_errors=True)
                else:
                    nested = item / ma_id
                    if nested.exists() and nested.is_dir():
                        shutil.rmtree(nested, ignore_errors=True)


def move_outline_to_scripted_folder(
    classify_output_dir: Path,
    ma_id: str,
    proj_dir: Path,
    approved: bool = True,
    explicit_folder: Optional[str] = None,
) -> Optional[str]:
    """
    Phân tách Dàn ý khi người dùng duyệt đưa đi viết Kịch bản (hoặc hoàn lại):
    - `approved=True`: chuyển gói sang `DAN_Y_CHIA_FOLDER/03_DA_DUA_DI_TAO_KICH_BAN/<ma_id>/` và xóa khỏi `01_DAN_Y_DAT_*`.
    - `approved=False`: nếu chưa có `script_clean.txt`, trả về `01_DAN_Y_DAT_DUOI_30/<ma_id>/`.
    Kho gốc `projects_kho/<ma_id>/` và các file dấu vân tay LUÔN giữ nguyên để Check trùng.
    """
    src_dir = Path(proj_dir)
    if not src_dir.exists() or not src_dir.is_dir():
        return None
    split_root = Path(classify_output_dir).resolve() / OUTLINE_SPLIT_DIRNAME
    sent_dir = split_root / OUTLINE_SENT_DIRNAME / ma_id
    pending_dir = split_root / f"01_DAN_Y_DAT_DUOI_{int(OUTLINE_DEFAULT_THRESHOLD)}" / ma_id

    if approved:
        _copy_project_bundle_files(src_dir, sent_dir, ma_id)
        _remove_ma_from_pending_split_folders(classify_output_dir, ma_id)
        if explicit_folder:
            exp_p = Path(explicit_folder)
            if exp_p.exists() and exp_p.is_dir() and OUTLINE_SENT_DIRNAME not in exp_p.parts and "01_DAN_Y_DAT_" in str(exp_p):
                shutil.rmtree(exp_p, ignore_errors=True)
        status_f = sent_dir / "TRANG_THAI_DAN_Y.txt"
        status_f.write_text(
            "\n".join([
                f"Mã dự án: {ma_id}",
                "Trạng thái: ĐÃ ĐƯA ĐI TẠO KỊCH BẢN (ĐÃ TÁCH KHỎI DANH SÁCH CHỜ)",
                f"Cập nhật lúc: {time.strftime('%Y-%m-%d %H:%M:%S')}",
                f"Kho gốc (vẫn lưu để Check trùng): {src_dir}",
            ]),
            encoding="utf-8",
        )
        return str(sent_dir)

    has_sc = _find_script_file(src_dir, ma_id) is not None
    if has_sc:
        return str(sent_dir) if sent_dir.exists() else None
    if sent_dir.exists() and sent_dir.is_dir():
        shutil.rmtree(sent_dir, ignore_errors=True)
    if split_root.exists() and (src_dir / "step3_architecture.txt").exists():
        _copy_project_bundle_files(src_dir, pending_dir, ma_id)
        (pending_dir / "TRANG_THAI_DAN_Y.txt").write_text(
            "\n".join([
                f"Mã dự án: {ma_id}",
                "Trạng thái: ĐÃ HOÀN VỀ CHỜ KIỂM TRA DÀN Ý",
                f"Cập nhật lúc: {time.strftime('%Y-%m-%d %H:%M:%S')}",
                f"Kho gốc: {src_dir}",
            ]),
            encoding="utf-8",
        )
        return str(pending_dir)
    return None


def sync_scripted_items_in_split_dir(classify_output_dir: Path, projects_dir: Path) -> None:
    """Nếu thư mục `DAN_Y_CHIA_FOLDER` đã tồn tại, tự tách toàn bộ bài đã viết KB hoặc đã duyệt viết KB vào `03_DA_DUA_DI_TAO_KICH_BAN/`."""
    split_root = Path(classify_output_dir).resolve() / OUTLINE_SPLIT_DIRNAME
    if not split_root.exists() or not Path(projects_dir).exists():
        return
    for d in sorted(Path(projects_dir).iterdir(), key=lambda p: p.name.lower()):
        if not d.is_dir() or d.name.startswith((".", "_")):
            continue
        ma_id = d.name
        has_sc = _find_script_file(d, ma_id) is not None
        approved = False
        info_p = d / "idea_info.json"
        if info_p.exists():
            try:
                info = json.loads(info_p.read_text(encoding="utf-8-sig"))
                approved = bool(info.get("approved_for_script") is True)
            except Exception:
                approved = False
        if has_sc or approved:
            target = split_root / OUTLINE_SENT_DIRNAME / ma_id
            _copy_project_bundle_files(d, target, ma_id)
            _remove_ma_from_pending_split_folders(classify_output_dir, ma_id)
            st_f = target / "TRANG_THAI_DAN_Y.txt"
            if not st_f.exists():
                st_label = "ĐÃ HOÀN THÀNH KỊCH BẢN (VẪN GIỮ CHECK TRÙNG)" if has_sc else "ĐÃ DUYỆT ĐƯA ĐI VIẾT KỊCH BẢN (VẪN GIỮ CHECK TRÙNG)"
                st_f.write_text(
                    f"Mã dự án: {ma_id}\nTrạng thái: {st_label}\nKho gốc: {d}\n",
                    encoding="utf-8",
                )


def sync_script_bundle_to_outline_folder(
    classify_output_dir: Path,
    ma_id: str,
    proj_dir: Path,
    renders_dir: Optional[Path] = None,
    explicit_folder: Optional[str] = None,
) -> Optional[str]:
    """
    Khi viết xong Kịch bản & SEO cho `ma_id`, tự động tách bài đó sang
    `<classify_output_dir>/DAN_Y_CHIA_FOLDER/03_DA_DUA_DI_TAO_KICH_BAN/<ma_id>/`
    và gỡ khỏi `01_DAN_Y_DAT_DUOI_*` (kho gốc `projects_kho` vẫn giữ nguyên để Check trùng).
    """
    src_dir = Path(proj_dir)
    if not src_dir.exists() or not src_dir.is_dir():
        return None
    split_root = Path(classify_output_dir).resolve() / OUTLINE_SPLIT_DIRNAME
    target_dir = split_root / OUTLINE_SENT_DIRNAME / ma_id
    copied_any = _copy_project_bundle_files(src_dir, target_dir, ma_id, renders_dir=renders_dir)
    _remove_ma_from_pending_split_folders(classify_output_dir, ma_id)
    if explicit_folder:
        exp_p = Path(explicit_folder)
        if exp_p.exists() and exp_p.is_dir() and exp_p.resolve() != target_dir.resolve() and "01_DAN_Y_DAT_" in str(exp_p):
            shutil.rmtree(exp_p, ignore_errors=True)

    status_f = target_dir / "TRANG_THAI_DAN_Y.txt"
    if copied_any:
        old_txt = status_f.read_text(encoding="utf-8", errors="ignore") if status_f.exists() else f"Mã: {ma_id}\n"
        marker = "[KỊCH BẢN ĐÃ ĐƯỢC TÁCH SANG 03_DA_DUA_DI_TAO_KICH_BAN]"
        if marker not in old_txt:
            old_txt = old_txt.rstrip() + f"\n\n{marker}\nCập nhật lúc: {time.strftime('%Y-%m-%d %H:%M:%S')}\nNguồn gốc (vẫn giữ Check trùng): {src_dir}\n"
            status_f.write_text(old_txt, encoding="utf-8")
    return str(target_dir)

BUNDLE_COPY_FILES = (
    "script_clean.txt",
    "00_TIEU_DE_VA_SEO_YOUTUBE.txt",
    "idea_info.json",
    "dau_van_tay_noi_dung.json",
    OUTLINE_FINGERPRINT_FILE,
)


def _sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _find_script_file(proj_dir: Path, ma_id: str) -> Optional[Path]:
    """Tìm file kịch bản chính trong một thư mục dự án (tránh nhận nhầm file Handoff/Dàn Ý/Metadata)."""
    direct = proj_dir / "script_clean.txt"
    if direct.exists() and direct.is_file():
        return direct
    for cand in [
        proj_dir / f"{ma_id}_KICH_BAN.txt",
        proj_dir / "renders" / f"{ma_id}_KICH_BAN.txt",
    ]:
        if cand.exists() and cand.is_file():
            return cand
    renders = proj_dir / "renders"
    if renders.exists() and renders.is_dir():
        kb_files = sorted(renders.glob("*_KICH_BAN.txt"), key=lambda p: p.stat().st_size, reverse=True)
        if kb_files:
            return kb_files[0]
    ignored_prefixes = (
        "step2", "step3", "step4", "step5", "step6",
        "00_", "seo", "part_a", "part_b", "part_c",
        "title_handoff", "title_", "blueprint", "timestamps",
        "trang_thai", "bao_cao", "tom_tat", "cau_sao", "_",
    )
    ignored_substrings = ("seo", "handoff", "outline", "prompt", "audit")
    txt_cands = [
        p
        for p in proj_dir.glob("*.txt")
        if p.is_file()
        and not p.name.lower().startswith(ignored_prefixes)
        and not any(tok in p.name.lower() for tok in ignored_substrings)
    ]
    if txt_cands:
        txt_cands.sort(key=lambda p: p.stat().st_size, reverse=True)
        top_cand = txt_cands[0]
        if top_cand.stat().st_size >= 3000:
            try:
                sample_txt = top_cand.read_text(encoding="utf-8", errors="ignore")
                jp_chars = len(re.findall(r"[\u3040-\u30ff\u4e00-\u9faf]", sample_txt))
                if jp_chars >= 400 or len(sample_txt) >= 15000:
                    return top_cand
            except Exception:
                return top_cand
    return None


def _find_seo_file(proj_dir: Path, ma_id: str) -> Optional[Path]:
    for cand in (
        proj_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt",
        proj_dir / f"{ma_id}_SEO.txt",
        proj_dir / "seo_publish_pack.txt",
        proj_dir / "renders" / f"{ma_id}_SEO.txt",
    ):
        if cand.exists() and cand.is_file():
            return cand
    return None


def scan_kho_scripts(projects_dir: Path) -> List[Dict[str, Any]]:
    """Quét toàn bộ các kịch bản hợp lệ trong thư mục kho."""
    projects_dir = Path(projects_dir)
    if not projects_dir.exists():
        return []
    items: List[Dict[str, Any]] = []
    for d in sorted(projects_dir.iterdir(), key=lambda p: p.name.lower()):
        if not d.is_dir() or d.name.startswith((".", "_")):
            continue
        ma_id = d.name
        sc_path = _find_script_file(d, ma_id)
        if sc_path is None:
            continue
        text = sc_path.read_text(encoding="utf-8", errors="ignore")
        p_chars = pure_char_count(text)
        if p_chars < 1500:
            continue
        sha = _sha256_text(text)
        seo_path = _find_seo_file(d, ma_id)
        idea_path = d / "idea_info.json"
        title_ja = ""
        if idea_path.exists():
            try:
                info = json.loads(idea_path.read_text(encoding="utf-8-sig"))
                title_ja = str(info.get("locked_title") or info.get("draft_title_ja") or "").strip()
            except Exception:
                pass
        fp_path = d / sd.FINGERPRINT_FILE
        has_fp = False
        if fp_path.exists():
            try:
                fp_obj = json.loads(fp_path.read_text(encoding="utf-8"))
                has_fp = fp_obj.get("sha256") == sha and isinstance(fp_obj.get("noi_dung"), dict)
            except Exception:
                has_fp = False
        items.append(
            {
                "ma_id": ma_id,
                "dir": str(d),
                "script_path": str(sc_path),
                "sha256": sha,
                "pure_chars": p_chars,
                "has_seo": seo_path is not None,
                "seo_path": str(seo_path) if seo_path else "",
                "has_fingerprint": has_fp,
                "title_ja": title_ja,
            }
        )
    return items


def scan_kho_outlines(projects_dir: Path) -> List[Dict[str, Any]]:
    """
    Quét toàn bộ thư mục kho phục vụ bước Check trùng Dàn Ý trước khi viết kịch bản:
    - Bài mới chưa có kịch bản nhưng đã có `step3_architecture.txt` -> `kind = "new_outline"`.
    - Bài đã có kịch bản sạch -> `kind = "existing_script"` (dùng để so chéo Dàn Ý mới với kho cũ).
    """
    projects_dir = Path(projects_dir)
    if not projects_dir.exists():
        return []
    out: List[Dict[str, Any]] = []
    for d in sorted(projects_dir.iterdir(), key=lambda p: p.name.lower()):
        if not d.is_dir() or d.name.startswith((".", "_")) or (d / ".deleted_by_user").exists():
            continue
        ma_id = d.name
        sc_path = _find_script_file(d, ma_id)
        s3_path = d / "step3_architecture.txt"
        has_valid_script = False
        if sc_path is not None:
            sc_text = sc_path.read_text(encoding="utf-8", errors="ignore")
            if pure_char_count(sc_text) >= 1500:
                has_valid_script = True
        title_ja = ""
        approved_for_script = False
        idea_path = d / "idea_info.json"
        if idea_path.exists():
            try:
                info = json.loads(idea_path.read_text(encoding="utf-8-sig"))
                title_ja = str(info.get("locked_title") or info.get("draft_title_ja") or "").strip()
                approved_for_script = bool(info.get("approved_for_script") is True)
            except Exception:
                pass

        if has_valid_script and sc_path is not None:
            sha = _sha256_text(sc_text)
            fp_path = d / sd.FINGERPRINT_FILE
            has_fp = False
            if fp_path.exists():
                try:
                    fp_obj = json.loads(fp_path.read_text(encoding="utf-8"))
                    has_fp = fp_obj.get("sha256") == sha and isinstance(fp_obj.get("noi_dung"), dict)
                except Exception:
                    has_fp = False
            out.append(
                {
                    "ma_id": ma_id,
                    "kind": "existing_script",
                    "approved_for_script": True,
                    "dir": str(d),
                    "source_path": str(sc_path),
                    "script_path": str(sc_path),
                    "sha256": sha,
                    "has_fingerprint": has_fp,
                    "title_ja": title_ja,
                }
            )
        elif s3_path.exists() and s3_path.stat().st_size >= 500:
            s3_text = s3_path.read_text(encoding="utf-8", errors="ignore")
            sha = _sha256_text(s3_text)
            fp_path = d / OUTLINE_FINGERPRINT_FILE
            has_fp = False
            if fp_path.exists():
                try:
                    fp_obj = json.loads(fp_path.read_text(encoding="utf-8"))
                    has_fp = fp_obj.get("sha256") == sha and isinstance(fp_obj.get("noi_dung"), dict)
                except Exception:
                    has_fp = False
            out.append(
                {
                    "ma_id": ma_id,
                    "kind": "new_outline",
                    "approved_for_script": approved_for_script,
                    "dir": str(d),
                    "source_path": str(s3_path),
                    "sha256": sha,
                    "has_fingerprint": has_fp,
                    "title_ja": title_ja,
                }
            )
    return out


def import_external_folder_to_kho(source_dir: str, projects_dir: Path) -> Dict[str, Any]:
    """
    Nhập các kịch bản từ thư mục bên ngoài (VD: `TOOL_NHAT_DRAMA/projects/` hoặc thư mục chứa các file .txt)
    vào `projects_kho/` để check trùng chung một lượt. Luôn giữ nguyên dữ liệu tại thư mục nguồn.
    """
    src = Path(source_dir).resolve()
    if not src.exists() or not src.is_dir():
        raise ValueError(f"Thư mục nguồn không tồn tại: {source_dir}")
    projects_dir = Path(projects_dir)
    projects_dir.mkdir(parents=True, exist_ok=True)

    imported: List[str] = []
    skipped_same: List[str] = []

    def _copy_dir_item(s_dir: Path, ma_id: str) -> None:
        sc_f = _find_script_file(s_dir, ma_id)
        if sc_f is None:
            return
        text = sc_f.read_text(encoding="utf-8", errors="ignore")
        if pure_char_count(text) < 1500:
            return
        src_sha = _sha256_text(text)
        target_id = re.sub(r'[\\/:*?"<>|]+', "_", ma_id.strip())
        dst_dir = projects_dir / target_id
        if dst_dir.exists():
            existing_sc = _find_script_file(dst_dir, target_id)
            if existing_sc and _sha256_text(existing_sc.read_text(encoding="utf-8", errors="ignore")) == src_sha:
                # Đồng bộ thêm dấu vân tay hoặc file SEO nếu đích còn thiếu
                for extra_name in (sd.FINGERPRINT_FILE, "00_TIEU_DE_VA_SEO_YOUTUBE.txt", "idea_info.json"):
                    src_ex = s_dir / extra_name
                    dst_ex = dst_dir / extra_name
                    if src_ex.exists() and not dst_ex.exists():
                        shutil.copy2(src_ex, dst_ex)
                skipped_same.append(target_id)
                return
            suffix = 2
            while (projects_dir / f"{target_id}_IMP{suffix}").exists():
                suffix += 1
            target_id = f"{target_id}_IMP{suffix}"
            dst_dir = projects_dir / target_id
        dst_dir.mkdir(parents=True, exist_ok=True)
        for fname in BUNDLE_COPY_FILES:
            fp = s_dir / fname
            if fp.exists() and fp.is_file():
                shutil.copy2(fp, dst_dir / fname)
        if not (dst_dir / "script_clean.txt").exists():
            shutil.copy2(sc_f, dst_dir / "script_clean.txt")
        seo_f = _find_seo_file(s_dir, ma_id)
        if seo_f and not (dst_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt").exists():
            shutil.copy2(seo_f, dst_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt")
        imported.append(target_id)

    # Trường hợp 1: Thư mục nguồn chính là 1 dự án đơn lẻ
    if _find_script_file(src, src.name) is not None:
        _copy_dir_item(src, src.name)
    else:
        # Trường hợp 2: Thư mục tổng chứa nhiều thư mục dự án con
        for sub in sorted(src.iterdir(), key=lambda p: p.name.lower()):
            if sub.is_dir() and not sub.name.startswith((".", "_")):
                _copy_dir_item(sub, sub.name)
        # Trường hợp 3: File .txt rời nằm trực tiếp trong thư mục nguồn
        for txt in sorted(src.glob("*.txt"), key=lambda p: p.name.lower()):
            if txt.name.lower().startswith(("step", "00_", "_")) or txt.name.lower().endswith("_seo.txt"):
                continue
            raw = txt.read_text(encoding="utf-8", errors="ignore")
            if pure_char_count(raw) < 1500:
                continue
            mid = re.sub(r"(_KICH_BAN|_clean|_script)$", "", txt.stem, flags=re.IGNORECASE)
            dst_dir = projects_dir / mid
            if dst_dir.exists():
                existing_sc = _find_script_file(dst_dir, mid)
                if existing_sc and _sha256_text(existing_sc.read_text(encoding="utf-8", errors="ignore")) == _sha256_text(raw):
                    skipped_same.append(mid)
                    continue
                suffix = 2
                while (projects_dir / f"{mid}_IMP{suffix}").exists():
                    suffix += 1
                mid = f"{mid}_IMP{suffix}"
                dst_dir = projects_dir / mid
            dst_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(txt, dst_dir / "script_clean.txt")
            for seo_cand in (src / f"{txt.stem}_SEO.txt", src / f"{mid}_SEO.txt"):
                if seo_cand.exists():
                    shutil.copy2(seo_cand, dst_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt")
                    break
            imported.append(mid)

    return {
        "imported": imported,
        "skipped_same": skipped_same,
        "imported_count": len(imported),
        "skipped_count": len(skipped_same),
    }


def _pair_key(sha_a: str, sha_b: str) -> str:
    a, b = sorted((sha_a, sha_b))
    return f"{a}|{b}"


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


class ClusterClassifierService:
    """Điều phối rút trích dấu vân tay, chấm cặp dùng cache SHA256 và phân loại ra thư mục Cụm / Hạt giống."""

    def __init__(self, root_dir: Path, adas_engine: Any, story_service: sd.StoryDiversityService):
        self.root_dir = Path(root_dir).resolve()
        self.engine = adas_engine
        self.story_service = story_service
        self.cache_path = self.root_dir / "lich_su_truyen" / "pair_scores_cache.json"
        self.outline_cache_path = self.root_dir / "lich_su_truyen" / "pair_outline_cache.json"
        self.outline_report_path = self.root_dir / "lich_su_truyen" / "BAO_CAO_TRUNG_DAN_Y.json"
        self.registry_path = self.root_dir / "lich_su_truyen" / "cluster_registry.json"
        self._lock = threading.Lock()
        self.should_stop = False
        self.state: Dict[str, Any] = {
            "running": False,
            "task": "",
            "progress": 0,
            "message": "Sẵn sàng kiểm tra trùng và phân loại kho kịch bản.",
            "result": None,
        }

    def get_classify_output_dir(self) -> Path:
        cfg_file = self.root_dir / "config.json"
        if cfg_file.exists():
            try:
                cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
                out_str = str(cfg.get("classify_output_dir") or "").strip()
                if out_str:
                    return Path(out_str).resolve()
            except Exception:
                pass
        return (self.root_dir / "KHO_PHAN_LOAI").resolve()

    def set_classify_output_dir(self, new_dir: str) -> Path:
        target = Path(new_dir).resolve()
        target.mkdir(parents=True, exist_ok=True)
        cfg_file = self.root_dir / "config.json"
        cfg: Dict[str, Any] = {}
        if cfg_file.exists():
            try:
                cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
            except Exception:
                cfg = {}
        cfg["classify_output_dir"] = str(target)
        _atomic_write_json(cfg_file, cfg)
        return target

    def get_state(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self.state)

    def _set(self, **kw: Any) -> None:
        with self._lock:
            self.state.update(kw)
        if kw.get("message"):
            log_info("CLUSTER", kw["message"])

    def stop(self) -> None:
        self.should_stop = True
        self.story_service.stop()

    def load_pair_cache(self) -> Dict[str, Dict[str, Any]]:
        if not self.cache_path.exists():
            return {}
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def save_pair_cache(self, cache: Dict[str, Dict[str, Any]]) -> None:
        _atomic_write_json(self.cache_path, cache)

    def load_registry(self) -> Dict[str, Any]:
        if not self.registry_path.exists():
            return {"by_sha": {}, "by_id": {}}
        try:
            data = json.loads(self.registry_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("by_sha", {})
                data.setdefault("by_id", {})
                return data
        except Exception:
            pass
        return {"by_sha": {}, "by_id": {}}

    def get_latest_report(self) -> Optional[Dict[str, Any]]:
        out_dir = self.get_classify_output_dir()
        rep = out_dir / "BAO_CAO_PHAN_LOAI.json"
        if rep.exists():
            try:
                return json.loads(rep.read_text(encoding="utf-8"))
            except Exception:
                pass
        return None

    def get_latest_outline_report(self) -> Optional[Dict[str, Any]]:
        if self.outline_report_path.exists():
            try:
                return json.loads(self.outline_report_path.read_text(encoding="utf-8"))
            except Exception:
                pass
        return None

    def build_outline_vs_script_comparison(self) -> Optional[Dict[str, Any]]:
        """Đối chiếu tỷ lệ trùng & mức trùng ở vòng Dàn Ý trước khi viết vs vòng Kịch Bản sau khi viết."""
        out_rep = self.get_latest_outline_report()
        sc_rep = self.get_latest_report()
        if not out_rep and not sc_rep:
            return None

        out_pairs = out_rep.get("all_pairs", {}) if out_rep else {}
        sc_pairs: Dict[str, float] = {}
        if sc_rep:
            # Ưu tiên đọc đầy đủ từ pair_scores_cache khớp các bài trong sc_rep
            items = scan_kho_scripts(self.engine.projects_dir)
            by_id = {it["ma_id"]: it for it in items}
            cache = self.load_pair_cache()
            ids = sorted(by_id)
            for i, ma in enumerate(ids):
                for mb in ids[i + 1 :]:
                    rec = cache.get(_pair_key(by_id[ma]["sha256"], by_id[mb]["sha256"]))
                    if rec is not None:
                        sc_pairs[f"{ma}|{mb}"] = float(rec.get("pct", 0.0))

        matched_pairs = []
        for pk, ov in out_pairs.items():
            if pk in sc_pairs:
                matched_pairs.append({"cap": pk.split("|"), "outline_pct": ov, "script_pct": sc_pairs[pk]})

        return {
            "co_bao_cao_dan_y": bool(out_rep),
            "co_bao_cao_kich_ban": bool(sc_rep),
            "dan_y": {
                "tong_dan_y_moi": out_rep.get("tong_dan_y_moi", 0) if out_rep else 0,
                "so_dan_y_dat": out_rep.get("so_dan_y_dat", 0) if out_rep else 0,
                "so_dan_y_trung": out_rep.get("so_dan_y_trung", 0) if out_rep else 0,
                "ty_le_bai_trung_pct": out_rep.get("ty_le_trung_dan_y_pct", 0.0) if out_rep else 0.0,
                "so_cap_vuot_nguong": out_rep.get("so_cap_vuot_nguong", 0) if out_rep else 0,
                "trung_cao_nhat_pct": out_rep.get("trung_cao_nhat_pct", 0.0) if out_rep else 0.0,
                "trung_trung_binh_pct": out_rep.get("trung_trung_binh_pct", 0.0) if out_rep else 0.0,
            },
            "kich_ban": {
                "tong_kich_ban": sc_rep.get("tong_kich_ban", 0) if sc_rep else 0,
                "so_bai_sach_doc_lap": sc_rep.get("so_hat_giong_doc_lap", 0) if sc_rep else 0,
                "so_bai_trong_cum_trung": sc_rep.get("tong_bai_trong_cum_trung", 0) if sc_rep else 0,
                "ty_le_bai_trung_pct": (
                    round(100.0 * sc_rep["tong_bai_trong_cum_trung"] / sc_rep["tong_kich_ban"], 1)
                    if sc_rep and sc_rep.get("tong_kich_ban")
                    else 0.0
                ),
                "so_cap_vuot_nguong": sum(
                    1
                    for p in sc_rep.get("top_pairs", [])
                    if p.get("pct", 0) > sc_rep.get("cluster_threshold_pct", 35.0)
                )
                if sc_rep
                else 0,
                "trung_cao_nhat_pct": max((p.get("pct", 0.0) for p in sc_rep.get("top_pairs", [])), default=0.0)
                if sc_rep
                else 0.0,
            },
            "matched_pairs": sorted(matched_pairs, key=lambda x: -x["script_pct"])[:30],
        }

    def get_inventory_summary(self) -> Dict[str, Any]:
        items = scan_kho_scripts(self.engine.projects_dir)
        outline_items = scan_kho_outlines(self.engine.projects_dir)
        new_outlines = [x for x in outline_items if x["kind"] == "new_outline"]
        pending_outlines = [x for x in new_outlines if not x.get("approved_for_script")]
        dispatched_outlines = [x for x in new_outlines if x.get("approved_for_script")]
        cache = self.load_pair_cache()
        total_pairs = len(items) * (len(items) - 1) // 2
        cached_pairs = 0
        cached_9router_pairs = 0
        for i, a in enumerate(items):
            for b in items[i + 1 :]:
                rec = cache.get(_pair_key(a["sha256"], b["sha256"]))
                if rec is not None:
                    cached_pairs += 1
                    if rec.get("provider") == "9router":
                        cached_9router_pairs += 1
        return {
            "projects_dir": str(self.engine.projects_dir),
            "classify_output_dir": str(self.get_classify_output_dir()),
            "outline_split_dir": str(self.get_classify_output_dir() / OUTLINE_SPLIT_DIRNAME),
            "outline_sent_dir": str(self.get_classify_output_dir() / OUTLINE_SPLIT_DIRNAME / OUTLINE_SENT_DIRNAME),
            "total_scripts": len(items),
            "new_outlines_count": len(new_outlines),
            "pending_outlines_count": len(pending_outlines),
            "dispatched_outlines_count": len(dispatched_outlines) + len(items),
            "with_fingerprint": sum(1 for x in items if x["has_fingerprint"]),
            "with_seo": sum(1 for x in items if x["has_seo"]),
            "total_pairs": total_pairs,
            "cached_pairs": cached_pairs,
            "cached_9router_pairs": cached_9router_pairs,
            "missing_pairs": max(0, total_pairs - cached_pairs),
            "nine_router": nr.load_nine_router_config(self.root_dir),
            "nine_router_status": nr.get_rotator_status(self.root_dir),
            "items": [
                {
                    "ma_id": x["ma_id"],
                    "title_ja": x["title_ja"],
                    "pure_chars": x["pure_chars"],
                    "has_seo": x["has_seo"],
                    "has_fingerprint": x["has_fingerprint"],
                }
                for x in items
            ],
            "outline_items": [
                {
                    "ma_id": x["ma_id"],
                    "title_ja": x.get("title_ja", ""),
                    "approved_for_script": bool(x.get("approved_for_script")),
                    "dir": x.get("dir", ""),
                    "source_path": x.get("source_path", ""),
                }
                for x in new_outlines
            ],
            "latest_report": self.get_latest_report(),
            "latest_outline_report": self.get_latest_outline_report(),
            "outline_vs_script": self.build_outline_vs_script_comparison(),
        }

    # ------------------------------------------------------- Thực thi Check & Phân loại
    def _resolve_cluster_runtime(
        self,
        *,
        mode: Optional[str] = None,
        top_k: Optional[int] = None,
        batch_size: Optional[int] = None,
        core_lock_pct: Optional[float] = None,
        provider_mode: Optional[str] = None,
    ) -> Tuple[bool, str, int, int, float, Dict[str, Any]]:
        cfg = nr.load_nine_router_config(self.root_dir)
        eff_prov = str(provider_mode or cfg.get("provider_mode") or "9router").strip().lower()
        if eff_prov not in ("9router", "chatgpt_web"):
            eff_prov = "9router"
        use_nine_router = eff_prov != "chatgpt_web"
        eff_mode = str(mode or cfg.get("prefilter_mode") or "hybrid").strip().lower()
        if eff_mode not in ("hybrid", "tfidf", "full"):
            eff_mode = "hybrid"
        eff_top_k = max(4, min(40, int(top_k if top_k is not None else cfg.get("top_k", df.DEFAULT_TOP_K))))
        eff_batch = max(2, min(16, int(batch_size if batch_size is not None else cfg.get("batch_size", df.DEFAULT_BATCH_SIZE))))
        eff_core = max(20.0, min(95.0, float(core_lock_pct if core_lock_pct is not None else cfg.get("core_lock_pct", df.DEFAULT_CORE_LOCK_PCT))))
        return use_nine_router, eff_mode, eff_top_k, eff_batch, eff_core, cfg

    def _ensure_ai_provider_ready(self, use_nine_router: bool) -> None:
        if use_nine_router:
            nr.validate_nine_router_ready(self.root_dir)
            return
        from .chatgpt_web_client import ensure_all_saved_chatgpt_accounts_open

        if not ensure_all_saved_chatgpt_accounts_open(run_hidden=False):
            time.sleep(5)
            if not ensure_all_saved_chatgpt_accounts_open(run_hidden=False):
                raise RuntimeError(
                    "Chưa có cửa sổ Chrome ChatGPT Web nào đăng nhập sẵn. Hãy mở/đăng nhập 5 nick ChatGPT ở Tab 1 hoặc chuyển lại sang 9router."
                )

    def start_check_and_classify_async(
        self,
        low_threshold: float = 20.0,
        cluster_threshold: float = 35.0,
        recheck_from: float = 25.0,
        mode: Optional[str] = None,
        reclassify_only: bool = False,
        force_rescore_all: bool = False,
        top_k: Optional[int] = None,
        core_lock_pct: Optional[float] = None,
        provider_mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        use_nr, eff_mode, _, _, _, _ = self._resolve_cluster_runtime(
            mode=mode, top_k=top_k, core_lock_pct=core_lock_pct, provider_mode=provider_mode
        )
        engine_lbl = "9router" if use_nr else "5 Nick ChatGPT Web"
        mode_lbl = "Phễu Embedding+D1..D10" if eff_mode == "hybrid" else ("TF-IDF đa trục" if eff_mode == "tfidf" else "100% Vét cạn")
        with self._lock:
            if self.state["running"]:
                return {"ok": False, "message": f"Đang chạy: {self.state['task']}. Vui lòng đợi xong."}
            if not scan_kho_scripts(self.engine.projects_dir):
                return {
                    "ok": False,
                    "message": "Kho kịch bản đang trống (chưa có kịch bản đủ dài để check trùng). Hãy viết kịch bản trước hoặc chọn thư mục kho khác.",
                }
            self.should_stop = False
            self.story_service.should_stop = False
            if reclassify_only:
                task_name = "Phân loại lại theo ngưỡng mới & Khóa Lõi (0 tốn lượt AI)"
            elif force_rescore_all:
                task_name = f"Chấm lại kho ({mode_lbl} · {engine_lbl})"
            else:
                task_name = f"Check trùng kho ({mode_lbl} · {engine_lbl}) & Phân loại"
            self.state = {"running": True, "task": task_name, "progress": 0, "message": f"Bắt đầu: {task_name}", "result": None}

        def _worker() -> None:
            try:
                res = self.run_check_and_classify_sync(
                    low_threshold=low_threshold,
                    cluster_threshold=cluster_threshold,
                    recheck_from=recheck_from,
                    mode=eff_mode,
                    reclassify_only=reclassify_only,
                    force_rescore_all=force_rescore_all,
                    top_k=top_k,
                    core_lock_pct=core_lock_pct,
                    provider_mode=provider_mode,
                )
                self._set(
                    running=False,
                    progress=100,
                    result=res,
                    message=(
                        f"Hoàn tất phân loại {res['tong_kich_ban']} bài: "
                        f"{res['so_hat_giong_doc_lap']} Hạt giống <= {low_threshold:.0f}%, "
                        f"{res['so_trung_nhe']} bài trung bình, "
                        f"{res['so_cum_trung']} Cụm trùng > {cluster_threshold:.0f}%."
                    ),
                )
            except Exception as exc:
                log_error("CLUSTER", f"Lỗi Check & Phân loại: {exc}", exc=exc)
                self._set(running=False, result={"error": str(exc)}, message=f"Lỗi: {exc}")

        threading.Thread(target=_worker, daemon=True).start()
        return {"ok": True, "message": f"Đã bắt đầu: {task_name}."}

    def _ensure_fingerprints(
        self,
        items: List[Dict[str, Any]],
        force_rescore_all: bool = False,
        *,
        use_nine_router: bool = True,
    ) -> Dict[str, Dict[str, str]]:
        fps: Dict[str, Dict[str, str]] = {}
        todo: List[Dict[str, Any]] = []
        for it in items:
            mid = it["ma_id"]
            fp_path = Path(it["dir"]) / sd.FINGERPRINT_FILE
            if not force_rescore_all and it["has_fingerprint"] and fp_path.exists():
                fps[mid] = json.loads(fp_path.read_text(encoding="utf-8"))["noi_dung"]
            else:
                todo.append(it)
        if todo:
            workers = nr.load_nine_router_config(self.root_dir)["workers"] if use_nine_router else 5
            _, init_eng = mr.format_active_engine_label(nr, self.root_dir, self.story_service, use_nine_router)
            skipped_cnt = len(fps)
            self._set(
                message=(
                    f"Đang dùng {init_eng} đọc mù & rút trích 10 tiêu chí + Xương sống cho {len(todo)} kịch bản "
                    f"(bỏ qua {skipped_cnt} bài đã có vân tay)..."
                ),
                progress=10,
            )
            t_fp = time.time()

            def _extract_one(it: Dict[str, Any]) -> Tuple[str, Dict[str, str]]:
                if self.should_stop:
                    raise RuntimeError("Đã dừng theo yêu cầu người dùng.")
                mid = it["ma_id"]
                text = Path(it["script_path"]).read_text(encoding="utf-8", errors="ignore")
                fp = self.story_service._fingerprint(mid, text, use_nine_router=use_nine_router, force=force_rescore_all)
                return mid, fp

            def _on_fp_done(done: int, total: int, item_res: Tuple[str, Dict[str, str]]) -> None:
                mid_done, fp_done = item_res
                fps[mid_done] = fp_done
                _, cur_eng = mr.format_active_engine_label(nr, self.root_dir, self.story_service, use_nine_router)
                eta = mr.format_progress_eta(done, total, time.time() - t_fp)
                pct = 10 + int(18.0 * done / max(1, total))
                self._set(
                    message=f"Đang rút vân tay KB {done}/{total}{eta} | {cur_eng} (đã bỏ qua {skipped_cnt} bài cũ)",
                    progress=pct,
                )

            self.story_service._parallel(
                [lambda x=x: _extract_one(x) for x in todo], workers=workers, on_done=_on_fp_done
            )
        return fps

    def _select_candidate_pairs(
        self,
        items: List[Dict[str, Any]],
        fps: Dict[str, Dict[str, str]],
        cache: Dict[str, Dict[str, Any]],
        mode: str,
        cluster_threshold: float,
        force_rescore_all: bool = False,
        *,
        top_k: int = df.DEFAULT_TOP_K,
        stats_out: Optional[Dict[str, Any]] = None,
        verbatim_out: Optional[Dict[Tuple[str, str], float]] = None,
    ) -> List[Tuple[str, str]]:
        """Lọc ứng viên Top-K trên toàn kho qua Embedding ONNX + TF-IDF đa trục + 8-gram (hoặc vét cạn nếu mode=='full')."""
        script_texts: Dict[str, str] = {}
        if str(mode or "").lower() != "full":
            for it in items:
                sp = Path(it.get("script_path") or "")
                if sp.is_file():
                    try:
                        script_texts[str(it["ma_id"])] = sp.read_text(encoding="utf-8", errors="ignore")
                    except Exception:
                        pass
        pairs, st = df.select_candidate_pairs(
            query_items=items,
            pool_items=items,
            fps=fps,
            existing_cache=cache,
            top_k=top_k,
            prefilter_mode=mode or "hybrid",
            force_rescore_all=force_rescore_all,
            embed_cache_path=self.root_dir / "lich_su_truyen" / "embedding_cache.npz",
            script_texts=script_texts or None,
            verbatim_out=verbatim_out,
        )
        if stats_out is not None:
            stats_out.update(st)
        return pairs

    def _score_missing_pairs(
        self,
        items: List[Dict[str, Any]],
        fps: Dict[str, Dict[str, str]],
        missing_pairs: List[Tuple[str, str]],
        cache: Dict[str, Dict[str, Any]],
        recheck_from: float,
        cache_saver: Optional[Callable[[Dict[str, Dict[str, Any]]], None]] = None,
        report_prefix: str = "kho",
        kind_label: str = "TRUYỆN",
        use_nine_router: bool = True,
        batch_size: Optional[int] = None,
    ) -> None:
        if not missing_pairs:
            return
        cfg = nr.load_nine_router_config(self.root_dir)
        model_id = str(cfg.get("model") or "") if use_nine_router else "chatgpt_web"
        prov_lbl = "9router" if use_nine_router else "chatgpt_web"
        workers = int(cfg.get("workers") or 4) if use_nine_router else 5
        eff_batch = max(2, min(16, int(batch_size or cfg.get("batch_size") or sd.PAIR_BATCH_SIZE)))

        saver = cache_saver or self.save_pair_cache
        out_dir = self.root_dir / "lich_su_truyen" / "bao_cao_trung" / f"{report_prefix}_{time.strftime('%Y%m%d_%H%M%S')}"
        out_dir.mkdir(parents=True, exist_ok=True)
        by_id = {it["ma_id"]: it for it in items}
        formatted = {m: df.format_fingerprint_block(fps.get(m, {}), sc.CONTENT_DIMS) for m in by_id}

        by_anchor: Dict[str, List[str]] = defaultdict(list)
        for a, b in missing_pairs:
            by_anchor[a].append(b)

        jobs = []
        details_all: Dict[Tuple[str, str], Dict[str, Any]] = {}
        details_lock = threading.Lock()
        for anchor, others in by_anchor.items():
            for k in range(0, len(others), eff_batch):
                chunk = others[k : k + eff_batch]
                def _run_batch(an=anchor, ch=chunk, tg=f"1_{k}"):
                    local_det: Dict[Tuple[str, str], Dict[str, Any]] = {}
                    res = self.story_service._judge_blocks(
                        an, ch, formatted, tg, out_dir,
                        kind_label=kind_label,
                        use_nine_router=use_nine_router,
                        details_out=local_det,
                    )
                    with details_lock:
                        details_all.update(local_det)
                    return res
                jobs.append(_run_batch)

        _, eng_name = mr.format_active_engine_label(nr, self.root_dir, self.story_service, use_nine_router)
        total_jobs = len(jobs)
        self._set(message=f"Đang so {len(missing_pairs)} cặp ({total_jobs} lượt, batch={eff_batch}) bằng {eng_name}...", progress=40)
        first: Dict[Tuple[str, str], float] = {}
        t_pair = time.time()

        def _on_pair_done(done_jobs: int, tot_jobs: int, res: Dict[Tuple[str, str], float]) -> None:
            first.update(res)
            cur_prov, cur_eng = mr.format_active_engine_label(nr, self.root_dir, self.story_service, use_nine_router)
            cur_model = str(nr.get_rotator_status(self.root_dir).get("active_model") or model_id) if cur_prov == "9router" else "chatgpt_web"
            for (ma, mb), pct in res.items():
                pk = _pair_key(by_id[ma]["sha256"], by_id[mb]["sha256"])
                det = details_all.get(tuple(sorted((ma, mb))))
                cache[pk] = df.build_pair_cache_record(pct, provider=cur_prov, model_id=cur_model, detail=det, lan_1=pct)
            saver(cache)
            eta = mr.format_progress_eta(done_jobs, tot_jobs, time.time() - t_pair)
            pct_prog = 40 + int(32.0 * done_jobs / max(1, tot_jobs))
            self._set(
                message=f"Đang so {done_jobs}/{tot_jobs} lượt ({len(first)}/{len(missing_pairs)} cặp){eta} | {cur_eng}...",
                progress=pct_prog,
            )

        self.story_service._parallel(jobs, workers=workers, on_done=_on_pair_done)

        high = [p for p, v in first.items() if v >= recheck_from]
        if high and not self.should_stop:
            _, eng_name = mr.format_active_engine_label(nr, self.root_dir, self.story_service, use_nine_router)
            self._set(message=f"Chấm lại lần 2 cho {len(high)} cặp >= {recheck_from:.0f}% bằng {eng_name}...", progress=75)
            second: Dict[Tuple[str, str], float] = {}
            details_re: Dict[Tuple[str, str], Dict[str, Any]] = {}
            t_re = time.time()

            def _make_recheck(p):
                def _run_re():
                    if self.should_stop:
                        raise RuntimeError("Đã dừng theo yêu cầu người dùng.")
                    local_det: Dict[Tuple[str, str], Dict[str, Any]] = {}
                    res = self.story_service._judge_blocks(
                        p[1], [p[0]], formatted, f"2_{p[0]}", out_dir,
                        kind_label=kind_label,
                        use_nine_router=use_nine_router,
                        details_out=local_det,
                    )
                    with details_lock:
                        details_re.update(local_det)
                    return res
                return _run_re

            def _on_re_done(done_re: int, tot_re: int, res: Dict[Tuple[str, str], float]) -> None:
                second.update(res)
                _, cur_eng = mr.format_active_engine_label(nr, self.root_dir, self.story_service, use_nine_router)
                eta = mr.format_progress_eta(done_re, tot_re, time.time() - t_re)
                pct_re = 75 + int(13.0 * done_re / max(1, tot_re))
                self._set(message=f"Chấm lại lần 2: {done_re}/{tot_re} cặp{eta} | {cur_eng}...", progress=pct_re)

            self.story_service._parallel([_make_recheck(p) for p in high], workers=workers, on_done=_on_re_done)
            first_sorted = {tuple(sorted(k)): v for k, v in first.items()}
            for p, v2 in second.items():
                sp = tuple(sorted(p))
                v1 = first_sorted.get(sp, v2)
                final_v = max(v1, v2)
                pk = _pair_key(by_id[sp[0]]["sha256"], by_id[sp[1]]["sha256"])
                det1 = details_all.get(sp) or {}
                det2 = details_re.get(sp) or {}
                c1, c2 = det1.get("core_pct"), det2.get("core_pct")
                best_det = det2 if (c2 or 0) >= (c1 or 0) and v2 >= v1 else det1
                if c1 is not None and c2 is not None:
                    best_det = dict(best_det, core_pct=max(float(c1), float(c2)))
                cache[pk] = df.build_pair_cache_record(
                    final_v, provider=prov_lbl, model_id=model_id, detail=best_det, lan_1=v1, lan_2=v2
                )
            saver(cache)

    def run_check_and_classify_sync(
        self,
        low_threshold: float = 20.0,
        cluster_threshold: float = 35.0,
        recheck_from: float = 25.0,
        mode: Optional[str] = None,
        reclassify_only: bool = False,
        force_rescore_all: bool = False,
        top_k: Optional[int] = None,
        core_lock_pct: Optional[float] = None,
        provider_mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        items = scan_kho_scripts(self.engine.projects_dir)
        if not items:
            raise RuntimeError(f"Kho {self.engine.projects_dir} chưa có kịch bản nào hợp lệ.")
        self.story_service.reset_runtime_fallback()
        use_nr, eff_mode, eff_top_k, eff_batch, eff_core, _ = self._resolve_cluster_runtime(
            mode=mode, top_k=top_k, core_lock_pct=core_lock_pct, provider_mode=provider_mode
        )
        cache = self.load_pair_cache()
        prefilter_stats: Dict[str, Any] = {}
        verbatim_hits: Dict[Tuple[str, str], float] = {}

        if not reclassify_only:
            need_fp = force_rescore_all or any(not it["has_fingerprint"] for it in items)
            if need_fp:
                self._ensure_ai_provider_ready(use_nr)
            fps = self._ensure_fingerprints(items, force_rescore_all=force_rescore_all, use_nine_router=use_nr)
            missing_pairs = self._select_candidate_pairs(
                items,
                fps,
                cache,
                eff_mode,
                cluster_threshold,
                force_rescore_all=force_rescore_all,
                top_k=eff_top_k,
                stats_out=prefilter_stats,
                verbatim_out=verbatim_hits,
            )
            if prefilter_stats and eff_mode != "full":
                self._set(
                    message=(
                        f"Phễu {prefilter_stats.get('method_used')}: lọc {prefilter_stats.get('raw_possible_pairs')} -> "
                        f"{prefilter_stats.get('selected_pairs')} cặp (-{prefilter_stats.get('savings_pct')}%), cần chấm {len(missing_pairs)} cặp mới..."
                    ),
                    progress=30,
                )
            if missing_pairs:
                self._ensure_ai_provider_ready(use_nr)
                self._score_missing_pairs(
                    items,
                    fps,
                    missing_pairs,
                    cache,
                    recheck_from,
                    use_nine_router=use_nr,
                    batch_size=eff_batch,
                )

        self._set(message="Đang gom Cụm & Hạt giống (gồm Khóa Lõi D1..D3) và Copy ra thư mục phân loại...", progress=90)
        return self.classify_and_export_from_cache(
            items=items,
            cache=cache,
            low_threshold=low_threshold,
            cluster_threshold=cluster_threshold,
            core_lock_pct=eff_core,
            verbatim_hits=verbatim_hits,
            prefilter_stats=prefilter_stats,
        )

    def classify_and_export_from_cache(
        self,
        items: List[Dict[str, Any]],
        cache: Dict[str, Dict[str, Any]],
        low_threshold: float = 20.0,
        cluster_threshold: float = 35.0,
        core_lock_pct: Optional[float] = None,
        verbatim_hits: Optional[Dict[Tuple[str, str], float]] = None,
        prefilter_stats: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Phân cụm đồ thị tăng tiến (kết hợp Khóa Lõi D1..D3) từ ma trận điểm trong cache và xuất ra `KHO_PHAN_LOAI/`."""
        eff_core = float(core_lock_pct if core_lock_pct is not None else nr.load_nine_router_config(self.root_dir).get("core_lock_pct", df.DEFAULT_CORE_LOCK_PCT))
        by_id = {it["ma_id"]: it for it in items}
        ids = [it["ma_id"] for it in items]
        pair_scores: Dict[Tuple[str, str], float] = {}
        core_scores: Dict[Tuple[str, str], Optional[float]] = {}
        core_lock_hits: List[Dict[str, Any]] = []
        adj: Dict[str, List[str]] = defaultdict(list)
        max_pct_of: Dict[str, float] = {m: 0.0 for m in ids}
        max_core_of: Dict[str, float] = {m: 0.0 for m in ids}
        matches_of: Dict[str, List[Tuple[str, float]]] = defaultdict(list)

        for i, a in enumerate(items):
            for b in items[i + 1 :]:
                ma, mb = a["ma_id"], b["ma_id"]
                rec = cache.get(_pair_key(a["sha256"], b["sha256"]))
                if rec is None:
                    continue
                pct, core_pct = df.load_cached_pair_metrics(rec, sc.CONTENT_DIMS)
                pair_scores[(ma, mb)] = pct
                pair_scores[(mb, ma)] = pct
                core_scores[(ma, mb)] = core_pct
                core_scores[(mb, ma)] = core_pct
                max_pct_of[ma] = max(max_pct_of[ma], pct)
                max_pct_of[mb] = max(max_pct_of[mb], pct)
                if core_pct is not None:
                    max_core_of[ma] = max(max_core_of[ma], core_pct)
                    max_core_of[mb] = max(max_core_of[mb], core_pct)
                matches_of[ma].append((mb, pct))
                matches_of[mb].append((ma, pct))
                is_dup, dup_reason = df.pair_is_duplicate(
                    pct, core_pct, cluster_threshold=cluster_threshold, core_lock_pct=eff_core
                )
                if is_dup:
                    adj[ma].append(mb)
                    adj[mb].append(ma)
                    if dup_reason == "core_lock":
                        core_lock_hits.append({"cap": sorted([ma, mb]), "pct": pct, "core_pct": core_pct})

        # Connected Components trên các cạnh > cluster_threshold
        seen: Set[str] = set()
        clusters: List[List[str]] = []
        singles: List[str] = []
        for mid in ids:
            if mid in seen:
                continue
            q = deque([mid])
            comp: List[str] = []
            seen.add(mid)
            while q:
                cur = q.popleft()
                comp.append(cur)
                for nxt in adj[cur]:
                    if nxt not in seen:
                        seen.add(nxt)
                        q.append(nxt)
            comp.sort()
            if len(comp) >= 2:
                clusters.append(comp)
            else:
                singles.append(comp[0])

        # Kế thừa tên gốc nhóm cũ từ cluster_registry.json để ổn định tên khi tăng dần
        registry = self.load_registry()
        old_by_sha = registry.get("by_sha", {})
        old_by_id = registry.get("by_id", {})

        out_root = self.get_classify_output_dir()
        out_root.mkdir(parents=True, exist_ok=True)
        # Dọn các folder phân loại cũ trong out_root để phản ánh đúng trạng thái mới nhất (giữ nguyên projects_kho/)
        for old_sub in list(out_root.iterdir()):
            if old_sub.is_dir() and old_sub.name.startswith(("01_", "02_", "03_")):
                shutil.rmtree(old_sub, ignore_errors=True)

        low_tag = int(round(low_threshold))
        high_tag = int(round(cluster_threshold))
        dir_seed = out_root / f"01_HAT_GIONG_DOC_LAP_DUOI_{low_tag}"
        dir_mid = out_root / f"02_TRUNG_NHE_{low_tag}_{high_tag}"
        dir_cluster = out_root / f"03_CUM_TRUNG_TREN_{high_tag}"
        for d in (dir_seed, dir_mid, dir_cluster):
            d.mkdir(parents=True, exist_ok=True)

        def _copy_article(mid: str, target_parent: Path) -> Path:
            src_dir = Path(by_id[mid]["dir"])
            dst_dir = target_parent / mid
            dst_dir.mkdir(parents=True, exist_ok=True)
            for fname in BUNDLE_COPY_FILES:
                fp = src_dir / fname
                if fp.exists() and fp.is_file():
                    shutil.copy2(fp, dst_dir / fname)
            if not (dst_dir / "script_clean.txt").exists():
                shutil.copy2(Path(by_id[mid]["script_path"]), dst_dir / "script_clean.txt")
            if not (dst_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt").exists() and by_id[mid]["seo_path"]:
                shutil.copy2(Path(by_id[mid]["seo_path"]), dst_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt")
            return dst_dir

        def _resolve_group_anchor(member_ids: List[str]) -> str:
            # Ưu tiên giữ mã nhóm cũ đã gán cho thành viên có lịch sử trước (giúp hạt giống cũ nâng cấp thành cụm giữ tên)
            for m in member_ids:
                prev = old_by_sha.get(by_id[m]["sha256"]) or old_by_id.get(m)
                if prev and prev.get("anchor"):
                    return str(prev["anchor"])
            return member_ids[0]

        new_by_sha: Dict[str, Any] = {}
        new_by_id: Dict[str, Any] = {}
        groups_report: List[Dict[str, Any]] = []

        # 1) Xuất các Cụm trùng > cluster_threshold
        for idx, comp in enumerate(clusters, 1):
            anchor = _resolve_group_anchor(comp)
            max_in_cluster = max(
                (pair_scores.get((a, b), 0.0) for i, a in enumerate(comp) for b in comp[i + 1 :]),
                default=0.0,
            )
            # Chọn 1 bài đại diện tốt nhất: trùng trung bình với tất cả bài khác thấp nhất + ưu tiên có SEO & đủ dài
            def _pick_key(m: str) -> Tuple[float, int, int, str]:
                all_scores = [s for _, s in matches_of[m]]
                avg_all = sum(all_scores) / len(all_scores) if all_scores else 0.0
                has_seo_flag = 0 if by_id[m]["has_seo"] else 1
                len_ok = 0 if 40001 <= by_id[m]["pure_chars"] <= 50000 else 1
                return (round(avg_all, 3), has_seo_flag, len_ok, m)

            best_mid = sorted(comp, key=_pick_key)[0]
            band_tag = "TREN_50PCT" if max_in_cluster > 50.0 else ("40_50PCT" if max_in_cluster > 40.0 else f"TREN_{high_tag}PCT")
            folder_name = f"CUM_{idx:03d}_{anchor}_{len(comp)}BAI_MAX_{int(round(max_in_cluster))}PCT_{band_tag}"
            c_dir = dir_cluster / folder_name
            c_dir.mkdir(parents=True, exist_ok=True)
            for m in comp:
                _copy_article(m, c_dir)
                rec_g = {"group_type": "cluster", "group_name": folder_name, "anchor": anchor, "max_pct": max_pct_of[m]}
                new_by_sha[by_id[m]["sha256"]] = rec_g
                new_by_id[m] = rec_g

            pair_lines = []
            for i, a in enumerate(comp):
                for b in comp[i + 1 :]:
                    s = pair_scores.get((a, b))
                    if s is not None:
                        pair_lines.append(f"- {a} <-> {b}: {s:.1f}%")
            best_note = (
                f"CHỌN 1 BÀI TỐT NHẤT ĐỂ ĐĂNG KÊNH CHÍNH: {best_mid}\n"
                f"Tiêu đề: {by_id[best_mid]['title_ja']}\n"
                f"Lý do: Trùng trung bình với kho thấp nhất trong nhóm {len(comp)} bài.\n"
                f"Các bài còn lại ({', '.join(m for m in comp if m != best_mid)}) nên tách sang các kênh khác nhau hoặc viết lại.\n\n"
                f"CHI TIẾT MỨC TRÙNG TRONG CỤM:\n" + "\n".join(pair_lines)
            )
            (c_dir / "_CHON_1_BAI_TOT_NHAT.txt").write_text(best_note, encoding="utf-8")
            groups_report.append(
                {
                    "group_id": folder_name,
                    "type": "cluster",
                    "tier": "03_CUM_TRUNG",
                    "count": len(comp),
                    "members": comp,
                    "best_pick": best_mid,
                    "max_pct": round(max_in_cluster, 1),
                    "band": band_tag,
                    "folder": str(c_dir),
                }
            )

        # 2) Xuất các bài đơn lẻ (Hạt giống <= low_threshold hoặc Trùng nhẹ low..high)
        seed_count = 0
        mid_count = 0
        for m in singles:
            m_pct = round(max_pct_of[m], 1)
            top_m = sorted(matches_of[m], key=lambda x: -x[1])[:3]
            if m_pct <= low_threshold:
                seed_count += 1
                g_name = f"NHOM_DOC_LAP_{m}"
                g_dir = dir_seed / g_name
                tier = "01_HAT_GIONG_DOC_LAP"
                g_type = "seed_clean"
            else:
                mid_count += 1
                g_name = f"NHOM_{m}_MAX_{int(round(m_pct))}PCT"
                g_dir = dir_mid / g_name
                tier = "02_TRUNG_NHE"
                g_type = "mild_overlap"
            g_dir.mkdir(parents=True, exist_ok=True)
            _copy_article(m, g_dir)
            note = (
                f"Mã bài: {m}\n"
                f"Mức trùng cao nhất với toàn kho: {m_pct:.1f}%\n"
                f"Các bài gần nhất: " + (", ".join(f"{om} ({op:.1f}%)" for om, op in top_m) or "Chưa có cặp đối chiếu") + "\n"
                f"Ghi chú: Giữ riêng folder này để nếu sau này viết thêm bài mới trùng > {cluster_threshold:.0f}% với {m} sẽ tự động gom vào cùng 1 cụm.\n"
            )
            (g_dir / "_THONG_TIN_NHOM.txt").write_text(note, encoding="utf-8")
            rec_g = {"group_type": g_type, "group_name": g_name, "anchor": m, "max_pct": m_pct}
            new_by_sha[by_id[m]["sha256"]] = rec_g
            new_by_id[m] = rec_g
            groups_report.append(
                {
                    "group_id": g_name,
                    "type": g_type,
                    "tier": tier,
                    "count": 1,
                    "members": [m],
                    "best_pick": m,
                    "max_pct": m_pct,
                    "top_matches": [{"ma_id": om, "pct": op} for om, op in top_m],
                    "folder": str(g_dir),
                }
            )

        _atomic_write_json(self.registry_path, {"by_sha": new_by_sha, "by_id": new_by_id, "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")})
        report = {
            "tao_luc": time.strftime("%Y-%m-%d %H:%M:%S"),
            "projects_dir": str(self.engine.projects_dir),
            "output_dir": str(out_root),
            "low_threshold_pct": low_threshold,
            "cluster_threshold_pct": cluster_threshold,
            "core_lock_pct": eff_core,
            "tong_kich_ban": len(items),
            "so_hat_giong_doc_lap": seed_count,
            "so_trung_nhe": mid_count,
            "so_cum_trung": len(clusters),
            "tong_bai_trong_cum_trung": sum(len(c) for c in clusters),
            "core_lock_hits": core_lock_hits[:50],
            "prefilter_stats": prefilter_stats or {},
            "verbatim_overlaps": [
                {"cap": list(k), "pct": v}
                for k, v in sorted((verbatim_hits or {}).items(), key=lambda x: -x[1])[:50]
            ],
            "groups": groups_report,
            "top_pairs": [
                {"cap": [a, b], "pct": pct}
                for (a, b), pct in sorted(
                    ((p, v) for p, v in pair_scores.items() if p[0] < p[1]),
                    key=lambda x: -x[1],
                )[:50]
            ],
        }
        _atomic_write_json(out_root / "BAO_CAO_PHAN_LOAI.json", report)
        return report

    # ======================================================= CHECK TRÙNG DÀN Ý TRƯỚC KHI VIẾT KỊCH BẢN
    def load_outline_cache(self) -> Dict[str, Dict[str, Any]]:
        if not self.outline_cache_path.exists():
            return {}
        try:
            data = json.loads(self.outline_cache_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def save_outline_cache(self, cache: Dict[str, Dict[str, Any]]) -> None:
        _atomic_write_json(self.outline_cache_path, cache)

    def _extract_outline_fingerprint(
        self,
        ma_id: str,
        outline_text: str,
        title_ja: str = "",
        force: bool = False,
        *,
        use_nine_router: bool = True,
    ) -> Dict[str, str]:
        """Rút trích 10 tiêu chí D1–D10 + Xương sống 120 chữ từ Dàn Ý Step 3 (lưu vào dau_van_tay_dan_y.json)."""
        proj_dir = self.engine.projects_dir / ma_id
        fp_path = proj_dir / OUTLINE_FINGERPRINT_FILE
        sha = _sha256_text(outline_text)
        if not force and fp_path.exists():
            try:
                old = json.loads(fp_path.read_text(encoding="utf-8"))
                if old.get("sha256") == sha and isinstance(old.get("noi_dung"), dict):
                    return old["noi_dung"]
            except Exception:
                pass
        keys = ", ".join(f'"{c}": "..."' for c, _, _ in sc.CONTENT_DIMS)
        prompt = f"""Đọc TOÀN BỘ Dàn Ý (Story Architecture Step 3) dưới đây và mô tả nội dung cốt truyện thật sự bằng tiếng Việt theo đúng 10 tiêu chí + mục XƯƠNG_SỐNG (~100–120 chữ).
Không dùng Python hoặc công cụ. Không dùng tên riêng; gọi nhân vật theo vai trò.
TUYỆT ĐỐI CẤM tóm tắt chung chung sáo rỗng; phải nêu rõ âm mưu, hành động thật, cơ chế lật kèo, vật chứng và hậu quả kẻ xấu.
Mỗi mục viết 1–3 câu thật cụ thể (riêng D3 viết 8–12 bước nhân quả ngắn từ mở đầu đến kết cục):
{sd._dims_text()}
- XƯƠNG_SỐNG: Hoàn cảnh thật -> âm mưu/xung đột -> bước ngoặt -> chứng cứ lật kèo -> kết cục.

Chỉ trả về JSON: {{"XƯƠNG_SỐNG": "...", {keys}}}

Tiêu đề tham khảo: {title_ja}
========== DÀN Ý STEP 3
{outline_text}"""

        def _parse(out: str) -> Dict[str, str]:
            def _flat(v: Any) -> str:
                return " → ".join(str(x) for x in v) if isinstance(v, list) else str(v or "")

            obj = sd.extract_json(out, lambda o: isinstance(o, dict) and all(c in o for c, _, _ in sc.CONTENT_DIMS))
            res = {c: _flat(obj[c]).strip() for c, _, _ in sc.CONTENT_DIMS}
            short = [c for c, v in res.items() if len(v) < 5]
            if short:
                raise ValueError(f"Mô tả dàn ý quá ngắn: {short}")
            spine = _flat(obj.get("XƯƠNG_SỐNG") or obj.get("core_spine") or "").strip()
            res["XƯƠNG_SỐNG"] = spine or df.extract_core_spine(res)
            return res

        res = self.story_service._ask(f"DOCMU_DY_{ma_id}", prompt, _parse, use_nine_router=use_nine_router)
        cfg = nr.load_nine_router_config(self.root_dir)
        _atomic_write_json(
            fp_path,
            {
                "sha256": sha,
                "provider": "9router" if use_nine_router else "chatgpt_web",
                "model": cfg.get("model", "") if use_nine_router else "chatgpt_web",
                "noi_dung": res,
            },
        )
        return res

    def _ensure_outline_and_ref_fingerprints(
        self,
        items: List[Dict[str, Any]],
        force_rescore_all: bool = False,
        *,
        use_nine_router: bool = True,
    ) -> Dict[str, Dict[str, str]]:
        fps: Dict[str, Dict[str, str]] = {}
        todo_scripts: List[Dict[str, Any]] = []
        todo_outlines: List[Dict[str, Any]] = []
        for it in items:
            mid = it["ma_id"]
            if it["kind"] == "existing_script":
                fp_path = Path(it["dir"]) / sd.FINGERPRINT_FILE
                if not force_rescore_all and it["has_fingerprint"] and fp_path.exists():
                    fps[mid] = json.loads(fp_path.read_text(encoding="utf-8"))["noi_dung"]
                else:
                    todo_scripts.append(it)
            else:
                fp_path = Path(it["dir"]) / OUTLINE_FINGERPRINT_FILE
                if not force_rescore_all and it["has_fingerprint"] and fp_path.exists():
                    fps[mid] = json.loads(fp_path.read_text(encoding="utf-8"))["noi_dung"]
                else:
                    todo_outlines.append(it)

        workers = nr.load_nine_router_config(self.root_dir)["workers"] if use_nine_router else 5
        _, init_eng = mr.format_active_engine_label(nr, self.root_dir, self.story_service, use_nine_router)
        if todo_scripts:
            self._set(message=f"Đang dùng {init_eng} rút trích vân tay cho {len(todo_scripts)} kịch bản kho cũ...", progress=10)
            t_sc = time.time()

            def _one_sc(it: Dict[str, Any]) -> Tuple[str, Dict[str, str]]:
                if self.should_stop:
                    raise RuntimeError("Đã dừng theo yêu cầu người dùng.")
                txt = Path(it["script_path"]).read_text(encoding="utf-8", errors="ignore")
                return it["ma_id"], self.story_service._fingerprint(
                    it["ma_id"], txt, use_nine_router=use_nine_router, force=force_rescore_all
                )

            def _on_sc_done(done: int, total: int, item_res: Tuple[str, Dict[str, str]]) -> None:
                mid_d, fp_d = item_res
                fps[mid_d] = fp_d
                _, cur_eng = mr.format_active_engine_label(nr, self.root_dir, self.story_service, use_nine_router)
                eta = mr.format_progress_eta(done, total, time.time() - t_sc)
                pct = 10 + int(11.0 * done / max(1, total))
                self._set(message=f"Đang rút vân tay KB cũ {done}/{total}{eta} | {cur_eng}...", progress=pct)

            self.story_service._parallel([lambda x=x: _one_sc(x) for x in todo_scripts], workers=workers, on_done=_on_sc_done)

        if todo_outlines:
            _, cur_eng_ol = mr.format_active_engine_label(nr, self.root_dir, self.story_service, use_nine_router)
            self._set(message=f"Đang dùng {cur_eng_ol} đọc mù & rút trích vân tay + Xương sống cho {len(todo_outlines)} Dàn Ý...", progress=22)
            t_ol = time.time()

            def _one_ol(it: Dict[str, Any]) -> Tuple[str, Dict[str, str]]:
                if self.should_stop:
                    raise RuntimeError("Đã dừng theo yêu cầu người dùng.")
                txt = Path(it["source_path"]).read_text(encoding="utf-8", errors="ignore")
                return it["ma_id"], self._extract_outline_fingerprint(
                    it["ma_id"], txt, it.get("title_ja", ""), force=force_rescore_all, use_nine_router=use_nine_router
                )

            def _on_ol_done(done: int, total: int, item_res: Tuple[str, Dict[str, str]]) -> None:
                mid_d, fp_d = item_res
                fps[mid_d] = fp_d
                _, cur_eng = mr.format_active_engine_label(nr, self.root_dir, self.story_service, use_nine_router)
                eta = mr.format_progress_eta(done, total, time.time() - t_ol)
                pct = 22 + int(9.0 * done / max(1, total))
                self._set(
                    message=f"Đang rút vân tay Dàn Ý {done}/{total}{eta} | {cur_eng}...",
                    progress=pct,
                )

            self.story_service._parallel([lambda x=x: _one_ol(x) for x in todo_outlines], workers=workers, on_done=_on_ol_done)
        return fps

    def start_check_outlines_async(
        self,
        low_threshold: float = 20.0,
        cluster_threshold: float = OUTLINE_DEFAULT_THRESHOLD,
        recheck_from: float = 25.0,
        mode: Optional[str] = None,
        reclassify_only: bool = False,
        force_rescore_all: bool = False,
        max_scripts: int = 0,
        top_k: Optional[int] = None,
        core_lock_pct: Optional[float] = None,
        provider_mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        eff_thresh = min(float(cluster_threshold or OUTLINE_DEFAULT_THRESHOLD), OUTLINE_DEFAULT_THRESHOLD)
        eff_max_kb = max(0, min(OUTLINE_MAX_COMPARE_SCRIPTS, int(max_scripts or 0)))
        self.story_service.reset_runtime_fallback()
        use_nr, eff_mode, _, _, _, _ = self._resolve_cluster_runtime(
            mode=mode, top_k=top_k, core_lock_pct=core_lock_pct, provider_mode=provider_mode
        )
        eng_lbl = "9router" if use_nr else "5 Nick ChatGPT Web"
        scope_lbl = "100% kho" if eff_max_kb == 0 else f"tối đa {eff_max_kb} KB"
        with self._lock:
            if self.state["running"]:
                return {"ok": False, "message": f"Đang chạy: {self.state['task']}. Vui lòng đợi xong."}
            items_all = scan_kho_outlines(self.engine.projects_dir)
            if not any(it.get("kind") == "new_outline" for it in items_all):
                return {
                    "ok": False,
                    "message": "Chưa có Dàn Ý mới nào (đã xong Step 3 nhưng chưa viết kịch bản) trong kho để kiểm tra.",
                }
            self.should_stop = False
            self.story_service.should_stop = False
            if reclassify_only:
                task_name = f"Chia lại thư mục Dàn Ý (ngưỡng <={eff_thresh:.0f}% · {scope_lbl})"
            elif force_rescore_all:
                task_name = f"Chấm lại 100% Dàn Ý ({eff_mode} · {eng_lbl} · <={eff_thresh:.0f}%)"
            else:
                task_name = f"Check trùng & Chia Folder Dàn Ý ({eff_mode} · {eng_lbl} · {scope_lbl})"
            self.state = {"running": True, "task": task_name, "progress": 0, "message": f"Bắt đầu: {task_name}", "result": None}

        def _worker() -> None:
            try:
                res = self.run_check_outlines_sync(
                    low_threshold=low_threshold,
                    cluster_threshold=eff_thresh,
                    recheck_from=recheck_from,
                    mode=eff_mode,
                    reclassify_only=reclassify_only,
                    force_rescore_all=force_rescore_all,
                    max_scripts=eff_max_kb,
                    top_k=top_k,
                    core_lock_pct=core_lock_pct,
                    provider_mode=provider_mode,
                )
                self._set(
                    running=False,
                    progress=100,
                    result=res,
                    message=(
                        f"Check & Chia Folder Dàn Ý xong ({res['tong_dan_y_moi']} Dàn Ý vs {res['so_kho_cu_doi_chieu']} KB): "
                        f"{res['so_dan_y_dat']} ĐẠT (<={eff_thresh:.0f}%), {res['so_dan_y_trung']} TRÙNG ({res['ty_le_trung_dan_y_pct']}%)."
                    ),
                )
            except Exception as exc:
                log_error("CLUSTER", f"Lỗi Check Dàn Ý: {exc}", exc=exc)
                self._set(running=False, result={"error": str(exc)}, message=f"Lỗi: {exc}")

        threading.Thread(target=_worker, daemon=True).start()
        return {"ok": True, "message": f"Đã bắt đầu: {task_name}."}

    def run_check_outlines_sync(
        self,
        low_threshold: float = 20.0,
        cluster_threshold: float = OUTLINE_DEFAULT_THRESHOLD,
        recheck_from: float = 25.0,
        mode: Optional[str] = None,
        reclassify_only: bool = False,
        force_rescore_all: bool = False,
        max_scripts: int = 0,
        top_k: Optional[int] = None,
        core_lock_pct: Optional[float] = None,
        provider_mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        # Ngưỡng Dàn Ý luôn khóa tối đa 30%; quét 100% toàn bộ new_outlines (không còn cắt cụt 50 bài!)
        eff_thresh = min(float(cluster_threshold or OUTLINE_DEFAULT_THRESHOLD), OUTLINE_DEFAULT_THRESHOLD)
        eff_max_kb = max(0, min(OUTLINE_MAX_COMPARE_SCRIPTS, int(max_scripts or 0)))
        self.story_service.reset_runtime_fallback()
        use_nr, eff_mode, eff_top_k, eff_batch, eff_core, _ = self._resolve_cluster_runtime(
            mode=mode, top_k=top_k, core_lock_pct=core_lock_pct, provider_mode=provider_mode
        )

        items_all = scan_kho_outlines(self.engine.projects_dir)
        new_outlines = [it for it in items_all if it["kind"] == "new_outline"]
        existing_scripts = [it for it in items_all if it["kind"] == "existing_script"]
        if not new_outlines:
            raise RuntimeError("Chưa có Dàn Ý mới nào (đã xong Step 3 nhưng chưa viết kịch bản) trong kho để kiểm tra.")

        def _mtime_key(it: Dict[str, Any]) -> Tuple[float, str]:
            try:
                p = Path(it.get("script_path") or it.get("source_path") or "")
                mt = p.stat().st_mtime if p.exists() else 0.0
            except Exception:
                mt = 0.0
            return (mt, str(it.get("ma_id") or ""))

        existing_scripts.sort(key=_mtime_key, reverse=True)
        if eff_max_kb > 0:
            existing_scripts = existing_scripts[:eff_max_kb]
        items = existing_scripts + new_outlines

        cache = self.load_outline_cache()
        prefilter_stats: Dict[str, Any] = {}
        if not reclassify_only:
            need_any_fp = force_rescore_all or any(not it["has_fingerprint"] for it in items)
            if need_any_fp:
                self._ensure_ai_provider_ready(use_nr)
            fps = self._ensure_outline_and_ref_fingerprints(items, force_rescore_all=force_rescore_all, use_nine_router=use_nr)
            missing_pairs, prefilter_stats = df.select_candidate_pairs(
                query_items=new_outlines,
                pool_items=items,
                fps=fps,
                existing_cache=cache,
                top_k=eff_top_k,
                prefilter_mode=eff_mode,
                force_rescore_all=force_rescore_all,
                embed_cache_path=self.root_dir / "lich_su_truyen" / "embedding_cache.npz",
            )
            if prefilter_stats and eff_mode != "full":
                self._set(
                    message=(
                        f"Phễu Dàn Ý ({prefilter_stats.get('method_used')}): lọc {prefilter_stats.get('raw_possible_pairs')} -> "
                        f"{prefilter_stats.get('selected_pairs')} cặp (-{prefilter_stats.get('savings_pct')}%), cần chấm {len(missing_pairs)} cặp mới..."
                    ),
                    progress=32,
                )
            if missing_pairs:
                self._ensure_ai_provider_ready(use_nr)
                self._score_missing_pairs(
                    items,
                    fps,
                    missing_pairs,
                    cache,
                    recheck_from,
                    cache_saver=self.save_outline_cache,
                    report_prefix="dany",
                    kind_label="DÀN Ý",
                    use_nine_router=use_nr,
                    batch_size=eff_batch,
                )

        self._set(message="Đang phân loại & Chia Dàn Ý ra từng Folder riêng (gồm Khóa Lõi D1..D3)...", progress=92)
        return self.evaluate_outlines_from_cache(
            items=items,
            cache=cache,
            low_threshold=low_threshold,
            cluster_threshold=eff_thresh,
            max_scripts=eff_max_kb,
            core_lock_pct=eff_core,
            prefilter_stats=prefilter_stats,
        )

    def _export_outlines_to_folders(
        self,
        *,
        items_by_id: Dict[str, Dict[str, Any]],
        new_ids: List[str],
        outline_pass: Dict[str, bool],
        outline_reason: Dict[str, str],
        max_pct_of: Dict[str, float],
        best_match_of: Dict[str, str],
        adj_new: Dict[str, List[str]],
        hit_old_of: Dict[str, List[Tuple[str, float]]],
        cluster_threshold: float,
        existing_scripts: Optional[List[Dict[str, Any]]] = None,
    ) -> Tuple[Path, Dict[str, str]]:
        """
        Tự động chia các Dàn Ý thành các Folder tách biệt rõ tại `<classify_output_dir>/DAN_Y_CHIA_FOLDER/`:
        - `01_DAN_Y_DAT_DUOI_30/<ma_id>/`: CHỈ chứa Dàn Ý Đạt (<= 30%) CHƯA đưa đi tạo kịch bản.
        - `02_DAN_Y_TRUNG_TREN_30/CUM_.../`: Các Dàn Ý giống nhau > 30% được gom theo từng cụm trùng.
        - `03_DA_DUA_DI_TAO_KICH_BAN/<ma_id>/`: Các Dàn Ý đã duyệt đưa đi viết KB hoặc đã có Kịch bản xong (vẫn giữ ở kho để Check trùng).
        """
        split_root = self.get_classify_output_dir() / OUTLINE_SPLIT_DIRNAME
        if split_root.exists():
            shutil.rmtree(split_root, ignore_errors=True)
        pass_root = split_root / f"01_DAN_Y_DAT_DUOI_{int(round(cluster_threshold))}"
        dup_root = split_root / f"02_DAN_Y_TRUNG_TREN_{int(round(cluster_threshold))}"
        sent_root = split_root / OUTLINE_SENT_DIRNAME
        pass_root.mkdir(parents=True, exist_ok=True)
        dup_root.mkdir(parents=True, exist_ok=True)
        sent_root.mkdir(parents=True, exist_ok=True)

        folder_by_id: Dict[str, str] = {}
        summary_lines = [
            "=========================================================================",
            f"BẢNG CHIA FOLDER DÀN Ý (CẬP NHẬT: {time.strftime('%Y-%m-%d %H:%M:%S')})",
            f"Ngưỡng khóa Dàn Ý: <= {cluster_threshold:.0f}% ĐẠT | > {cluster_threshold:.0f}% CHẶN TRÙNG",
            "=========================================================================",
            "",
        ]

        def _copy_outline_bundle(mid: str, dst_dir: Path, is_pass: bool, dispatched_lbl: str = "") -> None:
            it = items_by_id.get(mid) or {}
            src_dir = Path(it.get("dir") or "")
            if src_dir.exists() and src_dir.is_dir():
                _copy_project_bundle_files(src_dir, dst_dir, mid)
            else:
                dst_dir.mkdir(parents=True, exist_ok=True)
            st_lbl = dispatched_lbl or (
                "ĐẠT — CHỜ BẠN KIỂM TRA & DUYỆT VIẾT KỊCH BẢN"
                if is_pass
                else "TRÙNG > NGƯỠNG (CẦN ĐỔI DÀN Ý)"
            )
            status_txt = "\n".join([
                f"Mã dự án: {mid}",
                f"Tiêu đề Nhật: {it.get('title_ja', '')}",
                f"Đánh giá Dàn Ý: {st_lbl}",
                f"Độ trùng cốt truyện cao nhất: {max_pct_of.get(mid, 0.0):.1f}% (so với {best_match_of.get(mid) or 'Không'})",
                f"Lý do: {outline_reason.get(mid, '')}",
                f"Thư mục gốc dự án (vẫn lưu Check trùng): {src_dir}",
            ])
            (dst_dir / "TRANG_THAI_DAN_Y.txt").write_text(status_txt, encoding="utf-8")
            folder_by_id[mid] = str(dst_dir)

        dispatched_ids = [m for m in new_ids if bool((items_by_id.get(m) or {}).get("approved_for_script"))]
        dispatched_set = set(dispatched_ids)
        pending_ids = [m for m in new_ids if m not in dispatched_set]

        # 1) Xuất từng Dàn Ý ĐẠT (<= 30%) CHƯA đưa đi tạo KB
        summary_lines.append("1. CÁC FOLDER DÀN Ý ĐẠT CHỜ DUYỆT VIẾT KỊCH BẢN (<= 30%):")
        pass_ids = [m for m in pending_ids if outline_pass.get(m, False)]
        for mid in pass_ids:
            sub = pass_root / mid
            _copy_outline_bundle(mid, sub, True)
            summary_lines.append(f"  - [{mid}] ({max_pct_of.get(mid, 0.0):.1f}%) -> {sub.name}")
        if not pass_ids:
            summary_lines.append("  (Chưa có Dàn Ý nào đạt <= ngưỡng đang chờ)")

        # 2) Gom các Dàn Ý bị chặn (> 30%) CHƯA đưa đi theo từng Cụm trùng hoặc trùng kho cũ
        summary_lines.append("")
        summary_lines.append(f"2. CÁC FOLDER DÀN Ý TRÙNG (> {cluster_threshold:.0f}% — BỊ CHẶN):")
        seen_dup: Set[str] = set()
        cum_idx = 1
        fail_ids = [m for m in pending_ids if not outline_pass.get(m, False)]
        for mid in fail_ids:
            if mid in seen_dup:
                continue
            comp_mems: List[str] = []
            q = deque([mid])
            seen_comp: Set[str] = {mid}
            while q:
                cur = q.popleft()
                comp_mems.append(cur)
                for nxt in adj_new.get(cur, []):
                    if nxt not in seen_comp and nxt not in dispatched_set:
                        seen_comp.add(nxt)
                        q.append(nxt)
            for m in comp_mems:
                seen_dup.add(m)

            if len(comp_mems) >= 2:
                anchor = comp_mems[0]
                cdir = dup_root / f"CUM_{cum_idx:02d}_{anchor}_{len(comp_mems)}BAI"
                cum_idx += 1
                cdir.mkdir(parents=True, exist_ok=True)
                notes = [f"Cụm Dàn Ý giống nhau > {cluster_threshold:.0f}%:"]
                for m in sorted(comp_mems):
                    is_p = bool(outline_pass.get(m, False))
                    if not is_p:
                        _copy_outline_bundle(m, cdir / m, False)
                    notes.append(f"- {m}: {'[ĐẠI DIỆN ĐẠT]' if is_p else '[BỊ CHẶN TRÙNG]'} | max={max_pct_of.get(m, 0.0):.1f}% | {outline_reason.get(m, '')}")
                    summary_lines.append(f"  - [{cdir.name}] {m} ({max_pct_of.get(m, 0.0):.1f}%)")
                (cdir / "_TOM_TAT_CUM.txt").write_text("\n".join(notes), encoding="utf-8")
            else:
                hits = hit_old_of.get(mid) or []
                ref_tag = hits[0][0] if hits else (best_match_of.get(mid) or "REF")
                cdir = dup_root / f"TRUNG_{mid}_vs_{ref_tag}"
                _copy_outline_bundle(mid, cdir, False)
                summary_lines.append(f"  - [{mid}] vs {ref_tag} ({max_pct_of.get(mid, 0.0):.1f}%) -> {cdir.name}")

        # 3) Xuất riêng các bài ĐÃ ĐƯA ĐI TẠO KỊCH BẢN (đã duyệt KB hoặc đã có script_clean.txt)
        summary_lines.append("")
        summary_lines.append(f"3. CÁC BÀI ĐÃ ĐƯA ĐI TẠO KỊCH BẢN (TÁCH RIÊNG SANG {OUTLINE_SENT_DIRNAME} — VẪN GIỮ CHECK TRÙNG):")
        scripted_refs = list(existing_scripts or [])
        for mid in dispatched_ids:
            sub = sent_root / mid
            _copy_outline_bundle(mid, sub, True, dispatched_lbl="ĐÃ DUYỆT ĐƯA ĐI VIẾT KỊCH BẢN (VẪN GIỮ CHECK TRÙNG)")
            summary_lines.append(f"  - [{mid}] (Đã duyệt viết KB) -> {OUTLINE_SENT_DIRNAME}/{mid}")
        for ref in scripted_refs:
            rmid = str(ref.get("ma_id") or "").strip()
            if not rmid:
                continue
            sub = sent_root / rmid
            src_dir = Path(ref.get("dir") or "")
            if src_dir.exists() and src_dir.is_dir():
                _copy_project_bundle_files(src_dir, sub, rmid)
                (sub / "TRANG_THAI_DAN_Y.txt").write_text(
                    "\n".join([
                        f"Mã dự án: {rmid}",
                        f"Tiêu đề Nhật: {ref.get('title_ja', '')}",
                        "Trạng thái: ĐÃ HOÀN THÀNH KỊCH BẢN (TÁCH KHỎI CHỜ · VẪN LƯU CHECK TRÙNG)",
                        f"Thư mục gốc dự án: {src_dir}",
                    ]),
                    encoding="utf-8",
                )
                folder_by_id[rmid] = str(sub)
                summary_lines.append(f"  - [{rmid}] (Đã có kịch bản) -> {OUTLINE_SENT_DIRNAME}/{rmid}")
        if not dispatched_ids and not scripted_refs:
            summary_lines.append("  (Chưa có bài nào đưa đi tạo kịch bản)")

        (split_root / "TOM_TAT_CHIA_DAN_Y.txt").write_text("\n".join(summary_lines), encoding="utf-8")
        return split_root, folder_by_id

    def evaluate_outlines_from_cache(
        self,
        items: List[Dict[str, Any]],
        cache: Dict[str, Dict[str, Any]],
        low_threshold: float = 20.0,
        cluster_threshold: float = OUTLINE_DEFAULT_THRESHOLD,
        max_scripts: int = 0,
        core_lock_pct: Optional[float] = None,
        prefilter_stats: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Phân loại toàn bộ Dàn Ý mới thành ĐẠT (<= 30% & lõi < 50%) / TRÙNG, tự chia Folder và lưu kết quả."""
        cluster_threshold = min(float(cluster_threshold or OUTLINE_DEFAULT_THRESHOLD), OUTLINE_DEFAULT_THRESHOLD)
        eff_core = float(core_lock_pct if core_lock_pct is not None else nr.load_nine_router_config(self.root_dir).get("core_lock_pct", df.DEFAULT_CORE_LOCK_PCT))
        eff_max = max(0, min(OUTLINE_MAX_COMPARE_SCRIPTS, int(max_scripts or 0)))
        new_outlines = [it for it in items if it["kind"] == "new_outline"]
        existing_scripts = [it for it in items if it["kind"] == "existing_script"]
        if eff_max > 0:
            existing_scripts = existing_scripts[:eff_max]
        new_ids = sorted(it["ma_id"] for it in new_outlines)
        by_id = {it["ma_id"]: it for it in items}

        all_pairs_map: Dict[str, float] = {}
        max_pct_of: Dict[str, float] = {m: 0.0 for m in new_ids}
        max_core_of: Dict[str, float] = {m: 0.0 for m in new_ids}
        best_match_of: Dict[str, str] = {m: "" for m in new_ids}
        hit_old_of: Dict[str, List[Tuple[str, float, str]]] = defaultdict(list)
        adj_new: Dict[str, List[str]] = defaultdict(list)
        core_lock_pairs: List[Dict[str, Any]] = []

        # 1) So Dàn Ý mới với nhau (Tổng > threshold HOẶC Khóa Lõi D1..D3 >= 50%)
        for i, a in enumerate(new_outlines):
            for b in new_outlines[i + 1 :]:
                ma, mb = sorted((a["ma_id"], b["ma_id"]))
                rec = cache.get(_pair_key(a["sha256"], b["sha256"]))
                if rec is None:
                    continue
                pct, core_pct = df.load_cached_pair_metrics(rec, sc.CONTENT_DIMS)
                all_pairs_map[f"{ma}|{mb}"] = pct
                is_dup, dup_reason = df.pair_is_duplicate(
                    pct, core_pct, cluster_threshold=cluster_threshold, core_lock_pct=eff_core
                )
                if core_pct is not None:
                    max_core_of[ma] = max(max_core_of[ma], core_pct)
                    max_core_of[mb] = max(max_core_of[mb], core_pct)
                if pct > max_pct_of[ma] or (dup_reason == "core_lock" and not best_match_of[ma]):
                    max_pct_of[ma] = max(max_pct_of[ma], pct)
                    best_match_of[ma] = mb
                if pct > max_pct_of[mb] or (dup_reason == "core_lock" and not best_match_of[mb]):
                    max_pct_of[mb] = max(max_pct_of[mb], pct)
                    best_match_of[mb] = ma
                if is_dup:
                    adj_new[ma].append(mb)
                    adj_new[mb].append(ma)
                    if dup_reason == "core_lock":
                        core_lock_pairs.append({"cap": [ma, mb], "pct": pct, "core_pct": core_pct})

        # 2) So Dàn Ý mới với toàn bộ Kịch Bản kho cũ (hoặc giới hạn nếu eff_max > 0)
        for ol in new_outlines:
            mid = ol["ma_id"]
            for ref in existing_scripts:
                rid = ref["ma_id"]
                rec = cache.get(_pair_key(ol["sha256"], ref["sha256"]))
                if rec is None:
                    continue
                pct, core_pct = df.load_cached_pair_metrics(rec, sc.CONTENT_DIMS)
                p_sorted = sorted((mid, rid))
                all_pairs_map[f"{p_sorted[0]}|{p_sorted[1]}"] = pct
                is_dup, dup_reason = df.pair_is_duplicate(
                    pct, core_pct, cluster_threshold=cluster_threshold, core_lock_pct=eff_core
                )
                if core_pct is not None:
                    max_core_of[mid] = max(max_core_of[mid], core_pct)
                if pct > max_pct_of[mid] or (dup_reason == "core_lock" and not best_match_of[mid]):
                    max_pct_of[mid] = max(max_pct_of[mid], pct)
                    best_match_of[mid] = rid
                if is_dup:
                    tag = f"Khóa Lõi {core_pct:.0f}%" if dup_reason == "core_lock" and core_pct is not None else f"{pct:.0f}%"
                    hit_old_of[mid].append((rid, pct, tag))
                    if dup_reason == "core_lock":
                        core_lock_pairs.append({"cap": list(p_sorted), "pct": pct, "core_pct": core_pct})

        # 3) Quyết định bài Đạt vs Trùng:
        outline_pass: Dict[str, bool] = {}
        outline_reason: Dict[str, str] = {}
        seen_n: Set[str] = set()
        for mid in new_ids:
            if mid in seen_n:
                continue
            q = deque([mid])
            comp = []
            seen_n.add(mid)
            while q:
                cur = q.popleft()
                comp.append(cur)
                for nxt in adj_new[cur]:
                    if nxt not in seen_n:
                        seen_n.add(nxt)
                        q.append(nxt)
            comp.sort()
            clean_cands = [m for m in comp if not hit_old_of[m]]
            for m in comp:
                if hit_old_of[m]:
                    old_str = ", ".join(f"{r} ({tg})" for r, _, tg in sorted(hit_old_of[m], key=lambda x: -x[1])[:3])
                    outline_pass[m] = False
                    outline_reason[m] = f"Trùng cốt truyện kho cũ (>{cluster_threshold:.0f}% hoặc Lõi D1..D3 >= {eff_core:.0f}%): {old_str}"
            if len(clean_cands) == 1:
                m = clean_cands[0]
                outline_pass[m] = True
                outline_reason[m] = "Độc lập sạch" if max_pct_of[m] <= low_threshold else f"Đạt (cốt truyện khác, trùng {max_pct_of[m]:.0f}% <= {cluster_threshold:.0f}%)"
            elif len(clean_cands) >= 2:
                clean_cands.sort(key=lambda m: (0 if by_id[m].get("approved_for_script") else 1, max_pct_of[m], m))
                keep = clean_cands[0]
                outline_pass[keep] = True
                outline_reason[keep] = f"Giữ đại diện nhóm ({len(clean_cands)} dàn ý giống ngưỡng/Lõi D1..D3)"
                for drop in clean_cands[1:]:
                    outline_pass[drop] = False
                    c_note = f", Lõi {max_core_of[drop]:.0f}%" if max_core_of[drop] >= eff_core else ""
                    outline_reason[drop] = f"Trùng dàn ý trong đợt với {keep} ({max_pct_of[drop]:.0f}%{c_note})"

        # 4) Tự động chia toàn bộ Dàn Ý thành các Folder riêng
        split_root, folder_by_id = self._export_outlines_to_folders(
            items_by_id=by_id,
            new_ids=new_ids,
            outline_pass=outline_pass,
            outline_reason=outline_reason,
            max_pct_of=max_pct_of,
            best_match_of=best_match_of,
            adj_new=adj_new,
            hit_old_of=defaultdict(list, {k: [(r, p) for r, p, _ in v] for k, v in hit_old_of.items()}),
            cluster_threshold=cluster_threshold,
            existing_scripts=existing_scripts,
        )

        # Cập nhật trạng thái + đường dẫn folder lên saved_ideas.json
        ds_dat: List[str] = []
        ds_trung: List[str] = []
        detail_rows: List[Dict[str, Any]] = []
        for mid in new_ids:
            ok = bool(outline_pass.get(mid, False))
            pct = round(max_pct_of[mid], 1)
            cpct = round(max_core_of[mid], 1)
            m_with = best_match_of[mid]
            reason = outline_reason.get(mid, "")
            fpath = folder_by_id.get(mid, "")
            if ok:
                ds_dat.append(mid)
                step_txt = f"🟢 DY ĐẠT ({pct:.0f}%)" if pct <= low_threshold else f"🟡 DY ĐẠT ({pct:.0f}%)"
            else:
                ds_trung.append(mid)
                step_txt = f"🔴 DY TRÙNG ({pct:.0f}% vs {m_with})"
            try:
                self.engine._update_idea_record(
                    mid,
                    has_outline=True,
                    outline_pass=ok,
                    outline_max_pct=pct,
                    outline_match_with=m_with,
                    outline_reason=reason,
                    outline_folder_path=fpath,
                    current_step=step_txt,
                )
            except Exception:
                pass
            detail_rows.append(
                {
                    "ma_id": mid,
                    "title_ja": by_id[mid]["title_ja"],
                    "outline_pass": ok,
                    "approved_for_script": bool(by_id[mid].get("approved_for_script")),
                    "max_pct": pct,
                    "core_max_pct": cpct,
                    "core_blocked": bool((not ok) and float(cpct) >= eff_core),
                    "match_with": m_with,
                    "reason": reason,
                    "folder_path": fpath,
                }
            )

        vals_of_new = [max_pct_of[m] for m in new_ids]
        pair_vals_over = sum(1 for v in all_pairs_map.values() if v > cluster_threshold)
        report = {
            "tao_luc": time.strftime("%Y-%m-%d %H:%M:%S"),
            "loai": "check_dan_y",
            "low_threshold_pct": low_threshold,
            "cluster_threshold_pct": cluster_threshold,
            "core_lock_pct": eff_core,
            "max_compare_scripts": eff_max,
            "tong_dan_y_moi": len(new_ids),
            "so_kho_cu_doi_chieu": len(existing_scripts),
            "so_dan_y_dat": len(ds_dat),
            "so_dan_y_trung": len(ds_trung),
            "ty_le_trung_dan_y_pct": round(100.0 * len(ds_trung) / len(new_ids), 1) if new_ids else 0.0,
            "so_cap_vuot_nguong": pair_vals_over,
            "core_lock_hits": core_lock_pairs[:50],
            "prefilter_stats": prefilter_stats or {},
            "trung_cao_nhat_pct": round(max(vals_of_new, default=0.0), 1),
            "trung_trung_binh_pct": round(sum(vals_of_new) / len(vals_of_new), 1) if vals_of_new else 0.0,
            "outline_split_dir": str(split_root),
            "ds_dat": ds_dat,
            "ds_trung": ds_trung,
            "chi_tiet_bai": detail_rows,
            "top_pairs": [
                {"cap": k.split("|"), "pct": v}
                for k, v in sorted(all_pairs_map.items(), key=lambda x: -x[1])[:50]
            ],
            "all_pairs": all_pairs_map,
        }
        _atomic_write_json(self.outline_report_path, report)
        return report

    def run_backtest_prefilter(
        self,
        *,
        kind: str = "outlines",
        min_positive_pct: float = 25.0,
        top_k: int = df.DEFAULT_TOP_K,
        prefilter_mode: str = "hybrid",
    ) -> Dict[str, Any]:
        """Kiểm chứng Recall của Phễu Lọc trên dữ liệu đã chấm trong cache hiện tại."""
        if kind == "scripts":
            items = scan_kho_scripts(self.engine.projects_dir)
            cache = self.load_pair_cache()
            fp_fname = sd.FINGERPRINT_FILE
        else:
            items = scan_kho_outlines(self.engine.projects_dir)
            cache = self.load_outline_cache()
            fp_fname = OUTLINE_FINGERPRINT_FILE
        fps: Dict[str, Dict[str, Any]] = {}
        for it in items:
            mid = str(it["ma_id"])
            p = Path(it["dir"]) / (sd.FINGERPRINT_FILE if it.get("kind") == "existing_script" else fp_fname)
            if p.is_file():
                try:
                    fps[mid] = json.loads(p.read_text(encoding="utf-8-sig")).get("noi_dung") or {}
                except Exception:
                    pass
        return df.backtest_prefilter_recall(
            items=items,
            fps=fps,
            full_cache=cache,
            min_positive_pct=min_positive_pct,
            top_k=top_k,
            prefilter_mode=prefilter_mode,
            embed_cache_path=self.root_dir / "lich_su_truyen" / "embedding_cache.npz",
            allow_embed_download=False,
        )

