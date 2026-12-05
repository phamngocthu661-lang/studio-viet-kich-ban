# -*- coding: utf-8 -*-
"""
PADRE MX V5.2 — Nghiên cứu thị trường es-MX, Sinh lô 50–100 tiêu đề (>=90đ & <50% trùng),
Lưu trữ Archive dài hạn, Check trùng 4 tầng qua 9router & Handoff sang Dàn Ý.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import math
import re
import threading
import time
import unicodedata
import urllib.parse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

import requests

from . import chatgpt_web_client as cgweb
from . import nine_router_client as nr
from . import padre_v52_diversity as v52
from .cg_project_manager import _atomic_write_json
from shared import shared_title_project_sync as stps
from .logger_service import log_error, log_info, log_warn
from .story_seed_library import (
    ALL_SEED_CATEGORY_IDS,
    EXPANDED_TOPIC_KEYWORDS,
    MX_DRAMA_PROP_CUES,
    SEED_CATEGORIES,
    allocate_story_seed_cards,
    build_shuffled_keyword_pack,
    get_seed_catalog_info,
    normalize_seed_categories,
    select_rotated_research_keywords,
)

# 5 Trụ cột nội dung chính cho kênh Mexico Ông Già (PADRE MX)
PILLAR_SPECS: List[Tuple[str, str, int]] = [
    ("ingratitud_filial", "Bạc bẽo con ruột / Con dâu con rể coi thường cha già", 30),
    ("desprecio_oficio", "Chê bai nghề thủ công cũ → Đảo chiều bằng tay nghề & uy tín", 25),
    ("herencia_trampa", "Tranh chấp nhà đất, xưởng nghề, sổ đỏ & di chúc gài bẫy", 20),
    ("sacrificio_oculto", "Hy sinh thầm lặng nhiều thập kỷ → Sự thật phơi bày có bằng chứng", 15),
    ("reencuentro_justicia", "Cuộc gặp bất ngờ với người mang ơn / Công lý trầm tĩnh tuổi xế chiều", 10),
]

STYLE_CATALOG: List[Tuple[str, str]] = [
    ("S01", "Lời thoại sỉ nhục tàn nhẫn ngay cửa nhà hoặc bàn tiệc gia đình"),
    ("S02", "Người cha im lặng thu dọn đồ nghề rời đi không tranh cãi"),
    ("S03", "Phát hiện chứng từ, hợp đồng bảo lãnh hoặc biên lai cũ bị giấu"),
    ("S04", "Đòi tiền công nuôi dưỡng hoặc ép ký giấy từ bỏ quyền sở hữu"),
    ("S05", "Người từng được ông cưu mang bất ngờ xuất hiện xác nhận sự thật"),
    ("S06", "Bài kiểm tra tay nghề thật giữa công trường / xưởng / tiệm"),
    ("S07", "Biến cố ngay lễ kỷ niệm, đám cưới, ngày giao nhà hoặc lễ giỗ"),
    ("S08", "Lời dặn cuối hoặc bức thư có chữ ký công chứng đợi đúng ngày mở"),
    ("S09", "Chi tiết thói quen nhỏ hoặc vật dụng mộc mạc lật tẩy lời nói dối"),
    ("S10", "Đảo ngược nghĩa vụ: kẻ hưởng lợi đòi đuổi người đứng tên gốc"),
]

DEFAULT_MECHANISMS: List[Dict[str, str]] = [
    {
        "id": "M01",
        "name": "Bị đuổi khỏi nhà/tiệc → Ngừng bảo lãnh/đứng tên thầm lặng → Tự chủ phẩm giá",
        "reveal_ladder": "R1 khoản trả góp thật -> R2 hợp đồng bảo lãnh đứng tên cha -> R3 rút tên hợp pháp và bắt đầu sống an nhiên",
        "payoff": "Khôi phục tôn nghiêm tuổi già, kẻ vô ơn tự gánh hậu quả tài chính",
    },
    {
        "id": "M02",
        "name": "Bị chê nghề thấp kém → Kiểm tra thực chiến → Thân phận/uy tín nghề được xác nhận",
        "reveal_ladder": "R1 mẫu vật/chi tiết lỗi do thợ mới -> R2 kỹ thuật gia truyền của ông -> R3 khách lớn chỉ ký khi chính ông đứng giám sát",
        "payoff": "Công trình/xưởng thoát sụp đổ, con cháu hối hận muộn màng",
    },
    {
        "id": "M03",
        "name": "Bị ép ký giấy từ bỏ di sản → Đối chiếu bản gốc công chứng → Mất trắng phần chiếm đoạt",
        "reveal_ladder": "R1 chữ ký/ngày tháng lệch nhau -> R2 điều kiện sử dụng đất tại phòng công chứng -> R3 kích hoạt quyền thu hồi hợp pháp",
        "payoff": "Giữ trọn đất/xưởng cho người xứng đáng và rời khỏi ngôi nhà độc hại",
    },
    {
        "id": "M04",
        "name": "Hiểu nhầm ruồng bỏ quá khứ → Lộ nhật ký/sao kê chuyển tiền định kỳ → Tòa án lương tâm",
        "reveal_ladder": "R1 nguồn tiền học phí/y tế năm xưa -> R2 kẻ trung gian ăn chặn -> R3 đối chất bình tĩnh không cần gào thét",
        "payoff": "Sự thật minh bạch, người cha chọn ranh giới rõ ràng cho quãng đời còn lại",
    },
]

CORE_SEED_KEYWORDS = [
    "historias de padres ancianos",
    "reflexiones de un padre mayor",
    "me corrieron de mi propia casa historia",
    "hijos ingratos historias reales ficcion",
    "mi nuera me desprecio historia mexico",
]

LEGACY_DEFAULT_KEYWORDS_V1 = tuple(CORE_SEED_KEYWORDS)
DEFAULT_TOPIC_KEYWORDS = list(EXPANDED_TOPIC_KEYWORDS)

NOISE_KEYWORD_TERMS = (
    "bgm",
    "musica",
    "tutorial",
    "noticia",
    "tiktok",
    "free fire",
    "futbol",
    "receta",
    "horoscopo",
)

AVAILABLE_ARCHIVE_STATUSES = {"PROVISIONAL", "ACCEPTED", "REVIEW", "DRAFT"}
BLOCKED_ARCHIVE_STATUSES = {"REJECTED", "RETIRED", "DELETED"}

TITLE_SCORE_WEIGHTS: Dict[str, int] = {
    "T1": 15,  # Hook tò mò & xung đột mở đầu rõ
    "T2": 12,  # Nhân vật cha Mexico đời thật, tuổi/nghề rõ nét
    "T3": 10,  # Chi tiết vật chứng/lời nói cụ thể tạo hình ảnh
    "T4": 10,  # Độ dài chuẩn es-MX 55..100 ký tự, không spoil kết
    "T5": 10,  # Đúng chuẩn văn phong Mexico, sạch lỗi cấm & cliché
    "T6": 10,  # Sức nâng 3 tầng Reveal
    "T7": 12,  # Mức mới lạ so với kho cũ & V5.2 hard-triple
    "T8": 10,  # Logic nhân quả pháp lý/đời sống Mexico chặt
    "T9": 6,   # An toàn chính sách YouTube
    "T10": 5,  # Khả năng dựng Thumb nền xanh & giọng kể es-MX
}

FINGERPRINT_WEIGHTS: Dict[str, float] = {
    "relationship": 0.14,
    "setting": 0.10,
    "trigger": 0.12,
    "conflict": 0.10,
    "hidden_secret": 0.12,
    "proof": 0.12,
    "causal_chain": 0.10,
    "reveal_ladder": 0.08,
    "payoff": 0.07,
    "ending_state": 0.05,
}

DEFAULT_TITLE_ENGINE_CONFIG: Dict[str, Any] = {
    "default_count": 50,
    "raw_generate_count": 50,
    "max_fill_rounds": 4,
    "chunk_size": 10,
    "score_min": 90,
    "dup_max": 50.0,
    "review_threshold": 45.0,
    "repair_max": 2,
    "research_batch_size": 14,
    "auto_research_before_generate": True,
    "auto_repair_after_check": True,
    "auto_fill_until_target": True,
    "select_all_qualified": True,
    "rotate_research_keywords": True,
    "use_story_cards": True,
    "use_v52_diversity": True,
    "use_ytdlp_search": True,
    "use_chatgpt_web": True,
    "chatgpt_acc_id": "acc_1",
    "title_project_name": "MEXICO_TIM_TIEU_DE",
    "title_project_url": "",
    "title_project_acc_id": "acc_1",
    "title_projects_by_acc": {},
    "synced_title_projects": {},
    "auto_rotate_account": True,
    "auto_upload_archive_on_new_project": True,
    "seed_categories": list(ALL_SEED_CATEGORY_IDS),
    "keywords": list(DEFAULT_TOPIC_KEYWORDS),
    "competitor_channels": [],
    "vidiq_raw_import": "",
}

_CLICHE_ES_TOKENS = (
    "no vas a creer",
    "te hara llorar",
    "te hará llorar",
    "caso real",
    "basado en hechos reales",
    "historia real 100%",
    "multimillonario secreto",
)


def _now_iso_tz() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _today_ymd() -> str:
    return dt.datetime.now().strftime("%Y%m%d")


def normalize_title_exact(title: str) -> str:
    nfkd = unicodedata.normalize("NFKD", str(title or ""))
    no_accents = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^a-z0-9\s]+", " ", no_accents.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def _char_ngrams(text: str, n: int) -> Counter:
    norm = normalize_title_exact(text).replace(" ", "")
    if not norm:
        return Counter()
    if len(norm) <= n:
        return Counter({norm: 1})
    return Counter(norm[i : i + n] for i in range(len(norm) - n + 1))


def _counter_cosine(a: Counter, b: Counter) -> float:
    if not a or not b:
        return 0.0
    common = set(a.keys()) & set(b.keys())
    if not common:
        return 0.0
    dot = sum(a[k] * b[k] for k in common)
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    return float(dot / (na * nb)) if (na > 0 and nb > 0) else 0.0


def compute_title_lexical_sim(title_a: str, title_b: str) -> float:
    if not title_a or not title_b:
        return 0.0
    cos2 = _counter_cosine(_char_ngrams(title_a, 2), _char_ngrams(title_b, 2))
    cos3 = _counter_cosine(_char_ngrams(title_a, 3), _char_ngrams(title_b, 3))
    wa = set(normalize_title_exact(title_a).split())
    wb = set(normalize_title_exact(title_b).split())
    jacc = (len(wa & wb) / len(wa | wb)) if (wa and wb) else 0.0
    return round((0.25 * cos2 + 0.45 * cos3 + 0.30 * jacc) * 100.0, 2)


def allocate_pillar_counts(total_count: int) -> List[Tuple[str, str, int]]:
    n = max(1, int(total_count))
    exact_rows: List[Tuple[str, str, float, int]] = []
    for key, label, pct in PILLAR_SPECS:
        raw = (n * pct) / 100.0
        fl = int(math.floor(raw))
        exact_rows.append((key, label, raw - fl, fl))
    rem = n - sum(r[3] for r in exact_rows)
    order = sorted(range(len(exact_rows)), key=lambda i: (-exact_rows[i][2], i))
    counts = [r[3] for r in exact_rows]
    for idx in order[: max(0, rem)]:
        counts[idx] += 1
    return [(exact_rows[i][0], exact_rows[i][1], counts[i]) for i in range(len(exact_rows)) if counts[i] > 0]


def _extract_json_payload(raw_text: str) -> Any:
    txt = str(raw_text or "").strip()
    if not txt:
        raise ValueError("Phản hồi rỗng.")
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", txt, flags=re.IGNORECASE)
    if fence:
        txt = fence.group(1).strip()
    candidates = [txt]
    pb, eb = txt.find("{"), txt.rfind("}")
    pk, ek = txt.find("["), txt.rfind("]")
    spans = []
    if pb != -1 and eb > pb:
        spans.append((pb, eb + 1))
    if pk != -1 and ek > pk:
        spans.append((pk, ek + 1))
    spans.sort(key=lambda sp: sp[0])
    for sp_s, sp_e in spans:
        sub = txt[sp_s:sp_e]
        if sub not in candidates:
            candidates.append(sub)
    last_exc: Optional[Exception] = None
    for cand in candidates:
        for clean_mode in (False, True):
            s = re.sub(r",(\s*[}\]])", r"\1", cand) if clean_mode else cand
            try:
                return json.loads(s, strict=False)
            except Exception as exc:
                last_exc = exc
    # Salvage items individually if truncated
    decoder = json.JSONDecoder(strict=False)
    recovered: List[Dict[str, Any]] = []
    pos = 0
    while pos < len(txt):
        b = txt.find("{", pos)
        if b == -1:
            break
        try:
            obj, end_idx = decoder.raw_decode(txt, b)
            if isinstance(obj, dict) and any(k in obj for k in ("title_es", "title_ja", "ref_id")):
                recovered.append(obj)
                pos = end_idx
                continue
        except Exception:
            pass
        pos = b + 1
    if recovered:
        if any("ref_id" in x for x in recovered):
            return {"pairs": [x for x in recovered if "ref_id" in x]}
        return {"items": [x for x in recovered if "title_es" in x or "title_ja" in x]}
    raise ValueError(f"Không parse được JSON hợp lệ: {last_exc}")


def _check_spanish_title_qa(title_es: str) -> List[str]:
    """Kiểm tra QA tiêu đề tiếng Tây Ban Nha Mexico (tối đa 100 ký tự Unicode)."""
    issues: List[str] = []
    t = str(title_es or "").strip()
    if not t:
        return ["Thiếu tiêu đề tiếng Tây Ban Nha"]
    length = len(t)
    if length < 35:
        issues.append(f"Quá ngắn ({length} ký tự)")
    elif length > 100:
        issues.append(f"Vượt 100 ký tự chuẩn PADRE MX ({length})")
    elif length < 55:
        issues.append(f"Ngắn hơn mục tiêu 55–100 ({length} ký tự)")
    if "#" in t:
        issues.append("Chứa hashtag trong tiêu đề")
    if re.search(r"[\u3040-\u30ff\u4e00-\u9faf]", t):
        issues.append("Lẫn ký tự tiếng Nhật/Hoa vào tiêu đề Mexico")
    low = t.lower()
    for tok in _CLICHE_ES_TOKENS:
        if tok in low:
            issues.append(f"Vi phạm cliché / real-claim: {tok}")
            break
    if t.count("!") + t.count("¡") > 3:
        issues.append("Lạm dụng dấu cảm thán !")
    if not re.search(r"\b(mi|me|el|la|los|las|de|un|una|que|por|con|para|después|cuando|años|casa|hijo|hija|nuera|padre)\b", low):
        issues.append("Thiếu cấu trúc tiếng Tây Ban Nha tự nhiên")
    return issues


def _compute_capacity_gate(item: Dict[str, Any]) -> Tuple[str, str]:
    r1 = str(item.get("reveal_1") or "").strip()
    r2 = str(item.get("reveal_2") or "").strip()
    r3 = str(item.get("reveal_3") or "").strip()
    ev = str(item.get("evidence_proof") or "").strip()
    outline = str(item.get("mini_outline_vi") or "").strip()
    if not ev or not outline or not (r1 and r2 and r3):
        return "FAIL", "Thiếu vật chứng hoặc chưa đủ 3 tầng Reveal/Mini-outline"
    if len({r1.lower(), r2.lower(), r3.lower()}) < 2:
        return "FAIL", "Các tầng Reveal bị trùng lặp"
    try:
        turns = int(item.get("turns_count") or 10)
    except Exception:
        turns = 10
    if turns < 7:
        return "RISK", f"Số turn ít ({turns} < 7)"
    return "PASS", f"{max(turns, 9)} turns · 3 Reveals + Vật chứng MX"


def _compute_title_score(item: Dict[str, Any]) -> Tuple[int, Dict[str, int], List[str]]:
    raw_scores = item.get("t_scores") if isinstance(item.get("t_scores"), dict) else {}
    cleaned: Dict[str, int] = {}
    issues = list(item.get("score_issues") or [])
    for k, max_v in TITLE_SCORE_WEIGHTS.items():
        default_v = int(round(max_v * 0.85))
        try:
            v = int(float(raw_scores.get(k, default_v)))
        except Exception:
            v = default_v
        cleaned[k] = max(0, min(max_v, v))

    t_text = str(item.get("title_es") or item.get("title_ja") or "").strip()
    qa_issues = _check_spanish_title_qa(t_text)
    if qa_issues:
        issues.extend(qa_issues)
    total = sum(cleaned.values())
    if any("Vượt 100" in q or "Quá ngắn" in q or "Thiếu tiêu đề" in q or "Lẫn ký tự" in q for q in qa_issues):
        total = min(total, 78)
    elif any("Ngắn hơn mục tiêu" in q or "cliché" in q or "hashtag" in q for q in qa_issues):
        total = min(max(0, total - 5), 86)

    cap_gate, _ = _compute_capacity_gate(item)
    if cap_gate == "FAIL":
        total = min(total, 80)
    return total, cleaned, issues


def _compute_story_sim_from_vector(s_vec: Dict[str, Any]) -> Tuple[float, float, Dict[str, float]]:
    clean: Dict[str, float] = {}
    total_w = 0.0
    for k, w in FINGERPRINT_WEIGHTS.items():
        try:
            v = max(0.0, min(1.0, float((s_vec or {}).get(k, 0.0))))
        except Exception:
            v = 0.0
        clean[k] = v
        total_w += w * v
    pct = round(100.0 * total_w, 2)
    return pct, pct, clean


def _normalize_fingerprint(fp_raw: Any, fallback_item: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    src = fp_raw if isinstance(fp_raw, dict) else {}
    out: Dict[str, str] = {}
    fb = fallback_item or {}
    for k in FINGERPRINT_WEIGHTS:
        val = str(src.get(k) or fb.get(k) or "").strip()
        if not val and k == "causal_chain":
            val = str(fb.get("mini_outline_vi") or "").strip()
        out[k] = val
    return out


def _write_csv_bom(path: Path, fieldnames: List[str], rows: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def fetch_youtube_autocomplete_mx(
    queries: List[str],
    should_stop_cb: Optional[Callable[[], bool]] = None,
) -> Dict[str, Any]:
    """Lấy gợi ý tìm kiếm YouTube thị trường Mexico (hl=es&gl=MX)."""
    suggestions_by_query: Dict[str, List[str]] = {}
    all_suggestions: List[str] = []
    seen_sug: Set[str] = set()
    source_ledger: List[Dict[str, Any]] = []
    obs_at = _now_iso_tz()
    dedup_queries = list(dict.fromkeys(str(q).strip() for q in queries if str(q).strip()))[:16]

    for q in dedup_queries:
        if should_stop_cb and should_stop_cb():
            break
        try:
            url = (
                "https://suggestqueries.google.com/complete/search"
                f"?client=youtube&ds=yt&hl=es&gl=MX&q={urllib.parse.quote(q)}"
            )
            resp = requests.get(url, timeout=8, headers={"User-Agent": "Mozilla/5.0"})
            if resp.status_code == 200:
                txt = resp.text
                m = re.search(r"\((\[[\s\S]*\])\)\s*$", txt)
                payload = json.loads(m.group(1) if m else txt)
                raw_list = payload[1] if isinstance(payload, list) and len(payload) > 1 and isinstance(payload[1], list) else []
                clean_sugs: List[str] = []
                for entry in raw_list:
                    stxt = str(entry[0] if isinstance(entry, (list, tuple)) else entry).strip()
                    if not stxt or any(nt in stxt.lower() for nt in NOISE_KEYWORD_TERMS):
                        continue
                    clean_sugs.append(stxt)
                    if stxt not in seen_sug:
                        seen_sug.add(stxt)
                        all_suggestions.append(stxt)
                suggestions_by_query[q] = clean_sugs
                source_ledger.append(
                    {
                        "source_id": f"AC-{len(source_ledger)+1:03d}",
                        "provider": "youtube_autocomplete",
                        "market": "MX",
                        "locale": "es-MX",
                        "query": q,
                        "value": len(clean_sugs),
                        "observed_at": obs_at,
                        "access_status": "CALLED_OK",
                    }
                )
        except Exception as exc:
            source_ledger.append(
                {
                    "source_id": f"AC-{len(source_ledger)+1:03d}",
                    "provider": "youtube_autocomplete",
                    "market": "MX",
                    "locale": "es-MX",
                    "query": q,
                    "value": "NOT_PROVIDED",
                    "observed_at": obs_at,
                    "access_status": "ERROR",
                    "limitations": str(exc)[:140],
                }
            )
    return {
        "queries_run": dedup_queries,
        "suggestions_by_query": suggestions_by_query,
        "all_suggestions": all_suggestions,
        "source_ledger": source_ledger,
    }


def fetch_youtube_serp_and_competitors(
    queries: List[str],
    competitor_channels: Optional[List[str]] = None,
    should_stop_cb: Optional[Callable[[], bool]] = None,
    max_queries: int = 4,
    per_query_limit: int = 8,
) -> Dict[str, Any]:
    outliers: List[Dict[str, Any]] = []
    shortlist_map: Dict[str, Dict[str, Any]] = {}
    serp_relevance_by_query: Dict[str, Dict[str, Any]] = {}
    source_ledger: List[Dict[str, Any]] = []
    obs_at = _now_iso_tz()
    try:
        import yt_dlp  # type: ignore
    except Exception:
        return {
            "status": "UNAVAILABLE",
            "outliers": [],
            "competitor_shortlist": [],
            "serp_relevance_by_query": {},
            "source_ledger": source_ledger,
        }

    ydl_opts = {"quiet": True, "no_warnings": True, "extract_flat": True, "skip_download": True}
    for q in [x for x in queries if str(x).strip()][:max_queries]:
        if should_stop_cb and should_stop_cb():
            break
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(f"ytsearch{per_query_limit}:{q}", download=False)
            entries = (info or {}).get("entries") or []
            kept = 0
            for e in entries:
                if not isinstance(e, dict):
                    continue
                t = str(e.get("title") or "").strip()
                if not t or any(nt in t.lower() for nt in NOISE_KEYWORD_TERMS):
                    continue
                kept += 1
                ch_id = str(e.get("channel_id") or e.get("uploader_id") or "unknown")
                ch_name = str(e.get("channel") or e.get("uploader") or "")
                views = int(e.get("view_count") or 0)
                outliers.append(
                    {
                        "video_id": str(e.get("id") or ""),
                        "title": t,
                        "channel_id": ch_id,
                        "channel_name": ch_name,
                        "views": views or "NOT_PROVIDED",
                        "avg_views_per_hour": "NOT_PROVIDED",
                        "outlier_ratio": "NOT_PROVIDED",
                        "outlier_tier": "SERP_SAMPLE",
                        "query": q,
                    }
                )
                shortlist_map.setdefault(ch_id, {"channel_id": ch_id, "name": ch_name, "sample_size": 0, "url": str(e.get("channel_url") or "")})
                shortlist_map[ch_id]["sample_size"] += 1
            serp_relevance_by_query[q] = {"total": len(entries), "kept": kept}
            source_ledger.append({"source_id": f"SERP-{len(source_ledger)+1:03d}", "provider": "yt_dlp", "query": q, "value": kept, "observed_at": obs_at, "access_status": "CALLED_OK"})
        except Exception as exc:
            source_ledger.append({"source_id": f"SERP-{len(source_ledger)+1:03d}", "provider": "yt_dlp", "query": q, "value": 0, "observed_at": obs_at, "access_status": "ERROR", "limitations": str(exc)[:120]})

    return {
        "status": "CALLED_OK" if outliers else "NO_RESULTS",
        "outliers": outliers[:40],
        "competitor_shortlist": list(shortlist_map.values())[:20],
        "serp_relevance_by_query": serp_relevance_by_query,
        "source_ledger": source_ledger,
    }


def parse_imported_vidiq_data(raw_text: str) -> Dict[str, Dict[str, Any]]:
    txt = str(raw_text or "").strip()
    if not txt:
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for ln in txt.splitlines():
        parts = [p.strip() for p in re.split(r"[,\t|;]", ln) if p.strip()]
        if parts and len(parts[0]) >= 3:
            out[parts[0]] = {"keyword": parts[0], "raw": ln, "tool_status": "IMPORTED"}
    return out


class TitleResearchService:
    """Điều phối Nghiên cứu thị trường Mexico -> Lô 50-100 Tiêu đề V5.2 -> Archive -> Handoff Dàn Ý."""

    def __init__(self, root_dir: Path, adas_engine: Any = None):
        self.root_dir = Path(root_dir).resolve()
        if self.root_dir.name.lower() == "app":
            self.root_dir = self.root_dir.parent
        self.adas_engine = adas_engine
        self.config_file = self.root_dir / "config.json"
        self.history_dir = self.root_dir / "lich_su_truyen"
        self.archive_file = self.history_dir / "title_archive.json"
        self.batches_dir = self.history_dir / "batches_tieu_de"
        self.history_dir.mkdir(parents=True, exist_ok=True)
        self.batches_dir.mkdir(parents=True, exist_ok=True)

        self._lock = threading.RLock()
        self._task_lock = threading.Lock()
        self._should_stop = False
        self._state: Dict[str, Any] = {
            "running": False,
            "mode": "",
            "progress": 0,
            "step": "Sẵn sàng",
            "message": "Chưa chạy tìm kiếm / tạo 50–100 tiêu đề PADRE MX V5.2.",
            "last_batch_id": "",
            "last_research": None,
            "error": "",
        }
        self._archive: Dict[str, Any] = self._load_archive()

    def _load_archive(self) -> Dict[str, Any]:
        if self.archive_file.exists():
            try:
                data = json.loads(self.archive_file.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict):
                    data.setdefault("items", {})
                    data.setdefault("batches", {})
                    data.setdefault("next_seq", 1)
                    data.setdefault("next_seed_card_id", 1)
                    data.setdefault("keyword_cursor", 0)
                    return data
            except Exception:
                pass
        return {"items": {}, "batches": {}, "next_seq": 1, "next_seed_card_id": 1, "keyword_cursor": 0, "last_research": None}

    def _save_archive(self) -> None:
        _atomic_write_json(self.archive_file, self._archive)

    def get_config(self) -> Dict[str, Any]:
        out = dict(DEFAULT_TITLE_ENGINE_CONFIG)
        if self.config_file.exists():
            try:
                data = json.loads(self.config_file.read_text(encoding="utf-8-sig"))
                te = data.get("title_engine") if isinstance(data, dict) else None
                if isinstance(te, dict):
                    out.update({k: v for k, v in te.items() if v is not None})
            except Exception:
                pass
        raw_kws = out.get("keywords")
        if isinstance(raw_kws, list) and raw_kws:
            out["keywords"] = [str(k).strip() for k in raw_kws if str(k).strip()]
        else:
            out["keywords"] = list(DEFAULT_TOPIC_KEYWORDS)
        out["seed_categories"] = normalize_seed_categories(out.get("seed_categories"))
        return stps.ensure_title_project_config_fields(out, default_acc="acc_1")

    def save_config(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            data: Dict[str, Any] = {}
            if self.config_file.exists():
                try:
                    loaded = json.loads(self.config_file.read_text(encoding="utf-8-sig"))
                    if isinstance(loaded, dict):
                        data = loaded
                except Exception:
                    pass
            cur = self.get_config()
            for ikey, lo, hi in (
                ("default_count", 1, 150),
                ("raw_generate_count", 1, 150),
                ("score_min", 50, 98),
                ("repair_max", 0, 4),
                ("chunk_size", 5, 30),
                ("research_batch_size", 4, 40),
            ):
                if ikey in updates:
                    try:
                        cur[ikey] = max(lo, min(hi, int(updates[ikey])))
                    except Exception:
                        pass
            for fkey in ("dup_max", "review_threshold"):
                if fkey in updates:
                    try:
                        cur[fkey] = max(10.0, min(95.0, float(updates[fkey])))
                    except Exception:
                        pass
            for bkey in (
                "auto_research_before_generate",
                "auto_repair_after_check",
                "auto_fill_until_target",
                "select_all_qualified",
                "rotate_research_keywords",
                "use_story_cards",
                "use_v52_diversity",
                "use_ytdlp_search",
                "use_chatgpt_web",
                "auto_rotate_account",
                "auto_upload_archive_on_new_project",
            ):
                if bkey in updates:
                    cur[bkey] = bool(updates[bkey])
            if "seed_categories" in updates and isinstance(updates["seed_categories"], list):
                cur["seed_categories"] = normalize_seed_categories(updates["seed_categories"])
            if "title_project_name" in updates:
                pn = str(updates["title_project_name"] or "").strip()[:80]
                if pn:
                    cur["title_project_name"] = pn
            if "synced_title_projects" in updates and isinstance(updates.get("synced_title_projects"), dict):
                cur["synced_title_projects"] = dict(updates["synced_title_projects"])
            if "title_project_acc_id" in updates:
                cur["title_project_acc_id"] = str(updates.get("title_project_acc_id") or "").strip()
            proj_updates: Dict[str, Any] = {}
            for pk in ("chatgpt_acc_id", "title_project_url", "title_projects_by_acc", "auto_rotate_account", "auto_upload_archive_on_new_project"):
                if pk in updates:
                    if pk == "chatgpt_acc_id":
                        acc_val = str(updates.get("chatgpt_acc_id") or "").strip()
                        if acc_val:
                            proj_updates[pk] = acc_val
                    elif pk == "title_project_url":
                        purl = stps.normalize_project_url(updates.get("title_project_url"))
                        if not purl or self._is_valid_cg_project_url(purl):
                            proj_updates[pk] = purl
                    else:
                        proj_updates[pk] = updates[pk]
            cur = stps.apply_title_project_config_updates(cur, proj_updates)
            if "keywords" in updates and isinstance(updates["keywords"], list):
                cur["keywords"] = [str(k).strip() for k in updates["keywords"] if str(k).strip()]
            if "competitor_channels" in updates and isinstance(updates["competitor_channels"], list):
                cur["competitor_channels"] = [str(x).strip() for x in updates["competitor_channels"] if str(x).strip()]
            if "vidiq_raw_import" in updates:
                cur["vidiq_raw_import"] = str(updates["vidiq_raw_import"] or "")
            data["title_engine"] = cur
            _atomic_write_json(self.config_file, data)
            return dict(cur)

    def get_seed_catalog(self) -> Dict[str, Any]:
        cfg = self.get_config()
        cat_info = get_seed_catalog_info()
        v52_cfg = v52.load_v52_axes_config(self.root_dir)
        axes = v52_cfg.get("axes") or []
        axes_list = list(axes.values()) if isinstance(axes, dict) else (axes if isinstance(axes, list) else [])
        cat_info["v52_axis_count"] = len(axes_list)
        cat_info["v52_option_count"] = sum(
            len(ax.get("options") or []) for ax in axes_list if isinstance(ax, dict)
        )
        cat_info["v52_branches"] = v52_cfg.get("branches") or {}
        cat_info["v52_version"] = v52_cfg.get("version", "5.2.0")
        cat_info["active_seed_categories"] = cfg.get("seed_categories", [])
        return cat_info

    def shuffle_keywords(self, *, seed_categories: Optional[List[str]] = None, limit: int = 40) -> Dict[str, Any]:
        cats = normalize_seed_categories(seed_categories or self.get_config().get("seed_categories"))
        kws = build_shuffled_keyword_pack(seed_categories=cats, limit=limit)
        self.save_config({"keywords": kws, "seed_categories": cats})
        return {"ok": True, "keywords": kws, "count": len(kws), "seed_categories": cats}

    def preview_story_cards(
        self,
        count: int = 8,
        *,
        seed_categories: Optional[List[str]] = None,
        branch: Optional[str] = None,
    ) -> Dict[str, Any]:
        n = max(1, min(100, int(count)))
        cats = normalize_seed_categories(seed_categories or self.get_config().get("seed_categories"))
        cfg = self.get_config()
        with self._lock:
            start_id = int(self._archive.get("next_seed_card_id", 1))
        portfolio_rows = v52.load_portfolio_dna_rows(self.root_dir, list(self._archive.get("items", {}).values()))
        cards, _ = allocate_story_seed_cards(
            count=n,
            start_card_id=start_id,
            seed=int(time.time()),
            root_dir=self.root_dir if cfg.get("use_v52_diversity", True) else None,
            allowed_categories=cats,
            branch=branch,
            portfolio_rows=portfolio_rows,
        )
        return {"ok": True, "count": len(cards), "cards": cards, "categories": cats}

    def _reserve_story_seed_cards(
        self,
        count: int,
        *,
        seed_categories: Optional[List[str]] = None,
        keywords_pool: Optional[List[str]] = None,
        branch: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        with self._lock:
            start_id = int(self._archive.get("next_seed_card_id", 1))
            self._archive["next_seed_card_id"] = start_id + max(1, int(count))
            self._save_archive()
            arch_vals = list(self._archive.get("items", {}).values())
        portfolio_rows = v52.load_portfolio_dna_rows(self.root_dir, arch_vals)
        cards, _ = allocate_story_seed_cards(
            count=count,
            start_card_id=start_id,
            seed=int(time.time()) + start_id,
            root_dir=self.root_dir,
            allowed_categories=seed_categories,
            keywords_pool=keywords_pool,
            branch=branch,
            portfolio_rows=portfolio_rows,
        )
        return cards

    def get_state(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def _set_state(self, **kwargs: Any) -> None:
        with self._lock:
            self._state.update(kwargs)

    def stop(self) -> None:
        self._should_stop = True

    def get_archive_stats(self) -> Dict[str, Any]:
        with self._lock:
            items = list(self._archive.get("items", {}).values())
            counts: Dict[str, int] = Counter(str(it.get("status") or "DRAFT").upper() for it in items)
            return {
                "total": len(items),
                "by_status": dict(counts),
                "qualified": sum(counts.get(k, 0) for k in ("ACCEPTED", "PROVISIONAL", "SENT_TO_OUTLINE", "LOCKED", "SCRIPTING", "PUBLISHED")),
                "rejected": counts.get("REJECTED", 0) + counts.get("RETIRED", 0),
                "batches_count": len(self._archive.get("batches", {})),
            }

    def list_archive(
        self,
        *,
        status: Optional[str] = None,
        batch_id: Optional[str] = None,
        q: Optional[str] = None,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        with self._lock:
            items = list(self._archive.get("items", {}).values())
        if status and status.upper() != "ALL":
            st = status.upper()
            if st == "QUALIFIED":
                items = [it for it in items if str(it.get("status") or "").upper() in ("ACCEPTED", "PROVISIONAL", "SENT_TO_OUTLINE", "LOCKED")]
            else:
                items = [it for it in items if str(it.get("status") or "").upper() == st]
        if batch_id:
            items = [it for it in items if str(it.get("batch_id") or "") == batch_id]
        if q:
            ql = q.lower()
            items = [
                it for it in items
                if ql in str(it.get("title_es") or it.get("title_ja") or "").lower()
                or ql in str(it.get("title_vi") or "").lower()
                or ql in str(it.get("story_id") or "").lower()
            ]
        items.sort(key=lambda x: (str(x.get("created_at") or ""), int(x.get("quality_score") or 0)), reverse=True)
        return items[:limit]

    def list_batches(self) -> List[Dict[str, Any]]:
        with self._lock:
            bs = list(self._archive.get("batches", {}).values())
        bs.sort(key=lambda b: str(b.get("created_at") or ""), reverse=True)
        return bs[:40]

    def delete_archive_item(self, story_id: str) -> Dict[str, Any]:
        with self._lock:
            if story_id not in self._archive["items"]:
                raise KeyError(f"Không tìm thấy {story_id}")
            item = self._archive["items"][story_id]
            if str(item.get("status") or "").upper() == "LOCKED":
                raise ValueError(f"{story_id} đang LOCKED, không thể xóa.")
            item["status"] = "RETIRED"
            self._save_archive()
            return dict(item)

    def _alloc_story_id(self, batch_id: str) -> str:
        with self._lock:
            seq = int(self._archive.get("next_seq", 1))
            ymd = _today_ymd()
            while True:
                cand = f"MX-{ymd}-{batch_id[-4:]}-{seq:04d}"
                seq += 1
                if cand not in self._archive["items"]:
                    self._archive["next_seq"] = seq
                    return cand

    @staticmethod
    def _is_valid_cg_project_url(url: str) -> bool:
        return bool(
            re.match(
                r"^https://(?:chatgpt\.com|chat\.openai\.com)/g/(?:g-p-[A-Za-z0-9_-]+|[A-Za-z0-9_-]+)(?:/project)?$",
                str(url or "").strip().split("#")[0].split("?")[0].rstrip("/"),
            )
        )

    def ensure_title_project(
        self,
        *,
        acc_id: Optional[str] = None,
        project_name: Optional[str] = None,
        force_new: bool = False,
        existing_session: Optional[Any] = None,
        sync_archive: Optional[bool] = None,
        force_sync_archive: bool = False,
        auto_rotate: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """
        Đảm bảo đã có 1 Project ChatGPT Web riêng biệt (`Project-only`) cho PADRE MX, gắn theo từng tài khoản,
        tự động xoay sang Nick còn đăng nhập nếu Nick cũ hết hạn và tự động nạp bảng tiêu đề đã lưu ở máy.
        """
        return stps.ensure_title_project_for_service(
            self,
            cgweb,
            acc_id=acc_id,
            project_name=project_name,
            force_new=force_new,
            existing_session=existing_session,
            sync_archive=sync_archive,
            force_sync_archive=force_sync_archive,
            auto_rotate=auto_rotate,
            channel_label="PADRE_MX",
            lang_label="MX",
            default_project_name="MEXICO_TIM_TIEU_DE",
        )

    def sync_archive_to_title_project(
        self,
        *,
        acc_id: Optional[str] = None,
        project_name: Optional[str] = None,
        force_new_project: bool = False,
    ) -> Dict[str, Any]:
        """Xuất và tải thủ công bảng tiêu đề es-MX đã lưu ở máy lên Project ChatGPT hiện tại."""
        return stps.sync_archive_to_title_project_for_service(
            self,
            cgweb,
            acc_id=acc_id,
            project_name=project_name,
            force_new_project=force_new_project,
            channel_label="PADRE_MX",
            lang_label="MX",
            default_project_name="MEXICO_TIM_TIEU_DE",
        )

    def _ask_title_ai(
        self,
        prompt: str,
        *,
        step_label: str = "TITLE_ENGINE",
        cg_session: Optional[Any] = None,
        use_chatgpt_web: Optional[bool] = None,
        acc_id: Optional[str] = None,
        timeout_sec: int = 720,
        temperature: float = 0.6,
    ) -> str:
        """
        Gửi prompt qua Project ChatGPT Web riêng biệt (`MEXICO_TIM_TIEU_DE`) có tự động xoay Nick +
        tải bảng tiêu đề đã lưu lên Project mới nếu Nick cũ hết hạn / Rate Limit / Project lỗi.
        """
        return stps.ask_title_ai_with_auto_failover(
            self,
            cgweb,
            nr,
            prompt,
            step_label=step_label,
            cg_session=cg_session,
            use_chatgpt_web=use_chatgpt_web,
            acc_id=acc_id,
            timeout_sec=timeout_sec,
            temperature=temperature,
            channel_label="PADRE_MX",
            lang_label="MX",
            default_project_name="MEXICO_TIM_TIEU_DE",
        )

    def sync_existing_projects_and_kho(self) -> Dict[str, Any]:
        added = 0
        updated = 0
        scan_dirs: List[Path] = []
        if self.adas_engine is not None and getattr(self.adas_engine, "projects_dir", None):
            scan_dirs.append(Path(self.adas_engine.projects_dir))
        else:
            scan_dirs.append(self.root_dir / "projects_kho")
        classify_dir = self.root_dir / "KHO_PHAN_LOAI"
        if classify_dir.exists():
            for p in classify_dir.rglob("idea_info.json"):
                if p.parent not in scan_dirs:
                    scan_dirs.append(p.parent)

        proj_entries: List[Tuple[str, Path]] = []
        seen_ma: Set[str] = set()
        for base in scan_dirs:
            if not base.exists():
                continue
            if (base / "idea_info.json").exists():
                if base.name not in seen_ma:
                    seen_ma.add(base.name)
                    proj_entries.append((base.name, base))
            else:
                for sub in sorted(base.iterdir()):
                    if sub.is_dir() and not sub.name.startswith(("_", ".")) and sub.name not in seen_ma:
                        if (sub / "idea_info.json").exists() or (sub / "step3_architecture.txt").exists() or (sub / "script_clean.txt").exists():
                            seen_ma.add(sub.name)
                            proj_entries.append((sub.name, sub))

        with self._lock:
            for mid, pdir in proj_entries:
                info: Dict[str, Any] = {}
                info_p = pdir / "idea_info.json"
                if info_p.exists():
                    try:
                        info = json.loads(info_p.read_text(encoding="utf-8-sig"))
                    except Exception:
                        pass
                tes = str(info.get("locked_title") or info.get("draft_title_ja") or info.get("title") or "").strip()
                if not tes:
                    continue
                sid = str(info.get("title_engine_story_id") or f"KHO-{mid}").strip()
                has_sc = (pdir / "script_clean.txt").exists()
                has_dy = (pdir / "step3_architecture.txt").exists()
                st_val = "PUBLISHED" if info.get("status") == "VIDEO_DONE" else ("SCRIPTING" if has_sc else ("LOCKED" if has_dy else "RESERVED"))
                norm = normalize_title_exact(tes)
                cand_v52 = info.get("candidate_v52") or {}
                if sid in self._archive["items"]:
                    cur = self._archive["items"][sid]
                    cur["title_ja"] = tes
                    cur["title_es"] = tes
                    cur["title_norm"] = norm
                    cur["linked_ma_id"] = mid
                    if cand_v52:
                        cur["candidate_v52"] = cand_v52
                    updated += 1
                else:
                    self._archive["items"][sid] = {
                        "story_id": sid,
                        "title_id": f"{sid}-A",
                        "batch_id": "KHO_SYNC",
                        "language": "es-MX",
                        "title_ja": tes,
                        "title_es": tes,
                        "title_norm": norm,
                        "title_vi": str(info.get("dich_y_tieu_de_vi") or ""),
                        "premise_vi": str(info.get("story_synopsis") or info.get("summary_vi") or tes),
                        "candidate_v52": cand_v52,
                        "fingerprint": _normalize_fingerprint({}, {"mini_outline_vi": info.get("summary_vi") or ""}),
                        "quality_score": 92 if has_sc else 0,
                        "dup_status": "BASELINE",
                        "max_story_sim": 0.0,
                        "status": st_val,
                        "linked_ma_id": mid,
                        "created_at": _now_iso_tz(),
                    }
                    added += 1
            if added or updated:
                self._save_archive()
        return {"added": added, "updated": updated, "total": len(self._archive["items"])}

    def import_legacy_titles_text(self, raw_text: str, source_label: str = "IMPORT_USER") -> Dict[str, Any]:
        lines = [ln.strip() for ln in str(raw_text or "").splitlines() if ln.strip()]
        if not lines:
            raise ValueError("Chưa nhập tiêu đề cũ nào.")
        added = 0
        with self._lock:
            for ln in lines:
                clean = re.sub(r"^(?:MX-[\w-]+|M\d+|P\d+)\s*[—–\-:|]\s*", "", ln).strip()
                if not clean:
                    continue
                norm = normalize_title_exact(clean)
                if any((it.get("title_norm") == norm) for it in self._archive["items"].values()):
                    continue
                sid = self._alloc_story_id("LEGACY")
                self._archive["items"][sid] = {
                    "story_id": sid,
                    "title_id": f"{sid}-A",
                    "batch_id": "LEGACY_IMPORT",
                    "language": "es-MX",
                    "title_ja": clean,
                    "title_es": clean,
                    "title_norm": norm,
                    "premise_vi": f"Imported from {source_label}",
                    "fingerprint": {},
                    "quality_score": 0,
                    "dup_status": "BASELINE",
                    "status": "LOCKED",
                    "created_at": _now_iso_tz(),
                }
                added += 1
            if added:
                self._save_archive()
        return {"ok": True, "added": added, "total": len(self._archive["items"])}

    def run_research_sync(
        self,
        *,
        keywords: Optional[List[str]] = None,
        competitor_channels: Optional[List[str]] = None,
        vidiq_raw_import: Optional[str] = None,
        seed_categories: Optional[List[str]] = None,
        rotate_keywords: Optional[bool] = None,
        cg_session: Optional[Any] = None,
        use_chatgpt_web: Optional[bool] = None,
        acc_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        cfg = self.get_config()
        active_cats = normalize_seed_categories(seed_categories or cfg.get("seed_categories"))
        all_kws = [str(k).strip() for k in (keywords or cfg.get("keywords") or DEFAULT_TOPIC_KEYWORDS) if str(k).strip()]
        rot = cfg.get("rotate_research_keywords", True) if rotate_keywords is None else bool(rotate_keywords)
        with self._lock:
            cursor = int(self._archive.get("keyword_cursor", 0))
        chosen_kws, usage_counts = select_rotated_research_keywords(
            all_kws,
            batch_size=int(cfg.get("research_batch_size", 14)),
            allowed_categories=active_cats,
        )
        next_cursor = len(usage_counts)
        rot_sum = {"selected_count": len(chosen_kws), "pool_size": len(all_kws), "categories": active_cats}
        with self._lock:
            self._archive["keyword_cursor"] = next_cursor
            self._save_archive()

        ac_pkg = fetch_youtube_autocomplete_mx(chosen_kws, should_stop_cb=lambda: self._should_stop)
        serp_pkg = (
            fetch_youtube_serp_and_competitors(chosen_kws[:4], competitor_channels=competitor_channels or cfg.get("competitor_channels"), should_stop_cb=lambda: self._should_stop)
            if cfg.get("use_ytdlp_search", True)
            else {"status": "SKIPPED", "outliers": [], "competitor_shortlist": [], "source_ledger": []}
        )
        vidiq_map = parse_imported_vidiq_data(vidiq_raw_import or cfg.get("vidiq_raw_import") or "")

        pkg = {
            "observed_at": _now_iso_tz(),
            "market": "MX",
            "locale": "es-MX",
            "queries": chosen_kws,
            "suggestions": ac_pkg.get("all_suggestions", []),
            "outliers": serp_pkg.get("outliers", []),
            "competitor_shortlist": serp_pkg.get("competitor_shortlist", []),
            "vidiq_status": "IMPORTED" if vidiq_map else "UNAVAILABLE",
            "vidiq_audit": list(vidiq_map.values()),
            "autocomplete_status": "CALLED_OK" if ac_pkg.get("all_suggestions") else "EMPTY",
            "youtube_serp_status": serp_pkg.get("status", "UNKNOWN"),
            "rotation_summary": rot_sum,
            "mechanisms": DEFAULT_MECHANISMS,
            "source_ledger": ac_pkg.get("source_ledger", []) + serp_pkg.get("source_ledger", []),
            "dna_summary": "Khán giả Mexico 45–75 tuổi ưu tiên drama gia đình: cha làm nghề mộc mạc, hy sinh âm thầm, vật chứng giấy tờ thật (escrituras/pagarés/recibos) & đảo chiều trầm tĩnh.",
            "gap_map": [{"opportunity": "HIGH", "pillar": p[0], "reason": p[1]} for p in PILLAR_SPECS],
        }
        with self._lock:
            self._archive["last_research"] = pkg
            self._save_archive()
        return pkg

    def _build_slot_specs(self, count_n: int, research_pkg: Dict[str, Any]) -> List[Tuple[str, str, str, str]]:
        pillar_counts = allocate_pillar_counts(count_n)
        mechs = research_pkg.get("mechanisms") or DEFAULT_MECHANISMS
        specs: List[Tuple[str, str, str, str]] = []
        s_idx = 0
        m_idx = 0
        for pkey, plabel, cnt in pillar_counts:
            for _ in range(cnt):
                sid = STYLE_CATALOG[s_idx % len(STYLE_CATALOG)][0]
                mid = mechs[m_idx % len(mechs)]["id"]
                specs.append((pkey, plabel, sid, mid))
                s_idx += 1
                m_idx += 1
        return specs

    def _hydrate_generated_record(
        self,
        raw_item: Dict[str, Any],
        *,
        story_id: str,
        alias_id: str,
        batch_id: str,
        research_pkg: Dict[str, Any],
        revision: int = 1,
        slot_card: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        tes = str(raw_item.get("title_es") or raw_item.get("title_ja") or "").strip()
        if len(tes) > 100:
            tes = tes[:97].rstrip(" ,;:-") + "..."
        raw_item_norm = dict(raw_item)
        raw_item_norm["title_es"] = tes
        raw_item_norm["title_ja"] = tes
        cap_gate, cap_reason = _compute_capacity_gate(raw_item_norm)
        score_total, t_clean, score_issues = _compute_title_score(raw_item_norm)
        fp = _normalize_fingerprint(raw_item_norm.get("fp"), raw_item_norm)
        kws = [str(k).strip() for k in (raw_item_norm.get("keywords") or []) if str(k).strip()][:5]
        if not kws:
            slot_kw = str((slot_card or {}).get("seed_keyword_es") or "").strip()
            kws = [slot_kw] if slot_kw else ["historias mexico", "padre anciano"]

        v52_cand = dict((slot_card or {}).get("v52_seed") or raw_item_norm.get("candidate_v52") or {})
        v52_cand["title_es"] = tes
        if not v52_cand.get("branch"):
            v52_cand["branch"] = str(raw_item_norm.get("branch") or "familia_ingrata")

        return {
            "story_id": story_id,
            "title_id": f"{story_id}-A",
            "batch_alias": alias_id,
            "variant_id": "A",
            "revision": revision,
            "created_at": _now_iso_tz(),
            "batch_id": batch_id,
            "language": "es-MX",
            "channel": "PADRE_MX",
            "pillar": str(raw_item_norm.get("pillar") or "ingratitud_filial"),
            "style_id": str(raw_item_norm.get("style_id") or "S01"),
            "mechanism_id": str(raw_item_norm.get("mechanism_id") or "M01"),
            "seed_card_id": str((slot_card or {}).get("seed_card_id") or raw_item_norm.get("seed_card_id") or ""),
            "seed_category": str((slot_card or {}).get("seed_category") or raw_item_norm.get("seed_category") or ""),
            "seed_elements_brief": str((slot_card or {}).get("seed_summary") or ""),
            "candidate_v52": v52_cand,
            "pov": str(raw_item_norm.get("pov") or "yo (padre 60+)"),
            "title_es": tes,
            "title_ja": tes,
            "title_norm": normalize_title_exact(tes),
            "title_char_len": len(tes),
            "title_vi": str(raw_item_norm.get("title_vi") or "").strip(),
            "relation": str(raw_item_norm.get("relation") or fp.get("relationship", "")),
            "setting": str(raw_item_norm.get("setting") or fp.get("setting", "")),
            "trigger": str(raw_item_norm.get("trigger") or fp.get("trigger", "")),
            "conflict": str(raw_item_norm.get("conflict") or fp.get("conflict", "")),
            "evidence_proof": str(raw_item_norm.get("evidence_proof") or fp.get("proof", "")),
            "proof_origin": str(raw_item_norm.get("proof_access") or raw_item_norm.get("evidence_proof") or ""),
            "reveal_1": str(raw_item_norm.get("reveal_1") or ""),
            "reveal_2": str(raw_item_norm.get("reveal_2") or ""),
            "reveal_3": str(raw_item_norm.get("reveal_3") or ""),
            "payoff": str(raw_item_norm.get("payoff") or fp.get("payoff", "")),
            "callback": str(raw_item_norm.get("callback") or ""),
            "title_promise": str(raw_item_norm.get("title_promise") or ""),
            "turns_count": int(raw_item_norm.get("turns_count") or 10) if str(raw_item_norm.get("turns_count") or "").isdigit() else 10,
            "mini_outline_vi": str(raw_item_norm.get("mini_outline_vi") or "").strip(),
            "premise_vi": str(raw_item_norm.get("mini_outline_vi") or "").strip(),
            "thumbnail_angle": str(raw_item_norm.get("thumbnail_angle") or ""),
            "fingerprint": fp,
            "keywords": kws,
            "vidiq_verdict": "IMPORTED" if research_pkg.get("vidiq_status") == "IMPORTED" else "PARTIAL",
            "capacity_gate": cap_gate,
            "capacity_reason": cap_reason,
            "t_scores": t_clean,
            "quality_score": score_total,
            "score_issues": score_issues,
            "score_status": "PROVISIONAL",
            "dup_status": "PENDING",
            "max_story_sim": 0.0,
            "nearest_id": "",
            "dup_reason": "",
            "status": "DRAFT",
            "locked_title": "",
            "linked_ma_id": "",
        }

    def _generate_chunk_via_ai(
        self,
        *,
        batch_id: str,
        chunk_idx: int,
        specs: List[Tuple[str, str, str, str]],
        research_pkg: Dict[str, Any],
        avoid_titles_sample: List[str],
        min_score: int = 90,
        slot_cards: Optional[List[Dict[str, Any]]] = None,
        cg_session: Optional[Any] = None,
        use_chatgpt_web: Optional[bool] = None,
        acc_id: Optional[str] = None,
        step_prefix: str = "GENERATE",
    ) -> List[Dict[str, Any]]:
        cards_seq = list(slot_cards or [])
        slot_lines: List[str] = []
        for i, (pk, pl, sid, mid) in enumerate(specs):
            card = cards_seq[i] if i < len(cards_seq) else None
            ln = f"{i+1}. pillar={pk} ({pl}), style={sid}, mech={mid}"
            if isinstance(card, dict) and card.get("seed_summary"):
                ln += f"\n   -> {card['seed_summary']}"
            slot_lines.append(ln)

        prompt = f"""Bạn là chuyên gia sáng tạo tiêu đề & tiền đề cho kênh YouTube Mexico Ông Già (PADRE MX V5.2, tiếng Tây Ban Nha es-MX tự nhiên cho khán giả 45–75 tuổi).
