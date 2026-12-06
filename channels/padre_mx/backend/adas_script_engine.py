# -*- coding: utf-8 -*-
"""
ADAS Script Engine — Trạm Viết Kịch Bản, SEO & THUMBNAIL-NENXANH (9:16)
chuyên biệt cho kênh Mexico Ông Già (PADRE MX V5.2).

Tính năng:
- ChatGPT Project-Only (1-1 Lock, tối đa 3 tab = 3 Project/nick, max 10) cổng 9232..9236.
- Gemini Web (5 nick) cổng 9242..9246 + failover tự động khi ChatGPT bận / rate limit.
- Phễu tách bước:
  1. Dàn Ý 7 Part (STEP 2) kèm PADRE MX V5.2 (80 trục / hard-triple / outline_sha256.txt).
  2. Khóa Duyệt Dàn Ý thủ công (cảnh báo & chặn HTTP 400 nếu chưa tích Duyệt).
  3. Viết Kịch bản 3 Stage A/B/C (70.000-80.000 ký tự thuần es-MX) + Stage B Scene Variation V5.2 + kiểm chứng SHA256.
  4. Công tắc QA Step 4-5 (`run_qa_step5`, mặc định TẮT cho nhanh; khi BẬT chạy Forensic Audit V4/V5.2 + tối đa 1 lượt sửa).
  5. Sinh SEO es-MX (`00_TIEU_DE_VA_SEO_YOUTUBE.txt` - giữ prompt 16:9 chỉ để tham khảo thủ công).
  6. Sinh DUY NHẤT `THUMBNAIL-NENXANH.png` (9:16 nền xanh #00FF00 chuẩn tách nền) nếu `generate_green_only_on_write=True`.
  7. Dọn gói còn 5 nhóm file sạch & tách sang `DAN_Y_CHIA_FOLDER/03_DA_DUA_DI_TAO_KICH_BAN/{ma_id}/`.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

_STUDIO_ROOT = Path(__file__).resolve().parents[3]
if str(_STUDIO_ROOT) not in sys.path:
    sys.path.insert(0, str(_STUDIO_ROOT))

from shared import shared_dedup_funnel as df
from shared import shared_chatgpt_profiles as scp
from . import chatgpt_web_client as cgweb
from . import gemini_web_client as gemweb
from . import green_plate_utils as gpu
from . import padre_v52_diversity as v52
from . import script_quality_gate as sqg
from . import story_cards_mx as sc
from .cg_project_manager import CGProjectManager, _atomic_write_json
from .cluster_classifier import (
    OUTLINE_FINGERPRINT_FILE,
    pure_char_count,
    sync_script_bundle_to_outline_folder,
)
from .logger_service import log_error, log_info, log_warn
from .project_cleanup import cleanup_after_script


def _classify_mx_script_error(err: BaseException) -> str:
    """Phân loại lỗi khi viết kịch bản PADRE MX để quyết định Retry / chuyển Project mới."""
    msg = str(err or "")
    low = msg.lower()
    if "đã dừng theo yêu cầu" in low or "stopped" == low.strip():
        return "fatal"
    if isinstance(err, ValueError) and "không tìm thấy" in low:
        return "fatal"
    if hasattr(cgweb, "is_real_rate_limit_error") and cgweb.is_real_rate_limit_error(err):
        return "rate_limit"
    if "rate limit" in low or "limit 30" in low or "giới hạn" in low:
        return "rate_limit"
    if any(
        k in msg
        for k in (
            "Không mở được khung chat",
            "Không thể kết nối tới khung chat",
            "đăng nhập ChatGPT",
            "đăng nhập tài khoản Google",
            "chưa đăng nhập Google Gemini",
        )
    ):
        return "account"
    return "transient"


def _load_skill_doc(root_dir: Path, folder: str, extra_files: Tuple[str, ...] = ()) -> str:
    base = Path(root_dir) / "adas_skills" / folder
    chunks: List[str] = []
    skill_md = base / "SKILL.md"
    if skill_md.exists():
        chunks.append(skill_md.read_text(encoding="utf-8-sig", errors="ignore")[:9500])
    for rel in extra_files:
        fp = base / rel
        if fp.exists() and fp.is_file():
            chunks.append(f"\n--- {rel} ---\n" + fp.read_text(encoding="utf-8-sig", errors="ignore")[:4500])
    return "\n\n".join(chunks).strip()


def build_step2_prompt_from_idea(idea: Dict[str, Any], template: str = "") -> str:
    tes = str(idea.get("locked_title") or idea.get("draft_title_ja") or idea.get("title_es") or "").strip()
    tvi = str(idea.get("dich_y_tieu_de_vi") or "").strip()
    syn = str(idea.get("story_synopsis") or idea.get("summary_vi") or "").strip()
    handoff = str(idea.get("title_handoff_context") or "").strip()
    return "\n".join([
        f"MÃ DỰ ÁN: {idea.get('ma_id', '')}",
        f"TIÊU ĐỀ ĐÃ KHÓA (es-MX): {tes}",
        f"DỊCH Ý VIỆT: {tvi}",
        f"TÓM TẮT CỐT TRUYỆN: {syn}",
        handoff or template,
    ]).strip()


class ADASScriptEngine:
    """Động cơ viết Dàn ý -> Kịch bản -> QA (tùy chọn) -> SEO -> THUMBNAIL-NENXANH.png cho Mexico Ông Già."""

    def __init__(self, root_dir: Path):
        self.root_dir = Path(root_dir).resolve()
        if self.root_dir.name.lower() == "app":
            self.root_dir = self.root_dir.parent
        self.config_file = self.root_dir / "config.json"
        self.projects_dir = (self.root_dir / "projects_kho").resolve()
        self.projects_dir.mkdir(parents=True, exist_ok=True)
        self.ideas_file = self.root_dir / "lich_su_truyen" / "saved_ideas.json"
        self.deleted_file = self.root_dir / "lich_su_truyen" / "deleted_ideas.json"
        self.ideas_file.parent.mkdir(parents=True, exist_ok=True)

        self.cg_project_manager = CGProjectManager(self.root_dir)
        self._apply_storage_paths_from_config()

        self._lock = threading.RLock()
        self._run_lock = threading.Lock()
        self.should_stop = False
        self._last_disk_sync_ts = 0.0
        self.state: Dict[str, Any] = {
            "running": False,
            "mode": "",
            "progress": 0,
            "current_ma_id": "",
            "current_step": "Sẵn sàng",
            "message": "Sẵn sàng chạy Dàn Ý / Kịch bản PADRE MX V5.2.",
            "results": [],
        }

    def _apply_storage_paths_from_config(self) -> None:
        import os
        import sys
        repo_root = Path(__file__).resolve().parents[3]
        if str(repo_root) not in sys.path:
            sys.path.insert(0, str(repo_root))
        from shared.shared_paths import resolve_portable_dir

        default_proj = (self.root_dir / "projects_kho").resolve()
        if self.config_file.exists():
            try:
                cfg = json.loads(self.config_file.read_text(encoding="utf-8-sig"))
                p_dir = str(cfg.get("projects_dir") or "").strip()
                if p_dir:
                    resolved = resolve_portable_dir(p_dir, default_proj)
                    self.projects_dir = resolved
                    self.projects_dir.mkdir(parents=True, exist_ok=True)
            except Exception:
                pass

    def set_storage_paths(self, projects_dir: Optional[str] = None) -> None:
        import os
        import sys
        repo_root = Path(__file__).resolve().parents[3]
        if str(repo_root) not in sys.path:
            sys.path.insert(0, str(repo_root))
        from shared.shared_paths import is_temp_or_test_path

        if projects_dir:
            target = Path(projects_dir).resolve()
            target.mkdir(parents=True, exist_ok=True)
            self.projects_dir = target
            if is_temp_or_test_path(target) or "PYTEST_CURRENT_TEST" in os.environ:
                return
            cfg: Dict[str, Any] = {}
            if self.config_file.exists():
                try:
                    cfg = json.loads(self.config_file.read_text(encoding="utf-8-sig"))
                except Exception:
                    cfg = {}
            cfg["projects_dir"] = str(target)
            _atomic_write_json(self.config_file, cfg)

    def get_step2_template(self) -> str:
        return _load_skill_doc(self.root_dir, "02_gian_y_padre_mx", ("CANON_AND_LEDGER_TEMPLATES.md", "MEXICO_REALITY_GUARD.md"))

    def get_state(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self.state)

    def _set_state(self, **kw: Any) -> None:
        with self._lock:
            self.state.update(kw)

    def stop(self) -> None:
        self.should_stop = True

    def _load_deleted_ids(self) -> set:
        if not self.deleted_file.exists():
            return set()
        try:
            data = json.loads(self.deleted_file.read_text(encoding="utf-8-sig"))
            return set(str(x) for x in data if x) if isinstance(data, list) else set()
        except Exception:
            return set()

    def _mark_ids_deleted(self, ma_ids: List[str]) -> None:
        cur = self._load_deleted_ids()
        cur.update(str(x).strip() for x in ma_ids if str(x).strip())
        _atomic_write_json(self.deleted_file, sorted(cur))

    def _unmark_ids_deleted(self, ma_ids: List[str]) -> None:
        cur = self._load_deleted_ids()
        changed = False
        for m in ma_ids:
            if m in cur:
                cur.remove(m)
                changed = True
        if changed:
            _atomic_write_json(self.deleted_file, sorted(cur))

    def load_saved_ideas(self) -> List[Dict[str, Any]]:
        with self._lock:
            ideas: List[Dict[str, Any]] = []
            if self.ideas_file.exists():
                try:
                    loaded = json.loads(self.ideas_file.read_text(encoding="utf-8-sig"))
                    if isinstance(loaded, list):
                        ideas = [x for x in loaded if isinstance(x, dict) and x.get("ma_id")]
                except Exception:
                    ideas = []
            if time.time() - self._last_disk_sync_ts > 3.0:
                ideas = self._sync_projects_disk_state(ideas)
            return ideas

    def save_ideas_list(self, ideas: List[Dict[str, Any]]) -> None:
        with self._lock:
            _atomic_write_json(self.ideas_file, ideas)

    def _sync_projects_disk_state(self, ideas: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
        self._last_disk_sync_ts = time.time()
        cur_list = list(ideas) if ideas is not None else self.load_saved_ideas()
        by_id = {str(it["ma_id"]): dict(it) for it in cur_list if it.get("ma_id")}
        deleted_ids = self._load_deleted_ids()

        if self.projects_dir.exists():
            for d in sorted(self.projects_dir.iterdir(), key=lambda p: p.name.lower()):
                if not d.is_dir() or d.name.startswith((".", "_")):
                    continue
                if (d / ".deleted_by_user").exists() or d.name in deleted_ids:
                    continue
                mid = d.name
                info_p = d / "idea_info.json"
                disk_info: Dict[str, Any] = {}
                if info_p.exists():
                    try:
                        disk_info = json.loads(info_p.read_text(encoding="utf-8-sig"))
                    except Exception:
                        disk_info = {}
                rec = by_id.get(mid) or {"ma_id": mid, **disk_info}
                if disk_info:
                    for k, v in disk_info.items():
                        if k not in rec or not rec[k]:
                            rec[k] = v
                step3_p = d / "step3_architecture.txt"
                has_outline = bool(step3_p.exists() and step3_p.stat().st_size >= 500)
                has_script = (d / "script_clean.txt").exists()
                has_seo = (d / "00_TIEU_DE_VA_SEO_YOUTUBE.txt").exists()
                has_green = (d / "THUMBNAIL-NENXANH.png").exists()
                rec["has_outline"] = has_outline
                rec["has_script"] = has_script
                rec["has_seo"] = has_seo
                rec["has_green"] = has_green
                rec["project_dir"] = str(d.resolve())
                if has_script and has_seo and has_green:
                    rec["status"] = "DONE"
                    if not rec.get("current_step") or "Đang" in str(rec.get("current_step") or ""):
                        rec["current_step"] = "✅ Hoàn tất đủ 5 nhóm file (KB + SEO + Nền Xanh)"
                elif has_script and has_seo:
                    if not (self.state.get("running") and rec.get("status") == "RUNNING"):
                        rec["status"] = "SCRIPT_READY"
                        if not rec.get("current_step") or "Đang" in str(rec.get("current_step") or ""):
                            rec["current_step"] = "📝 Đã xong Kịch bản & SEO"
                elif has_outline:
                    if not (self.state.get("running") and rec.get("status") == "RUNNING"):
                        rec["status"] = "OUTLINE_READY"
                        if not rec.get("current_step") or "Đang" in str(rec.get("current_step") or "") or "Chờ" == str(rec.get("current_step") or "").strip():
                            rec["current_step"] = (
                                "✅ Đã duyệt Dàn ý — Chờ viết Kịch bản"
                                if rec.get("approved_for_script")
                                else "👀 Đã xong Dàn ý — Chờ kiểm tra/Duyệt"
                            )
                by_id[mid] = rec

        out = list(by_id.values())
        out.sort(key=lambda x: str(x.get("ma_id") or ""), reverse=True)
        _atomic_write_json(self.ideas_file, out)
        return out

    def restore_scripts_from_disk(self) -> List[Dict[str, Any]]:
        self._last_disk_sync_ts = 0.0
        return self._sync_projects_disk_state([])

    def _update_idea_record(self, ma_id: str, **updates: Any) -> Optional[Dict[str, Any]]:
        with self._lock:
            ideas = self.load_saved_ideas()
            target = None
            for it in ideas:
                if str(it.get("ma_id")) == ma_id:
                    it.update(updates)
                    target = dict(it)
                    break
            if target is None:
                target = {"ma_id": ma_id, **updates}
                ideas.insert(0, target)
            _atomic_write_json(self.ideas_file, ideas)
            pdir = self.projects_dir / ma_id
            if pdir.exists():
                _atomic_write_json(pdir / "idea_info.json", target)
            return target

    def add_or_update_ideas_bulk_from_raw(
        self,
        raw_text: str,
        *,
        custom_id: Optional[str] = None,
        require_approval: Optional[bool] = None,
    ) -> List[Dict[str, Any]]:
        lines = [ln.strip() for ln in str(raw_text or "").splitlines() if ln.strip()]
        if not lines:
            raise ValueError("Chưa nhập nội dung tiêu đề/ý tưởng.")
        ideas = self.load_saved_ideas()
        existing = {str(it["ma_id"]) for it in ideas}
        deleted = self._load_deleted_ids()
        req_app = bool(
            self.cg_project_manager.get_workflow_config().get("require_manual_outline_approval", True)
            if require_approval is None
            else require_approval
        )
        saved: List[Dict[str, Any]] = []
        seq = 1
        for idx, line in enumerate(lines):
            m = re.match(r"^(MX\d{4}|M\d{3,5}|N\d{4})\s*[:|\-—]\s*(.+)$", line, flags=re.IGNORECASE)
            if m:
                ma_id = m.group(1).upper()
                title_es = m.group(2).strip()
            elif custom_id and idx == 0:
                ma_id = custom_id.strip().upper()
                title_es = line
            else:
                while f"MX{seq:04d}" in existing or f"MX{seq:04d}" in deleted or (self.projects_dir / f"MX{seq:04d}").exists():
                    seq += 1
                ma_id = f"MX{seq:04d}"
                seq += 1
                title_es = line

            existing.add(ma_id)
            pdir = self.projects_dir / ma_id
            pdir.mkdir(parents=True, exist_ok=True)
            obj = {
                "ma_id": ma_id,
                "channel_key": "padre_mx",
                "draft_title_ja": title_es,
                "locked_title": title_es,
                "title_es": title_es,
                "raw_input_text": line,
                "needs_manual_approval": req_app,
                "approved_for_script": not req_app,
                "approval_status": "PENDING_REVIEW" if req_app else "APPROVED",
                "has_outline": (pdir / "step3_architecture.txt").exists(),
                "has_script": (pdir / "script_clean.txt").exists(),
                "has_seo": (pdir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt").exists(),
                "has_green": (pdir / "THUMBNAIL-NENXANH.png").exists(),
                "status": "SAVED",
                "current_step": "Đã lưu tiêu đề es-MX — Chờ chạy Dàn Ý",
            }
            _atomic_write_json(pdir / "idea_info.json", obj)
            saved.append(obj)

        saved_ids = {s["ma_id"] for s in saved}
        merged = saved + [it for it in ideas if str(it.get("ma_id")) not in saved_ids]
        self.save_ideas_list(merged)
        return saved

    def set_outline_approval(self, ma_ids: List[str], approved: bool = True, note: str = "") -> List[Dict[str, Any]]:
        updated: List[Dict[str, Any]] = []
        for mid in ma_ids:
            it = self._update_idea_record(
                str(mid).strip(),
                approved_for_script=bool(approved),
                approval_status="APPROVED" if approved else "PENDING_REVIEW",
                approval_note=note,
                approved_at=time.strftime("%Y-%m-%d %H:%M:%S") if approved else "",
            )
            if it:
                updated.append(it)
        return updated

    def get_unapproved_ids(
        self,
        ma_ids: List[str],
        ideas: Optional[List[Dict[str, Any]]] = None,
        force_require_approval: bool = False,
    ) -> List[str]:
        wf_req = bool(self.cg_project_manager.get_workflow_config().get("require_manual_outline_approval", True))
        if not (force_require_approval or wf_req):
            return []
        cur = ideas if ideas is not None else self.load_saved_ideas()
        by_id = {str(it["ma_id"]): it for it in cur}
        out = []
        for mid in ma_ids:
            rec = by_id.get(str(mid).strip())
            if rec is None or not bool(rec.get("approved_for_script")):
                out.append(str(mid).strip())
        return out

    def purge_deleted_idea_records(self, ma_ids: List[str]) -> int:
        """Gỡ hàng loạt các mã Dàn Ý đã tự xóa khỏi saved_ideas.json & đánh dấu deleted_ids."""
        clean_ids = sorted({str(x or "").strip() for x in (ma_ids or []) if str(x or "").strip()})
        if not clean_ids:
            return 0
        target_set = set(clean_ids)
        with self._lock:
            self._mark_ids_deleted(clean_ids)
            before_list = self.load_saved_ideas()
            ideas = [it for it in before_list if str(it.get("ma_id", "")).strip() not in target_set]
            removed = len(before_list) - len(ideas)
            self.save_ideas_list(ideas)
        return removed

    def delete_idea(self, ma_id: str) -> List[Dict[str, Any]]:
        self._mark_ids_deleted([ma_id])
        pdir = self.projects_dir / ma_id
        if pdir.exists():
            try:
                (pdir / ".deleted_by_user").write_text("1", encoding="utf-8")
            except Exception:
                pass
        ideas = [it for it in self.load_saved_ideas() if str(it.get("ma_id")) != ma_id]
        self.save_ideas_list(ideas)
        return ideas

    def delete_all_ideas(self) -> List[Dict[str, Any]]:
        ideas = self.load_saved_ideas()
        self._mark_ids_deleted([str(it["ma_id"]) for it in ideas if it.get("ma_id")])
        self.save_ideas_list([])
        return []

    def _ask_writer_ai(
        self,
        *,
        ma_id: str,
        prompt: str,
        step_label: str,
        ai_provider: str = "chatgpt_web",
        preferred_acc_id: Optional[str] = None,
        session: Optional[Any] = None,
        force_new_chat: bool = False,
    ) -> str:
        prov = str(ai_provider or "chatgpt_web").lower()
        if prov == "gemini_web":
            acc = preferred_acc_id if (preferred_acc_id and str(preferred_acc_id).startswith("gemini")) else "gemini_1"
            gsess = session if isinstance(session, gemweb.GeminiWebSession) else gemweb.GeminiWebSession(project_id=ma_id, acc_id=acc)
            try:
                if force_new_chat:
                    gsess.start_fresh_chat()
                return gsess.send_prompt_and_wait(prompt, timeout_sec=1800, step_label=step_label, should_stop_cb=lambda: self.should_stop)
            finally:
                if session is None:
                    gsess.close_session_tab(keep_open=False)

        csess = session if isinstance(session, cgweb.ChatGPTWebSession) else cgweb.ChatGPTWebSession(project_id=ma_id, acc_id=preferred_acc_id or "acc_1")
        try:
            if force_new_chat:
                csess.start_fresh_chat()
            return csess.send_prompt_and_wait(prompt, timeout_sec=1800, step_label=step_label, should_stop_cb=lambda: self.should_stop)
        finally:
            if session is None:
                csess.close_session_tab(keep_open=False)

    def _maybe_extract_web_d1_d10(
        self,
        *,
        ma_id: str,
        proj_dir: Path,
        source_file: Path,
        target_kind: str,
        title: str = "",
        inline_excerpt: str = "",
        ai_provider: str = "chatgpt_web",
        preferred_acc_id: Optional[str] = None,
        session: Optional[Any] = None,
        force: bool = False,
    ) -> Optional[Dict[str, str]]:
        """Hỏi nối tiếp ngay trên tab ChatGPT/Gemini Web đang mở để rút sẵn D1–D10 + XƯƠNG_SỐNG."""
        try:
            wf_cfg = self.cg_project_manager.get_workflow_config()
            if not wf_cfg.get("auto_extract_d1_d10_web", True) or self.should_stop:
                return None
        except Exception:
            if self.should_stop:
                return None

        prov = str(ai_provider or "chatgpt_web").lower()
        prov_lbl = "gemini_web" if prov == "gemini_web" else "chatgpt_web"
        model_lbl = "gemini_web_in_chat" if prov == "gemini_web" else "chatgpt_web_in_chat"
        out_fn = OUTLINE_FINGERPRINT_FILE if target_kind == "outline" else "dau_van_tay_noi_dung.json"
        kind_vi = "Dàn Ý" if target_kind == "outline" else "Kịch bản"

        def _ask_in_chat(prompt_txt: str, lbl: str) -> str:
            return self._ask_writer_ai(
                ma_id=ma_id,
                prompt=prompt_txt,
                step_label=lbl,
                ai_provider=ai_provider,
                preferred_acc_id=preferred_acc_id,
                session=session,
                force_new_chat=False,
            )

        res = df.extract_and_persist_in_chat_fingerprint(
            proj_dir=proj_dir,
            ma_id=ma_id,
            source_file=source_file,
            out_filename=out_fn,
            target_kind=target_kind,
            channel="padre_mx",
            dims=sc.CONTENT_DIMS,
            ask_in_chat_fn=_ask_in_chat,
            title=title,
            inline_excerpt=inline_excerpt,
            provider_label=prov_lbl,
            model_label=model_lbl,
            read_encoding="utf-8-sig",
            force=force,
            log_warn_fn=lambda m: log_warn("SCRIPT", m),
        )
        if res is not None:
            eng_vi = "Gemini Web" if prov == "gemini_web" else "ChatGPT Web"
            msg = f"[{ma_id}] 🧬 Đã nhờ {eng_vi} rút sẵn D1–D10 ({kind_vi}) -> {out_fn} (tiết kiệm 100% lúc Check Trùng!)."
            log_info("SCRIPT", msg)
            self._set_state(message=msg)
        return res

    def _generate_green_only_image(
        self,
        *,
        ma_id: str,
        proj_dir: Path,
        title_es: str,
        seo_text: str,
        script_text: str,
        ai_provider: str = "chatgpt_web",
        preferred_acc_id: Optional[str] = None,
        cg_session: Optional[Any] = None,
    ) -> Path:
        """
        Tạo DUY NHẤT `THUMBNAIL-NENXANH.png` (9:16 nền #00FF00 chuẩn tách nền),
        KHÔNG tạo `THUMBNAIL.png`. Tự động failover ChatGPT Web <-> Gemini Web (5 nick).
        """
        out_path = proj_dir / "THUMBNAIL-NENXANH.png"
        if out_path.exists() and gpu._is_green_plate_clean_and_large(out_path):
            return out_path

        green_skill = _load_skill_doc(self.root_dir, "05_seo_thumbnail_padre_mx")
        context_snip = (seo_text or script_text or "")[:1800]
        prompt = f"""Crea UNA imagen vertical 9:16 (formato retrato completo) para el canal Mexico Ông Già:
TITULO: {title_es}
CONTEXTO DEL PROTAGONISTA:
{context_snip}

REGLAS OBLIGATORIAS PARA PANTALLA VERDE (THUMBNAIL-NENXANH.png):
1. Fondo 100% VERDE PURO SOLIDO (#00FF00), plano, uniforme, sin sombras en el suelo, sin degradados, sin texto, sin letras, sin logos, sin utileria ni fondo arquitectonico.
2. Un solo hombre mexicano mayor de 65 a 75 anos (piel morena clara con arrugas reales, cabello canoso, bigote recio mexicano, mirada firme y digna), cuerpo completo de pies a cabeza centrado verticalmente.
3. Vestimenta autentica mexicana del oficio/contexto de la historia (guayabera limpia o camisa de mezclilla y sombrero fino/botas rancheras o ropa humilde de taller segun la historia).
4. Fotografia hiperrealista de estudio, nitida, estilo cine. NO generar texto en la imagen."""

        last_err: Optional[Exception] = None
        providers = ["chatgpt_web", "gemini_web"] if str(ai_provider).lower() != "gemini_web" else ["gemini_web", "chatgpt_web"]
        for prov in providers:
            try:
                if prov == "chatgpt_web":
                    sess = cg_session if isinstance(cg_session, cgweb.ChatGPTWebSession) else cgweb.ChatGPTWebSession(project_id=ma_id, acc_id=preferred_acc_id or "acc_1")
                    try:
                        img_bytes = sess.generate_image_and_harvest_base64(
                            prompt,
                            step_label=f"GREEN_ONLY_{ma_id}",
                            should_stop_cb=lambda: self.should_stop,
                        )
                    finally:
                        if cg_session is None:
                            sess.close_session_tab(keep_open=False)
                else:
                    last_gem_err: Optional[Exception] = None
                    img_bytes = b""
                    for g_acc in gemweb.GEMINI_ACC_IDS:
                        if self.should_stop:
                            break
                        try:
                            gs = gemweb.GeminiWebSession(project_id=ma_id, acc_id=g_acc)
                            try:
                                img_bytes = gs.generate_image_and_harvest_base64(
                                    prompt,
                                    step_label=f"GREEN_ONLY_GEM_{ma_id}",
                                    should_stop_cb=lambda: self.should_stop,
                                )
                                if img_bytes:
                                    break
                            finally:
                                gs.close_session_tab(keep_open=False)
                        except Exception as gexc:
                            last_gem_err = gexc
                    if not img_bytes:
                        raise RuntimeError(f"Gemini 5 nick không tạo được ảnh: {last_gem_err}")

                is_ph, ph_reason = gpu.is_chatgpt_placeholder_image_bytes(img_bytes)
                if is_ph:
                    raise RuntimeError(f"Ảnh nhận về không hợp lệ/placeholder ({ph_reason}).")
                composed = gpu.compose_chatgpt_9_16_green_portrait_to_plate(img_bytes)
                out_path.write_bytes(composed)
                gpu._write_green_plate_stamp(out_path)
                return out_path
            except Exception as exc:
                last_err = exc
                log_warn("SCRIPT", f"[{ma_id}] Tạo THUMBNAIL-NENXANH.png qua {prov} lỗi: {exc}")
        raise RuntimeError(f"Không thể tạo THUMBNAIL-NENXANH.png: {last_err}")

    def run_single_project(
        self,
        ma_id: str,
        *,
        only_outline: bool = False,
        ai_provider: str = "chatgpt_web",
        preferred_acc_id: Optional[str] = None,
        run_qa_override: Optional[bool] = None,
        generate_green_override: Optional[bool] = None,
        force_rewrite_script: bool = False,
        exclude_accs: Optional[Set[str]] = None,
        exclude_project_ids: Optional[Iterable[str]] = None,
        force_new_project: bool = False,
    ) -> Dict[str, Any]:
        proj_dir = self.projects_dir / ma_id
        proj_dir.mkdir(parents=True, exist_ok=True)
        ideas = self.load_saved_ideas()
        idea = next((it for it in ideas if str(it.get("ma_id")) == ma_id), {"ma_id": ma_id, "locked_title": ma_id})
        if force_rewrite_script:
            for old_fn in ("step3_architecture.txt", "part_a.txt", "part_b.txt", "part_c.txt", "script_clean.txt"):
                old_p = proj_dir / old_fn
                if old_p.exists():
                    try:
                        old_p.unlink()
                    except Exception:
                        pass
        title_es = str(idea.get("locked_title") or idea.get("draft_title_ja") or idea.get("title_es") or ma_id).strip()
        cand_v52 = idea.get("candidate_v52") or {}
        if not cand_v52 and (proj_dir / "candidate_v52.json").exists():
            try:
                cand_v52 = json.loads((proj_dir / "candidate_v52.json").read_text(encoding="utf-8-sig"))
            except Exception:
                cand_v52 = {}
        if not cand_v52:
            sampled = v52.sample_v52_design_seeds(self.root_dir, count=1, seed=abs(hash(ma_id)) % 100000)
            seeds_list = sampled.get("seeds") if isinstance(sampled, dict) else []
            cand_v52 = seeds_list[0] if seeds_list else {}
        if cand_v52:
            _atomic_write_json(proj_dir / "candidate_v52.json", cand_v52)

        wf_cfg = self.cg_project_manager.get_workflow_config()
        run_qa_step5 = bool(wf_cfg.get("run_qa_step5", False) if run_qa_override is None else run_qa_override)
        gen_green = bool(wf_cfg.get("generate_green_only_on_write", True) if generate_green_override is None else generate_green_override)
        use_proj_only = bool(wf_cfg.get("use_project_only_workflow", True))

        # Gán & khóa độc quyền 1 Project-only per tab (3 Tab = 3 Project riêng biệt trên mỗi tài khoản)
        locked_cg_pid: Optional[str] = None
        rebalanced_project = False
        session: Any = None
        target_acc: str = str(preferred_acc_id or "")
        excluded_acc_set: Set[str] = {str(x).strip() for x in (exclude_accs or ()) if str(x).strip()}
        excluded_proj_set: Set[str] = {str(x).strip() for x in (exclude_project_ids or ()) if str(x).strip()}
        excluded_proj_set.update(scp.get_idea_failed_project_ids(idea))
        must_rotate_new_project = bool(force_new_project)
        if str(ai_provider).lower() != "gemini_web":
            part_a_pre = proj_dir / "part_a.txt"
            rebalance_ok = bool(force_rewrite_script) or (
                not part_a_pre.exists() or part_a_pre.stat().st_size < 200
            )
            st_all: Dict[str, Any] = {}
            try:
                st_all = cgweb.check_all_web_accounts_status(force_refresh=True).get("accounts", {})
            except Exception:
                try:
                    st_all = cgweb.check_all_web_accounts_status(force_refresh=False).get("accounts", {})
                except Exception:
                    st_all = {}
            allowed_accs_live: Optional[List[str]] = None
            if preferred_acc_id and str(preferred_acc_id).strip() in excluded_acc_set:
                preferred_acc_id = None
            if not preferred_acc_id:
                try:
                    logged_live = [
                        aid for aid, st in st_all.items()
                        if st.get("logged_in")
                        and aid not in excluded_acc_set
                        and not cgweb.is_account_in_cooldown(aid)[0]
                    ]
                    if not logged_live:
                        logged_live = [
                            aid for aid, st in st_all.items()
                            if st.get("logged_in")
                            and not cgweb.is_account_in_cooldown(aid)[0]
                        ]
                    if logged_live:
                        allowed_accs_live = logged_live
                    else:
                        live_accs = [
                            aid for aid, st in st_all.items()
                            if scp.evaluate_project_health(aid, live_accounts_status=st_all, treat_no_profile_as_dead=False)["usable"]
                            and not (st.get("browser_open") and not st.get("logged_in"))
                            and not cgweb.is_account_in_cooldown(aid)[0]
                        ]
                        if live_accs:
                            allowed_accs_live = live_accs
                except Exception:
                    allowed_accs_live = None
            elif st_all:
                h_pref = scp.evaluate_project_health(str(preferred_acc_id).strip(), live_accounts_status=st_all, treat_no_profile_as_dead=False)
                if not h_pref["usable"]:
                    # Nếu user để nick ưu tiên nhưng nick đó đã Out -> bỏ preferred để tự chuyển sang nick đang sống
                    preferred_acc_id = None

            # Nếu idea đang trỏ tới Nick/Project cũ đã Out, đổi Email, bị exclude hoặc lỗi liên tiếp -> gỡ ngay!
            idea_for_bind = dict(idea) if isinstance(idea, dict) else {}
            b_old_acc = str(idea_for_bind.get("bound_acc_id") or "").strip()
            b_old_pid = str(idea_for_bind.get("bound_cg_project_id") or "").strip()
            if b_old_pid and b_old_acc:
                with self.cg_project_manager._lock:
                    old_p_reg = next(
                        (p for p in self.cg_project_manager._state.get("projects", []) if p.get("cg_project_id") == b_old_pid),
                        {},
                    )
                    old_p_st = str(old_p_reg.get("status") or "")
                h_old = scp.evaluate_project_health(
                    b_old_acc,
                    project_status=old_p_st,
                    inaccessible_flag=(old_p_st.lower() == "inaccessible"),
                    inaccessible_reason=str(old_p_reg.get("dead_reason") or ""),
                    live_accounts_status=st_all,
                    treat_no_profile_as_dead=False,
                    owner_email=str(idea_for_bind.get("bound_owner_email") or old_p_reg.get("owner_email") or ""),
                    owner_user_id=str(idea_for_bind.get("bound_owner_user_id") or old_p_reg.get("owner_user_id") or ""),
                    owner_identity=str(idea_for_bind.get("bound_owner_identity") or old_p_reg.get("owner_identity") or ""),
                )
                pref_diff = bool(preferred_acc_id and str(preferred_acc_id).strip() != b_old_acc)
                rotate_old = bool(must_rotate_new_project or b_old_pid in excluded_proj_set or b_old_acc in excluded_acc_set)
                dead_or_unusable = bool(not h_old["usable"])
                if dead_or_unusable or pref_diff or (cgweb.is_account_in_cooldown(b_old_acc)[0] and pref_diff) or rotate_old:
                    dead_st_mx = (
                        "inaccessible"
                        if old_p_st.lower() == "inaccessible"
                        else ("identity_changed" if str(h_old.get("health") or "").upper() == "IDENTITY_CHANGED" else "dead_account")
                    )
                    excluded_proj_set.add(b_old_pid)
                    must_rotate_new_project = must_rotate_new_project or (b_old_pid in excluded_proj_set and not dead_or_unusable and not pref_diff)
                    self.cg_project_manager.unbind_item_project(
                        ma_id,
                        mark_project_dead=dead_or_unusable,
                        dead_status=dead_st_mx,
                        dead_reason=(
                            h_old.get("reason")
                            or (f"Project cũ {b_old_pid} đã lỗi liên tiếp -> tạo Project mới" if rotate_old else f"Nick {b_old_acc} đã Out hoặc đổi Email")
                        ),
                    )
                    self._update_idea_record(ma_id, **scp.clear_idea_project_binding_fields())
                    for _bk in scp.clear_idea_project_binding_fields():
                        idea_for_bind.pop(_bk, None)
                    rebalance_ok = True

            if use_proj_only:
                created_sess_box: Dict[str, Any] = {"session": None, "acc_id": ""}

                def _create_mx_project(chosen_acc: str, proj_name_arg: str, tab_idx: int) -> Tuple[str, str]:
                    s = cgweb.ChatGPTWebSession(project_id=ma_id, acc_id=chosen_acc)
                    try:
                        ens = self.cg_project_manager.ensure_slot_project_ready(
                            ma_id,
                            slot_cfg={
                                "acc_id": chosen_acc,
                                "project_name": proj_name_arg,
                                "tab_index": tab_idx,
                            },
                            cg_session=s,
                            should_stop_cb=lambda: self.should_stop,
                        )
                        purl = str((ens or {}).get("project_url") or ((ens or {}).get("slot") or {}).get("cg_project_url") or "").strip()
                        pid_new = str((ens or {}).get("cg_project_id") or ((ens or {}).get("slot") or {}).get("cg_project_id") or "").strip()
                        created_sess_box["session"] = s
                        created_sess_box["acc_id"] = chosen_acc
                        return pid_new, purl
                    except Exception:
                        try:
                            s.close_session_tab(keep_open=False)
                        except Exception:
                            pass
                        raise

                binding = self.cg_project_manager.acquire_project_for_item(
                    ma_id,
                    preferred_acc_id=preferred_acc_id,
                    allowed_accs=allowed_accs_live,
                    create_fn=_create_mx_project,
                    idea_obj=idea_for_bind,
                    rebalance_if_busy=rebalance_ok,
                    should_stop_cb=lambda: self.should_stop,
                    live_accounts_status=st_all,
                    exclude_project_ids=excluded_proj_set,
                    force_new_project=must_rotate_new_project,
                )
                target_acc = str(binding.get("acc_id") or preferred_acc_id or "acc_1")
                locked_cg_pid = str(binding.get("cg_project_id") or "").strip() or None
                locked_cg_url = str(binding.get("cg_project_url") or "").strip()
                rebalanced_project = bool(binding.get("rebalanced"))

                if created_sess_box["session"] is not None and created_sess_box["acc_id"] == target_acc:
                    session = created_sess_box["session"]
                    if locked_cg_url and hasattr(session, "set_project_url"):
                        session.set_project_url(locked_cg_url)
                else:
                    if created_sess_box["session"] is not None:
                        try:
                            created_sess_box["session"].close_session_tab(keep_open=False)
                        except Exception:
                            pass
                    session = cgweb.ChatGPTWebSession(
                        project_id=ma_id,
                        acc_id=target_acc,
                        cg_project_url=locked_cg_url or None,
                    )
                session.expected_owner_email = str(binding.get("owner_email") or "")
                session.expected_owner_identity = str(binding.get("owner_identity") or "")

                def _on_mx_proj_switch(old_acc: str, new_acc: str, dead_url: str) -> Optional[str]:
                    nonlocal target_acc, locked_cg_pid, locked_cg_url, rebalanced_project
                    old_p = locked_cg_pid
                    if old_p:
                        excluded_proj_set.add(old_p)
                        self.cg_project_manager.release_project_in_use(old_p, ma_id)
                        self.cg_project_manager.unbind_item_project(
                            ma_id,
                            mark_project_dead=True,
                            dead_status=("inaccessible" if old_acc == new_acc else "dead_account"),
                            dead_reason=f"Nick {old_acc} đã Out hoặc Project {dead_url} không truy cập được",
                        )
                    self._update_idea_record(ma_id, **scp.clear_idea_project_binding_fields())
                    def _create_recovery_proj(c_acc: str, p_name: str, t_idx: int) -> Tuple[str, str]:
                        ts = cgweb.ChatGPTWebSession(project_id=ma_id, acc_id=c_acc)
                        try:
                            ens_r = self.cg_project_manager.ensure_slot_project_ready(
                                ma_id,
                                slot_cfg={"acc_id": c_acc, "project_name": p_name, "tab_index": t_idx},
                                cg_session=ts,
                                should_stop_cb=lambda: self.should_stop,
                            )
                            return (
                                str((ens_r or {}).get("cg_project_id") or "").strip(),
                                str((ens_r or {}).get("project_url") or "").strip(),
                            )
                        finally:
                            try:
                                ts.close_session_tab(keep_open=False)
                            except Exception:
                                pass

                    new_b = self.cg_project_manager.acquire_project_for_item(
                        ma_id,
                        preferred_acc_id=new_acc,
                        create_fn=_create_recovery_proj,
                        idea_obj={},
                        rebalance_if_busy=True,
                        should_stop_cb=lambda: self.should_stop,
                        exclude_project_ids=excluded_proj_set,
                        force_new_project=True,
                    )
                    target_acc = str(new_b.get("acc_id") or new_acc)
                    locked_cg_pid = str(new_b.get("cg_project_id") or "").strip() or None
                    locked_cg_url = str(new_b.get("cg_project_url") or "").strip()
                    rebalanced_project = True
                    if locked_cg_pid:
                        self._update_idea_record(
                            ma_id,
                            bound_acc_id=target_acc,
                            bound_cg_project_id=locked_cg_pid,
                            bound_cg_project_url=locked_cg_url,
                            bound_project_name=str(new_b.get("project_name") or locked_cg_pid),
                            bound_tab_index=int(new_b.get("tab_index", 0) or 0),
                            bound_owner_email=str(new_b.get("owner_email") or ""),
                            bound_owner_user_id=str(new_b.get("owner_user_id") or ""),
                            bound_owner_identity=str(new_b.get("owner_identity") or ""),
                        )
                    return locked_cg_url or None

                if hasattr(session, "on_project_account_switched"):
                    session.on_project_account_switched = _on_mx_proj_switch

                if locked_cg_pid:
                    self._update_idea_record(
                        ma_id,
                        bound_acc_id=target_acc,
                        bound_cg_project_id=locked_cg_pid,
                        bound_cg_project_url=locked_cg_url,
                        bound_project_name=str(binding.get("project_name") or locked_cg_pid),
                        bound_tab_index=int(binding.get("tab_index", 0) or 0),
                        bound_owner_email=str(binding.get("owner_email") or ""),
                        bound_owner_user_id=str(binding.get("owner_user_id") or ""),
                        bound_owner_identity=str(binding.get("owner_identity") or ""),
                    )
            else:
                target_acc = preferred_acc_id or (allowed_accs_live[0] if allowed_accs_live else "acc_1")
                session = cgweb.ChatGPTWebSession(project_id=ma_id, acc_id=target_acc)
        else:
            target_acc = preferred_acc_id if (preferred_acc_id and str(preferred_acc_id).startswith("gemini")) else "gemini_1"
            session = gemweb.GeminiWebSession(project_id=ma_id, acc_id=target_acc)

        try:
            # --- BƯỚC 1: TẠO DÀN Ý 7 PART (STEP 2 + V5.2) ---
            outline_path = proj_dir / "step3_architecture.txt"
            outline_freshly_written = False
            if force_rewrite_script or not outline_path.exists() or outline_path.stat().st_size < 500:
                self._update_idea_record(ma_id, status="RUNNING", current_step="📝 Đang viết Dàn ý 7 Part PADRE MX V5.2...")
                self._set_state(current_ma_id=ma_id, current_step=f"Dàn ý 7 Part ({ma_id})", message=f"[{ma_id}] Đang tạo Dàn ý 7 Part PADRE MX V5.2...")
                skill_02 = _load_skill_doc(self.root_dir, "02_gian_y_padre_mx", ("CANON_AND_LEDGER_TEMPLATES.md", "MEXICO_REALITY_GUARD.md"))
                v52_stage_a = v52.build_stage_a_v52_prompt_block(self.root_dir, cand_v52)
                handoff_ctx = build_step2_prompt_from_idea(idea, skill_02)
                p_outline = f"""{skill_02}

{v52_stage_a}

========== DỮ LIỆU ĐẦU VÀO ({ma_id})
{handoff_ctx}

YÊU CẦU: Lập COMPLETE OUTLINE (7 PART, `PART_LOCK`, `CANON_TABLE`, `PAYOFF_LEDGER`, `RETENTION_LEDGER`) cho tiêu đề trên bằng es-MX chuẩn (nghe bằng tai 70.000-80.000 ký tự). Tuyệt đối không viết kịch bản chi tiết lúc này."""
                outline_txt = self._ask_writer_ai(ma_id=ma_id, prompt=p_outline, step_label=f"OUTLINE_{ma_id}", ai_provider=ai_provider, preferred_acc_id=target_acc, session=session, force_new_chat=True)
                outline_path.write_text(outline_txt, encoding="utf-8")
                outline_freshly_written = True
                v52.persist_outline_handoff_lock(proj_dir, ma_id, outline_txt, cand_v52)
                self._update_idea_record(ma_id, has_outline=True, status="OUTLINE_READY", current_step="👀 Đã xong Dàn ý — Chờ kiểm tra/Duyệt")
            else:
                outline_txt = outline_path.read_text(encoding="utf-8-sig", errors="ignore")
                if not (proj_dir / "outline_sha256.txt").exists():
                    v52.persist_outline_handoff_lock(proj_dir, ma_id, outline_txt, cand_v52)
                if only_outline:
                    self._update_idea_record(
                        ma_id,
                        has_outline=True,
                        status="OUTLINE_READY",
                        current_step=(
                            "✅ Đã duyệt Dàn ý — Chờ viết Kịch bản"
                            if idea.get("approved_for_script")
                            else "👀 Đã xong Dàn ý — Chờ kiểm tra/Duyệt"
                        ),
                    )

            self._maybe_extract_web_d1_d10(
                ma_id=ma_id,
                proj_dir=proj_dir,
                source_file=outline_path,
                target_kind="outline",
                title=title_es,
                inline_excerpt=("" if outline_freshly_written else outline_txt[:22000]),
                ai_provider=ai_provider,
                preferred_acc_id=target_acc,
                session=session,
            )

            if only_outline:
                self._update_idea_record(ma_id, **scp.clear_project_failure_fields())
                return {"ma_id": ma_id, "ok": True, "mode": "OUTLINE_ONLY", "outline_chars": len(outline_txt)}

            # Kiểm tra SHA dàn ý trước khi viết 3 Stage
            sha_ok, _, act_sha = v52.verify_outline_sha256(proj_dir, outline_txt)
            if not sha_ok:
                locked_obj = v52.persist_outline_handoff_lock(proj_dir, ma_id, outline_txt, cand_v52)
                act_sha = str(locked_obj.get("outline_sha256") or act_sha)

            # --- BƯỚC 2: VIẾT KỊCH BẢN 3 STAGE A / B / C (70.000 - 80.000 KÝ TỰ es-MX) ---
            script_path = proj_dir / "script_clean.txt"
            stages_freshly_written = False
            if force_rewrite_script or not script_path.exists() or pure_char_count(script_path.read_text(encoding="utf-8-sig", errors="ignore")) < 58000:
                stages_freshly_written = True
                skill_03 = _load_skill_doc(self.root_dir, "03_viet_kich_ban_padre_mx", ("ES_MX_TTS_STYLE_GUIDE.md", "MEXICO_REALITY_GUARD.md"))
                v52_stage_b = v52.build_stage_b_v52_prompt_block(self.root_dir, cand_v52, outline_sha256=act_sha)
                outline_cut = outline_txt[:24000]

                pa_path = proj_dir / "part_a.txt"
                pb_path = proj_dir / "part_b.txt"
                pc_path = proj_dir / "part_c.txt"
                need_a = force_rewrite_script or not (pa_path.exists() and pure_char_count(pa_path.read_text(encoding="utf-8-sig", errors="ignore")) >= 14000)
                need_b = force_rewrite_script or not (pb_path.exists() and pure_char_count(pb_path.read_text(encoding="utf-8-sig", errors="ignore")) >= 20000)
                need_c = force_rewrite_script or not (pc_path.exists() and pure_char_count(pc_path.read_text(encoding="utf-8-sig", errors="ignore")) >= 14000)

                # Stage A: [PART 1] - [PART 2] (20,000 - 24,000 chars)
                if not need_a:
                    stage_a = pa_path.read_text(encoding="utf-8-sig", errors="ignore")
                    self._set_state(current_ma_id=ma_id, current_step=f"Khôi phục Stage A ({ma_id})", message=f"[{ma_id}] ♻️ Giữ nguyên Stage A đã lưu trên ổ cứng -> viết tiếp!")
                else:
                    self._set_state(current_ma_id=ma_id, current_step=f"Viết Stage A ({ma_id})", message=f"[{ma_id}] Đang viết Stage A ([PART 1] - [PART 2], 20k-24k)...")
                    p_a = f"""{skill_03}

========== DÀN Ý ĐÃ KHÓA ({ma_id})
{outline_cut}

NHIỆM VỤ STAGE A: Viết trọn vẹn `[PART 1]` và `[PART 2]` bằng tiếng Tây Ban Nha Mexico (es-MX) thu âm trực tiếp, tổng độ dài 20.000-24.000 ký tự thuần (không tính dòng tiêu đề). P2 >= 10.000 ký tự. Không ghi chú bàn giao."""
                    stage_a = self._ask_writer_ai(
                        ma_id=ma_id,
                        prompt=p_a,
                        step_label=f"STAGE_A_{ma_id}",
                        ai_provider=ai_provider,
                        preferred_acc_id=target_acc,
                        session=session,
                        force_new_chat=bool(rebalanced_project or must_rotate_new_project or outline_freshly_written),
                    )
                    pa_path.write_text(stage_a, encoding="utf-8")

                # Stage B: [PART 3] - [PART 5] (30,000 - 35,000 chars) + RULES_APP_B_SCENE_VARIATION
                if not need_b:
                    stage_b = pb_path.read_text(encoding="utf-8-sig", errors="ignore")
                    self._set_state(current_ma_id=ma_id, current_step=f"Khôi phục Stage B ({ma_id})", message=f"[{ma_id}] ♻️ Giữ nguyên Stage B đã lưu trên ổ cứng -> viết tiếp!")
                else:
                    self._set_state(current_ma_id=ma_id, current_step=f"Viết Stage B ({ma_id})", message=f"[{ma_id}] Đang viết Stage B ([PART 3] - [PART 5], 30k-35k)...")
                    outline_ctx_b = f"\n========== DÀN Ý ĐÃ KHÓA ({ma_id})\n{outline_cut[:14000]}\n" if not need_a else ""
                    p_b = f"""{v52_stage_b}{outline_ctx_b}

========== ĐOẠN CUỐI STAGE A (viết nối tiếp liên mạch, không lặp lại)
...{stage_a[-1800:]}

NHIỆM VỤ STAGE B: Viết trọn vẹn `[PART 3]`, `[PART 4]`, `[PART 5]` bằng tiếng Tây Ban Nha Mexico (es-MX), tổng độ dài 30.000-35.000 ký tự thuần (không tính tiêu đề). Tuân thủ chặt RULES_APP_B_SCENE_VARIATION & liên tục từ Stage A."""
                    stage_b = self._ask_writer_ai(ma_id=ma_id, prompt=p_b, step_label=f"STAGE_B_{ma_id}", ai_provider=ai_provider, preferred_acc_id=target_acc, session=session, force_new_chat=bool(not need_a))
                    pb_path.write_text(stage_b, encoding="utf-8")

                # Stage C: [PART 6] - [PART 7] (20,000 - 25,000 chars)
                if not need_c:
                    stage_c = pc_path.read_text(encoding="utf-8-sig", errors="ignore")
                else:
                    self._set_state(current_ma_id=ma_id, current_step=f"Viết Stage C ({ma_id})", message=f"[{ma_id}] Đang viết Stage C ([PART 6] - [PART 7], 20k-25k)...")
                    outline_ctx_c = f"========== DÀN Ý ĐÃ KHÓA ({ma_id})\n{outline_cut[:12000]}\n\n" if not need_b else ""
                    p_c = f"""{outline_ctx_c}========== ĐOẠN CUỐI STAGE B (viết nối tiếp liên mạch)
...{stage_b[-1800:]}

NHIỆM VỤ STAGE C: Viết trọn vẹn `[PART 6]` và `[PART 7]` bằng es-MX (P6 <= 12.000, P7 >= 10.000, tổng Stage C 20.000-25.000 ký tự thuần). Trả đầy đủ nợ nhân quả của `PAYOFF_LEDGER` và `MOTIF` tiêu đề."""
                    stage_c = self._ask_writer_ai(ma_id=ma_id, prompt=p_c, step_label=f"STAGE_C_{ma_id}", ai_provider=ai_provider, preferred_acc_id=target_acc, session=session, force_new_chat=bool(not need_b))
                    pc_path.write_text(stage_c, encoding="utf-8")

                full_script = sqg.assemble_stages({"A": stage_a, "B": stage_b, "C": stage_c})
                script_path.write_text(full_script, encoding="utf-8")
            else:
                full_script = script_path.read_text(encoding="utf-8-sig", errors="ignore")

            # --- BƯỚC 3: CÔNG TẮC QA STEP 4-5 (Mặc định TẮT cho nhanh; BẬT chạy Forensic QA + tối đa 1 sửa) ---
            metrics = sqg.count_script_metrics(full_script)
            qa_freshly_asked = False
            if run_qa_step5:
                self._set_state(current_ma_id=ma_id, current_step=f"QA Step 4-5 ({ma_id})", message=f"[{ma_id}] Đang chạy Forensic QA Step 4-5 (V4/V5.2)...")
                skill_04 = _load_skill_doc(self.root_dir, "04_kiem_dinh_kich_ban_padre_mx", ("MEXICO_REALITY_GUARD.md", "ROUND2_LISTENER_CHECKLIST.md"))
                p_qa = f"""{skill_04}

========== DÀN Ý GỐC ({ma_id})
{outline_txt[:14000]}

========== KỊCH BẢN ĐẦY ĐỦ ({metrics.get('body_chars', 0):,} ký tự thuần)
{full_script[:32000]}
[... ĐOẠN CUỐI ...]
{full_script[-16000:]}

Hãy rà soát logic, thời gian, nhân chứng, vật chứng, chính tả es-MX. Trả về báo cáo ngắn và danh sách lỗi cần vá (nếu `NEED_REPAIR`, ghi rõ vị trí và cách vá; nếu đạt chuẩn, ghi `QA_VERDICT: READY`)."""
                qa_rep = self._ask_writer_ai(ma_id=ma_id, prompt=p_qa, step_label=f"QA_{ma_id}", ai_provider=ai_provider, preferred_acc_id=target_acc, session=session, force_new_chat=True)
                qa_freshly_asked = True
                (proj_dir / "step4_audit_report.txt").write_text(qa_rep, encoding="utf-8")
                if "NEED_REPAIR" in qa_rep.upper() and "QA_VERDICT: READY" not in qa_rep.upper():
                    p_fix = f"""Thực hiện ĐÚNG 1 lượt sửa có phạm vi (Step 5) theo báo cáo QA sau mà không rút ngắn độ dài:\n{qa_rep[:6000]}\n\nHãy xuất lại toàn bộ kịch bản 7 Part đầy đủ sau khi sửa."""
                    fixed_script = self._ask_writer_ai(ma_id=ma_id, prompt=p_fix, step_label=f"REPAIR_KB_{ma_id}", ai_provider=ai_provider, preferred_acc_id=target_acc, session=session, force_new_chat=False)
                    if pure_char_count(fixed_script) >= 45000:
                        full_script = fixed_script
                        script_path.write_text(full_script, encoding="utf-8")
            else:
                # Kiểm tra nhanh chỉ số cơ bản không tốn token AI
                det_res = sqg.run_machine_script_gate(full_script, "padre_mx", self.root_dir)
                log_info("SCRIPT", f"[{ma_id}] Bỏ qua QA AI (run_qa_step5=False). Gate={det_res.get('gate')} | metrics={det_res.get('metrics')}")

            has_script_ctx_mx = qa_freshly_asked or (not run_qa_step5 and stages_freshly_written)
            self._maybe_extract_web_d1_d10(
                ma_id=ma_id,
                proj_dir=proj_dir,
                source_file=script_path,
                target_kind="script",
                title=title_es,
                inline_excerpt=("" if has_script_ctx_mx else df.build_balanced_script_excerpt(full_text=full_script, max_chars=32000)),
                ai_provider=ai_provider,
                preferred_acc_id=target_acc,
                session=session,
            )

            # --- BƯỚC 4: TẠO SEO es-MX (GIỮ PROMPT 16:9 CHỈ THAM KHẢO, KHÔNG TẠO THUMBNAIL.png) ---
            seo_path = proj_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt"
            if force_rewrite_script or not seo_path.exists() or seo_path.stat().st_size < 300:
                self._set_state(current_ma_id=ma_id, current_step=f"Viết SEO es-MX ({ma_id})", message=f"[{ma_id}] Đang tạo SEO YouTube es-MX...")
                skill_05 = _load_skill_doc(self.root_dir, "05_seo_thumbnail_padre_mx")
                p_seo = f"""{skill_05}

========== TIÊU ĐỀ KHÓA: {title_es}
========== TRÍCH ĐOẠN KỊCH BẢN ({ma_id})
{full_script[:6000]}
...
{full_script[-6000:]}

NHIỆM VỤ: Tạo bộ SEO YouTube đầy đủ bằng es-MX (Tiêu đề khóa chính, 2 Tiêu đề phụ, Mô tả cuốn hút, Thẻ Tags/Hashtags, Pinned Comment, và 1 Prompt tham khảo ảnh bìa 16:9 bằng tiếng Anh để người dùng dùng tay khi cần — CHÚ Ý KHÔNG TẠO FILE THUMBNAIL.png)."""
                seo_txt = self._ask_writer_ai(ma_id=ma_id, prompt=p_seo, step_label=f"SEO_{ma_id}", ai_provider=ai_provider, preferred_acc_id=target_acc, session=session, force_new_chat=False)
                seo_path.write_text(seo_txt, encoding="utf-8")
            else:
                seo_txt = seo_path.read_text(encoding="utf-8-sig", errors="ignore")

            # --- BƯỚC 5: TẠO DUY NHẤT `THUMBNAIL-NENXANH.png` (9:16 GREEN SCREEN) ---
            green_path: Optional[Path] = proj_dir / "THUMBNAIL-NENXANH.png"
            if gen_green:
                self._set_state(current_ma_id=ma_id, current_step=f"Tạo THUMBNAIL-NENXANH.png ({ma_id})", message=f"[{ma_id}] Đang tạo ảnh 9:16 THUMBNAIL-NENXANH.png (KHÔNG tạo THUMBNAIL.png)...")
                green_path = self._generate_green_only_image(
                    ma_id=ma_id,
                    proj_dir=proj_dir,
                    title_es=title_es,
                    seo_text=seo_txt,
                    script_text=full_script,
                    ai_provider=ai_provider,
                    preferred_acc_id=target_acc,
                    cg_session=session if isinstance(session, cgweb.ChatGPTWebSession) else None,
                )

            # --- BƯỚC 6: DỌN GÓI CÒN 5 NHÓM FILE SẠCH & ĐẨY SANG 03_DA_DUA_DI_TAO_KICH_BAN ---
            freed_bytes, removed_list = cleanup_after_script(proj_dir, ma_id, min_pure_chars=45000, remove_outline_files=True)
            cln_res = {"cleaned": bool(removed_list), "freed_bytes": freed_bytes, "removed_count": len(removed_list)}
            cls_dir = Path(str(json.loads(self.config_file.read_text(encoding="utf-8-sig")).get("classify_output_dir") or (self.root_dir / "KHO_PHAN_LOAI"))) if self.config_file.exists() else (self.root_dir / "KHO_PHAN_LOAI")
            latest_idea_row = next(
                (it for it in self.load_saved_ideas() if str(it.get("ma_id")) == ma_id),
                {},
            )
            sync_script_bundle_to_outline_folder(
                cls_dir,
                ma_id,
                proj_dir,
                outline_cluster_id=str(
                    latest_idea_row.get("outline_cluster_id")
                    or idea.get("outline_cluster_id")
                    or ""
                ),
            )

            self._update_idea_record(
                ma_id,
                has_outline=False if cln_res["cleaned"] else True,
                has_script=True,
                has_seo=True,
                has_green=bool(green_path and green_path.exists()),
                status="DONE",
                pure_chars=pure_char_count(full_script),
                current_step="✅ Đã xong KB + SEO + THUMBNAIL-NENXANH.png",
                **scp.clear_project_failure_fields(),
            )
            return {
                "ma_id": ma_id,
                "ok": True,
                "pure_chars": pure_char_count(full_script),
                "qa_executed": run_qa_step5,
                "green_plate": str(green_path) if (green_path and green_path.exists()) else "",
                "cleanup": cln_res,
            }
        except Exception as exc_proj:
            try:
                setattr(exc_proj, "failed_acc_id", getattr(session, "acc_id", None) or target_acc or None)
                if locked_cg_pid:
                    setattr(exc_proj, "failed_cg_project_id", locked_cg_pid)
                if getattr(session, "project_inaccessible_detected", False):
                    setattr(exc_proj, "project_inaccessible_detected", True)
                setattr(exc_proj, "script_err_kind", _classify_mx_script_error(exc_proj))
            except Exception:
                pass
            raise
        finally:
            if locked_cg_pid:
                try:
                    self.cg_project_manager.release_project_in_use(locked_cg_pid, ma_id)
                except Exception:
                    pass
            try:
                if session is not None:
                    session.close_session_tab(keep_open=False)
            except Exception:
                pass

    def start_run_ideas_async(
        self,
        *,
        ma_ids: List[str],
        auto_produce_video: bool = False,
        preferred_acc_id: Optional[str] = None,
        target_part_min: Optional[int] = None,
        force_rewrite_script: bool = False,
        max_retries: int = 1,
        ai_provider: str = "chatgpt_web",
        only_outline: bool = False,
        run_qa_step5: Optional[bool] = None,
        generate_green_only: Optional[bool] = None,
    ) -> Dict[str, Any]:
        clean_ids = [str(x).strip() for x in ma_ids if str(x).strip()]
        if not clean_ids:
            return {"ok": False, "message": "Chưa chọn mã dự án nào."}
        with self._run_lock:
            with self._lock:
                if self.state["running"]:
                    return {"ok": False, "message": f"Đang chạy tiến trình cho mã {self.state.get('current_ma_id')}. Hãy đợi xong hoặc bấm Dừng."}
                self.should_stop = False
                self.state = {
                    "running": True,
                    "mode": "OUTLINE_ONLY" if only_outline else "FULL_SCRIPT",
                    "progress": 2,
                    "current_ma_id": clean_ids[0],
                    "current_step": "Khởi động viết Dàn ý" if only_outline else "Khởi động",
                    "message": (
                        f"📝 Đang chuẩn bị viết Dàn ý 7 Part cho {len(clean_ids)} dự án..."
                        if only_outline
                        else f"Đang chuẩn bị chạy {len(clean_ids)} dự án..."
                    ),
                    "results": [],
                }
        for mid in clean_ids:
            try:
                self._update_idea_record(
                    mid,
                    status="RUNNING",
                    current_step="⏳ Đang xếp hàng viết Dàn ý 7 Part..." if only_outline else "⏳ Đang xếp hàng viết Kịch bản...",
                )
            except Exception:
                pass

        def _worker() -> None:
            results: List[Dict[str, Any]] = []
            try:
                ordered_ids = list(clean_ids)
                if len(clean_ids) > 1 and str(ai_provider).lower() != "gemini_web":
                    try:
                        by_id_map = {str(it.get("ma_id")): it for it in self.load_saved_ideas() if it.get("ma_id")}
                        ordered_ids = self.cg_project_manager.order_ideas_for_project_parallelism(clean_ids, by_id_map)
                    except Exception:
                        ordered_ids = list(clean_ids)

                wf_now = self.cg_project_manager.get_workflow_config()
                tabs_per_acc = max(1, int(wf_now.get("tabs_per_account", 3) or 3))
                if len(ordered_ids) == 1:
                    workers = 1
                    mx_slot_ctx: Dict[str, Any] = {"limit": 1, "last_ts": 0.0, "init_done": True}
                elif str(ai_provider).lower() == "gemini_web":
                    workers = min(len(ordered_ids), tabs_per_acc)
                    mx_slot_ctx = {"limit": workers, "last_ts": 0.0, "init_done": True}
                else:
                    total_slots_avail = max(
                        1,
                        len(getattr(cgweb, "CHATGPT_ACC_IDS", None) or getattr(cgweb, "ACCOUNTS_CONFIG", None) or ("acc_1",)),
                    )
                    workers = min(len(ordered_ids), max(tabs_per_acc, total_slots_avail * tabs_per_acc))
                    mx_slot_ctx = {"limit": tabs_per_acc, "last_ts": 0.0, "init_done": False}

                mx_slot_lock = threading.Lock()
                mx_active_slots = {"count": 0}

                def _refresh_mx_limit(force: bool = False) -> int:
                    now_mx = time.time()
                    if mx_slot_ctx["init_done"] and not force and (now_mx - float(mx_slot_ctx.get("last_ts") or 0.0)) < 3.5:
                        return int(mx_slot_ctx["limit"])
                    with mx_slot_lock:
                        now_in = time.time()
                        first_mx = not mx_slot_ctx["init_done"]
                        if not first_mx and not force and (now_in - float(mx_slot_ctx.get("last_ts") or 0.0)) < 3.5:
                            return int(mx_slot_ctx["limit"])
                        pending_mx_now = max(1, len(ordered_ids))
                        try:
                            perf_pre = str(json.loads(self.config_file.read_text(encoding="utf-8-sig")).get("performance_mode", "full_100")).lower()
                            if perf_pre == "work_70":
                                pending_mx_now = min(pending_mx_now, tabs_per_acc)
                        except Exception:
                            pass
                        if first_mx and not preferred_acc_id:
                            try:
                                scp.call_ensure_chatgpt_accounts_for_jobs(
                                    cgweb,
                                    needed_jobs=pending_mx_now,
                                    run_hidden=False,
                                )
                            except Exception:
                                pass
                        logged_n = 1
                        try:
                            try:
                                st_all = cgweb.check_all_web_accounts_status(
                                    force_refresh=True,
                                    auto_close_logged_out=bool(first_mx),
                                ).get("accounts", {})
                            except TypeError:
                                st_all = cgweb.check_all_web_accounts_status(force_refresh=True).get("accounts", {})
                            if preferred_acc_id and preferred_acc_id in st_all and st_all[preferred_acc_id].get("logged_in"):
                                logged_n = 1
                            else:
                                if first_mx and preferred_acc_id:
                                    try:
                                        scp.call_ensure_chatgpt_accounts_for_jobs(
                                            cgweb,
                                            needed_jobs=pending_mx_now,
                                            preferred_acc_id=preferred_acc_id,
                                            run_hidden=False,
                                        )
                                    except Exception:
                                        pass
                                    try:
                                        st_all = cgweb.check_all_web_accounts_status(force_refresh=True, auto_close_logged_out=True).get("accounts", {})
                                    except TypeError:
                                        st_all = cgweb.check_all_web_accounts_status(force_refresh=True).get("accounts", {})
                                logged_n = max(1, sum(1 for a in st_all.values() if a.get("logged_in")))
                        except Exception:
                            logged_n = 1
                        lim = min(len(ordered_ids), max(tabs_per_acc, logged_n * tabs_per_acc))
                        try:
                            perf_now = str(json.loads(self.config_file.read_text(encoding="utf-8-sig")).get("performance_mode", "full_100")).lower()
                            if perf_now == "work_70":
                                lim = min(lim, 3)
                        except Exception:
                            pass
                        mx_slot_ctx["limit"] = max(1, lim)
                        mx_slot_ctx["last_ts"] = time.time()
                        mx_slot_ctx["init_done"] = True
                        return int(mx_slot_ctx["limit"])

                if len(ordered_ids) > 1 and str(ai_provider).lower() != "gemini_web":
                    _refresh_mx_limit(force=True)

                def _run_mx_with_dynamic_slot(item_id: str):
                    if len(ordered_ids) > 1 and str(ai_provider).lower() != "gemini_web":
                        acquired = False
                        while not self.should_stop:
                            lim_now = _refresh_mx_limit(force=False)
                            with mx_slot_lock:
                                if mx_active_slots["count"] < lim_now:
                                    mx_active_slots["count"] += 1
                                    acquired = True
                                    break
                            time.sleep(0.75)
                        if not acquired:
                            return {"ma_id": item_id, "ok": False, "error": "Stopped"}
                    try:
                        use_gemini_mx = str(ai_provider).lower() == "gemini_web"
                        total_attempts = 1 + max(4, int(max_retries))
                        failed_accs_mx: Set[str] = set()
                        acc_fail_counts_mx: Dict[str, int] = {}
                        idea_init_mx = next((it for it in self.load_saved_ideas() if str(it.get("ma_id")) == item_id), {}) or {}
                        failed_pids_mx: Set[str] = set(scp.get_idea_failed_project_ids(idea_init_mx))
                        proj_fail_counts_mx: Dict[str, int] = {}
                        last_fp_mx = str(idea_init_mx.get("last_failed_cg_project_id") or "").strip()
                        if last_fp_mx:
                            try:
                                proj_fail_counts_mx[last_fp_mx] = int(idea_init_mx.get("project_fail_count") or 0)
                            except Exception:
                                proj_fail_counts_mx[last_fp_mx] = 0
                        init_bpid_mx = str(idea_init_mx.get("bound_cg_project_id") or "").strip()
                        force_new_proj_mx = bool((not use_gemini_mx) and init_bpid_mx and init_bpid_mx in failed_pids_mx)

                        for attempt_idx in range(total_attempts):
                            if self.should_stop:
                                return {"ma_id": item_id, "ok": False, "error": "Stopped"}
                            is_first = (attempt_idx == 0)
                            use_force_rw = bool(force_rewrite_script and is_first)
                            pref_now = None if force_new_proj_mx else preferred_acc_id
                            if attempt_idx > 0 and pref_now and pref_now in failed_accs_mx:
                                pref_now = None
                            try:
                                if attempt_idx > 0:
                                    step_r = (
                                        f"🆕 Tạo Project MỚI viết tiếp ({attempt_idx}/{total_attempts - 1})..."
                                        if force_new_proj_mx
                                        else f"🔄 Tự động thử lại ({attempt_idx}/{total_attempts - 1})..."
                                    )
                                    self._update_idea_record(
                                        item_id,
                                        status="RUNNING",
                                        retry_count=attempt_idx,
                                        current_step=step_r,
                                    )
                                    self._set_state(
                                        current_ma_id=item_id,
                                        current_step=step_r,
                                        message=(
                                            f"[{item_id}] 🆕 Chuyển sang TẠO PROJECT MỚI viết tiếp (Lần {attempt_idx}/{total_attempts - 1})..."
                                            if force_new_proj_mx
                                            else f"[{item_id}] 🔄 Thử lại viết kịch bản PADRE MX (Lần {attempt_idx}/{total_attempts - 1})..."
                                        ),
                                    )
                                return self.run_single_project(
                                    item_id,
                                    only_outline=only_outline,
                                    ai_provider=ai_provider,
                                    preferred_acc_id=pref_now,
                                    run_qa_override=run_qa_step5,
                                    generate_green_override=generate_green_only,
                                    force_rewrite_script=use_force_rw,
                                    exclude_accs=set(failed_accs_mx),
                                    exclude_project_ids=set(failed_pids_mx),
                                    force_new_project=bool(force_new_proj_mx),
                                )
                            except Exception as exc_mx:
                                if self.should_stop or "đã dừng theo yêu cầu" in str(exc_mx).lower():
                                    raise
                                err_kind = getattr(exc_mx, "script_err_kind", None) or _classify_mx_script_error(exc_mx)
                                if err_kind == "fatal" or attempt_idx >= total_attempts - 1:
                                    raise
                                cur_idea_mx = next((it for it in self.load_saved_ideas() if str(it.get("ma_id")) == item_id), {}) or {}
                                f_acc = str(getattr(exc_mx, "failed_acc_id", None) or cur_idea_mx.get("bound_acc_id") or pref_now or "").strip()
                                f_pid = str(getattr(exc_mx, "failed_cg_project_id", None) or cur_idea_mx.get("bound_cg_project_id") or "").strip()
                                if f_acc:
                                    acc_fail_counts_mx[f_acc] = acc_fail_counts_mx.get(f_acc, 0) + 1
                                    if err_kind in ("account", "rate_limit") or acc_fail_counts_mx[f_acc] >= scp.PROJECT_ROTATE_FAIL_THRESHOLD:
                                        failed_accs_mx.add(f_acc)
                                rotated_mx = False
                                if (not use_gemini_mx) and f_pid:
                                    proj_fail_counts_mx[f_pid] = proj_fail_counts_mx.get(f_pid, 0) + 1
                                    p_cnt, p_rot, f_fields = scp.record_project_failure_on_idea(
                                        cur_idea_mx, f_pid, threshold=scp.PROJECT_ROTATE_FAIL_THRESHOLD
                                    )
                                    eff_fails = max(proj_fail_counts_mx[f_pid], p_cnt)
                                    broken_mx = bool(
                                        getattr(exc_mx, "project_inaccessible_detected", False)
                                        or "PROJECT_INACCESSIBLE" in str(exc_mx)
                                        or "ACCOUNT_IDENTITY_CHANGED" in str(exc_mx)
                                    )
                                    if eff_fails >= scp.PROJECT_ROTATE_FAIL_THRESHOLD or p_rot or broken_mx:
                                        failed_pids_mx.add(f_pid)
                                        force_new_proj_mx = True
                                        rotated_mx = True
                                        try:
                                            self.cg_project_manager.unbind_item_project(
                                                item_id,
                                                mark_project_dead=broken_mx,
                                                dead_status="inaccessible",
                                                dead_reason=f"Project {f_pid} lỗi {eff_fails} lần liên tiếp -> chuyển Project mới",
                                            )
                                        except Exception:
                                            pass
                                        self._update_idea_record(
                                            item_id,
                                            **scp.clear_idea_project_binding_fields(),
                                            **f_fields,
                                        )
                                        log_warn(
                                            "SCRIPT",
                                            f"[{item_id}] 🔀 Project cũ ({f_pid}) đã lỗi {eff_fails} lần -> TỰ GỠ & sẽ TẠO PROJECT MỚI viết tiếp (giữ nguyên Dàn ý/Stage đã lưu)!",
                                        )
                                    elif f_fields:
                                        self._update_idea_record(item_id, **f_fields)
                                else:
                                    log_warn("SCRIPT", f"[{item_id}] Lỗi '{err_kind}' trên '{f_acc or '?'}': {str(exc_mx)[:150]}")
                                if not rotated_mx and not force_new_proj_mx:
                                    force_new_proj_mx = False
                                time.sleep(2.0 if not self.should_stop else 0.0)
                    finally:
                        if len(ordered_ids) > 1 and str(ai_provider).lower() != "gemini_web":
                            with mx_slot_lock:
                                mx_active_slots["count"] = max(0, mx_active_slots["count"] - 1)

                with ThreadPoolExecutor(max_workers=workers) as ex:
                    fut_map: Dict[Any, str] = {}
                    for mid in ordered_ids:
                        fut_map[ex.submit(_run_mx_with_dynamic_slot, mid)] = mid
                        if len(ordered_ids) > 1:
                            time.sleep(0.25)
                    for idx, fut in enumerate(as_completed(fut_map), 1):
                        mid = fut_map[fut]
                        try:
                            results.append(fut.result())
                        except Exception as exc:
                            log_error("SCRIPT", f"[{mid}] Lỗi xử lý: {exc}", exc=exc)
                            try:
                                self._update_idea_record(mid, status="ERROR", current_step=f"❌ Lỗi: {str(exc)[:80]}")
                            except Exception:
                                pass
                            results.append({"ma_id": mid, "ok": False, "error": str(exc)})
                        self._set_state(progress=round(100 * idx / len(clean_ids), 1), results=list(results))
                ok_cnt = sum(1 for r in results if r.get("ok"))
                self._set_state(
                    running=False,
                    progress=100,
                    current_step="Hoàn tất",
                    message=f"✅ Xong {ok_cnt}/{len(clean_ids)} dự án ({'Dàn ý' if only_outline else 'KB + SEO + Nền Xanh'}).",
                    results=results,
                )
            except Exception as exc:
                log_error("SCRIPT", f"Batch ADAS lỗi: {exc}", exc=exc)
                self._set_state(running=False, current_step="Lỗi", message=f"❌ Lỗi: {exc}", results=results)
            finally:
                try:
                    sweep_fn = getattr(cgweb, "sweep_completed_and_idle_tabs_across_all_accounts", None)
                    if callable(sweep_fn):
                        sweep_fn()
                except Exception:
                    pass
                try:
                    gem_sweep = getattr(gemweb, "sweep_all_gemini_idle_tabs", None)
                    if callable(gem_sweep):
                        gem_sweep()
                except Exception:
                    pass
                try:
                    self._last_disk_sync_ts = 0.0
                    self._sync_projects_disk_state()
                except Exception:
                    pass

        threading.Thread(target=_worker, daemon=True, name="ADASScriptEngineMX").start()
        return {"ok": True, "count": len(clean_ids), "ma_ids": clean_ids}
