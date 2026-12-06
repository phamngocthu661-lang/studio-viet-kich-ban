# -*- coding: utf-8 -*-
r"""
FastAPI Server hợp nhất cho D:\STUDIO_VIET_KICH_BAN (cổng mặc định 8900).
- Kênh 1 ('nhat_drama'): Toàn bộ engine Viết Kịch Bản Nhật Drama + GF(41) + 9router 3 khung.
- Kênh 2 ('padre_mx'): Toàn bộ engine Viết Kịch Bản Ông Già Mexico PADRE MX V5.2 + 80 trục + QA Step 4-5 + Nền xanh 9:16.
- Khóa Bảo Mật Key dùng chung với D:\STUDIO_RENDER_TONG_HOP (shared/shared_license.py).
"""

import asyncio
import ctypes
import json
import os
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Body, FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

ROOT_DIR_DEFAULT = Path(__file__).resolve().parent.parent
if str(ROOT_DIR_DEFAULT) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR_DEFAULT))

from shared.shared_license import UnifiedLicenseManager, get_channel_metadata, normalize_channel_key
from shared import shared_chatgpt_profiles as scp
from shared import shared_video_distribution as svd
from shared.shared_ota import (
    apply_github_update as ota_apply_github_update,
    check_for_github_update as ota_check_for_github_update,
    get_local_version_info as ota_get_local_version_info,
)

# Engine 1: Nhật Drama
from channels.nhat_drama.backend import chatgpt_web_client as jp_cgweb
from channels.nhat_drama.backend import gemini_web_client as jp_gemweb
from channels.nhat_drama.backend import nine_router_client as jp_nr
from channels.nhat_drama.backend.adas_script_engine import (
    ADASScriptEngine as JPADASScriptEngine,
    build_step2_prompt_from_idea as jp_build_step2,
)
from channels.nhat_drama.backend.cluster_classifier import (
    OUTLINE_SENT_DIRNAME as JP_OUTLINE_SENT,
    OUTLINE_SPLIT_DIRNAME as JP_OUTLINE_SPLIT,
    ClusterClassifierService as JPClusterService,
    import_external_folder_to_kho as jp_import_ext,
    move_outline_to_scripted_folder as jp_move_outline,
    sync_scripted_items_in_split_dir as jp_sync_split,
)
from channels.nhat_drama.backend.logger_service import get_logger as jp_get_logger
from channels.nhat_drama.backend.story_diversity import (
    StoryCardError as JPStoryCardError,
    StoryDiversityService as JPStoryService,
)
from channels.nhat_drama.backend.title_research_engine import TitleResearchService as JPTitleService

# Engine 2: Ông Già Mexico PADRE MX V5.2
from channels.padre_mx.backend import chatgpt_web_client as mx_cgweb
from channels.padre_mx.backend import gemini_web_client as mx_gemweb
from channels.padre_mx.backend import nine_router_client as mx_nr
from channels.padre_mx.backend import padre_v52_diversity as mx_v52
from channels.padre_mx.backend.adas_script_engine import (
    ADASScriptEngine as MXADASScriptEngine,
    build_step2_prompt_from_idea as mx_build_step2,
)
from channels.padre_mx.backend.cluster_classifier import (
    OUTLINE_SENT_DIRNAME as MX_OUTLINE_SENT,
    OUTLINE_SPLIT_DIRNAME as MX_OUTLINE_SPLIT,
    ClusterClassifierService as MXClusterService,
    import_external_folder_to_kho as mx_import_ext,
    move_outline_to_scripted_folder as mx_move_outline,
    sync_scripted_items_in_split_dir as mx_sync_split,
)
from channels.padre_mx.backend.logger_service import (
    clear_logs as mx_clear_logs,
    get_recent_logs as mx_get_recent_logs,
)
from channels.padre_mx.backend.story_diversity import (
    StoryCardError as MXStoryCardError,
    StoryDiversityService as MXStoryService,
)
from channels.padre_mx.backend.title_research_engine import TitleResearchService as MXTitleService


def _is_non_default_desktop() -> bool:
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


def _open_folder_on_desktop(target: Path, helper_dir: Path) -> None:
    if sys.platform.startswith("win"):
        if _is_non_default_desktop():
            try:
                helper_dir.mkdir(parents=True, exist_ok=True)
                ps1_path = helper_dir / "open_dir.ps1"
                safe_path = str(target).replace("'", "''")
                ps1_body = (
                    f"$target = '{safe_path}'\n"
                    "Start-Process -FilePath 'explorer.exe' -ArgumentList ('\"' + $target.Replace('\"', '') + '\"')\n"
                )
                ps1_path.write_text(ps1_body, encoding="utf-8-sig")
                tr_cmd = f'powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "{ps1_path}"'
                subprocess.run(
                    ["schtasks", "/Create", "/TN", "StudioVietKichBanOpenDir", "/TR", tr_cmd, "/SC", "ONCE", "/ST", "00:00", "/IT", "/F"],
                    capture_output=True,
                    timeout=5,
                    creationflags=0x08000000,
                )
                res = subprocess.run(["schtasks", "/Run", "/TN", "StudioVietKichBanOpenDir"], capture_output=True, timeout=5, creationflags=0x08000000)
                if res.returncode == 0:
                    return
            except Exception:
                pass
        try:
            os.startfile(str(target))
        except Exception:
            subprocess.Popen(["explorer.exe", str(target)])
    else:
        subprocess.Popen(["xdg-open", str(target)])


