# -*- coding: utf-8 -*-
"""
CHECK TRÙNG TOÀN BỘ KHO & PHÂN LOẠI THEO CỤM / HẠT GIỐNG TĂNG TIẾN (MEXICO ÔNG GIÀ).

Chức năng chính:
1. Quét toàn bộ kịch bản trong `projects_kho/` (bài mới viết + bài cũ nhập từ TES / D:\\20-9 / Mexico ông già).
2. Tận dụng cache dấu vân tay (`dau_van_tay_noi_dung.json` theo SHA256) và cache điểm từng cặp
   (`lich_su_truyen/pair_scores_cache.json` theo cặp SHA256) để không chấm lại các cặp cũ.
3. Phân loại thành 3 tầng trong `KHO_PHAN_LOAI/` (chỉ COPY gói sạch 5 nhóm file, giữ nguyên nguồn):
   - `01_HAT_GIONG_DOC_LAP_DUOI_{L}/` (<= 20% — Hạt giống độc lập sạch)
   - `02_TRUNG_NHE_{L}_{H}/` (21% - 35% — Trùng nhẹ)
   - `03_CUM_TRUNG_TREN_{H}/` (> 35% — Cụm trùng cần chọn 1 bài / viết lại)
4. Check trùng Dàn Ý trước khi duyệt viết Kịch bản (`DAN_Y_CHIA_FOLDER/`):
   - `01_DAN_Y_DAT_DUOI_30/<ma_id>/`
   - `02_DAN_Y_TRUNG_TREN_30/`
   - `03_DA_DUA_DI_TAO_KICH_BAN/<ma_id>/`
"""
from __future__ import annotations

import hashlib
import json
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
from . import padre_v52_diversity as v52
from . import script_quality_gate as sqg
from . import story_diversity as sd
from .logger_service import log_error, log_info, log_warn

sc = sd.sc

OUTLINE_FINGERPRINT_FILE = "dau_van_tay_dan_y.json"
OUTLINE_DEFAULT_THRESHOLD = 30.0
OUTLINE_MAX_COMPARE_SCRIPTS = 5000
OUTLINE_SPLIT_DIRNAME = "DAN_Y_CHIA_FOLDER"
OUTLINE_SENT_DIRNAME = "03_DA_DUA_DI_TAO_KICH_BAN"

BUNDLE_COPY_FILES = (
    "script_clean.txt",
    "00_TIEU_DE_VA_SEO_YOUTUBE.txt",
    "THUMBNAIL-NENXANH.png",
    "green_plate_version.txt",
    "idea_info.json",
    "dau_van_tay_noi_dung.json",
    OUTLINE_FINGERPRINT_FILE,
    "candidate_v52.json",
    "outline_sha256.txt",
)


