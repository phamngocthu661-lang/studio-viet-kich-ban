# -*- coding: utf-8 -*-
"""
Bộ chọn lọc & xoay vòng Model thông minh dùng chung (`nhat_drama` & `padre_mx`) cho 9router:
1. Hỗ trợ chế độ `model = "auto"`: tự quét `/v1/models`, xếp hạng ưu tiên nhóm model nhanh/nhiều quota
   (`Combo` -> `gemini/*flash-lite/3.6-flash` -> `cx/gpt-*` -> `ag/*` -> `oc/*`) và dò sống nhanh
   để tránh các model/provider đang chết (`403`, `404`, `502`, `429`).
2. Tự động xoay vòng (`auto_rotate`) ngay trong lúc chạy nếu model hiện tại chạm quota `429` / `403` /
   `502` / `503` / `timeout`, đặt cooldown theo thời gian reset thực tế và tự giảm nhiễu theo tiền tố
   khi cả cụm provider (VD `ag/`) đồng loạt lỗi.
3. Khi toàn bộ model trên 9router tạm hết quota, báo `AllNineRouterModelsExhaustedError` để tầng
   điều phối có thể tự động nối tiếp sang `5 Nick ChatGPT Web` mà không mất dữ liệu đã cache.
"""

from __future__ import annotations

import hashlib
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple, Type

from shared.shared_chatgpt_profiles import count_saved_chatgpt_profiles
from shared.shared_dedup_funnel import parse_429_reset_seconds, resolve_retry_wait_or_fatal

AUTO_MODEL_ID = "auto"
LEGACY_BROKEN_DEFAULT_MODELS: Set[str] = {
    "ag/gemini-4-hydrogen-medium",
    "gemini/gemini-3-flash-preview",
}

# Thứ tự điểm cộng ưu tiên cho những model đã kiểm chứng nhanh & ổn định JSON
_PREFERRED_FLASH_PATTERNS: Tuple[Tuple[str, int], ...] = (
    ("gemini-3.6-flash", 0),
    ("gemini-3.5-flash-lite", 1),
    ("gemini-3.1-flash-lite-preview", 2),
    ("gemini-2.5-flash-lite", 3),
    ("gemini-2.5-flash", 4),
)

_PREFERRED_CODEX_PATTERNS: Tuple[Tuple[str, int], ...] = (
    ("gpt-6-luna", 0),
    ("gpt-6.1-sol", 1),
    ("gpt-5.6-sol", 2),
    ("gpt-6-sol", 3),
    ("gpt-6.2-sol", 4),
    ("gpt-5.6-luna", 5),
    ("gpt-5.6-terra", 6),
    ("gpt-6-astra", 7),
)


class AllNineRouterModelsExhaustedError(RuntimeError):
    """Phát ra khi tất cả model khả dụng trên 9router đều đã hết hạn mức / tạm khóa."""


def is_auto_model(model: Optional[str]) -> bool:
    s = str(model or "").strip().lower()
    return s in ("", AUTO_MODEL_ID, "auto-rotate", "__auto__")


def model_prefix(model_id: str) -> str:
    s = str(model_id or "").strip()
    if "/" in s:
        return s.split("/", 1)[0].strip().lower()
    return "__combo__"


def score_model_priority(model_id: str) -> Tuple[int, int, str]:
    """
    Xếp hạng ưu tiên model để vừa nhanh, vừa chuẩn JSON, vừa ít đụng tường quota:
    - Tier 0: Combo do người dùng tạo trên 9router (ID không có dấu '/')
    - Tier 1: Gemini Flash / Flash-Lite (nhiều quota & tốc độ cao ~1–2s)
    - Tier 2: Codex (`cx/gpt-*`, thông minh & nhanh ~1.5–2.3s; đẩy `[1m]`/`review` xuống sau)
    - Tier 3: Gemini Pro/Hydrogen & Antigravity (`ag/*`, tránh `gemma` nếu có flash)
    - Tier 4: Nhóm free cộng đồng (`oc/*`, `mmf/*`, `gorouter/*`, khác)
    """
    raw = str(model_id or "").strip()
    low = raw.lower()
    if not raw or is_auto_model(raw):
        return (9, 99, low)

    if "/" not in raw:
        return (0, 0, low)

    if low.startswith("gemini/"):
        tail = low.split("/", 1)[1]
        if "gemma" in tail:
            return (3, 8, low)
        for pat, bonus in _PREFERRED_FLASH_PATTERNS:
            if pat == tail or pat in tail:
                return (1, bonus, low)
        # Các flash khác (trừ 3.7/3.8/3-flash-preview hay timeout/429 ở nhiều key)
        if "flash" in tail:
            if any(bad in tail for bad in ("3.7-flash", "3.8-flash", "3-flash-preview")):
                return (2, 8, low)
            return (1, 6, low)
        return (3, 3, low)

    if low.startswith("cx/"):
        tail = low.split("/", 1)[1]
        if "review" in tail or "[1m]" in tail:
            return (2, 20, low)
        for pat, bonus in _PREFERRED_CODEX_PATTERNS:
            if tail == pat:
                return (2, bonus, low)
        if tail.startswith("gpt-"):
            return (2, 12, low)
        return (2, 18, low)

    if low.startswith("ag/"):
        tail = low.split("/", 1)[1]
        if "flash" in tail:
            return (3, 0, low)
        if "gemini" in tail or "claude-sonnet" in tail:
            return (3, 1, low)
        return (3, 4, low)

    if low.startswith("oc/"):
        if "deepseek" in low or "mimo" in low:
            return (4, 0, low)
        return (4, 2, low)

    return (4, 5, low)


