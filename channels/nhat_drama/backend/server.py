"""
FastAPI Server cho ứng dụng độc lập APP_VIET_KICH_BAN (cổng mặc định 8900).
Chuyên biệt cho:
1. Tạo tiêu đề & tóm tắt Thẻ truyện V2 (kiểm tra Cổng 1 <= 35%).
2. Viết Tiêu đề + Kịch bản (40k–50k chữ, Chấm mù STEP 5) + SEO (không vẽ Thumbnail, không Render MP4).
3. Check trùng toàn bộ kho (tận dụng cache SHA256) và Phân loại thành các Cụm & Hạt giống độc lập.
"""

import asyncio
import ctypes
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import nine_router_client as nr
from .adas_script_engine import ADASScriptEngine, build_step2_prompt_from_idea, parse_idea_input_block
from .chatgpt_web_client import (
    check_all_web_accounts_status,
    ensure_chrome_debug_browser_open,
    set_chrome_window_visibility,
    sweep_completed_and_idle_tabs_across_all_accounts,
)
from .cluster_classifier import (
    OUTLINE_SENT_DIRNAME,
    OUTLINE_SPLIT_DIRNAME,
    ClusterClassifierService,
    import_external_folder_to_kho,
    move_outline_to_scripted_folder,
    sync_scripted_items_in_split_dir,
)
from .gemini_web_client import check_all_gemini_accounts_status, open_gemini_tab_on_account
from .logger_service import get_logger, log_info, log_warn
from .story_diversity import StoryCardError, StoryDiversityService
from .title_research_engine import TitleResearchService

OPEN_DIR_HELPER_DIR = (
    Path(r"E:\CACHE\App_Viet_Kich_Ban_UI")
    if Path("E:/").exists()
    else (Path(__file__).resolve().parent.parent / ".ui_profile")
)


def _is_non_default_desktop() -> bool:
    """Phát hiện tiến trình đang chạy trên Desktop ẩn (non-default session) của Windows."""
    if not sys.platform.startswith("win"):
        return False
    try:
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        h_desk = u32.GetThreadDesktop(k32.GetCurrentThreadId())
        buf = ctypes.create_unicode_buffer(256)
        if u32.GetUserObjectInformationW(h_desk, 2, buf, 512, None):
            desk_name = (buf.value or "").strip()
            if desk_name and desk_name.lower() != "default":
                return True
    except Exception:
        pass
    return False


def _launch_explorer_interactive(target: Path) -> bool:
    """
    Mở Windows Explorer lên màn hình Interactive của người dùng qua schtasks `/IT`
    bằng file `.ps1` UTF-8 BOM để giữ nguyên 100% đường dẫn tiếng Việt có dấu (VD: NHẬT).
    """
    try:
        OPEN_DIR_HELPER_DIR.mkdir(parents=True, exist_ok=True)
        ps1_path = OPEN_DIR_HELPER_DIR / "open_dir.ps1"
        safe_path = str(target).replace("'", "''")
        ps1_body = (
            f"$target = '{safe_path}'\n"
            "Start-Process -FilePath 'explorer.exe' -ArgumentList ('\"' + $target.Replace('\"', '') + '\"')\n"
        )
        ps1_path.write_text(ps1_body, encoding="utf-8-sig")
        tr_cmd = f'powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "{ps1_path}"'
        subprocess.run(
            ["schtasks", "/End", "/TN", "AppVietKichBanOpenDir"],
            capture_output=True,
            timeout=4,
            creationflags=0x08000000,
        )
        subprocess.run(
            [
                "schtasks",
                "/Create",
                "/TN",
                "AppVietKichBanOpenDir",
                "/TR",
                tr_cmd,
                "/SC",
                "ONCE",
                "/ST",
                "00:00",
                "/IT",
                "/F",
            ],
            capture_output=True,
            timeout=6,
            creationflags=0x08000000,
        )
        res_run = subprocess.run(
            ["schtasks", "/Run", "/TN", "AppVietKichBanOpenDir"],
            capture_output=True,
            timeout=6,
            creationflags=0x08000000,
        )
        return res_run.returncode == 0
    except Exception:
        return False


def _open_folder_on_desktop(target: Path) -> None:
    """Mở thư mục trên màn hình chính của hệ điều hành (xử lý được cả non-default desktop)."""
    if sys.platform.startswith("win"):
        if _is_non_default_desktop() and _launch_explorer_interactive(target):
            return
        try:
            os.startfile(str(target))
        except Exception:
            subprocess.Popen(["explorer.exe", str(target)])
    else:
        subprocess.Popen(["xdg-open", str(target)])


def _pick_folder_dialog(title: str, initial_dir: Optional[str] = None) -> str:
    """Mở hộp thoại chọn thư mục Windows bằng PowerShell/Tkinter an toàn trong thread riêng."""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        chosen = filedialog.askdirectory(title=title, initialdir=initial_dir or "")
        root.destroy()
        return chosen or ""
    except Exception:
        return ""