def pure_char_count(text: str) -> int:
    try:
        return int(sqg.count_script_metrics(text).get("body_chars", 0))
    except Exception:
        return len(re.sub(r"\[PART\s+\d+[^\]]*\]", "", str(text or ""), flags=re.IGNORECASE).strip())


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{time.time_ns()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _pair_key(sha_a: str, sha_b: str) -> str:
    a, b = sorted((str(sha_a), str(sha_b)))
    return f"{a}|{b}"


def _find_script_file(proj_dir: Path, ma_id: str) -> Optional[Path]:
    direct = proj_dir / "script_clean.txt"
    if direct.exists() and direct.is_file():
        return direct
    for cand in (
        proj_dir / f"{ma_id}_KICH_BAN.txt",
        proj_dir / f"{ma_id}_KB.txt",
        proj_dir / "renders" / f"{ma_id}_KICH_BAN.txt",
        proj_dir / "renders" / f"{ma_id}_KB.txt",
    ):
        if cand.exists() and cand.is_file():
            return cand
    renders = proj_dir / "renders"
    if renders.exists() and renders.is_dir():
        kb_files = sorted(
            [p for p in renders.glob("*.txt") if "seo" not in p.name.lower() and p.stat().st_size >= 3000],
            key=lambda p: p.stat().st_size,
            reverse=True,
        )
        if kb_files:
            return kb_files[0]
    ignored_prefixes = (
        "step2", "step3", "step4", "step5", "step6",
        "00_", "seo", "part_a", "part_b", "part_c",
        "title_handoff", "title_", "blueprint", "timestamps",
        "trang_thai", "bao_cao", "tom_tat", "_",
    )
    ignored_substrings = ("seo", "handoff", "outline", "prompt", "audit")
    txt_cands = [
        p
        for p in proj_dir.glob("*.txt")
        if p.is_file()
        and not p.name.lower().startswith(ignored_prefixes)
        and not any(tok in p.name.lower() for tok in ignored_substrings)
        and p.name.lower() not in {"outline_sha256.txt", "green_plate_version.txt", "trang_thai_dan_y.txt"}
    ]
    if txt_cands:
        txt_cands.sort(key=lambda p: p.stat().st_size, reverse=True)
        if txt_cands[0].stat().st_size >= 2000:
            return txt_cands[0]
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
    seo_globs = sorted(proj_dir.glob("*_SEO.txt"))
    return seo_globs[0] if seo_globs else None


def _find_green_file(proj_dir: Path) -> Optional[Path]:
    for cand in (
        proj_dir / "THUMBNAIL-NENXANH.png",
        proj_dir / "renders" / "THUMBNAIL-NENXANH.png",
    ):
        if cand.exists() and cand.is_file():
            return cand
    return None


def _copy_project_bundle_files(
    src_dir: Path,
    dst_dir: Path,
    ma_id: str,
    renders_dir: Optional[Path] = None,
) -> bool:
    src_path = Path(src_dir)
    dst_dir.mkdir(parents=True, exist_ok=True)
    copied_any = False
    has_sc = _find_script_file(src_path, ma_id) is not None

    if has_sc:
        for fname in BUNDLE_COPY_FILES:
            sf = src_path / fname
            if sf.exists() and sf.is_file():
                shutil.copy2(sf, dst_dir / fname)
                copied_any = True
        if not (dst_dir / "script_clean.txt").exists():
            sc_f = _find_script_file(src_path, ma_id)
            if sc_f and sc_f.exists():
                shutil.copy2(sc_f, dst_dir / "script_clean.txt")
                copied_any = True
        if not (dst_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt").exists():
            seo_f = _find_seo_file(src_path, ma_id)
            if seo_f and seo_f.exists():
                shutil.copy2(seo_f, dst_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt")
                copied_any = True
        if not (dst_dir / "THUMBNAIL-NENXANH.png").exists():
            gr_f = _find_green_file(src_path)
            if gr_f and gr_f.exists():
                shutil.copy2(gr_f, dst_dir / "THUMBNAIL-NENXANH.png")
                copied_any = True
        for stale in (
            f"{ma_id}_KICH_BAN.txt",
            f"{ma_id}_KB.txt",
            f"{ma_id}_SEO.txt",
            "seo_publish_pack.txt",
            "step2_title_thumbnail.txt",
            "step3_architecture.txt",
            "step4_audit_report.txt",
            "step5_audit_report.txt",
            "title_handoff_22_fields.txt",
            "THUMBNAIL.png",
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
            "candidate_v52.json",
            "outline_sha256.txt",
        ):
            sf = src_path / fname
            if sf.exists() and sf.is_file():
                shutil.copy2(sf, dst_dir / fname)
                copied_any = True
    return copied_any


def _remove_ma_from_pending_split_folders(classify_output_dir: Path, ma_id: str) -> None:
    """Chỉ gỡ bản chờ duyệt ở 01_DAN_Y_DAT_*; giữ nguyên thành viên trong các Cụm 02_DAN_Y_TRUNG_*."""
    split_root = Path(classify_output_dir).resolve() / OUTLINE_SPLIT_DIRNAME
    if not split_root.exists():
        return
    for d in split_root.glob("01_DAN_Y_DAT_*"):
        cand = d / ma_id
        if cand.exists() and cand.is_dir():
            shutil.rmtree(cand, ignore_errors=True)


def move_outline_to_scripted_folder(
    classify_output_dir: Path,
    ma_id: str,
    proj_dir: Path,
    approved: bool = True,
    explicit_folder: Optional[str] = None,
) -> Optional[str]:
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
        (sent_dir / "TRANG_THAI_DAN_Y.txt").write_text(
            "\n".join([
                f"Mã dự án: {ma_id}",
                "Trạng thái: ĐÃ ĐƯA ĐI TẠO KỊCH BẢN (ĐÃ TÁCH KHỎI DANH SÁCH CHỜ)",
                f"Cập nhật lúc: {time.strftime('%Y-%m-%d %H:%M:%S')}",
                f"Kho gốc (vẫn giữ Check trùng): {src_dir}",
            ]),
            encoding="utf-8",
        )
        return str(sent_dir)

    if _find_script_file(src_dir, ma_id) is not None:
        return str(sent_dir) if sent_dir.exists() else None
    if sent_dir.exists():
        shutil.rmtree(sent_dir, ignore_errors=True)
    if split_root.exists() and (src_dir / "step3_architecture.txt").exists():
        _copy_project_bundle_files(src_dir, pending_dir, ma_id)
        (pending_dir / "TRANG_THAI_DAN_Y.txt").write_text(
            f"Mã dự án: {ma_id}\nTrạng thái: ĐÃ HOÀN VỀ CHỜ DUYỆT\nKho gốc: {src_dir}\n",
            encoding="utf-8",
        )
        return str(pending_dir)
    return None


def sync_scripted_items_in_split_dir(classify_output_dir: Path, projects_dir: Path) -> None:
    split_root = Path(classify_output_dir).resolve() / OUTLINE_SPLIT_DIRNAME
    if not split_root.exists() or not Path(projects_dir).exists():
        return
    for d in sorted(Path(projects_dir).iterdir(), key=lambda p: p.name.lower()):
        if not d.is_dir() or d.name.startswith((".", "_")):
            continue
        ma_id = d.name
        has_sc = _find_script_file(d, ma_id) is not None
        approved = False
        ol_cluster_id = ""
        info_p = d / "idea_info.json"
        if info_p.exists():
            try:
                info_obj = json.loads(info_p.read_text(encoding="utf-8-sig"))
                approved = bool(info_obj.get("approved_for_script"))
                ol_cluster_id = str(info_obj.get("outline_cluster_id") or "").strip()
            except Exception:
                pass
        if has_sc or approved:
            target = split_root / OUTLINE_SENT_DIRNAME / ma_id
            _copy_project_bundle_files(d, target, ma_id)
            _remove_ma_from_pending_split_folders(classify_output_dir, ma_id)
            if has_sc:
                df.sync_script_into_cluster_folders(
                    classify_output_dir=classify_output_dir,
                    ma_id=ma_id,
                    proj_dir=d,
                    copy_bundle_fn=_copy_project_bundle_files,
                    sent_dirname=OUTLINE_SENT_DIRNAME,
                    split_dirname=OUTLINE_SPLIT_DIRNAME,
                    outline_cluster_id=ol_cluster_id,
                )


def sync_script_bundle_to_outline_folder(
    classify_output_dir: Path,
    ma_id: str,
    proj_dir: Path,
    outline_cluster_id: Optional[str] = None,
) -> Optional[str]:
    src_dir = Path(proj_dir)
    if not src_dir.exists():
        return None
    split_root = Path(classify_output_dir).resolve() / OUTLINE_SPLIT_DIRNAME
    target_dir = split_root / OUTLINE_SENT_DIRNAME / ma_id
    _copy_project_bundle_files(src_dir, target_dir, ma_id)
    _remove_ma_from_pending_split_folders(classify_output_dir, ma_id)
    (target_dir / "TRANG_THAI_DAN_Y.txt").write_text(
        f"Mã dự án: {ma_id}\nTrạng thái: ĐÃ HOÀN THÀNH KỊCH BẢN + SEO + NỀN XANH\nKho gốc: {src_dir}\n",
        encoding="utf-8",
    )
    cl_synced = df.sync_script_into_cluster_folders(
        classify_output_dir=classify_output_dir,
        ma_id=ma_id,
        proj_dir=src_dir,
        copy_bundle_fn=_copy_project_bundle_files,
        sent_dirname=OUTLINE_SENT_DIRNAME,
        split_dirname=OUTLINE_SPLIT_DIRNAME,
        outline_cluster_id=str(outline_cluster_id or ""),
    )
    return cl_synced[0] if cl_synced else str(target_dir)


def scan_kho_scripts(projects_dir: Path) -> List[Dict[str, Any]]:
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
        text = sc_path.read_text(encoding="utf-8-sig", errors="ignore")
        p_chars = pure_char_count(text)
        if p_chars < 1500:
            continue
        sha = _sha256_text(text)
        seo_path = _find_seo_file(d, ma_id)
        green_path = _find_green_file(d)
        idea_path = d / "idea_info.json"
        title_es = ""
        if idea_path.exists():
            try:
                info = json.loads(idea_path.read_text(encoding="utf-8-sig"))
                title_es = str(
                    info.get("locked_title") or info.get("draft_title_ja") or info.get("title") or ""
                ).strip()
            except Exception:
                pass
        fp_path = d / sd.FINGERPRINT_FILE
        has_fp = False
        if fp_path.exists():
            try:
                fp_obj = json.loads(fp_path.read_text(encoding="utf-8-sig"))
                has_fp = fp_obj.get("sha256") == sha and isinstance(fp_obj.get("noi_dung"), dict)
            except Exception:
                pass
        items.append(
            {
                "ma_id": ma_id,
                "dir": str(d),
                "script_path": str(sc_path),
                "sha256": sha,
                "pure_chars": p_chars,
                "has_seo": seo_path is not None,
                "seo_path": str(seo_path) if seo_path else "",
                "has_green": green_path is not None,
                "green_path": str(green_path) if green_path else "",
                "has_fingerprint": has_fp,
                "title_ja": title_es,
                "title_es": title_es,
            }
        )
    return items


def scan_kho_outlines(projects_dir: Path) -> List[Dict[str, Any]]:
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
        sc_text = ""
        if sc_path is not None:
            sc_text = sc_path.read_text(encoding="utf-8-sig", errors="ignore")
            if pure_char_count(sc_text) >= 1500:
                has_valid_script = True
        title_es = ""
        approved_for_script = False
        idea_path = d / "idea_info.json"
        if idea_path.exists():
            try:
                info = json.loads(idea_path.read_text(encoding="utf-8-sig"))
                title_es = str(
                    info.get("locked_title") or info.get("draft_title_ja") or info.get("title") or ""
                ).strip()
                approved_for_script = bool(info.get("approved_for_script") is True)
            except Exception:
                pass

        if has_valid_script and sc_path is not None:
            sha = _sha256_text(sc_text)
            fp_path = d / sd.FINGERPRINT_FILE
            has_fp = False
            if fp_path.exists():
                try:
                    fp_obj = json.loads(fp_path.read_text(encoding="utf-8-sig"))
                    has_fp = fp_obj.get("sha256") == sha and isinstance(fp_obj.get("noi_dung"), dict)
                except Exception:
                    pass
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
                    "title_ja": title_es,
                    "title_es": title_es,
                }
            )
        elif s3_path.exists() and s3_path.stat().st_size >= 500:
            s3_text = s3_path.read_text(encoding="utf-8-sig", errors="ignore")
            sha = _sha256_text(s3_text)
            fp_path = d / OUTLINE_FINGERPRINT_FILE
            has_fp = False
            if fp_path.exists():
                try:
                    fp_obj = json.loads(fp_path.read_text(encoding="utf-8-sig"))
                    has_fp = fp_obj.get("sha256") == sha and isinstance(fp_obj.get("noi_dung"), dict)
                except Exception:
                    pass
            out.append(
                {
                    "ma_id": ma_id,
                    "kind": "new_outline",
                    "approved_for_script": approved_for_script,
                    "dir": str(d),
                    "source_path": str(s3_path),
                    "sha256": sha,
                    "has_fingerprint": has_fp,
                    "title_ja": title_es,
                    "title_es": title_es,
                }
            )
    return out


def import_external_folder_to_kho(source_dir: str, projects_dir: Path) -> Dict[str, Any]:
    """
    Nhập bản sao kịch bản từ thư mục bên ngoài (`TES`, `D:\\20-9`, `D:\\Mexico ông già\\projects`...)
    vào `projects_kho/` để check trùng chung. Luôn chỉ ĐỌC từ nguồn, KHÔNG xóa/sửa thư mục gốc.
    """
    src = Path(source_dir).resolve()
    if not src.exists() or not src.is_dir():
        raise ValueError(f"Thư mục nguồn không tồn tại: {source_dir}")
    projects_dir = Path(projects_dir).resolve()
    projects_dir.mkdir(parents=True, exist_ok=True)
    if src == projects_dir:
        raise ValueError("Thư mục nguồn trùng chính thư mục projects_kho.")

    imported: List[str] = []
    skipped_same: List[str] = []

    def _copy_dir_item(s_dir: Path, ma_id: str) -> None:
        sc_f = _find_script_file(s_dir, ma_id)
        if sc_f is None:
            return
        text = sc_f.read_text(encoding="utf-8-sig", errors="ignore")
        if pure_char_count(text) < 1500:
            return
        src_sha = _sha256_text(text)
        target_id = re.sub(r'[\\/:*?"<>|]+', "_", ma_id.strip())
        dst_dir = projects_dir / target_id
        if dst_dir.exists():
            existing_sc = _find_script_file(dst_dir, target_id)
            if existing_sc and _sha256_text(existing_sc.read_text(encoding="utf-8-sig", errors="ignore")) == src_sha:
                for extra_name in (sd.FINGERPRINT_FILE, "00_TIEU_DE_VA_SEO_YOUTUBE.txt", "idea_info.json", "THUMBNAIL-NENXANH.png"):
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
        _copy_project_bundle_files(s_dir, dst_dir, ma_id)
        imported.append(target_id)

    if _find_script_file(src, src.name) is not None:
        _copy_dir_item(src, src.name)
    else:
        for sub in sorted(src.iterdir(), key=lambda p: p.name.lower()):
            if sub.is_dir() and not sub.name.startswith((".", "_")):
                _copy_dir_item(sub, sub.name)
        for txt in sorted(src.glob("*.txt"), key=lambda p: p.name.lower()):
            nl = txt.name.lower()
            if nl.startswith(("step", "00_", "_")) or "_seo" in nl:
                continue
            raw = txt.read_text(encoding="utf-8-sig", errors="ignore")
            if pure_char_count(raw) < 1500:
                continue
            mid = re.sub(r"(_KICH_BAN|_KB|_clean|_script)$", "", txt.stem, flags=re.IGNORECASE)
            dst_dir = projects_dir / mid
            if dst_dir.exists():
                existing_sc = _find_script_file(dst_dir, mid)
                if existing_sc and _sha256_text(existing_sc.read_text(encoding="utf-8-sig", errors="ignore")) == _sha256_text(raw):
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


class ClusterClassifierService:
    """Điều phối Check Trùng kho kịch bản + Check Trùng Dàn Ý <= 30% + DAN_Y_CHIA_FOLDER."""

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
            "message": "Sẵn sàng kiểm tra trùng kho kịch bản & dàn ý Mexico Ông Già.",
            "result": None,
        }

    def get_classify_output_dir(self) -> Path:
        cfg_file = self.root_dir / "config.json"
        if cfg_file.exists():
            try:
                cfg = json.loads(cfg_file.read_text(encoding="utf-8-sig"))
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
                cfg = json.loads(cfg_file.read_text(encoding="utf-8-sig"))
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
            data = json.loads(self.cache_path.read_text(encoding="utf-8-sig"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def save_pair_cache(self, cache: Dict[str, Dict[str, Any]]) -> None:
        _atomic_write_json(self.cache_path, cache)

    def load_outline_cache(self) -> Dict[str, Dict[str, Any]]:
        if not self.outline_cache_path.exists():
            return {}
        try:
            data = json.loads(self.outline_cache_path.read_text(encoding="utf-8-sig"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def save_outline_cache(self, cache: Dict[str, Dict[str, Any]]) -> None:
        _atomic_write_json(self.outline_cache_path, cache)

    def load_registry(self) -> Dict[str, Any]:
        if not self.registry_path.exists():
            return {"by_sha": {}, "by_id": {}}
        try:
            data = json.loads(self.registry_path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                data.setdefault("by_sha", {})
                data.setdefault("by_id", {})
                return data
        except Exception:
            pass
        return {"by_sha": {}, "by_id": {}}

    def get_latest_report(self) -> Optional[Dict[str, Any]]:
        rep = self.get_classify_output_dir() / "BAO_CAO_PHAN_LOAI.json"
        if rep.exists():
            try:
                return json.loads(rep.read_text(encoding="utf-8-sig"))
            except Exception:
                pass
        return None

    def get_latest_outline_report(self) -> Optional[Dict[str, Any]]:
        if self.outline_report_path.exists():
            try:
                return json.loads(self.outline_report_path.read_text(encoding="utf-8-sig"))
            except Exception:
                pass
        return None

    def build_outline_vs_script_comparison(self) -> Optional[Dict[str, Any]]:
        """Đối chiếu tỷ lệ trùng & mức trùng giữa vòng Dàn Ý vs sau khi viết Kịch Bản."""
        out_rep = self.get_latest_outline_report()
        sc_rep = self.get_latest_report()
        if not out_rep and not sc_rep:
            return None

        out_pairs = out_rep.get("all_pairs", {}) if out_rep else {}
        sc_pairs: Dict[str, float] = {}
        if sc_rep:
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

        thresh_sc = float(sc_rep.get("cluster_threshold_pct", 35.0)) if sc_rep else 35.0
        top_sc_pairs = sc_rep.get("top_pairs", []) if sc_rep else []
        return {
            "co_bao_cao_dan_y": bool(out_rep),
            "co_bao_cao_kich_ban": bool(sc_rep),
            "dan_y": {
                "tong_dan_y_moi": out_rep.get("tong_dan_y_moi", 0) if out_rep else 0,
                "so_dan_y_dat": out_rep.get("so_dan_y_dat", 0) if out_rep else 0,
                "so_dan_y_trung": out_rep.get("so_dan_y_trung", 0) if out_rep else 0,
                "ty_le_bai_trung_pct": out_rep.get("ty_le_trung_dan_y_pct", 0.0) if out_rep else 0.0,
                "so_cap_vuot_nguong": sum(1 for v in out_pairs.values() if float(v) > float(out_rep.get("threshold_pct", 30.0))) if out_rep else 0,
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
                "so_cap_vuot_nguong": sum(1 for p in top_sc_pairs if float(p.get("pct", 0.0)) > thresh_sc),
                "trung_cao_nhat_pct": max((float(p.get("pct", 0.0)) for p in top_sc_pairs), default=0.0),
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
        cfg_file = self.root_dir / "config.json"
        low_cfg, cls_cfg, ol_cfg = 20.0, 35.0, 30.0
        if cfg_file.exists():
            try:
                cd = json.loads(cfg_file.read_text(encoding="utf-8-sig"))
                low_cfg = float(cd.get("low_threshold_pct", 20.0) or 20.0)
                cls_cfg = float(cd.get("cluster_threshold_pct", 35.0) or 35.0)
                ol_cfg = float(cd.get("outline_threshold_pct", 30.0) or 30.0)
            except Exception:
                pass
        return {
            "projects_dir": str(self.engine.projects_dir),
            "classify_output_dir": str(self.get_classify_output_dir()),
            "outline_split_dir": str(self.get_classify_output_dir() / OUTLINE_SPLIT_DIRNAME),
            "outline_sent_dir": str(self.get_classify_output_dir() / OUTLINE_SPLIT_DIRNAME / OUTLINE_SENT_DIRNAME),
            "low_threshold_pct": low_cfg,
            "cluster_threshold_pct": cls_cfg,
            "outline_threshold_pct": ol_cfg,
            "total_scripts": len(items),
            "new_outlines_count": len(new_outlines),
            "pending_outlines_count": len(pending_outlines),
            "dispatched_outlines_count": len(dispatched_outlines) + len(items),
            "with_fingerprint": sum(1 for x in items if x["has_fingerprint"]),
            "with_seo": sum(1 for x in items if x["has_seo"]),
            "with_green": sum(1 for x in items if x.get("has_green")),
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
                    "has_green": x.get("has_green", False),
                    "has_fingerprint": x["has_fingerprint"],
                }
                for x in items
            ],
            "outline_items": [
                {
                    "ma_id": x["ma_id"],
                    "title_ja": x.get("title_ja", ""),
                    "title_es": x.get("title_ja", ""),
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

    def _ensure_ai_provider_ready(self, use_nine_router: bool, needed_jobs: int = 1) -> None:
        if use_nine_router:
            nr.validate_nine_router_ready(self.root_dir)
            return
        from shared import shared_chatgpt_profiles as scp
        from . import chatgpt_web_client as _cgw_mod

        if not scp.call_ensure_chatgpt_accounts_for_jobs(_cgw_mod, needed_jobs=max(1, int(needed_jobs or 1)), run_hidden=False):
            time.sleep(5)
            if not scp.call_ensure_chatgpt_accounts_for_jobs(_cgw_mod, needed_jobs=max(1, int(needed_jobs or 1)), run_hidden=False):
                raise RuntimeError(
                    "Chưa có cửa sổ Chrome ChatGPT Web nào đăng nhập sẵn. Hãy mở/đăng nhập 5 nick ChatGPT ở Tab 1 hoặc chuyển lại sang 9router."
                )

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
                fps[mid] = json.loads(fp_path.read_text(encoding="utf-8-sig"))["noi_dung"]
            else:
                todo.append(it)
        if todo:
            self._ensure_ai_provider_ready(use_nine_router, needed_jobs=len(todo))
            workers = nr.load_nine_router_config(self.root_dir)["workers"] if use_nine_router else 5
            _, init_eng = mr.format_active_engine_label(nr, self.root_dir, self.story_service, use_nine_router)
            self._set(message=f"{init_eng} đang rút trích dấu vân tay 10 trục + Xương sống cho {len(todo)} kịch bản...", progress=15)
            t_fp = time.time()

            def _ext(it: Dict[str, Any]) -> Tuple[str, Dict[str, str]]:
                if self.should_stop:
                    raise RuntimeError("Đã dừng theo yêu cầu người dùng.")
                text = Path(it["script_path"]).read_text(encoding="utf-8-sig", errors="ignore")
                return it["ma_id"], self.story_service._fingerprint(
                    it["ma_id"], text, use_nine_router=use_nine_router, force=force_rescore_all
                )

            def _on_fp_done(done: int, total: int, item_res: Tuple[str, Dict[str, str]]) -> None:
                mid_d, fp_d = item_res
                fps[mid_d] = fp_d
                _, cur_eng = mr.format_active_engine_label(nr, self.root_dir, self.story_service, use_nine_router)
                eta = mr.format_progress_eta(done, total, time.time() - t_fp)
                pct = 15 + int(9.0 * done / max(1, total))
                self._set(message=f"Đang rút vân tay KB {done}/{total}{eta} | {cur_eng}...", progress=pct)

            self.story_service._parallel([lambda x=x: _ext(x) for x in todo], workers=workers, on_done=_on_fp_done)
        return fps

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
        self._ensure_ai_provider_ready(use_nine_router, needed_jobs=max(1, len(missing_pairs) // max(2, int(batch_size or sd.PAIR_BATCH_SIZE))))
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
                def _run_b(an=anchor, ch=chunk, tg=f"1_{k}"):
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
                jobs.append(_run_b)
        _, eng_name = mr.format_active_engine_label(nr, self.root_dir, self.story_service, use_nine_router)
        total_jobs = len(jobs)
        self._set(message=f"Đang so {len(missing_pairs)} cặp ({total_jobs} lượt, batch={eff_batch}) bằng {eng_name}...", progress=45)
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
            pct_prog = 45 + int(30.0 * done_jobs / max(1, tot_jobs))
            self._set(
                message=f"Đang so {done_jobs}/{tot_jobs} lượt ({len(first)}/{len(missing_pairs)} cặp){eta} | {cur_eng}...",
                progress=pct_prog,
            )

        self.story_service._parallel(jobs, workers=workers, on_done=_on_pair_done)
        high = [p for p, v in first.items() if v >= recheck_from]
        if high and not self.should_stop:
            _, eng_name = mr.format_active_engine_label(nr, self.root_dir, self.story_service, use_nine_router)
            self._set(message=f"Chấm lại lần 2 cho {len(high)} cặp >= {recheck_from:.0f}% bằng {eng_name}...", progress=78)
            second: Dict[Tuple[str, str], float] = {}
            details_re: Dict[Tuple[str, str], Dict[str, Any]] = {}
            t_re = time.time()

            def _make_re(p):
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
                pct_re = 78 + int(12.0 * done_re / max(1, tot_re))
                self._set(message=f"Chấm lại lần 2: {done_re}/{tot_re} cặp{eta} | {cur_eng}...", progress=pct_re)

            self.story_service._parallel([_make_re(p) for p in high], workers=workers, on_done=_on_re_done)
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

    def start_check_and_classify_async(
        self,
        *,
        low_threshold: float = 20.0,
        cluster_threshold: float = 30.0,
        recheck_from: float = 25.0,
        mode: Optional[str] = None,
        reclassify_only: bool = False,
        force_rescore_all: bool = False,
        top_k: Optional[int] = None,
        core_lock_pct: Optional[float] = None,
        provider_mode: Optional[str] = None,
        max_cluster_size: Optional[int] = None,
    ) -> Dict[str, Any]:
        use_nr, eff_mode, _, _, _, _ = df.resolve_funnel_runtime(
            nr, self.root_dir, mode=mode, top_k=top_k, core_lock_pct=core_lock_pct, provider_mode=provider_mode
        )
        eng_lbl = "9router" if use_nr else "5 Nick ChatGPT Web"
        with self._lock:
            if self.state["running"]:
                return {"ok": False, "message": f"Đang chạy: {self.state['task']}. Vui lòng đợi xong."}
            if not scan_kho_scripts(self.engine.projects_dir):
                return {
                    "ok": False,
                    "message": "Kho kịch bản đang trống (chưa có kịch bản >= 1.500 ký tự để check trùng). Hãy viết kịch bản trước hoặc chọn thư mục kho khác.",
                }
            self.should_stop = False
            self.story_service.should_stop = False
            task_label = (
                "Chia lại thư mục theo ngưỡng mới & Khóa Lõi (0 tốn lượt AI)"
                if reclassify_only
                else f"Check trùng & phân loại kho KB Mexico ({eff_mode} · {eng_lbl})"
            )
            self.state = {"running": True, "task": task_label, "progress": 2, "message": f"Đang khởi tạo: {task_label}...", "result": None}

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
                    max_cluster_size=max_cluster_size,
                )
                self._set(
                    running=False,
                    progress=100,
                    result=res,
                    message=f"Hoàn tất! {res['so_hat_giong_doc_lap']} Hạt giống (<= {low_threshold:.0f}%) | {res['so_trung_nhe']} Trùng nhẹ ({low_threshold:.0f}–{cluster_threshold:.0f}%) | {res['so_cum_trung']} Cụm trùng (> {cluster_threshold:.0f}%).",
                )
            except Exception as exc:
                log_error("CLUSTER", f"[ClusterMX] Lỗi: {exc}", exc=exc)
                self._set(running=False, result={"error": str(exc)}, message=f"Lỗi: {exc}")

        threading.Thread(target=_worker, daemon=True, name="ClusterClassifierMX").start()
        return {"ok": True, "message": f"Đã bắt đầu: {task_label}."}

    def run_check_and_classify_sync(
        self,
        *,
        low_threshold: float = 20.0,
        cluster_threshold: float = 30.0,
        recheck_from: float = 25.0,
        mode: Optional[str] = None,
        reclassify_only: bool = False,
        force_rescore_all: bool = False,
        top_k: Optional[int] = None,
        core_lock_pct: Optional[float] = None,
        provider_mode: Optional[str] = None,
        max_cluster_size: Optional[int] = None,
    ) -> Dict[str, Any]:
        items = scan_kho_scripts(self.engine.projects_dir)
        if not items:
            raise RuntimeError("Kho kịch bản đang trống (chưa có kịch bản đủ dài để check trùng).")
        self.story_service.reset_runtime_fallback()
        use_nr, eff_mode, eff_top_k, eff_batch, eff_core, _ = df.resolve_funnel_runtime(
            nr, self.root_dir, mode=mode, top_k=top_k, core_lock_pct=core_lock_pct, provider_mode=provider_mode
        )
        cache = self.load_pair_cache()
        prefilter_stats: Dict[str, Any] = {}
        verbatim_hits: Dict[Tuple[str, str], float] = {}
        if not reclassify_only:
            fps = self._ensure_fingerprints(items, force_rescore_all=force_rescore_all, use_nine_router=use_nr)
            script_texts: Dict[str, str] = {}
            if eff_mode != "full":
                for it in items:
                    sp = Path(it.get("script_path") or "")
                    if sp.is_file():
                        try:
                            script_texts[str(it["ma_id"])] = sp.read_text(encoding="utf-8-sig", errors="ignore")
                        except Exception:
                            pass
            missing, prefilter_stats = df.select_candidate_pairs(
                query_items=items,
                pool_items=items,
                fps=fps,
                existing_cache=cache,
                top_k=eff_top_k,
                prefilter_mode=eff_mode,
                force_rescore_all=force_rescore_all,
                embed_cache_path=self.root_dir / "lich_su_truyen" / "embedding_cache.npz",
                script_texts=script_texts or None,
                verbatim_out=verbatim_hits,
            )
            if prefilter_stats and eff_mode != "full":
                self._set(
                    message=(
                        f"Phễu MX ({prefilter_stats.get('method_used')}): lọc {prefilter_stats.get('raw_possible_pairs')} -> "
                        f"{prefilter_stats.get('selected_pairs')} cặp (-{prefilter_stats.get('savings_pct')}%), cần chấm {len(missing)} cặp mới..."
                    ),
                    progress=35,
                )
            if missing:
                self._score_missing_pairs(
                    items,
                    fps,
                    missing,
                    cache,
                    recheck_from=float(recheck_from or sd.RECHECK_FROM_PCT),
                    report_prefix="kho",
                    use_nine_router=use_nr,
                    batch_size=eff_batch,
                )
        return self.classify_and_export_from_cache(
            items,
            cache,
            low_threshold=low_threshold,
            cluster_threshold=cluster_threshold,
            core_lock_pct=eff_core,
            verbatim_hits=verbatim_hits,
            prefilter_stats=prefilter_stats,
            max_cluster_size=max_cluster_size,
        )

    def classify_and_export_from_cache(
        self,
        items: List[Dict[str, Any]],
        cache: Dict[str, Dict[str, Any]],
        *,
        low_threshold: float = 20.0,
        cluster_threshold: float = 30.0,
        core_lock_pct: Optional[float] = None,
        verbatim_hits: Optional[Dict[Tuple[str, str], float]] = None,
        prefilter_stats: Optional[Dict[str, Any]] = None,
        max_cluster_size: Optional[int] = None,
    ) -> Dict[str, Any]:
        nr_cfg = nr.load_nine_router_config(self.root_dir)
        eff_core = float(core_lock_pct if core_lock_pct is not None else nr_cfg.get("core_lock_pct", df.DEFAULT_CORE_LOCK_PCT))
        eff_cluster_limit = df.resolve_max_cluster_size(max_cluster_size, nr_cfg)
        by_id = {it["ma_id"]: it for it in items}
        ids = sorted(by_id)
        adj: Dict[str, List[str]] = defaultdict(list)
        max_pct_of: Dict[str, float] = {m: 0.0 for m in ids}
        matches_of: Dict[str, List[Tuple[str, float]]] = defaultdict(list)
        pair_scores: Dict[Tuple[str, str], float] = {}
        core_scores: Dict[Tuple[str, str], Optional[float]] = {}
        core_lock_hits: List[Dict[str, Any]] = []

        for i, ma in enumerate(ids):
            for mb in ids[i + 1 :]:
                rec = cache.get(_pair_key(by_id[ma]["sha256"], by_id[mb]["sha256"]))
                if rec is None:
                    continue
                pct, core_pct = df.load_cached_pair_metrics(rec, sc.CONTENT_DIMS)
                pair_scores[(ma, mb)] = pct
                pair_scores[(mb, ma)] = pct
                core_scores[(ma, mb)] = core_pct
                core_scores[(mb, ma)] = core_pct
                matches_of[ma].append((mb, pct))
                matches_of[mb].append((ma, pct))
                max_pct_of[ma] = max(max_pct_of[ma], pct)
                max_pct_of[mb] = max(max_pct_of[mb], pct)
                is_dup, dup_reason = df.pair_is_duplicate(
                    pct, core_pct, cluster_threshold=cluster_threshold, core_lock_pct=eff_core
                )
                if is_dup:
                    adj[ma].append(mb)
                    adj[mb].append(ma)
                    if dup_reason == "core_lock":
                        core_lock_hits.append({"cap": [ma, mb], "pct": pct, "core_pct": core_pct})

        clusters_meta, singles = df.cluster_tight_groups(
            ids,
            pair_scores,
            core_scores,
            cluster_threshold=cluster_threshold,
            core_lock_pct=eff_core,
        )
        clusters = [cl["members"] for cl in clusters_meta]

        out_root = self.get_classify_output_dir()
        out_root.mkdir(parents=True, exist_ok=True)
        for old_sub in out_root.iterdir():
            if old_sub.is_dir() and re.match(r"^(01_HAT_GIONG|02_TRUNG_NHE|03_CUM_TRUNG)", old_sub.name):
                shutil.rmtree(old_sub, ignore_errors=True)

        low_tag = int(round(low_threshold))
        high_tag = int(round(cluster_threshold))
        dir_seed = out_root / f"01_HAT_GIONG_DOC_LAP_DUOI_{low_tag}"
        dir_mid = out_root / f"02_TRUNG_NHE_{low_tag}_{high_tag}"
        dir_cluster = out_root / f"03_CUM_TRUNG_TREN_{high_tag}"
        for d in (dir_seed, dir_mid, dir_cluster):
            d.mkdir(parents=True, exist_ok=True)

        groups_report: List[Dict[str, Any]] = []
        all_trimmed_ids: List[str] = []
        for idx, cl_meta in enumerate(clusters_meta, 1):
            raw_comp = cl_meta["members"]
            anchor = cl_meta["anchor"]
            max_c = float(cl_meta["max_pct"])
            max_core_cl = float(cl_meta.get("max_core_pct") or 0.0)
            best_mid = sorted(raw_comp, key=lambda m: (round(sum(s for _, s in matches_of[m]) / max(1, len(matches_of[m])), 2), m))[0]
            comp, trimmed_ids = df.cap_script_cluster_members(
                raw_comp,
                best_mid=best_mid,
                matches_of=matches_of,
                max_cluster_size=eff_cluster_limit,
            )
            all_trimmed_ids.extend(trimmed_ids)
            loi_suffix = f"_LOI_{int(round(max_core_cl))}PCT" if (max_core_cl >= eff_core and max_c <= cluster_threshold) else ""
            folder_name = f"CUM_{idx:03d}_{anchor}_{len(comp)}BAI_MAX_{int(round(max_c))}PCT{loi_suffix}"
            c_dir = dir_cluster / folder_name
            for m in comp:
                _copy_project_bundle_files(Path(by_id[m]["dir"]), c_dir / m, m)
            pair_lines = [
                f"- {a} <-> {b}: Tổng {pair_scores[(a, b)]:.1f}%"
                + (f" | Lõi D1..D3: {core_scores[(a, b)]:.1f}%" if core_scores.get((a, b)) is not None else "")
                for i, a in enumerate(comp)
                for b in comp[i + 1 :]
                if (a, b) in pair_scores
            ]
            trim_note = ""
            if trimmed_ids:
                trim_note = (
                    f"\nGIỚI HẠN {eff_cluster_limit} BÀI/CỤM: Đã bỏ copy {len(trimmed_ids)} bài vượt ngưỡng khỏi folder cụm "
                    f"(vẫn giữ an toàn 100% Kịch bản gốc trong projects_kho): {', '.join(trimmed_ids)}\n"
                )
            (c_dir / "_CHON_1_BAI_TOT_NHAT.txt").write_text(
                f"CHỌN 1 BÀI TỐT NHẤT: {best_mid}\nTiêu đề: {by_id[best_mid]['title_ja']}\n"
                f"Max trùng trong cụm: {max_c:.1f}% (Lõi D1..D3 max: {max_core_cl:.1f}%)\n"
                f"Các bài còn lại nên đổi bối cảnh/tách kênh.{trim_note}\n\n" + "\n".join(pair_lines),
                encoding="utf-8",
            )
            groups_report.append(
                {
                    "group_id": folder_name,
                    "type": "cluster",
                    "tier": "03_CUM_TRUNG",
                    "count": len(comp),
                    "raw_count": len(raw_comp),
                    "members": comp,
                    "trimmed_ids": trimmed_ids,
                    "best_pick": best_mid,
                    "max_pct": round(max_c, 1),
                    "band": f"> {high_tag}%",
                    "folder": str(c_dir),
                }
            )
        if all_trimmed_ids:
            log_warn(
                "CLUSTER",
                f"✂️ Giới hạn {eff_cluster_limit} bài/cụm Kịch Bản MX: bỏ copy {len(all_trimmed_ids)} bản vượt ngưỡng khỏi 03_CUM_TRUNG (giữ nguyên KB gốc): {', '.join(all_trimmed_ids[:20])}",
            )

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
            _copy_project_bundle_files(Path(by_id[m]["dir"]), g_dir / m, m)
            (g_dir / "_THONG_TIN_NHOM.txt").write_text(
                f"Mã bài: {m}\nMức trùng cao nhất: {m_pct:.1f}%\n"
                f"Các bài gần nhất: " + (", ".join(f"{om} ({op:.1f}%)" for om, op in top_m) or "Độc lập hoàn toàn") + "\n",
                encoding="utf-8",
            )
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

        report = {
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "projects_dir": str(self.engine.projects_dir),
            "output_dir": str(out_root),
            "tong_kich_ban": len(items),
            "low_threshold_pct": low_threshold,
            "cluster_threshold_pct": cluster_threshold,
            "core_lock_pct": eff_core,
            "max_cluster_size": eff_cluster_limit,
            "so_hat_giong_doc_lap": seed_count,
            "so_trung_nhe": mid_count,
            "so_bai_trung_nhe": mid_count,
            "so_cum_trung": len(clusters),
            "tong_bai_trong_cum_trung": sum(g.get("count", 0) for g in groups_report if g.get("type") == "cluster"),
            "so_bai_bo_copy_vuot_gioi_han": len(all_trimmed_ids),
            "trimmed_overflow_ids": all_trimmed_ids,
            "core_lock_hits": core_lock_hits[:50],
            "prefilter_stats": prefilter_stats or {},
            "verbatim_overlaps": [
                {"cap": list(k), "pct": v}
                for k, v in sorted((verbatim_hits or {}).items(), key=lambda x: -x[1])[:50]
            ],
            "groups": groups_report,
            "top_pairs": sorted(
                [{"a": a, "b": b, "cap": [a, b], "pct": pct} for (a, b), pct in pair_scores.items() if a < b],
                key=lambda x: -x["pct"],
            )[:50],
        }
        _atomic_write_json(out_root / "BAO_CAO_PHAN_LOAI.json", report)
        return report

    def _extract_outline_fingerprint(
        self,
        it: Dict[str, Any],
        force: bool = False,
        *,
        use_nine_router: bool = True,
    ) -> Dict[str, str]:
        pdir = Path(it["dir"])
        fp_path = pdir / OUTLINE_FINGERPRINT_FILE
        sha = it["sha256"]
        if not force and fp_path.exists():
            try:
                old = json.loads(fp_path.read_text(encoding="utf-8-sig"))
                if old.get("sha256") == sha and isinstance(old.get("noi_dung"), dict):
                    return {str(k): str(v) for k, v in old["noi_dung"].items()}
            except Exception:
                pass
        raw = Path(it["source_path"]).read_text(encoding="utf-8-sig", errors="ignore")[:22000]
        keys = ", ".join(f'"{c}": "..."' for c, _, _ in sc.CONTENT_DIMS)
        prompt = f"""Đọc Dàn ý 7 Part của kênh Mexico Ông Già dưới đây và tóm tắt khách quan bằng TIẾNG VIỆT theo 10 tiêu chí D1..D10 + mục XƯƠNG_SỐNG (~100–120 chữ).
Cấm tóm tắt chung chung; nêu rõ hoàn cảnh người cha, âm mưu, cơ chế lật kèo, nghề nghiệp, vật chứng pháp lý/tài sản và kết cục:
{sd._dims_text() if hasattr(sd, '_dims_text') else ''}
- XƯƠNG_SỐNG: Hoàn cảnh người cha -> âm mưu phản bội -> bước ngoặt -> vật chứng lật kèo -> kết cục.

Chỉ trả về JSON: {{"XƯƠNG_SỐNG": "...", {keys}}}

========== DÀN Ý
{raw}"""

        def _parse(out: str) -> Dict[str, str]:
            def _flat(v: Any) -> str:
                return " -> ".join(str(x) for x in v) if isinstance(v, list) else str(v or "")

            obj = sd.extract_json(out, lambda o: isinstance(o, dict) and any(c in o for c, _, _ in sc.CONTENT_DIMS))
            res = {c: _flat(obj.get(c, "")) for c, _, _ in sc.CONTENT_DIMS}
            spine = _flat(obj.get("XƯƠNG_SỐNG") or obj.get("core_spine") or "").strip()
            res["XƯƠNG_SỐNG"] = spine or df.extract_core_spine(res)
            return res

        fp = self.story_service._ask(f"FP_OL_{it['ma_id']}", prompt, _parse, use_nine_router=use_nine_router)
        _atomic_write_json(
            fp_path,
            {"ma_id": it["ma_id"], "sha256": sha, "provider": "9router" if use_nine_router else "chatgpt_web", "noi_dung": fp},
        )
        return fp

    def start_check_outlines_async(
        self,
        *,
        cluster_threshold: float = OUTLINE_DEFAULT_THRESHOLD,
        max_scripts: int = 0,
        force_rescore_all: bool = False,
        mode: Optional[str] = None,
        reclassify_only: bool = False,
        top_k: Optional[int] = None,
        core_lock_pct: Optional[float] = None,
        provider_mode: Optional[str] = None,
        max_cluster_size: Optional[int] = None,
    ) -> Dict[str, Any]:
        eff_max = max(0, min(OUTLINE_MAX_COMPARE_SCRIPTS, int(max_scripts or 0)))
        self.story_service.reset_runtime_fallback()
        use_nr, eff_mode, _, _, _, _ = df.resolve_funnel_runtime(
            nr, self.root_dir, mode=mode, top_k=top_k, core_lock_pct=core_lock_pct, provider_mode=provider_mode
        )
        eng_lbl = "9router" if use_nr else "5 Nick ChatGPT Web"
        with self._lock:
            if self.state["running"]:
                return {"ok": False, "message": f"Đang chạy: {self.state['task']}."}
            all_items = scan_kho_outlines(self.engine.projects_dir)
            if not any(x.get("kind") == "new_outline" for x in all_items):
                return {
                    "ok": False,
                    "message": "Không có Dàn Ý mới nào chưa viết kịch bản để kiểm tra.",
                }
            self.should_stop = False
            self.story_service.should_stop = False
            task_lbl = (
                f"Chia lại folder Dàn Ý (<={cluster_threshold:.0f}%)"
                if reclassify_only
                else f"Check trùng Dàn Ý ({eff_mode} · {eng_lbl} · <={cluster_threshold:.0f}%)"
            )
            self.state = {"running": True, "task": task_lbl, "progress": 2, "message": "Đang quét Dàn Ý mới...", "result": None}

        def _worker() -> None:
            try:
                res = self.run_check_outlines_sync(
                    cluster_threshold=cluster_threshold,
                    max_scripts=eff_max,
                    force_rescore_all=force_rescore_all,
                    mode=eff_mode,
                    reclassify_only=reclassify_only,
                    top_k=top_k,
                    core_lock_pct=core_lock_pct,
                    provider_mode=provider_mode,
                    max_cluster_size=max_cluster_size,
                )
                self._set(
                    running=False,
                    progress=100,
                    result=res,
                    message=(
                        f"Xong Check Dàn Ý! Đạt (<= {cluster_threshold:.0f}%): {res['so_dan_y_dat']}/{res['tong_dan_y_moi']} | "
                        f"Bị chặn trùng: {res['so_dan_y_trung']}"
                        + (f" | Tự xóa: {res['so_dan_y_tu_dong_xoa']} bài vượt giới hạn {res.get('max_cluster_size', 50)}/cụm." if res.get("so_dan_y_tu_dong_xoa") else ".")
                    ),
                )
            except Exception as exc:
                log_error("CLUSTER", f"[OutlineCheckMX] Lỗi: {exc}", exc=exc)
                self._set(running=False, result={"error": str(exc)}, message=f"Lỗi: {exc}")

        threading.Thread(target=_worker, daemon=True, name="OutlineCheckMX").start()
        return {"ok": True, "message": f"Đã bắt đầu: {task_lbl}."}

    def run_check_outlines_sync(
        self,
        *,
        cluster_threshold: float = OUTLINE_DEFAULT_THRESHOLD,
        max_scripts: int = 0,
        force_rescore_all: bool = False,
        mode: Optional[str] = None,
        reclassify_only: bool = False,
        top_k: Optional[int] = None,
        core_lock_pct: Optional[float] = None,
        provider_mode: Optional[str] = None,
        max_cluster_size: Optional[int] = None,
    ) -> Dict[str, Any]:
        eff_max = max(0, min(OUTLINE_MAX_COMPARE_SCRIPTS, int(max_scripts or 0)))
        self.story_service.reset_runtime_fallback()
        use_nr, eff_mode, eff_top_k, eff_batch, eff_core, _ = df.resolve_funnel_runtime(
            nr, self.root_dir, mode=mode, top_k=top_k, core_lock_pct=core_lock_pct, provider_mode=provider_mode
        )
        all_items = scan_kho_outlines(self.engine.projects_dir)
        new_outlines = [x for x in all_items if x["kind"] == "new_outline"]
        if not new_outlines:
            raise RuntimeError("Không có Dàn Ý mới nào chưa viết kịch bản để kiểm tra.")
        existing_scripts = [x for x in all_items if x["kind"] == "existing_script"]
        if eff_max > 0:
            existing_scripts = existing_scripts[:eff_max]
        subset = new_outlines + existing_scripts

        cache = self.load_outline_cache()
        prefilter_stats: Dict[str, Any] = {}
        if not reclassify_only:
            workers = nr.load_nine_router_config(self.root_dir)["workers"] if use_nr else 5
            fps: Dict[str, Dict[str, str]] = {}
            fps_sc = (
                self._ensure_fingerprints(existing_scripts, force_rescore_all=force_rescore_all, use_nine_router=use_nr)
                if existing_scripts
                else {}
            )
            fps.update(fps_sc)

            need_ol = [
                x for x in new_outlines
                if force_rescore_all or not x.get("has_fingerprint") or not (Path(x["dir"]) / OUTLINE_FINGERPRINT_FILE).exists()
            ]
            if need_ol:
                self._ensure_ai_provider_ready(use_nr, needed_jobs=len(need_ol))
                _, init_eng_ol = mr.format_active_engine_label(nr, self.root_dir, self.story_service, use_nr)
                self._set(message=f"{init_eng_ol} đang đọc {len(need_ol)} Dàn Ý mới...", progress=25)
            for x in new_outlines:
                if x not in need_ol:
                    fps[x["ma_id"]] = self._extract_outline_fingerprint(x, force=False, use_nine_router=use_nr)
            if need_ol:
                t_ol = time.time()

                def _ol_job(it: Dict[str, Any]) -> Tuple[str, Dict[str, str]]:
                    if self.should_stop:
                        raise RuntimeError("Đã dừng theo yêu cầu người dùng.")
                    return it["ma_id"], self._extract_outline_fingerprint(it, force=force_rescore_all, use_nine_router=use_nr)

                def _on_ol_done(done: int, total: int, item_res: Tuple[str, Dict[str, str]]) -> None:
                    mid_d, fp_d = item_res
                    fps[mid_d] = fp_d
                    _, cur_eng = mr.format_active_engine_label(nr, self.root_dir, self.story_service, use_nr)
                    eta = mr.format_progress_eta(done, total, time.time() - t_ol)
                    pct = 25 + int(9.0 * done / max(1, total))
                    self._set(message=f"Đang rút vân tay Dàn Ý {done}/{total}{eta} | {cur_eng}...", progress=pct)

                self.story_service._parallel([lambda x=x: _ol_job(x) for x in need_ol], workers=workers, on_done=_on_ol_done)

            missing, prefilter_stats = df.select_candidate_pairs(
                query_items=new_outlines,
                pool_items=subset,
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
                        f"Phễu Dàn Ý MX ({prefilter_stats.get('method_used')}): lọc {prefilter_stats.get('raw_possible_pairs')} -> "
                        f"{prefilter_stats.get('selected_pairs')} cặp (-{prefilter_stats.get('savings_pct')}%), cần chấm {len(missing)} cặp mới..."
                    ),
                    progress=35,
                )
            if missing:
                self._score_missing_pairs(
                    subset,
                    fps,
                    missing,
                    cache,
                    recheck_from=sd.RECHECK_FROM_PCT,
                    cache_saver=self.save_outline_cache,
                    report_prefix="dany",
                    kind_label="DÀN Ý",
                    use_nine_router=use_nr,
                    batch_size=eff_batch,
                )
        return self.evaluate_outlines_from_cache(
            subset,
            cache,
            cluster_threshold=cluster_threshold,
            max_scripts=eff_max,
            core_lock_pct=eff_core,
            prefilter_stats=prefilter_stats,
            max_cluster_size=max_cluster_size,
        )

    def evaluate_outlines_from_cache(
        self,
        items: List[Dict[str, Any]],
        cache: Dict[str, Dict[str, Any]],
        *,
        low_threshold: float = 20.0,
        cluster_threshold: float = OUTLINE_DEFAULT_THRESHOLD,
        max_scripts: int = 0,
        core_lock_pct: Optional[float] = None,
        prefilter_stats: Optional[Dict[str, Any]] = None,
        max_cluster_size: Optional[int] = None,
    ) -> Dict[str, Any]:
        cluster_threshold = min(float(cluster_threshold or OUTLINE_DEFAULT_THRESHOLD), OUTLINE_DEFAULT_THRESHOLD)
        nr_cfg = nr.load_nine_router_config(self.root_dir)
        eff_core = float(core_lock_pct if core_lock_pct is not None else nr_cfg.get("core_lock_pct", df.DEFAULT_CORE_LOCK_PCT))
        eff_cluster_limit = df.resolve_max_cluster_size(max_cluster_size, nr_cfg)
        eff_max = max(0, min(OUTLINE_MAX_COMPARE_SCRIPTS, int(max_scripts or 0)))
        self.story_service.reset_runtime_fallback()
        new_outlines = [it for it in items if it["kind"] == "new_outline"]
        existing_scripts = [it for it in items if it["kind"] == "existing_script"]
        if eff_max > 0:
            existing_scripts = existing_scripts[:eff_max]
        by_id = {it["ma_id"]: it for it in items}
        new_ids = sorted(it["ma_id"] for it in new_outlines)

        # Kiểm tra Hard Triple V5.2 trước khi phân cụm chặt
        portfolio_rows = v52.load_portfolio_dna_rows(self.root_dir)
        hard_triple_hits: Dict[str, str] = {}
        for mid in new_ids:
            cand_p = Path(by_id[mid]["dir"]) / "candidate_v52.json"
            if cand_p.exists() and portfolio_rows:
                try:
                    c_obj = json.loads(cand_p.read_text(encoding="utf-8-sig"))
                    collided, ref_hit = v52.check_hard_triple_collision(
                        c_obj, portfolio_rows, branch=c_obj.get("primary_branch", c_obj.get("branch", ""))
                    )
                    if collided:
                        hard_triple_hits[mid] = str(ref_hit or "PORTFOLIO")
                except Exception:
                    pass

        plan = df.plan_outline_clusters(
            new_outlines=new_outlines,
            existing_scripts=existing_scripts,
            cache=cache,
            content_dims=sc.CONTENT_DIMS,
            low_threshold=low_threshold,
            cluster_threshold=cluster_threshold,
            core_lock_pct=eff_core,
            hard_triple_hits=hard_triple_hits,
            max_cluster_size=eff_cluster_limit,
        )
        outline_pass = plan["outline_pass"]
        outline_reason = plan["outline_reason"]
        max_pct_of = plan["max_pct_of"]
        max_core_of = plan["max_core_of"]
        best_match_of = plan["best_match_of"]
        all_pairs = plan["all_pairs_map"]
        core_lock_pairs = plan["core_lock_pairs"]
        cluster_of_new = plan["cluster_of_new"]

        split_root, folder_by_id, clusters_summary = df.export_outline_split_folders(
            split_root=self.get_classify_output_dir() / OUTLINE_SPLIT_DIRNAME,
            sent_dirname=OUTLINE_SENT_DIRNAME,
            items_by_id=by_id,
            new_ids=new_ids,
            existing_scripts=existing_scripts,
            plan=plan,
            cluster_threshold=cluster_threshold,
            copy_bundle_fn=_copy_project_bundle_files,
            title_field="title_ja",
        )

        # Tự động xóa thư mục gốc projects_kho CHỈ đối với Dàn Ý trùng dư vượt giới hạn cụm
        approved_set = {m for m in new_ids if bool(by_id[m].get("approved_for_script"))}
        ref_id_set = {str(it["ma_id"]) for it in existing_scripts}
        actually_deleted_ids: List[str] = []
        for oid in (plan.get("overflow_deleted_ids") or []):
            if oid in approved_set or oid in ref_id_set:
                continue
            odir = Path(by_id.get(oid, {}).get("dir") or "")
            if df.safe_purge_outline_project_dir(odir, projects_dir=self.engine.projects_dir):
                actually_deleted_ids.append(oid)
        actually_deleted_set = set(actually_deleted_ids)
        if actually_deleted_ids and hasattr(self.engine, "purge_deleted_idea_records"):
            try:
                self.engine.purge_deleted_idea_records(actually_deleted_ids)
            except Exception:
                pass
        if actually_deleted_ids:
            log_warn(
                "CLUSTER",
                f"🗑️ [MX] Tự động xóa {len(actually_deleted_ids)} Dàn Ý trùng dư vượt giới hạn {eff_cluster_limit} bài/cụm "
                f"(đã xóa khỏi CUM_ & thư mục gốc projects_kho): {', '.join(actually_deleted_ids[:20])}"
                + (f" (+{len(actually_deleted_ids) - 20} mã)" if len(actually_deleted_ids) > 20 else ""),
            )

        pass_cnt = sum(1 for m in new_ids if (m not in actually_deleted_set and outline_pass.get(m)))
        fail_cnt = len(new_ids) - pass_cnt
        chi_tiet_rows = [
            {
                "ma_id": m,
                "title_ja": by_id[m]["title_ja"],
                "pass": False if m in actually_deleted_set else outline_pass[m],
                "outline_pass": False if m in actually_deleted_set else outline_pass[m],
                "approved_for_script": bool(by_id[m].get("approved_for_script")),
                "deleted_overflow": bool(m in actually_deleted_set),
                "max_pct": max_pct_of[m],
                "core_max_pct": max_core_of[m],
                "core_blocked": bool((m in actually_deleted_set or not outline_pass[m]) and float(max_core_of[m]) >= eff_core),
                "best_match": best_match_of[m],
                "match_with": best_match_of[m],
                "cluster_id": cluster_of_new.get(m, ""),
                "reason": outline_reason[m],
                "folder": "" if m in actually_deleted_set else folder_by_id.get(m, ""),
                "folder_path": "" if m in actually_deleted_set else folder_by_id.get(m, ""),
            }
            for m in new_ids
        ]
        # Lưu dấu Cụm (outline_cluster_id) lên idea_info.json + saved_ideas.json để khi viết xong KB nối vào đúng Cụm
        for row_ol in chi_tiet_rows:
            if row_ol["deleted_overflow"]:
                continue
            try:
                self.engine._update_idea_record(
                    row_ol["ma_id"],
                    has_outline=True,
                    outline_pass=bool(row_ol["outline_pass"]),
                    outline_max_pct=float(row_ol["max_pct"]),
                    outline_match_with=str(row_ol["match_with"] or ""),
                    outline_reason=str(row_ol["reason"] or ""),
                    outline_folder_path=str(row_ol["folder_path"] or ""),
                    outline_cluster_id=str(row_ol["cluster_id"] or ""),
                )
            except Exception:
                pass
        for cl_sum in clusters_summary:
            cname_s = str(cl_sum.get("cluster_name") or "").strip()
            cdir_s = str(cl_sum.get("folder") or "").strip()
            if not cname_s:
                continue
            for m_cl in (cl_sum.get("members") or []):
                if m_cl in actually_deleted_set:
                    continue
                try:
                    self.engine._update_idea_record(m_cl, outline_cluster_id=cname_s, **({"outline_folder_path": cdir_s} if cdir_s and m_cl in ref_id_set else {}))
                except Exception:
                    pass
        rep = {
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "threshold_pct": cluster_threshold,
            "cluster_threshold_pct": cluster_threshold,
            "core_lock_pct": eff_core,
            "max_cluster_size": eff_cluster_limit,
            "tong_dan_y_moi": len(new_ids),
            "so_kho_cu_doi_chieu": len(existing_scripts),
            "max_compare_scripts": eff_max,
            "so_dan_y_dat": pass_cnt,
            "so_dan_y_trung": fail_cnt,
            "so_cum_trung": len(clusters_summary),
            "so_dan_y_tu_dong_xoa": len(actually_deleted_ids),
            "deleted_overflow_ids": actually_deleted_ids,
            "so_cap_vuot_nguong": sum(1 for v in all_pairs.values() if float(v) > cluster_threshold),
            "core_lock_hits": core_lock_pairs[:50],
            "prefilter_stats": prefilter_stats or {},
            "ty_le_trung_dan_y_pct": round(100.0 * fail_cnt / len(new_ids), 1) if new_ids else 0.0,
            "trung_cao_nhat_pct": max(max_pct_of.values(), default=0.0),
            "trung_trung_binh_pct": round(sum(max_pct_of.values()) / len(max_pct_of), 1) if max_pct_of else 0.0,
            "split_dir": str(split_root),
            "outline_split_dir": str(split_root),
            "clusters_summary": clusters_summary,
            "folder_by_id": folder_by_id,
            "items": chi_tiet_rows,
            "chi_tiet_bai": chi_tiet_rows,
            "all_pairs": all_pairs,
        }
        _atomic_write_json(self.outline_report_path, rep)
        return rep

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