def sort_models_smart(models: Iterable[str]) -> List[str]:
    dedup = [str(m).strip() for m in models if str(m).strip() and not is_auto_model(str(m))]
    unique = list(dict.fromkeys(dedup))
    unique.sort(key=score_model_priority)
    return unique


def classify_model_error(err_msg: str) -> Tuple[str, float, bool]:
    """
    Phân tích thông báo lỗi HTTP / mạng từ 9router:
    Trả về `(error_kind, cooldown_seconds, is_model_specific)`.
    `is_model_specific=False` cho lỗi toàn cục như sai API Key (401) hoặc sập kết nối 9router.
    """
    msg = str(err_msg or "")
    low = msg.lower()

    # Mất kết nối tới server 9router
    if any(tok in low for tok in ("không kết nối được", "connection refused", "10061", "name resolution")):
        return ("connection_error", 10.0, False)

    # Sai API key toàn cục (phân biệt với "not allowed to use model" vốn là theo từng model)
    if "not allowed to use model" in low:
        return ("model_not_allowed", 3600.0, True)
    if "http 401" in low or "invalid api key" in low or "unauthorized" in low:
        return ("auth_global", 0.0, False)

    # Kiểm tra mã lỗi cụ thể trong thông báo 9router (lưu ý HTTP 503 thường bọc [429] hoặc [403] bên trong)
    reset_s = parse_429_reset_seconds(msg)
    if (
        "[429]" in low
        or "http 429" in low
        or "usage limit" in low
        or "exceeded your current quota" in low
        or "resource_exhausted" in low
        or "too many requests" in low
        or "rate limit" in low
    ):
        cd = max(60.0, min(7200.0, float(reset_s) + 5.0)) if reset_s is not None else 300.0
        return ("quota_429", cd, True)

    if "[403]" in low or "http 403" in low or "forbidden" in low:
        cd = max(300.0, min(3600.0, float(reset_s) + 10.0)) if reset_s is not None else 1800.0
        return ("forbidden_403", cd, True)

    if "[404]" in low or "http 404" in low or "not found" in low:
        return ("not_found_404", 3600.0, True)

    if "http 400" in low and "temperature" not in low:
        return ("bad_request_400", 900.0, True)

    if any(tok in low for tok in ("timed out", "timeout")):
        return ("timeout", 240.0, True)

    if any(tok in low for tok in ("http 502", "http 503", "http 500", "bad gateway", "trả về nội dung rỗng")):
        cd = max(120.0, float(reset_s) + 5.0) if reset_s is not None else 420.0
        return ("server_5xx", cd, True)

    return ("other", 180.0, True)


