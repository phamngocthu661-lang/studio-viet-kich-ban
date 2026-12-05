# -*- coding: utf-8 -*-
"""
NHẬT_DRAMA — Japanese Long-Form Title Research, 50-Title Batch Generation,
Persistent Archive & 4-Tier Duplicate Engine (v1.0).

Tích hợp chuẩn hóa vào APP_VIET_KICH_BAN:
- Nghiên cứu thị trường Nhật (YouTube Autocomplete JP, yt-dlp Search/Competitor Outliers,
  tùy chọn nhập CSV/text vidIQ/Nexlev, tổng hợp & tìm kiếm trực tuyến qua 1 Project ChatGPT Web riêng biệt `Project-only`).
- Sinh lô 50 tiêu đề (theo chunk qua Project ChatGPT Web riêng biệt) phân bổ 5 Pillar & Style S01..S24,
  yêu cầu đạt ngưỡng tối thiểu >= 90/100 kèm Mini-Outline, 3 lớp Reveal, Vật chứng/quyền tiếp cận và 10 trường Dấu vân tay.
- Lưu trữ bền vững toàn bộ tiêu đề (kể cả REJECTED) tại `lich_su_truyen/title_archive.json`
  và tự động đồng bộ từ `projects_kho/` + `KHO_PHAN_LOAI/`.
- Tự động Check Trùng 4 tầng qua 9router (Exact, Lexical 2/3-gram, Semantic, 10-field STORY_SIM + 4/6 Rule)
  ngay sau mỗi lần tạo và Auto-Repair lại trên Project ChatGPT Web (tối đa 2 vòng) + xuất đủ 12 file Master Prompt v1.0.
- Handoff 22 trường sang Tab 1 chạy STEP 3 Dàn ý (luôn khóa chờ user kiểm tra mới cho viết KB).
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import math
import os
import re
import statistics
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
from .cg_project_manager import _atomic_write_json
from .logger_service import log_error, log_info, log_warn
from .story_seed_library import (
    ALL_SEED_CATEGORY_IDS,
    EXPANDED_TOPIC_KEYWORDS,
    JP_DRAMA_PROP_CUES,
    KEYWORD_TO_CATEGORY,
    LEGACY_DEFAULT_KEYWORDS_V1,
    SEED_CATEGORIES,
    allocate_story_seed_cards,
    build_shuffled_keyword_pack,
    get_seed_catalog_info,
    normalize_seed_categories,
    select_rotated_research_keywords,
)


# ==============================================================================
# 1. CẤU HÌNH MẶC ĐỊNH & CHUẨN NGHIÊN CỨU NHẬT_DRAMA v1.0
# ==============================================================================

PILLAR_SPECS: List[Tuple[str, str, int]] = [
    ("secret_gratitude", "Bí mật gia đình & Ân nghĩa", 30),
    ("inlaw_betrayal_divorce", "Mẹ chồng nàng dâu / Phản bội / Ly hôn", 25),
    ("dignity_reversal", "Bị xem thường & Đảo ngược phẩm giá", 20),
    ("domestic_mystery", "Bí ẩn đời thường trong gia đình", 15),
    ("mature_romance", "Tình cảm tuổi xế chiều / Tái hợp", 10),
]

STYLE_CATALOG: List[Tuple[str, str]] = [
    ("S01", "Quote humiliation (Lời thoại mở đầu gây bất công)"),
    ("S02", "Silent dignity (Im lặng rời đi / hành động trầm tĩnh)"),
    ("S03", "Found object (Phát hiện kỷ vật / chứng từ bất thường)"),
    ("S04", "Delayed letter (Thư / bưu phẩm đến muộn sau nhiều năm)"),
    ("S05", "Reunion (Gặp lại người xưa mở ra ký ức sai)"),
    ("S06", "Mistaken kindness (Ân nghĩa bị hiểu lầm nhiều năm)"),
    ("S07", "Sacrifice (Hy sinh thầm lặng bị coi là vô ích)"),
    ("S08", "Reversal of obligation (Người mang ơn lại bị đòi nợ)"),
    ("S09", "Domestic anomaly (Chi tiết lạ trong sinh hoạt gia đình)"),
    ("S10", "Public accusation (Lời buộc tội trước họ hàng / cộng đồng)"),
    ("S11", "Workplace/craft credit (Tranh công nghề truyền thống / việc làm)"),
    ("S12", "Family ceremony (Biến cố ngay lễ giỗ / Tết / đám cưới / tang lễ)"),
    ("S13", "Deadline decision (Giới hạn thời gian buộc chọn giữ hay buông)"),
    ("S14", "Generational misunderstanding (Khoảng cách cha mẹ – con cháu)"),
    ("S15", "Mature second chance (Cơ hội tuổi xế chiều không cần hào nhoáng)"),
    ("S16", "Community secret (Bí mật của khu phố / hội đồng hương / cửa hàng)"),
    ("S17", "Past promise (Lời hứa cũ đến hạn kiểm chứng)"),
    ("S18", "Quiet justice (Công bằng đến từ ghi chép & lựa chọn có giá)"),
    ("S19", "Record contradiction (Hai chứng từ / sổ sách mâu thuẫn nhau)"),
    ("S20", "Moral choice (Từ chối lợi ích không xứng để giữ phẩm giá)"),
    ("S21", "Third-person witness (Chứng kiến bình tĩnh từ ngôi thứ 3)"),
    ("S22", "Chronological gap (Khoảng trống thời gian nhiều năm chưa khớp)"),
    ("S23", "Sensory clue (Dấu vết thói quen / mùi hương / đồ dùng hàng ngày)"),
    ("S24", "Inheritance without windfall (Di sản nghề / trách nhiệm không phải tiền tỷ)"),
]

DEFAULT_MECHANISMS: List[Dict[str, str]] = [
    {
        "id": "M01",
        "name": "Hy sinh bị hiểu nhầm → Bằng chứng gốc → Trả lại phẩm giá",
        "relation": "義母と嫁 / 親子",
        "wound": "Bị coi là kẻ ăn bám hoặc gây phiền phức suốt nhiều năm",
        "trigger": "Bị loại khỏi lễ gia đình hoặc ép dọn đi",
        "proof": "Sổ ghi chép / biên lai chuyển khoản / nhật ký chăm sóc gốc",
        "gap": "Gia đình chỉ nhìn bề nổi chi phí, không thấy người gánh nợ thực sự",
        "reveal_ladder": "R1 lệch số liệu -> R2 người trả chi phí thật -> R3 lựa chọn giữ phẩm giá & rời đi",
        "payoff": "Phục hồi danh dự và tự chủ cuộc sống",
    },
    {
        "id": "M02",
        "name": "Tưởng phản bội → Mâu thuẫn chứng từ → Trách nhiệm thực",
        "relation": "夫婦 / 元夫婦 / 兄弟",
        "wound": "Nghi ngờ người thân bỏ rơi hoặc biển thủ trong quá khứ",
        "trigger": "Tìm thấy hồ sơ giao dịch / thư chưa gửi khi thu dọn nhà",
        "proof": "Hợp đồng bảo lãnh / phiếu sửa chữa / sổ tiết kiệm đứng tên người khác",
        "gap": "Nửa sự thật che giấu mục đích bảo vệ",
        "reveal_ladder": "R1 khoản tiền thiếu -> R2 người đứng ra gánh thay -> R3 lý do im lặng thực sự",
        "payoff": "Hòa giải có điều kiện hoặc sửa sai hậu quả",
    },
    {
        "id": "M03",
        "name": "Tài sản / cửa hàng bị tranh → Lịch sử sử dụng → Chọn không vì tiền",
        "relation": "兄弟 / 店主と常連 / 継親と子",
        "wound": "Công sức giữ nghề / giữ nhà bị xem là lỗi thời",
        "trigger": "Quyết định bán hoặc đóng cửa đột ngột trước ngày kỷ niệm",
        "proof": "Sổ đặt hàng / danh sách đóng góp khu phố / bảng vẽ kỹ thuật",
        "gap": "Sổ sách kế toán ngắn hạn bỏ qua nghĩa vụ đã cam kết",
        "reveal_ladder": "R1 đơn hàng còn tồn -> R2 cam kết với cộng đồng -> R3 giao kèo bàn giao không vụ lợi",
        "payoff": "Giữ di sản nghề & phân chia trách nhiệm công bằng",
    },
    {
        "id": "M04",
        "name": "Gặp lại sau nhiều năm → Ký ức sai → Nghĩa vụ từng bị quên",
        "relation": "幼なじみ / 恩師と教え子 / 介護者と利用者",
        "wound": "Mang mặc cảm có lỗi hoặc bị đối xử lạnh nhạt trong quá khứ",
        "trigger": "Cuộc hẹn ở nhà ga / nhà dưỡng lão / lễ giỗ",
        "proof": "Vé tàu / ảnh cũ mặt sau có ghi chú / phiếu gửi đồ bị bỏ quên",
        "gap": "Cả hai nhớ sai thời điểm & người hủy hẹn",
        "reveal_ladder": "R1 manh mối ngày tháng -> R2 rào cản bên thứ ba -> R3 hoàn thành lời hứa còn dang dở",
        "payoff": "Trả ơn và khép lại hối tiếc tuổi già",
    },
    {
        "id": "M05",
        "name": "Bí ẩn đồ vật bình thường → Nguồn gốc hợp lý → Đổi quan hệ",
        "relation": "祖父母と孫 / 父娘 / 近所の人",
        "wound": "Sự xa cách lạnh lẽo che giấu nỗi sợ mất người thân",
        "trigger": "Sửa hoặc trả lại một vật dụng cũ tưởng vô giá trị",
        "proof": "Biên nhận tiệm sửa / hộp kim chỉ / sổ tay lịch trực viết tay",
        "gap": "Người trong nhà tưởng món đồ chỉ là đồ bỏ đi",
        "reveal_ladder": "R1 dấu vết chỉnh sửa -> R2 người giữ bí mật suốt nhiều năm -> R3 thông điệp thực sự gửi lại",
        "payoff": "Chọn tình thân không huyết thống / nối lại tin tưởng",
    },
    {
        "id": "M06",
        "name": "Đòi nợ ân tình ngược → Đối chiếu công lao thực → Ngừng chu cấp",
        "relation": "義父婿 / 同僚 / 兄弟",
        "wound": "Người âm thầm giúp đỡ bị chính kẻ mang ơn sỉ nhục nơi đông người",
        "trigger": "Bữa tiệc / buổi họp họ yêu cầu ký giấy từ bỏ quyền lợi",
        "proof": "Sao kê chuyển tiền định kỳ / hồ sơ bảo lãnh thuê nhà / ảnh hiện trường",
        "gap": "Kẻ hưởng lợi không biết nguồn bảo trợ đến từ ai",
        "reveal_ladder": "R1 nguồn bảo lãnh ngưng -> R2 lộ người từng gánh đỡ -> R3 tự rút lui giữ tôn nghiêm",
        "payoff": "Tự chủ tuổi già & kẻ vô ơn tự gánh hậu quả",
    },
]

CORE_SEED_KEYWORDS = [
    "感動する話",
    "感動する話 朗読",
    "スカッとする話",
    "スカッとする話 朗読",
    "感動ストーリー",
]

DEFAULT_TOPIC_KEYWORDS = list(EXPANDED_TOPIC_KEYWORDS)

NOISE_KEYWORD_TERMS = (
    "bgm",
    "music",
    "ピアノ",
    "歌詞",
    "アニメ",
    "mad",
    "ニュース",
    "速報",
    "弁護士相談",
    "ゲーム実況",
    "tiktok",
)

AVAILABLE_ARCHIVE_STATUSES = {"PROVISIONAL", "ACCEPTED", "REVIEW", "DRAFT"}
DISPATCHED_ARCHIVE_STATUSES = {"SENT_TO_OUTLINE", "RESERVED", "LOCKED", "SCRIPTING", "PUBLISHED"}
BLOCKED_ARCHIVE_STATUSES = {"REJECTED", "RETIRED"}

FINGERPRINT_WEIGHTS: Dict[str, int] = {
    "relationship": 8,
    "setting": 5,
    "trigger": 10,
    "conflict": 10,
    "hidden_secret": 15,
    "proof": 10,
    "causal_chain": 15,
    "reveal_ladder": 12,
    "payoff": 10,
    "ending_state": 5,
}

SIX_DIFFERENCE_AXES = ("relation", "setting", "trigger", "secret", "proof", "payoff")

TITLE_SCORE_WEIGHTS: Dict[str, int] = {
    "T1": 15,  # Curiosity / open loop
    "T2": 12,  # Emotional stake
    "T3": 10,  # Instant clarity
    "T4": 10,  # Specificity / proof
    "T5": 10,  # Native Japanese
    "T6": 10,  # Promise-premise fit
    "T7": 12,  # Originality
    "T8": 10,  # Longform potential
    "T9": 6,   # Plausibility
    "T10": 5,  # Packaging / visual potential
}

HANDOFF_22_FIELDS = [
    "MÃ_ID",
    "ƯU_TIÊN",
    "LONGFORM_CAPACITY_STEP1",
    "TIÊU_ĐỀ_NHẬT_NHÁP_CHƯA_KHÓA",
    "DỊCH_Ý_TIÊU_ĐỀ_VI",
    "QUAN_HỆ_NHÂN_VẬT",
    "NHÓM_CHỦ_ĐỀ",
    "BỐI_CẢNH_SỰ_KIỆN",
    "XUNG_ĐỘT_MỞ_ĐẦU",
    "PREMISE_GỐC_STEP1",
    "CÂU_HỎI_CẦN_TRẢ_LỜI",
    "VẬT_CHỨNG_GIEO_TRƯỚC",
    "REVEAL_LỚP_MỘT_ĐỀ_XUẤT",
    "REVEAL_LỚP_HAI_ĐỀ_XUẤT",
    "REVEAL_LỚP_BA_ĐỀ_XUẤT",
    "PAYOFF_CẢM_XÚC_DỰ_KIẾN",
    "CƠ_CHẾ_STORY_STEP1",
    "TỪ_KHÓA_NHẬT_GỢI_Ý_CHƯA_XÁC_MINH_VOLUME",
    "LÝ_DO_CÓ_THỂ_VIẾT_DÀI_HOẶC_RỦI_RO",
    "LƯU_Ý_LOGIC_PHÁP_LÝ_Y_TẾ",
    "GÓC_THUMBNAIL_ĐỀ_XUẤT",
    "RESEARCH_SOURCE",
]

DEFAULT_TITLE_ENGINE_CONFIG: Dict[str, Any] = {
    "default_count": 100,
    "raw_generate_count": 100,
    "auto_fill_until_target": False,
    "select_all_qualified": True,
    "max_fill_rounds": 4,
    "chunk_size": 10,
    "dup_max": 50.0,
    "review_threshold": 48.0,
    "score_min": 90,
    "top_threshold": 93,
    "repair_max": 2,
    "auto_research_before_generate": True,
    "auto_repair_after_check": True,
    "use_ytdlp_search": True,
    "use_chatgpt_web": True,
    "chatgpt_acc_id": "acc_1",
    "title_project_url": "",
    "title_project_name": "NHAT_TIM_TIEU_DE",
    "keywords": list(DEFAULT_TOPIC_KEYWORDS),
    "seed_categories": list(ALL_SEED_CATEGORY_IDS),
    "rotate_research_keywords": True,
    "research_batch_size": 14,
    "use_story_cards": True,
    "competitor_channels": [],
    "vidiq_raw_import": "",
}


# ==============================================================================
# 2. HÀM TIỆN ÍCH CHUẨN HÓA, TƯƠNG ĐỒNG LEXICAL & PARSE JSON
# ==============================================================================


def _now_iso_tz() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _today_ymd() -> str:
    return dt.datetime.now().strftime("%Y%m%d")


def normalize_title_exact(title: str) -> str:
    """
    Tầng 1 EXACT: NFKC (full/halfwidth), casefold Latin, giữ Unicode Letters/Numbers/Marks (L/N/M),
    loại bỏ whitespace, dấu câu và ký hiệu.
    """
    s = unicodedata.normalize("NFKC", str(title or "")).casefold()
    out = [ch for ch in s if unicodedata.category(ch)[:1] in ("L", "N", "M")]
    return "".join(out)


def _char_ngrams(text: str, n: int) -> Counter:
    norm = normalize_title_exact(text)
    if not norm:
        return Counter()
    if len(norm) < n:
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
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return float(dot / (na * nb))


def compute_title_lexical_sim(title_a: str, title_b: str) -> float:
    """
    Tầng 2 LEXICAL: 0.4 * cosine(char 2-gram) + 0.6 * cosine(char 3-gram), nhân 100.
    """
    if not title_a or not title_b:
        return 0.0
    cos2 = _counter_cosine(_char_ngrams(title_a, 2), _char_ngrams(title_b, 2))
    cos3 = _counter_cosine(_char_ngrams(title_a, 3), _char_ngrams(title_b, 3))
    return round((0.4 * cos2 + 0.6 * cos3) * 100.0, 2)


def allocate_pillar_counts(total_count: int) -> List[Tuple[str, str, int]]:
    """Phân bổ số nguyên đủ `total_count` theo tỷ lệ 30/25/20/15/10% bằng Largest Remainder."""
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


def _salvage_json_objects_from_broken_array(txt: str) -> Optional[Dict[str, Any]]:
    """Vớt từng object JSON hợp lệ bên trong mảng items/pairs bị cắt cụt hoặc lỗi 1 vài phần tử."""
    decoder = json.JSONDecoder(strict=False)
    recovered: List[Dict[str, Any]] = []
    pos = 0
    n = len(txt)
    while pos < n:
        brace = txt.find("{", pos)
        if brace == -1:
            break
        try:
            obj, end_idx = decoder.raw_decode(txt, brace)
            if isinstance(obj, dict) and ("title_ja" in obj or "ref_id" in obj or "mechanisms" in obj):
                if "title_ja" in obj or "ref_id" in obj:
                    recovered.append(obj)
                pos = end_idx
                continue
        except Exception:
            pass
        pos = brace + 1
    if not recovered:
        return None
    if any("ref_id" in x for x in recovered):
        return {"pairs": [x for x in recovered if "ref_id" in x]}
    return {"items": [x for x in recovered if "title_ja" in x]}


def _extract_json_payload(raw_text: str) -> Any:
    """Trích xuất an toàn JSON object hoặc JSON list từ phản hồi LLM (có khả năng vớt lỗi quote/tràn token)."""
    txt = str(raw_text or "").strip()
    if not txt:
        raise ValueError("Phản hồi rỗng.")
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", txt, flags=re.IGNORECASE)
    if fence:
        txt = fence.group(1).strip()
    candidates = [txt]
    # Ưu tiên trích `{...}` trước `[...]` nếu `{` xuất hiện trước `[` (tránh bóc nhầm mảng con làm mất key ngoài `"items"`/`"pairs"`).
    pos_brace, end_brace = txt.find("{"), txt.rfind("}")
    pos_brack, end_brack = txt.find("["), txt.rfind("]")
    spans = []
    if pos_brace != -1 and end_brace > pos_brace:
        spans.append((pos_brace, end_brace + 1))
    if pos_brack != -1 and end_brack > pos_brack:
        spans.append((pos_brack, end_brack + 1))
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
    salvaged = _salvage_json_objects_from_broken_array(txt)
    if salvaged:
        return salvaged
    raise ValueError(f"Không parse được JSON hợp lệ: {last_exc}")


_CLICHE_JP_TOKENS = ("CEO", "億万長者", "大富豪", "凍りついた", "言葉を失った")


def _check_japanese_title_qa(title_ja: str) -> List[str]:
    """Kiểm tra QA cơ bản cho tiêu đề Nhật theo mục 02 & 16 của Master Prompt v1.0."""
    issues: List[str] = []
    t = str(title_ja or "").strip()
    if not t:
        return ["Thiếu tiêu đề tiếng Nhật"]
    length = len(t)
    if length < 35:
        issues.append(f"Quá ngắn ({length} ký tự)")
    elif length > 105:
        issues.append(f"Vượt 105 ký tự ({length})")
    elif length < 55:
        issues.append(f"Ngắn hơn mục tiêu 55–100 ({length} ký tự)")
    if "#" in t:
        issues.append("Chứa hashtag trong tiêu đề")
    if "実話" in t or "実録" in t:
        issues.append("Vi phạm fiction rule: chứa 実話/実録")
    if t.count("！") + t.count("!") > 3:
        issues.append("Lạm dụng dấu !")
    if any(tok in t for tok in _CLICHE_JP_TOKENS):
        issues.append("Sáo rỗng cliché (CEO/tỷ phú/凍りついた/言葉を失った)")
    if not re.search(r"[\u3040-\u30ff\u4e00-\u9faf]", t):
        issues.append("Không có ký tự tiếng Nhật")
    return issues


def _compute_capacity_gate(item: Dict[str, Any]) -> Tuple[str, str]:
    turns = 0
    try:
        turns = int(item.get("turns_count") or 0)
    except Exception:
        turns = 0
    r1 = str(item.get("reveal_1") or "").strip()
    r2 = str(item.get("reveal_2") or "").strip()
    r3 = str(item.get("reveal_3") or "").strip()
    ev = str(item.get("evidence_proof") or "").strip()
    outline = str(item.get("mini_outline_vi") or "").strip()
    if not ev or not outline or not (r1 and r2 and r3):
        return "FAIL", "Thiếu evidence hoặc chưa đủ 3 tầng Reveal/Mini-outline"
    if len({r1.lower(), r2.lower(), r3.lower()}) < 2:
        return "FAIL", "Các tầng Reveal bị trùng lặp"
    if turns and turns < 8:
        return "RISK", f"Số turn ít ({turns} < 8)"
    return "PASS", f"{max(turns, 10)} turns · 3 Reveals liên kết"


def _compute_title_score(item: Dict[str, Any]) -> Tuple[int, Dict[str, int], List[str]]:
    raw_scores = item.get("t_scores") if isinstance(item.get("t_scores"), dict) else {}
    cleaned: Dict[str, int] = {}
    issues = list(item.get("score_issues") or [])
    for k, max_v in TITLE_SCORE_WEIGHTS.items():
        # Mặc định ~84/100 nếu thiếu chi tiết điểm để không tự lọt ngưỡng >= 90
        default_v = int(round(max_v * 0.84))
        try:
            v = int(float(raw_scores.get(k, default_v)))
        except Exception:
            v = default_v
        cleaned[k] = max(0, min(max_v, v))

    qa_issues = _check_japanese_title_qa(item.get("title_ja", ""))
    if qa_issues:
        issues.extend(qa_issues)
        # Trừ nhẹ nếu dính cảnh báo ngôn ngữ thực tế
        if any("Vi phạm fiction" in q or "Thiếu tiêu đề" in q or "hashtag" in q for q in qa_issues):
            cleaned["T5"] = min(cleaned["T5"], 5)
            cleaned["T9"] = min(cleaned["T9"], 3)

    total = sum(cleaned.values())
    if any("Quá ngắn" in q or "Vượt 105" in q or "Không có ký tự tiếng Nhật" in q or "Thiếu tiêu đề" in q for q in qa_issues):
        total = min(total, 78)
    elif any("Ngắn hơn mục tiêu" in q or "Lạm dụng dấu !" in q or "Sáo rỗng cliché" in q for q in qa_issues):
        total = min(max(0, total - 5), 86)

    cap_gate, _ = _compute_capacity_gate(item)
    if cap_gate == "FAIL":
        total = min(total, 80)

    return total, cleaned, issues


def _compute_story_sim_from_vector(s_vec: Dict[str, Any]) -> Tuple[float, float, Dict[str, float]]:
    """Tính STORY_SIM theo đúng 10 trọng số chuẩn của mục 11 & 13 (trả min_bound, max_bound)."""
    known = 0.0
    missing_w = 0.0
    clean_vec: Dict[str, float] = {}
    for field, weight in FINGERPRINT_WEIGHTS.items():
        if field not in s_vec or s_vec[field] is None or str(s_vec[field]).strip() == "":
            missing_w += weight
            continue
        try:
            val = float(s_vec[field])
        except Exception:
            missing_w += weight
            continue
        # Snap hoặc kẹp an toàn về [0, 1]
        val = max(0.0, min(1.0, val))
        clean_vec[field] = val
        known += weight * val
    return round(known, 2), round(known + missing_w, 2), clean_vec


def _normalize_fingerprint(fp_raw: Any, fallback_item: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    fp: Dict[str, str] = {}
    src = fp_raw if isinstance(fp_raw, dict) else {}
    fb = fallback_item or {}
    fallback_map = {
        "relationship": fb.get("relation") or "",
        "setting": fb.get("setting") or "",
        "trigger": fb.get("trigger") or "",
        "conflict": fb.get("conflict") or "",
        "hidden_secret": fb.get("reveal_2") or fb.get("reveal_1") or "",
        "proof": fb.get("evidence_proof") or "",
        "causal_chain": fb.get("mini_outline_vi") or "",
        "reveal_ladder": " -> ".join(
            x for x in (fb.get("reveal_1"), fb.get("reveal_2"), fb.get("reveal_3")) if x
        ),
        "payoff": fb.get("payoff") or "",
        "ending_state": fb.get("callback") or fb.get("payoff") or "",
    }
    for k in FINGERPRINT_WEIGHTS:
        val = str(src.get(k) or fallback_map.get(k) or "").strip()
        fp[k] = val
    return fp


def _write_csv_bom(path: Path, fieldnames: List[str], rows: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r.get(k, "") for k in fieldnames})


# ==============================================================================
# 3. RESEARCH FETCHERS (YOUTUBE AUTOCOMPLETE JP, YT-DLP COMPETITOR, VIDIQ IMPORT)
# ==============================================================================


def _score_intent_relevance(query: str) -> Tuple[int, str]:
    q = str(query or "").strip().lower()
    if any(n in q for n in NOISE_KEYWORD_TERMS):
        return 0, "Có từ khóa nhiễu (nhạc/anime/tin tức)"
    has_format = any(
        k in q
        for k in ("朗読", "感動する話", "スカッとする話", "スカッと", "感動ストーリー", "修羅場", "泣ける話", "涙")
    )
    has_topic = any(
        k in q
        for k in (
            "義母", "義父", "嫁姑", "義実家", "毒親", "絶縁", "離婚", "再婚", "夫婦", "家族",
            "恩返し", "恩師", "再会", "介護", "認知症", "老人ホーム", "終活", "余命", "同窓会",
            "相続", "遺産", "遺言", "遺品", "通帳", "借金", "熟年", "親子", "兄弟", "姉妹",
            "老後", "実家", "夫", "嫁", "孫", "退職", "定年", "老舗", "町工場", "職人",
            "食堂", "商店", "田舎", "隣人", "ローカル線", "雪国", "漁師", "アパート",
            "高齢者", "年金", "おひとり様", "見た目", "ゴミ屋敷", "シニア", "60代", "孤児", "学費",
        )
    )
    if has_format and has_topic:
        return 3, "Đúng niche Drama/Kể chuyện dài Nhật"
    if has_format:
        return 2, "Đúng format kể chuyện nhưng chủ đề rộng"
    if has_topic:
        return 1, "Đúng chủ đề nhưng chưa khóa format narration"
    return 1, "Từ khóa mở rộng cần kiểm chứng SERP"


def fetch_youtube_autocomplete_jp(
    seed_queries: List[str],
    should_stop_cb: Optional[Callable[[], bool]] = None,
    max_queries: int = 12,
) -> Dict[str, Any]:
    """Lấy gợi ý tìm kiếm YouTube thật tại Nhật Bản (hl=ja&gl=jp), không cần API key."""
    dedup_queries: List[str] = []
    seen_q: Set[str] = set()
    for raw in list(seed_queries) + CORE_SEED_KEYWORDS:
        q = re.sub(r"\s+", " ", str(raw or "").strip())
        if q and q not in seen_q:
            seen_q.add(q)
            dedup_queries.append(q)
        if len(dedup_queries) >= max_queries:
            break

    suggestions_by_query: Dict[str, List[str]] = {}
    all_suggestions: List[str] = []
    seen_sug: Set[str] = set()
    source_ledger: List[Dict[str, Any]] = []

    for q in dedup_queries:
        if should_stop_cb and should_stop_cb():
            break
        obs_at = _now_iso_tz()
        url = "https://suggestqueries.google.com/complete/search"
        params = {"client": "firefox", "ds": "yt", "hl": "ja", "gl": "jp", "q": q}
        try:
            resp = requests.get(
                url,
                params=params,
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=6.0,
            )
            if resp.status_code == 200:
                arr = resp.json()
                raw_sugs = arr[1] if isinstance(arr, list) and len(arr) > 1 and isinstance(arr[1], list) else []
                clean_sugs: List[str] = []
                for s in raw_sugs:
                    stxt = str(s or "").strip()
                    if not stxt:
                        continue
                    rel_score, _ = _score_intent_relevance(stxt)
                    if rel_score == 0:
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
                        "url_or_id": "suggestqueries.google.com/complete/search",
                        "query": q,
                        "market": "JP",
                        "locale": "ja-JP",
                        "metric_name": "autocomplete_suggestions_count",
                        "value": len(clean_sugs),
                        "unit": "queries",
                        "published_at": "NOT_PROVIDED",
                        "observed_at": obs_at,
                        "time_window": "live_snapshot",
                        "access_status": "CALLED_OK",
                        "limitations": "Autocomplete phản ánh gợi ý tìm kiếm tương đối, không trả search volume tuyệt đối",
                    }
                )
            else:
                source_ledger.append(
                    {
                        "source_id": f"AC-{len(source_ledger)+1:03d}",
                        "provider": "youtube_autocomplete",
                        "url_or_id": "suggestqueries.google.com",
                        "query": q,
                        "market": "JP",
                        "locale": "ja-JP",
                        "metric_name": "autocomplete_suggestions_count",
                        "value": "NOT_PROVIDED",
                        "unit": "queries",
                        "published_at": "NOT_PROVIDED",
                        "observed_at": obs_at,
                        "time_window": "live_snapshot",
                        "access_status": f"ERROR_HTTP_{resp.status_code}",
                        "limitations": "Không đọc được gợi ý YouTube Autocomplete",
                    }
                )
        except Exception as exc:
            source_ledger.append(
                {
                    "source_id": f"AC-{len(source_ledger)+1:03d}",
                    "provider": "youtube_autocomplete",
                    "url_or_id": "suggestqueries.google.com",
                    "query": q,
                    "market": "JP",
                    "locale": "ja-JP",
                    "metric_name": "autocomplete_suggestions_count",
                    "value": "NOT_PROVIDED",
                    "unit": "queries",
                    "published_at": "NOT_PROVIDED",
                    "observed_at": obs_at,
                    "time_window": "live_snapshot",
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


def _parse_upload_date_to_dt(upload_date: str, timestamp: Any = None) -> Optional[dt.datetime]:
    if timestamp:
        try:
            return dt.datetime.fromtimestamp(float(timestamp), tz=dt.timezone.utc)
        except Exception:
            pass
    s = re.sub(r"[^0-9]", "", str(upload_date or ""))
    if len(s) == 8:
        try:
            return dt.datetime(int(s[:4]), int(s[4:6]), int(s[6:8]), tzinfo=dt.timezone.utc)
        except Exception:
            return None
    return None


def fetch_youtube_serp_and_competitors(
    queries: List[str],
    competitor_channels: Optional[List[str]] = None,
    should_stop_cb: Optional[Callable[[], bool]] = None,
    max_queries: int = 4,
    per_query_limit: int = 8,
) -> Dict[str, Any]:
    """
    Quét video & kênh đối thủ thật từ YouTube bằng `yt_dlp` (flat extraction để nhanh & ổn định).
    Không bịa metric: các trường thiếu ghi `NOT_PROVIDED`.
    """
    outliers: List[Dict[str, Any]] = []
    shortlist_map: Dict[str, Dict[str, Any]] = {}
    serp_relevance_by_query: Dict[str, Dict[str, Any]] = {}
    source_ledger: List[Dict[str, Any]] = []

    try:
        import yt_dlp  # type: ignore
    except Exception as exc:
        return {
            "tool_status": "UNAVAILABLE",
            "error": f"Thiếu thư viện yt_dlp: {exc}",
            "outliers": [],
            "competitor_shortlist": [],
            "serp_relevance": {},
            "source_ledger": [],
        }

    ydl_opts = {
        "extract_flat": True,
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": True,
        "skip_download": True,
        "socket_timeout": 12,
    }
    now_utc = dt.datetime.now(dt.timezone.utc)
    seen_vid: Set[str] = set()

    def _collect_entry(e: Dict[str, Any], query_src: str, is_channel_scan: bool = False) -> Optional[Dict[str, Any]]:
        if not isinstance(e, dict):
            return None
        vid = str(e.get("id") or "").strip()
        url = str(e.get("url") or e.get("webpage_url") or "").strip()
        if "/shorts/" in url:
            return None
        dur = e.get("duration")
        if dur is not None:
            try:
                if float(dur) < 180.0:  # Tách Shorts / clip ngắn <3 phút
                    return None
            except Exception:
                pass
        title = str(e.get("title") or "").strip()
        if not title:
            return None
        views = e.get("view_count")
        try:
            views_num: Optional[int] = int(views) if views is not None else None
        except Exception:
            views_num = None
        pub_dt = _parse_upload_date_to_dt(str(e.get("upload_date") or ""), e.get("timestamp"))
        age_hours: Optional[float] = None
        avg_vph: Optional[float] = None
        if pub_dt is not None:
            diff_h = (now_utc - pub_dt).total_seconds() / 3600.0
            if diff_h >= 0.5:
                age_hours = round(diff_h, 2)
                if views_num is not None:
                    avg_vph = round(views_num / age_hours, 2)
        ch_id = str(e.get("channel_id") or e.get("uploader_id") or e.get("channel") or "").strip()
        ch_name = str(e.get("channel") or e.get("uploader") or ch_id or "Unknown").strip()
        ch_url = str(e.get("channel_url") or e.get("uploader_url") or "").strip()
        rec = {
            "video_id": vid or "NOT_PROVIDED",
            "title": title,
            "url": url if url.startswith("http") else (f"https://www.youtube.com/watch?v={vid}" if vid else "NOT_PROVIDED"),
            "channel_id": ch_id or "NOT_PROVIDED",
            "channel_name": ch_name,
            "channel_url": ch_url or "NOT_PROVIDED",
            "views": views_num if views_num is not None else "NOT_PROVIDED",
            "duration_sec": int(dur) if isinstance(dur, (int, float)) else "NOT_PROVIDED",
            "published_at": pub_dt.isoformat() if pub_dt else "NOT_PROVIDED",
            "age_hours": age_hours if age_hours is not None else "NOT_PROVIDED",
            "avg_views_per_hour": avg_vph if avg_vph is not None else "NOT_PROVIDED",
            "query_source": query_src,
            "from_channel_scan": is_channel_scan,
        }
        if ch_id and ch_id != "NOT_PROVIDED":
            sb = shortlist_map.setdefault(
                ch_id,
                {
                    "channel_id": ch_id,
                    "name": ch_name,
                    "url": ch_url or f"https://www.youtube.com/channel/{ch_id}",
                    "pillar": "mixed",
                    "sample_videos": [],
                    "data_date": _now_iso_tz(),
                    "limitations": "Dữ liệu flat search / channel list từ yt-dlp; chỉ lấy được các video có mặt trong truy vấn",
                },
            )
            sb["sample_videos"].append(rec)
        return rec

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        # 1. Quét SERP theo query
        for q in queries[:max_queries]:
            if should_stop_cb and should_stop_cb():
                break
            obs_at = _now_iso_tz()
            try:
                info = ydl.extract_info(f"ytsearch{per_query_limit}:{q}", download=False)
                entries = (info or {}).get("entries") or []
                total_obs = 0
                niche_ok = 0
                for e in entries:
                    rec = _collect_entry(e, q, is_channel_scan=False)
                    if not rec:
                        continue
                    total_obs += 1
                    rel, _ = _score_intent_relevance(rec["title"])
                    if rel >= 2 or (isinstance(rec["duration_sec"], int) and rec["duration_sec"] >= 1200):
                        niche_ok += 1
                    if rec["video_id"] != "NOT_PROVIDED" and rec["video_id"] not in seen_vid:
                        seen_vid.add(rec["video_id"])
                        outliers.append(rec)
                serp_relevance_by_query[q] = {
                    "observed": total_obs,
                    "matching_intent": niche_ok,
                    "serp_relevance": f"{niche_ok}/{total_obs}" if total_obs else "0/0",
                }
                source_ledger.append(
                    {
                        "source_id": f"YTS-{len(source_ledger)+1:03d}",
                        "provider": "yt_dlp_youtube_search",
                        "url_or_id": f"ytsearch{per_query_limit}:{q}",
                        "query": q,
                        "market": "JP",
                        "locale": "ja-JP",
                        "metric_name": "serp_videos_observed",
                        "value": total_obs,
                        "unit": "videos",
                        "published_at": "mixed",
                        "observed_at": obs_at,
                        "time_window": "mixed_lifetime",
                        "access_status": "CALLED_OK",
                        "limitations": "yt-dlp flat search; lifetime views không tách window 30/90d",
                    }
                )
            except Exception as exc:
                serp_relevance_by_query[q] = {"observed": 0, "matching_intent": 0, "serp_relevance": "ERROR"}
                source_ledger.append(
                    {
                        "source_id": f"YTS-{len(source_ledger)+1:03d}",
                        "provider": "yt_dlp_youtube_search",
                        "url_or_id": f"ytsearch:{q}",
                        "query": q,
                        "market": "JP",
                        "locale": "ja-JP",
                        "metric_name": "serp_videos_observed",
                        "value": "NOT_PROVIDED",
                        "unit": "videos",
                        "published_at": "NOT_PROVIDED",
                        "observed_at": obs_at,
                        "time_window": "NOT_PROVIDED",
                        "access_status": "ERROR",
                        "limitations": str(exc)[:140],
                    }
                )

        # 2. Quét các kênh đối thủ mẫu user nhập (nếu có, tối đa 10 kênh, 20 video/kênh)
        for ch_url_raw in (competitor_channels or [])[:10]:
            if should_stop_cb and should_stop_cb():
                break
            ch_u = str(ch_url_raw or "").strip()
            if not ch_u:
                continue
            if not ch_u.startswith("http"):
                ch_u = f"https://www.youtube.com/{ch_u.lstrip('/')}"
            if "/videos" not in ch_u and "/watch" not in ch_u:
                ch_u = ch_u.rstrip("/") + "/videos"
            obs_at = _now_iso_tz()
            try:
                ydl_ch = yt_dlp.YoutubeDL({**ydl_opts, "playlistend": 20})
                info_ch = ydl_ch.extract_info(ch_u, download=False)
                entries = (info_ch or {}).get("entries") or []
                cnt = 0
                for e in entries:
                    rec = _collect_entry(e, f"channel:{ch_u}", is_channel_scan=True)
                    if rec:
                        cnt += 1
                        if rec["video_id"] not in seen_vid:
                            seen_vid.add(rec["video_id"])
                            outliers.append(rec)
                source_ledger.append(
                    {
                        "source_id": f"YTC-{len(source_ledger)+1:03d}",
                        "provider": "yt_dlp_channel_scan",
                        "url_or_id": ch_u,
                        "query": ch_u,
                        "market": "JP",
                        "locale": "ja-JP",
                        "metric_name": "channel_videos_observed",
                        "value": cnt,
                        "unit": "videos",
                        "published_at": "mixed",
                        "observed_at": obs_at,
                        "time_window": "recent_20_videos",
                        "access_status": "CALLED_OK",
                        "limitations": "Channel /videos snapshot via yt-dlp",
                    }
                )
            except Exception as exc:
                source_ledger.append(
                    {
                        "source_id": f"YTC-{len(source_ledger)+1:03d}",
                        "provider": "yt_dlp_channel_scan",
                        "url_or_id": ch_u,
                        "query": ch_u,
                        "market": "JP",
                        "locale": "ja-JP",
                        "metric_name": "channel_videos_observed",
                        "value": "NOT_PROVIDED",
                        "unit": "videos",
                        "published_at": "NOT_PROVIDED",
                        "observed_at": obs_at,
                        "time_window": "NOT_PROVIDED",
                        "access_status": "ERROR",
                        "limitations": str(exc)[:140],
                    }
                )

    # Tính baseline_median (>=5 video cùng kênh) và OUTLIER_RATIO
    competitor_shortlist: List[Dict[str, Any]] = []
    for ch_id, sb in shortlist_map.items():
        vids = sb["sample_videos"]
        numeric_views = [v["views"] for v in vids if isinstance(v.get("views"), int)]
        baseline_med: Optional[float] = None
        if len(numeric_views) >= 5:
            baseline_med = round(float(statistics.median(numeric_views)), 1)
        for v in vids:
            if isinstance(v.get("views"), int) and len(numeric_views) >= 6:
                others = [x for x in numeric_views if x != v["views"]]
                if len(others) >= 5:
                    base_ex = float(statistics.median(others))
                    v["baseline_median"] = round(base_ex, 1)
                    if base_ex > 0:
                        ratio = round(v["views"] / base_ex, 2)
                        v["outlier_ratio"] = ratio
                        v["outlier_tier"] = "exceptional" if ratio >= 5 else ("strong" if ratio >= 3 else ("candidate" if ratio >= 2 else "normal"))
                    else:
                        v["outlier_ratio"] = "NA"
                        v["outlier_tier"] = "HIGH_VIEW_CANDIDATE" if v["views"] >= 50000 else "normal"
                else:
                    v["baseline_median"] = "NOT_PROVIDED"
                    v["outlier_ratio"] = "NA"
                    v["outlier_tier"] = "HIGH_VIEW_CANDIDATE" if isinstance(v["views"], int) and v["views"] >= 50000 else "observed"
            else:
                v["baseline_median"] = baseline_med if baseline_med is not None else "NOT_PROVIDED"
                v["outlier_ratio"] = "NA"
                v["outlier_tier"] = "HIGH_VIEW_CANDIDATE" if isinstance(v.get("views"), int) and v["views"] >= 50000 else "observed"
        competitor_shortlist.append(
            {
                "channel_id": sb["channel_id"],
                "name": sb["name"],
                "url": sb["url"],
                "sample_size": len(vids),
                "median_baseline": baseline_med if baseline_med is not None else "NOT_PROVIDED",
                "data_date": sb["data_date"],
                "limitations": sb["limitations"],
            }
        )

    # Sắp xếp outlier ưu tiên outlier_ratio rồi tới view count
    def _sort_key(rec: Dict[str, Any]) -> Tuple[int, float, int]:
        r = rec.get("outlier_ratio")
        r_num = float(r) if isinstance(r, (int, float)) else 0.0
        v_num = int(rec["views"]) if isinstance(rec.get("views"), int) else 0
        return (1 if r_num >= 2.0 else 0, r_num, v_num)

    outliers.sort(key=_sort_key, reverse=True)
    competitor_shortlist.sort(key=lambda c: c["sample_size"], reverse=True)

    return {
        "tool_status": "CALLED_OK" if (outliers or any(x["access_status"] == "CALLED_OK" for x in source_ledger)) else "PARTIAL",
        "outliers": outliers[:35],
        "competitor_shortlist": competitor_shortlist[:10],
        "serp_relevance": serp_relevance_by_query,
        "source_ledger": source_ledger,
    }


def parse_imported_vidiq_data(raw_text: str) -> Dict[str, Dict[str, Any]]:
    """
    Phân tích dữ liệu vidIQ/Nexlev người dùng dán hoặc nhập CSV.
    Luôn gắn nhãn `IMPORTED`, không bao giờ giả mạo `LIVE`.
    """
    text = str(raw_text or "").strip()
    if not text:
        return {}
    parsed: Dict[str, Dict[str, Any]] = {}
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return {}
    first_low = lines[0].lower()
    if "," in lines[0] and any(h in first_low for h in ("keyword", "volume", "search", "comp", "overall")):
        reader = csv.DictReader(lines)
        for row in reader:
            kw = str(row.get("keyword") or row.get("keyword_ja") or row.get("Keyword") or row.get("Query") or "").strip()
            if not kw:
                continue
            parsed[kw] = {
                "keyword_ja": kw,
                "vidiq_volume": row.get("volume") or row.get("vidiq_volume") or row.get("Volume") or "NOT_PROVIDED",
                "vidiq_competition": row.get("competition") or row.get("vidiq_competition") or row.get("Competition") or "NOT_PROVIDED",
                "vidiq_overall_score": row.get("overall") or row.get("vidiq_overall_score") or row.get("Score") or "NOT_PROVIDED",
                "vidiq_growth": row.get("growth") or row.get("vidiq_growth") or "NOT_PROVIDED",
                "vidiq_jp_volume": row.get("jp_volume") or row.get("vidiq_jp_volume") or "NOT_PROVIDED",
                "checked_at": row.get("as_of") or row.get("checked_at") or _now_iso_tz(),
                "vidiq_source": "IMPORTED_CSV",
                "tool_status": "IMPORTED",
            }
        return parsed

    # Dạng tự do: `keyword | vol=... | comp=... | score=...` hoặc tab-separated
    for ln in lines:
        if "\t" in ln:
            parts = [p.strip() for p in ln.split("\t")]
            kw = parts[0]
            if kw and kw.lower() not in ("keyword", "từ khóa"):
                parsed[kw] = {
                    "keyword_ja": kw,
                    "vidiq_volume": parts[1] if len(parts) > 1 and parts[1] else "NOT_PROVIDED",
                    "vidiq_competition": parts[2] if len(parts) > 2 and parts[2] else "NOT_PROVIDED",
                    "vidiq_overall_score": parts[3] if len(parts) > 3 and parts[3] else "NOT_PROVIDED",
                    "vidiq_growth": parts[4] if len(parts) > 4 and parts[4] else "NOT_PROVIDED",
                    "vidiq_jp_volume": parts[5] if len(parts) > 5 and parts[5] else "NOT_PROVIDED",
                    "checked_at": _now_iso_tz(),
                    "vidiq_source": "IMPORTED_TSV",
                    "tool_status": "IMPORTED",
                }
        elif "|" in ln:
            segs = [s.strip() for s in ln.split("|")]
            kw = segs[0]
            if kw:
                rec = {
                    "keyword_ja": kw,
                    "vidiq_volume": "NOT_PROVIDED",
                    "vidiq_competition": "NOT_PROVIDED",
                    "vidiq_overall_score": "NOT_PROVIDED",
                    "vidiq_growth": "NOT_PROVIDED",
                    "vidiq_jp_volume": "NOT_PROVIDED",
                    "checked_at": _now_iso_tz(),
                    "vidiq_source": "IMPORTED_TEXT",
                    "tool_status": "IMPORTED",
                }
                for seg in segs[1:]:
                    if "=" in seg:
                        k, v = seg.split("=", 1)
                        kl = k.strip().lower()
                        if "vol" in kl and "jp" in kl:
                            rec["vidiq_jp_volume"] = v.strip()
                        elif "vol" in kl:
                            rec["vidiq_volume"] = v.strip()
                        elif "comp" in kl:
                            rec["vidiq_competition"] = v.strip()
                        elif "score" in kl or "over" in kl:
                            rec["vidiq_overall_score"] = v.strip()
                        elif "grow" in kl:
                            rec["vidiq_growth"] = v.strip()
                parsed[kw] = rec
    return parsed


# ==============================================================================
# 4. DỊCH VỤ CHÍNH: KHO TIÊU ĐỀ + ENGINE 50 TIÊU ĐỀ + CHECK TRÙNG 4 TẦNG
# ==============================================================================


class TitleResearchService:
    """
    Quản lý toàn bộ vòng đời Title Research -> 50 Titles -> Archive + 4-Tier Duplicate Check
    -> Repair -> Export 12 Artifacts -> Handoff sang Dàn Ý (chờ user kiểm tra trước khi viết KB).
    """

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
            "message": "Chưa chạy tác vụ tìm kiếm / tạo 50 tiêu đề.",
            "last_batch_id": "",
            "last_research": None,
            "error": "",
        }
        self._archive: Dict[str, Any] = self._load_archive()

    # ------------------------------------------------------------------
    # Config & Archive Persistence
    # ------------------------------------------------------------------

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
        if isinstance(raw_kws, list):
            clean_kws = [str(x).strip() for x in raw_kws if str(x).strip()]
            if not clean_kws or set(clean_kws) == set(LEGACY_DEFAULT_KEYWORDS_V1):
                out["keywords"] = list(DEFAULT_TOPIC_KEYWORDS)
            else:
                out["keywords"] = clean_kws
        else:
            out["keywords"] = list(DEFAULT_TOPIC_KEYWORDS)
        out["seed_categories"] = normalize_seed_categories(out.get("seed_categories"))
        try:
            out["research_batch_size"] = max(4, min(40, int(out.get("research_batch_size", 14))))
        except Exception:
            out["research_batch_size"] = 14
        return out

    def save_config(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            data: Dict[str, Any] = {}
            if self.config_file.exists():
                try:
                    loaded = json.loads(self.config_file.read_text(encoding="utf-8-sig"))
                    if isinstance(loaded, dict):
                        data = loaded
                except Exception:
                    data = {}
            cur = self.get_config()
            if "default_count" in updates:
                try:
                    cur["default_count"] = max(1, min(150, int(updates["default_count"])))
                except Exception:
                    pass
            if "raw_generate_count" in updates:
                try:
                    cur["raw_generate_count"] = max(1, min(150, int(updates["raw_generate_count"])))
                except Exception:
                    pass
            if "max_fill_rounds" in updates:
                try:
                    cur["max_fill_rounds"] = max(0, min(8, int(updates["max_fill_rounds"])))
                except Exception:
                    pass
            if "dup_max" in updates:
                try:
                    cur["dup_max"] = max(10.0, min(80.0, float(updates["dup_max"])))
                except Exception:
                    pass
            if "score_min" in updates:
                try:
                    cur["score_min"] = max(50, min(98, int(updates["score_min"])))
                except Exception:
                    pass
            if "repair_max" in updates:
                try:
                    cur["repair_max"] = max(0, min(4, int(updates["repair_max"])))
                except Exception:
                    pass
            for bkey in (
                "auto_research_before_generate",
                "auto_repair_after_check",
                "auto_fill_until_target",
                "select_all_qualified",
                "rotate_research_keywords",
                "use_story_cards",
                "use_ytdlp_search",
                "use_chatgpt_web",
            ):
                if bkey in updates:
                    cur[bkey] = bool(updates[bkey])
            if "research_batch_size" in updates:
                try:
                    cur["research_batch_size"] = max(4, min(40, int(updates["research_batch_size"])))
                except Exception:
                    pass
            if "seed_categories" in updates and isinstance(updates["seed_categories"], list):
                cur["seed_categories"] = normalize_seed_categories(updates["seed_categories"])
            if "chatgpt_acc_id" in updates:
                acc_val = str(updates.get("chatgpt_acc_id") or "").strip()
                if acc_val and (acc_val in cgweb.ACCOUNTS_CONFIG or re.match(r"^acc_\d+$", acc_val)):
                    cur["chatgpt_acc_id"] = acc_val
            if "title_project_name" in updates:
                pname = str(updates.get("title_project_name") or "").strip()[:80]
                if pname:
                    cur["title_project_name"] = pname
            if "title_project_url" in updates:
                purl = str(updates.get("title_project_url") or "").strip().split("#")[0].split("?")[0].rstrip("/")
                if not purl or self._is_valid_cg_project_url(purl):
                    cur["title_project_url"] = purl
            if "keywords" in updates and isinstance(updates["keywords"], list):
                cur["keywords"] = [str(x).strip() for x in updates["keywords"] if str(x).strip()]
            if "competitor_channels" in updates and isinstance(updates["competitor_channels"], list):
                cur["competitor_channels"] = [str(x).strip() for x in updates["competitor_channels"] if str(x).strip()]
            if "vidiq_raw_import" in updates:
                cur["vidiq_raw_import"] = str(updates.get("vidiq_raw_import") or "")
            data["title_engine"] = cur
            _atomic_write_json(self.config_file, data)
            return dict(cur)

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
    ) -> Dict[str, Any]:
        """
        Đảm bảo đã có 1 Project ChatGPT Web riêng biệt (chế độ `Project-only`) chuyên dùng
        cho Tìm kiếm & Tạo tiêu đề (`NHAT_TIM_TIEU_DE`), KHÔNG đụng chung `chatgpt_projects_registry.json`
        của nhóm viết kịch bản (`KB_N1_Tab*`).
        """
        cfg = self.get_config()
        target_acc = str(acc_id or cfg.get("chatgpt_acc_id") or "acc_1").strip() or "acc_1"
        proj_name = str(project_name or cfg.get("title_project_name") or "NHAT_TIM_TIEU_DE").strip()[:80] or "NHAT_TIM_TIEU_DE"
        saved_url = "" if force_new else str(cfg.get("title_project_url") or "").strip()

        if saved_url and self._is_valid_cg_project_url(saved_url):
            if existing_session is not None and hasattr(existing_session, "set_project_url"):
                existing_session.set_project_url(saved_url)
            return {
                "ok": True,
                "created": False,
                "acc_id": target_acc,
                "project_url": saved_url,
                "project_name": proj_name,
                "memory_mode": "project-only",
            }

        self._set_state(
            message=f"Đang kiểm tra Chrome ({target_acc}) & khởi tạo Project-only riêng '{proj_name}' trên ChatGPT...",
        )
        cgweb.ensure_chrome_debug_browser_open(
            open_chatgpt_home=True,
            force_bring_to_front=False,
            acc_id=target_acc,
            fast_if_already_open=True,
        )
        st_all = cgweb.check_all_web_accounts_status(force_refresh=True).get("accounts", {})
        acc_st = st_all.get(target_acc, {})
        if not acc_st.get("logged_in"):
            label = acc_st.get("label") or target_acc
            raise RuntimeError(
                f"Tài khoản ChatGPT {label} chưa mở hoặc chưa đăng nhập trên Chrome. "
                "Vui lòng bấm Mở Chrome & đăng nhập ChatGPT trước khi tìm/tạo tiêu đề!"
            )

        owns_session = existing_session is None
        sess = existing_session or cgweb.ChatGPTWebSession(project_id="TITLE_RESEARCH", acc_id=target_acc)
        try:
            created = sess.create_project_only_on_chatgpt(
                project_name=proj_name,
                should_stop_cb=lambda: self._should_stop,
            )
            new_url = str(created.get("project_url") or "").strip()
            if not self._is_valid_cg_project_url(new_url):
                raise RuntimeError(f"URL Project ChatGPT tạo ra không hợp lệ: {new_url}")
            self.save_config(
                {
                    "chatgpt_acc_id": target_acc,
                    "title_project_name": proj_name,
                    "title_project_url": new_url,
                }
            )
            log_info(
                f"[TitleEngine] Đã tạo Project-only riêng '{proj_name}': {new_url} ({target_acc})",
                category="CHROME",
            )
            return {
                "ok": True,
                "created": True,
                "acc_id": target_acc,
                "project_url": new_url,
                "project_name": proj_name,
                "cg_project_id": created.get("cg_project_id", ""),
                "memory_mode": "project-only",
            }
        finally:
            if owns_session:
                try:
                    sess.close_session_tab(keep_open=False)
                except Exception:
                    pass

    def _ask_title_ai(
        self,
        prompt: str,
        *,
        step_label: str = "TITLE_ENGINE",
        cg_session: Optional[Any] = None,
        use_chatgpt_web: Optional[bool] = None,
        acc_id: Optional[str] = None,
        timeout_sec: int = 600,
        temperature: float = 0.45,
    ) -> str:
        """
        Gửi prompt qua Project ChatGPT Web riêng biệt (`NHAT_TIM_TIEU_DE`) theo mặc định.
        Chỉ gọi `9router` nếu `use_chatgpt_web=False` được chỉ định rõ trong cấu hình.
        """
        cfg = self.get_config()
        use_cg = cfg.get("use_chatgpt_web", True) if use_chatgpt_web is None else bool(use_chatgpt_web)
        if not use_cg:
            nr_cfg = nr.load_nine_router_config(self.root_dir)
            nr_cfg["timeout_sec"] = max(240, int(nr_cfg.get("timeout_sec") or 180))
            return nr.chat_completion(
                prompt,
                root_dir=self.root_dir,
                config=nr_cfg,
                temperature=temperature,
                max_retries=3,
                should_stop_cb=lambda: self._should_stop,
            )

        target_acc = str(acc_id or cfg.get("chatgpt_acc_id") or "acc_1").strip() or "acc_1"
        owns_session = cg_session is None
        sess = cg_session or cgweb.ChatGPTWebSession(
            project_id="TITLE_RESEARCH",
            acc_id=target_acc,
            cg_project_url=str(cfg.get("title_project_url") or "").strip() or None,
        )
        try:
            proj_info = self.ensure_title_project(
                acc_id=target_acc,
                project_name=cfg.get("title_project_name"),
                existing_session=sess,
            )
            proj_url = proj_info["project_url"]
            if hasattr(sess, "set_project_url"):
                sess.set_project_url(proj_url)
            if not sess.start_fresh_chat(step_name=step_label, lock_thinking_medium=True):
                raise RuntimeError(f"Không mở được đoạn chat mới trong Project ChatGPT '{proj_url}' ({step_label}).")
            return sess.send_prompt_and_wait(
                prompt,
                step_label=step_label,
                timeout_sec=timeout_sec,
                progress_cb=lambda msg, _pct: self._set_state(message=f"[{step_label}] {msg}"),
                should_stop_cb=lambda: self._should_stop,
                lock_thinking_medium=True,
            )
        finally:
            if owns_session:
                try:
                    sess.close_session_tab(keep_open=False)
                except Exception:
                    pass

    def _load_archive(self) -> Dict[str, Any]:
        default_arch: Dict[str, Any] = {
            "version": 1,
            "next_seq": 1,
            "next_card_id": 1,
            "research_kw_counts": {},
            "updated_at": _now_iso_tz(),
            "items": {},
            "batches": {},
            "last_research": None,
        }
        if not self.archive_file.exists():
            return default_arch
        try:
            loaded = json.loads(self.archive_file.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                default_arch.update(loaded)
                if not isinstance(default_arch.get("items"), dict):
                    default_arch["items"] = {}
                if not isinstance(default_arch.get("batches"), dict):
                    default_arch["batches"] = {}
                if not isinstance(default_arch.get("research_kw_counts"), dict):
                    default_arch["research_kw_counts"] = {}
                try:
                    default_arch["next_card_id"] = max(1, int(default_arch.get("next_card_id") or 1))
                except Exception:
                    default_arch["next_card_id"] = 1
                return default_arch
        except Exception:
            pass
        return default_arch

    def get_seed_catalog(self) -> Dict[str, Any]:
        info = get_seed_catalog_info(self.root_dir)
        cfg = self.get_config()
        with self._lock:
            next_cid = int(self._archive.get("next_card_id") or 1)
            kw_counts = dict(self._archive.get("research_kw_counts") or {})
        info["next_card_id"] = next_cid
        info["next_card_ma_id"] = f"S{next_cid:05d}" if info.get("gf41_enabled") else f"F{next_cid:05d}"
        info["scanned_keywords_count"] = len(kw_counts)
        info["seed_categories"] = cfg.get("seed_categories", list(ALL_SEED_CATEGORY_IDS))
        info["rotate_research_keywords"] = bool(cfg.get("rotate_research_keywords", True))
        info["research_batch_size"] = int(cfg.get("research_batch_size", 14))
        info["use_story_cards"] = bool(cfg.get("use_story_cards", True))
        return info

    def shuffle_keywords(
        self,
        *,
        seed_categories: Optional[List[str]] = None,
        count: int = 56,
        custom_keywords: Optional[List[str]] = None,
        save: bool = False,
    ) -> Dict[str, Any]:
        cfg = self.get_config()
        cats = normalize_seed_categories(seed_categories if seed_categories is not None else cfg.get("seed_categories"))
        existing_kws = custom_keywords if custom_keywords is not None else cfg.get("keywords", [])
        packed = build_shuffled_keyword_pack(
            seed_categories=cats,
            count=max(7, min(120, int(count or 56))),
            custom_keywords=existing_kws,
        )
        if save:
            self.save_config({"keywords": packed, "seed_categories": cats})
        return {"ok": True, "keywords": packed, "count": len(packed), "seed_categories": cats}

    def preview_story_cards(
        self,
        *,
        count: int = 10,
        seed_categories: Optional[List[str]] = None,
        keywords_pool: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        cfg = self.get_config()
        cats = normalize_seed_categories(seed_categories if seed_categories is not None else cfg.get("seed_categories"))
        pool = keywords_pool if keywords_pool is not None else cfg.get("keywords") or DEFAULT_TOPIC_KEYWORDS
        with self._lock:
            start_cid = int(self._archive.get("next_card_id") or 1)
        cards, next_cid = allocate_story_seed_cards(
            max(1, min(30, int(count or 10))),
            start_card_id=start_cid,
            seed_categories=cats,
            keywords_pool=pool,
            root_dir=self.root_dir,
        )
        return {
            "ok": True,
            "start_card_id": start_cid,
            "preview_next_card_id": next_cid,
            "cards": cards,
        }

    def _reserve_story_seed_cards(
        self,
        count_n: int,
        *,
        seed_categories: Optional[List[str]] = None,
        keywords_pool: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        with self._lock:
            start_cid = int(self._archive.get("next_card_id") or 1)
            cards, next_cid = allocate_story_seed_cards(
                count_n,
                start_card_id=start_cid,
                seed_categories=seed_categories,
                keywords_pool=keywords_pool,
                root_dir=self.root_dir,
            )
            self._archive["next_card_id"] = next_cid
            self._save_archive()
            return cards

    def _save_archive(self) -> None:
        with self._lock:
            self._archive["updated_at"] = _now_iso_tz()
            _atomic_write_json(self.archive_file, self._archive)

    def get_state(self) -> Dict[str, Any]:
        with self._lock:
            st = dict(self._state)
            st["archive_stats"] = self.get_archive_stats()
            return st

    def stop(self) -> None:
        self._should_stop = True
        with self._lock:
            if self._state.get("running"):
                self._state["message"] = "Đang dừng theo yêu cầu..."

    def _set_state(self, **kwargs) -> None:
        with self._lock:
            self._state.update(kwargs)

    def get_archive_stats(self) -> Dict[str, Any]:
        with self._lock:
            items = list(self._archive.get("items", {}).values())
            by_status = Counter(str(it.get("status") or "DRAFT").upper() for it in items)
            ready_count = sum(v for k, v in by_status.items() if k in AVAILABLE_ARCHIVE_STATUSES)
            dispatched_count = sum(v for k, v in by_status.items() if k in DISPATCHED_ARCHIVE_STATUSES)
            blocked_count = sum(v for k, v in by_status.items() if k in BLOCKED_ARCHIVE_STATUSES)
            return {
                "total": len(items),
                "by_status": dict(by_status),
                "ready_count": ready_count,
                "dispatched_count": dispatched_count,
                "blocked_count": blocked_count,
                "batches_count": len(self._archive.get("batches", {})),
                "next_seq": int(self._archive.get("next_seq", 1)),
            }

    def list_archive(
        self,
        *,
        status: Optional[str] = None,
        batch_id: Optional[str] = None,
        pillar: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = 300,
    ) -> List[Dict[str, Any]]:
        with self._lock:
            items = list(self._archive.get("items", {}).values())
        q = str(search or "").strip().lower()
        st_filter = str(status or "").strip().upper()
        out: List[Dict[str, Any]] = []
        for it in items:
            it_st = str(it.get("status") or "").upper()
            if st_filter and st_filter != "ALL":
                if st_filter == "READY_POOL":
                    if it_st not in AVAILABLE_ARCHIVE_STATUSES:
                        continue
                elif st_filter == "SENT_POOL":
                    if it_st not in DISPATCHED_ARCHIVE_STATUSES:
                        continue
                elif st_filter == "BLOCKED_POOL":
                    if it_st not in BLOCKED_ARCHIVE_STATUSES:
                        continue
                elif it_st != st_filter:
                    continue
            if batch_id and str(it.get("batch_id") or "") != batch_id:
                continue
            if pillar and pillar != "ALL" and str(it.get("pillar") or "") != pillar:
                continue
            if q:
                hay = " ".join(
                    str(it.get(k) or "")
                    for k in ("story_id", "title_id", "title_ja", "title_vi", "premise_vi", "evidence_proof", "linked_ma_id")
                ).lower()
                if q not in hay:
                    continue
            out.append(dict(it))
        out.sort(key=lambda x: (str(x.get("created_at") or ""), str(x.get("story_id") or "")), reverse=True)
        return out[: max(1, int(limit))]

    def list_batches(self) -> List[Dict[str, Any]]:
        with self._lock:
            bs = [dict(v) for v in self._archive.get("batches", {}).values()]
        bs.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
        return bs

    def delete_archive_item(self, story_id: str) -> Dict[str, Any]:
        with self._lock:
            if story_id not in self._archive["items"]:
                raise KeyError(f"Không tìm thấy {story_id}")
            item = self._archive["items"][story_id]
            if str(item.get("status") or "").upper() == "LOCKED":
                raise ValueError(f"{story_id} đang LOCKED, không được phép xóa.")
            item["status"] = "RETIRED"
            item["notes"] = f"{item.get('notes', '')} | Retired {dt.datetime.now().strftime('%Y-%m-%d %H:%M')}".strip(" |")
            self._save_archive()
            return dict(item)

    def _alloc_story_id(self, batch_id: str) -> str:
        with self._lock:
            seq = int(self._archive.get("next_seq", 1))
            ymd = _today_ymd()
            while True:
                cand = f"JP-{ymd}-{batch_id[-4:]}-{seq:04d}"
                seq += 1
                if cand not in self._archive["items"]:
                    self._archive["next_seq"] = seq
                    return cand

    # ------------------------------------------------------------------
    # Đồng bộ kho kịch bản / dàn ý hiện có + Import CSV/TXT
    # ------------------------------------------------------------------

    def sync_existing_projects_and_kho(self) -> Dict[str, Any]:
        """
        Tự động đồng bộ toàn bộ tiêu đề + dấu vân tay từ `projects_kho/`, `saved_ideas.json`
        và `KHO_PHAN_LOAI/` vào Archive để mọi batch 50 tiêu đề đều check trùng với kho thật.
        """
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
                mid = base.name
                if mid not in seen_ma:
                    seen_ma.add(mid)
                    proj_entries.append((mid, base))
            else:
                for sub in sorted(base.iterdir()):
                    if sub.is_dir() and not sub.name.startswith("_"):
                        if sub.name not in seen_ma and ((sub / "idea_info.json").exists() or (sub / "step3_architecture.txt").exists()):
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
                        info = {}
                title_ja = str(
                    info.get("locked_title")
                    or info.get("draft_title_ja")
                    or info.get("title")
                    or ""
                ).strip()
                if not title_ja:
                    continue
                sid = str(info.get("title_engine_story_id") or f"KHO-{mid}").strip()
                fp_raw: Dict[str, str] = {}
                for fp_name in ("dau_van_tay_dan_y.json", "dau_van_tay_noi_dung.json"):
                    fp_path = pdir / fp_name
                    if fp_path.exists():
                        try:
                            loaded_fp = json.loads(fp_path.read_text(encoding="utf-8-sig"))
                            if isinstance(loaded_fp, dict):
                                axes = loaded_fp.get("axes") if isinstance(loaded_fp.get("axes"), dict) else loaded_fp
                                fp_raw = {
                                    "relationship": str(axes.get("D1_nhan_vat_va_quan_he") or axes.get("relationship") or ""),
                                    "setting": str(axes.get("D2_boi_canh_va_nghe_nghiep") or axes.get("setting") or ""),
                                    "trigger": str(axes.get("D3_bien_co_mo_dau") or axes.get("trigger") or ""),
                                    "conflict": str(axes.get("D4_xung_dot_chinh") or axes.get("conflict") or ""),
                                    "hidden_secret": str(axes.get("D6_bi_mat_duoc_giau") or axes.get("hidden_secret") or ""),
                                    "proof": str(axes.get("D5_vat_chung_giai_quyet") or axes.get("proof") or ""),
                                    "causal_chain": str(axes.get("D8_cao_trao_chinh") or axes.get("causal_chain") or ""),
                                    "reveal_ladder": str(axes.get("D7_lat_keo_chinh") or axes.get("reveal_ladder") or ""),
                                    "payoff": str(axes.get("D9_hau_qua_va_ket_cuc") or axes.get("payoff") or ""),
                                    "ending_state": str(axes.get("D10_chi_tiet_dong_lai") or axes.get("ending_state") or ""),
                                }
                                break
                        except Exception:
                            pass
                has_sc = (pdir / "script_clean.txt").exists()
                has_dy = (pdir / "step3_architecture.txt").exists()
                approved_sc = bool(info.get("approved_for_script") is True)
                st_val = (
                    "PUBLISHED"
                    if (info.get("status") == "VIDEO_DONE")
                    else (
                        "SCRIPTING"
                        if has_sc
                        else ("LOCKED" if (has_dy or approved_sc) else "RESERVED")
                    )
                )
                norm = normalize_title_exact(title_ja)
                fp_norm = _normalize_fingerprint(fp_raw, {"mini_outline_vi": info.get("summary_vi") or info.get("story_synopsis") or ""})

                target_sid = sid if sid in self._archive["items"] else ""
                if not target_sid:
                    for ex_sid, ex_item in self._archive["items"].items():
                        if str(ex_item.get("linked_ma_id") or "").strip() == mid:
                            target_sid = ex_sid
                            break

                if target_sid and target_sid in self._archive["items"]:
                    cur = self._archive["items"][target_sid]
                    cur["title_ja"] = title_ja
                    cur["title_norm"] = norm
                    if any(fp_norm.values()):
                        cur["fingerprint"] = fp_norm
                    cur["linked_ma_id"] = mid
                    cur["has_outline"] = has_dy
                    cur["approved_for_script"] = approved_sc
                    cur["has_script"] = has_sc
                    cur_st = str(cur.get("status") or "").upper()
                    if cur_st not in BLOCKED_ARCHIVE_STATUSES:
                        if st_val in ("PUBLISHED", "SCRIPTING", "LOCKED"):
                            cur["status"] = st_val
                        elif cur_st != "SENT_TO_OUTLINE":
                            cur["status"] = st_val
                    updated += 1
                else:
                    self._archive["items"][sid] = {
                        "story_id": sid,
                        "title_id": f"{sid}-A",
                        "variant_id": "A",
                        "revision": 1,
                        "created_at": _now_iso_tz(),
                        "batch_id": "KHO_SYNC",
                        "language": "ja",
                        "channel": "MAIN",
                        "pillar": "kho_synced",
                        "style_id": "",
                        "mechanism_id": "",
                        "title_ja": title_ja,
                        "title_norm": norm,
                        "title_vi": str(info.get("dich_y_tieu_de_vi") or ""),
                        "premise_vi": str(info.get("story_synopsis") or info.get("summary_vi") or title_ja),
                        "fingerprint": fp_norm,
                        "title_promise": "",
                        "evidence_proof": fp_norm.get("proof", ""),
                        "proof_origin": fp_norm.get("proof", ""),
                        "keywords": [],
                        "source_ids": [],
                        "vidiq_verdict": "UNAVAILABLE",
                        "capacity_gate": "PASS" if (has_sc or has_dy) else "UNKNOWN",
                        "quality_score": 0,
                        "score_status": "ARCHIVED_SCRIPT",
                        "dup_status": "BASELINE",
                        "max_story_sim": 0.0,
                        "nearest_id": "",
                        "dup_scope": "projects_kho",
                        "status": st_val,
                        "locked_title": title_ja if (has_sc or has_dy) else "",
                        "linked_ma_id": mid,
                        "notes": f"Đồng bộ từ dự án {mid}",
                    }
                    added += 1
            if added or updated:
                self._save_archive()
        return {"added": added, "updated": updated, "total": len(self._archive["items"])}

    def import_legacy_titles_text(self, raw_text: str, source_label: str = "IMPORT_USER") -> Dict[str, Any]:
        """Nhập danh sách tiêu đề cũ (1 dòng = 1 tiêu đề Nhật, hoặc CSV) vào kho lưu để chống trùng."""
        text = str(raw_text or "").strip()
        if not text:
            raise ValueError("Chưa nhập nội dung tiêu đề/CSV để import.")
        rows_to_import: List[Dict[str, str]] = []
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if lines and "," in lines[0] and any(h in lines[0].lower() for h in ("title_ja", "tieu_de", "tiêu_đề")):
            reader = csv.DictReader(lines)
            for row in reader:
                tja = str(row.get("title_ja") or row.get("TIÊU_ĐỀ_NHẬT_NHÁP_CHƯA_KHÓA") or row.get("locked_title") or "").strip()
                if tja:
                    rows_to_import.append(
                        {
                            "story_id": str(row.get("story_id") or "").strip(),
                            "title_ja": tja,
                            "title_vi": str(row.get("title_vi") or row.get("DỊCH_Ý_TIÊU_ĐỀ_VI") or "").strip(),
                            "premise_vi": str(row.get("premise_vi") or row.get("PREMISE_GỐC_STEP1") or "").strip(),
                        }
                    )
        else:
            for ln in lines:
                clean = re.sub(r"^(?:[Pp]\d{1,3}|JP-[\w-]+)\s*[—–\-:|]\s*", "", ln).strip()
                if clean:
                    rows_to_import.append({"story_id": "", "title_ja": clean, "title_vi": "", "premise_vi": ""})

        imported = 0
        collisions = 0
        batch_tag = f"IMP-{_today_ymd()}"
        with self._lock:
            existing_norms = {it.get("title_norm"): sid for sid, it in self._archive["items"].items() if it.get("title_norm")}
            for row in rows_to_import:
                tja = row["title_ja"]
                norm = normalize_title_exact(tja)
                if not norm:
                    continue
                if norm in existing_norms:
                    collisions += 1
                    continue
                sid = row["story_id"] or self._alloc_story_id(batch_tag)
                if sid in self._archive["items"]:
                    # Kiểm tra collision khác payload
                    if self._archive["items"][sid].get("title_norm") != norm:
                        collisions += 1
                        continue
                existing_norms[norm] = sid
                self._archive["items"][sid] = {
                    "story_id": sid,
                    "title_id": f"{sid}-A",
                    "variant_id": "A",
                    "revision": 1,
                    "created_at": _now_iso_tz(),
                    "batch_id": batch_tag,
                    "language": "ja",
                    "channel": "LEGACY_IMPORT",
                    "pillar": "imported",
                    "style_id": "",
                    "mechanism_id": "",
                    "title_ja": tja,
                    "title_norm": norm,
                    "title_vi": row["title_vi"],
                    "premise_vi": row["premise_vi"] or row["title_vi"] or tja,
                    "fingerprint": _normalize_fingerprint({}, {"mini_outline_vi": row["premise_vi"]}),
                    "title_promise": "",
                    "evidence_proof": "",
                    "proof_origin": "",
                    "keywords": [],
                    "source_ids": [source_label],
                    "vidiq_verdict": "UNAVAILABLE",
                    "capacity_gate": "UNKNOWN",
                    "quality_score": 0,
                    "score_status": "IMPORTED",
                    "dup_status": "BASELINE",
                    "max_story_sim": 0.0,
                    "nearest_id": "",
                    "dup_scope": source_label,
                    "status": "RETIRED",
                    "locked_title": tja,
                    "notes": f"Nhập từ {source_label}",
                }
                imported += 1
            self._save_archive()
        return {"imported": imported, "collisions": collisions, "total": len(self._archive["items"])}

    # ------------------------------------------------------------------
    # Bước 1: Nghiên cứu thị trường Nhật (Autocomplete + yt-dlp + ChatGPT Web Search Project)
    # ------------------------------------------------------------------

    def _run_ai_research_synthesis(
        self,
        autocomplete_data: Dict[str, Any],
        youtube_data: Dict[str, Any],
        vidiq_imported: Dict[str, Dict[str, Any]],
        *,
        keywords: Optional[List[str]] = None,
        cg_session: Optional[Any] = None,
        use_chatgpt_web: Optional[bool] = None,
        acc_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        cfg = self.get_config()
        use_cg = cfg.get("use_chatgpt_web", True) if use_chatgpt_web is None else bool(use_chatgpt_web)
        sugs = autocomplete_data.get("all_suggestions", [])[:35]
        vids = youtube_data.get("outliers", [])[:15]
        vid_lines = [
            f"- {v.get('title', '')} (views={v.get('views', 'NOT_PROVIDED')}, avg_vph={v.get('avg_views_per_hour', 'NOT_PROVIDED')}, ratio={v.get('outlier_ratio', 'NOT_PROVIDED')}, ch={v.get('channel_name', '')})"
            for v in vids
        ]
        kw_lines = [f"- {kw}: {info}" for kw, info in list(vidiq_imported.items())[:15]]
        kw_seed_txt = ", ".join(keywords or DEFAULT_TOPIC_KEYWORDS[:6])

        # Nếu dùng ChatGPT Web: đảm bảo Project-only riêng biệt đã sẵn sàng trước khi tìm kiếm/tổng hợp
        if use_cg:
            self.ensure_title_project(
                acc_id=acc_id,
                project_name=cfg.get("title_project_name"),
                existing_session=cg_session,
            )

        web_search_block = (
            f"\nYÊU CẦU TÌM KIẾM TRỰC TUYẾN TRÊN CHATGPT (WEB SEARCH):\n"
            f"- Hãy DÙNG TÍNH NĂNG TÌM KIẾM WEB TRỰC TUYẾN để tra cứu YouTube Nhật Bản (`youtube.com`, từ khóa `{kw_seed_txt}`, 30–90 ngày gần đây).\n"
            f"- Tìm thêm 8–12 video drama kể chuyện dài tiếng Nhật thật (朗読 / 感動する話 / スカッと) đang thu hút người xem 50–75 tuổi và điền vào `web_searched_outliers`.\n"
            f"- TUYỆT ĐỐI KHÔNG bịa URL hay lượt xem thật nếu bạn không đọc được từ web; nếu thiếu số views thì ghi `NOT_PROVIDED`."
            if use_cg
            else ""
        )

        prompt = f"""Bạn là chuyên gia nghiên cứu YouTube Drama kể chuyện dài tiếng Nhật (khán giả 50–75 tuổi).