Nhiệm vụ: Sinh ĐÚNG {len(specs)} tiêu đề + tiền đề ĐỘC LẬP cho lô {batch_id} chunk #{chunk_idx}, đạt chất lượng >= {min_score}/100.

QUY TẮC BẮT BUỘC:
1. `title_es`: Tiếng Tây Ban Nha Mexico tự nhiên, 55–100 ký tự (TUYỆT ĐỐI <= 100 ký tự), không `#`, không ghi `caso real` / `hechos reales`, không lẫn tiếng Anh/Nhật, có chi tiết đời thực sắc nét và câu hỏi/xung đột mở.
2. MỖI SLOT tuân thủ đúng Hạt giống V5.2 (nhánh `branch`, bối cảnh bang/vùng Mexico, nghề người cha, loại phản diện, vật chứng, cơ chế kết) và tránh trùng mô-típ với kho cũ:
{chr(10).join('- ' + x for x in avoid_titles_sample[:30]) if avoid_titles_sample else '- (Kho chưa có mẫu trùng)'}

DANH SÁCH {len(specs)} SLOT:
{chr(10).join(slot_lines)}

Với mỗi slot trả về 1 object JSON có đủ các khóa:
`slot`, `seed_card_id`, `seed_category`, `branch`, `title_es`, `title_vi`, `pillar`, `style_id`, `mechanism_id`, `pov`, `keywords`, `relation`, `setting`, `trigger`, `conflict`, `evidence_proof`, `proof_access`, `reveal_1`, `reveal_2`, `reveal_3`, `payoff`, `callback`, `title_promise`, `turns_count`, `mini_outline_vi`, `thumbnail_angle`, `fp` (`relationship`, `setting`, `trigger`, `conflict`, `hidden_secret`, `proof`, `causal_chain`, `reveal_ladder`, `payoff`, `ending_state`), `t_scores` (`T1..T10`).