class ModelRotator:
    """Quản lý pool model sống, thời gian nghỉ (cooldown) và tự xoay vòng đa luồng cho 1 endpoint 9router."""

    def __init__(self, endpoint_key: str):
        self.endpoint_key = endpoint_key
        self._lock = threading.RLock()
        self._catalog: List[str] = []
        self._catalog_ts: float = 0.0
        self._cooldown_until: Dict[str, float] = {}
        self._cooldown_reason: Dict[str, str] = {}
        self._healthy_at: Dict[str, float] = {}
        self._latency_sec: Dict[str, float] = {}
        self._prefix_fail_streak: Dict[str, int] = {}
        self._prefix_soft_cool_until: Dict[str, float] = {}
        self._model_fail_streak: Dict[str, int] = {}
        self.active_model: str = ""
        self.last_rotation_note: str = ""

    def reset(self) -> None:
        with self._lock:
            self._catalog.clear()
            self._catalog_ts = 0.0
            self._cooldown_until.clear()
            self._cooldown_reason.clear()
            self._healthy_at.clear()
            self._latency_sec.clear()
            self._prefix_fail_streak.clear()
            self._prefix_soft_cool_until.clear()
            self._model_fail_streak.clear()
            self.active_model = ""
            self.last_rotation_note = ""

    def ensure_catalog(
        self,
        fetch_fn: Optional[Callable[[], List[str]]],
        *,
        force: bool = False,
        ttl_sec: float = 120.0,
    ) -> List[str]:
        now = time.time()
        with self._lock:
            if not force and self._catalog and (now - self._catalog_ts) < ttl_sec:
                return list(self._catalog)
        if fetch_fn is None:
            with self._lock:
                return list(self._catalog)
        try:
            fetched = fetch_fn() or []
            ranked = sort_models_smart(fetched)
            if ranked:
                with self._lock:
                    self._catalog = ranked
                    self._catalog_ts = time.time()
                    return list(self._catalog)
        except Exception:
            pass
        with self._lock:
            return list(self._catalog)

    def _is_model_cooled_unlocked(self, model: str, now: float) -> bool:
        until = self._cooldown_until.get(model, 0.0)
        if until > now:
            return True
        if until:
            self._cooldown_until.pop(model, None)
            self._cooldown_reason.pop(model, None)
        pref = model_prefix(model)
        p_until = self._prefix_soft_cool_until.get(pref, 0.0)
        if p_until > now and self._healthy_at.get(model, 0.0) <= 0.0:
            return True
        if p_until and p_until <= now:
            self._prefix_soft_cool_until.pop(pref, None)
        return False

    def record_success(self, model: str, latency_sec: float = 0.0, *, prev_failed: str = "") -> None:
        now = time.time()
        with self._lock:
            self._cooldown_until.pop(model, None)
            self._cooldown_reason.pop(model, None)
            self._model_fail_streak.pop(model, None)
            self._healthy_at[model] = now
            if latency_sec > 0:
                prev_lat = self._latency_sec.get(model)
                self._latency_sec[model] = (
                    round(0.6 * prev_lat + 0.4 * latency_sec, 3) if prev_lat is not None else round(latency_sec, 3)
                )
            pref = model_prefix(model)
            self._prefix_fail_streak[pref] = 0
            self._prefix_soft_cool_until.pop(pref, None)
            if prev_failed and prev_failed != model:
                self.last_rotation_note = f"Xoay từ {prev_failed} -> {model}"
            elif self.active_model and self.active_model != model:
                self.last_rotation_note = f"Đang dùng {model}"
            if (
                not self.active_model
                or prev_failed
                or self._is_model_cooled_unlocked(self.active_model, now)
                or score_model_priority(model) <= score_model_priority(self.active_model)
            ):
                self.active_model = model

    def record_failure(self, model: str, err_msg: str) -> Tuple[str, float, bool]:
        kind, cd_sec, is_model_spec = classify_model_error(err_msg)
        if not is_model_spec:
            return kind, cd_sec, is_model_spec
        now = time.time()
        with self._lock:
            m_streak = self._model_fail_streak.get(model, 0) + 1
            self._model_fail_streak[model] = m_streak
            if kind == "quota_429" and m_streak >= 2:
                # Tăng dần thời gian nghỉ khi model hết hạn mức liên tiếp (5p -> 10p -> 20p -> 30p)
                # tránh cứ mỗi 5 phút lại mất ~30s thử lại chùm model đã cạn quota trong batch dài.
                cd_sec = min(1800.0, cd_sec * (2 ** min(m_streak - 1, 3)))
            self._cooldown_until[model] = now + cd_sec
            self._cooldown_reason[model] = f"{kind} ({int(round(cd_sec))}s)"
            self._healthy_at.pop(model, None)
            pref = model_prefix(model)
            # Nếu cả cụm provider như ag/ hoặc oc/ lỗi liên tiếp >= 3 model khác nhau thì tạm ẩn cụm đó 180s
            streak = self._prefix_fail_streak.get(pref, 0) + 1
            self._prefix_fail_streak[pref] = streak
            if pref not in ("__combo__",) and streak >= 3:
                has_healthy_in_pref = any(
                    model_prefix(m) == pref and self._healthy_at.get(m, 0.0) > 0.0 for m in self._healthy_at
                )
                if not has_healthy_in_pref:
                    self._prefix_soft_cool_until[pref] = now + 180.0
            if self.active_model == model:
                self.active_model = ""
            self.last_rotation_note = f"{model} tạm nghỉ ({kind})"
        return kind, cd_sec, is_model_spec

    def pick_candidate_sequence(
        self,
        fetch_fn: Optional[Callable[[], List[str]]] = None,
        *,
        preferred: str = "",
        allow_fetch: bool = True,
        exclude: Optional[Set[str]] = None,
    ) -> List[str]:
        now = time.time()
        excl = exclude or set()
        catalog = self.ensure_catalog(fetch_fn if allow_fetch else None, force=False)
        with self._lock:
            pool: List[str] = list(catalog)
            pref_clean = str(preferred or "").strip()
            if pref_clean and not is_auto_model(pref_clean) and pref_clean not in pool:
                pool.insert(0, pref_clean)

            # Tách nhóm đã xác minh sống, nhóm chưa thử theo độ ưu tiên, bỏ model đang cooldown
            verified_ok: List[str] = []
            untested_ok: List[str] = []
            for m in pool:
                if m in excl:
                    continue
                if self._is_model_cooled_unlocked(m, now):
                    continue
                if self._healthy_at.get(m, 0.0) > 0:
                    verified_ok.append(m)
                else:
                    untested_ok.append(m)

            verified_ok.sort(key=lambda m: (score_model_priority(m), self._latency_sec.get(m, 9.9)))
            untested_ok.sort(key=score_model_priority)

            ordered: List[str] = []
            if pref_clean and not is_auto_model(pref_clean) and pref_clean not in excl and not self._is_model_cooled_unlocked(pref_clean, now):
                ordered.append(pref_clean)
            for m in verified_ok + untested_ok:
                if m not in ordered:
                    ordered.append(m)
            return ordered

    def shortest_quota_wait_seconds(self) -> Optional[float]:
        now = time.time()
        with self._lock:
            waits = [
                max(0.0, until - now)
                for m, until in self._cooldown_until.items()
                if until > now and "quota_429" in self._cooldown_reason.get(m, "")
            ]
            return min(waits) if waits else None

    def probe_healthy_models(
        self,
        fetch_fn: Callable[[], List[str]],
        probe_call_fn: Callable[[str, float], float],
        *,
        preferred: str = "",
        max_probes: int = 18,
        min_healthy: int = 4,
        wave_size: int = 6,
        timeout_sec: float = 10.0,
        force_refresh: bool = False,
        should_stop_cb: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """
        Dò sống song song theo từng lớp ưu tiên:
        - Nếu lớp đầu (VD Gemini Flash + Codex) đã cho đủ >= `min_healthy` model sống, dừng dò ngay (~1–2s),
          không tốn request vô ích vào 40+ model `ag/` hay `oc/` đang lỗi!
        """
        catalog = self.ensure_catalog(fetch_fn, force=force_refresh)
        now = time.time()
        with self._lock:
            if not force_refresh:
                fresh_ok = [
                    m
                    for m in catalog
                    if (now - self._healthy_at.get(m, 0.0)) < 120.0
                    and not self._is_model_cooled_unlocked(m, now)
                ]
                if len(fresh_ok) >= min(min_healthy, max(1, len(catalog))):
                    fresh_ok.sort(key=lambda m: (score_model_priority(m), self._latency_sec.get(m, 9.9)))
                    if fresh_ok and not self.active_model:
                        self.active_model = fresh_ok[0]
                    return self.get_status_snapshot(catalog)

        candidates = self.pick_candidate_sequence(fetch_fn, preferred=preferred, allow_fetch=False)
        to_probe = candidates[: max(1, max_probes)]
        probed_count = 0

        for idx in range(0, len(to_probe), max(2, wave_size)):
            if should_stop_cb and should_stop_cb():
                break
            wave: List[str] = []
            with self._lock:
                cur_t = time.time()
                for m in to_probe[idx : idx + max(2, wave_size)]:
                    if not self._is_model_cooled_unlocked(m, cur_t):
                        wave.append(m)
            if not wave:
                continue

            with ThreadPoolExecutor(max_workers=min(6, len(wave))) as ex:
                fut_map = {ex.submit(probe_call_fn, m, timeout_sec): m for m in wave}
                for fut in as_completed(fut_map):
                    m = fut_map[fut]
                    probed_count += 1
                    try:
                        lat = float(fut.result())
                        self.record_success(m, latency_sec=lat)
                    except Exception as exc:
                        kind, _, is_spec = self.record_failure(m, str(exc))
                        if not is_spec and kind in ("auth_global", "connection_error"):
                            raise

            with self._lock:
                cur_t = time.time()
                healthy_now = [
                    m
                    for m in self._healthy_at
                    if (cur_t - self._healthy_at.get(m, 0.0)) < 300.0
                    and not self._is_model_cooled_unlocked(m, cur_t)
                ]
                if len(healthy_now) >= min_healthy:
                    break

        snap = self.get_status_snapshot(catalog)
        if snap["healthy_models"]:
            best = preferred if (preferred and preferred in snap["healthy_models"]) else snap["healthy_models"][0]
            with self._lock:
                self.active_model = best
            snap["active_model"] = best
        snap["probed_count"] = probed_count
        return snap

    def get_status_snapshot(self, catalog: Optional[List[str]] = None) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            cat = list(catalog if catalog is not None else self._catalog)
            healthy: List[Dict[str, Any]] = []
            for m, ts in self._healthy_at.items():
                if (now - ts) < 900.0 and not self._is_model_cooled_unlocked(m, now):
                    healthy.append({"model": m, "latency_sec": self._latency_sec.get(m, 0.0)})
            healthy.sort(key=lambda x: (score_model_priority(x["model"]), x["latency_sec"]))
            cooled: List[Dict[str, Any]] = []
            for m, until in sorted(self._cooldown_until.items(), key=lambda x: x[1]):
                if until > now:
                    cooled.append(
                        {
                            "model": m,
                            "remaining_sec": int(round(until - now)),
                            "reason": self._cooldown_reason.get(m, ""),
                        }
                    )
            active = self.active_model or (healthy[0]["model"] if healthy else "")
            return {
                "active_model": active,
                "healthy_models": [x["model"] for x in healthy],
                "healthy_details": healthy,
                "cooled_models": cooled[:20],
                "cooled_count": len(cooled),
                "total_catalog": len(cat),
                "last_rotation_note": self.last_rotation_note,
            }


_ROTATORS_LOCK = threading.Lock()
_ROTATORS: Dict[str, ModelRotator] = {}


def get_model_rotator(base_url: str, api_key: str = "") -> ModelRotator:
    norm = str(base_url or "").strip().rstrip("/").lower()
    khash = hashlib.sha256(str(api_key or "").strip().encode("utf-8")).hexdigest()[:12]
    key = f"{norm}|{khash}"
    with _ROTATORS_LOCK:
        rot = _ROTATORS.get(key)
        if rot is None:
            rot = ModelRotator(key)
            _ROTATORS[key] = rot
        return rot


def can_auto_fallback_to_chatgpt_web(cfg: Optional[Dict[str, Any]] = None) -> bool:
    """Kiểm tra có được phép và có sẵn hồ sơ 5 Nick ChatGPT Web để nối tiếp tự động khi 9router hết quota không."""
    if isinstance(cfg, dict) and cfg.get("auto_fallback_web") is False:
        return False
    try:
        return count_saved_chatgpt_profiles() > 0
    except Exception:
        return False


def format_active_engine_label(
    nr_mod: Any,
    root_dir: Any,
    story_service: Any,
    use_nine_router: bool,
) -> Tuple[str, str]:
    """Trả về `(provider_key, mô_tả_hiển_thị)` phản ánh đúng model đang chạy hoặc nhánh tự nối ChatGPT Web."""
    switched = bool(getattr(story_service, "_auto_switched_to_web", False))
    if not use_nine_router or switched:
        lbl = "5 Nick ChatGPT Web (Tự nối từ 9router)" if switched else "5 Nick ChatGPT Web"
        return ("chatgpt_web", lbl)
    try:
        st = nr_mod.get_rotator_status(root_dir)
        active = str(st.get("active_model") or st.get("configured_model") or "auto")
        healthy_cnt = len(st.get("healthy_models") or [])
        extra = f" · {healthy_cnt} dự phòng" if healthy_cnt > 1 else ""
        return ("9router", f"9router [{active}{extra}]")
    except Exception:
        return ("9router", "9router")


def format_progress_eta(done: int, total: int, elapsed_sec: float) -> str:
    """Định dạng phần trăm hoàn thành và ước tính thời gian còn lại (ETA) cho thanh tiến độ."""
    if done <= 0 or total <= done or elapsed_sec < 2.0:
        return ""
    rem_sec = max(1, int(round((elapsed_sec / done) * (total - done))))
    mins, secs = divmod(rem_sec, 60)
    return f" · còn ~{mins}p{secs:02d}s" if mins >= 1 else f" · còn ~{secs}s"


def clear_all_model_rotators() -> None:
    with _ROTATORS_LOCK:
        _ROTATORS.clear()


def _resolve_model_for_read(raw_model: str, nr_dict: Optional[Dict[str, Any]]) -> str:
    """Chuyển nâng cấp mềm model mặc định lỗi thời sang 'auto' nếu người dùng chưa khóa thủ công."""
    clean = str(raw_model or "").strip()
    if not clean:
        return AUTO_MODEL_ID
    if isinstance(nr_dict, dict) and clean in LEGACY_BROKEN_DEFAULT_MODELS and "auto_rotate" not in nr_dict:
        return AUTO_MODEL_ID
    return clean


def resolve_effective_model_setting(cfg: Dict[str, Any]) -> Tuple[str, bool, bool]:
    model_val = str(cfg.get("model") or "").strip() or AUTO_MODEL_ID
    auto_rot = bool(cfg.get("auto_rotate", True))
    auto_web = bool(cfg.get("auto_fallback_web", True))
    if is_auto_model(model_val):
        auto_rot = True
    return model_val, auto_rot, auto_web


def validate_smart_router_ready(
    cfg: Dict[str, Any],
    *,
    normalize_base_url_fn: Callable[[str], str],
    list_models_fn: Callable[..., List[str]],
    http_post_fn: Callable[..., Dict[str, Any]],
    extract_text_fn: Callable[[Dict[str, Any]], str],
    build_headers_fn: Callable[[str], Dict[str, str]],
    error_cls: Type[Exception],
    count_web_profiles_fn: Optional[Callable[[], int]] = None,
) -> Dict[str, Any]:
    """
    Kiểm tra 9router sẵn sàng trước khi chạy hàng loạt:
    - Ở chế độ `auto` hoặc `auto_rotate=True`: dò nhanh tối đa vài model đầu bảng để tìm model sống ngay lập tức.
    - Nếu toàn bộ model 9router đang lỗi nhưng có `auto_fallback_web=True` & đã đăng nhập ChatGPT Web,
      vẫn cho đi tiếp để tầng `_ask` tự nối sang 5 Nick ChatGPT Web.
    """
    out = dict(cfg)
    out["base_url"] = normalize_base_url_fn(out.get("base_url", ""))
    model_val, auto_rot, auto_web = resolve_effective_model_setting(out)
    out["model"] = model_val
    out["auto_rotate"] = auto_rot
    out["auto_fallback_web"] = auto_web

    if not auto_rot and is_auto_model(model_val):
        raise error_cls(
            "Chưa chọn Model trên 9router. Hãy bật 'Tự động chọn & xoay model' hoặc bấm 'Tải Model' rồi 'Lưu Cấu Hình'."
        )

    if is_auto_model(model_val):
        base_url = out["base_url"]
        api_key = str(out.get("api_key") or "").strip()
        rot = get_model_rotator(base_url, api_key)
        headers = build_headers_fn(api_key)
        url = f"{base_url}/chat/completions"

        def _fetch() -> List[str]:
            return list_models_fn(base_url, api_key=api_key, timeout_sec=12.0)

        def _probe(mid: str, tout: float) -> float:
            t0 = time.time()
            resp = http_post_fn(
                "POST",
                url,
                headers,
                payload={
                    "model": mid,
                    "messages": [{"role": "user", "content": "OK"}],
                    "temperature": 0.0,
                },
                timeout_sec=tout,
            )
            txt = extract_text_fn(resp)
            if not str(txt or "").strip():
                raise error_cls(f"Model {mid} trả về rỗng.")
            return time.time() - t0

        try:
            snap = rot.probe_healthy_models(_fetch, _probe, max_probes=12, min_healthy=3, timeout_sec=10.0)
            if snap.get("active_model"):
                out["resolved_active_model"] = snap["active_model"]
                return out
        except Exception as exc:
            if count_web_profiles_fn and auto_web and count_web_profiles_fn() > 0:
                out["resolved_active_model"] = ""
                return out
            raise error_cls(str(exc)) from exc

        if not snap.get("total_catalog"):
            if count_web_profiles_fn and auto_web and count_web_profiles_fn() > 0:
                return out
            raise error_cls(
                f"Không tải được danh sách model từ 9router ({base_url}). Kiểm tra xem 9router đã bật chưa hoặc bật '5 Nick ChatGPT Web'."
            )
    return out


def execute_chat_completion_with_rotation(
    prompt: str,
    *,
    cfg: Dict[str, Any],
    system_prompt: str,
    temperature: float,
    max_retries: int,
    should_stop_cb: Optional[Callable[[], bool]],
    normalize_base_url_fn: Callable[[str], str],
    build_headers_fn: Callable[[str], Dict[str, str]],
    http_json_fn: Callable[..., Dict[str, Any]],
    extract_text_fn: Callable[[Dict[str, Any]], str],
    list_models_fn: Callable[..., List[str]],
    log_info_fn: Callable[[str, str], None],
    log_warn_fn: Callable[[str, str], None],
    error_cls: Type[Exception],
    exhausted_cls: Type[Exception],
) -> str:
    base_url = normalize_base_url_fn(cfg.get("base_url", ""))
    api_key = str(cfg.get("api_key") or "").strip()
    timeout_sec = float(cfg.get("timeout_sec") or 180)
    model_val, auto_rot, _ = resolve_effective_model_setting(cfg)

    url = f"{base_url}/chat/completions"
    headers = build_headers_fn(api_key)
    messages: List[Dict[str, str]] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt})

    # Nhánh khóa cứng đúng 1 model duy nhất (auto_rotate=False)
    if not auto_rot:
        if is_auto_model(model_val):
            raise error_cls(
                "Chưa cấu hình Model cho 9router. Vui lòng chọn Model hoặc bật chế độ Tự động xoay model."
            )
        use_temp = True
        last_exc: Optional[Exception] = None
        for attempt in range(1, max(1, max_retries) + 1):
            if should_stop_cb and should_stop_cb():
                raise RuntimeError("Đã dừng theo yêu cầu người dùng.")
            payload: Dict[str, Any] = {"model": model_val, "messages": messages}
            if use_temp:
                payload["temperature"] = temperature
            try:
                resp = http_json_fn("POST", url, headers, payload=payload, timeout_sec=timeout_sec)
                text = extract_text_fn(resp)
                if not text.strip():
                    raise error_cls(f"Model {model_val} trả về nội dung rỗng.")
                return text
            except Exception as exc:
                last_exc = exc
                msg = str(exc)
                if use_temp and "HTTP 400" in msg and "temperature" in msg.lower():
                    use_temp = False
                    continue
                if "not allowed to use model" in msg.lower():
                    raise error_cls(
                        f"API Key 9router chưa được cấp quyền dùng model '{model_val}' (HTTP 403)."
                    ) from exc
                if "HTTP 401" in msg or "HTTP 403" in msg:
                    raise
                is_fatal, _, fatal_msg = resolve_retry_wait_or_fatal(msg, model_val, attempt)
                if is_fatal:
                    raise exhausted_cls(fatal_msg) from exc
            log_warn_fn("CLUSTER", f"[9router:{model_val}] Lần {attempt}/{max_retries} gặp lỗi: {last_exc}")
            if attempt < max_retries:
                _, wait_s, _ = resolve_retry_wait_or_fatal(str(last_exc or ""), model_val, attempt)
                for _ in range(wait_s * 2):
                    if should_stop_cb and should_stop_cb():
                        raise RuntimeError("Đã dừng theo yêu cầu người dùng.")
                    time.sleep(0.5)
        raise error_cls(f"Gọi 9router model '{model_val}' thất bại sau {max_retries} lần: {last_exc}")

    # Nhánh Thông Minh: Tự chọn model sống & tự xoay vòng không gián đoạn khi lỗi/hết quota
    rot = get_model_rotator(base_url, api_key)

    def _fetch_catalog() -> List[str]:
        return list_models_fn(base_url, api_key=api_key, timeout_sec=min(12.0, timeout_sec))

    # Nếu đang để "auto" và chưa probe pool -> dò nhanh lớp ưu tiên đầu (~1–2s) để tránh model chết (VD ag/ 403)
    if is_auto_model(model_val):
        snap_now = rot.get_status_snapshot()
        if not snap_now["healthy_models"]:
            def _micro_probe(mid: str, tout: float) -> float:
                t0_p = time.time()
                resp_p = http_json_fn(
                    "POST",
                    url,
                    headers,
                    payload={
                        "model": mid,
                        "messages": [{"role": "user", "content": "OK"}],
                        "temperature": 0.0,
                    },
                    timeout_sec=tout,
                )
                if not extract_text_fn(resp_p).strip():
                    raise error_cls(f"Model {mid} rỗng")
                return time.time() - t0_p

            try:
                rot.probe_healthy_models(
                    _fetch_catalog,
                    _micro_probe,
                    max_probes=12,
                    min_healthy=3,
                    timeout_sec=10.0,
                    should_stop_cb=should_stop_cb,
                )
            except Exception as exc:
                kind, _, is_spec = classify_model_error(str(exc))
                if not is_spec:
                    raise error_cls(str(exc)) from exc

    preferred = "" if is_auto_model(model_val) else model_val
    tried: Set[str] = set()
    first_failed = ""
    last_err: Optional[Exception] = None
    allow_fetch_now = is_auto_model(model_val)
    short_wait_used = False

    max_switches = 24
    for _step in range(max_switches):
        if should_stop_cb and should_stop_cb():
            raise RuntimeError("Đã dừng theo yêu cầu người dùng.")
        candidates = rot.pick_candidate_sequence(
            _fetch_catalog,
            preferred=preferred,
            allow_fetch=allow_fetch_now,
            exclude=tried,
        )
        allow_fetch_now = True

        if not candidates:
            if not short_wait_used:
                min_w = rot.shortest_quota_wait_seconds()
                if min_w is not None and min_w <= 35.0:
                    short_wait_used = True
                    wait_sec = max(2, int(math.ceil(min_w)) + 1)
                    log_warn_fn("CLUSTER", f"⏳ Toàn bộ model đang tạm nghỉ ngắn, chờ {wait_sec}s rồi tự nối tiếp...")
                    for _ in range(wait_sec * 2):
                        if should_stop_cb and should_stop_cb():
                            raise RuntimeError("Đã dừng theo yêu cầu người dùng.")
                        time.sleep(0.5)
                    tried.clear()
                    continue
            break

        cand = candidates[0]
        tried.add(cand)
        use_temp = True
        for _temp_try in range(2):
            if should_stop_cb and should_stop_cb():
                raise RuntimeError("Đã dừng theo yêu cầu người dùng.")
            payload = {"model": cand, "messages": messages}
            if use_temp:
                payload["temperature"] = temperature
            t0 = time.time()
            try:
                resp = http_json_fn("POST", url, headers, payload=payload, timeout_sec=timeout_sec)
                text = extract_text_fn(resp)
                if not text.strip():
                    raise error_cls(f"Model {cand} trả về nội dung rỗng.")
                rot.record_success(cand, time.time() - t0, prev_failed=first_failed)
                if first_failed and first_failed != cand:
                    log_info_fn("CLUSTER", f"🔄 Tự động xoay model thành công: '{first_failed}' -> '{cand}'")
                return text
            except Exception as exc:
                last_err = exc
                msg = str(exc)
                if use_temp and "HTTP 400" in msg and "temperature" in msg.lower():
                    use_temp = False
                    continue
                kind, cd_sec, is_spec = rot.record_failure(cand, msg)
                if not is_spec:
                    raise error_cls(msg) from exc
                if not first_failed:
                    first_failed = cand
                log_warn_fn(
                    "CLUSTER",
                    f"🔄 Model '{cand}' gặp {kind} (nghỉ ~{int(round(cd_sec))}s) -> xoay sang model dự phòng...",
                )
                break

    snap_end = rot.get_status_snapshot()
    tried_lbl = ", ".join(list(tried)[:5]) or model_val
    raise exhausted_cls(
        f"Tất cả model khả dụng trên 9router ({tried_lbl}...) đều đang tạm hết hạn mức hoặc lỗi ({last_err}). "
        f"Tổng model đang cooldown: {snap_end.get('cooled_count', len(tried))}. "
        f"Hệ thống sẽ tự chuyển sang 5 Nick ChatGPT Web (nếu đã đăng nhập sẵn) hoặc giữ cache để bạn nối tiếp ngay."
    )