def create_app(root_dir: Optional[Path] = None) -> FastAPI:
    base_dir = Path(root_dir).resolve() if root_dir else Path(__file__).resolve().parent.parent
    frontend_dir = base_dir / "frontend"

    app = FastAPI(title="App Viết Kịch Bản & Lọc Trùng", version="2.0.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def disable_static_cache(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        return response

    sys_logger = get_logger(base_dir)
    adas_engine = ADASScriptEngine(base_dir, video_pipeline=None)
    adas_engine.skip_thumbnail_generation = True
    story_service = StoryDiversityService(adas_engine)
    adas_engine.story_service = story_service
    cluster_service = ClusterClassifierService(base_dir, adas_engine, story_service)
    title_engine = TitleResearchService(base_dir, adas_engine=adas_engine)

    try:
        adas_engine._last_disk_sync_ts = 0.0
        adas_engine._sync_projects_disk_state()
        sync_scripted_items_in_split_dir(cluster_service.get_classify_output_dir(), adas_engine.projects_dir)
    except Exception:
        pass

    log_info("SERVER", f"Đã khởi tạo APP_VIET_KICH_BAN tại {base_dir}")
    active_websockets: List[WebSocket] = []
    main_loop_ref: Dict[str, Optional[asyncio.AbstractEventLoop]] = {"loop": None}

    @app.on_event("startup")
    async def _capture_loop():
        main_loop_ref["loop"] = asyncio.get_running_loop()

    def _broadcast(state: Dict[str, Any]):
        loop = main_loop_ref.get("loop")
        if loop and loop.is_running():
            for ws in list(active_websockets):
                try:
                    asyncio.run_coroutine_threadsafe(ws.send_json(state), loop)
                except Exception:
                    pass

    adas_engine.subscribe(_broadcast)
    sys_logger.subscribe(_broadcast)

    # ------------------------------ Models ------------------------------
    class SaveIdeaReq(BaseModel):
        raw_text: str
        custom_id: Optional[str] = None
        require_approval: Optional[bool] = None

    class RunBatchReq(BaseModel):
        ma_ids: Optional[List[str]] = None
        ai_provider: str = "chatgpt_web"
        preferred_acc_id: Optional[str] = None
        target_part_min: int = 13334
        force_rewrite_script: bool = False
        max_retries: int = 3
        only_outline: bool = False
        require_approval: Optional[bool] = None

    class RunSingleReq(BaseModel):
        ma_id: str
        ai_provider: str = "chatgpt_web"
        preferred_acc_id: Optional[str] = None
        target_part_min: int = 13334
        force_rewrite_script: bool = False
        only_outline: bool = False
        require_approval: Optional[bool] = None

    class ApproveOutlineReq(BaseModel):
        ma_id: Optional[str] = None
        ma_ids: Optional[List[str]] = None
        approved: bool = True
        note: str = ""

    class GenerateStoriesReq(BaseModel):
        count: int = 10
        write_after: bool = False
        preferred_acc_id: Optional[str] = None
        ai_provider: str = "chatgpt_web"

    class MeasureStoriesReq(BaseModel):
        ma_ids: List[str]
        label: str = ""

    class ClusterRunReq(BaseModel):
        low_threshold: float = 20.0
        cluster_threshold: float = 30.0
        recheck_from: float = 25.0
        mode: Optional[str] = None
        reclassify_only: bool = False
        force_rescore_all: bool = False
        max_scripts: int = 0
        top_k: Optional[int] = None
        core_lock_pct: Optional[float] = None
        provider_mode: Optional[str] = None
        max_cluster_size: Optional[int] = None

    class NineRouterConfigReq(BaseModel):
        base_url: str = "http://localhost:20128/v1"
        api_key: Optional[str] = None
        model: Optional[str] = None
        workers: Optional[int] = None
        timeout_sec: Optional[int] = None
        provider_mode: Optional[str] = None
        prefilter_mode: Optional[str] = None
        top_k: Optional[int] = None
        batch_size: Optional[int] = None
        core_lock_pct: Optional[float] = None
        max_cluster_size: Optional[int] = None
        auto_rotate: Optional[bool] = None
        auto_fallback_web: Optional[bool] = None

    class ImportDirReq(BaseModel):
        source_dir: Optional[str] = None

    class SetDirsReq(BaseModel):
        projects_dir: Optional[str] = None
        classify_output_dir: Optional[str] = None
        browse_target: Optional[str] = None

    class OpenDirReq(BaseModel):
        path: Optional[str] = None
        kind: Optional[str] = None
        ma_id: Optional[str] = None

    class OpenAccReq(BaseModel):
        acc_id: str = "acc_1"

    class ToggleVisReq(BaseModel):
        visible: bool = True

    class ProjectWorkflowConfigReq(BaseModel):
        use_project_only_workflow: Optional[bool] = None
        skip_step2_in_project_mode: Optional[bool] = None
        skip_step5_in_project_mode: Optional[bool] = None
        auto_extract_d1_d10_web: Optional[bool] = None
        require_manual_outline_approval: Optional[bool] = None
        max_items_per_cg_project: Optional[int] = None
        tabs_per_account: Optional[int] = None
        anti_dup_project_directive: Optional[str] = None

    class TitleEngineConfigReq(BaseModel):
        default_count: Optional[int] = None
        raw_generate_count: Optional[int] = None
        auto_fill_until_target: Optional[bool] = None
        select_all_qualified: Optional[bool] = None
        max_fill_rounds: Optional[int] = None
        dup_max: Optional[float] = None
        score_min: Optional[int] = None
        repair_max: Optional[int] = None
        auto_research_before_generate: Optional[bool] = None
        auto_repair_after_check: Optional[bool] = None
        use_ytdlp_search: Optional[bool] = None
        use_chatgpt_web: Optional[bool] = None
        chatgpt_acc_id: Optional[str] = None
        title_project_url: Optional[str] = None
        title_project_name: Optional[str] = None
        auto_rotate_account: Optional[bool] = None
        auto_upload_archive_on_new_project: Optional[bool] = None
        keywords: Optional[List[str]] = None
        seed_categories: Optional[List[str]] = None
        rotate_research_keywords: Optional[bool] = None
        research_batch_size: Optional[int] = None
        use_story_cards: Optional[bool] = None
        competitor_channels: Optional[List[str]] = None
        vidiq_raw_import: Optional[str] = None

    class TitleEnsureProjectReq(BaseModel):
        acc_id: Optional[str] = None
        project_name: Optional[str] = None
        force_new: bool = False
        sync_archive: Optional[bool] = None
        force_sync_archive: bool = False
        auto_rotate: Optional[bool] = None

    class TitleResearchRunReq(BaseModel):
        keywords: Optional[List[str]] = None
        seed_categories: Optional[List[str]] = None
        rotate_keywords: Optional[bool] = None
        research_batch_size: Optional[int] = None
        competitor_channels: Optional[List[str]] = None
        vidiq_raw_import: Optional[str] = None
        use_ytdlp: Optional[bool] = None
        use_chatgpt_web: Optional[bool] = None
        acc_id: Optional[str] = None

    class TitleGenerate50Req(BaseModel):
        count: Optional[int] = None
        raw_count: Optional[int] = None
        auto_fill: Optional[bool] = None
        select_all_qualified: Optional[bool] = None
        keywords: Optional[List[str]] = None
        seed_categories: Optional[List[str]] = None
        rotate_keywords: Optional[bool] = None
        use_story_cards: Optional[bool] = None
        competitor_channels: Optional[List[str]] = None
        vidiq_raw_import: Optional[str] = None
        run_research: Optional[bool] = None
        dup_max: Optional[float] = None
        score_min: Optional[int] = None
        repair_max: Optional[int] = None
        resume_batch_id: Optional[str] = None
        use_chatgpt_web: Optional[bool] = None
        acc_id: Optional[str] = None

    class TitleShuffleSeedsReq(BaseModel):
        seed_categories: Optional[List[str]] = None
        count: int = 56
        custom_keywords: Optional[List[str]] = None
        save: bool = False

    class TitleImportReq(BaseModel):
        raw_text: str
        source_label: str = "IMPORT_USER"

    class TitleCheckDupReq(BaseModel):
        raw_text: str
        dup_max: float = 40.0

    class TitlePushOutlinesReq(BaseModel):
        story_ids: List[str]
        run_outlines_now: bool = False
        ai_provider: str = "chatgpt_web"
        preferred_acc_id: Optional[str] = None

    class ManualProjectReq(BaseModel):
        acc_id: str = "acc_1"
        project_url: str
        name: Optional[str] = ""
        tab_slot: Optional[int] = None

    class ArchiveProjectReq(BaseModel):
        cg_project_id: str
        archived: bool = True

    # ------------------------------ Routes ------------------------------
    @app.get("/")
    def index():
        idx = frontend_dir / "index.html"
        if not idx.exists():
            raise HTTPException(status_code=404, detail="Chưa có giao diện frontend/index.html")
        return FileResponse(idx)

    @app.get("/api/health")
    def api_health():
        return {
            "ok": True,
            "app": "APP_VIET_KICH_BAN",
            "projects_dir": str(adas_engine.projects_dir),
            "classify_output_dir": str(cluster_service.get_classify_output_dir()),
        }

    # --- Chrome AI Accounts ---
    @app.get("/api/accounts/status")
    def api_accounts_status(force_refresh: bool = False):
        try:
            cg_st = check_all_web_accounts_status(force_refresh=force_refresh, auto_close_logged_out=True)
        except TypeError:
            cg_st = check_all_web_accounts_status(force_refresh=force_refresh)
        return {
            "chatgpt": cg_st,
            "gemini": check_all_gemini_accounts_status(),
        }

    @app.post("/api/chatgpt/open-login")
    def api_chatgpt_open_login(req: OpenAccReq):
        try:
            return ensure_chrome_debug_browser_open(
                acc_id=req.acc_id, run_hidden=False, force_bring_to_front=True, manual_login=True
            )
        except TypeError:
            return ensure_chrome_debug_browser_open(acc_id=req.acc_id, run_hidden=False, force_bring_to_front=True)

    @app.post("/api/gemini/open-login")
    def api_gemini_open_login(req: OpenAccReq):
        return open_gemini_tab_on_account(acc_id=req.acc_id)

    @app.post("/api/chrome/toggle-visibility")
    def api_chrome_toggle_vis(req: ToggleVisReq):
        return set_chrome_window_visibility(visible=req.visible)

    @app.post("/api/chrome/sweep-tabs")
    def api_chrome_sweep_tabs():
        res = sweep_completed_and_idle_tabs_across_all_accounts()
        try:
            from .gemini_web_client import sweep_all_gemini_idle_tabs
            gem_res = sweep_all_gemini_idle_tabs()
        except Exception:
            gem_res = {"ok": True, "closed_tabs": 0}
        if isinstance(res, dict):
            res["cleaned_gemini"] = gem_res
        return res

    # --- Trạm Viết Kịch Bản & SEO ---
    @app.get("/api/adas/ideas")
    def api_adas_ideas():
        ideas = adas_engine.load_saved_ideas()
        try:
            adas_engine.cg_project_manager.sync_slot_statuses(ideas)
        except Exception:
            pass
        enriched: List[Dict[str, Any]] = []
        for it in ideas:
            row = dict(it)
            mid = str(row.get("ma_id") or "").strip()
            if mid and not row.get("project_dir"):
                row["project_dir"] = str((adas_engine.projects_dir / mid).resolve())
            enriched.append(row)
        return {"ideas": enriched, "total": len(enriched)}

    @app.post("/api/adas/save-idea")
    def api_adas_save_idea(req: SaveIdeaReq):
        if not req.raw_text or not req.raw_text.strip():
            raise HTTPException(status_code=400, detail="Vui lòng dán tiêu đề hoặc tóm tắt trước khi lưu.")
        try:
            saved = adas_engine.add_or_update_ideas_bulk_from_raw(
                req.raw_text,
                custom_id=req.custom_id,
                require_approval=req.require_approval,
            )
        except StoryCardError as e:
            raise HTTPException(status_code=400, detail=str(e))
        first = saved[0]
        return {
            "saved_count": len(saved),
            "ideas": saved,
            "step2_prompt": build_step2_prompt_from_idea(first, adas_engine.get_step2_template()),
        }

    @app.post("/api/adas/approve-outline")
    def api_adas_approve_outline(req: ApproveOutlineReq):
        ids: List[str] = []
        if req.ma_ids:
            ids.extend(req.ma_ids)
        if req.ma_id:
            ids.append(req.ma_id)
        ids = [str(x).strip() for x in ids if str(x).strip()]
        if not ids:
            raise HTTPException(status_code=400, detail="Chưa chọn mã nào để duyệt.")
        updated = adas_engine.set_outline_approval(ids, approved=bool(req.approved), note=req.note or "")
        cls_dir = cluster_service.get_classify_output_dir()
        for it in updated:
            mid = str(it.get("ma_id") or "").strip()
            if not mid:
                continue
            try:
                new_folder = move_outline_to_scripted_folder(
                    cls_dir,
                    mid,
                    adas_engine.projects_dir / mid,
                    approved=bool(req.approved),
                    explicit_folder=it.get("outline_folder_path"),
                )
                if new_folder:
                    adas_engine._update_idea_record(mid, outline_folder_path=new_folder)
                    it["outline_folder_path"] = new_folder
            except Exception:
                pass
        try:
            title_engine.sync_existing_projects_and_kho()
        except Exception:
            pass
        return {"ok": True, "approved": bool(req.approved), "updated_count": len(updated), "ideas": updated}

    @app.delete("/api/adas/ideas/{ma_id}")
    def api_adas_delete_idea(ma_id: str):
        ideas = adas_engine.delete_idea(ma_id)
        try:
            adas_engine.cg_project_manager.sync_slot_statuses(ideas)
        except Exception:
            pass
        return {"success": True, "ideas": ideas}

    @app.post("/api/adas/clear-all")
    def api_adas_clear_all():
        ideas = adas_engine.delete_all_ideas()
        try:
            adas_engine.cg_project_manager.sync_slot_statuses(ideas)
        except Exception:
            pass
        return {"success": True, "ideas": ideas}

    @app.post("/api/adas/run-project")
    def api_adas_run_project(req: RunSingleReq):
        if not req.only_outline:
            unapp = adas_engine.get_unapproved_ids(
                [req.ma_id],
                force_require_approval=bool(req.require_approval),
            )
            if unapp:
                raise HTTPException(
                    status_code=400,
                    detail=f"Mã {req.ma_id} chưa được kiểm tra & Duyệt Dàn ý! Hãy bấm '📝 Chỉ Viết Dàn Ý' rồi xem & tích '✅ Đã kiểm tra Dàn ý' trước khi tạo Kịch bản.",
                )
        return adas_engine.start_run_ideas_async(
            ma_ids=[req.ma_id],
            auto_produce_video=False,
            preferred_acc_id=req.preferred_acc_id,
            target_part_min=req.target_part_min,
            force_rewrite_script=req.force_rewrite_script,
            ai_provider=req.ai_provider,
            only_outline=req.only_outline,
        )

    @app.post("/api/adas/run-batch")
    def api_adas_run_batch(req: RunBatchReq):
        if not req.only_outline and req.ma_ids:
            unapp = adas_engine.get_unapproved_ids(
                req.ma_ids,
                force_require_approval=bool(req.require_approval),
            )
            if unapp:
                raise HTTPException(
                    status_code=400,
                    detail=f"Các mã sau chưa được kiểm tra & Duyệt Dàn ý để viết Kịch bản: {', '.join(unapp)}. Hãy chạy Dàn ý & tích Duyệt trước!",
                )
        return adas_engine.start_run_ideas_async(
            ma_ids=req.ma_ids,
            auto_produce_video=False,
            preferred_acc_id=req.preferred_acc_id,
            target_part_min=req.target_part_min,
            force_rewrite_script=req.force_rewrite_script,
            max_retries=req.max_retries,
            ai_provider=req.ai_provider,
            only_outline=req.only_outline,
        )

    @app.post("/api/adas/run-outlines")
    def api_adas_run_outlines(req: RunBatchReq):
        """Bước 1: Chỉ chạy Step 2 -> Step 3 viết Dàn Ý cho các mã chưa có Dàn Ý & chưa có kịch bản."""
        try:
            adas_engine._last_disk_sync_ts = 0.0
            adas_engine._sync_projects_disk_state()
        except Exception:
            pass
        ideas = adas_engine.load_saved_ideas()
        target_ids = req.ma_ids
        if not target_ids:
            target_ids = [
                it["ma_id"]
                for it in ideas
                if it.get("ma_id") and not it.get("has_script") and not it.get("has_outline")
            ]
        if not target_ids:
            raise HTTPException(status_code=400, detail="Không còn dự án nào chưa có Dàn Ý.")
        res = adas_engine.start_run_ideas_async(
            ma_ids=target_ids,
            auto_produce_video=False,
            preferred_acc_id=req.preferred_acc_id,
            target_part_min=req.target_part_min,
            force_rewrite_script=req.force_rewrite_script,
            max_retries=req.max_retries,
            ai_provider=req.ai_provider,
            only_outline=True,
        )
        if res.get("ok") is False:
            raise HTTPException(status_code=400, detail=res.get("message", "Không thể khởi chạy viết Dàn Ý."))
        return res

    @app.post("/api/adas/run-clean-outlines")
    def api_adas_run_clean_outlines(req: RunBatchReq):
        """Bước 3: Chỉ viết Kịch bản + SEO cho các mã Dàn Ý ĐẠT và ĐÃ ĐƯỢC USER KIỂM TRA DUYỆT (nếu bật khóa duyệt)."""
        try:
            adas_engine._last_disk_sync_ts = 0.0
            adas_engine._sync_projects_disk_state()
        except Exception:
            pass
        ideas = adas_engine.load_saved_ideas()
        cfg_req = bool(adas_engine.cg_project_manager.get_workflow_config().get("require_manual_outline_approval", False))
        candidates = req.ma_ids or [
            it["ma_id"]
            for it in ideas
            if it.get("ma_id")
            and not (it.get("has_script") and it.get("has_seo"))
            and it.get("outline_pass") is not False
        ]
        if not candidates:
            raise HTTPException(status_code=400, detail="Không có mã Dàn Ý ĐẠT nào đang chờ viết kịch bản.")

        unapp = set(adas_engine.get_unapproved_ids(candidates, ideas=ideas, force_require_approval=bool(req.require_approval or cfg_req)))
        target_ids = [mid for mid in candidates if mid not in unapp]
        if not target_ids:
            raise HTTPException(
                status_code=400,
                detail=f"Các mã Dàn ý ({', '.join(sorted(unapp))}) đang CHỜ BẠN KIỂM TRA! Hãy xem Dàn ý và tích '✅ Đã kiểm tra Dàn ý' trước khi viết Kịch bản.",
            )
        res = adas_engine.start_run_ideas_async(
            ma_ids=target_ids,
            auto_produce_video=False,
            preferred_acc_id=req.preferred_acc_id,
            target_part_min=req.target_part_min,
            force_rewrite_script=req.force_rewrite_script,
            max_retries=req.max_retries,
            ai_provider=req.ai_provider,
            only_outline=False,
        )
        if res.get("ok") is False:
            raise HTTPException(status_code=400, detail=res.get("message", "Không thể khởi chạy viết kịch bản."))
        return res

    @app.post("/api/adas/stop")
    def api_adas_stop():
        adas_engine.stop()
        return {"success": True}

    @app.get("/api/adas/status")
    def api_adas_status():
        return adas_engine.get_state()

    @app.get("/api/adas/project-detail/{ma_id}")
    def api_adas_project_detail(ma_id: str):
        proj_dir = adas_engine.projects_dir / ma_id
        if not proj_dir.exists():
            raise HTTPException(status_code=404, detail=f"Không tìm thấy dự án {ma_id}")

        def _rd(name: str) -> str:
            p = proj_dir / name
            return p.read_text(encoding="utf-8", errors="ignore") if p.exists() else ""

        return {
            "ma_id": ma_id,
            "script_clean": _rd("script_clean.txt"),
            "seo_pack": _rd("00_TIEU_DE_VA_SEO_YOUTUBE.txt") or _rd("seo_publish_pack.txt"),
            "step2_output": _rd("step2_title_thumbnail.txt"),
            "step3_output": _rd("step3_architecture.txt"),
            "step5_output": _rd("step5_audit_report.txt"),
            "fingerprint": _rd("dau_van_tay_noi_dung.json"),
            "handoff_22": _rd("title_handoff_22_fields.txt"),
        }

    # --- API Tìm Kiếm & Tạo 50 Tiêu Đề + Kho Lưu + Check Trùng 4 Tầng (NHẬT_DRAMA v1.0) ---
    @app.get("/api/title-engine/config")
    def api_title_engine_get_config():
        return {"ok": True, "config": title_engine.get_config()}

    @app.get("/api/title-engine/seeds")
    def api_title_engine_get_seeds():
        return {"ok": True, **title_engine.get_seed_catalog()}

    @app.post("/api/title-engine/seeds/shuffle")
    def api_title_engine_shuffle_seeds(req: TitleShuffleSeedsReq):
        return title_engine.shuffle_keywords(
            seed_categories=req.seed_categories,
            count=req.count,
            custom_keywords=req.custom_keywords,
            save=req.save,
        )

    @app.get("/api/title-engine/seeds/preview-cards")
    def api_title_engine_preview_cards(count: int = 10, categories: Optional[str] = None):
        cat_list = [c.strip() for c in str(categories or "").split(",") if c.strip()] or None
        return title_engine.preview_story_cards(count=count, seed_categories=cat_list)

    @app.post("/api/title-engine/config")
    def api_title_engine_save_config(req: TitleEngineConfigReq):
        updates = {k: v for k, v in req.model_dump().items() if v is not None}
        return {"ok": True, "config": title_engine.save_config(updates)}

    @app.post("/api/title-engine/ensure-project")
    def api_title_engine_ensure_project(req: TitleEnsureProjectReq):
        try:
            return title_engine.ensure_title_project(
                acc_id=req.acc_id,
                project_name=req.project_name,
                force_new=req.force_new,
                sync_archive=req.sync_archive,
                force_sync_archive=req.force_sync_archive,
                auto_rotate=req.auto_rotate,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/title-engine/sync-project-archive")
    def api_title_engine_sync_project_archive(req: Optional[TitleEnsureProjectReq] = None):
        try:
            return title_engine.sync_archive_to_title_project(
                acc_id=req.acc_id if req else None,
                project_name=req.project_name if req else None,
                force_new_project=bool(req.force_new) if req else False,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/title-engine/status")
    def api_title_engine_status():
        return {"ok": True, **title_engine.get_state()}

    @app.post("/api/title-engine/stop")
    def api_title_engine_stop():
        title_engine.stop()
        return {"ok": True}

    @app.post("/api/title-engine/research")
    def api_title_engine_research(req: TitleResearchRunReq):
        try:
            kwargs = {k: v for k, v in req.model_dump().items() if v is not None}
            return title_engine.start_background_task("RESEARCH_ONLY", kwargs)
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/title-engine/generate")
    def api_title_engine_generate(req: TitleGenerate50Req):
        try:
            kwargs = {k: v for k, v in req.model_dump().items() if v is not None}
            return title_engine.start_background_task("GENERATE_50", kwargs)
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/title-engine/check-dup")
    def api_title_engine_check_dup(req: TitleCheckDupReq):
        try:
            return title_engine.check_external_titles_sync(req.raw_text, dup_max=req.dup_max)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/title-engine/archive")
    def api_title_engine_archive(
        status: Optional[str] = None,
        batch_id: Optional[str] = None,
        pillar: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = 300,
    ):
        items = title_engine.list_archive(status=status, batch_id=batch_id, pillar=pillar, search=search, limit=limit)
        return {"ok": True, "items": items, "stats": title_engine.get_archive_stats()}

    @app.post("/api/title-engine/sync-kho")
    def api_title_engine_sync_kho():
        res = title_engine.sync_existing_projects_and_kho()
        return {"ok": True, **res}

    @app.post("/api/title-engine/import-archive")
    def api_title_engine_import(req: TitleImportReq):
        try:
            res = title_engine.import_legacy_titles_text(req.raw_text, source_label=req.source_label)
            return {"ok": True, **res}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.delete("/api/title-engine/archive/{story_id}")
    def api_title_engine_retire(story_id: str):
        try:
            item = title_engine.delete_archive_item(story_id)
            return {"ok": True, "item": item}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/title-engine/batches")
    def api_title_engine_batches():
        return {"ok": True, "batches": title_engine.list_batches(), "batches_dir": str(title_engine.batches_dir)}

    @app.get("/api/title-engine/batch/{batch_id}/file/{filename}")
    def api_title_engine_batch_file(batch_id: str, filename: str):
        safe_b = Path(batch_id).name
        safe_f = Path(filename).name
        target = title_engine.batches_dir / safe_b / safe_f
        if safe_f == "12_STEP2_HANDOFF_PACK.csv":
            h_dir = title_engine.batches_dir / safe_b / "12_STEP2_HANDOFF"
            csvs = sorted(h_dir.glob("*.csv")) if h_dir.exists() else []
            if csvs:
                target = csvs[0]
        if not target.exists():
            target2 = title_engine.batches_dir / safe_b / "12_STEP2_HANDOFF" / safe_f
            if target2.exists():
                target = target2
            else:
                raise HTTPException(status_code=404, detail=f"Không tìm thấy file {safe_f} trong {safe_b}")
        return {"ok": True, "filename": safe_f, "content": target.read_text(encoding="utf-8", errors="ignore")}

    @app.post("/api/title-engine/push-to-outlines")
    def api_title_engine_push(req: TitlePushOutlinesReq):
        try:
            return title_engine.push_titles_to_outlines(
                req.story_ids,
                run_outlines_now=req.run_outlines_now,
                ai_provider=req.ai_provider,
                preferred_acc_id=req.preferred_acc_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    # --- Thẻ truyện V2 & Đo Cổng 1 ---
    @app.post("/api/stories/generate")
    def api_stories_generate(req: GenerateStoriesReq):
        res = story_service.generate_async(
            req.count,
            write_after=req.write_after,
            run_opts={
                "preferred_acc_id": req.preferred_acc_id,
                "auto_produce_video": False,
                "ai_provider": req.ai_provider or "chatgpt_web",
            },
        )
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res["message"])
        return res

    @app.post("/api/stories/measure-synopses")
    def api_stories_measure_synopses(req: MeasureStoriesReq):
        res = story_service.measure_synopses_async(req.ma_ids, req.label)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res["message"])
        return res

    @app.post("/api/stories/measure")
    def api_stories_measure(req: MeasureStoriesReq):
        res = story_service.measure_async(req.ma_ids, req.label)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res["message"])
        return res

    @app.get("/api/stories/status")
    def api_stories_status():
        return {"state": story_service.get_state(), "history": story_service.history.stats()}

    @app.post("/api/stories/stop")
    def api_stories_stop():
        story_service.stop()
        return {"success": True}

    @app.post("/api/stories/export")
    def api_stories_export():
        out_path = story_service.history.db_path.parent / f"lich_su_truyen_{time.strftime('%Y%m%d_%H%M%S')}.csv"
        rows = story_service.history.export_csv(out_path)
        return {"success": True, "path": str(out_path), "rows": rows}

    # --- API Quản lý ChatGPT Project (Project-Only 10 slot/Project, 3 Tab = 3 Project) ---
    @app.get("/api/projects/config")
    def api_projects_get_config():
        return {"ok": True, "config": adas_engine.get_project_workflow_config()}

    @app.post("/api/projects/config")
    def api_projects_save_config(req: ProjectWorkflowConfigReq):
        updates = {k: v for k, v in req.model_dump().items() if v is not None}
        saved = adas_engine.save_project_workflow_config(updates)
        return {"ok": True, "config": saved}

    @app.get("/api/projects/list")
    def api_projects_list():
        return {"ok": True, **adas_engine.get_cg_projects_summary()}

    @app.post("/api/projects/add-manual")
    def api_projects_add_manual(req: ManualProjectReq):
        try:
            proj = adas_engine.register_manual_cg_project(
                acc_id=req.acc_id,
                project_url=req.project_url,
                name=req.name or "",
                tab_slot=req.tab_slot,
            )
            return {"ok": True, "project": proj, "summary": adas_engine.get_cg_projects_summary()}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/projects/archive")
    def api_projects_archive(req: ArchiveProjectReq):
        res = adas_engine.cg_project_manager.set_project_archived(req.cg_project_id, archived=req.archived)
        if res is None:
            raise HTTPException(status_code=404, detail="Không tìm thấy Project trong registry.")
        return {"ok": True, "project": res, "summary": adas_engine.get_cg_projects_summary()}

    # --- API 9router (Model Antigravity chỉ phục vụ Check Trùng) ---
    @app.get("/api/nine-router/config")
    def api_nine_router_get_config():
        return {"ok": True, "config": nr.load_nine_router_config(base_dir)}

    @app.post("/api/nine-router/config")
    def api_nine_router_save_config(req: NineRouterConfigReq):
        saved = nr.save_nine_router_config(base_dir, req.model_dump())
        return {"ok": True, "config": saved}

    @app.post("/api/nine-router/models")
    def api_nine_router_models(req: NineRouterConfigReq):
        try:
            models = nr.list_models(req.base_url, api_key=req.api_key or "")
            return {
                "ok": True,
                "base_url": nr.normalize_base_url(req.base_url),
                "models": models,
            }
        except nr.NineRouterError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/nine-router/status")
    def api_nine_router_status():
        return nr.get_rotator_status(base_dir)

    @app.post("/api/nine-router/test")
    def api_nine_router_test(req: NineRouterConfigReq):
        try:
            return nr.test_connection(
                req.base_url,
                api_key=req.api_key or "",
                model=req.model or "",
                timeout_sec=float(req.timeout_sec or 35),
            )
        except nr.NineRouterError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    # --- Check Trùng Toàn Bộ Kho & Phân Loại Cụm / Hạt Giống ---
    @app.get("/api/cluster/summary")
    def api_cluster_summary():
        try:
            sync_scripted_items_in_split_dir(cluster_service.get_classify_output_dir(), adas_engine.projects_dir)
        except Exception:
            pass
        return cluster_service.get_inventory_summary()

    @app.post("/api/cluster/import-external")
    def api_cluster_import_external(req: ImportDirReq):
        src = (req.source_dir or "").strip()
        if not src:
            src = _pick_folder_dialog("Chọn thư mục chứa kịch bản cũ / máy khác để nhập vào kho", str(base_dir.parent))
        if not src:
            return {"cancelled": True, "imported_count": 0}
        try:
            res = import_external_folder_to_kho(src, adas_engine.projects_dir)
            try:
                adas_engine.restore_scripts_from_disk()
            except Exception as exc:
                log_warn("CLUSTER", f"Khôi phục danh sách ý tưởng sau import: {exc}")
            return {"cancelled": False, **res}
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    @app.post("/api/cluster/run")
    def api_cluster_run(req: ClusterRunReq):
        res = cluster_service.start_check_and_classify_async(
            low_threshold=req.low_threshold,
            cluster_threshold=req.cluster_threshold,
            recheck_from=req.recheck_from,
            mode=req.mode,
            reclassify_only=req.reclassify_only,
            force_rescore_all=req.force_rescore_all,
            top_k=req.top_k,
            core_lock_pct=req.core_lock_pct,
            provider_mode=req.provider_mode,
            max_cluster_size=req.max_cluster_size,
        )
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res["message"])
        return res

    @app.post("/api/cluster/check-outlines")
    def api_cluster_check_outlines(req: ClusterRunReq):
        eff_max = max(0, min(5000, int(req.max_scripts or 0)))
        res = cluster_service.start_check_outlines_async(
            low_threshold=req.low_threshold,
            cluster_threshold=min(float(req.cluster_threshold or 30.0), 30.0),
            recheck_from=req.recheck_from,
            mode=req.mode,
            reclassify_only=req.reclassify_only,
            force_rescore_all=req.force_rescore_all,
            max_scripts=eff_max,
            top_k=req.top_k,
            core_lock_pct=req.core_lock_pct,
            provider_mode=req.provider_mode,
            max_cluster_size=req.max_cluster_size,
        )
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res["message"])
        return res

    @app.get("/api/cluster/outline-report")
    def api_cluster_outline_report():
        return {
            "outline_report": cluster_service.get_latest_outline_report(),
            "outline_vs_script": cluster_service.build_outline_vs_script_comparison(),
        }

    @app.get("/api/cluster/status")
    def api_cluster_status():
        return cluster_service.get_state()

    @app.post("/api/cluster/stop")
    def api_cluster_stop():
        cluster_service.stop()
        return {"success": True}

    @app.post("/api/cluster/set-dirs")
    def api_cluster_set_dirs(req: SetDirsReq):
        if req.browse_target == "projects":
            chosen = _pick_folder_dialog("Chọn thư mục Kho Kịch Bản Gốc", str(adas_engine.projects_dir))
            if not chosen:
                return {"cancelled": True}
            adas_engine.set_storage_paths(projects_dir=chosen)
        elif req.browse_target == "classify":
            chosen = _pick_folder_dialog("Chọn thư mục Xuất Phân Loại", str(cluster_service.get_classify_output_dir()))
            if not chosen:
                return {"cancelled": True}
            cluster_service.set_classify_output_dir(chosen)
        else:
            if req.projects_dir:
                adas_engine.set_storage_paths(projects_dir=req.projects_dir)
            if req.classify_output_dir:
                cluster_service.set_classify_output_dir(req.classify_output_dir)
        return {
            "cancelled": False,
            "projects_dir": str(adas_engine.projects_dir),
            "classify_output_dir": str(cluster_service.get_classify_output_dir()),
        }

    @app.post("/api/cluster/open-dir")
    def api_cluster_open_dir(req: OpenDirReq):
        raw_path = str(req.path or "").strip()
        if raw_path in ("", "—", "-", "undefined", "null", "None"):
            raw_path = ""
        kind = str(req.kind or "").strip().lower()
        mid = str(req.ma_id or "").strip()

        cls_dir = cluster_service.get_classify_output_dir().resolve()
        split_dir = (cls_dir / OUTLINE_SPLIT_DIRNAME).resolve()
        sent_dir = (split_dir / OUTLINE_SENT_DIRNAME).resolve()
        proj_root = adas_engine.projects_dir.resolve()
        batches_root = title_engine.batches_dir.resolve()

        def _default_by_kind() -> Path:
            if kind in ("projects", "kho"):
                return proj_root
            if kind == "project" and mid:
                return (proj_root / Path(mid).name).resolve()
            if kind == "classify":
                return cls_dir
            if kind == "outline_split":
                return split_dir
            if kind == "outline_sent":
                return sent_dir
            if kind == "batches":
                return batches_root
            if kind == "batch" and mid:
                return (batches_root / Path(mid).name).resolve()
            return cls_dir

        if raw_path:
            target = Path(raw_path).resolve()
            # Nếu thư mục Dàn ý cũ đã chuyển sang 03_DA_DUA_DI_TAO_KICH_BAN, tự điều hướng sang thư mục mới
            if not target.exists():
                cand_mid = mid or target.name
                sent_cand = (sent_dir / cand_mid).resolve()
                proj_cand = (proj_root / cand_mid).resolve()
                if sent_cand.exists():
                    target = sent_cand
                elif proj_cand.exists():
                    target = proj_cand
        else:
            target = _default_by_kind()

        if target.exists() and target.is_file():
            target = target.parent

        allowed_roots = (base_dir.resolve(), proj_root, cls_dir, batches_root)
        is_known_root = any(target == r or r in target.parents for r in allowed_roots)
        if not target.exists():
            if is_known_root or kind in ("projects", "kho", "classify", "outline_split", "outline_sent", "batches"):
                target.mkdir(parents=True, exist_ok=True)
            else:
                raise HTTPException(status_code=404, detail=f"Thư mục không tồn tại: {target}")

        try:
            _open_folder_on_desktop(target)
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))
        return {"success": True, "path": str(target)}

    # --- Logs & WebSocket ---
    @app.get("/api/system/logs")
    def api_system_logs(limit: int = 120):
        return {"logs": sys_logger.get_logs(limit=limit)}

    @app.post("/api/system/clear-logs")
    def api_system_clear_logs():
        sys_logger.clear_logs()
        return {"success": True}

    @app.websocket("/ws/status")
    async def ws_status(ws: WebSocket):
        await ws.accept()
        active_websockets.append(ws)
        try:
            await ws.send_json({"type": "hello", "status": adas_engine.get_state()})
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            if ws in active_websockets:
                active_websockets.remove(ws)

    if frontend_dir.exists():
        app.mount("/", StaticFiles(directory=str(frontend_dir), html=True), name="frontend")

    return app