Chỉ trả DUY NHẤT JSON: `{{"items": [ ... ]}}` với đủ {len(specs)} phần tử."""

        last_err: Optional[Exception] = None
        for parse_try in range(2):
            raw = self._ask_title_ai(
                prompt,
                step_label=f"{step_prefix}_CHUNK_{chunk_idx}",
                cg_session=cg_session,
                use_chatgpt_web=use_chatgpt_web,
                acc_id=acc_id,
                timeout_sec=720,
                temperature=0.6 if parse_try == 0 else 0.4,
            )
            try:
                parsed = _extract_json_payload(raw)
                arr = parsed.get("items") if isinstance(parsed, dict) else parsed
                if isinstance(arr, list) and arr:
                    return [x for x in arr if isinstance(x, dict)]
            except Exception as exc:
                last_err = exc
        raise ValueError(f"Chunk #{chunk_idx} không trả JSON hợp lệ: {last_err}")

    def _ai_evaluate_pair_group(self, cand: Dict[str, Any], refs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if not refs:
            return []
        cand_fp = cand.get("fingerprint") or {}
        cand_block = json.dumps(
            {
                "candidate_id": cand["story_id"],
                "title_es": cand.get("title_es") or cand.get("title_ja", ""),
                "premise_vi": str(cand.get("premise_vi") or "")[:360],
                "fp": {k: str(cand_fp.get(k) or "")[:160] for k in FINGERPRINT_WEIGHTS},
            },
            ensure_ascii=False,
        )
        ref_blocks = [
            json.dumps(
                {
                    "ref_id": r["story_id"],
                    "title_es": r.get("title_es") or r.get("title_ja", ""),
                    "premise_vi": str(r.get("premise_vi") or "")[:360],
                    "fp": {k: str((r.get("fingerprint") or {}).get(k) or "")[:160] for k in FINGERPRINT_WEIGHTS},
                },
                ensure_ascii=False,
            )
            for r in refs
        ]
        prompt = f"""Bạn là trọng tài Duplicate Engine 4 tầng cho kênh Mexico Ông Già. Chấm độc lập độ trùng giữa Ứng viên và từng Tham chiếu (chọn 0, 0.25, 0.5, 0.75, 1.0 cho từng trục `s_vec`).