Hãy tổng hợp dữ liệu QUAN SÁT THỰC TẾ dưới đây{ ' kết hợp tìm kiếm trực tuyến qua Web Search của bạn' if use_cg else '' } (tuyệt đối không bịa số liệu còn thiếu):
{web_search_block}

1. Gợi ý YouTube Autocomplete Nhật ({len(sugs)} cụm):
{chr(10).join('- ' + s for s in sugs) if sugs else '(Không lấy được Autocomplete)'}

2. Video đối thủ / SERP Nhật thu được qua yt-dlp ({len(vid_lines)} video):
{chr(10).join(vid_lines) if vid_lines else '(Không có video quan sát từ yt-dlp)'}

3. Dữ liệu vidIQ/Nexlev người dùng import ({len(kw_lines)} dòng):
{chr(10).join(kw_lines) if kw_lines else '(Chưa import vidIQ CSV)'}

Xuất DUY NHẤT JSON chuẩn có các trường (tuyệt đối không dùng dấu nháy kép ASCII `"` chưa escape trong chuỗi):
{{
  "dna_summary": "Tóm tắt cấu trúc Title DNA Nhật nổi bật trong tập quan sát (tối đa 5 câu)",
  "web_searched_outliers": [
    {{"title": "Tiêu đề video tiếng Nhật tìm được từ web", "channel": "Tên kênh hoặc NOT_PROVIDED", "url": "URL thật hoặc rỗng", "views_note": "NOT_PROVIDED hoặc số liệu đọc được", "why_viral": "Cơ chế hút click 1 câu"}}
  ],
  "gap_map": [
    {{"pillar": "secret_gratitude|inlaw_betrayal_divorce|dignity_reversal|domestic_mystery|mature_romance", "opportunity": "HIGH|MED|LOW", "reason": "Lý do ngắn gắn dữ liệu thực hoặc CREATIVE_GAP_HYPOTHESIS"}}
  ],
  "mechanisms": [
    {{"id": "M01", "name": "Tên cơ chế ngắn", "relation": "...", "wound": "...", "trigger": "...", "proof": "...", "gap": "...", "reveal_ladder": "R1 -> R2 -> R3", "payoff": "..."}}
  ]
}}
Sinh 6–8 mechanisms M01..M08 đa dạng (tránh sáo rỗng CEO/tỷ phú/phép màu)."""
        try:
            raw = self._ask_title_ai(
                prompt,
                step_label="RESEARCH_WEB",
                cg_session=cg_session,
                use_chatgpt_web=use_cg,
                acc_id=acc_id,
                timeout_sec=480,
                temperature=0.25,
            )
            parsed = _extract_json_payload(raw)
            if isinstance(parsed, dict) and isinstance(parsed.get("mechanisms"), list):
                mechs = [m for m in parsed["mechanisms"] if isinstance(m, dict) and m.get("name")]
                web_outs = [
                    x for x in (parsed.get("web_searched_outliers") or [])
                    if isinstance(x, dict) and str(x.get("title") or "").strip()
                ]
                return {
                    "dna_summary": str(parsed.get("dna_summary") or ""),
                    "gap_map": parsed.get("gap_map") if isinstance(parsed.get("gap_map"), list) else [],
                    "mechanisms": mechs[:10] if mechs else list(DEFAULT_MECHANISMS),
                    "web_searched_outliers": web_outs,
                    "ai_synthesized": True,
                    "engine": "CHATGPT_WEB_PROJECT" if use_cg else "9ROUTER_API",
                }
        except RuntimeError:
            if use_cg:
                raise
        except Exception as exc:
            engine_lbl = "ChatGPT Web" if use_cg else "9router"
            log_warn(f"[TitleResearch] Fallback mechanism library mặc định do lỗi {engine_lbl} synthesis: {exc}", category="CLUSTER")
        return {
            "dna_summary": "Tổng hợp mặc định theo Corpus 35 kịch bản gốc (gia đình, vật chứng, 3 tầng thông tin).",
            "gap_map": [
                {"pillar": k, "opportunity": "HIGH" if pct >= 20 else "MED", "reason": "CREATIVE_GAP_HYPOTHESIS từ Corpus"}
                for k, _, pct in PILLAR_SPECS
            ],
            "mechanisms": list(DEFAULT_MECHANISMS),
            "web_searched_outliers": [],
            "ai_synthesized": False,
            "engine": "DEFAULT_CORPUS",
        }

    def run_research_sync(
        self,
        *,
        keywords: Optional[List[str]] = None,
        competitor_channels: Optional[List[str]] = None,
        vidiq_raw_import: Optional[str] = None,
        use_ytdlp: Optional[bool] = None,
        seed_categories: Optional[List[str]] = None,
        rotate_keywords: Optional[bool] = None,
        research_batch_size: Optional[int] = None,
        cg_session: Optional[Any] = None,
        use_chatgpt_web: Optional[bool] = None,
        acc_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Chạy đầy đủ pha Research: Xoay vòng Hạt Giống đa ngách + Autocomplete JP + SERP/Outliers + vidIQ + ChatGPT Web Search."""
        cfg = self.get_config()
        use_cg = cfg.get("use_chatgpt_web", True) if use_chatgpt_web is None else bool(use_chatgpt_web)
        target_acc = str(acc_id or cfg.get("chatgpt_acc_id") or "acc_1").strip() or "acc_1"
        raw_kw_pool = [str(k).strip() for k in (keywords if keywords is not None else cfg.get("keywords") or DEFAULT_TOPIC_KEYWORDS) if str(k).strip()]
        if not raw_kw_pool:
            raw_kw_pool = list(DEFAULT_TOPIC_KEYWORDS)
        active_cats = normalize_seed_categories(seed_categories if seed_categories is not None else cfg.get("seed_categories"))
        do_rotate = cfg.get("rotate_research_keywords", True) if rotate_keywords is None else bool(rotate_keywords)
        rot_batch_sz = max(4, min(40, int(research_batch_size if research_batch_size is not None else cfg.get("research_batch_size", 14))))
        with self._lock:
            kw_counts_now = dict(self._archive.get("research_kw_counts") or {})
        kw_list, updated_kw_counts, rot_meta = select_rotated_research_keywords(
            raw_kw_pool,
            seed_categories=active_cats,
            history_counts=kw_counts_now,
            batch_size=rot_batch_sz,
            rotate=do_rotate,
        )
        with self._lock:
            self._archive["research_kw_counts"] = updated_kw_counts
            self._save_archive()

        ch_list = [str(c).strip() for c in (competitor_channels if competitor_channels is not None else cfg.get("competitor_channels") or []) if str(c).strip()]
        vidiq_raw = vidiq_raw_import if vidiq_raw_import is not None else str(cfg.get("vidiq_raw_import") or "")
        do_ytdlp = cfg.get("use_ytdlp_search", True) if use_ytdlp is None else bool(use_ytdlp)

        owns_session = use_cg and cg_session is None
        active_sess = cg_session
        try:
            if use_cg:
                self._set_state(step="RESEARCH — Khởi tạo Project ChatGPT Tìm Tiêu Đề riêng biệt", progress=5, message=f"Đang kiểm tra Chrome ({target_acc}) & Project-only '{cfg.get('title_project_name', 'NHAT_TIM_TIEU_DE')}'...")
                if active_sess is None:
                    active_sess = cgweb.ChatGPTWebSession(
                        project_id="TITLE_RESEARCH",
                        acc_id=target_acc,
                        cg_project_url=str(cfg.get("title_project_url") or "").strip() or None,
                    )
                self.ensure_title_project(
                    acc_id=target_acc,
                    project_name=cfg.get("title_project_name"),
                    existing_session=active_sess,
                )

            rot_desc = f"{len(kw_list)}/{len(raw_kw_pool)} từ khóa xoay vòng đa ngách" if rot_meta.get("rotated") else f"{len(kw_list)} từ khóa"
            self._set_state(step="RESEARCH — Quét Autocomplete Nhật (hl=ja&gl=jp)", progress=10, message=f"Đang lấy gợi ý YouTube Autocomplete JP ({rot_desc})...")
            ac_res = fetch_youtube_autocomplete_jp(kw_list, should_stop_cb=lambda: self._should_stop, max_queries=max(12, len(kw_list)))

            # Kết hợp từ khóa xoay vòng + top gợi ý mới sạch cho bước SERP
            merged_queries = list(dict.fromkeys(kw_list + ac_res.get("all_suggestions", [])[:6]))
            if do_ytdlp and not self._should_stop:
                self._set_state(step="RESEARCH — Quét video & kênh đối thủ YouTube", progress=22, message="Đang tìm video dài & tính Outlier/Baseline qua yt-dlp...")
                yt_res = fetch_youtube_serp_and_competitors(
                    merged_queries,
                    competitor_channels=ch_list,
                    should_stop_cb=lambda: self._should_stop,
                    max_queries=6,
                )
            else:
                yt_res = {
                    "tool_status": "UNAVAILABLE",
                    "outliers": [],
                    "competitor_shortlist": [],
                    "serp_relevance": {},
                    "source_ledger": [],
                }

            vidiq_imported = parse_imported_vidiq_data(vidiq_raw)
            vidiq_audit_rows: List[Dict[str, Any]] = []
            serp_rel = yt_res.get("serp_relevance") or {}
            now_ts = _now_iso_tz()
            all_audit_kws = list(dict.fromkeys(merged_queries + list(vidiq_imported.keys())))
            for kw in all_audit_kws[:40]:
                rel_int, rel_note = _score_intent_relevance(kw)
                imp = vidiq_imported.get(kw)
                sr = serp_rel.get(kw)
                sr_txt = sr.get("serp_relevance", "NOT_PROVIDED") if isinstance(sr, dict) else "NOT_PROVIDED"
                if imp:
                    v_src = imp["vidiq_source"]
                    t_stat = "IMPORTED"
                    dec = "ACCEPT_SEED" if rel_int >= 2 else "REVIEW_INTENT"
                else:
                    v_src = "NOT_CONNECTED_IN_LOCAL_APP"
                    t_stat = "UNAVAILABLE"
                    dec = "PROVISIONAL_SEED" if rel_int >= 2 else "SKIP_LOW_INTENT"
                vidiq_audit_rows.append(
                    {
                        "keyword_ja": kw,
                        "intent": "drama_narration_jp" if rel_int >= 2 else "broad",
                        "pillar": "",
                        "vidiq_volume": imp["vidiq_volume"] if imp else "NOT_PROVIDED",
                        "vidiq_competition": imp["vidiq_competition"] if imp else "NOT_PROVIDED",
                        "vidiq_overall_score": imp["vidiq_overall_score"] if imp else "NOT_PROVIDED",
                        "vidiq_growth": imp["vidiq_growth"] if imp else "NOT_PROVIDED",
                        "vidiq_jp_volume": imp["vidiq_jp_volume"] if imp else "NOT_PROVIDED",
                        "locale": "ja-JP",
                        "checked_at": imp["checked_at"] if imp else now_ts,
                        "vidiq_source": v_src,
                        "tool_status": t_stat,
                        "intent_relevance": rel_int,
                        "serp_relevance": sr_txt,
                        "decision": dec,
                        "notes": rel_note if imp else f"{rel_note}; thiếu metric vidIQ thật (cần import CSV nếu muốn VERIFIED)",
                    }
                )

            ai_lbl = "ChatGPT Web Search (Project-only)" if use_cg else "9router"
            self._set_state(step=f"RESEARCH — Tìm kiếm & Phân tích DNA qua {ai_lbl}", progress=32, message=f"Đang dùng {ai_lbl} tra cứu xu hướng Nhật, Gap Map & Mechanism Library...")
            synth = self._run_ai_research_synthesis(
                ac_res,
                yt_res,
                vidiq_imported,
                keywords=kw_list,
                cg_session=active_sess,
                use_chatgpt_web=use_cg,
                acc_id=target_acc,
            )

            ledger = list(ac_res.get("source_ledger", [])) + list(yt_res.get("source_ledger", []))
            outliers_merged = list(yt_res.get("outliers", []))
            seen_out_titles = {normalize_title_exact(o.get("title", "")) for o in outliers_merged if o.get("title")}
            for w_idx, wout in enumerate(synth.get("web_searched_outliers") or [], start=1):
                wtitle = str(wout.get("title") or "").strip()
                wnorm = normalize_title_exact(wtitle)
                if not wtitle or wnorm in seen_out_titles:
                    continue
                seen_out_titles.add(wnorm)
                outliers_merged.append(
                    {
                        "title": wtitle,
                        "channel_name": str(wout.get("channel") or "ChatGPT Web Search").strip(),
                        "url": str(wout.get("url") or "").strip(),
                        "views": str(wout.get("views_note") or "NOT_PROVIDED").strip(),
                        "avg_views_per_hour": "NOT_PROVIDED",
                        "outlier_ratio": "NOT_PROVIDED",
                        "outlier_tier": "WEB_SEARCH_OBSERVED",
                        "why_viral": str(wout.get("why_viral") or "").strip(),
                    }
                )
                ledger.append(
                    {
                        "source_id": f"CGW-{w_idx:03d}",
                        "provider": "chatgpt_web_search",
                        "url_or_id": str(wout.get("url") or wtitle[:60]),
                        "query": ", ".join(kw_list[:3]),
                        "market": "JP",
                        "locale": "ja-JP",
                        "metric_name": "web_search_video",
                        "value": str(wout.get("views_note") or "NOT_PROVIDED"),
                        "unit": "views_note",
                        "published_at": "NOT_PROVIDED",
                        "observed_at": now_ts,
                        "time_window": "chatgpt_web_search",
                        "access_status": "OBSERVED" if wout.get("url") else "PARTIAL",
                        "limitations": "Thu thập qua ChatGPT Web Search trong Project riêng",
                    }
                )

            if vidiq_imported:
                vidiq_status = "VERIFIED" if len(vidiq_imported) >= max(3, len(kw_list) // 2) else "PARTIAL"
            elif ac_res.get("all_suggestions") or outliers_merged:
                vidiq_status = "PARTIAL"
            else:
                vidiq_status = "UNAVAILABLE"

            if vidiq_imported:
                ledger.append(
                    {
                        "source_id": f"VDQ-{len(ledger)+1:03d}",
                        "provider": "vidiq_user_import",
                        "url_or_id": "imported_csv_or_text",
                        "query": f"{len(vidiq_imported)} keywords",
                        "market": "JP",
                        "locale": "ja-JP",
                        "metric_name": "imported_vidiq_metrics",
                        "value": len(vidiq_imported),
                        "unit": "keywords",
                        "published_at": "NOT_PROVIDED",
                        "observed_at": now_ts,
                        "time_window": "imported_snapshot",
                        "access_status": "IMPORTED",
                        "limitations": "Dữ liệu do người dùng import từ vidIQ/Nexlev",
                    }
                )

            research_pkg = {
                "observed_at": now_ts,
                "vidiq_status": vidiq_status,
                "autocomplete_status": "CALLED_OK" if ac_res.get("all_suggestions") else "PARTIAL",
                "youtube_serp_status": yt_res.get("tool_status", "UNAVAILABLE"),
                "research_engine": synth.get("engine", ai_lbl),
                "title_project_url": str(self.get_config().get("title_project_url") or ""),
                "queries": kw_list,
                "all_keywords_pool": raw_kw_pool,
                "seed_categories": active_cats,
                "rotation_summary": rot_meta,
                "suggestions": ac_res.get("all_suggestions", []),
                "suggestions_by_query": ac_res.get("suggestions_by_query", {}),
                "competitor_shortlist": yt_res.get("competitor_shortlist", []),
                "outliers": outliers_merged,
                "vidiq_audit": vidiq_audit_rows,
                "source_ledger": ledger,
                "dna_summary": synth.get("dna_summary", ""),
                "gap_map": synth.get("gap_map", []),
                "mechanisms": synth.get("mechanisms", list(DEFAULT_MECHANISMS)),
            }
            with self._lock:
                self._archive["last_research"] = research_pkg
                self._state["last_research"] = {
                    "observed_at": now_ts,
                    "vidiq_status": vidiq_status,
                    "research_engine": research_pkg["research_engine"],
                    "title_project_url": research_pkg["title_project_url"],
                    "rotated_queries_count": len(kw_list),
                    "pool_keywords_count": len(raw_kw_pool),
                    "rotation_summary": rot_meta,
                    "suggestions_count": len(research_pkg["suggestions"]),
                    "outliers_count": len(research_pkg["outliers"]),
                    "competitors_count": len(research_pkg["competitor_shortlist"]),
                    "mechanisms_count": len(research_pkg["mechanisms"]),
                    "dna_summary": research_pkg["dna_summary"],
                }
                self._save_archive()
            return research_pkg
        finally:
            if owns_session and active_sess is not None:
                try:
                    active_sess.close_session_tab(keep_open=False)
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # Bước 2: Sinh 50 Tiêu Đề + Mini-Outline + 10 Fingerprint (ChatGPT Project-Only)
    # ------------------------------------------------------------------

    def _generate_chunk_via_ai(
        self,
        *,
        batch_id: str,
        chunk_idx: int,
        specs: List[Tuple[str, str, str, str]],  # (pillar_key, pillar_lbl, style_id, mech_id)
        research_pkg: Dict[str, Any],
        avoid_titles_sample: List[str],
        existing_sig_hints: List[str],
        min_score: int = 90,
        slot_cards: Optional[List[Dict[str, Any]]] = None,
        cg_session: Optional[Any] = None,
        use_chatgpt_web: Optional[bool] = None,
        acc_id: Optional[str] = None,
        step_prefix: str = "GENERATE",
    ) -> List[Dict[str, Any]]:
        mechs = research_pkg.get("mechanisms") or DEFAULT_MECHANISMS
        mech_brief = "\n".join(
            f"- {m.get('id')}: {m.get('name')} | {m.get('reveal_ladder', '')}"
            for m in mechs[:10]
        )
        sug_sample = list(dict.fromkeys(
            (research_pkg.get("queries") or [])[:10] + (research_pkg.get("suggestions") or [])[:12]
        ))[:18]
        out_sample = [str(v.get("title") or "") for v in research_pkg.get("outliers", [])[:8] if v.get("title")]
        cards_seq = list(slot_cards or [])
        slot_line_items: List[str] = []
        for i, spec_row in enumerate(specs):
            pk, pl, sid, mid = spec_row[:4]
            card = cards_seq[i] if i < len(cards_seq) else None
            base_line = f"{i+1}. pillar={pk} ({pl}), style={sid}, mechanism={mid}"
            if isinstance(card, dict) and card.get("seed_summary"):
                base_line += f"\n   -> HẠT GIỐNG GF(41) ĐỘC BẢN: {card['seed_summary']}"
            slot_line_items.append(base_line)

        card_rule = (
            "\n3. GIEO THẺ HẠT GIỐNG GF(41): Mỗi slot đã được cấp 1 thẻ độc bản (`S000xx`) có Nghề/Thế giới, Quan hệ, Biến cố, Bước ngoặt & Vật tín hiệu riêng (đảm bảo tối đa <=23% trùng cấu trúc giữa 100 slot). BẮT BUỘC sáng tác đúng thế giới, nghề nghiệp, vật tín hiệu và góc nhìn của thẻ đó — TUYỆT ĐỐI không kéo nhiều slot về cùng một kiểu bối cảnh sổ tiết kiệm/bệnh viện cũ!"
            if cards_seq
            else ""
        )

        prompt = f"""Bạn là chuyên gia NHẬT_DRAMA sáng tạo tiêu đề & tiền đề truyện kể dài tiếng Nhật (khán giả 50–75 tuổi).
Nhiệm vụ: Sinh ĐÚNG {len(specs)} câu chuyện ĐỘC LẬP HOÀN TOÀN (không biến thể cùng truyện) cho lô {batch_id} chunk #{chunk_idx}, BẮT BUỘC ĐẠT CHẤT LƯỢNG >= {min_score}/100.

QUY TẮC BẮT BUỘC:
1. `title_ja`: Tiếng Nhật tự nhiên chuẩn người 50–75 tuổi, dài 55–100 ký tự, có ít nhất 1 câu hỏi mở + 1 chi tiết đời thực sắc nét (vật chứng/thời điểm/lời nói đối lập), KHÔNG spoil đáp án cuối, KHÔNG hashtag, KHÔNG ghi 実話/実録, TUYỆT ĐỐI KHÔNG dùng cliché (`CEO`, `億万長者`, `大富豪`, `凍りついた`, `言葉を失った`, `その瞬間`).
2. ĐỘ ĐỘC LẬP TUYỆT ĐỐI: Mỗi câu chuyện trong chunk PHẢI có bối cảnh nghề nghiệp, vật chứng vật lý, biến cố mở đầu (trigger) và bí mật KHÁC BIỆT HOÀN TOÀN nhau (>=4/6 trục khác nhau). Xem `mechanism_id` chỉ là khung nhịp 3 tầng, TUYỆT ĐỐI KHÔNG lặp mô-típ với các bài sau:
{chr(10).join('- ' + x for x in avoid_titles_sample[:45]) if avoid_titles_sample else '- (Kho hiện tại chưa có nhiều mẫu trùng)'}{card_rule}
Gợi ý từ khóa Nhật đa ngách thực tế: {', '.join(sug_sample) if sug_sample else '義母, 介護, 熟年離婚, 相続, 老舗, 町工場'}
Mẫu tham khảo thị trường (CHỈ học cấu trúc tò mò, CẤM sao chép câu chuyện):
{chr(10).join('- ' + x for x in out_sample) if out_sample else '- (Dùng cấu trúc 3 tầng Reveal + vật chứng đời thực)'}
Danh mục Mechanism (chỉ dùng làm cấu trúc gợi ý, bắt buộc tự sáng tác tình huống & vật chứng mới hoàn toàn):
{mech_brief}

DANH SÁCH {len(specs)} SLOT CẦN SINH ĐÚNG THỨ TỰ:
{chr(10).join(slot_line_items)}

Với MỖI slot trả 1 object JSON đủ các trường sau (ngắn gọn, súc tích nhưng ĐỦ chức năng đối chiếu):
- `slot`: số thứ tự 1..{len(specs)}
- `seed_card_id` (mã `S000xx` nếu được cấp), `seed_category` (ngách nếu có)
- `title_ja`, `title_vi`
- `pillar`, `style_id`, `mechanism_id`, `pov` (`私(nữ)|私/僕(nam)|ngôi 3`)
- `keywords`: mảng 2–4 từ khóa Nhật phù hợp
- `relation`, `setting`, `trigger`, `conflict`, `evidence_proof`, `proof_access`, `protagonist_want_wound`, `antagonist_motive`
- `reveal_1` (fact), `reveal_2` (deeper fact), `reveal_3` (meaning/relationship reversal)
- `payoff`, `callback`, `title_promise`, `turns_count` (8–12), `mini_outline_vi` (4–7 câu tóm chuỗi nhân quả)
- `logic_risk_note`, `thumbnail_angle`
- `fp`: object đủ ĐÚNG 10 trường tiếng Việt (không dựa vào tên riêng/số tiền làm khác biệt chính):
  `relationship`, `setting`, `trigger`, `conflict`, `hidden_secret`, `proof`, `causal_chain`, `reveal_ladder`, `payoff`, `ending_state`
- `t_scores`: `{{"T1":0..15,"T2":0..12,"T3":0..10,"T4":0..10,"T5":0..10,"T6":0..10,"T7":0..12,"T8":0..10,"T9":0..6,"T10":0..5}}`
  (CHẤM NGHIÊM KHẮC: Chỉ chấm tổng >= {min_score} khi tiêu đề 55–100 ký tự thực sự gây tò mò mạnh, sạch cliché, có 3 Reveal tăng dần + `proof_access` tự nhiên + Payoff/Callback trọn vẹn; nếu bài nào còn gợn/lỏng/yếu hãy tự chấm < {min_score} để vòng Repair nâng cấp.)
(Lưu ý: Viết súc tích mỗi trường 1 câu ngắn rõ ý. QUY TẮC JSON: Tuyệt đối KHÔNG dùng dấu nháy kép ASCII `"` bên trong chuỗi giá trị tiếng Việt/Nhật — thay bằng `「」` hoặc dấu nháy đơn `'`; không xuống dòng thô trong chuỗi.)

Chỉ xuất DUY NHẤT JSON dạng `{{"items": [ ... ]}}` với đủ {len(specs)} phần tử."""

        last_err: Optional[Exception] = None
        for parse_try in range(2):
            prompt_use = prompt if parse_try == 0 else (
                prompt + "\n\n[CẢNH BÁO JSON LẦN TRƯỚC BỊ LỖI CÚ PHÁP — Hãy xuất duy nhất 1 khối JSON `{ \"items\": [...] }` hợp lệ và thay mọi dấu nháy kép trong chữ bằng 「」 để parse JSON sạch 100%!]"
            )
            raw = self._ask_title_ai(
                prompt_use,
                step_label=f"{step_prefix}_CHUNK_{chunk_idx}",
                cg_session=cg_session,
                use_chatgpt_web=use_chatgpt_web,
                acc_id=acc_id,
                timeout_sec=720,
                temperature=0.6 if parse_try == 0 else 0.4,
            )
            try:
                parsed = _extract_json_payload(raw)
                raw_items = parsed.get("items") if isinstance(parsed, dict) else parsed
                if isinstance(raw_items, list) and raw_items:
                    return [x for x in raw_items if isinstance(x, dict)]
            except Exception as exc:
                last_err = exc
                log_warn(f"[TitleGenerate] Chunk #{chunk_idx} lỗi parse JSON lần {parse_try+1}: {exc}", category="CLUSTER")
        raise ValueError(f"Chunk #{chunk_idx} không trả danh sách items JSON hợp lệ: {last_err}")

    def _generate_chunk_via_9router(
        self,
        *,
        batch_id: str,
        chunk_idx: int,
        specs: List[Tuple[str, str, str, str]],
        research_pkg: Dict[str, Any],
        avoid_titles_sample: List[str],
        existing_sig_hints: List[str],
        min_score: int = 90,
        cg_session: Optional[Any] = None,
        use_chatgpt_web: Optional[bool] = None,
        acc_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Wrapper tương thích ngược: điều hướng sang `_generate_chunk_via_ai`."""
        return self._generate_chunk_via_ai(
            batch_id=batch_id,
            chunk_idx=chunk_idx,
            specs=specs,
            research_pkg=research_pkg,
            avoid_titles_sample=avoid_titles_sample,
            existing_sig_hints=existing_sig_hints,
            min_score=min_score,
            cg_session=cg_session,
            use_chatgpt_web=use_chatgpt_web,
            acc_id=acc_id,
        )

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
        vidiq_lookup = {
            r["keyword_ja"]: r
            for r in research_pkg.get("vidiq_audit", [])
            if isinstance(r, dict) and r.get("keyword_ja")
        }
        kws = [str(k).strip() for k in (raw_item.get("keywords") or []) if str(k).strip()]
        if not kws:
            slot_kw = str((slot_card or {}).get("seed_keyword_ja") or "").strip()
            kws = ([slot_kw] if slot_kw else []) + list(research_pkg.get("queries", [])[:2] or ["感動する話", "朗読"])
            kws = list(dict.fromkeys(kws))[:4]
        any_verified_vidiq = any(vidiq_lookup.get(k, {}).get("tool_status") == "IMPORTED" for k in kws)
        any_partial = bool(research_pkg.get("suggestions")) or bool(research_pkg.get("outliers"))
        vidiq_verdict = "VERIFIED" if any_verified_vidiq else ("PARTIAL" if any_partial else "UNAVAILABLE")

        tja = str(raw_item.get("title_ja") or "").strip()
        cap_gate, cap_reason = _compute_capacity_gate(raw_item)
        score_total, t_clean, score_issues = _compute_title_score(raw_item)
        fp = _normalize_fingerprint(raw_item.get("fp"), raw_item)

        src_ids = [s.get("source_id", "") for s in research_pkg.get("source_ledger", [])[:4] if s.get("source_id")]
        rec: Dict[str, Any] = {
            "story_id": story_id,
            "title_id": f"{story_id}-A",
            "batch_alias": alias_id,
            "variant_id": "A",
            "revision": revision,
            "created_at": _now_iso_tz(),
            "batch_id": batch_id,
            "language": "ja",
            "channel": "MAIN",
            "pillar": str(raw_item.get("pillar") or "secret_gratitude"),
            "style_id": str(raw_item.get("style_id") or "S01"),
            "mechanism_id": str(raw_item.get("mechanism_id") or "M01"),
            "seed_card_id": str((slot_card or {}).get("seed_card_id") or raw_item.get("seed_card_id") or "").strip(),
            "seed_category": str((slot_card or {}).get("seed_category") or raw_item.get("seed_category") or "").strip(),
            "seed_elements_brief": str((slot_card or {}).get("seed_summary") or raw_item.get("seed_elements_brief") or "").strip(),
            "pov": str(raw_item.get("pov") or "私(nữ)"),
            "title_ja": tja,
            "title_norm": normalize_title_exact(tja),
            "title_char_len": len(tja),
            "title_vi": str(raw_item.get("title_vi") or "").strip(),
            "relation": str(raw_item.get("relation") or fp.get("relationship", "")),
            "setting": str(raw_item.get("setting") or fp.get("setting", "")),
            "trigger": str(raw_item.get("trigger") or fp.get("trigger", "")),
            "conflict": str(raw_item.get("conflict") or fp.get("conflict", "")),
            "protagonist_want_wound": str(raw_item.get("protagonist_want_wound") or ""),
            "antagonist_motive": str(raw_item.get("antagonist_motive") or ""),
            "evidence_proof": str(raw_item.get("evidence_proof") or fp.get("proof", "")),
            "proof_origin": str(raw_item.get("proof_access") or raw_item.get("evidence_proof") or ""),
            "reveal_1": str(raw_item.get("reveal_1") or ""),
            "reveal_2": str(raw_item.get("reveal_2") or ""),
            "reveal_3": str(raw_item.get("reveal_3") or ""),
            "payoff": str(raw_item.get("payoff") or fp.get("payoff", "")),
            "callback": str(raw_item.get("callback") or ""),
            "title_promise": str(raw_item.get("title_promise") or ""),
            "turns_count": int(raw_item.get("turns_count") or 10) if str(raw_item.get("turns_count") or "").isdigit() else 10,
            "mini_outline_vi": str(raw_item.get("mini_outline_vi") or "").strip(),
            "premise_vi": str(raw_item.get("mini_outline_vi") or "").strip(),
            "logic_risk_note": str(raw_item.get("logic_risk_note") or "VERIFY_REQUIRED nếu có tình tiết pháp lý/y tế"),
            "thumbnail_angle": str(raw_item.get("thumbnail_angle") or ""),
            "fingerprint": fp,
            "keywords": kws,
            "source_ids": src_ids,
            "vidiq_verdict": vidiq_verdict,
            "capacity_gate": cap_gate,
            "capacity_reason": cap_reason,
            "t_scores": t_clean,
            "quality_score": score_total,
            "score_issues": score_issues,
            "score_status": "PROVISIONAL" if vidiq_verdict != "VERIFIED" else "VERIFIED",
            "dup_status": "PENDING",
            "max_story_sim": 0.0,
            "nearest_id": "",
            "dup_reason": "",
            "dup_scope": "ARCHIVE+BATCH",
            "status": "DRAFT",
            "locked_title": "",
            "linked_ma_id": "",
            "notes": "",
        }
        return rec

    # ------------------------------------------------------------------
    # Bước 3: Kiểm tra trùng 4 Tầng (Exact + Lexical + Semantic + Story_Sim + 4/6)
    # ------------------------------------------------------------------

    def _ai_evaluate_pair_group(
        self,
        cand: Dict[str, Any],
        refs: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        if not refs:
            return []
        cand_fp = cand.get("fingerprint") or {}
        ref_blocks = []
        for idx, r in enumerate(refs):
            rfp = r.get("fingerprint") or {}
            ref_blocks.append(
                json.dumps(
                    {
                        "ref_id": r["story_id"],
                        "title_ja": r.get("title_ja", ""),
                        "premise_vi": str(r.get("premise_vi") or "")[:360],
                        "fp": {k: str(rfp.get(k) or "")[:180] for k in FINGERPRINT_WEIGHTS},
                    },
                    ensure_ascii=False,
                )
            )
        cand_block = json.dumps(
            {
                "candidate_id": cand["story_id"],
                "title_ja": cand.get("title_ja", ""),
                "premise_vi": str(cand.get("premise_vi") or "")[:360],
                "fp": {k: str(cand_fp.get(k) or "")[:180] for k in FINGERPRINT_WEIGHTS},
            },
            ensure_ascii=False,
        )
        prompt = f"""Bạn là trọng tài Duplicate Engine 4 tầng cho Drama Nhật. Chấm ĐỘC LẬP mức độ trùng giữa Ứng viên và từng Tham chiếu (KHÔNG cố hạ điểm để cho qua).
Quy tắc mỗi trục `s_vec` (chỉ chọn giá trị 0, 0.25, 0.5, 0.75, 1.0):
0 = khác chức năng/logic; 0.25 = chung trope rộng; 0.5 = cùng chức năng nhưng nguyên nhân/hệ quả khác; 0.75 = cùng cơ chế đặc thù chỉ đổi tên/số/địa điểm; 1.0 = tương đương chức năng & outcome.
`different_6_count`: số trục THỰC SỰ KHÁC CHỨC NĂNG trong 6 trục (relation, setting, trigger, secret, proof, payoff), giá trị nguyên 0..6.
`semantic_clone`: true nếu hai title cùng lời hứa và chuỗi biến cố đặc thù dù paraphrase/đổi POV.
`spine_clone`: true nếu cùng xương sống nguyên nhân + bí mật + payoff đặc thù.

ỨNG VIÊN:
{cand_block}

DANH SÁCH THAM CHIẾU ({len(refs)}):
{chr(10).join(ref_blocks)}

Trả DUY NHẤT JSON `{{"pairs": [{{"ref_id":"...", "semantic_clone":false, "semantic_reason":"...", "spine_clone":false, "different_6_count":5, "s_vec":{{"relationship":0,"setting":0,"trigger":0,"conflict":0,"hidden_secret":0,"proof":0,"causal_chain":0,"reveal_ladder":0,"payoff":0,"ending_state":0}}, "notes":"..."}}]}}`."""

        raw = nr.chat_completion(
            prompt,
            root_dir=self.root_dir,
            temperature=0.05,
            max_retries=3,
            should_stop_cb=lambda: self._should_stop,
        )
        parsed = _extract_json_payload(raw)
        pairs = parsed.get("pairs") if isinstance(parsed, dict) else parsed
        if not isinstance(pairs, list):
            return []
        return [p for p in pairs if isinstance(p, dict) and p.get("ref_id")]

    def run_four_tier_duplicate_check(
        self,
        candidates: List[Dict[str, Any]],
        *,
        extra_references: Optional[List[Dict[str, Any]]] = None,
        competitor_titles: Optional[List[str]] = None,
        dup_max: float = 40.0,
        review_threshold: float = 35.0,
        progress_base: float = 65.0,
        progress_span: float = 20.0,
    ) -> Dict[str, Any]:
        """
        Kiểm tra trùng 4 tầng (Exact -> Lexical 2/3-gram -> Semantic -> 10-Field Story Sim + 4/6 Rule)
        cho danh sách ứng viên đối chiếu với nhau + toàn bộ Kho tiêu đề (kể cả REJECTED) + đối thủ.
        """
        with self._lock:
            arch_refs = [
                dict(it)
                for it in self._archive.get("items", {}).values()
                if str(it.get("story_id") or "") not in {c.get("story_id") for c in candidates}
            ]
        comp_refs = [
            {
                "story_id": f"COMP-{i+1:03d}",
                "title_ja": str(t),
                "title_norm": normalize_title_exact(t),
                "premise_vi": "",
                "fingerprint": {},
                "is_competitor": True,
            }
            for i, t in enumerate(competitor_titles or [])
            if str(t).strip()
        ]
        all_external_refs = arch_refs + list(extra_references or []) + comp_refs
        norm_lookup: Dict[str, Dict[str, Any]] = {}
        for r in all_external_refs:
            rn = r.get("title_norm") or normalize_title_exact(r.get("title_ja", ""))
            if rn and rn not in norm_lookup:
                norm_lookup[rn] = r

        pair_rows: List[Dict[str, Any]] = []
        accepted_in_batch: List[Dict[str, Any]] = []
        cfg = nr.load_nine_router_config(self.root_dir)
        workers = max(1, min(6, int(cfg.get("workers", 4))))

        # Bước A: Tầng 1 Exact & Tầng 2 Lexical trên toàn bộ cặp, lập shortlist cặp AI
        shortlist_by_cid: Dict[str, List[Dict[str, Any]]] = {}
        exact_or_missing_by_cid: Dict[str, Tuple[str, str, float, str]] = {}
        total_pairs_lex = 0

        for idx, cand in enumerate(candidates):
            cid = cand["story_id"]
            c_norm = normalize_title_exact(cand.get("title_ja", ""))
            cand["title_norm"] = c_norm
            pool_refs = accepted_in_batch + all_external_refs

            # 1. Exact check với pool (cả batch trước + kho + đối thủ)
            exact_hit = None
            for r in accepted_in_batch:
                if c_norm and c_norm == (r.get("title_norm") or normalize_title_exact(r.get("title_ja", ""))):
                    exact_hit = r
                    break
            if not exact_hit and c_norm in norm_lookup:
                exact_hit = norm_lookup[c_norm]

            if exact_hit:
                rid = exact_hit["story_id"]
                exact_or_missing_by_cid[cid] = ("FAIL", rid, 100.0, f"EXACT_DUP trùng tiêu đề y hệt với {rid}")
                pair_rows.append(
                    {
                        "candidate_id": cid,
                        "reference_id": rid,
                        "lex_score": 100.0,
                        "semantic_reason": "EXACT_DUP_NORMALIZED",
                        "story_sim_min": 100.0,
                        "story_sim_max": 100.0,
                        "different_6_count": 0,
                        "spine_clone": True,
                        "decision": "FAIL",
                        "method": "EXACT_TIER1",
                        "reviewer": "deterministic",
                        "scope": "ARCHIVE+BATCH+COMP",
                        "notes": "Trùng chuẩn NFKC/Letters-Numbers",
                    }
                )
                accepted_in_batch.append(cand)
                continue

            # 2. Lexical score trên toàn pool + lọc ứng viên cho AI
            scored_refs: List[Tuple[float, float, Dict[str, Any]]] = []
            for r in pool_refs:
                total_pairs_lex += 1
                lex = compute_title_lexical_sim(cand.get("title_ja", ""), r.get("title_ja", ""))
                same_pillar = 1.0 if (cand.get("pillar") and cand.get("pillar") == r.get("pillar")) else 0.0
                has_fp = 1.0 if any((r.get("fingerprint") or {}).values()) else 0.0
                pri = lex + (8.0 * same_pillar) + (4.0 * has_fp)
                scored_refs.append((pri, lex, r))

            scored_refs.sort(key=lambda x: x[0], reverse=True)
            # Giữ toàn bộ cặp lexical >= 45 + top 8 tham chiếu có điểm ưu tiên cao nhất (tối đa 10 ref/nhóm để nhanh & ổn định)
            chosen_refs: List[Dict[str, Any]] = []
            seen_rids: Set[str] = set()
            for _, lex, r in scored_refs:
                rid = r["story_id"]
                if rid in seen_rids:
                    continue
                if lex >= 45.0 or len(chosen_refs) < 8:
                    seen_rids.add(rid)
                    chosen_refs.append({**r, "_lex": lex})
                if len(chosen_refs) >= 10:
                    break
            shortlist_by_cid[cid] = chosen_refs
            accepted_in_batch.append(cand)

        # Bước B: Chấm Semantic & 10-Field Story Sim song song bằng 9router trên shortlist
        ai_results_by_cid: Dict[str, List[Dict[str, Any]]] = {}
        ai_err_cids: Set[str] = set()
        cids_to_eval = [c for c in candidates if c["story_id"] in shortlist_by_cid and shortlist_by_cid[c["story_id"]]]
        if cids_to_eval:
            done_cnt = 0
            with ThreadPoolExecutor(max_workers=workers) as ex:
                fut_map = {
                    ex.submit(self._ai_evaluate_pair_group, c, shortlist_by_cid[c["story_id"]]): c
                    for c in cids_to_eval
                }
                for fut in as_completed(fut_map):
                    if self._should_stop:
                        break
                    c = fut_map[fut]
                    cid = c["story_id"]
                    try:
                        ai_results_by_cid[cid] = fut.result()
                    except Exception as exc:
                        log_warn(f"[CheckDupTitle] Lỗi chấm cặp cho {cid}: {exc}", category="CLUSTER")
                        ai_results_by_cid[cid] = []
                        ai_err_cids.add(cid)
                    done_cnt += 1
                    pct = progress_base + (progress_span * done_cnt / max(1, len(cids_to_eval)))
                    self._set_state(
                        progress=round(pct, 1),
                        message=f"Đang Check Trùng 4 tầng ({done_cnt}/{len(cids_to_eval)} tiêu đề vs kho {len(all_external_refs)} bài)...",
                    )

        # Bước C: Tổng hợp quyết định PASS / REVIEW / FAIL cho từng ứng viên
        passed_ids: List[str] = []
        review_ids: List[str] = []
        failed_ids: List[str] = []
        max_sim_all = 0.0

        for cand in candidates:
            cid = cand["story_id"]
            if cid in exact_or_missing_by_cid:
                dec, near_id, msim, reason = exact_or_missing_by_cid[cid]
                cand["dup_status"] = dec
                cand["nearest_id"] = near_id
                cand["max_story_sim"] = msim
                cand["dup_reason"] = reason
                failed_ids.append(cid)
                max_sim_all = max(max_sim_all, msim)
                continue

            refs_map = {r["story_id"]: r for r in shortlist_by_cid.get(cid, [])}
            evals = ai_results_by_cid.get(cid, [])
            eval_map = {str(e.get("ref_id")): e for e in evals if e.get("ref_id")}

            best_sim = 0.0
            best_ref = ""
            best_reason = "Độc lập sạch"
            hard_fail_reason = ""
            needs_review_reason = ""
            has_story_data = bool(any((cand.get("fingerprint") or {}).values()) or cand.get("premise_vi"))

            for rid, ref_obj in refs_map.items():
                lex = float(ref_obj.get("_lex") or compute_title_lexical_sim(cand.get("title_ja", ""), ref_obj.get("title_ja", "")))
                ev = eval_map.get(rid)
                ref_has_story = bool(any((ref_obj.get("fingerprint") or {}).values()) or ref_obj.get("premise_vi"))

                if ev:
                    smin, smax, clean_vec = _compute_story_sim_from_vector(ev.get("s_vec") or {})
                    sem_clone = bool(ev.get("semantic_clone"))
                    spine_clone = bool(ev.get("spine_clone"))
                    try:
                        diff6 = int(ev.get("different_6_count") if ev.get("different_6_count") is not None else 6)
                    except Exception:
                        diff6 = 6
                    sem_reason = str(ev.get("semantic_reason") or "").strip()
                    notes = str(ev.get("notes") or "").strip()
                else:
                    smin = lex * 0.5 if not ref_has_story else 0.0
                    smax = 100.0 if not (has_story_data and ref_has_story) else smin
                    clean_vec = {}
                    sem_clone = lex >= 80.0
                    spine_clone = False
                    diff6 = 6
                    sem_reason = "Lexical fallback (chưa chấm AI cặp)"
                    notes = ""

                # Bỏ chặn trùng bề mặt câu chữ tiêu đề giống nhau / diff6; ở bước Tiêu đề chỉ chặn
                # khi độ trùng cốt truyện >= dup_max (mặc định >= 50%) hoặc copy gần như nguyên văn (>= 96%).
                story_sim_report = smin if (has_story_data and ref_has_story) else None
                eff_sim = smin if story_sim_report is not None else (lex * 0.65)

                pair_dec = "PASS"
                if (story_sim_report is not None and story_sim_report >= dup_max) or (spine_clone and smin >= dup_max) or lex >= 96.0:
                    pair_dec = "FAIL"
                elif story_sim_report is not None and story_sim_report >= review_threshold:
                    pair_dec = "REVIEW"

                row_rec: Dict[str, Any] = {
                    "candidate_id": cid,
                    "reference_id": rid,
                    "lex_score": lex,
                    "semantic_reason": sem_reason or notes,
                    "story_sim_min": smin,
                    "story_sim_max": smax,
                    "different_6_count": diff6,
                    "spine_clone": spine_clone,
                    "decision": pair_dec,
                    "method": "4_TIER_9ROUTER" if ev else "LEXICAL_ONLY",
                    "reviewer": "9router_ai" if ev else "lexical_auto",
                    "scope": f"ARCHIVE({len(arch_refs)})+BATCH({len(candidates)})+COMP({len(comp_refs)})",
                    "notes": notes,
                }
                for fk in FINGERPRINT_WEIGHTS:
                    row_rec[f"sim_{fk}"] = clean_vec.get(fk, "")
                pair_rows.append(row_rec)

                if eff_sim >= best_sim:
                    best_sim = round(eff_sim, 2)
                    best_ref = rid
                    best_reason = sem_reason or notes or (f"Lexical {lex}%" if story_sim_report is None else f"Story sim {smin}%")

                if pair_dec == "FAIL" and not hard_fail_reason:
                    if story_sim_report is not None and story_sim_report >= dup_max:
                        hard_fail_reason = f"Trùng lặp {story_sim_report}% >= {dup_max}% với {rid}"
                    elif spine_clone:
                        hard_fail_reason = f"Spine clone ({smin}%) với {rid}"
                    else:
                        hard_fail_reason = f"Trùng nguyên văn tiêu đề ({lex}%) với {rid}"
                elif pair_dec == "REVIEW" and not needs_review_reason:
                    needs_review_reason = f"Gần ngưỡng với {rid} (sim={best_sim}%, lex={lex}%)"

            if hard_fail_reason:
                cand["dup_status"] = "FAIL"
                cand["dup_reason"] = hard_fail_reason
                failed_ids.append(cid)
            elif needs_review_reason:
                cand["dup_status"] = "REVIEW"
                cand["dup_reason"] = needs_review_reason
                review_ids.append(cid)
            elif cid in ai_err_cids and refs_map:
                cand["dup_status"] = "REVIEW"
                cand["dup_reason"] = "Chưa kiểm tra AI Semantic (lỗi kết nối/quota 9router)"
                review_ids.append(cid)
            elif not refs_map and not has_story_data:
                cand["dup_status"] = "UNKNOWN"
                cand["dup_reason"] = "Thiếu outline nên không thể xác nhận cốt truyện"
                review_ids.append(cid)
            else:
                cand["dup_status"] = "PASS"
                cand["dup_reason"] = best_reason if best_ref else "Độc lập sạch"
                passed_ids.append(cid)

            cand["nearest_id"] = best_ref
            cand["max_story_sim"] = round(best_sim, 2)
            max_sim_all = max(max_sim_all, cand["max_story_sim"])

        return {
            "passed_ids": passed_ids,
            "review_ids": review_ids,
            "failed_ids": failed_ids,
            "max_story_sim": round(max_sim_all, 2),
            "pair_rows": pair_rows,
            "total_lexical_pairs": total_pairs_lex,
            "ai_reviewed_candidates": len(cids_to_eval),
            "archive_size": len(arch_refs),
            "competitor_count": len(comp_refs),
        }

    # ------------------------------------------------------------------
    # Bước 4: Auto-Repair các mã lỗi / dưới ngưỡng điểm (tối đa REPAIR_MAX = 2 vòng)
    # ------------------------------------------------------------------

    def _repair_one_item_via_ai(
        self,
        item: Dict[str, Any],
        ticket: Dict[str, Any],
        avoid_titles: List[str],
        *,
        min_score: int = 90,
        cg_session: Optional[Any] = None,
        use_chatgpt_web: Optional[bool] = None,
        acc_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        seed_hint_line = (
            f"\n- Thẻ Hạt Giống GF(41) của mã này ({item.get('seed_card_id')}): {item.get('seed_elements_brief')}"
            if item.get("seed_elements_brief")
            else ""
        )
        prompt = f"""Bạn là chuyên gia REPAIR NHẬT_DRAMA. Hãy THIẾT KẾ LẠI chức năng câu chuyện & viết lại `title_ja` mới cho mã {item['story_id']} để sửa dứt điểm lỗi sau và BẮT BUỘC ĐẠT >= {min_score}/100 (GIỮ nguyên `pillar`: {item['pillar']}, `mechanism_id`: {item['mechanism_id']}):
- Điểm hiện tại: {item.get('quality_score', 0)}/100 (Yêu cầu tối thiểu: >= {min_score}/100)
- Cảnh báo QA tiêu đề cũ: {', '.join(item.get('score_issues') or []) or 'Không'}
- Lỗi cần sửa ({ticket['gate']}): {ticket['reason']}
- Yêu cầu đổi: {ticket['change_required']}
- Tiêu đề cũ bị trùng/chưa đạt: {item.get('title_ja')}
- Tiền đề cũ: {item.get('mini_outline_vi')}{seed_hint_line}

BẮT BUỘC:
1. Nếu bị lỗi DUP: thay đổi thực chất >= 4/6 trục (relation, setting, trigger, secret, proof, payoff), KHÔNG đổi mỗi tên/số tiền/địa điểm.
2. `title_ja` dài 55–100 ký tự tiếng Nhật tự nhiên, có câu hỏi mở + chi tiết cụ thể/vật chứng, TUYỆT ĐỐI KHÔNG cliché (`CEO/億万長者/大富豪/凍りついた/言葉を失った/実話`), không hashtag.
3. Đủ 3 Reveal tăng dần (`reveal_1` -> `reveal_2` -> `reveal_3`), `proof_access` hợp lý, `payoff` + `callback` mạnh, đủ 10 trường `fp` để đạt >= {min_score}/100.
Không trùng các bài đã có:
{chr(10).join('- ' + t for t in avoid_titles[:20])}

Trả DUY NHẤT JSON cùng cấu trúc 1 item (`story_id`, `title_ja`, `title_vi`, `pillar`, `style_id`, `mechanism_id`, `pov`, `keywords`, `relation`, `setting`, `trigger`, `conflict`, `evidence_proof`, `proof_access`, `protagonist_want_wound`, `antagonist_motive`, `reveal_1`, `reveal_2`, `reveal_3`, `payoff`, `callback`, `title_promise`, `turns_count`, `mini_outline_vi`, `logic_risk_note`, `thumbnail_angle`, `fp`, `t_scores`; tuyệt đối không dùng dấu nháy kép ASCII `"` chưa escape trong chuỗi).""".replace('`" chưa escape', '`"` chưa escape')
        raw = self._ask_title_ai(
            prompt,
            step_label=f"REPAIR_{item['story_id']}",
            cg_session=cg_session,
            use_chatgpt_web=use_chatgpt_web,
            acc_id=acc_id,
            timeout_sec=480,
            temperature=0.72,
        )
        parsed = _extract_json_payload(raw)
        if isinstance(parsed, dict) and "items" in parsed and isinstance(parsed["items"], list) and parsed["items"]:
            return parsed["items"][0]
        if isinstance(parsed, dict) and parsed.get("title_ja"):
            return parsed
        return None

    def _repair_batch_via_ai(
        self,
        items: List[Dict[str, Any]],
        tickets_map: Dict[str, Dict[str, Any]],
        avoid_titles: List[str],
        *,
        min_score: int = 90,
        cg_session: Optional[Any] = None,
        use_chatgpt_web: Optional[bool] = None,
        acc_id: Optional[str] = None,
    ) -> Dict[str, Dict[str, Any]]:
        """Sửa gộp tối đa 4 mã lỗi/dưới 90đ trong 1 lượt ChatGPT Project-only để tiết kiệm quota 1 nick."""
        if len(items) == 1:
            it = items[0]
            res = self._repair_one_item_via_ai(
                it,
                tickets_map[it["story_id"]],
                avoid_titles,
                min_score=min_score,
                cg_session=cg_session,
                use_chatgpt_web=use_chatgpt_web,
                acc_id=acc_id,
            )
            return {it["story_id"]: res} if isinstance(res, dict) else {}

        case_blocks = []
        for idx, it in enumerate(items, start=1):
            tk = tickets_map[it["story_id"]]
            sc_note = f"\n   - Thẻ GF(41): {it.get('seed_card_id')} | {it.get('seed_elements_brief', '')}" if it.get("seed_card_id") else ""
            case_blocks.append(
                f"{idx}. story_id={it['story_id']} | GIỮ pillar={it['pillar']}, mechanism_id={it['mechanism_id']}\n"
                f"   - Điểm cũ: {it.get('quality_score', 0)}/100 (Cần >= {min_score}) | QA: {', '.join(it.get('score_issues') or []) or 'Không'}\n"
                f"   - Lỗi ({tk['gate']}): {tk['reason']}\n"
                f"   - Tiêu đề cũ: {it.get('title_ja')}\n"
                f"   - Tiền đề cũ: {it.get('mini_outline_vi')}{sc_note}"
            )

        prompt = f"""Bạn là chuyên gia REPAIR NHẬT_DRAMA. Hãy thiết kế lại chức năng & viết lại `title_ja` MỚI ĐẠT >= {min_score}/100 cho ĐÚNG {len(items)} mã lỗi dưới đây:

{chr(10).join(case_blocks)}

YÊU CẦU CHO TỪNG MÃ:
1. Sửa triệt để lỗi đã nêu: nếu DUP phải đổi >= 4/6 trục (relation, setting, trigger, secret, proof, payoff); nếu dưới {min_score} điểm phải làm sắc bén vật chứng, câu hỏi mở, 3 lớp Reveal (`reveal_1` -> `reveal_2` -> `reveal_3`), `proof_access`, `payoff`, `callback` để xứng đáng >= {min_score}/100.
2. `title_ja` dài 55–100 ký tự tiếng Nhật tự nhiên, KHÔNG cliché (`CEO/億万長者/大富豪/凍りついた/言葉を失った/実話`), KHÔNG hashtag.
3. Không trùng các bài đã có:
{chr(10).join('- ' + t for t in avoid_titles[:25])}

Trả DUY NHẤT JSON dạng `{{"items": [ ... ]}}` với đủ {len(items)} phần tử, mỗi phần tử BẮT BUỘC giữ đúng `story_id` ở trên cùng đủ các trường (`story_id`, `title_ja`, `title_vi`, `pillar`, `style_id`, `mechanism_id`, `pov`, `keywords`, `relation`, `setting`, `trigger`, `conflict`, `evidence_proof`, `proof_access`, `protagonist_want_wound`, `antagonist_motive`, `reveal_1`, `reveal_2`, `reveal_3`, `payoff`, `callback`, `title_promise`, `turns_count`, `mini_outline_vi`, `logic_risk_note`, `thumbnail_angle`, `fp`, `t_scores`; tuyệt đối không dùng `"` chưa escape trong chuỗi).""".replace('`" chưa escape', '`"` chưa escape')

        raw = self._ask_title_ai(
            prompt,
            step_label=f"REPAIR_BATCH_{len(items)}",
            cg_session=cg_session,
            use_chatgpt_web=use_chatgpt_web,
            acc_id=acc_id,
            timeout_sec=600,
            temperature=0.72,
        )
        parsed = _extract_json_payload(raw)
        raw_list = parsed.get("items") if isinstance(parsed, dict) else parsed
        out_map: Dict[str, Dict[str, Any]] = {}
        if isinstance(raw_list, list):
            expected_ids = {it["story_id"] for it in items}
            unmatched: List[Dict[str, Any]] = []
            for obj in raw_list:
                if not isinstance(obj, dict) or not obj.get("title_ja"):
                    continue
                sid = str(obj.get("story_id") or "").strip()
                if sid in expected_ids and sid not in out_map:
                    out_map[sid] = obj
                else:
                    unmatched.append(obj)
            if len(out_map) < len(items) and unmatched:
                missing_its = [it for it in items if it["story_id"] not in out_map]
                for it, obj in zip(missing_its, unmatched):
                    out_map[it["story_id"]] = obj
        return out_map

    def _repair_one_item_via_9router(
        self,
        item: Dict[str, Any],
        ticket: Dict[str, Any],
        avoid_titles: List[str],
        *,
        min_score: int = 90,
        cg_session: Optional[Any] = None,
        use_chatgpt_web: Optional[bool] = None,
        acc_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Wrapper tương thích ngược: điều hướng sang `_repair_one_item_via_ai`."""
        return self._repair_one_item_via_ai(
            item,
            ticket,
            avoid_titles,
            min_score=min_score,
            cg_session=cg_session,
            use_chatgpt_web=use_chatgpt_web,
            acc_id=acc_id,
        )

    # ------------------------------------------------------------------
    # Bước 5: Quyết định Status, Tính Batch Diversity & Xuất 12 File Master Prompt
    # ------------------------------------------------------------------

    def _finalize_item_status(self, item: Dict[str, Any], score_min: int) -> None:
        dup = str(item.get("dup_status") or "UNKNOWN")
        cap = str(item.get("capacity_gate") or "FAIL")
        sc_val = int(item.get("quality_score") or 0)
        qa_fatal = any("Vi phạm fiction" in x or "Thiếu tiêu đề" in x or "hashtag" in x for x in (item.get("score_issues") or []))

        if dup == "FAIL" or cap == "FAIL" or qa_fatal or sc_val < score_min:
            item["status"] = "REJECTED"
        elif dup == "REVIEW" or cap == "RISK":
            item["status"] = "REVIEW"
        elif item.get("vidiq_verdict") == "VERIFIED":
            item["status"] = "ACCEPTED"
        else:
            item["status"] = "PROVISIONAL"

    def _compute_batch_diversity(self, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        valid = [it for it in items if it.get("status") != "REJECTED"]
        total = max(1, len(valid))
        rows: List[Dict[str, Any]] = []
        dims = [
            ("pillar", "pillar", 0.35),
            ("style_id", "style_id", 0.15),
            ("mechanism_id", "mechanism_id", 0.20),
            ("relation", "relation", 0.20),
            ("setting", "setting", 0.15),
        ]
        for dim_name, field, target_pct in dims:
            cnt = Counter(str(it.get(field) or "unknown").strip()[:40] for it in valid)
            for val, c in cnt.most_common():
                share = round(c / total, 3)
                over = round(max(0.0, share - target_pct), 3)
                rows.append(
                    {
                        "dimension": dim_name,
                        "value": val,
                        "count": c,
                        "share": f"{share*100:.1f}%",
                        "target": f"<={target_pct*100:.0f}%",
                        "overage": f"+{over*100:.1f}%" if over > 0 else "0%",
                        "action": "Giảm tỷ trọng lô sau" if over > 0 else "OK",
                    }
                )
        return rows

    def _build_handoff_context_for_step3(self, item: Dict[str, Any]) -> str:
        """Tạo dữ liệu Handoff 22 trường làm đầu vào trực tiếp cho STEP 3 Dàn ý khi đẩy sang Tab 1."""
        return (
            f"[HANDOFF TỪ TITLE RESEARCH ENGINE v1.0 | Global ID: {item.get('story_id')}]\n"
            f"1. TIÊU_ĐỀ_NHẬT_GỐC (LOCKED_TITLE): {item.get('title_ja')}\n"
            f"2. DỊCH_Ý_VI: {item.get('title_vi')}\n"
            f"3. QUAN_HỆ & PILLAR: {item.get('relation')} ({item.get('pillar')} | {item.get('mechanism_id')} | {item.get('style_id')})\n"
            f"4. BỐI_CẢNH & XUNG_ĐỘT: {item.get('setting')} | Trigger: {item.get('trigger')} | Conflict: {item.get('conflict')}\n"
            f"5. NHÂN_VẬT: Protagonist ({item.get('protagonist_want_wound')}) vs Antagonist ({item.get('antagonist_motive')})\n"
            f"6. VẬT_CHỨNG & QUYỀN_TIẾP_CẬN: {item.get('evidence_proof')} | Access: {item.get('proof_origin')}\n"
            f"7. CHUỖI_NGUYÊN_NHÂN (PREMISE): {item.get('mini_outline_vi')}\n"
            f"8. REVEAL_1 (Fact): {item.get('reveal_1')}\n"
            f"9. REVEAL_2 (Deeper Fact): {item.get('reveal_2')}\n"
            f"10. REVEAL_3 (Meaning/Reversal): {item.get('reveal_3')}\n"
            f"11. PAYOFF & CALLBACK: {item.get('payoff')} | Callback: {item.get('callback')}\n"
            f"12. CÂU_HỎI_LỜI_HỨA_TITLE: {item.get('title_promise')}\n"
            f"13. LƯU_Ý_LOGIC: {item.get('logic_risk_note')}\n"
        )

    def _export_batch_artifacts(
        self,
        *,
        batch_id: str,
        requested_n: int,
        items: List[Dict[str, Any]],
        research_pkg: Dict[str, Any],
        dup_summary: Dict[str, Any],
        repair_tickets: List[Dict[str, Any]],
        div_rows: List[Dict[str, Any]],
        mode: str,
        select_all_qualified: bool = True,
    ) -> Path:
        bdir = self.batches_dir / batch_id
        bdir.mkdir(parents=True, exist_ok=True)
        handoff_dir = bdir / "12_STEP2_HANDOFF"
        handoff_dir.mkdir(parents=True, exist_ok=True)

        # 01_RESEARCH_REPORT.txt
        rot_sum = research_pkg.get("rotation_summary") or {}
        rot_line = (
            f"Keyword Rotation: {rot_sum.get('selected_count', len(research_pkg.get('queries', [])))}/"
            f"{rot_sum.get('pool_size', len(research_pkg.get('queries', [])))} từ khóa "
            f"(ngách: {', '.join(rot_sum.get('categories_covered', [])) or 'all'})"
        )
        res_lines = [
            f"NHẬT_DRAMA — BÁO CÁO NGHIÊN CỨU THỊ TRƯỜNG ({batch_id})",
            f"Observed at: {research_pkg.get('observed_at')}",
            f"VIDIQ_STATUS: {research_pkg.get('vidiq_status')} | Autocomplete: {research_pkg.get('autocomplete_status')} | YouTube SERP: {research_pkg.get('youtube_serp_status')}",
            rot_line,
            "",
            "1. KEYWORD SEEDS ĐÃ QUÉT & GỢI Ý AUTOCOMPLETE JP:",
            ", ".join(research_pkg.get("queries", []) + research_pkg.get("suggestions", [])[:25]) or "(Không có gợi ý)",
            "",
            f"2. COMPETITOR SHORTLIST ({len(research_pkg.get('competitor_shortlist', []))} kênh):",
        ]
        for ch in research_pkg.get("competitor_shortlist", []):
            res_lines.append(
                f"- {ch.get('name', '')} ({ch.get('channel_id', '')}) | samples={ch.get('sample_size', 0)} | baseline_median={ch.get('median_baseline', 'NOT_PROVIDED')} | {ch.get('url', '')}"
            )
        res_lines.append("")
        res_lines.append(f"3. TOP OUTLIERS / QUAN SÁT ({len(research_pkg.get('outliers', []))} video):")
        for v in research_pkg.get("outliers", [])[:20]:
            res_lines.append(
                f"- {v.get('title', '')} | views={v.get('views', 'NOT_PROVIDED')} | avg_vph={v.get('avg_views_per_hour', 'NOT_PROVIDED')} | outlier={v.get('outlier_ratio', 'NOT_PROVIDED')} ({v.get('outlier_tier', 'N/A')}) | ch={v.get('channel_name', '')}"
            )
        res_lines.append("")
        res_lines.append("4. TITLE DNA & GAP ANALYSIS:")
        res_lines.append(research_pkg.get("dna_summary", ""))
        for g in research_pkg.get("gap_map", []):
            res_lines.append(f"- [{g.get('opportunity')}] {g.get('pillar')}: {g.get('reason')}")
        res_lines.append("")
        res_lines.append("5. MECHANISM LIBRARY:")
        for m in research_pkg.get("mechanisms", []):
            res_lines.append(f"- {m.get('id')}: {m.get('name')} | {m.get('reveal_ladder', '')} | Payoff: {m.get('payoff', '')}")
        (bdir / "01_RESEARCH_REPORT.txt").write_text("\n".join(res_lines), encoding="utf-8")

        # 02_TITLES.txt (đúng schema block phần 22)
        title_blocks: List[str] = []
        for idx, it in enumerate(items):
            alias = it.get("batch_alias") or f"P{idx+1:02d}"
            seed_tag = f" | Seed={it.get('seed_card_id')} ({it.get('seed_category', '')})" if it.get("seed_card_id") else ""
            title_blocks.append(
                "\n".join(
                    [
                        f"{alias} — {it.get('title_ja', '')}",
                        f"VI: {it.get('title_vi', '')}",
                        f"Keyword: {', '.join(it.get('keywords', []))} (vidIQ {it.get('vidiq_verdict', 'UNAVAILABLE')}){seed_tag}",
                        f"Evidence: {it.get('proof_origin', it.get('evidence_proof', ''))}",
                        f"Reveal: R1: {it.get('reveal_1', '')} | R2: {it.get('reveal_2', '')} | R3: {it.get('reveal_3', '')} -> {it.get('payoff', '')}",
                        f"Outline: {it.get('mini_outline_vi', '')}",
                        f"Capacity: {it.get('capacity_gate', 'RISK')} | {it.get('capacity_reason', '')}",
                        f"Score: {it.get('quality_score', 0)}/100 | {it.get('score_status', 'PROVISIONAL')}",
                        f"Duplicate: {it.get('dup_status', 'UNKNOWN')} | Max story sim={it.get('max_story_sim', 'NA')} | nearest={it.get('nearest_id', '')} | scope={it.get('dup_scope', '')}",
                        f"Status: {it.get('status', 'DRAFT')} | Global ID={it.get('story_id', '')}",
                    ]
                )
            )
        (bdir / "02_TITLES.txt").write_text("\n\n".join(title_blocks), encoding="utf-8")

        # 03_TITLE_ARCHIVE.csv (toàn bộ kho snapshot theo batch + kho)
        arch_cols = [
            "story_id", "title_id", "variant_id", "revision", "created_at", "batch_id",
            "language", "channel", "pillar", "style_id", "mechanism_id", "seed_card_id", "seed_category",
            "title_ja", "title_vi",
            "premise_vi", "title_promise", "proof_origin", "keywords", "vidiq_verdict",
            "capacity_gate", "quality_score", "score_status", "dup_status", "max_story_sim",
            "nearest_id", "dup_scope", "status", "locked_title", "linked_ma_id", "notes",
        ] + [f"fp_{k}" for k in FINGERPRINT_WEIGHTS]
        with self._lock:
            arch_rows = []
            for it in self._archive.get("items", {}).values():
                row = dict(it)
                row["keywords"] = "; ".join(it.get("keywords") or [])
                fp = it.get("fingerprint") or {}
                for k in FINGERPRINT_WEIGHTS:
                    row[f"fp_{k}"] = fp.get(k, "")
                arch_rows.append(row)
        _write_csv_bom(bdir / "03_TITLE_ARCHIVE.csv", arch_cols, arch_rows)

        # 04_SCORECARD.csv
        sc_cols = ["story_id", "variant_id", *TITLE_SCORE_WEIGHTS.keys(), "score_min", "score_max", "confidence", "issues", "capacity", "dup_gate", "status"]
        sc_rows = []
        for it in items:
            ts = it.get("t_scores") or {}
            sc_rows.append(
                {
                    "story_id": it["story_id"],
                    "variant_id": it.get("variant_id", "A"),
                    **{k: ts.get(k, 0) for k in TITLE_SCORE_WEIGHTS},
                    "score_min": it.get("quality_score", 0),
                    "score_max": it.get("quality_score", 0),
                    "confidence": "MED" if it.get("vidiq_verdict") == "PARTIAL" else ("HIGH" if it.get("vidiq_verdict") == "VERIFIED" else "LOW"),
                    "issues": " | ".join(it.get("score_issues") or []),
                    "capacity": it.get("capacity_gate", ""),
                    "dup_gate": it.get("dup_status", ""),
                    "status": it.get("status", ""),
                }
            )
        _write_csv_bom(bdir / "04_SCORECARD.csv", sc_cols, sc_rows)

        # 05_DUPLICATE_REPORT.csv
        dup_cols = [
            "candidate_id", "reference_id", "lex_score", "semantic_reason",
            *[f"sim_{k}" for k in FINGERPRINT_WEIGHTS],
            "story_sim_min", "story_sim_max", "different_6_count", "spine_clone",
            "decision", "method", "reviewer", "scope", "notes",
        ]
        _write_csv_bom(bdir / "05_DUPLICATE_REPORT.csv", dup_cols, dup_summary.get("pair_rows", []))

        # 06_DIVERSITY_REPORT.csv
        _write_csv_bom(bdir / "06_DIVERSITY_REPORT.csv", ["dimension", "value", "count", "share", "target", "overage", "action"], div_rows)

        # 07_REPAIR_TICKETS.csv
        rep_cols = ["story_id", "revision", "gate", "criterion", "observed_text", "reason", "change_required", "keep_unchanged", "expected_effect", "recheck_fields"]
        _write_csv_bom(bdir / "07_REPAIR_TICKETS.csv", rep_cols, repair_tickets)

        # 08_VIDIQ_KEYWORD_AUDIT.csv
        kw_cols = ["keyword_ja", "intent", "pillar", "vidiq_volume", "vidiq_competition", "vidiq_overall_score", "vidiq_growth", "vidiq_jp_volume", "locale", "checked_at", "vidiq_source", "tool_status", "intent_relevance", "serp_relevance", "decision", "notes"]
        _write_csv_bom(bdir / "08_VIDIQ_KEYWORD_AUDIT.csv", kw_cols, research_pkg.get("vidiq_audit", []))

        # 09_TITLE_KEYWORD_EVIDENCE.csv
        ev_rows: List[Dict[str, Any]] = []
        vmap = {r["keyword_ja"]: r for r in research_pkg.get("vidiq_audit", []) if r.get("keyword_ja")}
        for it in items:
            for kw in it.get("keywords", []):
                info = vmap.get(kw, {})
                ev_rows.append(
                    {
                        "premise_id": it["story_id"],
                        "title_draft": it.get("title_ja", ""),
                        "keyword_ja": kw,
                        "vidiq_verdict": it.get("vidiq_verdict", "UNAVAILABLE"),
                        "vidiq_volume": info.get("vidiq_volume", "NOT_PROVIDED"),
                        "vidiq_competition": info.get("vidiq_competition", "NOT_PROVIDED"),
                        "vidiq_score": info.get("vidiq_overall_score", "NOT_PROVIDED"),
                        "vidiq_growth": info.get("vidiq_growth", "NOT_PROVIDED"),
                        "vidiq_jp_volume": info.get("vidiq_jp_volume", "NOT_PROVIDED"),
                        "serp_validation": info.get("serp_relevance", "NOT_PROVIDED"),
                        "source": info.get("vidiq_source", "NOT_CONNECTED_IN_LOCAL_APP"),
                        "checked_at": research_pkg.get("observed_at", ""),
                        "notes": info.get("notes", ""),
                    }
                )
        _write_csv_bom(
            bdir / "09_TITLE_KEYWORD_EVIDENCE.csv",
            ["premise_id", "title_draft", "keyword_ja", "vidiq_verdict", "vidiq_volume", "vidiq_competition", "vidiq_score", "vidiq_growth", "vidiq_jp_volume", "serp_validation", "source", "checked_at", "notes"],
            ev_rows,
        )

        # 10_SOURCE_LEDGER.csv
        sl_cols = ["source_id", "provider", "url_or_id", "query", "market", "locale", "metric_name", "value", "unit", "published_at", "observed_at", "time_window", "access_status", "limitations"]
        _write_csv_bom(bdir / "10_SOURCE_LEDGER.csv", sl_cols, research_pkg.get("source_ledger", []))

        # 12_STEP2_HANDOFF/STEP2_INPUT_{N}_PACK.csv (nếu select_all_qualified=True -> chọn HẾT toàn bộ bài Đạt)
        handoff_rows: List[Dict[str, Any]] = []
        clean_items_all = [it for it in items if it.get("status") in ("ACCEPTED", "PROVISIONAL")]
        clean_items_all.sort(
            key=lambda it: (
                -int(it.get("quality_score") or 0),
                float(it.get("max_story_sim") or 0.0),
                str(it.get("story_id") or ""),
            )
        )
        if select_all_qualified:
            clean_items = clean_items_all
        else:
            clean_items = clean_items_all[:requested_n] if len(clean_items_all) > requested_n else clean_items_all
        for idx, it in enumerate(clean_items):
            prio = "A" if it.get("quality_score", 0) >= 93 else ("B" if it.get("quality_score", 0) >= 90 else "C")
            handoff_rows.append(
                {
                    "MÃ_ID": it.get("batch_alias") or f"P{idx+1:02d}",
                    "ƯU_TIÊN": f"{prio} (Engine score {it.get('quality_score', 0)}/100)",
                    "LONGFORM_CAPACITY_STEP1": it.get("capacity_gate", "PASS"),
                    "TIÊU_ĐỀ_NHẬT_NHÁP_CHƯA_KHÓA": it.get("title_ja", ""),
                    "DỊCH_Ý_TIÊU_ĐỀ_VI": it.get("title_vi", ""),
                    "QUAN_HỆ_NHÂN_VẬT": it.get("relation", ""),
                    "NHÓM_CHỦ_ĐỀ": it.get("pillar", ""),
                    "BỐI_CẢNH_SỰ_KIỆN": f"{it.get('setting', '')} | {it.get('trigger', '')}",
                    "XUNG_ĐỘT_MỞ_ĐẦU": it.get("conflict", ""),
                    "PREMISE_GỐC_STEP1": it.get("mini_outline_vi", ""),
                    "CÂU_HỎI_CẦN_TRẢ_LỜI": it.get("title_promise", ""),
                    "VẬT_CHỨNG_GIEO_TRƯỚC": it.get("proof_origin", it.get("evidence_proof", "")),
                    "REVEAL_LỚP_MỘT_ĐỀ_XUẤT": it.get("reveal_1", ""),
                    "REVEAL_LỚP_HAI_ĐỀ_XUẤT": it.get("reveal_2", ""),
                    "REVEAL_LỚP_BA_ĐỀ_XUẤT": it.get("reveal_3", ""),
                    "PAYOFF_CẢM_XÚC_DỰ_KIẾN": f"{it.get('payoff', '')} | Callback: {it.get('callback', '')}",
                    "CƠ_CHẾ_STORY_STEP1": f"{it.get('mechanism_id', 'M01')} ({it.get('style_id', 'S01')})",
                    "TỪ_KHÓA_NHẬT_GỢI_Ý_CHƯA_XÁC_MINH_VOLUME": f"{', '.join(it.get('keywords', []))} [{it.get('vidiq_verdict', 'UNAVAILABLE')}]",
                    "LÝ_DO_CÓ_THỂ_VIẾT_DÀI_HOẶC_RỦI_RO": it.get("capacity_reason", ""),
                    "LƯU_Ý_LOGIC_PHÁP_LÝ_Y_TẾ": it.get("logic_risk_note", ""),
                    "GÓC_THUMBNAIL_ĐỀ_XUẤT": it.get("thumbnail_angle", ""),
                    "RESEARCH_SOURCE": f"vidIQ={research_pkg.get('vidiq_status')}; AC={research_pkg.get('autocomplete_status')}; YT={research_pkg.get('youtube_serp_status')}; checked_at={research_pkg.get('observed_at')}",
                }
            )
        pack_name = "STEP2_INPUT_30_PACK.csv" if len(handoff_rows) == 30 else f"STEP2_INPUT_{len(handoff_rows)}_PACK.csv"
        _write_csv_bom(handoff_dir / pack_name, HANDOFF_22_FIELDS, handoff_rows)

        # 11_BATCH_MANIFEST.json
        st_cnt = Counter(str(it.get("status") or "DRAFT") for it in items)
        manifest = {
            "batch_id": batch_id,
            "mode": mode,
            "created_at": _now_iso_tz(),
            "requested": requested_n,
            "generated": len(items),
            "qualified_count": len(clean_items_all),
            "selected_top_count": len(clean_items),
            "unique_stories": len({it["story_id"] for it in items}),
            "accepted": st_cnt.get("ACCEPTED", 0),
            "provisional": st_cnt.get("PROVISIONAL", 0),
            "review": st_cnt.get("REVIEW", 0),
            "rejected": st_cnt.get("REJECTED", 0),
            "remaining": max(0, requested_n - len(clean_items_all)),
            "vidiq_status": research_pkg.get("vidiq_status", "UNAVAILABLE"),
            "archive_total": len(self._archive.get("items", {})),
            "pair_coverage": {
                "total_lexical_pairs": dup_summary.get("total_lexical_pairs", 0),
                "ai_reviewed_candidates": dup_summary.get("ai_reviewed_candidates", 0),
                "archive_size": dup_summary.get("archive_size", 0),
                "competitor_count": dup_summary.get("competitor_count", 0),
                "max_story_sim": dup_summary.get("max_story_sim", 0.0),
            },
            "step2_handoff_status": "READY" if (handoff_rows and research_pkg.get("vidiq_status") == "VERIFIED") else ("NEEDS_RESEARCH" if handoff_rows else "NONE"),
            "export_dir": str(bdir),
            "id_mapping": {it.get("batch_alias", ""): it["story_id"] for it in items},
        }
        _atomic_write_json(bdir / "11_BATCH_MANIFEST.json", manifest)
        return bdir

    # ------------------------------------------------------------------
    # Bước 6: Thực thi Đầy Đủ (Tạo tới 100 & Lọc Bù Đến Khi Đủ 50 Đạt >=90đ, <50% Trùng)
    # ------------------------------------------------------------------

    @staticmethod
    def _build_slot_specs(count_n: int, research_pkg: Dict[str, Any]) -> List[Tuple[str, str, str, str]]:
        pillar_alloc = allocate_pillar_counts(max(1, count_n))
        mechs = research_pkg.get("mechanisms") or DEFAULT_MECHANISMS
        mech_ids = [str(m.get("id") or f"M{i+1:02d}") for i, m in enumerate(mechs)]
        style_ids = [s[0] for s in STYLE_CATALOG]
        flat_pillars: List[Tuple[str, str]] = []
        for pk, pl, c in pillar_alloc:
            flat_pillars.extend([(pk, pl)] * c)
        specs: List[Tuple[str, str, str, str]] = []
        for idx in range(count_n):
            pk, pl = flat_pillars[idx % len(flat_pillars)]
            sid = style_ids[idx % len(style_ids)]
            mid = mech_ids[(idx + idx // len(style_ids)) % len(mech_ids)]
            specs.append((pk, pl, sid, mid))
        return specs

    def _run_repair_rounds(
        self,
        pool_records: List[Dict[str, Any]],
        *,
        all_records_ref: List[Dict[str, Any]],
        batch_id: str,
        research_pkg: Dict[str, Any],
        comp_titles: List[str],
        dup_limit: float,
        review_threshold: float,
        min_score: int,
        max_repairs: int,
        use_cg: bool,
        target_acc: str,
        active_sess: Optional[Any],
        avoid_samples: List[str],
        repair_tickets: List[Dict[str, Any]],
        dup_res: Dict[str, Any],
    ) -> None:
        gen_engine_lbl = "ChatGPT Project-only" if use_cg else "9router"
        for r_round in range(1, max_repairs + 1):
            if self._should_stop:
                break
            bad_items = [
                it for it in pool_records
                if it.get("dup_status") == "FAIL"
                or it.get("capacity_gate") == "FAIL"
                or int(it.get("quality_score") or 0) < min_score
            ]
            if not bad_items:
                break
            self._set_state(
                step=f"REPAIR — Tự sửa & nâng >= {min_score}đ vòng {r_round}/{max_repairs} ({len(bad_items)} mã)",
                progress=min(94, 84 + (r_round - 1) * 4),
                message=f"Đang sửa {len(bad_items)} mã lỗi/dưới {min_score} điểm qua {gen_engine_lbl} (Vòng {r_round}/{max_repairs})...",
            )
            repaired_subset: List[Dict[str, Any]] = []
            rep_batch = bad_items[:20]
            tickets_map: Dict[str, Dict[str, Any]] = {}
            avoid_base = avoid_samples + [x["title_ja"] for x in all_records_ref]
            for it in rep_batch:
                gate_hit = "DUP" if it.get("dup_status") == "FAIL" else ("CAPACITY" if it.get("capacity_gate") == "FAIL" else "QUALITY")
                sc_now = int(it.get("quality_score") or 0)
                issue_note = ", ".join(it.get("score_issues") or [])
                reason_txt = (
                    it.get("dup_reason")
                    if gate_hit == "DUP"
                    else (
                        it.get("capacity_reason")
                        if gate_hit == "CAPACITY"
                        else f"Điểm {sc_now} < {min_score}" + (f" ({issue_note})" if issue_note else "")
                    )
                )
                ticket = {
                    "story_id": it["story_id"],
                    "revision": it.get("revision", 1),
                    "gate": gate_hit,
                    "criterion": it.get("nearest_id") or it.get("capacity_gate") or f"SCORE>={min_score}",
                    "observed_text": it.get("title_ja", ""),
                    "reason": reason_txt,
                    "change_required": f"Đổi >=4/6 trục nếu trùng hoặc nâng cấp vật chứng/3 reveal đạt >= {min_score}đ",
                    "keep_unchanged": f"pillar={it['pillar']}, mechanism_id={it['mechanism_id']}",
                    "expected_effect": f"Đạt trùng < {dup_limit:g}%, Capacity PASS, Điểm >= {min_score}",
                    "recheck_fields": "exact, lexical, story_sim, capacity, score",
                }
                repair_tickets.append(ticket)
                tickets_map[it["story_id"]] = ticket

            if use_cg:
                for b_start in range(0, len(rep_batch), 4):
                    if self._should_stop:
                        break
                    sub_items = rep_batch[b_start : b_start + 4]
                    try:
                        rep_map = self._repair_batch_via_ai(
                            sub_items,
                            tickets_map,
                            avoid_base,
                            min_score=min_score,
                            cg_session=active_sess,
                            use_chatgpt_web=True,
                            acc_id=target_acc,
                        )
                    except Exception as exc:
                        log_warn(f"[Repair] Lỗi sửa cụm {sub_items[0]['story_id']}: {exc}", category="CLUSTER")
                        rep_map = {}
                    for it in sub_items:
                        if self._should_stop:
                            break
                        new_raw = rep_map.get(it["story_id"])
                        if not new_raw and len(sub_items) > 1:
                            try:
                                new_raw = self._repair_one_item_via_ai(
                                    it,
                                    tickets_map[it["story_id"]],
                                    avoid_base,
                                    min_score=min_score,
                                    cg_session=active_sess,
                                    use_chatgpt_web=True,
                                    acc_id=target_acc,
                                )
                            except Exception as exc:
                                log_warn(f"[Repair] Lỗi sửa lẻ {it['story_id']}: {exc}", category="CLUSTER")
                        if new_raw:
                            new_rec = self._hydrate_generated_record(
                                new_raw,
                                story_id=it["story_id"],
                                alias_id=it["batch_alias"],
                                batch_id=batch_id,
                                research_pkg=research_pkg,
                                revision=int(it.get("revision", 1)) + 1,
                                slot_card={
                                    "seed_card_id": it.get("seed_card_id", ""),
                                    "seed_category": it.get("seed_category", ""),
                                    "seed_summary": it.get("seed_elements_brief", ""),
                                } if it.get("seed_card_id") else None,
                            )
                            new_rec["notes"] = f"Đã Repair vòng {r_round} từ bản rev {it.get('revision', 1)}"
                            pool_records[pool_records.index(it)] = new_rec
                            if it in all_records_ref:
                                all_records_ref[all_records_ref.index(it)] = new_rec
                            repaired_subset.append(new_rec)
                            avoid_base.append(new_rec.get("title_ja", ""))
            else:
                rep_workers = max(1, min(4, int(nr.load_nine_router_config(self.root_dir).get("workers", 4))))
                with ThreadPoolExecutor(max_workers=rep_workers) as rep_ex:
                    fut_rep = {
                        rep_ex.submit(
                            self._repair_one_item_via_9router,
                            it,
                            tickets_map[it["story_id"]],
                            avoid_base,
                            min_score=min_score,
                            use_chatgpt_web=False,
                        ): it
                        for it in rep_batch
                    }
                    done_rep = 0
                    for fut in as_completed(fut_rep):
                        it = fut_rep[fut]
                        done_rep += 1
                        if self._should_stop:
                            break
                        try:
                            new_raw = fut.result()
                            if new_raw:
                                new_rec = self._hydrate_generated_record(
                                    new_raw,
                                    story_id=it["story_id"],
                                    alias_id=it["batch_alias"],
                                    batch_id=batch_id,
                                    research_pkg=research_pkg,
                                    revision=int(it.get("revision", 1)) + 1,
                                    slot_card={
                                        "seed_card_id": it.get("seed_card_id", ""),
                                        "seed_category": it.get("seed_category", ""),
                                        "seed_summary": it.get("seed_elements_brief", ""),
                                    } if it.get("seed_card_id") else None,
                                )
                                new_rec["notes"] = f"Đã Repair vòng {r_round} từ bản rev {it.get('revision', 1)}"
                                pool_records[pool_records.index(it)] = new_rec
                                if it in all_records_ref:
                                    all_records_ref[all_records_ref.index(it)] = new_rec
                                repaired_subset.append(new_rec)
                        except Exception as exc:
                            log_warn(f"[Repair] Lỗi sửa {it['story_id']}: {exc}", category="CLUSTER")
                        self._set_state(
                            message=f"Đang sửa song song ({done_rep}/{len(rep_batch)} mã) ở vòng {r_round}/{max_repairs}...",
                        )

            if repaired_subset:
                dup_res_rep = self.run_four_tier_duplicate_check(
                    repaired_subset,
                    extra_references=[x for x in all_records_ref if x["story_id"] not in {r["story_id"] for r in repaired_subset}],
                    competitor_titles=comp_titles,
                    dup_max=dup_limit,
                    review_threshold=review_threshold,
                    progress_base=88.0,
                    progress_span=6.0,
                )
                dup_res["pair_rows"].extend(dup_res_rep.get("pair_rows", []))
                for r in repaired_subset:
                    self._finalize_item_status(r, min_score)

    def _generate_from_specs(
        self,
        specs_list: List[Tuple[str, str, str, str]],
        *,
        batch_id: str,
        research_pkg: Dict[str, Any],
        generated_records: List[Dict[str, Any]],
        avoid_samples: List[str],
        chunk_sz: int,
        min_score: int,
        use_cg: bool,
        target_acc: str,
        active_sess: Optional[Any],
        slot_cards: Optional[List[Dict[str, Any]]] = None,
        step_prefix: str = "GENERATE",
        prog_start: float = 40.0,
        prog_span: float = 24.0,
    ) -> List[Dict[str, Any]]:
        newly_created: List[Dict[str, Any]] = []
        cards_all = list(slot_cards or [])
        chunks = [
            (
                i,
                specs_list[i : i + chunk_sz],
                cards_all[i : i + chunk_sz] if cards_all else [],
            )
            for i in range(0, len(specs_list), chunk_sz)
        ]
        alias_counter = len(generated_records) + 1
        gen_engine_lbl = "ChatGPT Project-only" if use_cg else "9router"

        for c_idx, (_c_off, ch_specs, ch_cards) in enumerate(chunks, start=1):
            if self._should_stop:
                break
            pct = int(prog_start + prog_span * (c_idx - 1) / max(1, len(chunks)))
            self._set_state(
                step=f"{step_prefix} — Sinh Chunk {c_idx}/{len(chunks)} ({len(ch_specs)} tiêu đề · >={min_score}đ)",
                progress=pct,
                message=f"Đang dùng {gen_engine_lbl} sinh chunk {c_idx}/{len(chunks)} ({len(ch_specs)} tiêu đề chuẩn >={min_score} điểm)...",
            )
            avoid_now = avoid_samples + [
                f"{r.get('title_ja', '')} (Bối cảnh/Chứng cứ: {r.get('setting', '')} / {r.get('evidence_proof', '')})"
                for r in generated_records[-45:]
            ]
            raw_chunk = self._generate_chunk_via_ai(
                batch_id=batch_id,
                chunk_idx=c_idx,
                specs=ch_specs,
                research_pkg=research_pkg,
                avoid_titles_sample=avoid_now,
                existing_sig_hints=[],
                min_score=min_score,
                slot_cards=ch_cards,
                cg_session=active_sess,
                use_chatgpt_web=use_cg,
                acc_id=target_acc,
                step_prefix=step_prefix,
            )
            chunk_recs: List[Dict[str, Any]] = []
            for idx_item, item_raw in enumerate(raw_chunk[: len(ch_specs)]):
                sid = self._alloc_story_id(batch_id)
                alias = f"P{alias_counter:02d}"
                alias_counter += 1
                slot_num = item_raw.get("slot") if isinstance(item_raw, dict) else None
                card_idx = (int(slot_num) - 1) if str(slot_num or "").isdigit() else idx_item
                sc = ch_cards[card_idx] if 0 <= card_idx < len(ch_cards) else (ch_cards[idx_item] if idx_item < len(ch_cards) else None)
                rec = self._hydrate_generated_record(
                    item_raw,
                    story_id=sid,
                    alias_id=alias,
                    batch_id=batch_id,
                    research_pkg=research_pkg,
                    slot_card=sc,
                )
                generated_records.append(rec)
                newly_created.append(rec)
                chunk_recs.append(rec)
            missing_n = len(ch_specs) - len(chunk_recs)
            if missing_n > 0 and not self._should_stop:
                topup_specs = ch_specs[len(chunk_recs) :]
                topup_cards = ch_cards[len(chunk_recs) :] if ch_cards else []
                topup_raw = self._generate_chunk_via_ai(
                    batch_id=batch_id,
                    chunk_idx=c_idx,
                    specs=topup_specs,
                    research_pkg=research_pkg,
                    avoid_titles_sample=avoid_now + [r.get("title_ja", "") for r in chunk_recs],
                    existing_sig_hints=[],
                    min_score=min_score,
                    slot_cards=topup_cards,
                    cg_session=active_sess,
                    use_chatgpt_web=use_cg,
                    acc_id=target_acc,
                    step_prefix=step_prefix,
                )
                for t_idx, item_raw in enumerate(topup_raw[:missing_n]):
                    sid = self._alloc_story_id(batch_id)
                    alias = f"P{alias_counter:02d}"
                    alias_counter += 1
                    sc_t = topup_cards[t_idx] if t_idx < len(topup_cards) else None
                    rec = self._hydrate_generated_record(
                        item_raw,
                        story_id=sid,
                        alias_id=alias,
                        batch_id=batch_id,
                        research_pkg=research_pkg,
                        slot_card=sc_t,
                    )
                    generated_records.append(rec)
                    newly_created.append(rec)
                    chunk_recs.append(rec)
            if chunk_recs:
                with self._lock:
                    for rec in chunk_recs:
                        self._archive["items"][rec["story_id"]] = rec
                    self._save_archive()
        return newly_created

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
        resume_batch_id: Optional[str] = None,
        use_chatgpt_web: Optional[bool] = None,
        acc_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        cfg = self.get_config()
        target_n = max(1, min(150, int(count if count is not None else cfg.get("default_count", 100))))
        res_req = str(resume_batch_id or "").strip()
        if res_req:
            initial_raw_n = target_n
            do_auto_fill = False
        else:
            if raw_count is not None:
                initial_raw_n = max(target_n, min(150, int(raw_count)))
            elif count is None:
                initial_raw_n = max(target_n, min(150, int(cfg.get("raw_generate_count", target_n))))
            else:
                initial_raw_n = target_n
            do_auto_fill = cfg.get("auto_fill_until_target", False) if auto_fill is None else bool(auto_fill)
        do_select_all = cfg.get("select_all_qualified", True) if select_all_qualified is None else bool(select_all_qualified)
        active_cats = normalize_seed_categories(seed_categories if seed_categories is not None else cfg.get("seed_categories"))
        do_cards = cfg.get("use_story_cards", True) if use_story_cards is None else bool(use_story_cards)
        kw_pool = [str(k).strip() for k in (keywords if keywords is not None else cfg.get("keywords") or DEFAULT_TOPIC_KEYWORDS) if str(k).strip()] or list(DEFAULT_TOPIC_KEYWORDS)

        max_fill_rounds = max(0, min(8, int(cfg.get("max_fill_rounds", 4))))
        chunk_sz = max(5, min(30, int(cfg.get("chunk_size", 10))))
        dup_limit = float(dup_max if dup_max is not None else cfg.get("dup_max", 50.0))
        review_thresh = min(float(cfg.get("review_threshold", 48.0)), dup_limit)
        min_score = max(50, min(98, int(score_min if score_min is not None else cfg.get("score_min", 90))))
        max_repairs = int(repair_max if repair_max is not None else cfg.get("repair_max", 2))
        do_research = cfg.get("auto_research_before_generate", True) if run_research is None else bool(run_research)
        use_cg = cfg.get("use_chatgpt_web", True) if use_chatgpt_web is None else bool(use_chatgpt_web)
        target_acc = str(acc_id or cfg.get("chatgpt_acc_id") or "acc_1").strip() or "acc_1"

        active_sess: Optional[Any] = None
        if use_cg:
            active_sess = cgweb.ChatGPTWebSession(
                project_id="TITLE_RESEARCH",
                acc_id=target_acc,
                cg_project_url=str(cfg.get("title_project_url") or "").strip() or None,
            )

        try:
            if use_cg and active_sess is not None:
                self._set_state(
                    step="PROJECT — Khởi tạo Project ChatGPT Tìm Tiêu Đề riêng biệt",
                    progress=3,
                    message=f"Đang kiểm tra {target_acc} & mở Project-only '{cfg.get('title_project_name', 'NHAT_TIM_TIEU_DE')}'...",
                )
                self.ensure_title_project(
                    acc_id=target_acc,
                    project_name=cfg.get("title_project_name"),
                    existing_session=active_sess,
                )

            self._set_state(step="SYNC — Đồng bộ kho Kịch bản & Dàn ý hiện có", progress=5, message="Đang đồng bộ tiêu đề cũ từ projects_kho & KHO_PHAN_LOAI...")
            self.sync_existing_projects_and_kho()

            if do_research or not self._archive.get("last_research"):
                research_pkg = self.run_research_sync(
                    keywords=keywords,
                    competitor_channels=competitor_channels,
                    vidiq_raw_import=vidiq_raw_import,
                    seed_categories=active_cats,
                    rotate_keywords=rotate_keywords,
                    cg_session=active_sess,
                    use_chatgpt_web=use_cg,
                    acc_id=target_acc,
                )
            else:
                research_pkg = self._archive["last_research"]

            if self._should_stop:
                raise RuntimeError("Đã dừng theo yêu cầu người dùng.")

            generated_records: List[Dict[str, Any]] = []
            batch_id = f"B{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}"
            if res_req:
                with self._lock:
                    drafts_by_batch: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
                    for it in self._archive.get("items", {}).values():
                        if str(it.get("status") or "").upper() == "DRAFT" and it.get("batch_id"):
                            drafts_by_batch[str(it["batch_id"])].append(dict(it))
                    target_bid = ""
                    if res_req.upper() == "LATEST_DRAFT":
                        if drafts_by_batch:
                            target_bid = sorted(drafts_by_batch.keys(), reverse=True)[0]
                    elif res_req in drafts_by_batch:
                        target_bid = res_req
                    if target_bid:
                        batch_id = target_bid
                        existing_drafts = sorted(
                            drafts_by_batch[target_bid],
                            key=lambda x: (str(x.get("batch_alias") or ""), str(x.get("story_id") or "")),
                        )
                        generated_records.extend(existing_drafts[:initial_raw_n])

            all_specs = self._build_slot_specs(initial_raw_n, research_pkg)
            with self._lock:
                avoid_samples = [
                    str(it.get("title_ja") or "")
                    for it in list(self._archive.get("items", {}).values())[-40:]
                    if it.get("title_ja")
                ]

            remaining_specs = all_specs[len(generated_records) :]
            if remaining_specs:
                rem_cards = (
                    self._reserve_story_seed_cards(
                        len(remaining_specs),
                        seed_categories=active_cats,
                        keywords_pool=kw_pool,
                    )
                    if do_cards
                    else None
                )
                self._generate_from_specs(
                    remaining_specs,
                    batch_id=batch_id,
                    research_pkg=research_pkg,
                    generated_records=generated_records,
                    avoid_samples=avoid_samples,
                    chunk_sz=chunk_sz,
                    min_score=min_score,
                    use_cg=use_cg,
                    target_acc=target_acc,
                    active_sess=active_sess,
                    slot_cards=rem_cards,
                )

            if not generated_records or self._should_stop:
                raise RuntimeError("Không tạo được tiêu đề nào hoặc đã dừng giữa chừng.")

            # Chấm trùng (< dup_limit, mặc định < 50%) & chấm điểm >= min_score (90đ)
            comp_titles = [v.get("title", "") for v in research_pkg.get("outliers", []) if v.get("title")]
            self._set_state(
                step=f"CHECK_DUP — Lọc tiêu đề >= {min_score}đ & trùng < {dup_limit:g}%",
                progress=66,
                message=f"Đang kiểm tra {len(generated_records)} tiêu đề qua 9router (giữ >= {min_score}đ & độ trùng < {dup_limit:g}%)...",
            )
            dup_res = self.run_four_tier_duplicate_check(
                generated_records,
                competitor_titles=comp_titles,
                dup_max=dup_limit,
                review_threshold=review_thresh,
                progress_base=66.0,
                progress_span=18.0,
            )
            for rec in generated_records:
                self._finalize_item_status(rec, min_score)

            repair_tickets: List[Dict[str, Any]] = []
            if cfg.get("auto_repair_after_check", True) and max_repairs > 0 and not self._should_stop:
                self._run_repair_rounds(
                    generated_records,
                    all_records_ref=generated_records,
                    batch_id=batch_id,
                    research_pkg=research_pkg,
                    comp_titles=comp_titles,
                    dup_limit=dup_limit,
                    review_threshold=review_thresh,
                    min_score=min_score,
                    max_repairs=max_repairs,
                    use_cg=use_cg,
                    target_acc=target_acc,
                    active_sess=active_sess,
                    avoid_samples=avoid_samples,
                    repair_tickets=repair_tickets,
                    dup_res=dup_res,
                )

            def _is_qualified(it: Dict[str, Any]) -> bool:
                return (
                    it.get("status") in ("ACCEPTED", "PROVISIONAL")
                    and int(it.get("quality_score") or 0) >= min_score
                    and float(it.get("max_story_sim") or 0.0) < dup_limit
                )

            # Vòng lặp TẠO & LỌC BÙ ĐẾN KHI ĐỦ `target_n` TIÊU ĐỀ ĐẠT (>= 90đ & trùng < 50%)
            if do_auto_fill and max_fill_rounds > 0 and not self._should_stop:
                for fill_round in range(1, max_fill_rounds + 1):
                    if self._should_stop:
                        break
                    qual_now = [it for it in generated_records if _is_qualified(it)]
                    if len(qual_now) >= target_n:
                        break
                    shortfall = target_n - len(qual_now)
                    fill_n = min(30, max(shortfall + 2, int(round(shortfall * 1.4))))
                    if len(generated_records) + fill_n > 200:
                        fill_n = max(0, 200 - len(generated_records))
                    if fill_n <= 0:
                        break
                    self._set_state(
                        step=f"TOPUP {fill_round}/{max_fill_rounds} — Đã lọc {len(qual_now)}/{target_n} Đạt, tạo bù {fill_n} bài",
                        progress=88,
                        message=f"Mới đủ {len(qual_now)}/{target_n} tiêu đề đạt >= {min_score}đ & < {dup_limit:g}% -> Đang tạo thêm {fill_n} tiêu đề để lọc bù...",
                    )
                    fill_specs = self._build_slot_specs(fill_n, research_pkg)
                    fill_cards = (
                        self._reserve_story_seed_cards(
                            len(fill_specs),
                            seed_categories=active_cats,
                            keywords_pool=kw_pool,
                        )
                        if do_cards
                        else None
                    )
                    new_fill = self._generate_from_specs(
                        fill_specs,
                        batch_id=batch_id,
                        research_pkg=research_pkg,
                        generated_records=generated_records,
                        avoid_samples=avoid_samples,
                        chunk_sz=chunk_sz,
                        min_score=min_score,
                        use_cg=use_cg,
                        target_acc=target_acc,
                        active_sess=active_sess,
                        slot_cards=fill_cards,
                        step_prefix=f"TOPUP_{fill_round}",
                        prog_start=88.0,
                        prog_span=4.0,
                    )
                    if not new_fill or self._should_stop:
                        break
                    dup_fill = self.run_four_tier_duplicate_check(
                        new_fill,
                        extra_references=[x for x in generated_records if x not in new_fill],
                        competitor_titles=comp_titles,
                        dup_max=dup_limit,
                        review_threshold=review_thresh,
                        progress_base=92.0,
                        progress_span=3.0,
                    )
                    dup_res["pair_rows"].extend(dup_fill.get("pair_rows", []))
                    dup_res["total_lexical_pairs"] = int(dup_res.get("total_lexical_pairs", 0)) + int(dup_fill.get("total_lexical_pairs", 0))
                    dup_res["ai_reviewed_candidates"] = int(dup_res.get("ai_reviewed_candidates", 0)) + int(dup_fill.get("ai_reviewed_candidates", 0))
                    for rec in new_fill:
                        self._finalize_item_status(rec, min_score)
                    if cfg.get("auto_repair_after_check", True) and max_repairs > 0 and not self._should_stop:
                        self._run_repair_rounds(
                            new_fill,
                            all_records_ref=generated_records,
                            batch_id=batch_id,
                            research_pkg=research_pkg,
                            comp_titles=comp_titles,
                            dup_limit=dup_limit,
                            review_threshold=review_thresh,
                            min_score=min_score,
                            max_repairs=min(1, max_repairs),
                            use_cg=use_cg,
                            target_acc=target_acc,
                            active_sess=active_sess,
                            avoid_samples=avoid_samples,
                            repair_tickets=repair_tickets,
                            dup_res=dup_res,
                        )

            div_rows = self._compute_batch_diversity(generated_records)
            bdir = self._export_batch_artifacts(
                batch_id=batch_id,
                requested_n=target_n,
                items=generated_records,
                research_pkg=research_pkg,
                dup_summary=dup_res,
                repair_tickets=repair_tickets,
                div_rows=div_rows,
                mode="FULL" if do_research else "GENERATE",
                select_all_qualified=do_select_all,
            )
            manifest = json.loads((bdir / "11_BATCH_MANIFEST.json").read_text(encoding="utf-8"))
            with self._lock:
                for rec in generated_records:
                    self._archive["items"][rec["story_id"]] = rec
                self._archive["batches"][batch_id] = manifest
                self._state["last_batch_id"] = batch_id
                self._save_archive()

            clean_cnt = manifest.get("qualified_count", manifest["accepted"] + manifest["provisional"])
            sel_cnt = manifest.get("selected_top_count", clean_cnt)
            sel_note = f"Chọn HẾT {sel_cnt} bài Đạt" if do_select_all else f"Chọn TOP {sel_cnt}"
            self._set_state(
                running=False,
                progress=100,
                step=f"Hoàn tất tạo {len(generated_records)} & lọc {clean_cnt} Tiêu đề Đạt (>={min_score}đ, <{dup_limit:g}%)",
                message=f"✅ Đợt {batch_id}: Tạo {len(generated_records)} tiêu đề, lọc được {clean_cnt} bài Đạt (>= {min_score}đ & trùng < {dup_limit:g}% — {sel_note}), {manifest['review']} Review, {manifest['rejected']} Rejected.",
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
                    raise RuntimeError("Đang có một tiến trình Nghiên cứu / Tạo tiêu đề chạy ngầm. Hãy đợi xong hoặc bấm Dừng.")
                self._should_stop = False
                self._state.update({"running": True, "mode": mode, "progress": 2, "step": f"Khởi động {mode}", "message": f"Đang khởi chạy {mode}...", "error": ""})

        def _worker():
            try:
                if mode == "RESEARCH_ONLY":
                    pkg = self.run_research_sync(**kwargs)
                    self._set_state(
                        running=False,
                        progress=100,
                        step="Hoàn tất Nghiên cứu Nhật",
                        message=f"✅ Đã xong Nghiên cứu Nhật (vidIQ={pkg['vidiq_status']}, {len(pkg['suggestions'])} gợi ý Autocomplete, {len(pkg['outliers'])} video quan sát, {len(pkg['mechanisms'])} cơ chế).",
                    )
                elif mode == "GENERATE_50":
                    self.run_generate_50_sync(**kwargs)
                else:
                    raise ValueError(f"Mode không hỗ trợ: {mode}")
            except Exception as exc:
                log_error(f"[TitleEngine:{mode}] Lỗi: {exc}", category="CLUSTER")
                self._set_state(running=False, error=str(exc), step="Lỗi tác vụ", message=f"❌ Lỗi: {exc}")

        threading.Thread(target=_worker, daemon=True, name=f"TitleEngine-{mode}").start()
        return {"ok": True, "mode": mode}

    # ------------------------------------------------------------------
    # Bước 7: Check Trùng Nhanh Tiêu Đề Nhập Ngoài (CHECK_DUP)
    # ------------------------------------------------------------------

    def check_external_titles_sync(self, raw_text: str, dup_max: float = 40.0) -> Dict[str, Any]:
        lines = [ln.strip() for ln in str(raw_text or "").splitlines() if ln.strip()]
        if not lines:
            raise ValueError("Chưa nhập tiêu đề nào để kiểm tra.")
        self.sync_existing_projects_and_kho()
        batch_id = f"CHK-{dt.datetime.now().strftime('%H%M%S')}"
        cands: List[Dict[str, Any]] = []
        for idx, ln in enumerate(lines):
            clean = re.sub(r"^(?:[Pp]\d{1,3}|JP-[\w-]+)\s*[—–\-:|]\s*", "", ln).strip()
            if not clean:
                continue
            cands.append(
                {
                    "story_id": f"CHK-{idx+1:03d}",
                    "title_id": f"CHK-{idx+1:03d}-A",
                    "batch_alias": f"C{idx+1:02d}",
                    "title_ja": clean,
                    "title_norm": normalize_title_exact(clean),
                    "premise_vi": "",
                    "fingerprint": {},
                    "pillar": "",
                }
            )
        if not cands:
            raise ValueError("Không trích xuất được tiêu đề hợp lệ nào.")
        res = self.run_four_tier_duplicate_check(cands, dup_max=dup_max, review_threshold=max(25.0, dup_max - 5.0))
        return {"ok": True, "batch_id": batch_id, "items": cands, "summary": res}

    # ------------------------------------------------------------------
    # Bước 8: Đẩy Tiêu Đề ĐẠT từ Kho Tiêu Đề sang Tab 1 Chạy Dàn Ý
    # ------------------------------------------------------------------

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
            raise ValueError("Chưa chọn tiêu đề nào để đẩy sang tạo Dàn Ý.")

        with self._lock:
            selected_recs: List[Dict[str, Any]] = []
            for sid in picked_ids:
                it = self._archive["items"].get(sid)
                if not it:
                    continue
                if str(it.get("status") or "").upper() in BLOCKED_ARCHIVE_STATUSES:
                    raise ValueError(f"Mã {sid} đang bị đánh REJECTED/RETIRED (trùng hoặc hỏng gate) — không được đẩy sang viết.")
                selected_recs.append(dict(it))

        if not selected_recs:
            raise ValueError("Không tìm thấy tiêu đề hợp lệ trong Kho.")

        pushed_ma_ids: List[str] = []
        new_ideas_to_add: List[Dict[str, Any]] = []

        # Gấp mã dự án mới gọn đẹp N0001.. tránh đè mã có sẵn hoặc mã từng xóa
        deleted_ma_ids = self.adas_engine._load_deleted_ids() if hasattr(self.adas_engine, "_load_deleted_ids") else set()
        seq_num = 1
        io_lock = getattr(self.adas_engine, "ideas_io_lock", self._lock)
        with self._lock, io_lock:
            ideas = self.adas_engine.load_saved_ideas()
            existing_ma_ids = {str(x.get("ma_id") or "") for x in ideas}
            for rec in selected_recs:
                linked_id = str(rec.get("linked_ma_id") or "").strip()
                if linked_id and linked_id in existing_ma_ids:
                    linked_dir = self.adas_engine.projects_dir / linked_id
                    if linked_dir.exists() and not (linked_dir / ".deleted_by_user").exists():
                        if hasattr(self.adas_engine, "_unmark_ids_deleted"):
                            self.adas_engine._unmark_ids_deleted([linked_id])
                        pushed_ma_ids.append(linked_id)
                        continue
                while (
                    f"N{seq_num:04d}" in existing_ma_ids
                    or f"N{seq_num:04d}" in deleted_ma_ids
                    or (self.adas_engine.projects_dir / f"N{seq_num:04d}").exists()
                ):
                    seq_num += 1
                ma_id = f"N{seq_num:04d}"
                seq_num += 1
                existing_ma_ids.add(ma_id)

                tja = rec["title_ja"]
                handoff_txt = self._build_handoff_context_for_step3(rec)
                idea_obj: Dict[str, Any] = {
                    "ma_id": ma_id,
                    "draft_title_ja": tja,
                    "locked_title": tja,
                    "dich_y_tieu_de_vi": rec.get("title_vi", ""),
                    "story_synopsis": rec.get("mini_outline_vi", ""),
                    "summary_vi": rec.get("mini_outline_vi", ""),
                    "title_engine_story_id": rec["story_id"],
                    "title_engine_batch_id": rec.get("batch_id", ""),
                    "title_handoff_context": handoff_txt,
                    "seed_card_id": rec.get("seed_card_id", ""),
                    "seed_category": rec.get("seed_category", ""),
                    "seed_elements_brief": rec.get("seed_elements_brief", ""),
                    "style_id": rec.get("style_id", ""),
                    "mechanism_id": rec.get("mechanism_id", ""),
                    "needs_manual_approval": True,
                    "approved_for_script": False,
                    "approval_status": "PENDING_REVIEW",
                    "has_outline": False,
                    "has_script": False,
                    "has_seo": False,
                    "status": "SAVED",
                    "current_step": "📥 Từ Kho 50 Tiêu Đề — Chờ chạy STEP 3 Dàn Ý",
                }
                proj_dir = self.adas_engine.projects_dir / ma_id
                proj_dir.mkdir(parents=True, exist_ok=True)
                try:
                    (proj_dir / ".deleted_by_user").unlink(missing_ok=True)
                except Exception:
                    pass
                _atomic_write_json(proj_dir / "idea_info.json", idea_obj)
                (proj_dir / "title_handoff_22_fields.txt").write_text(handoff_txt, encoding="utf-8")

                # Cập nhật Archive liên kết ngược ma_id (vẫn giữ 100% trong kho Check trùng)
                arch_ref = self._archive["items"].get(rec["story_id"])
                if arch_ref:
                    arch_ref["linked_ma_id"] = ma_id
                    arch_ref["status"] = "SENT_TO_OUTLINE"
                    arch_ref["pushed_at"] = _now_iso_tz()
                    arch_ref["dispatched_to_outline"] = True
                new_ideas_to_add.append(idea_obj)
                pushed_ma_ids.append(ma_id)

            if new_ideas_to_add:
                if hasattr(self.adas_engine, "_unmark_ids_deleted"):
                    self.adas_engine._unmark_ids_deleted([x["ma_id"] for x in new_ideas_to_add])
                ideas = new_ideas_to_add + ideas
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