def run_smart_connection_test(
    base_url: str,
    api_key: str = "",
    model: str = "auto",
    timeout_sec: float = 35.0,
    *,
    normalize_base_url_fn: Callable[[str], str],
    list_models_fn: Callable[..., List[str]],
    http_json_fn: Callable[..., Dict[str, Any]],
    extract_text_fn: Callable[[Dict[str, Any]], str],
    build_headers_fn: Callable[[str], Dict[str, str]],
    log_info_fn: Callable[[str, str], None],
    error_cls: Type[Exception],
) -> Dict[str, Any]:
    norm_url = normalize_base_url_fn(base_url)
    rot = get_model_rotator(norm_url, api_key)
    models = list_models_fn(norm_url, api_key=api_key, timeout_sec=min(15.0, timeout_sec))
    headers = build_headers_fn(api_key)
    url = f"{norm_url}/chat/completions"

    def _fetch() -> List[str]:
        return models

    def _probe(mid: str, tout: float) -> float:
        t0 = time.time()
        resp = http_json_fn(
            "POST",
            url,
            headers,
            payload={"model": mid, "messages": [{"role": "user", "content": "OK"}], "temperature": 0.0},
            timeout_sec=tout,
        )
        if not extract_text_fn(resp).strip():
            raise error_cls(f"Model {mid} rỗng")
        return time.time() - t0

    preferred = "" if is_auto_model(model) else str(model or "").strip()
    snap = rot.probe_healthy_models(
        _fetch,
        _probe,
        preferred=preferred,
        max_probes=14,
        min_healthy=4,
        timeout_sec=min(12.0, timeout_sec),
        force_refresh=True,
    )
    healthy = snap.get("healthy_details") or []
    active = snap.get("active_model") or (healthy[0]["model"] if healthy else "")
    cooled = snap.get("cooled_models") or []
    if active:
        log_info_fn("CLUSTER", f"Kiểm tra kết nối 9router ({norm_url}) thành công: active={active}, healthy={len(healthy)}")
        top_txt = ", ".join(f"{h['model']} ({h['latency_sec']}s)" for h in healthy[:4])
        msg = (
            f"Kết nối 9router thành công ({len(models)} model trong kho, dò thấy {len(healthy)} model ĐANG SỐNG).\n"
            f"• Ưu tiên chạy chính: {active}\n"
            f"• Danh sách sẵn sàng xoay vòng: {top_txt}"
        )
        if cooled:
            msg += f"\n• Đã tự loại trừ {len(cooled)} model đang lỗi/403/429 (VD: {cooled[0]['model']} - {cooled[0]['reason']})."
    elif models:
        msg = (
            f"Đã kết nối 9router ({len(models)} model), nhưng toàn bộ model thử nghiệm đều đang hết hạn mức hoặc lỗi 403/429. "
            f"Nếu bạn đã đăng nhập '5 Nick ChatGPT Web', app sẽ tự động chuyển sang ChatGPT Web khi chạy."
        )
    else:
        msg = (
            "Đã kết nối 9router (Key hợp lệ), nhưng API Key này đang có 0 model được phép dùng. "
            "Vào Dashboard 9router → mục Keys → bật Allowed Models cho Key này và kiểm tra Providers."
        )
    return {
        "ok": True,
        "base_url": norm_url,
        "models": models,
        "tested_model": active or (models[0] if models else ""),
        "reply": "OK" if active else "",
        "healthy_models": [h["model"] for h in healthy],
        "healthy_details": healthy,
        "cooled_models": cooled,
        "rotator_status": snap,
        "message": msg,
    }