ỨNG VIÊN:
{cand_block}
THAM CHIẾU ({len(refs)}):
{chr(10).join(ref_blocks)}
Trả DUY NHẤT JSON `{{"pairs": [{{"ref_id":"...", "semantic_clone":false, "semantic_reason":"...", "spine_clone":false, "different_6_count":5, "s_vec":{{"relationship":0,"setting":0,"trigger":0,"conflict":0,"hidden_secret":0,"proof":0,"causal_chain":0,"reveal_ladder":0,"payoff":0,"ending_state":0}}}}]}}`."""
        raw = nr.chat_completion(prompt, root_dir=self.root_dir, temperature=0.05, max_retries=3, should_stop_cb=lambda: self._should_stop)
        parsed = _extract_json_payload(raw)
        pairs = parsed.get("pairs") if isinstance(parsed, dict) else parsed
        return [p for p in (pairs or []) if isinstance(p, dict) and p.get("ref_id")]

    def run_four_tier_duplicate_check(
        self,
        candidates: List[Dict[str, Any]],
        *,
        extra_references: Optional[List[Dict[str, Any]]] = None,
        competitor_titles: Optional[List[str]] = None,
        dup_max: float = 50.0,
        review_threshold: float = 45.0,
        progress_base: float = 65.0,
        progress_span: float = 20.0,
    ) -> Dict[str, Any]:
        with self._lock:
            arch_refs = [
                dict(it)
                for it in self._archive.get("items", {}).values()
                if str(it.get("story_id") or "") not in {c.get("story_id") for c in candidates}
            ]
        portfolio_rows = v52.load_portfolio_dna_rows(self.root_dir, arch_refs)
        comp_refs = [
            {"story_id": f"COMP-{i+1:03d}", "title_es": str(t), "title_ja": str(t), "title_norm": normalize_title_exact(t), "premise_vi": "", "fingerprint": {}}
            for i, t in enumerate(competitor_titles or []) if str(t).strip()
        ]
        all_external_refs = arch_refs + list(extra_references or []) + comp_refs
        norm_lookup = {r.get("title_norm") or normalize_title_exact(r.get("title_es") or r.get("title_ja", "")): r for r in all_external_refs if r.get("title_es") or r.get("title_ja")}

        cfg = nr.load_nine_router_config(self.root_dir)
        workers = max(1, min(6, int(cfg.get("workers", 4))))
        shortlist_by_cid: Dict[str, List[Dict[str, Any]]] = {}
        exact_or_triple_by_cid: Dict[str, Tuple[str, str, float, str]] = {}
        accepted_in_batch: List[Dict[str, Any]] = []
        pair_rows: List[Dict[str, Any]] = []

        for cand in candidates:
            cid = cand["story_id"]
            tes = cand.get("title_es") or cand.get("title_ja") or ""
            cnorm = normalize_title_exact(tes)
            cand["title_norm"] = cnorm
            exact_hit = next((r for r in accepted_in_batch if cnorm and cnorm == (r.get("title_norm") or normalize_title_exact(r.get("title_es") or r.get("title_ja", "")))), None) or norm_lookup.get(cnorm)
            if exact_hit:
                exact_or_triple_by_cid[cid] = ("FAIL", exact_hit["story_id"], 100.0, f"EXACT_DUP với {exact_hit['story_id']}")
                accepted_in_batch.append(cand)
                continue

            # Check Hard Triple V5.2 nếu có
            cv52 = cand.get("candidate_v52") or {}
            if cv52 and portfolio_rows:
                collided, ref_hit = v52.check_hard_triple_collision(cv52, portfolio_rows, branch=cv52.get("primary_branch", cv52.get("branch", "")))
                if collided:
                    exact_or_triple_by_cid[cid] = ("FAIL", ref_hit or "PORTFOLIO", 85.0, f"TRÙNG HARD TRIPLE V5.2 với {ref_hit or 'PORTFOLIO'}")
                    accepted_in_batch.append(cand)
                    continue

            scored_refs = []
            for r in accepted_in_batch + all_external_refs:
                lex = compute_title_lexical_sim(tes, r.get("title_es") or r.get("title_ja", ""))
                scored_refs.append((lex + (5.0 if r.get("fingerprint") else 0.0), lex, r))
            scored_refs.sort(key=lambda x: x[0], reverse=True)
            shortlist_by_cid[cid] = [{**r, "_lex": lex} for _, lex, r in scored_refs[:8]]
            accepted_in_batch.append(cand)

        ai_results_by_cid: Dict[str, List[Dict[str, Any]]] = {}
        cids_to_eval = [c for c in candidates if c["story_id"] in shortlist_by_cid and shortlist_by_cid[c["story_id"]]]
        if cids_to_eval:
            with ThreadPoolExecutor(max_workers=workers) as ex:
                fut_map = {ex.submit(self._ai_evaluate_pair_group, c, shortlist_by_cid[c["story_id"]]): c for c in cids_to_eval}
                for idx, fut in enumerate(as_completed(fut_map), 1):
                    c = fut_map[fut]
                    try:
                        ai_results_by_cid[c["story_id"]] = fut.result()
                    except Exception:
                        ai_results_by_cid[c["story_id"]] = []
                    self._set_state(progress=round(progress_base + progress_span * idx / len(cids_to_eval), 1))

        passed_ids, review_ids, failed_ids = [], [], []
        max_sim_all = 0.0
        for cand in candidates:
            cid = cand["story_id"]
            if cid in exact_or_triple_by_cid:
                dec, ref_id, msim, reason = exact_or_triple_by_cid[cid]
                cand.update({"dup_status": dec, "nearest_id": ref_id, "max_story_sim": msim, "dup_reason": reason})
                failed_ids.append(cid)
                max_sim_all = max(max_sim_all, msim)
                continue

            eval_map = {str(e.get("ref_id")): e for e in ai_results_by_cid.get(cid, []) if e.get("ref_id")}
            best_sim, best_ref, best_reason, hard_fail, rev_reason = 0.0, "", "Độc lập sạch", "", ""
            for ref in shortlist_by_cid.get(cid, []):
                rid = ref["story_id"]
                lex = float(ref.get("_lex", 0.0))
                ev = eval_map.get(rid)
                if ev:
                    smin, _, _ = _compute_story_sim_from_vector(ev.get("s_vec") or {})
                    spine_clone = bool(ev.get("spine_clone"))
                else:
                    smin = round(lex * 0.55, 2)
                    spine_clone = False
                pair_rows.append({"candidate_id": cid, "reference_id": rid, "lex_score": lex, "story_sim_min": smin, "spine_clone": spine_clone})
                if smin >= best_sim:
                    best_sim, best_ref = round(smin, 2), rid
                    best_reason = str((ev or {}).get("semantic_reason") or f"Sim {smin}%")
                if (smin >= dup_max or lex >= 96.0 or (spine_clone and smin >= dup_max)) and not hard_fail:
                    hard_fail = f"Trùng {smin}% >= {dup_max}% với {rid}"
                elif smin >= review_threshold and not rev_reason:
                    rev_reason = f"Gần ngưỡng ({smin}%) với {rid}"

            cand["nearest_id"] = best_ref
            cand["max_story_sim"] = best_sim
            max_sim_all = max(max_sim_all, best_sim)
            if hard_fail:
                cand.update({"dup_status": "FAIL", "dup_reason": hard_fail})
                failed_ids.append(cid)
            elif rev_reason:
                cand.update({"dup_status": "REVIEW", "dup_reason": rev_reason})
                review_ids.append(cid)
            else:
                cand.update({"dup_status": "PASS", "dup_reason": best_reason})
                passed_ids.append(cid)

        return {"passed_ids": passed_ids, "review_ids": review_ids, "failed_ids": failed_ids, "max_story_sim": max_sim_all, "pair_rows": pair_rows}

    def _finalize_item_status(self, item: Dict[str, Any], score_min: int) -> None:
        sc = int(item.get("quality_score") or 0)
        dup_st = str(item.get("dup_status") or "PENDING").upper()
        if dup_st == "FAIL":
            item["status"] = "REJECTED"
        elif sc >= score_min and dup_st in ("PASS", "REVIEW"):
            item["status"] = "ACCEPTED" if dup_st == "PASS" else "PROVISIONAL"
        elif sc >= score_min:
            item["status"] = "PROVISIONAL"
        else:
            item["status"] = "REJECTED"

    def _repair_one_item_via_ai(
        self,
        item: Dict[str, Any],
        *,
        avoid_titles_sample: List[str],
        min_score: int,
        dup_limit: float,
        cg_session: Optional[Any] = None,
        use_chatgpt_web: Optional[bool] = None,
        acc_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        prompt = f"""Sửa/nâng cấp câu chuyện Mexico Ông Già mã {item['story_id']} để đạt >= {min_score}/100 và KHÔNG trùng (< {dup_limit:.0f}%).
