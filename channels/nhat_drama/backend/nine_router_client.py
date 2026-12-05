"""
Client gọi API 9router (chuẩn OpenAI-compatible) để sử dụng các model Antigravity
cho toàn bộ khâu Check Trùng (rút trích D1–D10, so cặp Dàn Ý / Kịch Bản / Cổng 1 Tóm tắt).

Lưu ý: Module này CHỈ phục vụ khâu Check Trùng, không tham gia viết hoặc chấm điểm STEP 5 kịch bản.
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

_STUDIO_ROOT = Path(__file__).resolve().parents[3]
if str(_STUDIO_ROOT) not in sys.path:
    sys.path.insert(0, str(_STUDIO_ROOT))

from shared.shared_chatgpt_profiles import count_saved_chatgpt_profiles
from shared.shared_dedup_funnel import (
    DEFAULT_BATCH_SIZE,
    DEFAULT_CORE_LOCK_PCT,
    DEFAULT_MAX_CLUSTER_SIZE,
    DEFAULT_TOP_K,
    clamp_nine_router_extensions,
)
from shared.shared_model_rotator import (
    AUTO_MODEL_ID,
    AllNineRouterModelsExhaustedError,
    _resolve_model_for_read,
    execute_chat_completion_with_rotation,
    get_model_rotator,
    run_smart_connection_test,
    sort_models_smart,
    validate_smart_router_ready,
)
from .logger_service import log_info, log_warn

DEFAULT_NINE_ROUTER_CONFIG: Dict[str, Any] = {
    "base_url": "http://localhost:20128/v1",
    "api_key": "",
    "model": AUTO_MODEL_ID,
    "workers": 3,
    "timeout_sec": 180,
    "provider_mode": "9router",
    "prefilter_mode": "hybrid",
    "top_k": DEFAULT_TOP_K,
    "batch_size": DEFAULT_BATCH_SIZE,
    "core_lock_pct": DEFAULT_CORE_LOCK_PCT,
    "max_cluster_size": DEFAULT_MAX_CLUSTER_SIZE,
    "auto_rotate": True,
    "auto_fallback_web": True,
}

_CONFIG_LOCK = threading.Lock()


class NineRouterError(RuntimeError):
    """Lỗi cấu hình hoặc gọi API 9router."""


class NineRouterExhaustedError(NineRouterError, AllNineRouterModelsExhaustedError):
    """Phát ra khi tất cả model trên 9router tạm hết hạn mức/lỗi để tầng trên nối tiếp sang ChatGPT Web."""


def normalize_base_url(url: str) -> str:
    raw = str(url or "").strip().rstrip("/")
    if not raw:
        return DEFAULT_NINE_ROUTER_CONFIG["base_url"]
    if "://" not in raw:
        raw = f"http://{raw}"
    parsed = urllib.parse.urlparse(raw)
    path = (parsed.path or "").rstrip("/")
    if not path:
        path = "/v1"
        parsed = parsed._replace(path=path)
    return urllib.parse.urlunparse(parsed).rstrip("/")


def load_nine_router_config(root_dir: Path) -> Dict[str, Any]:
    cfg_path = Path(root_dir) / "config.json"
    out = dict(DEFAULT_NINE_ROUTER_CONFIG)
    if not cfg_path.exists():
        return out
    try:
        with _CONFIG_LOCK:
            data = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        nr = data.get("nine_router") if isinstance(data, dict) else None
        if isinstance(nr, dict):
            if nr.get("base_url"):
                out["base_url"] = normalize_base_url(str(nr["base_url"]))
            if "api_key" in nr:
                out["api_key"] = str(nr.get("api_key") or "").strip()
            if "model" in nr:
                out["model"] = str(nr.get("model") or "").strip()
            if nr.get("workers") is not None:
                try:
                    out["workers"] = max(1, min(16, int(nr["workers"])))
                except (TypeError, ValueError):
                    pass
            if nr.get("timeout_sec") is not None:
                try:
                    out["timeout_sec"] = max(30, min(600, int(nr["timeout_sec"])))
                except (TypeError, ValueError):
                    pass
            clamp_nine_router_extensions(out, nr)
            out["model"] = _resolve_model_for_read(out.get("model", ""), nr)
    except Exception:
        pass
    return out


def save_nine_router_config(root_dir: Path, updates: Dict[str, Any]) -> Dict[str, Any]:
    cfg_path = Path(root_dir) / "config.json"
    with _CONFIG_LOCK:
        data: Dict[str, Any] = {}
        if cfg_path.exists():
            try:
                loaded = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:
                data = {}
        cur = dict(DEFAULT_NINE_ROUTER_CONFIG)
        if isinstance(data.get("nine_router"), dict):
            cur.update(data["nine_router"])
        if "base_url" in updates and updates["base_url"] is not None:
            cur["base_url"] = normalize_base_url(str(updates["base_url"]))
        if "api_key" in updates and updates["api_key"] is not None:
            cur["api_key"] = str(updates["api_key"]).strip()
        if "model" in updates and updates["model"] is not None:
            cur["model"] = str(updates["model"]).strip()
        if "workers" in updates and updates["workers"] is not None:
            try:
                cur["workers"] = max(1, min(16, int(updates["workers"])))
            except (TypeError, ValueError):
                pass
        if "timeout_sec" in updates and updates["timeout_sec"] is not None:
            try:
                cur["timeout_sec"] = max(30, min(600, int(updates["timeout_sec"])))
            except (TypeError, ValueError):
                pass
        clamp_nine_router_extensions(cur, updates)
        data["nine_router"] = cur
        tmp = cfg_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(cfg_path)
    return cur


def _is_local_url(url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        return host in ("localhost", "127.0.0.1", "::1", "0.0.0.0")
    except Exception:
        return False


def _build_headers(api_key: str) -> Dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "AppVietKichBan-9Router/1.0",
    }
    tok = str(api_key or "").strip() or "9router-local"
    headers["Authorization"] = f"Bearer {tok}"
    return headers


def _parse_json_or_sse(raw: str) -> Dict[str, Any]:
    """Hỗ trợ cả JSON response chuẩn và SSE streaming (`data: {...}`) từ 9router (như ag/gemini-4-*)."""
    s = str(raw or "").strip()
    if not s:
        return {}
    if s.startswith("data:") or "\ndata:" in s or s.startswith("event:"):
        text_parts: List[str] = []
        last_obj: Optional[Dict[str, Any]] = None
        for ln in s.splitlines():
            line = ln.strip()
            if not line.startswith("data:"):
                continue
            payload_str = line[5:].strip()
            if not payload_str or payload_str == "[DONE]":
                continue
            try:
                obj = json.loads(payload_str)
            except Exception:
                continue
            last_obj = obj
            choices = obj.get("choices")
            if isinstance(choices, list) and choices:
                c0 = choices[0] or {}
                delta = c0.get("delta") or {}
                msg = c0.get("message") or {}
                chunk_txt = delta.get("content") or msg.get("content") or delta.get("text") or c0.get("text")
                if isinstance(chunk_txt, str) and chunk_txt:
                    text_parts.append(chunk_txt)
        if text_parts:
            return {"choices": [{"message": {"content": "".join(text_parts)}}]}
        if last_obj is not None:
            return last_obj
    return json.loads(s)


def _http_json(
    method: str,
    url: str,
    headers: Dict[str, str],
    payload: Optional[Dict[str, Any]] = None,
    timeout_sec: float = 60.0,
) -> Dict[str, Any]:
    data_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method.upper())
    opener = (
        urllib.request.build_opener(urllib.request.ProxyHandler({}))
        if _is_local_url(url)
        else urllib.request.build_opener()
    )
    try:
        with opener.open(req, timeout=timeout_sec) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        return _parse_json_or_sse(raw)
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")[:500]
        except Exception:
            pass
        raise NineRouterError(f"HTTP {exc.code} từ 9router ({url}): {body or exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise NineRouterError(f"Không kết nối được tới 9router ({url}): {exc.reason}") from exc
    except json.JSONDecodeError as exc:
        raise NineRouterError(f"9router trả về dữ liệu không phải JSON hợp lệ: {exc}") from exc


def _sort_models_priority(models: List[str]) -> List[str]:
    """Ưu tiên Combo -> Gemini Flash/Lite -> Codex GPT -> Gemini Pro/Antigravity -> Free OCs."""
    return sort_models_smart(models)


def list_models(base_url: str, api_key: str = "", timeout_sec: float = 15.0) -> List[str]:
    url = f"{normalize_base_url(base_url)}/models"
    obj = _http_json("GET", url, _build_headers(api_key), payload=None, timeout_sec=timeout_sec)
    raw_list = obj.get("data") if isinstance(obj, dict) else None
    if raw_list is None and isinstance(obj, dict):
        raw_list = obj.get("models")
    if raw_list is None and isinstance(obj, list):
        raw_list = obj
    ids: List[str] = []
    if isinstance(raw_list, list):
        for item in raw_list:
            if isinstance(item, dict):
                mid = item.get("id") or item.get("name") or item.get("model")
                if mid:
                    ids.append(str(mid))
            elif isinstance(item, str):
                ids.append(item)
    return _sort_models_priority(ids)


def _extract_message_text(resp_obj: Dict[str, Any]) -> str:
    choices = resp_obj.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0] or {}
        msg = first.get("message") or first.get("delta") or {}
        content = msg.get("content")
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            parts = []
            for part in content:
                if isinstance(part, dict):
                    if part.get("type") in (None, "text", "output_text") and part.get("text"):
                        parts.append(str(part["text"]))
                elif isinstance(part, str):
                    parts.append(part)
            text = "\n".join(parts)
        else:
            text = str(first.get("text") or "")
    elif isinstance(resp_obj.get("content"), list):
        text = "\n".join(str(p.get("text", "")) for p in resp_obj["content"] if isinstance(p, dict))
    else:
        text = str(resp_obj.get("output_text") or "")
    # Bỏ thẻ <think>...</think> nếu model reasoning xuất kèm suy nghĩ nội bộ
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    return text


def get_rotator_status(root_dir: Path) -> Dict[str, Any]:
    cfg = load_nine_router_config(root_dir)
    rot = get_model_rotator(cfg.get("base_url", ""), str(cfg.get("api_key") or ""))
    snap = rot.get_status_snapshot()
    snap["configured_model"] = cfg.get("model", AUTO_MODEL_ID)
    snap["auto_rotate"] = bool(cfg.get("auto_rotate", True))
    snap["auto_fallback_web"] = bool(cfg.get("auto_fallback_web", True))
    snap["saved_web_profiles"] = count_saved_chatgpt_profiles()
    return snap


def validate_nine_router_ready(root_dir: Path, override_cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = dict(load_nine_router_config(root_dir))
    if override_cfg:
        for k, v in override_cfg.items():
            if v is not None and v != "":
                cfg[k] = v
    return validate_smart_router_ready(
        cfg,
        normalize_base_url_fn=normalize_base_url,
        list_models_fn=list_models,
        http_post_fn=_http_json,
        extract_text_fn=_extract_message_text,
        build_headers_fn=_build_headers,
        error_cls=NineRouterError,
        count_web_profiles_fn=count_saved_chatgpt_profiles,
    )


def chat_completion(
    prompt: str,
    *,
    root_dir: Optional[Path] = None,
    config: Optional[Dict[str, Any]] = None,
    system_prompt: str = (
        "Bạn là chuyên gia phân tích cốt truyện Drama Nhật Bản và kiểm tra trùng lặp nội dung. "
        "Luôn tuân thủ đúng định dạng JSON được yêu cầu, không bịa chi tiết ngoài văn bản."
    ),
    temperature: float = 0.1,
    max_retries: int = 4,
    should_stop_cb: Optional[Callable[[], bool]] = None,
) -> str:
    cfg = dict(DEFAULT_NINE_ROUTER_CONFIG)
    if root_dir is not None:
        cfg.update(load_nine_router_config(root_dir))
    if config:
        for k, v in config.items():
            if v is not None and v != "":
                cfg[k] = v
    return execute_chat_completion_with_rotation(
        prompt,
        cfg=cfg,
        system_prompt=system_prompt,
        temperature=temperature,
        max_retries=max_retries,
        should_stop_cb=should_stop_cb,
        normalize_base_url_fn=normalize_base_url,
        build_headers_fn=_build_headers,
        http_json_fn=_http_json,
        extract_text_fn=_extract_message_text,
        list_models_fn=list_models,
        log_info_fn=log_info,
        log_warn_fn=log_warn,
        error_cls=NineRouterError,
        exhausted_cls=NineRouterExhaustedError,
    )


def test_connection(
    base_url: str,
    api_key: str = "",
    model: str = "",
    timeout_sec: float = 35.0,
) -> Dict[str, Any]:
    return run_smart_connection_test(
        base_url,
        api_key=api_key,
        model=model or AUTO_MODEL_ID,
        timeout_sec=timeout_sec,
        normalize_base_url_fn=normalize_base_url,
        list_models_fn=list_models,
        http_json_fn=_http_json,
        extract_text_fn=_extract_message_text,
        build_headers_fn=_build_headers,
        log_info_fn=log_info,
        error_cls=NineRouterError,
    )
