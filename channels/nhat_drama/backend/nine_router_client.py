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

from shared.shared_dedup_funnel import (
    DEFAULT_BATCH_SIZE,
    DEFAULT_CORE_LOCK_PCT,
    DEFAULT_TOP_K,
    clamp_nine_router_extensions,
    parse_429_reset_seconds,
    resolve_retry_wait_or_fatal,
)
from .logger_service import log_info, log_warn

DEFAULT_NINE_ROUTER_CONFIG: Dict[str, Any] = {
    "base_url": "http://localhost:20128/v1",
    "api_key": "",
    "model": "",
    "workers": 4,
    "timeout_sec": 180,
    "provider_mode": "9router",
    "prefilter_mode": "hybrid",
    "top_k": DEFAULT_TOP_K,
    "batch_size": DEFAULT_BATCH_SIZE,
    "core_lock_pct": DEFAULT_CORE_LOCK_PCT,
}

_CONFIG_LOCK = threading.Lock()


class NineRouterError(RuntimeError):
    """Lỗi cấu hình hoặc gọi API 9router."""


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
    """Ưu tiên đưa các model Antigravity / Gemini / Claude lên đầu danh sách."""
    def _rank(m: str):
        low = m.lower()
        if low.startswith("ag/") or "antigravity" in low:
            return (0, low)
        if "gemini" in low:
            return (1, low)
        if "claude" in low:
            return (2, low)
        return (3, low)

    dedup = list(dict.fromkeys(str(m).strip() for m in models if str(m).strip()))
    dedup.sort(key=_rank)
    return dedup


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


def validate_nine_router_ready(root_dir: Path, override_cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = dict(load_nine_router_config(root_dir))
    if override_cfg:
        for k, v in override_cfg.items():
            if v is not None and v != "":
                cfg[k] = v
    cfg["base_url"] = normalize_base_url(cfg.get("base_url", ""))
    if not str(cfg.get("model") or "").strip():
        raise NineRouterError(
            "Chưa chọn Model Antigravity trên 9router. Hãy vào Tab 2 → khung 'API 9router (Antigravity)' → bấm 'Tải Model' và 'Lưu Cấu Hình'."
        )
    return cfg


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
    base_url = normalize_base_url(cfg.get("base_url", ""))
    api_key = str(cfg.get("api_key") or "").strip()
    model = str(cfg.get("model") or "").strip()
    timeout_sec = float(cfg.get("timeout_sec") or 180)
    if not model:
        raise NineRouterError(
            "Chưa cấu hình Model Antigravity cho 9router. Vui lòng mở Tab 2 → Tải Model 9router & Lưu trước khi chạy Check Trùng."
        )

    url = f"{base_url}/chat/completions"
    headers = _build_headers(api_key)
    messages: List[Dict[str, str]] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt})

    use_temp = True
    last_exc: Optional[Exception] = None
    for attempt in range(1, max(1, max_retries) + 1):
        if should_stop_cb and should_stop_cb():
            raise RuntimeError("Đã dừng theo yêu cầu người dùng.")
        payload: Dict[str, Any] = {"model": model, "messages": messages}
        if use_temp:
            payload["temperature"] = temperature
        try:
            resp = _http_json("POST", url, headers, payload=payload, timeout_sec=timeout_sec)
            text = _extract_message_text(resp)
            if not text.strip():
                raise NineRouterError(f"Model {model} trả về nội dung rỗng.")
            return text
        except NineRouterError as exc:
            last_exc = exc
            msg = str(exc)
            # Một số model reasoning trên router không nhận tham số temperature
            if use_temp and "HTTP 400" in msg and "temperature" in msg.lower():
                use_temp = False
                continue
            if "not allowed to use model" in msg.lower():
                raise NineRouterError(
                    f"API Key 9router chưa được cấp quyền dùng model '{model}' (HTTP 403). "
                    f"Hãy vào Dashboard 9router → mục Keys → Sửa Key → cấp quyền Allowed Models (hoặc chọn đúng Model/Combo được phép)."
                ) from exc
            if "HTTP 401" in msg or "HTTP 403" in msg:
                raise
            is_fatal, _, fatal_msg = resolve_retry_wait_or_fatal(msg, model, attempt)
            if is_fatal:
                raise NineRouterError(fatal_msg) from exc
        except Exception as exc:
            last_exc = exc
        log_warn("CLUSTER", f"[9router:{model}] Lần {attempt}/{max_retries} gặp lỗi: {last_exc}")
        if attempt < max_retries:
            _, wait_s, _ = resolve_retry_wait_or_fatal(str(last_exc or ""), model, attempt)
            for _ in range(wait_s * 2):
                if should_stop_cb and should_stop_cb():
                    raise RuntimeError("Đã dừng theo yêu cầu người dùng.")
                time.sleep(0.5)
    raise NineRouterError(f"Gọi 9router model '{model}' thất bại sau {max_retries} lần: {last_exc}")


def test_connection(
    base_url: str,
    api_key: str = "",
    model: str = "",
    timeout_sec: float = 35.0,
) -> Dict[str, Any]:
    norm_url = normalize_base_url(base_url)
    models = list_models(norm_url, api_key=api_key, timeout_sec=min(15.0, timeout_sec))
    chosen = str(model or "").strip() or (models[0] if models else "")
    reply = ""
    if chosen:
        reply = chat_completion(
            "Chỉ trả lời đúng 1 chữ: OK",
            config={"base_url": norm_url, "api_key": api_key, "model": chosen, "timeout_sec": timeout_sec},
            system_prompt="",
            temperature=0.0,
            max_retries=1,
        )
        log_info("CLUSTER", f"Kiểm tra kết nối 9router ({norm_url}, model={chosen}) thành công: {reply[:40]}")
    return {
        "ok": True,
        "base_url": norm_url,
        "models": models,
        "tested_model": chosen,
        "reply": reply,
        "message": (
            f"Kết nối 9router thành công ({len(models)} model). Model '{chosen}' phản hồi: {reply[:60]}"
            if chosen
            else (
                "Đã kết nối 9router (Key hợp lệ), nhưng API Key này đang có 0 model được phép dùng. "
                "Vào Dashboard 9router (http://localhost:20128) → mục Keys → bật Allowed Models cho Key này và kiểm tra Providers."
            )
        ),
    }