Tiêu đề cũ: {item.get('title_es') or item.get('title_ja')}
Lỗi hiện tại: dup={item.get('dup_reason')} | issues={item.get('score_issues')}
Tránh trùng với các tiêu đề sau: {', '.join(avoid_titles_sample[:20])}

Giữ `title_es` <= 100 ký tự tiếng Tây Ban Nha Mexico, sáng rõ vật chứng và 3 tầng Reveal.
Trả DUY NHẤT JSON object chứa đủ các trường như bản gốc (`title_es`, `title_vi`, `evidence_proof`, `proof_access`, `reveal_1`, `reveal_2`, `reveal_3`, `payoff`, `mini_outline_vi`, `fp`, `t_scores`)."""
        raw = self._ask_title_ai(prompt, step_label=f"REPAIR_{item['story_id']}", cg_session=cg_session, use_chatgpt_web=use_chatgpt_web, acc_id=acc_id, timeout_sec=360)
        parsed = _extract_json_payload(raw)
        if isinstance(parsed, dict) and isinstance(parsed.get("items"), list) and parsed["items"]:
            return parsed["items"][0]
        return parsed if isinstance(parsed, dict) else None

    def _export_batch_artifacts(
        self,
        *,
        batch_id: str,
        requested_n: int,
        items: List[Dict[str, Any]],
        research_pkg: Dict[str, Any],
        dup_summary: Dict[str, Any],
        repair_tickets: List[Dict[str, Any]],
        mode: str,
        select_all_qualified: bool = True,
    ) -> Path:
        bdir = self.batches_dir / batch_id
        bdir.mkdir(parents=True, exist_ok=True)
        handoff_dir = bdir / "12_STEP2_HANDOFF"
        handoff_dir.mkdir(parents=True, exist_ok=True)

        (bdir / "01_RESEARCH_REPORT.txt").write_text(json.dumps(research_pkg, ensure_ascii=False, indent=2), encoding="utf-8")
        title_blocks = [
            f"{it.get('batch_alias', 'P00')} — {it.get('title_es') or it.get('title_ja')}\nVI: {it.get('title_vi', '')}\nScore: {it.get('quality_score')}/100 | Dup: {it.get('dup_status')} ({it.get('max_story_sim')}%) | Status: {it.get('status')}"
            for it in items
        ]
        (bdir / "02_TITLES.txt").write_text("\n\n".join(title_blocks), encoding="utf-8")
        arch_cols = ["story_id", "batch_id", "pillar", "style_id", "seed_card_id", "title_es", "title_vi", "quality_score", "dup_status", "max_story_sim", "status"]
        _write_csv_bom(bdir / "03_TITLE_ARCHIVE.csv", arch_cols, items)
        _write_csv_bom(bdir / "04_SCORECARD.csv", ["story_id", "quality_score", "capacity_gate", "dup_status", "status"], items)
        _write_csv_bom(bdir / "05_DUPLICATE_MATRIX.csv", ["candidate_id", "reference_id", "lex_score", "story_sim_min", "spine_clone"], dup_summary.get("pair_rows", []))
        (bdir / "06_REPAIR_TICKETS.json").write_text(json.dumps(repair_tickets, ensure_ascii=False, indent=2), encoding="utf-8")
        (bdir / "07_DIV_DIVERSITY.json").write_text(json.dumps({"total": len(items)}, ensure_ascii=False), encoding="utf-8")
        qualified = [it for it in items if it.get("status") in ("ACCEPTED", "PROVISIONAL")]
        selected = qualified if select_all_qualified else qualified[:requested_n]
        (bdir / "08_SELECTED_TOP.txt").write_text("\n".join(f"{it['story_id']} | {it.get('title_es') or it.get('title_ja')}" for it in selected), encoding="utf-8")
        (bdir / "09_TITLE_GATE_LEDGER.txt").write_text(json.dumps(dup_summary, ensure_ascii=False, indent=2), encoding="utf-8")
        (bdir / "10_SOURCE_LEDGER.json").write_text(json.dumps(research_pkg.get("source_ledger", []), ensure_ascii=False, indent=2), encoding="utf-8")

        for it in items:
            (handoff_dir / f"{it['story_id']}.txt").write_text(self._build_handoff_context_for_step3(it), encoding="utf-8")

        manifest = {
            "batch_id": batch_id,
            "created_at": _now_iso_tz(),
            "mode": mode,
            "requested": requested_n,
            "generated": len(items),
            "accepted": sum(1 for it in items if it.get("status") == "ACCEPTED"),
            "provisional": sum(1 for it in items if it.get("status") == "PROVISIONAL"),
            "qualified_count": len(qualified),
            "selected_top_count": len(selected),
            "review": sum(1 for it in items if it.get("dup_status") == "REVIEW"),
            "rejected": sum(1 for it in items if it.get("status") == "REJECTED"),
        }
        _atomic_write_json(bdir / "11_BATCH_MANIFEST.json", manifest)
        return bdir

    def _build_handoff_context_for_step3(self, item: Dict[str, Any]) -> str:
        t = item.get("title_es") or item.get("title_ja") or ""
        return "\n".join([
            f"STORY_ID: {item.get('story_id', '')}",
            f"LOCKED_TITLE: {t}",
            f"DICH_Y_VIET: {item.get('title_vi', '')}",
            f"PILLAR: {item.get('pillar', '')} | STYLE: {item.get('style_id', '')} | MECH: {item.get('mechanism_id', '')}",
            f"SEED_V52: {json.dumps(item.get('candidate_v52') or {}, ensure_ascii=False)}",
            f"EVIDENCE_PROOF: {item.get('evidence_proof', '')}",
            f"REVEAL_1: {item.get('reveal_1', '')}",
            f"REVEAL_2: {item.get('reveal_2', '')}",
            f"REVEAL_3: {item.get('reveal_3', '')}",
            f"PAYOFF: {item.get('payoff', '')}",
            f"MINI_OUTLINE_VI: {item.get('mini_outline_vi', '')}",
        ])

    def run_generate_50_sync(
        self,
        *,
        count: Optional[int] = None,
        raw_count: Optional[int] = None,
        auto_fill: Optional[bool] = None,
        select_all_qualified: Optional[bool] = None,
        keywords: Optional[List[str]] = None,
        seed_categories: Optional[List[str]] = None,
        rotate_keywords: Optional[bool] = None,
        use_story_cards: Optional[bool] = None,
        competitor_channels: Optional[List[str]] = None,
        vidiq_raw_import: Optional[str] = None,
        run_research: Optional[bool] = None,
        dup_max: Optional[float] = None,
        score_min: Optional[int] = None,
        repair_max: Optional[int] = None,
        use_chatgpt_web: Optional[bool] = None,
        acc_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        cfg = self.get_config()
        target_n = max(1, min(150, int(count if count is not None else cfg.get("default_count", 50))))
        initial_raw_n = max(target_n, min(150, int(raw_count if raw_count is not None else cfg.get("raw_generate_count", target_n))))
        do_select_all = cfg.get("select_all_qualified", True) if select_all_qualified is None else bool(select_all_qualified)
        active_cats = normalize_seed_categories(seed_categories if seed_categories is not None else cfg.get("seed_categories"))
        kw_pool = [str(k).strip() for k in (keywords or cfg.get("keywords") or DEFAULT_TOPIC_KEYWORDS) if str(k).strip()]
        chunk_sz = max(5, min(30, int(cfg.get("chunk_size", 10))))
        dup_limit = float(dup_max if dup_max is not None else cfg.get("dup_max", 50.0))
        review_thresh = min(float(cfg.get("review_threshold", 45.0)), dup_limit)
        min_score = max(50, min(98, int(score_min if score_min is not None else cfg.get("score_min", 90))))
        max_repairs = int(repair_max if repair_max is not None else cfg.get("repair_max", 2))
        do_research = cfg.get("auto_research_before_generate", True) if run_research is None else bool(run_research)
        use_cg = cfg.get("use_chatgpt_web", True) if use_chatgpt_web is None else bool(use_chatgpt_web)
        target_acc = str(acc_id or cfg.get("chatgpt_acc_id") or "acc_1")
        do_cards = cfg.get("use_story_cards", True) if use_story_cards is None else bool(use_story_cards)

        active_sess: Optional[Any] = None
        if use_cg:
            active_sess = cgweb.ChatGPTWebSession(
                project_id="TITLE_RESEARCH",
                acc_id=target_acc,
                cg_project_url=stps.resolve_project_url_for_account(cfg, target_acc) or None,
            )

        try:
            if use_cg and active_sess is not None:
                proj_info = self.ensure_title_project(acc_id=target_acc, project_name=cfg.get("title_project_name"), existing_session=active_sess)
                target_acc = str(proj_info.get("acc_id") or target_acc)
            self.sync_existing_projects_and_kho()

            if do_research or not self._archive.get("last_research"):
                research_pkg = self.run_research_sync(keywords=keywords, competitor_channels=competitor_channels, vidiq_raw_import=vidiq_raw_import, seed_categories=active_cats, rotate_keywords=rotate_keywords, cg_session=active_sess, use_chatgpt_web=use_cg, acc_id=target_acc)
            else:
                research_pkg = self._archive["last_research"]

            batch_id = f"BMX{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}"
            specs = self._build_slot_specs(initial_raw_n, research_pkg)
            slot_cards = self._reserve_story_seed_cards(len(specs), seed_categories=active_cats, keywords_pool=kw_pool) if do_cards else [None] * len(specs)
            with self._lock:
                avoid_samples = [str(it.get("title_es") or it.get("title_ja") or "") for it in list(self._archive.get("items", {}).values())[-40:] if (it.get("title_es") or it.get("title_ja"))]

            generated_records: List[Dict[str, Any]] = []
            for start in range(0, len(specs), chunk_sz):
                if self._should_stop:
                    break
                c_idx = (start // chunk_sz) + 1
                sub_specs = specs[start : start + chunk_sz]
                sub_cards = slot_cards[start : start + chunk_sz]
                self._set_state(progress=round(10 + 48 * start / max(1, len(specs)), 1), step=f"Sinh tiêu đề chunk #{c_idx}", message=f"Đang sinh chunk #{c_idx} ({len(sub_specs)} tiêu đề es-MX V5.2)...")
                raw_items = self._generate_chunk_via_ai(batch_id=batch_id, chunk_idx=c_idx, specs=sub_specs, research_pkg=research_pkg, avoid_titles_sample=avoid_samples, min_score=min_score, slot_cards=sub_cards, cg_session=active_sess, use_chatgpt_web=use_cg, acc_id=target_acc)
                for offset, raw_it in enumerate(raw_items):
                    card_for_item = sub_cards[offset] if offset < len(sub_cards) else None
                    sid = self._alloc_story_id(batch_id)
                    alias = f"P{len(generated_records)+1:02d}"
                    rec = self._hydrate_generated_record(raw_it, story_id=sid, alias_id=alias, batch_id=batch_id, research_pkg=research_pkg, slot_card=card_for_item)
                    generated_records.append(rec)
                    t_cur = rec.get("title_es") or rec.get("title_ja")
                    if t_cur:
                        avoid_samples.append(t_cur)

            if not generated_records:
                raise RuntimeError("Không sinh được tiêu đề nào.")

            comp_titles = [v.get("title", "") for v in research_pkg.get("outliers", []) if v.get("title")]
            dup_res = self.run_four_tier_duplicate_check(generated_records, competitor_titles=comp_titles, dup_max=dup_limit, review_threshold=review_thresh, progress_base=62.0, progress_span=20.0)
            for rec in generated_records:
                self._finalize_item_status(rec, min_score)

            repair_tickets: List[Dict[str, Any]] = []
            if cfg.get("auto_repair_after_check", True) and max_repairs > 0 and not self._should_stop:
                for rnd in range(1, max_repairs + 1):
                    need_fix = [it for it in generated_records if it.get("status") == "REJECTED"]
                    if not need_fix or self._should_stop:
                        break
                    for it in need_fix:
                        if self._should_stop:
                            break
                        fixed = self._repair_one_item_via_ai(it, avoid_titles_sample=avoid_samples, min_score=min_score, dup_limit=dup_limit, cg_session=active_sess, use_chatgpt_web=use_cg, acc_id=target_acc)
                        if fixed:
                            re_rec = self._hydrate_generated_record(fixed, story_id=it["story_id"], alias_id=it["batch_alias"], batch_id=batch_id, research_pkg=research_pkg, revision=int(it.get("revision", 1)) + 1)
                            it.update(re_rec)
                            repair_tickets.append({"story_id": it["story_id"], "round": rnd, "new_title": it.get("title_es")})
                    dup_res = self.run_four_tier_duplicate_check(generated_records, competitor_titles=comp_titles, dup_max=dup_limit, review_threshold=review_thresh, progress_base=82.0, progress_span=12.0)
                    for rec in generated_records:
                        self._finalize_item_status(rec, min_score)

            bdir = self._export_batch_artifacts(batch_id=batch_id, requested_n=target_n, items=generated_records, research_pkg=research_pkg, dup_summary=dup_res, repair_tickets=repair_tickets, mode="FULL" if do_research else "GENERATE", select_all_qualified=do_select_all)
            manifest = json.loads((bdir / "11_BATCH_MANIFEST.json").read_text(encoding="utf-8"))
            with self._lock:
                for rec in generated_records:
                    self._archive["items"][rec["story_id"]] = rec
                self._archive["batches"][batch_id] = manifest
                self._state["last_batch_id"] = batch_id
                self._save_archive()

            self._set_state(
                running=False,
                progress=100,
                step=f"Hoàn tất {len(generated_records)} tiêu đề es-MX",
                message=f"✅ Đợt {batch_id}: Đạt {manifest['qualified_count']}/{len(generated_records)} tiêu đề (>= {min_score}đ & trùng < {dup_limit:g}%).",
            )
            return {"ok": True, "batch": manifest, "items": generated_records, "export_dir": str(bdir)}
        finally:
            if active_sess is not None:
                try:
                    active_sess.close_session_tab(keep_open=False)
                except Exception:
                    pass

    def start_background_task(self, mode: str, kwargs: Dict[str, Any]) -> Dict[str, Any]:
        with self._task_lock:
            with self._lock:
                if self._state.get("running"):
                    raise RuntimeError("Đang có tác vụ Nghiên cứu / Tạo tiêu đề chạy ngầm.")
                self._should_stop = False
                self._state.update({"running": True, "mode": mode, "progress": 2, "step": f"Khởi động {mode}", "message": f"Đang chạy {mode}...", "error": ""})

        def _worker() -> None:
            try:
                if mode == "RESEARCH_ONLY":
                    pkg = self.run_research_sync(**kwargs)
                    self._set_state(running=False, progress=100, step="Hoàn tất Nghiên cứu MX", message=f"✅ Xong Nghiên cứu es-MX ({len(pkg['suggestions'])} gợi ý Autocomplete MX, {len(pkg['outliers'])} video quan sát).")
                elif mode == "GENERATE_50":
                    self.run_generate_50_sync(**kwargs)
                else:
                    raise ValueError(f"Mode không hỗ trợ: {mode}")
            except Exception as exc:
                log_error("CLUSTER", f"[TitleEngineMX:{mode}] Lỗi: {exc}", exc=exc)
                self._set_state(running=False, error=str(exc), step="Lỗi tác vụ", message=f"❌ Lỗi: {exc}")

        threading.Thread(target=_worker, daemon=True, name=f"TitleEngineMX-{mode}").start()
        return {"ok": True, "mode": mode}

    def check_external_titles_sync(self, raw_text: str, dup_max: float = 50.0) -> Dict[str, Any]:
        lines = [ln.strip() for ln in str(raw_text or "").splitlines() if ln.strip()]
        if not lines:
            raise ValueError("Chưa nhập tiêu đề nào để kiểm tra.")
        self.sync_existing_projects_and_kho()
        cands = []
        for idx, ln in enumerate(lines):
            clean = re.sub(r"^(?:MX-[\w-]+|M\d+|P\d+)\s*[—–\-:|]\s*", "", ln).strip()
            if not clean:
                continue
            cands.append({
                "story_id": f"CHK-{idx+1:03d}",
                "title_id": f"CHK-{idx+1:03d}-A",
                "batch_alias": f"C{idx+1:02d}",
                "title_es": clean,
                "title_ja": clean,
                "title_norm": normalize_title_exact(clean),
                "premise_vi": "",
                "fingerprint": {},
            })
        if not cands:
            raise ValueError("Không trích xuất được tiêu đề hợp lệ nào.")
        res = self.run_four_tier_duplicate_check(cands, dup_max=dup_max, review_threshold=max(25.0, dup_max - 5.0))
        return {"ok": True, "batch_id": f"CHK-{dt.datetime.now().strftime('%H%M%S')}", "items": cands, "summary": res}

    def push_titles_to_outlines(
        self,
        story_ids: List[str],
        *,
        run_outlines_now: bool = False,
        ai_provider: str = "chatgpt_web",
        preferred_acc_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if self.adas_engine is None:
            raise RuntimeError("Thiếu kết nối ADASScriptEngine.")
        picked_ids = [str(x).strip() for x in story_ids if str(x).strip()]
        if not picked_ids:
            raise ValueError("Chưa chọn tiêu đề nào.")

        with self._lock:
            selected_recs: List[Dict[str, Any]] = []
            for sid in picked_ids:
                it = self._archive["items"].get(sid)
                if not it:
                    continue
                if str(it.get("status") or "").upper() in BLOCKED_ARCHIVE_STATUSES:
                    raise ValueError(f"Mã {sid} đang bị REJECTED/RETIRED — không được đẩy sang viết.")
                selected_recs.append(dict(it))
        if not selected_recs:
            raise ValueError("Không tìm thấy tiêu đề hợp lệ.")

        deleted_ma = self.adas_engine._load_deleted_ids() if hasattr(self.adas_engine, "_load_deleted_ids") else set()
        pushed_ma_ids: List[str] = []
        new_ideas: List[Dict[str, Any]] = []
        seq_num = 1

        engine_lock = getattr(self.adas_engine, "_lock", self._lock)
        with self._lock, engine_lock:
            ideas = self.adas_engine.load_saved_ideas()
            existing_ma = {str(x.get("ma_id") or "") for x in ideas}
            for rec in selected_recs:
                linked_id = str(rec.get("linked_ma_id") or "").strip()
                if linked_id and linked_id in existing_ma:
                    linked_dir = self.adas_engine.projects_dir / linked_id
                    if linked_dir.exists() and not (linked_dir / ".deleted_by_user").exists():
                        if hasattr(self.adas_engine, "_unmark_ids_deleted"):
                            self.adas_engine._unmark_ids_deleted([linked_id])
                        pushed_ma_ids.append(linked_id)
                        continue
                while f"MX{seq_num:04d}" in existing_ma or f"MX{seq_num:04d}" in deleted_ma or (self.adas_engine.projects_dir / f"MX{seq_num:04d}").exists():
                    seq_num += 1
                ma_id = f"MX{seq_num:04d}"
                seq_num += 1
                existing_ma.add(ma_id)
                tes = rec.get("title_es") or rec.get("title_ja") or ""
                handoff_txt = self._build_handoff_context_for_step3(rec)
                cand_v52 = rec.get("candidate_v52") or {}
                idea_obj: Dict[str, Any] = {
                    "ma_id": ma_id,
                    "channel_key": "padre_mx",
                    "draft_title_ja": tes,
                    "locked_title": tes,
                    "title_es": tes,
                    "dich_y_tieu_de_vi": rec.get("title_vi", ""),
                    "story_synopsis": rec.get("mini_outline_vi", ""),
                    "summary_vi": rec.get("mini_outline_vi", ""),
                    "title_engine_story_id": rec["story_id"],
                    "title_engine_batch_id": rec.get("batch_id", ""),
                    "title_handoff_context": handoff_txt,
                    "candidate_v52": cand_v52,
                    "needs_manual_approval": True,
                    "approved_for_script": False,
                    "approval_status": "PENDING_REVIEW",
                    "has_outline": False,
                    "has_script": False,
                    "has_seo": False,
                    "has_green": False,
                    "status": "SAVED",
                    "current_step": "📥 Từ Kho Tiêu Đề MX — Chờ chạy Dàn Ý",
                }
                proj_dir = self.adas_engine.projects_dir / ma_id
                proj_dir.mkdir(parents=True, exist_ok=True)
                try:
                    (proj_dir / ".deleted_by_user").unlink(missing_ok=True)
                except Exception:
                    pass
                _atomic_write_json(proj_dir / "idea_info.json", idea_obj)
                if cand_v52:
                    _atomic_write_json(proj_dir / "candidate_v52.json", cand_v52)
                    v52.reserve_concept(self.root_dir, ma_id, cand_v52)
                (proj_dir / "title_handoff_22_fields.txt").write_text(handoff_txt, encoding="utf-8")

                arch_ref = self._archive["items"].get(rec["story_id"])
                if arch_ref:
                    arch_ref["linked_ma_id"] = ma_id
                    arch_ref["status"] = "SENT_TO_OUTLINE"
                    arch_ref["pushed_at"] = _now_iso_tz()
                new_ideas.append(idea_obj)
                pushed_ma_ids.append(ma_id)

            if new_ideas:
                if hasattr(self.adas_engine, "_unmark_ids_deleted"):
                    self.adas_engine._unmark_ids_deleted([x["ma_id"] for x in new_ideas])
                ideas = new_ideas + ideas
                self.adas_engine.save_ideas_list(ideas)
                self.adas_engine._last_disk_sync_ts = time.time()
                self._save_archive()

        run_res = None
        if run_outlines_now and pushed_ma_ids:
            run_res = self.adas_engine.start_run_ideas_async(
                ma_ids=pushed_ma_ids,
                auto_produce_video=False,
                preferred_acc_id=preferred_acc_id,
                ai_provider=ai_provider,
                only_outline=True,
            )
        run_started = bool(run_res and run_res.get("ok"))
        run_error = ""
        if run_outlines_now and pushed_ma_ids and not run_started:
            run_error = str((run_res or {}).get("message") or "Không thể tự khởi chạy luồng viết Dàn Ý.")
        return {
            "ok": True,
            "pushed_count": len(pushed_ma_ids),
            "ma_ids": pushed_ma_ids,
            "run_started": run_started,
            "run_error": run_error,
            "run_result": run_res,
        }