def _pick_folder_dialog(title: str, initial_dir: Optional[str] = None) -> str:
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
    helper_dir = Path(r"E:\CACHE\Studio_Viet_Kich_Ban_Tong_Hop_UI") if Path("E:/").exists() else (base_dir / ".ui_profile")
    studio_cfg_file = base_dir / "config.json"

    def _load_studio_cfg() -> Dict[str, Any]:
        if studio_cfg_file.exists():
            try:
                d = json.loads(studio_cfg_file.read_text(encoding="utf-8-sig"))
                if isinstance(d, dict):
                    return d
            except Exception:
                pass
        return {"app_name": "STUDIO_VIET_KICH_BAN", "port": 8900, "active_channel_key": "nhat_drama"}

    def _save_studio_cfg(updates: Dict[str, Any]) -> Dict[str, Any]:
        cur = _load_studio_cfg()
        cur.update(updates)
        tmp = studio_cfg_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, studio_cfg_file)
        return cur

    cfg0 = _load_studio_cfg()
    state_holder: Dict[str, Any] = {
        "active_channel": normalize_channel_key(cfg0.get("active_channel_key"), default="nhat_drama"),
    }

    license_mgr = UnifiedLicenseManager(base_dir, app_role="writer")

    # Khởi tạo độc lập 2 Workspace Kênh (100% tách biệt dữ liệu & skill)
    jp_root = base_dir / "channels" / "nhat_drama"
    mx_root = base_dir / "channels" / "padre_mx"
    for r_dir in (jp_root, mx_root):
        for sub in ("projects_kho", "KHO_PHAN_LOAI", "lich_su_truyen", "logs"):
            (r_dir / sub).mkdir(parents=True, exist_ok=True)

    jp_logger = jp_get_logger(jp_root)
    jp_adas = JPADASScriptEngine(jp_root, video_pipeline=None)
    jp_adas.skip_thumbnail_generation = True
    jp_story = JPStoryService(jp_adas)
    jp_adas.story_service = jp_story
    jp_cluster = JPClusterService(jp_root, jp_adas, jp_story)
    jp_title = JPTitleService(jp_root, adas_engine=jp_adas)
    try:
        jp_adas._last_disk_sync_ts = 0.0
        jp_adas._sync_projects_disk_state()
        jp_sync_split(jp_cluster.get_classify_output_dir(), jp_adas.projects_dir)
    except Exception:
        pass

    mx_adas = MXADASScriptEngine(mx_root)
    mx_story = MXStoryService(mx_adas)
    mx_cluster = MXClusterService(mx_root, mx_adas, mx_story)
    mx_title = MXTitleService(mx_root, adas_engine=mx_adas)
    try:
        mx_adas._sync_projects_disk_state()
        mx_sync_split(mx_cluster.get_classify_output_dir(), mx_adas.projects_dir)
    except Exception:
        pass

    contexts: Dict[str, Dict[str, Any]] = {
        "nhat_drama": {
            "channel_key": "nhat_drama",
            "base_dir": jp_root,
            "adas_engine": jp_adas,
            "story_service": jp_story,
            "cluster_service": jp_cluster,
            "title_engine": jp_title,
            "nr": jp_nr,
            "cgweb": jp_cgweb,
            "gemweb": jp_gemweb,
            "build_step2": jp_build_step2,
            "import_ext": jp_import_ext,
            "move_outline": jp_move_outline,
            "sync_split": jp_sync_split,
            "outline_split": JP_OUTLINE_SPLIT,
            "outline_sent": JP_OUTLINE_SENT,
            "story_err": JPStoryCardError,
        },
        "padre_mx": {
            "channel_key": "padre_mx",
            "base_dir": mx_root,
            "adas_engine": mx_adas,
            "story_service": mx_story,
            "cluster_service": mx_cluster,
            "title_engine": mx_title,
            "nr": mx_nr,
            "cgweb": mx_cgweb,
            "gemweb": mx_gemweb,
            "build_step2": mx_build_step2,
            "import_ext": mx_import_ext,
            "move_outline": mx_move_outline,
            "sync_split": mx_sync_split,
            "outline_split": MX_OUTLINE_SPLIT,
            "outline_sent": MX_OUTLINE_SENT,
            "story_err": MXStoryCardError,
        },
    }

    def _resolve_ctx(channel: Optional[str] = None, x_studio_channel: Optional[str] = None) -> Dict[str, Any]:
        raw = channel or x_studio_channel or state_holder["active_channel"]
        ck = normalize_channel_key(raw, default=state_holder["active_channel"])
        if ck not in contexts:
            ck = "nhat_drama"
        return contexts[ck]

    def _require_channel_license(channel_key: str) -> Dict[str, Any]:
        ok, msg, st = license_mgr.verify_channel_access(channel_key)
        if not ok:
            raise HTTPException(status_code=403, detail=msg)
        return st

    app = FastAPI(title="STUDIO VIẾT KỊCH BẢN TỔNG HỢP — NHẬT & MEXICO", version="2.0.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    _PUBLIC_API_EXACT_PATHS = {
        "/api/health",
        "/api/studio/state",
        "/api/studio/switch-channel",
        "/api/license/status",
        "/api/license/activate",
        "/api/license/switch-key",
        "/api/update/status",
        "/api/update/check",
        "/api/update/apply",
    }

    def _resolve_channel_from_http_request(request) -> str:
        qp_ch = request.query_params.get("channel")
        if qp_ch:
            return normalize_channel_key(qp_ch, default=state_holder["active_channel"])
        hdr_ch = request.headers.get("x-studio-channel")
        if hdr_ch:
            return normalize_channel_key(hdr_ch, default=state_holder["active_channel"])
        ref = request.headers.get("referer", "")
        if "channel=padre_mx" in ref or "/ui/padre_mx/" in ref:
            return "padre_mx"
        if "channel=nhat_drama" in ref or "/ui/nhat_drama/" in ref:
            return "nhat_drama"
        return state_holder["active_channel"]

    @app.middleware("http")
    async def enforce_channel_license_and_cache(request, call_next):
        path = request.url.path or ""
        if path.startswith("/api/") and path not in _PUBLIC_API_EXACT_PATHS:
            ck = _resolve_channel_from_http_request(request)
            ok, msg, _ = license_mgr.verify_channel_access(ck)
            if not ok:
                return JSONResponse(
                    status_code=403,
                    content={"detail": msg, "code": "LICENSE_REQUIRED", "channel_key": ck},
                    headers={"Cache-Control": "no-store"},
                )
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        return response

    app.state.base_dir = base_dir
    app.state.contexts = contexts
    app.state.license_mgr = license_mgr

    active_websockets: List[tuple[WebSocket, str]] = []
    main_loop_ref: Dict[str, Optional[asyncio.AbstractEventLoop]] = {"loop": None}

    @app.on_event("startup")
    async def _capture_loop():
        main_loop_ref["loop"] = asyncio.get_running_loop()

    def _broadcast_jp(state: Dict[str, Any]):
        loop = main_loop_ref.get("loop")
        if loop and loop.is_running():
            for ws, ch in list(active_websockets):
                if ch == "nhat_drama":
                    try:
                        asyncio.run_coroutine_threadsafe(ws.send_json(state), loop)
                    except Exception:
                        pass

    jp_adas.subscribe(_broadcast_jp)
    jp_logger.subscribe(_broadcast_jp)

    # ------------------------------ Models ------------------------------
    class ActivateLicenseRequest(BaseModel):
        license_key: str

    class SwitchChannelRequest(BaseModel):
        channel_key: str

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
        run_qa_step5: Optional[bool] = None
        generate_green_only: Optional[bool] = None

    class RunSingleReq(BaseModel):
        ma_id: str
        ai_provider: str = "chatgpt_web"
        preferred_acc_id: Optional[str] = None
        target_part_min: int = 13334
        force_rewrite_script: bool = False
        only_outline: bool = False
        require_approval: Optional[bool] = None
        run_qa_step5: Optional[bool] = None
        generate_green_only: Optional[bool] = None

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
        cluster_threshold: Optional[float] = None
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
        prompt: Optional[str] = None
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

    class WorkflowConfigReq(BaseModel):
        use_project_only_workflow: Optional[bool] = None
        skip_step2_in_project_mode: Optional[bool] = None
        skip_step5_in_project_mode: Optional[bool] = None
        require_manual_outline_approval: Optional[bool] = None
        run_qa_step5: Optional[bool] = None
        generate_green_only: Optional[bool] = None
        max_items_per_cg_project: Optional[int] = None
        tabs_per_account: Optional[int] = None
        anti_dup_project_directive: Optional[str] = None
        ai_provider: Optional[str] = None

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
        project_name: Optional[str] = ""
        tab_slot: Optional[int] = None
        slot_num: Optional[int] = 1

    class ArchiveProjectReq(BaseModel):
        cg_project_id: Optional[str] = None
        archived: bool = True
        ma_id: Optional[str] = None

    class ProjectHealthCheckReq(BaseModel):
        verify_urls: bool = False
        auto_clean: bool = False

    class ProjectCleanupDeadReq(BaseModel):
        ma_ids: Optional[List[str]] = None

    class DistChannelItemReq(BaseModel):
        target_id: Optional[str] = None
        name: str
        output_dir: str = ""
        active: bool = True
        order: int = 1

    class DistConfigReq(BaseModel):
        channels: List[DistChannelItemReq]

    class DistRunReq(BaseModel):
        target_ids: Optional[List[str]] = None
        source_mode: str = "all_classified"
        group_ids: Optional[List[str]] = None
        ma_ids: Optional[List[str]] = None
        only_unassigned: bool = True
        pick_strategy: str = "split_all"
        limit_per_channel: int = 0
        copy_to_folders: bool = True

    class DistUnassignReq(BaseModel):
        ma_ids: Optional[List[str]] = None
        target_id: Optional[str] = None
        delete_copied_files: bool = True

    class DistBrowseReq(BaseModel):
        initial_dir: Optional[str] = None
        title: Optional[str] = None

    class DistOpenDirReq(BaseModel):
        target_id: Optional[str] = None
        path: Optional[str] = None

    # ------------------------------ Studio & Unified License Routes ------------------------------
    @app.get("/")
    def serve_index():
        idx = frontend_dir / "index.html"
        if idx.exists():
            return FileResponse(str(idx))
        return {"ok": True, "app": "STUDIO_VIET_KICH_BAN", "active_channel": state_holder["active_channel"]}

    @app.get("/api/health")
    def api_health(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        ck = ctx["channel_key"]
        return {
            "ok": True,
            "status": "ok",
            "app": "STUDIO_VIET_KICH_BAN",
            "app_role": "writer",
            "active_channel": state_holder["active_channel"],
            "channel": ck,
            "channels": {
                "nhat_drama": {
                    "projects_dir": str(contexts["nhat_drama"]["adas_engine"].projects_dir),
                    "classify_output_dir": str(contexts["nhat_drama"]["cluster_service"].get_classify_output_dir()),
                },
                "padre_mx": {
                    "projects_dir": str(contexts["padre_mx"]["adas_engine"].projects_dir),
                    "classify_output_dir": str(contexts["padre_mx"]["cluster_service"].get_classify_output_dir()),
                },
            },
            "projects_dir": str(ctx["adas_engine"].projects_dir),
            "classify_output_dir": str(ctx["cluster_service"].get_classify_output_dir()),
            "license": license_mgr.get_license_status(check_online_time=False),
        }

    @app.get("/api/studio/state")
    def api_studio_state():
        ck = state_holder["active_channel"]
        lic = license_mgr.get_license_status(check_online_time=False)
        return {
            "ok": True,
            "app": "STUDIO_VIET_KICH_BAN",
            "active_channel": ck,
            "channel_meta": get_channel_metadata(ck),
            "channels": {
                "nhat_drama": {
                    "label": "🇯🇵 Key Nhật Drama",
                    "projects_dir": str(contexts["nhat_drama"]["adas_engine"].projects_dir),
                    "classify_output_dir": str(contexts["nhat_drama"]["cluster_service"].get_classify_output_dir()),
                    "unlocked": "nhat_drama" in (lic.get("unlocked_channels") or []),
                },
                "padre_mx": {
                    "label": "🇲🇽 Key Ông Già Mexico (V5.2)",
                    "projects_dir": str(contexts["padre_mx"]["adas_engine"].projects_dir),
                    "classify_output_dir": str(contexts["padre_mx"]["cluster_service"].get_classify_output_dir()),
                    "unlocked": "padre_mx" in (lic.get("unlocked_channels") or []),
                },
            },
            "license": lic,
        }

    @app.post("/api/studio/switch-channel")
    def api_studio_switch_channel(req: SwitchChannelRequest):
        ck = normalize_channel_key(req.channel_key, default="nhat_drama")
        if ck not in contexts:
            raise HTTPException(status_code=400, detail=f"Kênh không hợp lệ: {req.channel_key}")
        state_holder["active_channel"] = ck
        _save_studio_cfg({"active_channel_key": ck})
        lic = license_mgr.get_license_status(check_online_time=False)
        return {
            "ok": True,
            "active_channel": ck,
            "channel_meta": get_channel_metadata(ck),
            "unlocked": ck in (lic.get("unlocked_channels") or []),
            "license": lic,
        }

    @app.get("/api/license/status")
    def get_license_status():
        return license_mgr.get_license_status(check_online_time=False)

    @app.post("/api/license/activate")
    def activate_license(req: ActivateLicenseRequest):
        res = license_mgr.activate_license(req.license_key)
        if not res.get("valid"):
            raise HTTPException(status_code=400, detail=res.get("message", "Key không hợp lệ!"))
        return res

    @app.post("/api/license/switch-key")
    def switch_active_license_key(req: SwitchChannelRequest):
        res = license_mgr.set_active_channel_key(req.channel_key)
        return {"success": True, **res}

    @app.get("/api/update/status")
    def api_update_status():
        return ota_get_local_version_info(base_dir)

    @app.get("/api/update/check")
    def api_update_check(force: bool = False):
        return ota_check_for_github_update(base_dir, force_refresh=bool(force))

    @app.post("/api/update/apply")
    def api_update_apply(restart: bool = True):
        def _stop_writers():
            for eng in (jp_adas, mx_adas):
                if eng is not None and hasattr(eng, "stop"):
                    try:
                        eng.stop()
                    except Exception:
                        pass

        return ota_apply_github_update(
            base_dir,
            adas_engine=jp_adas,
            restart_app=bool(restart),
            on_stop_tasks=_stop_writers,
        )

    # --- Chrome AI Accounts (theo từng kênh, khác port & profile!) ---
    @app.get("/api/accounts/status")
    def api_accounts_status(force_refresh: bool = False, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        try:
            cg_st = ctx["cgweb"].check_all_web_accounts_status(
                force_refresh=force_refresh,
                auto_close_logged_out=True,
            )
        except TypeError:
            cg_st = ctx["cgweb"].check_all_web_accounts_status(force_refresh=force_refresh)
        return {
            "channel": ctx["channel_key"],
            "chatgpt": cg_st,
            "gemini": ctx["gemweb"].check_all_gemini_accounts_status(),
        }

    @app.post("/api/chatgpt/open-login")
    def api_chatgpt_open_login(req: OpenAccReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        if ctx["channel_key"] == "padre_mx":
            try:
                ctx["cgweb"].ensure_chrome_debug_browser_open(
                    open_chatgpt_home=True,
                    force_bring_to_front=True,
                    acc_id=req.acc_id,
                    fast_if_already_open=False,
                    manual_login=True,
                )
            except TypeError:
                ctx["cgweb"].ensure_chrome_debug_browser_open(
                    open_chatgpt_home=True, force_bring_to_front=True, acc_id=req.acc_id, fast_if_already_open=False
                )
            return ctx["cgweb"].check_all_web_accounts_status(force_refresh=True)
        try:
            return ctx["cgweb"].ensure_chrome_debug_browser_open(
                acc_id=req.acc_id, run_hidden=False, force_bring_to_front=True, manual_login=True
            )
        except TypeError:
            return ctx["cgweb"].ensure_chrome_debug_browser_open(acc_id=req.acc_id, run_hidden=False, force_bring_to_front=True)

    @app.post("/api/gemini/open-login")
    def api_gemini_open_login(req: OpenAccReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        if ctx["channel_key"] == "padre_mx":
            acc_id = ctx["gemweb"].normalize_gemini_acc_id(req.acc_id or "gemini_1")
            ctx["gemweb"].ensure_chrome_debug_browser_open_gemini(open_gemini_home=True, force_bring_to_front=True, acc_id=acc_id, fast_if_already_open=False)
            return ctx["gemweb"].check_all_gemini_accounts_status(force_refresh=True)
        return ctx["gemweb"].open_gemini_tab_on_account(acc_id=req.acc_id)

    @app.post("/api/chrome/toggle-visibility")
    def api_chrome_toggle_vis(req: ToggleVisReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        if ctx["channel_key"] == "padre_mx":
            ctx["cgweb"].set_all_chrome_visibility(visible=req.visible)
            ctx["gemweb"].set_all_gemini_chrome_visibility(visible=req.visible)
            return {"ok": True, "visible": req.visible}
        return ctx["cgweb"].set_chrome_window_visibility(visible=req.visible)

    @app.post("/api/chrome/sweep-tabs")
    def api_chrome_sweep_tabs(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        if ctx["channel_key"] == "padre_mx":
            c1 = ctx["cgweb"].cleanup_stale_tabs()
            c2 = ctx["gemweb"].cleanup_stale_gemini_tabs()
            return {"ok": True, "cleaned_chatgpt": c1, "cleaned_gemini": c2}
        c1 = ctx["cgweb"].sweep_completed_and_idle_tabs_across_all_accounts()
        gem_sweep = getattr(ctx["gemweb"], "sweep_all_gemini_idle_tabs", None)
        c2 = gem_sweep() if callable(gem_sweep) else {"ok": True, "closed_tabs": 0}
        return {**(c1 if isinstance(c1, dict) else {"ok": True}), "cleaned_gemini": c2}

    # --- Trạm Viết Kịch Bản & SEO ---
    @app.get("/api/adas/ideas")
    def api_adas_ideas(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        adas = ctx["adas_engine"]
        if ctx["channel_key"] == "nhat_drama" and hasattr(adas, "_sync_projects_disk_state"):
            try:
                adas._sync_projects_disk_state()
            except Exception:
                pass
        ideas = adas.load_saved_ideas()
        try:
            live_st = (ctx["cgweb"].check_all_web_accounts_status(force_refresh=False) or {}).get("accounts", {})
        except Exception:
            live_st = {}
        try:
            adas.cg_project_manager.sync_slot_statuses(ideas, live_accounts_status=live_st)
        except TypeError:
            try:
                adas.cg_project_manager.sync_slot_statuses(ideas)
            except Exception:
                pass
        except Exception:
            pass
        enriched_src = scp.enrich_ideas_with_project_health(ideas, adas.cg_project_manager, live_accounts_status=live_st)
        enriched: List[Dict[str, Any]] = []
        for it in enriched_src:
            row = dict(it)
            mid = str(row.get("ma_id") or "").strip()
            if mid and not row.get("project_dir"):
                row["project_dir"] = str((adas.projects_dir / mid).resolve())
            enriched.append(row)
        return {"ideas": enriched, "total": len(enriched), "channel": ctx["channel_key"]}

    @app.post("/api/adas/save-idea")
    def api_adas_save_idea(req: SaveIdeaReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        if not req.raw_text or not req.raw_text.strip():
            raise HTTPException(status_code=400, detail="Vui lòng dán tiêu đề hoặc tóm tắt trước khi lưu.")
        adas = ctx["adas_engine"]
        try:
            saved = adas.add_or_update_ideas_bulk_from_raw(
                req.raw_text, custom_id=req.custom_id, require_approval=req.require_approval
            )
        except ctx["story_err"] as e:
            raise HTTPException(status_code=400, detail=str(e))
        return {
            "saved_count": len(saved),
            "ideas": saved,
            "step2_prompt": ctx["build_step2"](saved[0], adas.get_step2_template()),
        }

    @app.post("/api/adas/approve-outline")
    def api_adas_approve_outline(req: ApproveOutlineReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        adas = ctx["adas_engine"]
        ids = [str(x).strip() for x in ((req.ma_ids or []) + ([req.ma_id] if req.ma_id else [])) if str(x).strip()]
        if not ids:
            raise HTTPException(status_code=400, detail="Chưa chọn mã nào để duyệt.")
        updated = adas.set_outline_approval(ids, approved=bool(req.approved), note=req.note or "")
        cls_dir = ctx["cluster_service"].get_classify_output_dir()
        for it in updated:
            mid = str(it.get("ma_id") or "").strip()
            if not mid:
                continue
            try:
                if ctx["channel_key"] == "nhat_drama":
                    new_f = ctx["move_outline"](
                        cls_dir, mid, adas.projects_dir / mid, approved=bool(req.approved), explicit_folder=it.get("outline_folder_path")
                    )
                else:
                    new_f = ctx["move_outline"](cls_dir, mid, adas.projects_dir / mid, approved=bool(req.approved))
                if new_f:
                    adas._update_idea_record(mid, outline_folder_path=new_f)
                    it["outline_folder_path"] = new_f
            except Exception:
                pass
        try:
            rep_p = getattr(ctx["cluster_service"], "outline_report_path", None)
            if rep_p and Path(rep_p).exists() and updated:
                rep_obj = json.loads(Path(rep_p).read_text(encoding="utf-8-sig"))
                upd_set = {str(x.get("ma_id") or "").strip() for x in updated if str(x.get("ma_id") or "").strip()}
                folder_map = {str(x.get("ma_id") or "").strip(): x.get("outline_folder_path") for x in updated}
                changed_rep = False
                for list_key in ("chi_tiet_bai", "items"):
                    rows_r = rep_obj.get(list_key)
                    if isinstance(rows_r, list):
                        for row_r in rows_r:
                            rmid = str(row_r.get("ma_id") or "").strip()
                            if rmid in upd_set:
                                row_r["approved_for_script"] = bool(req.approved)
                                if folder_map.get(rmid):
                                    row_r["folder_path"] = folder_map[rmid]
                                    if "folder" in row_r:
                                        row_r["folder"] = folder_map[rmid]
                                changed_rep = True
                if changed_rep:
                    tmp_rep = Path(rep_p).with_suffix(".json.tmp")
                    tmp_rep.write_text(json.dumps(rep_obj, ensure_ascii=False, indent=2), encoding="utf-8")
                    tmp_rep.replace(Path(rep_p))
        except Exception:
            pass
        try:
            ctx["title_engine"].sync_existing_projects_and_kho()
        except Exception:
            pass
        return {"ok": True, "approved": bool(req.approved), "updated_count": len(updated), "ideas": updated}

    @app.delete("/api/adas/ideas/{ma_id}")
    def api_adas_delete_idea(ma_id: str, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        adas = ctx["adas_engine"]
        ideas = adas.delete_idea(ma_id)
        try:
            adas.cg_project_manager.sync_slot_statuses(ideas)
        except Exception:
            pass
        return {"success": True, "ideas": ideas}

    @app.post("/api/adas/clear-all")
    def api_adas_clear_all(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        adas = ctx["adas_engine"]
        ideas = adas.delete_all_ideas()
        try:
            adas.cg_project_manager.sync_slot_statuses(ideas)
        except Exception:
            pass
        return {"success": True, "ideas": ideas}

    @app.post("/api/adas/run-project")
    def api_adas_run_project(req: RunSingleReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        _require_channel_license(ctx["channel_key"])
        adas = ctx["adas_engine"]
        if not req.only_outline:
            unapp = adas.get_unapproved_ids([req.ma_id], force_require_approval=bool(req.require_approval))
            if unapp:
                raise HTTPException(status_code=400, detail=f"Mã {req.ma_id} chưa được kiểm tra & Duyệt Dàn ý!")
        if ctx["channel_key"] == "padre_mx":
            return adas.start_run_ideas_async(
                ma_ids=[req.ma_id],
                preferred_acc_id=req.preferred_acc_id,
                ai_provider=req.ai_provider,
                only_outline=req.only_outline,
                force_rewrite_script=req.force_rewrite_script,
                run_qa_step5=req.run_qa_step5,
                generate_green_only=req.generate_green_only,
            )
        return adas.start_run_ideas_async(
            ma_ids=[req.ma_id],
            auto_produce_video=False,
            preferred_acc_id=req.preferred_acc_id,
            target_part_min=req.target_part_min,
            force_rewrite_script=req.force_rewrite_script,
            ai_provider=req.ai_provider,
            only_outline=req.only_outline,
        )

    @app.post("/api/adas/run-batch")
    def api_adas_run_batch(req: RunBatchReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        _require_channel_license(ctx["channel_key"])
        adas = ctx["adas_engine"]
        if not req.only_outline and req.ma_ids:
            unapp = adas.get_unapproved_ids(req.ma_ids, force_require_approval=bool(req.require_approval))
            if unapp:
                raise HTTPException(status_code=400, detail=f"Các mã chưa Duyệt Dàn Ý: {', '.join(unapp)}")
        if ctx["channel_key"] == "padre_mx":
            return adas.start_run_ideas_async(
                ma_ids=req.ma_ids or [],
                preferred_acc_id=req.preferred_acc_id,
                ai_provider=req.ai_provider,
                only_outline=req.only_outline,
                force_rewrite_script=req.force_rewrite_script,
                max_retries=req.max_retries,
                run_qa_step5=req.run_qa_step5,
                generate_green_only=req.generate_green_only,
            )
        return adas.start_run_ideas_async(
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
    def api_adas_run_outlines(req: RunBatchReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        _require_channel_license(ctx["channel_key"])
        adas = ctx["adas_engine"]
        ideas = adas.load_saved_ideas()
        target_ids = req.ma_ids or [
            it["ma_id"] for it in ideas if it.get("ma_id") and not it.get("has_script") and not it.get("has_outline")
        ]
        if not target_ids:
            raise HTTPException(status_code=400, detail="Không còn dự án nào chưa có Dàn Ý.")
        if ctx["channel_key"] == "padre_mx":
            return adas.start_run_ideas_async(
                ma_ids=target_ids,
                preferred_acc_id=req.preferred_acc_id,
                ai_provider=req.ai_provider,
                only_outline=True,
                force_rewrite_script=req.force_rewrite_script,
            )
        res = adas.start_run_ideas_async(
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
    def api_adas_run_clean_outlines(req: RunBatchReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        _require_channel_license(ctx["channel_key"])
        adas = ctx["adas_engine"]
        ideas = adas.load_saved_ideas()
        candidates = req.ma_ids or [
            it["ma_id"] for it in ideas if it.get("ma_id") and not (it.get("has_script") and it.get("has_seo")) and it.get("outline_pass") is not False
        ]
        if not candidates:
            raise HTTPException(status_code=400, detail="Không có mã Dàn Ý ĐẠT nào đang chờ viết kịch bản.")
        default_req = True if ctx["channel_key"] == "padre_mx" else False
        cfg_req = bool(adas.cg_project_manager.get_workflow_config().get("require_manual_outline_approval", default_req))
        unapp = set(adas.get_unapproved_ids(candidates, ideas=ideas, force_require_approval=bool(req.require_approval or cfg_req)))
        target_ids = [mid for mid in candidates if mid not in unapp]
        if not target_ids:
            raise HTTPException(status_code=400, detail=f"Các mã Dàn ý ({', '.join(sorted(unapp))}) đang CHỜ BẠN KIỂM TRA & DUYỆT!")
        if ctx["channel_key"] == "padre_mx":
            return adas.start_run_ideas_async(
                ma_ids=target_ids,
                preferred_acc_id=req.preferred_acc_id,
                ai_provider=req.ai_provider,
                only_outline=False,
                force_rewrite_script=req.force_rewrite_script,
                run_qa_step5=req.run_qa_step5,
                generate_green_only=req.generate_green_only,
            )
        res = adas.start_run_ideas_async(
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
    def api_adas_stop(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        ctx["adas_engine"].stop()
        return {"success": True}

    @app.get("/api/adas/status")
    def api_adas_status(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        return ctx["adas_engine"].get_state()

    @app.get("/api/adas/project-detail/{ma_id}")
    def api_adas_project_detail(ma_id: str, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        adas = ctx["adas_engine"]
        pdir = adas.projects_dir / ma_id
        if not pdir.exists():
            raise HTTPException(status_code=404, detail=f"Không tìm thấy dự án {ma_id}")

        def _rd(name: str) -> str:
            fp = pdir / name
            return fp.read_text(encoding="utf-8-sig", errors="ignore") if fp.exists() else ""

        if ctx["channel_key"] == "padre_mx":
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
                "green_thumb_url": f"/api/adas/project-thumb/{ma_id}?channel=padre_mx" if (pdir / "THUMBNAIL-NENXANH.png").exists() else "",
            }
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

    @app.get("/api/adas/project-thumb/{ma_id}")
    def api_adas_project_thumb(ma_id: str, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        gp = ctx["adas_engine"].projects_dir / ma_id / "THUMBNAIL-NENXANH.png"
        if not gp.exists():
            raise HTTPException(status_code=404, detail="Chưa có THUMBNAIL-NENXANH.png")
        return FileResponse(str(gp))

    # --- Projects Workflow Config ---
    @app.get("/api/projects/config")
    def api_projects_get_config(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        if ctx["channel_key"] == "padre_mx":
            return ctx["adas_engine"].cg_project_manager.get_workflow_config()
        return {"ok": True, "config": ctx["adas_engine"].get_project_workflow_config()}

    @app.post("/api/projects/config")
    def api_projects_save_config(req: WorkflowConfigReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        updates = {k: v for k, v in req.model_dump().items() if v is not None}
        if ctx["channel_key"] == "padre_mx":
            return {"ok": True, "config": ctx["adas_engine"].cg_project_manager.save_workflow_config(updates)}
        return {"ok": True, "config": ctx["adas_engine"].save_project_workflow_config(updates)}

    @app.get("/api/projects/list")
    def api_projects_list(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        try:
            live_st = (ctx["cgweb"].check_all_web_accounts_status(force_refresh=False) or {}).get("accounts", {})
        except Exception:
            live_st = {}
        if ctx["channel_key"] == "padre_mx":
            return ctx["adas_engine"].cg_project_manager.list_all_slots(
                ideas=ctx["adas_engine"].load_saved_ideas(),
                live_accounts_status=live_st,
            )
        return {"ok": True, **ctx["adas_engine"].get_cg_projects_summary(live_accounts_status=live_st)}

    @app.post("/api/projects/check-health")
    def api_projects_check_health(
        req: Optional[ProjectHealthCheckReq] = Body(default=None),
        channel: Optional[str] = None,
        x_studio_channel: Optional[str] = Header(None),
    ):
        ctx = _resolve_ctx(channel, x_studio_channel)
        _require_channel_license(ctx["channel_key"])
        r = req or ProjectHealthCheckReq()
        return scp.check_channel_projects_health(
            ctx,
            verify_urls=bool(r.verify_urls),
            auto_clean=bool(r.auto_clean),
        )

    @app.post("/api/projects/cleanup-dead")
    def api_projects_cleanup_dead(
        req: Optional[ProjectCleanupDeadReq] = Body(default=None),
        channel: Optional[str] = None,
        x_studio_channel: Optional[str] = Header(None),
    ):
        ctx = _resolve_ctx(channel, x_studio_channel)
        _require_channel_license(ctx["channel_key"])
        r = req or ProjectCleanupDeadReq()
        return scp.cleanup_channel_dead_project_bindings(ctx, ma_ids=r.ma_ids)

    @app.post("/api/projects/add-manual")
    def api_projects_add_manual(req: ManualProjectReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        try:
            if ctx["channel_key"] == "padre_mx":
                slot = ctx["adas_engine"].cg_project_manager.add_manual_project(
                    req.acc_id, req.slot_num or req.tab_slot or 1, req.project_url, project_name=req.project_name or req.name or ""
                )
                return {"ok": True, "slot": slot}
            proj = ctx["adas_engine"].register_manual_cg_project(
                acc_id=req.acc_id, project_url=req.project_url, name=req.name or req.project_name or "", tab_slot=req.tab_slot
            )
            return {"ok": True, "project": proj, "summary": ctx["adas_engine"].get_cg_projects_summary()}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/projects/archive")
    def api_projects_archive(
        req: Optional[ArchiveProjectReq] = Body(default=None),
        ma_id: Optional[str] = None,
        channel: Optional[str] = None,
        x_studio_channel: Optional[str] = Header(None),
    ):
        ctx = _resolve_ctx(channel, x_studio_channel)
        if ctx["channel_key"] == "padre_mx":
            mid = ma_id or (req.ma_id if req else None) or ""
            ctx["adas_engine"].cg_project_manager.release_slot_by_ma_id(mid)
            return {"ok": True}
        if not req or not req.cg_project_id:
            raise HTTPException(status_code=400, detail="Thiếu cg_project_id.")
        res = ctx["adas_engine"].cg_project_manager.set_project_archived(req.cg_project_id, archived=req.archived)
        if res is None:
            raise HTTPException(status_code=404, detail="Không tìm thấy Project trong registry.")
        return {"ok": True, "project": res, "summary": ctx["adas_engine"].get_cg_projects_summary()}

    # --- Title Engine (Nhật + Mexico V5.2) ---
    @app.get("/api/title-engine/config")
    def api_te_get_cfg(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        return {"ok": True, "config": ctx["title_engine"].get_config()}

    @app.post("/api/title-engine/config")
    def api_te_save_cfg(req: TitleEngineConfigReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        updates = {k: v for k, v in req.model_dump().items() if v is not None}
        return {"ok": True, "config": ctx["title_engine"].save_config(updates)}

    @app.get("/api/title-engine/seeds")
    def api_te_seeds(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        return {"ok": True, **ctx["title_engine"].get_seed_catalog()}

    @app.post("/api/title-engine/seeds/shuffle")
    def api_te_shuffle(req: TitleShuffleSeedsReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        if ctx["channel_key"] == "padre_mx":
            return ctx["title_engine"].shuffle_keywords(seed_categories=req.seed_categories, limit=req.count)
        return ctx["title_engine"].shuffle_keywords(
            seed_categories=req.seed_categories, count=req.count, custom_keywords=req.custom_keywords, save=req.save
        )

    @app.get("/api/title-engine/seeds/preview-cards")
    def api_te_preview(count: int = 10, categories: Optional[str] = None, branch: Optional[str] = None, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        cat_list = [c.strip() for c in str(categories or "").split(",") if c.strip()] or None
        if ctx["channel_key"] == "padre_mx":
            return ctx["title_engine"].preview_story_cards(count=count, seed_categories=cat_list, branch=branch)
        return ctx["title_engine"].preview_story_cards(count=count, seed_categories=cat_list)

    @app.post("/api/title-engine/ensure-project")
    def api_te_ensure_proj(req: TitleEnsureProjectReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        _require_channel_license(ctx["channel_key"])
        try:
            return ctx["title_engine"].ensure_title_project(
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
    def api_te_sync_proj_archive(
        req: Optional[TitleEnsureProjectReq] = None,
        channel: Optional[str] = None,
        x_studio_channel: Optional[str] = Header(None),
    ):
        ctx = _resolve_ctx(channel, x_studio_channel)
        _require_channel_license(ctx["channel_key"])
        try:
            return ctx["title_engine"].sync_archive_to_title_project(
                acc_id=req.acc_id if req else None,
                project_name=req.project_name if req else None,
                force_new_project=bool(req.force_new) if req else False,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/title-engine/status")
    def api_te_status(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        return {"ok": True, **ctx["title_engine"].get_state()}

    @app.post("/api/title-engine/stop")
    def api_te_stop(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        ctx["title_engine"].stop()
        return {"ok": True}

    @app.post("/api/title-engine/research")
    def api_te_research(req: TitleResearchRunReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        _require_channel_license(ctx["channel_key"])
        try:
            return ctx["title_engine"].start_background_task("RESEARCH_ONLY", {k: v for k, v in req.model_dump().items() if v is not None})
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/title-engine/generate")
    def api_te_generate(req: TitleGenerate50Req, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        _require_channel_license(ctx["channel_key"])
        try:
            return ctx["title_engine"].start_background_task("GENERATE_50", {k: v for k, v in req.model_dump().items() if v is not None})
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/title-engine/check-dup")
    def api_te_check_dup(req: TitleCheckDupReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        _require_channel_license(ctx["channel_key"])
        try:
            return ctx["title_engine"].check_external_titles_sync(req.raw_text, dup_max=req.dup_max)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/title-engine/archive")
    def api_te_archive(
        status: Optional[str] = None,
        batch_id: Optional[str] = None,
        pillar: Optional[str] = None,
        search: Optional[str] = None,
        q: Optional[str] = None,
        limit: int = 300,
        channel: Optional[str] = None,
        x_studio_channel: Optional[str] = Header(None),
    ):
        ctx = _resolve_ctx(channel, x_studio_channel)
        te = ctx["title_engine"]
        if ctx["channel_key"] == "padre_mx":
            items = te.list_archive(status=status, batch_id=batch_id, q=q or search, limit=limit)
        else:
            items = te.list_archive(status=status, batch_id=batch_id, pillar=pillar, search=search or q, limit=limit)
        return {"ok": True, "items": items, "stats": te.get_archive_stats()}

    @app.post("/api/title-engine/sync-kho")
    def api_te_sync_kho(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        return {"ok": True, **ctx["title_engine"].sync_existing_projects_and_kho()}

    @app.post("/api/title-engine/import-archive")
    def api_te_import(req: TitleImportReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        try:
            return {"ok": True, **ctx["title_engine"].import_legacy_titles_text(req.raw_text, source_label=req.source_label)}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.delete("/api/title-engine/archive/{story_id}")
    def api_te_del(story_id: str, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        try:
            return {"ok": True, "item": ctx["title_engine"].delete_archive_item(story_id)}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/title-engine/batches")
    def api_te_batches(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        te = ctx["title_engine"]
        return {"ok": True, "batches": te.list_batches(), "batches_dir": str(te.batches_dir)}

    @app.get("/api/title-engine/batch/{batch_id}/file/{filename}")
    def api_te_batch_file(batch_id: str, filename: str, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        te = ctx["title_engine"]
        safe_b, safe_f = Path(batch_id).name, Path(filename).name
        target = te.batches_dir / safe_b / safe_f
        if safe_f == "12_STEP2_HANDOFF_PACK.csv":
            h_dir = te.batches_dir / safe_b / "12_STEP2_HANDOFF"
            csvs = sorted(h_dir.glob("*.csv")) if h_dir.exists() else []
            if csvs:
                target = csvs[0]
        if not target.exists():
            target2 = te.batches_dir / safe_b / "12_STEP2_HANDOFF" / safe_f
            if target2.exists():
                target = target2
            else:
                raise HTTPException(status_code=404, detail=f"Không tìm thấy file {safe_f} trong {safe_b}")
        return {"ok": True, "filename": safe_f, "content": target.read_text(encoding="utf-8", errors="ignore")}

    @app.post("/api/title-engine/push-to-outlines")
    def api_te_push(req: TitlePushOutlinesReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        if req.run_outlines_now:
            _require_channel_license(ctx["channel_key"])
        try:
            return ctx["title_engine"].push_titles_to_outlines(
                req.story_ids, run_outlines_now=req.run_outlines_now, ai_provider=req.ai_provider, preferred_acc_id=req.preferred_acc_id
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    # --- Stories V2 ---
    @app.post("/api/stories/generate")
    def api_stories_generate(req: GenerateStoriesReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        _require_channel_license(ctx["channel_key"])
        res = ctx["story_service"].generate_async(
            req.count, write_after=req.write_after,
            run_opts={"preferred_acc_id": req.preferred_acc_id, "auto_produce_video": False, "ai_provider": req.ai_provider or "chatgpt_web"},
        )
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res["message"])
        return res

    @app.post("/api/stories/measure-synopses")
    def api_stories_measure_synopses(req: MeasureStoriesReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        _require_channel_license(ctx["channel_key"])
        res = ctx["story_service"].measure_synopses_async(req.ma_ids, req.label)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res["message"])
        return res

    @app.post("/api/stories/measure")
    def api_stories_measure(req: MeasureStoriesReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        _require_channel_license(ctx["channel_key"])
        res = ctx["story_service"].measure_async(req.ma_ids, req.label)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res["message"])
        return res

    @app.get("/api/stories/status")
    def api_stories_status(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        ss = ctx["story_service"]
        return {"state": ss.get_state(), "history": ss.history.stats()}

    @app.post("/api/stories/stop")
    def api_stories_stop(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        ctx["story_service"].stop()
        return {"success": True}

    @app.post("/api/stories/export")
    def api_stories_export(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        ss = ctx["story_service"]
        out_path = ss.history.db_path.parent / f"lich_su_truyen_{time.strftime('%Y%m%d_%H%M%S')}.csv"
        rows = ss.history.export_csv(out_path)
        return {"success": True, "path": str(out_path), "rows": rows}

    # --- 9router & Check Trùng 3 Khung + Dàn Ý <= 30% ---
    @app.get("/api/nine-router/config")
    def api_nr_get(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        cfg = ctx["nr"].load_nine_router_config(ctx["base_dir"])
        if ctx["channel_key"] == "nhat_drama":
            return {"ok": True, "config": cfg}
        return cfg

    @app.post("/api/nine-router/config")
    def api_nr_save(req: NineRouterConfigReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        data = {k: v for k, v in req.model_dump().items() if v is not None and k != "prompt"}
        saved = ctx["nr"].save_nine_router_config(ctx["base_dir"], data)
        if ctx["channel_key"] == "nhat_drama":
            return {"ok": True, "config": saved}
        return saved

    @app.post("/api/nine-router/models")
    def api_nr_models(req: NineRouterConfigReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        nr_mod = ctx["nr"]
        try:
            cfg = nr_mod.load_nine_router_config(ctx["base_dir"])
            models = nr_mod.list_models(base_url=req.base_url or cfg["base_url"], api_key=req.api_key if req.api_key is not None else cfg.get("api_key", ""))
            return {"ok": True, "base_url": nr_mod.normalize_base_url(req.base_url or cfg["base_url"]), "models": models}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/nine-router/status")
    def api_nr_status(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        return ctx["nr"].get_rotator_status(ctx["base_dir"])

    @app.post("/api/nine-router/test")
    def api_nr_test(req: NineRouterConfigReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        nr_mod = ctx["nr"]
        try:
            cfg = nr_mod.load_nine_router_config(ctx["base_dir"])
            fset = getattr(req, "model_fields_set", set())
            eff_url = req.base_url if ("base_url" in fset and req.base_url) else cfg.get("base_url", req.base_url)
            eff_key = req.api_key if ("api_key" in fset and req.api_key is not None) else cfg.get("api_key", "")
            eff_model = req.model if ("model" in fset and req.model is not None) else cfg.get("model", "auto")
            return nr_mod.test_connection(
                eff_url,
                api_key=eff_key,
                model=eff_model,
                timeout_sec=float(req.timeout_sec or cfg.get("timeout_sec") or 35),
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/cluster/summary")
    def api_cluster_summary(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        try:
            ctx["sync_split"](ctx["cluster_service"].get_classify_output_dir(), ctx["adas_engine"].projects_dir)
        except Exception:
            pass
        summary = dict(ctx["cluster_service"].get_inventory_summary())
        try:
            dist_ov = svd.get_distribution_overview(ctx)
            summary["group_stats"] = dist_ov.get("group_stats") or svd.build_group_stats_summary(
                ctx,
                summary.get("latest_report"),
                summary.get("latest_outline_report"),
            )
            summary["distribution"] = dist_ov
        except Exception:
            pass
        return summary

    @app.post("/api/cluster/import-external")
    def api_cluster_import_external(req: ImportDirReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        src = (req.source_dir or "").strip() or _pick_folder_dialog("Chọn thư mục chứa kịch bản cũ / máy khác để nhập vào kho", str(base_dir))
        if not src:
            return {"cancelled": True, "imported_count": 0}
        try:
            res = ctx["import_ext"](src, ctx["adas_engine"].projects_dir)
            try:
                ctx["adas_engine"].restore_scripts_from_disk()
            except Exception:
                pass
            return {"cancelled": False, **res}
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    @app.post("/api/cluster/run")
    def api_cluster_run(req: ClusterRunReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        _require_channel_license(ctx["channel_key"])
        default_thr = 30.0
        thr = float(req.cluster_threshold if req.cluster_threshold is not None else default_thr)
        res = ctx["cluster_service"].start_check_and_classify_async(
            low_threshold=req.low_threshold,
            cluster_threshold=thr,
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
    def api_cluster_check_outlines(req: ClusterRunReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        _require_channel_license(ctx["channel_key"])
        eff_max = max(0, min(5000, int(req.max_scripts or 0)))
        if ctx["channel_key"] == "padre_mx":
            res = ctx["cluster_service"].start_check_outlines_async(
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
        else:
            res = ctx["cluster_service"].start_check_outlines_async(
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

    @app.post("/api/cluster/backtest")
    def api_cluster_backtest(
        kind: str = "outlines",
        min_positive_pct: float = 25.0,
        top_k: int = 16,
        prefilter_mode: str = "hybrid",
        channel: Optional[str] = None,
        x_studio_channel: Optional[str] = Header(None),
    ):
        ctx = _resolve_ctx(channel, x_studio_channel)
        _require_channel_license(ctx["channel_key"])
        return ctx["cluster_service"].run_backtest_prefilter(
            kind=kind,
            min_positive_pct=min_positive_pct,
            top_k=top_k,
            prefilter_mode=prefilter_mode,
        )

    @app.get("/api/cluster/outline-report")
    def api_cluster_outline_report(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        cs = ctx["cluster_service"]
        return {
            "outline_report": cs.get_latest_outline_report(),
            "outline_vs_script": cs.build_outline_vs_script_comparison(),
        }

    @app.get("/api/cluster/status")
    def api_cluster_status(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        return ctx["cluster_service"].get_state()

    @app.post("/api/cluster/stop")
    def api_cluster_stop(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        ctx["cluster_service"].stop()
        return {"success": True}

    @app.post("/api/cluster/set-dirs")
    def api_cluster_set_dirs(req: SetDirsReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        adas = ctx["adas_engine"]
        cs = ctx["cluster_service"]
        if req.browse_target == "projects":
            chosen = _pick_folder_dialog("Chọn thư mục Kho Kịch Bản Gốc", str(adas.projects_dir))
            if not chosen:
                return {"cancelled": True}
            adas.set_storage_paths(projects_dir=chosen)
        elif req.browse_target == "classify":
            chosen = _pick_folder_dialog("Chọn thư mục Xuất Phân Loại", str(cs.get_classify_output_dir()))
            if not chosen:
                return {"cancelled": True}
            cs.set_classify_output_dir(chosen)
        else:
            if req.projects_dir:
                adas.set_storage_paths(projects_dir=req.projects_dir)
            if req.classify_output_dir:
                cs.set_classify_output_dir(req.classify_output_dir)
        return {"cancelled": False, "projects_dir": str(adas.projects_dir), "classify_output_dir": str(cs.get_classify_output_dir())}

    @app.post("/api/cluster/open-dir")
    def api_cluster_open_dir(req: OpenDirReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        raw_path = "" if str(req.path or "").strip() in ("", "—", "-", "undefined", "null", "None") else str(req.path or "").strip()
        kind = str(req.kind or "").strip().lower()
        mid = str(req.ma_id or "").strip()
        cs = ctx["cluster_service"]
        adas = ctx["adas_engine"]
        te = ctx["title_engine"]
        cls_dir = cs.get_classify_output_dir().resolve()
        split_dir = (cls_dir / ctx["outline_split"]).resolve()
        sent_dir = (split_dir / ctx["outline_sent"]).resolve()
        proj_root = adas.projects_dir.resolve()
        batches_root = te.batches_dir.resolve()

        if raw_path:
            target = Path(raw_path).resolve()
            if not target.exists():
                cand_mid = mid or target.name
                if (sent_dir / cand_mid).exists():
                    target = (sent_dir / cand_mid).resolve()
                elif (proj_root / cand_mid).exists():
                    target = (proj_root / cand_mid).resolve()
        elif kind in ("projects", "kho"):
            target = proj_root
        elif kind == "project" and mid:
            target = (proj_root / Path(mid).name).resolve()
        elif kind == "classify":
            target = cls_dir
        elif kind == "outline_split":
            target = split_dir
        elif kind in ("sent", "outline_sent"):
            target = sent_dir
        elif kind == "batches":
            target = batches_root
        elif kind == "batch" and mid:
            target = (batches_root / Path(mid).name).resolve()
        elif mid:
            target = (proj_root / Path(mid).name).resolve()
        else:
            target = cls_dir

        if target.exists() and target.is_file():
            target = target.parent
        dist_roots: List[Path] = []
        try:
            st_dist = svd.load_distribution_state(ctx)
            for ch in st_dist.get("channels") or []:
                dist_roots.append(svd.resolve_channel_output_dir(ctx, ch))
        except Exception:
            dist_roots = []
        allowed_roots = (ctx["base_dir"].resolve(), proj_root, cls_dir, batches_root, *dist_roots)
        is_known = any(target == r or r in target.parents for r in allowed_roots)
        if not target.exists():
            if is_known or kind in ("projects", "kho", "classify", "outline_split", "outline_sent", "sent", "batches", "distribution"):
                target.mkdir(parents=True, exist_ok=True)
            else:
                raise HTTPException(status_code=404, detail=f"Thư mục không tồn tại: {target}")
        _open_folder_on_desktop(target, helper_dir)
        return {"ok": True, "success": True, "path": str(target)}

    # --- Bảng Thống Kê Nhóm & Phân Bổ Video Sang Nhiều Kênh ---
    @app.get("/api/distribution/state")
    def api_distribution_state(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        return svd.get_distribution_overview(ctx)

    @app.post("/api/distribution/config")
    def api_distribution_config(req: DistConfigReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        payload = [item.model_dump() if hasattr(item, "model_dump") else item.dict() for item in req.channels]
        svd.update_distribution_channels(ctx, payload)
        return {"ok": True, "overview": svd.get_distribution_overview(ctx)}

    @app.post("/api/distribution/browse-dir")
    def api_distribution_browse_dir(req: DistBrowseReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        init_dir = (req.initial_dir or "").strip() or str(ctx["cluster_service"].get_classify_output_dir())
        chosen = _pick_folder_dialog(req.title or "Chọn thư mục xuất kịch bản cho Kênh YouTube", init_dir)
        if not chosen:
            return {"cancelled": True, "path": ""}
        return {"cancelled": False, "path": chosen}

    @app.post("/api/distribution/preview")
    def api_distribution_preview(req: DistRunReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        try:
            return svd.plan_distribution(
                ctx,
                target_ids=req.target_ids,
                source_mode=req.source_mode,
                group_ids=req.group_ids,
                ma_ids=req.ma_ids,
                only_unassigned=req.only_unassigned,
                pick_strategy=req.pick_strategy,
                limit_per_channel=req.limit_per_channel,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    @app.post("/api/distribution/execute")
    def api_distribution_execute(req: DistRunReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        _require_channel_license(ctx["channel_key"])
        try:
            return svd.execute_distribution(
                ctx,
                target_ids=req.target_ids,
                source_mode=req.source_mode,
                group_ids=req.group_ids,
                ma_ids=req.ma_ids,
                only_unassigned=req.only_unassigned,
                pick_strategy=req.pick_strategy,
                limit_per_channel=req.limit_per_channel,
                copy_to_folders=req.copy_to_folders,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    @app.post("/api/distribution/unassign")
    def api_distribution_unassign(req: DistUnassignReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        return svd.unassign_scripts(
            ctx,
            ma_ids=req.ma_ids,
            target_id=req.target_id,
            delete_copied_files=req.delete_copied_files,
        )

    @app.post("/api/distribution/open-dir")
    def api_distribution_open_dir(req: DistOpenDirReq, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        state = svd.load_distribution_state(ctx)
        target: Optional[Path] = None
        if req.target_id:
            ch = next((c for c in state["channels"] if c["target_id"] == req.target_id), None)
            if ch:
                target = svd.resolve_channel_output_dir(ctx, ch)
        if target is None and req.path:
            target = Path(str(req.path).strip()).resolve()
        if target is None:
            target = (Path(ctx["cluster_service"].get_classify_output_dir()) / "PHAN_BO_KENH").resolve()
        target.mkdir(parents=True, exist_ok=True)
        _open_folder_on_desktop(target, helper_dir)
        return {"ok": True, "path": str(target)}

    # --- V5.2 Stats & Logs ---
    @app.get("/api/v52/stats")
    def api_v52_stats():
        v52_cfg = mx_v52.load_v52_axes_config(mx_root)
        res_file = mx_root / "lich_su_truyen" / "v52_reserved_concepts.json"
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
    def api_system_logs(limit: int = 120, channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        if ctx["channel_key"] == "padre_mx":
            return {"logs": mx_get_recent_logs(limit)}
        return {"logs": jp_logger.get_logs(limit=limit)}

    @app.post("/api/system/clear-logs")
    def api_system_clear_logs(channel: Optional[str] = None, x_studio_channel: Optional[str] = Header(None)):
        ctx = _resolve_ctx(channel, x_studio_channel)
        if ctx["channel_key"] == "padre_mx":
            mx_clear_logs()
            return {"ok": True, "success": True}
        jp_logger.clear_logs()
        return {"ok": True, "success": True}

    @app.websocket("/ws/status")
    async def ws_status(ws: WebSocket, channel: str = Query("nhat_drama")):
        ck = normalize_channel_key(channel, default="nhat_drama")
        ok, _, _ = license_mgr.verify_channel_access(ck)
        if not ok:
            await ws.close(code=1008)
            return
        await ws.accept()
        pair = (ws, ck)
        active_websockets.append(pair)
        try:
            ctx = _resolve_ctx(ck, None)
            await ws.send_json({"type": "hello", "channel": ck, "status": ctx["adas_engine"].get_state()})
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            if pair in active_websockets:
                active_websockets.remove(pair)

    ui_dir = frontend_dir / "ui"
    if ui_dir.exists():
        app.mount("/ui", StaticFiles(directory=str(ui_dir), html=True), name="channel_uis")
    if frontend_dir.exists():
        app.mount("/static", StaticFiles(directory=str(frontend_dir), html=True), name="frontend_static")
        app.mount("/", StaticFiles(directory=str(frontend_dir), html=True), name="frontend")

    return app
