# -*- coding: utf-8 -*-
"""
FastAPI Backend Server — APP_VIET_KICH_BAN_MEXICO (PADRE MX V5.2, Port 8900).
Không có cổng License nội bộ; giữ tách biệt 3 Tab:
1. Trạm Viết Kịch Bản, SEO & THUMBNAIL-NENXANH.png (9:16)
2. Check Trùng 9router (<=30%) & Chia Folder + Import TES / D:\\20-9
3. Nghiên Cứu es-MX & Kho Tiêu Đề 80 Trục V5.2 (50-100 tiêu đề/batch)
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import chatgpt_web_client as cgweb
from . import gemini_web_client as gemweb
from . import nine_router_client as nr
from . import padre_v52_diversity as v52
from .adas_script_engine import ADASScriptEngine, build_step2_prompt_from_idea
from .cluster_classifier import (
    ClusterClassifierService,
    import_external_folder_to_kho,
    move_outline_to_scripted_folder,
    sync_scripted_items_in_split_dir,
)
from .logger_service import clear_logs, get_recent_logs, log_info, log_warn
from .story_diversity import StoryCardError, StoryDiversityService
from .title_research_engine import TitleResearchService


def _open_folder_on_desktop(target: Path) -> None:
    resolved = target.resolve()
    if os.name == "nt":
        try:
            os.startfile(str(resolved))  # type: ignore[attr-defined]
        except Exception:
            subprocess.Popen(["explorer", str(resolved)], creationflags=0x08000000)


def _pick_folder_dialog(title: str, initial_dir: Optional[str] = None) -> str:
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        chosen = filedialog.askdirectory(title=title, initialdir=initial_dir or str(Path.cwd()))
        root.destroy()
        return str(chosen or "")
    except Exception:
        return ""


class OpenAccountReq(BaseModel):
    acc_id: Optional[str] = None


class ChromeVisReq(BaseModel):
    visible: bool = True


class SaveIdeaReq(BaseModel):
    raw_text: str
    custom_id: Optional[str] = None
    require_approval: Optional[bool] = None


class ApproveOutlineReq(BaseModel):
    ma_id: Optional[str] = None
    ma_ids: Optional[List[str]] = None
    approved: bool = True
    note: Optional[str] = ""


class RunSingleReq(BaseModel):
    ma_id: str
    preferred_acc_id: Optional[str] = None
    ai_provider: str = "chatgpt_web"
    only_outline: bool = False
    require_approval: Optional[bool] = None
    force_rewrite_script: bool = False
    run_qa_step5: Optional[bool] = None
    generate_green_only: Optional[bool] = None


class RunBatchReq(BaseModel):
    ma_ids: Optional[List[str]] = None
    preferred_acc_id: Optional[str] = None
    ai_provider: str = "chatgpt_web"
    only_outline: bool = False
    require_approval: Optional[bool] = None
    force_rewrite_script: bool = False
    max_retries: int = 1
    run_qa_step5: Optional[bool] = None
    generate_green_only: Optional[bool] = None


class WorkflowConfigReq(BaseModel):
    memory_mode: Optional[str] = None
    tabs_per_account: Optional[int] = None
    max_projects_per_account: Optional[int] = None
    require_manual_outline_approval: Optional[bool] = None
    run_qa_step5: Optional[bool] = None
    generate_green_only_on_write: Optional[bool] = None
    auto_extract_d1_d10_web: Optional[bool] = None
    project_name_prefix: Optional[str] = None
    project_instruction: Optional[str] = None


class ManualProjectReq(BaseModel):
    acc_id: str
    slot_num: int
    project_url: str
    project_name: Optional[str] = None


class NineRouterConfigReq(BaseModel):
    base_url: Optional[str] = None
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


class NineRouterTestReq(BaseModel):
    prompt: Optional[str] = "Di solo 'OK_9ROUTER_MX' para probar conexion."


class ImportDirReq(BaseModel):
    source_dir: Optional[str] = None


class ClusterRunReq(BaseModel):
    low_threshold: float = 20.0
    cluster_threshold: float = 35.0
    recheck_from: Optional[float] = 25.0
    mode: str = "hybrid"
    reclassify_only: bool = False
    force_rescore_all: bool = False
    max_scripts: Optional[int] = 0
    top_k: Optional[int] = None
    batch_size: Optional[int] = None
    core_lock_pct: Optional[float] = None
    provider_mode: Optional[str] = None
    max_cluster_size: Optional[int] = None


class SetDirsReq(BaseModel):
    projects_dir: Optional[str] = None
    classify_output_dir: Optional[str] = None
    browse_target: Optional[str] = None


class OpenDirReq(BaseModel):
    path: Optional[str] = None
    kind: Optional[str] = None
    ma_id: Optional[str] = None


class TitleEngineConfigReq(BaseModel):
    default_count: Optional[int] = None
    raw_generate_count: Optional[int] = None
    score_min: Optional[int] = None
    dup_max: Optional[float] = None
    repair_max: Optional[int] = None
    chunk_size: Optional[int] = None
    research_batch_size: Optional[int] = None
    auto_research_before_generate: Optional[bool] = None
    auto_repair_after_check: Optional[bool] = None
    auto_fill_until_target: Optional[bool] = None
    select_all_qualified: Optional[bool] = None
    rotate_research_keywords: Optional[bool] = None
    use_story_cards: Optional[bool] = None
    use_v52_diversity: Optional[bool] = None
    use_ytdlp_search: Optional[bool] = None
    use_chatgpt_web: Optional[bool] = None
    chatgpt_acc_id: Optional[str] = None
    title_project_name: Optional[str] = None
    title_project_url: Optional[str] = None
    auto_rotate_account: Optional[bool] = None
    auto_upload_archive_on_new_project: Optional[bool] = None
    seed_categories: Optional[List[str]] = None
    keywords: Optional[List[str]] = None
    competitor_channels: Optional[List[str]] = None
    vidiq_raw_import: Optional[str] = None


class TitleEnsureProjectReq(BaseModel):
    acc_id: Optional[str] = None
    project_name: Optional[str] = None
    force_new: bool = False
    sync_archive: Optional[bool] = None
    force_sync_archive: bool = False
    auto_rotate: Optional[bool] = None


class TitleShuffleSeedsReq(BaseModel):
    seed_categories: Optional[List[str]] = None
    count: int = 40


class TitleResearchRunReq(BaseModel):
    keywords: Optional[List[str]] = None
    seed_categories: Optional[List[str]] = None
    competitor_channels: Optional[List[str]] = None
    vidiq_raw_import: Optional[str] = None
    rotate_keywords: Optional[bool] = None
    use_chatgpt_web: Optional[bool] = None
    acc_id: Optional[str] = None


class TitleGenerate50Req(BaseModel):
    count: Optional[int] = None
    raw_count: Optional[int] = None
    auto_fill: Optional[bool] = None
    select_all_qualified: Optional[bool] = None
    seed_categories: Optional[List[str]] = None
    keywords: Optional[List[str]] = None
    rotate_keywords: Optional[bool] = None
    use_story_cards: Optional[bool] = None
    run_research: Optional[bool] = None
    dup_max: Optional[float] = None
    score_min: Optional[int] = None
    repair_max: Optional[int] = None
    use_chatgpt_web: Optional[bool] = None
    acc_id: Optional[str] = None


class TitleCheckDupReq(BaseModel):
    raw_text: str
    dup_max: float = 50.0


class TitleImportArchiveReq(BaseModel):
    raw_text: str
    source_label: str = "IMPORT_USER"


class TitlePushOutlinesReq(BaseModel):
    story_ids: List[str]
    run_outlines_now: bool = False
    ai_provider: str = "chatgpt_web"
    preferred_acc_id: Optional[str] = None


def create_app(root_dir: Optional[Path] = None) -> FastAPI:
    base_dir = Path(root_dir or Path(__file__).resolve().parent.parent).resolve()
    adas_engine = ADASScriptEngine(base_dir)
    story_service = StoryDiversityService(adas_engine)
    cluster_service = ClusterClassifierService(base_dir, adas_engine, story_service)
    title_engine = TitleResearchService(base_dir, adas_engine=adas_engine)

    app = FastAPI(title="APP_VIET_KICH_BAN_MEXICO — PADRE MX V5.2", version="1.0.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.state.base_dir = base_dir
    app.state.adas_engine = adas_engine
    app.state.story_service = story_service
    app.state.cluster_service = cluster_service
    app.state.title_engine = title_engine

    frontend_dir = base_dir / "frontend"
    if frontend_dir.exists():
        app.mount("/static", StaticFiles(directory=str(frontend_dir)), name="static")

    @app.get("/")
    def serve_index():
        idx = frontend_dir / "index.html"
        if idx.exists():
            return FileResponse(str(idx))
        return {"app": "APP_VIET_KICH_BAN_MEXICO", "status": "ok"}

    @app.get("/api/health")
    def api_health():
        return {
            "status": "ok",
            "app": "APP_VIET_KICH_BAN_MEXICO",
            "channel": "padre_mx",
            "v52_version": "5.2.0",
            "thumb_mode": "green_only",
            "projects_dir": str(adas_engine.projects_dir),
            "classify_output_dir": str(cluster_service.get_classify_output_dir()),
        }

    # --- Chrome Accounts (ChatGPT 9232..9236 + Gemini 9242..9246) ---
    @app.get("/api/accounts/status")
    def api_accounts_status():
        try:
            cg_st = cgweb.check_all_web_accounts_status(force_refresh=False, auto_close_logged_out=True)
        except TypeError:
            cg_st = cgweb.check_all_web_accounts_status(force_refresh=False)
        return {
            "chatgpt": cg_st,
            "gemini": gemweb.check_all_gemini_accounts_status(force_refresh=False),
        }

    @app.post("/api/chatgpt/open-login")
    def api_chatgpt_open_login(req: OpenAccountReq):
        acc_id = req.acc_id or "acc_1"
        try:
            cgweb.ensure_chrome_debug_browser_open(
                open_chatgpt_home=True,
                force_bring_to_front=True,
                acc_id=acc_id,
                fast_if_already_open=False,
                manual_login=True,
            )
        except TypeError:
            cgweb.ensure_chrome_debug_browser_open(
                open_chatgpt_home=True, force_bring_to_front=True, acc_id=acc_id, fast_if_already_open=False
            )
        return cgweb.check_all_web_accounts_status(force_refresh=True)

    @app.post("/api/gemini/open-login")
    def api_gemini_open_login(req: OpenAccountReq):
        acc_id = gemweb.normalize_gemini_acc_id(req.acc_id or "gemini_1")
        gemweb.ensure_chrome_debug_browser_open_gemini(open_gemini_home=True, force_bring_to_front=True, acc_id=acc_id, fast_if_already_open=False)
        return gemweb.check_all_gemini_accounts_status(force_refresh=True)

    @app.post("/api/chrome/toggle-visibility")
    def api_chrome_toggle_visibility(req: ChromeVisReq):
        cgweb.set_all_chrome_visibility(visible=req.visible)
        gemweb.set_all_gemini_chrome_visibility(visible=req.visible)
        return {"ok": True, "visible": req.visible}

    @app.post("/api/chrome/sweep-tabs")
    def api_chrome_sweep_tabs():
        c1 = cgweb.cleanup_stale_tabs()
        c2 = gemweb.cleanup_stale_gemini_tabs()
        return {"ok": True, "cleaned_chatgpt": c1, "cleaned_gemini": c2}

    # --- Trạm Viết KB, SEO & Nền Xanh ---
    @app.get("/api/adas/ideas")
    def api_adas_ideas():
        ideas = adas_engine.load_saved_ideas()
        try:
            adas_engine.cg_project_manager.sync_slot_statuses(ideas)
        except Exception:
            pass
        return {"ideas": ideas, "total": len(ideas)}

    @app.post("/api/adas/save-idea")
    def api_adas_save_idea(req: SaveIdeaReq):
        if not req.raw_text or not req.raw_text.strip():
            raise HTTPException(status_code=400, detail="Vui lòng dán tiêu đề tiếng Tây Ban Nha.")
        try:
            saved = adas_engine.add_or_update_ideas_bulk_from_raw(req.raw_text, custom_id=req.custom_id, require_approval=req.require_approval)
        except StoryCardError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return {"saved_count": len(saved), "ideas": saved, "step2_prompt": build_step2_prompt_from_idea(saved[0], adas_engine.get_step2_template())}

    @app.post("/api/adas/approve-outline")
    def api_adas_approve_outline(req: ApproveOutlineReq):
        ids = [str(x).strip() for x in ((req.ma_ids or []) + ([req.ma_id] if req.ma_id else [])) if str(x).strip()]
        if not ids:
            raise HTTPException(status_code=400, detail="Chưa chọn mã nào để duyệt.")
        updated = adas_engine.set_outline_approval(ids, approved=bool(req.approved), note=req.note or "")
        cls_dir = cluster_service.get_classify_output_dir()
        for it in updated:
            mid = str(it.get("ma_id") or "")
            if mid:
                try:
                    new_f = move_outline_to_scripted_folder(cls_dir, mid, adas_engine.projects_dir / mid, approved=bool(req.approved))
                    if new_f:
                        adas_engine._update_idea_record(mid, outline_folder_path=new_f)
                        it["outline_folder_path"] = new_f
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
        return {"success": True, "ideas": ideas}

    @app.post("/api/adas/clear-all")
    def api_adas_clear_all():
        return {"success": True, "ideas": adas_engine.delete_all_ideas()}

    @app.post("/api/adas/run-project")
    def api_adas_run_project(req: RunSingleReq):
        if not req.only_outline:
            unapp = adas_engine.get_unapproved_ids([req.ma_id], force_require_approval=bool(req.require_approval))
            if unapp:
                raise HTTPException(status_code=400, detail=f"Mã {req.ma_id} chưa được kiểm tra & Duyệt Dàn ý! Hãy bấm 'Chỉ Viết Dàn Ý' rồi tích Duyệt trước.")
        return adas_engine.start_run_ideas_async(
            ma_ids=[req.ma_id],
            preferred_acc_id=req.preferred_acc_id,
            ai_provider=req.ai_provider,
            only_outline=req.only_outline,
            force_rewrite_script=req.force_rewrite_script,
            run_qa_step5=req.run_qa_step5,
            generate_green_only=req.generate_green_only,
        )

    @app.post("/api/adas/run-batch")
    def api_adas_run_batch(req: RunBatchReq):
        if not req.only_outline and req.ma_ids:
            unapp = adas_engine.get_unapproved_ids(req.ma_ids, force_require_approval=bool(req.require_approval))
            if unapp:
                raise HTTPException(status_code=400, detail=f"Các mã chưa Duyệt Dàn Ý: {', '.join(unapp)}. Hãy duyệt trước khi viết Kịch bản!")
        return adas_engine.start_run_ideas_async(
            ma_ids=req.ma_ids or [],
            preferred_acc_id=req.preferred_acc_id,
            ai_provider=req.ai_provider,
            only_outline=req.only_outline,
            force_rewrite_script=req.force_rewrite_script,
            max_retries=req.max_retries,
            run_qa_step5=req.run_qa_step5,
            generate_green_only=req.generate_green_only,
        )

    @app.post("/api/adas/run-outlines")
    def api_adas_run_outlines(req: RunBatchReq):
        ideas = adas_engine.load_saved_ideas()
        target_ids = req.ma_ids or [it["ma_id"] for it in ideas if it.get("ma_id") and not it.get("has_script") and not it.get("has_outline")]
        if not target_ids:
            raise HTTPException(status_code=400, detail="Không còn dự án nào chưa có Dàn Ý.")
        return adas_engine.start_run_ideas_async(ma_ids=target_ids, preferred_acc_id=req.preferred_acc_id, ai_provider=req.ai_provider, only_outline=True, force_rewrite_script=req.force_rewrite_script)

    @app.post("/api/adas/run-clean-outlines")
    def api_adas_run_clean_outlines(req: RunBatchReq):
        ideas = adas_engine.load_saved_ideas()
        candidates = req.ma_ids or [it["ma_id"] for it in ideas if it.get("ma_id") and not (it.get("has_script") and it.get("has_seo"))]
        if not candidates:
            raise HTTPException(status_code=400, detail="Không có mã Dàn Ý ĐẠT nào đang chờ viết kịch bản.")
        cfg_req = bool(adas_engine.cg_project_manager.get_workflow_config().get("require_manual_outline_approval", True))
        unapp = set(adas_engine.get_unapproved_ids(candidates, ideas=ideas, force_require_approval=bool(req.require_approval or cfg_req)))
        target_ids = [mid for mid in candidates if mid not in unapp]
        if not target_ids:
            raise HTTPException(status_code=400, detail=f"Các mã Dàn ý ({', '.join(sorted(unapp))}) đang CHỜ BẠN KIỂM TRA & DUYỆT!")
        return adas_engine.start_run_ideas_async(
            ma_ids=target_ids,
            preferred_acc_id=req.preferred_acc_id,
            ai_provider=req.ai_provider,
            only_outline=False,
            force_rewrite_script=req.force_rewrite_script,
            run_qa_step5=req.run_qa_step5,
            generate_green_only=req.generate_green_only,
        )

    @app.post("/api/adas/stop")
    def api_adas_stop():
        adas_engine.stop()
        return {"success": True}

    @app.get("/api/adas/status")
    def api_adas_status():
        return adas_engine.get_state()

    @app.get("/api/adas/project-detail/{ma_id}")
    def api_adas_project_detail(ma_id: str):
        pdir = adas_engine.projects_dir / ma_id
        if not pdir.exists():
            raise HTTPException(status_code=404, detail=f"Không tìm thấy dự án {ma_id}")

        def _rd(name: str) -> str:
            fp = pdir / name
            return fp.read_text(encoding="utf-8-sig", errors="ignore") if fp.exists() else ""

        return {
            "ma_id": ma_id,
            "script_clean": _rd("script_clean.txt"),
            "seo_pack": _rd("00_TIEU_DE_VA_SEO_YOUTUBE.txt"),
            "step3_output": _rd("step3_architecture.txt"),
            "step4_output": _rd("step4_audit_report.txt"),
            "fingerprint": _rd("dau_van_tay_noi_dung.json"),
            "candidate_v52": _rd("candidate_v52.json"),
            "outline_sha256": _rd("outline_sha256.txt"),
            "has_green": (pdir / "THUMBNAIL-NENXANH.png").exists(),
            "green_thumb_url": f"/api/adas/project-thumb/{ma_id}" if (pdir / "THUMBNAIL-NENXANH.png").exists() else "",
        }

    @app.get("/api/adas/project-thumb/{ma_id}")
    def api_adas_project_thumb(ma_id: str):
        gp = adas_engine.projects_dir / ma_id / "THUMBNAIL-NENXANH.png"
        if not gp.exists():
            raise HTTPException(status_code=404, detail="Chưa có THUMBNAIL-NENXANH.png")
        return FileResponse(str(gp))

    # --- ChatGPT Project-Only Slots & Workflow Config ---
    @app.get("/api/projects/config")
    def api_projects_get_config():
        return adas_engine.cg_project_manager.get_workflow_config()

    @app.post("/api/projects/config")
    def api_projects_save_config(req: WorkflowConfigReq):
        updates = {k: v for k, v in req.model_dump().items() if v is not None}
        return {"ok": True, "config": adas_engine.cg_project_manager.save_workflow_config(updates)}

    @app.get("/api/projects/list")
    def api_projects_list():
        return adas_engine.cg_project_manager.list_all_slots()

    @app.post("/api/projects/add-manual")
    def api_projects_add_manual(req: ManualProjectReq):
        try:
            slot = adas_engine.cg_project_manager.add_manual_project(req.acc_id, req.slot_num, req.project_url, project_name=req.project_name)
            return {"ok": True, "slot": slot}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/projects/archive")
    def api_projects_archive(ma_id: str):
        adas_engine.cg_project_manager.release_slot_by_ma_id(ma_id)
        return {"ok": True}

    # --- Title Engine es-MX + V5.2 ---
    @app.get("/api/title-engine/config")
    def api_te_get_cfg():
        return {"ok": True, "config": title_engine.get_config()}

    @app.post("/api/title-engine/config")
    def api_te_save_cfg(req: TitleEngineConfigReq):
        updates = {k: v for k, v in req.model_dump().items() if v is not None}
        return {"ok": True, "config": title_engine.save_config(updates)}

    @app.get("/api/title-engine/seeds")
    def api_te_seeds():
        return {"ok": True, **title_engine.get_seed_catalog()}

    @app.post("/api/title-engine/seeds/shuffle")
    def api_te_shuffle(req: TitleShuffleSeedsReq):
        return title_engine.shuffle_keywords(seed_categories=req.seed_categories, limit=req.count)

    @app.get("/api/title-engine/seeds/preview-cards")
    def api_te_preview(count: int = 8, categories: Optional[str] = None, branch: Optional[str] = None):
        cat_list = [c.strip() for c in str(categories or "").split(",") if c.strip()] or None
        return title_engine.preview_story_cards(count=count, seed_categories=cat_list, branch=branch)

    @app.post("/api/title-engine/ensure-project")
    def api_te_ensure_proj(req: TitleEnsureProjectReq):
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
    def api_te_sync_proj_archive(req: Optional[TitleEnsureProjectReq] = None):
        try:
            return title_engine.sync_archive_to_title_project(
                acc_id=req.acc_id if req else None,
                project_name=req.project_name if req else None,
                force_new_project=bool(req.force_new) if req else False,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/title-engine/status")
    def api_te_status():
        return {"ok": True, **title_engine.get_state()}

    @app.post("/api/title-engine/stop")
    def api_te_stop():
        title_engine.stop()
        return {"ok": True}

    @app.post("/api/title-engine/research")
    def api_te_research(req: TitleResearchRunReq):
        try:
            return title_engine.start_background_task("RESEARCH_ONLY", {k: v for k, v in req.model_dump().items() if v is not None})
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/title-engine/generate")
    def api_te_generate(req: TitleGenerate50Req):
        try:
            return title_engine.start_background_task("GENERATE_50", {k: v for k, v in req.model_dump().items() if v is not None})
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/title-engine/check-dup")
    def api_te_check_dup(req: TitleCheckDupReq):
        try:
            return title_engine.check_external_titles_sync(req.raw_text, dup_max=req.dup_max)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/title-engine/archive")
    def api_te_archive(status: Optional[str] = None, batch_id: Optional[str] = None, q: Optional[str] = None, limit: int = 200):
        return {"ok": True, "stats": title_engine.get_archive_stats(), "items": title_engine.list_archive(status=status, batch_id=batch_id, q=q, limit=limit)}

    @app.post("/api/title-engine/sync-kho")
    def api_te_sync_kho():
        return {"ok": True, **title_engine.sync_existing_projects_and_kho()}

    @app.post("/api/title-engine/import-archive")
    def api_te_import_archive(req: TitleImportArchiveReq):
        try:
            return title_engine.import_legacy_titles_text(req.raw_text, source_label=req.source_label)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.delete("/api/title-engine/archive/{story_id}")
    def api_te_del(story_id: str):
        try:
            return {"ok": True, "item": title_engine.delete_archive_item(story_id)}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/title-engine/batches")
    def api_te_batches():
        return {"ok": True, "batches": title_engine.list_batches()}

    @app.post("/api/title-engine/push-to-outlines")
    def api_te_push(req: TitlePushOutlinesReq):
        try:
            return title_engine.push_titles_to_outlines(req.story_ids, run_outlines_now=req.run_outlines_now, ai_provider=req.ai_provider, preferred_acc_id=req.preferred_acc_id)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    # --- Check Trùng & Phân Cụm + 9router + Import TES / D:\20-9 ---
    @app.get("/api/nine-router/config")
    def api_nr_get_cfg():
        return nr.load_nine_router_config(base_dir)

    @app.post("/api/nine-router/config")
    def api_nr_save_cfg(req: NineRouterConfigReq):
        return nr.save_nine_router_config(base_dir, {k: v for k, v in req.model_dump().items() if v is not None})

    @app.post("/api/nine-router/models")
    def api_nr_models(req: NineRouterConfigReq):
        try:
            cfg = nr.load_nine_router_config(base_dir)
            models = nr.list_models(base_url=req.base_url or cfg["base_url"], api_key=req.api_key if req.api_key is not None else cfg["api_key"])
            return {"ok": True, "models": models}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/nine-router/test")
    def api_nr_test(req: NineRouterTestReq):
        try:
            nr.validate_nine_router_ready(base_dir)
            reply = nr.chat_completion(req.prompt or "OK", root_dir=base_dir, max_retries=1)
            return {"ok": True, "reply": reply}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/cluster/summary")
    def api_cluster_summary():
        try:
            sync_scripted_items_in_split_dir(cluster_service.get_classify_output_dir(), adas_engine.projects_dir)
        except Exception:
            pass
        return cluster_service.get_inventory_summary()

    @app.post("/api/cluster/import-external")
    def api_cluster_import_external(req: ImportDirReq):
        src = (req.source_dir or "").strip() or _pick_folder_dialog("Chọn thư mục chứa kịch bản cũ (TES / D:\\20-9 / projects)", str(base_dir.parent))
        if not src:
            return {"cancelled": True, "imported_count": 0}
        try:
            res = import_external_folder_to_kho(src, adas_engine.projects_dir)
            adas_engine.restore_scripts_from_disk()
            return {"cancelled": False, **res}
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    @app.post("/api/cluster/run")
    def api_cluster_run(req: ClusterRunReq):
        res = cluster_service.start_check_and_classify_async(
            low_threshold=req.low_threshold,
            cluster_threshold=req.cluster_threshold,
            recheck_from=float(req.recheck_from or 25.0),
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
            cluster_threshold=min(float(req.cluster_threshold or 30.0), 30.0),
            max_scripts=eff_max,
            force_rescore_all=req.force_rescore_all,
            mode=req.mode,
            reclassify_only=req.reclassify_only,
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
            chosen = _pick_folder_dialog("Chọn Kho Kịch Bản Gốc", str(adas_engine.projects_dir))
            if not chosen:
                return {"cancelled": True}
            adas_engine.set_storage_paths(projects_dir=chosen)
        elif req.browse_target == "classify":
            chosen = _pick_folder_dialog("Chọn Thư Mục Phân Loại", str(cluster_service.get_classify_output_dir()))
            if not chosen:
                return {"cancelled": True}
            cluster_service.set_classify_output_dir(chosen)
        else:
            if req.projects_dir:
                adas_engine.set_storage_paths(projects_dir=req.projects_dir)
            if req.classify_output_dir:
                cluster_service.set_classify_output_dir(req.classify_output_dir)
        return {"cancelled": False, "projects_dir": str(adas_engine.projects_dir), "classify_output_dir": str(cluster_service.get_classify_output_dir())}

    @app.post("/api/cluster/open-dir")
    def api_cluster_open_dir(req: OpenDirReq):
        kind = str(req.kind or "").strip().lower()
        mid = str(req.ma_id or "").strip()
        raw_path = str(req.path or "").strip()
        if raw_path and Path(raw_path).exists():
            target = Path(raw_path)
        elif mid:
            target = adas_engine.projects_dir / mid
        elif kind == "classify":
            target = cluster_service.get_classify_output_dir()
        elif kind == "outline_split":
            target = cluster_service.get_classify_output_dir() / "DAN_Y_CHIA_FOLDER"
        elif kind in ("sent", "outline_sent"):
            target = cluster_service.get_classify_output_dir() / "DAN_Y_CHIA_FOLDER" / "03_DA_DUA_DI_TAO_KICH_BAN"
        else:
            target = adas_engine.projects_dir
        target.mkdir(parents=True, exist_ok=True)
        _open_folder_on_desktop(target)
        return {"ok": True, "opened": str(target)}

    @app.get("/api/v52/stats")
    def api_v52_stats():
        v52_cfg = v52.load_v52_axes_config(base_dir)
        res_file = base_dir / "lich_su_truyen" / "v52_reserved_concepts.json"
        reserved = {}
        if res_file.exists():
            try:
                reserved = json.loads(res_file.read_text(encoding="utf-8-sig"))
            except Exception:
                pass
        return {
            "version": v52_cfg.get("version", "5.2.0"),
            "axis_count": len(v52_cfg.get("axes") or {}),
            "reserved_count": len(reserved) if isinstance(reserved, (dict, list)) else 0,
        }

    @app.get("/api/system/logs")
    def api_sys_logs(limit: int = 120):
        return {"logs": get_recent_logs(limit)}

    @app.post("/api/system/clear-logs")
    def api_sys_clear_logs():
        clear_logs()
        return {"ok": True}

    return app
