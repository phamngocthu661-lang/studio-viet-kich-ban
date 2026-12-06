"""
CHỐNG TRÙNG NỘI DUNG KỊCH BẢN — phần điều khiển trong app.

Toàn bộ phần lõi (cấp thẻ, lịch sử, công thức tính %) nằm ở
adas_skills/01_story_title_history/scripts/story_cards.py để skill chạy riêng và app dùng chung MỘT nguồn.

File này làm 4 việc:
1. Dựng lệnh STEP 2/3/4/5 cho ý tưởng có Thẻ truyện.
2. Tự tạo tiêu đề + tóm tắt qua ChatGPT, kiểm tra trùng, lưu lịch sử.
3. Kiểm tra dàn ý và kịch bản có đúng thẻ không (code tính %, AI chỉ chấm từng mục).
4. Đo trùng nội dung trên các kịch bản đã viết xong.
"""

import hashlib
import importlib.util
import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import nine_router_client as nr
from .logger_service import log_error, log_info, log_warn

_STUDIO_ROOT = Path(__file__).resolve().parents[3]
if str(_STUDIO_ROOT) not in sys.path:
    sys.path.insert(0, str(_STUDIO_ROOT))
from shared import shared_dedup_funnel as df
from shared import shared_model_rotator as mr

ROOT_DIR = Path(__file__).resolve().parent.parent
if ROOT_DIR.name.lower() == "app":
    ROOT_DIR = ROOT_DIR.parent


class StoryCardError(ValueError):
    """Thẻ truyện thiếu, sai hoặc không thể viết đúng. Thử lại không giải quyết được."""


class IncompleteReplyError(RuntimeError):
    """Câu trả lời chưa có dấu kết thúc. Lỗi kỹ thuật, được phép gửi lại."""


TITLE_SKILL = "01_story_title_history"
WRITER_SKILLS = {
    "step3": "03_card_story_architecture",
    "step4": "04_card_script_writer",
    "step5": "05_card_script_auditor",
}
CARD_CHECK_FILE = "kiem_tra_the.json"
BLUEPRINT_CHECK_FILE = "kiem_tra_dan_y.json"
STYLE_FILE = "kiem_tra_loi_viet.json"
FINGERPRINT_FILE = "dau_van_tay_noi_dung.json"
LENGTH_FILE = "do_dai_bi_tu_choi.json"

TITLE_BATCH_SIZE = 4
MAX_TITLE_REWRITES = 2
RECHECK_FROM_PCT = 35.0  # Cặp kịch bản từ 35% trở lên được chấm lần 2, lấy kết quả CAO hơn
SYNOPSIS_RECHECK_FROM_PCT = 25.0  # Cặp tóm tắt từ 25% trở lên được chấm lần 2 để kiểm tra ngưỡng 35%
PAIR_BATCH_SIZE = 8  # Mặc định 8 truyện rút gọn/lượt chấm để giảm một nửa số lượt gọi AI mà vẫn giữ ổn định điểm

# Giới hạn từ của khuôn điều tra cũ cho TOÀN kịch bản
WORD_LIMITS = {"確認": 20, "記録": 12, "確かめ": 10}


def _load_story_cards():
    path = ROOT_DIR / "adas_skills" / TITLE_SKILL / "scripts" / "story_cards.py"
    spec = importlib.util.spec_from_file_location("story_cards_nhat", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Không tìm thấy lõi chống trùng: {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["story_cards_nhat"] = mod
    spec.loader.exec_module(mod)
    return mod


sc = _load_story_cards()


# ==============================================================================
# 0. GỬI LỆNH CÓ DẤU KẾT THÚC (không bao giờ nhận bài viết dở)
# ==============================================================================
CARD_TIMEOUT_SEC = 1800
END_MARK = "END-OF-REPLY"
_SEP = r"[-\s_\\\u2010-\u2015]{0,3}"
# Dấu phải nằm ở CUỐI câu trả lời (cho phép vài ký tự như ``` phía sau)
END_RE = re.compile(rf"END{_SEP}OF{_SEP}REPLY[\s\S]{{0,40}}$", re.IGNORECASE)


def send_complete(
    session: Any,
    prompt: str,
    step_label: str,
    progress_cb: Optional[Callable[[str, int], None]] = None,
    should_stop_cb: Optional[Callable[[], bool]] = None,
    need_mark: bool = True,
) -> Tuple[str, bool]:
    """
    Gửi 1 lệnh và trả về (nội dung đã bỏ dấu kết thúc, có dấu kết thúc hay không).
    `need_mark=True`: thiếu dấu -> báo lỗi. `need_mark=False`: nơi gọi tự kiểm tra (VD: JSON phải đọc được trọn vẹn).
    """
    full = (
        f"{prompt}\n\n========== DẤU KẾT THÚC (BẮT BUỘC)\n"
        f"Khi đã trả lời ĐẦY ĐỦ mọi yêu cầu ở trên, ghi riêng ở dòng cuối cùng: {END_MARK}\n"
        "Chưa trả lời xong thì không ghi. Không ghi gì sau dòng này. "
        "Dòng này được phép nằm ngoài định dạng đã yêu cầu, kể cả khi chỉ yêu cầu JSON hoặc chỉ yêu cầu truyện."
    )
    kw: Dict[str, Any] = {"done_re": END_RE} if getattr(session, "SUPPORTS_DONE_RE", False) else {}
    reply = session.send_prompt_and_wait(
        full, step_label=step_label, timeout_sec=CARD_TIMEOUT_SEC,
        progress_cb=progress_cb, should_stop_cb=should_stop_cb, **kw,
    )
    m = END_RE.search(reply or "")
    if m:
        return reply[: m.start()].rstrip(" \t\r\n*`_#>"), True
    if need_mark:
        raise IncompleteReplyError(f"Câu trả lời {step_label} chưa có dấu kết thúc -> không nhận.")
    return reply, False


# Ghi chú kỹ thuật lọt vào lời truyện (nhãn bàn giao, mã cảnh, mã vật)
_NOTE_LABEL_RE = re.compile(
    r"^(?:現在の|次の|終了|開始)?(?:時間|時刻|日時|場所|地点|場面|状況|登場人物|人物(?:の?状態)?|情報(?:の?状態)?|知識|"
    r"未解決(?:事項|の問題)?|伏線|引き?継ぎ(?:事項)?|備考|所持品|状態)\s*[:：]"
)
_NOTE_CODE_RE = re.compile(r"(?<![A-Za-z0-9])(?:SC\d{1,2}|[ABC]\d{2}|OBJ_?\d+|[A-Z]{3,}_[A-Z0-9_]+)(?![A-Za-z0-9])")
_NOTE_STRONG_RE = re.compile(r"[A-Z]{3,}_[A-Z0-9]")


def find_note_lines(text: str) -> List[str]:
    """Tìm ghi chú trong lời truyện. Một nhãn hoặc một mã đơn lẻ (VD: thiệp mời, vitamin B12) không bị coi là ghi chú."""
    lines = [ln.strip() for ln in (text or "").splitlines()]
    labels = [ln for ln in lines if _NOTE_LABEL_RE.match(ln)]
    codes = [ln for ln in lines if _NOTE_CODE_RE.search(ln)]
    if len(labels) >= 2 or (labels and codes) or any(_NOTE_STRONG_RE.search(ln) for ln in codes):
        return list(dict.fromkeys(labels + codes))
    return []


# ==============================================================================
# 1. NHẬN DIỆN Ý TƯỞNG CÓ THẺ + DỰNG LỆNH VIẾT
# ==============================================================================
_EXPORT_FIELDS = (
    ("muc_tieu", "Mục tiêu"),
    ("bien_co", "Biến cố"),
    ("sai_lam", "Sai lầm"),
    ("buoc_ngoat", "Bước ngoặt"),
    ("su_that", "Sự thật"),
    ("ket_cuc", "Kết cục"),
)


def export_block(item: Dict[str, Any], card: Dict[str, Any]) -> str:
    """Khối văn bản để lưu vào app hoặc gửi cho người viết ở máy khác (thẻ được dựng lại từ mã)."""
    one = lambda s: re.sub(r"\s+", " ", str(s or "")).strip()
    syn = item.get("tom_tat") or {}
    lines = [
        f"{card['ma_id']} — {one(item.get('title_ja'))}",
        f"VI: {one(item.get('title_vi'))}",
        f"Mã thẻ: {card['ma_id']}",
        f"Phiên bản kho: {card['pool_version']}",
        f"Dàn nhân vật: {one(item.get('nhan_vat'))}",
    ]
    lines += [f"{label}: {one(syn.get(key))}" for key, label in _EXPORT_FIELDS]
    lines += [f"Keyword: {one(item.get('tu_khoa'))}", "Capacity: PASS"]
    return "\n".join(lines)


def attach_card_fields(parsed: Dict[str, Any], raw_text: str) -> Dict[str, Any]:
    """
    Nếu khối dán vào là tiêu đề có Thẻ truyện (Sxxxxx) -> gắn mã thẻ + tóm tắt 6 dòng.
    Thiếu tóm tắt hoặc sai phiên bản kho -> ghi lỗi rõ ràng để app KHÔNG viết nhầm thẻ.
    """
    fields: Dict[str, str] = {}
    for ln in (raw_text or "").splitlines():
        if ":" in ln:
            k, v = ln.split(":", 1)
            fields.setdefault(k.strip().lower(), v.strip())
    m = re.match(r"^S(\d{5})$", fields.get("mã thẻ", "").upper())
    if not m:
        return parsed
    card_id = int(m.group(1))
    parsed["ma_id"] = f"S{card_id:05d}"
    parsed["story_card_id"] = card_id
    parsed["story_pool_version"] = fields.get("phiên bản kho", "")
    parsed["story_cast"] = fields.get("dàn nhân vật", "")
    syn = {key: fields.get(label.lower(), "") for key, label in _EXPORT_FIELDS}
    parsed["story_synopsis"] = syn
    errs = []
    if not 1 <= card_id <= sc.MAX_CARD_ID:
        errs.append("mã thẻ không hợp lệ")
    pool_ver = parsed["story_pool_version"]
    try:
        pool_obj = sc.get_pool(pool_ver or None)
    except ValueError:
        pool_obj = None
    if pool_ver and pool_obj is None:
        errs.append(
            f"khác phiên bản kho (thẻ: {pool_ver}, máy này: {sc.get_pool().version})"
        )
    elif not pool_ver:
        errs.append(
            f"khác phiên bản kho (thẻ: không ghi, máy này: {sc.get_pool().version})"
        )
    missing = [label for key, label in _EXPORT_FIELDS if len(syn[key]) < 20]
    if missing:
        errs.append("thiếu dòng tóm tắt: " + ", ".join(missing))
    parsed["story_card_error"] = "; ".join(errs)
    parsed["summary_vi"] = " ".join(syn[k] for k, _ in _EXPORT_FIELDS).strip() or parsed.get("summary_vi", "")
    parsed["dich_y_tieu_de_vi"] = fields.get("vi", parsed.get("dich_y_tieu_de_vi", ""))
    # Xóa các giá trị mặc định của khuôn cũ để không lọt vào bất kỳ lệnh nào
    els = (
        {e["code"]: e["value"] for e in sc.make_card(card_id, pool_version=(pool_obj.version if pool_obj else None))["elements"]}
        if 1 <= card_id <= sc.MAX_CARD_ID and pool_obj is not None
        else {}
    )
    parsed.update(
        {
            "relationship": els.get("A04", ""),
            "conflict": els.get("A01", ""),
            "proof_object": els.get("A11", ""),
            "reveal_1": syn["bien_co"],
            "reveal_2": syn["buoc_ngoat"],
            "reveal_3": syn["su_that"],
            "three_reveals_raw": "",
            "payoff": syn["ket_cuc"],
            "co_che_story": els.get("A01", ""),
            "boi_canh_su_kien": els.get("A05", ""),
            "nhom_chu_de": els.get("A12", ""),
            "goc_thumbnail": syn["bien_co"],
            "tham_chieu_motif": "",
            "research_source": f"Thẻ truyện {parsed['ma_id']}",
        }
    )
    return parsed


def is_card_idea(idea: Optional[Dict[str, Any]]) -> bool:
    return bool(idea and idea.get("story_card_id"))


def card_of(idea: Dict[str, Any]) -> Dict[str, Any]:
    if idea.get("story_card_error"):
        raise StoryCardError(f"[{idea.get('ma_id')}] Thẻ truyện có lỗi, không thể viết: {idea['story_card_error']}")
    ver = idea.get("story_pool_version") or None
    try:
        sc.get_pool(ver)
    except ValueError as exc:
        raise StoryCardError(f"[{idea.get('ma_id')}] Thẻ truyện được tạo từ phiên bản kho khác, không thể viết.") from exc
    if not ver:
        raise StoryCardError(f"[{idea.get('ma_id')}] Thẻ truyện thiếu phiên bản kho, không thể viết.")
    return sc.make_card(int(idea["story_card_id"]), pool_version=ver)


def _synopsis_block(idea: Dict[str, Any]) -> str:
    syn = idea.get("story_synopsis") or {}
    lines = [f"- Dàn nhân vật: {idea.get('story_cast', '')}"]
    lines += [f"- {label}: {syn.get(key, '')}" for key, label in _EXPORT_FIELDS]
    return "\n".join(lines)


def _skill_text(folder: str) -> str:
    path = ROOT_DIR / "adas_skills" / folder / "SKILL.md"
    if not path.exists():
        raise RuntimeError(f"Thiếu skill bắt buộc: {path}")
    return path.read_text(encoding="utf-8-sig").strip()


_SUBJECT_RE = re.compile(
    r"^(?:私|母|父|夫|妻|兄|姉|弟|妹|義母|義父|祖母|祖父|娘|息子|彼女|彼|二人|[一-龥ぁ-ん]{1,4})(?:は|が|も)"
)
_CLICHES: Optional[List[str]] = None


def load_cliches() -> List[str]:
    global _CLICHES
    if _CLICHES is None:
        path = ROOT_DIR / "adas_skills" / WRITER_SKILLS["step4"] / "data" / "cau_sao_rong.txt"
        _CLICHES = [
            ln.split("\t", 1)[1].strip()
            for ln in path.read_text(encoding="utf-8-sig").splitlines()
            if "\t" in ln
        ]
    return _CLICHES


def cliche_prompt_list(limit: int = 60) -> str:
    seen: List[str] = []
    for s in load_cliches():
        core = _SUBJECT_RE.sub("", s)
        key = re.sub(r"(ました|ませんでした|なかった|でした|った|た)$", "", core)
        if len(key) >= 4 and key[0] not in "てでに" and key not in seen:
            seen.append(key)
        if len(seen) >= limit:
            break
    return "、".join(f"〜{k}…" for k in seen)


def style_report(text: str) -> Dict[str, Any]:
    """Đếm từ khuôn cũ và câu sáo rỗng bằng code."""
    narr = re.sub(r"「[^」]*」", "。", text or "")
    sents = [re.sub(r"[^\w]", "", s) for s in re.split(r"[。！？\n]", narr)]
    sents = [s for s in sents if len(s) >= 8]
    banned = set(load_cliches())
    hits = [s for s in sents if s in banned]
    return {
        "tu_khuon_cu": {w: (text or "").count(w) for w in WORD_LIMITS},
        "gioi_han": dict(WORD_LIMITS),
        "so_cau_sao_rong": len(hits),
        "ty_le_cau_sao_rong_pct": round(100 * len(hits) / len(sents), 2) if sents else 0.0,
        "vi_du": list(dict.fromkeys(hits))[:15],
    }


def _genre_guard_lines(card: Dict[str, Any]) -> str:
    els = {e["code"]: e["value"] for e in card.get("elements", [])}
    lines = [
        f"- GIỮ ĐÚNG THÔNG ĐIỆP A12: «{els.get('A12', '')}». Cấm đánh tráo sang thông điệp quen tay kiểu 'yêu thương không phải kiểm soát' hay 'không được che giấu sai lầm' nếu A12 không nói về điều đó.",
        f"- GIỮ ĐÚNG CAO TRÀO A09: «{els.get('A09', '')}» và KẾT CỤC A03: «{els.get('A03', '')}».",
    ]
    if not card.get("has_secret", True):
        lines.append(
            "- CẤM TỰ BỊA BÍ MẬT: Thẻ này KHÔNG có bí mật quá khứ hay vụ án oan. Tuyệt đối KHÔNG chế ra tai nạn năm xưa, người nhận tội thay, đổ oan hay màn vạch mặt trước đám đông."
        )
    return "\n".join(lines)


def build_step2_prompt(idea: Dict[str, Any]) -> str:
    card = card_of(idea)
    title = idea.get("draft_title_ja", "")
    return f"""CHẠY STEP 2 (THẺ TRUYỆN) CHO MÃ {idea['ma_id']} — LÀM RÕ TRUYỆN VÀ THUMBNAIL

Tiêu đề và cốt truyện đã được duyệt và kiểm tra trùng. KHÔNG tạo tiêu đề mới, KHÔNG thay đổi cốt truyện, KHÔNG viết kịch bản, KHÔNG hỏi lại, KHÔNG dùng công cụ Python hoặc tạo file.

LOCKED_TITLE: {title}
Dịch nghĩa: {idea.get('dich_y_tieu_de_vi', '')}

========== {sc.render_card(card)}

========== TÓM TẮT ĐÃ DUYỆT
{_synopsis_block(idea)}

========== YÊU CẦU
1. Làm rõ động cơ, quá khứ và lựa chọn của từng nhân vật, nhưng giữ nguyên thẻ và tóm tắt.
2. Không thêm mô-típ tra cứu giấy tờ, "thì ra âm thầm hy sinh", "đừng quyết định thay người khác", hoặc xin lỗi và làm hòa nếu thẻ không có.
{_genre_guard_lines(card)}
3. Thumbnail có ĐÚNG 6 dòng chữ Nhật: L1–L5 dài 5–9 ký tự mỗi dòng; L6 gồm 2 cụm ngắn cách nhau bằng dấu cách. Không lộ kết cục A03. L1 nêu ai với ai, L2 tình huống, L3 xung đột, L4 hành động hoặc câu nói cụ thể, L5 bước ngoặt, L6 phản ứng gây tò mò. Chữ phải thuộc riêng truyện này.

========== ĐẦU RA (đúng thứ tự)
1) `ID: {idea['ma_id']}` — `COMPLETED_STEP: STEP 2` — `STATUS: PASS`
2) `PREMISE_FINAL`: 8–12 bước nhân quả từ đầu đến cuối.
3) `CHARACTERS`: nhân vật, điều muốn, điều sợ, điều che giấu (nếu có), cách nói.
4) Bảng `THUMBNAIL_6_LINES`:
| Dòng | Chữ Nhật | Màu |
|---|---|---|
| L1 | ... | yellow |
| L2 | ... | white |
| L3 | ... | magenta |
| L4 | ... | yellow |
| L5 | ... | cyan |
| L6 | ... ... | cyan + magenta |
   Kèm mô tả hình ảnh 16:9 đúng truyện, nhân vật và bối cảnh trong thẻ.
5) `LOCKED_TITLE:` chép nguyên văn tiêu đề trên.
6) `STEP3_HANDOFF`: lời hứa của tiêu đề được trả lời ở đâu và những điều không được thay đổi."""


def build_step3_prompt(idea: Dict[str, Any], step2_context: str, feedback: str = "") -> str:
    card = card_of(idea)
    fb = (
        f"\n\n========== DÀN Ý TRƯỚC BỊ LOẠI VÌ SAI THẺ — SỬA HẾT CÁC LỖI NÀY\n{feedback}"
        if feedback else ""
    )
    return f"""CHẠY STEP 3 (THẺ TRUYỆN) CHO MÃ {idea['ma_id']} — DỰNG DÀN Ý 20–24 CẢNH
LOCKED_TITLE: 「{idea.get('draft_title_ja', '')}」

========== {sc.render_card(card)}

========== TÓM TẮT ĐÃ DUYỆT (phải giữ đúng)
{_synopsis_block(idea)}

========== RÀNG BUỘC CỐT LÕI (BẮT BUỘC GIỮ)
{_genre_guard_lines(card)}

========== LÀM RÕ TỪ STEP 2 (nếu khác thẻ hoặc tóm tắt thì theo thẻ và tóm tắt)
{(step2_context or '')[-7000:]}{fb}

========== SKILL 03
{_skill_text(WRITER_SKILLS['step3'])}

THỰC HIỆN NGAY. Xuất đầy đủ 7 mục, tổng dưới 22.000 ký tự, in trực tiếp ra khung chat. KHÔNG dùng Python, KHÔNG tạo file, KHÔNG viết lời kịch bản."""


def _load_length_rejects(proj_dir: Path) -> Dict[str, List[Dict[str, float]]]:
    path = Path(proj_dir) / LENGTH_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def record_length_reject(proj_dir: Path, part: str, chars: int, limit: int, scale: float) -> None:
    """Lưu độ dài bản bị từ chối để lần viết lại (kể cả sau khi khởi động lại app) biết cần rút ngắn bao nhiêu."""
    data = _load_length_rejects(proj_dir)
    data.setdefault(part, []).append({"chars": int(chars), "limit": int(limit), "scale": round(float(scale), 4)})
    (Path(proj_dir) / LENGTH_FILE).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def length_feedback(proj_dir: Path, part: str, min_c: int, max_c: int) -> Optional[Dict[str, Any]]:
    """
    Tính mức rút ngắn cho lần viết lại. Chưa bị từ chối lần nào -> None (giữ nguyên lệnh bình thường).
    Quy đổi mỗi bản về độ dài khi CHƯA rút ngắn (chars / scale), lấy trung bình tối đa 3 bản gần nhất,
    rồi nhắm vào giữa khoảng được nhận. Chỉ rút ngắn yêu cầu, không đổi mức app nhận.
    """
    recs = _load_length_rejects(proj_dir).get(part) or []
    if not recs:
        return None
    last = recs[-3:]
    natural = sum(r["chars"] / r["scale"] for r in last) / len(last)
    goal = (min_c + max_c) / 2
    scale = min(1.0, max(0.5, goal / natural))
    return {
        "scale": scale,
        "goal": int(goal),
        "ask": int(round(goal * scale, -2)),
        "chars": [int(r["chars"]) for r in recs],
        "max": int(max_c),
    }


def build_step4_prompt(
    idea: Dict[str, Any], part: str, min_c: int, max_c: int, target_c: int,
    step3_context: str, prev_part_tail: str, earlier_text: str = "",
    feedback: Optional[Dict[str, Any]] = None,
) -> str:
    card = card_of(idea)
    prev = (
        "\n\n========== ĐOẠN KẾT CỦA PHẦN TRƯỚC (viết nối tiếp, không lặp lại)\n「…" + prev_part_tail[-600:] + "」"
        if prev_part_tail else ""
    )
    usage = ""
    if earlier_text:
        rep = style_report(earlier_text)
        left = ", ".join(
            f"{w} còn tối đa {max(0, WORD_LIMITS[w] - n)} lần (đã dùng {n})" for w, n in rep["tu_khuon_cu"].items()
        )
        usage = f"\n\n========== CODE ĐẾM ĐƯỢC Ở CÁC PHẦN TRƯỚC\n- {left}."
        if rep["vi_du"]:
            usage += "\n- Câu sáo rỗng đã lỡ dùng, không lặp lại: " + "、".join(rep["vi_du"])
    length_line = f"{min_c:,}–{max_c:,} ký tự thuần (nhắm khoảng {target_c:,})"
    length_block = ""
    if feedback:
        pct = round(feedback["scale"] * 100)
        length_line = (
            f"nhắm khoảng {feedback['ask']:,} ký tự theo cách ước lượng của bạn, "
            f"tuyệt đối không vượt {feedback['max']:,} ký tự thuần"
        )
        length_block = f"""

========== PART {part} ĐÃ BỊ TỪ CHỐI VÌ QUÁ DÀI — PHẢI VIẾT NGẮN HƠN
- Các bản trước dài: {", ".join(f"{n:,}" for n in feedback["chars"])} ký tự thuần. Mức tối đa: {feedback["max"]:,}. Bản gần nhất vượt {max(0, feedback["chars"][-1] - feedback["max"]):,}.
- Bạn thường viết DÀI HƠN số bạn ước lượng. Vì vậy lần này mỗi cảnh chỉ viết khoảng {pct}% số ký tự ghi trong dàn ý. Ví dụ: cảnh ghi 2,000 thì viết khoảng {int(round(2000 * feedback["scale"], -1)):,}.
- GIỮ ĐỦ mọi cảnh, sự kiện, lựa chọn, cao trào và kết cục theo thứ tự trong dàn ý. Viết gọn bằng cách bỏ mô tả, hồi tưởng, nội tâm và lời thoại lặp ý. Không tóm tắt cảnh quan trọng, không dừng giữa chừng.
- Nếu số ký tự ở đây khác dàn ý hoặc skill thì theo phần này."""
    return f"""CHẠY STEP 4 (THẺ TRUYỆN) — VIẾT PART {part} CHO MÃ {idea['ma_id']}
LOCKED_TITLE: 「{idea.get('draft_title_ja', '')}」

========== {sc.render_card(card)}

========== DÀN Ý ĐÃ DUYỆT (STEP 3)
{step3_context}{prev}{usage}

========== SKILL 04
{_skill_text(WRITER_SKILLS['step4'])}

========== DANH SÁCH CÂU CẤM (lấy từ 500 kịch bản cũ; cấm cả khi đổi chủ ngữ hoặc đổi た/ました)
{cliche_prompt_list()}

========== RÀNG BUỘC CỐT LÕI CỦA THẺ (TUYỆT ĐỐI KHÔNG TRÔI)
{_genre_guard_lines(card)}{length_block}

VIẾT NGAY PART {part}: {length_line}. Viết đủ các cảnh trong `PART_{part}_SCENE_PLAN`.
Dòng đầu tiên phải là truyện tiếng Nhật. In toàn bộ truyện trực tiếp ra khung chat. KHÔNG dùng Python, KHÔNG tạo file. CHỈ in lời truyện: KHÔNG ghi chú bàn giao, tóm tắt, mã cảnh hay trạng thái nhân vật ở bất kỳ đâu."""


def build_step4_continue_prompt(
    idea: Dict[str, Any], part: str, current: int, min_c: int, max_c: int, target_c: int,
    step3_context: str, part_text: str, earlier_text: str = "",
) -> str:
    """Viết nối tiếp một phần trong đoạn chat mới: gửi lại đủ thẻ, dàn ý, skill và đoạn vừa viết."""
    base = build_step4_prompt(idea, part, min_c, max_c, target_c, step3_context, "", (earlier_text + "\n" + part_text).strip())
    head = base[: base.rindex(f"VIẾT NGAY PART {part}:")]
    more = max(0, target_c - current)
    return f"""{head}========== PART {part} ĐÃ VIẾT {current:,} KÝ TỰ THUẦN. ĐÂY LÀ ĐOẠN CUỐI:
「…{part_text[-1500:]}」

VIẾT TIẾP NGAY SAU ĐOẠN TRÊN, không lặp lại và không viết lại từ đầu. Viết hết các cảnh CÒN THIẾU của `PART_{part}_SCENE_PLAN`, thêm khoảng {more:,} ký tự thuần. Cả phần dài {min_c:,}–{max_c:,} ký tự thuần.
Nếu đã hết cảnh mà phần còn ngắn hơn {min_c:,}: làm sâu cảnh cuối bằng cản trở, lựa chọn và hậu quả, không thêm sự kiện trái thẻ. Nếu đã hết cảnh và đủ độ dài thì chỉ ghi dấu kết thúc.
CHỈ in lời truyện tiếng Nhật. KHÔNG ghi chú bàn giao, mã cảnh hay trạng thái nhân vật. KHÔNG viết sang phần sau."""


_MARKS_JSON = "{" + ", ".join(f'"A{i:02d}": 0 hoặc 1' for i in range(1, 19)) + "}"


def build_blueprint_gate_prompt(idea: Dict[str, Any], step3_out: str) -> str:
    card = card_of(idea)
    no_secret_note = (
        "\n- Thẻ này KHÔNG có bí mật quá khứ (`has_secret=false`): nếu dàn ý tự bịa tai nạn năm xưa, nhận tội thay, đổ oan hoặc cảnh vạch mặt trước đám đông -> bắt buộc ghi `khuon_cu: 1`."
        if not card.get("has_secret", True)
        else ""
    )
    return f"""Bạn là người kiểm tra độc lập. Hãy so DÀN Ý với THẺ TRUYỆN. Chỉ chấm, không sửa, không dùng Python.

========== {sc.render_card(card)}

========== DÀN Ý
{step3_out}

========== CÁCH CHẤM
- 1 = dàn ý có sự kiện hoặc cách kể cụ thể thể hiện ĐÚNG bản chất và mức độ của yếu tố.
- 0 = không có, chỉ nhắc tên, bị làm nhẹ, bị thay bằng ý khác, hoặc chỉ được khẳng định trong CARD_MAP mà không có trong các cảnh.
- Kiểm tra riêng `A12`: thông điệp thể hiện qua hậu quả cảnh cuối phải đúng `A12` của thẻ; nếu trôi sang "che giấu sai lầm là sai / đừng kiểm soát người thân" không có trong thẻ -> chấm `A12 = 0`.
- A15–A18 được chỉnh nhẹ: chấm 1 nếu cùng tinh thần. A13 và A14 xét theo giọng kể và trình tự cảnh.
- Nếu nghi ngờ, chấm 0.
- Đồng thời ghi `khuon_cu: 1` nếu sự thật được lộ chủ yếu nhờ tra cứu giấy tờ, hoặc truyện kết bằng xin lỗi/chia lại trách nhiệm mà thẻ không yêu cầu; nếu không thì `0`.{no_secret_note}

Chỉ trả về JSON:
{{"dung_the": {_MARKS_JSON}, "khuon_cu": 0 hoặc 1, "loi": ["A..: lý do ngắn và cách sửa cho từng yếu tố chấm 0 hoặc khuôn cũ"]}}"""


def build_step5_blind_extract_prompt(
    ma_id: str, counts: Tuple[int, int, int, int], parts: Tuple[str, str, str]
) -> str:
    """
    Bước 5.1 (CHẤM MÙ): Đọc toàn bộ kịch bản khi KHÔNG biết thẻ, không biết tiêu đề để rút trích sự thật có trong bài
    và chấm chất lượng văn phong/logic A–K. Ngăn lỗi nhìn thẻ trước rồi tự suy diễn là bài viết đúng thẻ.
    """
    a, b, c, total = counts
    return f"""CHẠY STEP 5 BƯỚC 1 (ĐỌC MÙ ĐỘC LẬP) — KỊCH BẢN {ma_id}
Số ký tự thuần do code đếm: A {a:,} | B {b:,} | C {c:,} | TỔNG {total:,}

NHIỆM VỤ: Đọc TOÀN BỘ 3 phần kịch bản tiếng Nhật dưới đây. Bạn KHÔNG được biết Thẻ truyện hay Tiêu đề trước.
Hãy ghi nhận trung thực những gì THẬT SỰ xảy ra trong văn bản (tuyệt đối không suy diễn thêm), và chấm điểm chất lượng kịch bản theo thang 100 điểm.

========== PART A
{parts[0]}

========== PART B
{parts[1]}

========== PART C
{parts[2]}

========== ĐẦU RA BẮT BUỘC
Chỉ trả về theo đúng thứ tự:
1) Bảng điểm chất lượng A–K (tổng 100), `TOTAL_SCORE`, `P0_COUNT`, tối đa 5 lỗi quan trọng (mỗi lỗi một dòng).
2) Đúng 1 khối JSON mô tả trung thực nội dung đã đọc:
{{
  "nhan_vat_va_quan_he": "Tên, tuổi, vai trò và quan hệ trung tâm",
  "nghe_nghiep_boi_canh": "Nghề nghiệp, nơi chốn, thời điểm chính",
  "dong_luc_muc_tieu": "Nhân vật chính muốn gì, sợ mất gì",
  "hat_nhan_xung_dot": "Xung đột thật sự ở trung tâm câu chuyện",
  "co_bi_mat_qua_khu_hoac_oan_khuat": 0 hoặc 1,
  "co_canh_vach_mat_cong_khai": 0 hoặc 1,
  "co_tra_cuu_giay_to_ho_so": 0 hoặc 1,
  "co_xin_loi_hoa_giai_cuoi": 0 hoặc 1,
  "dien_bien_chinh": ["Bước 1", "Bước 2", "... 8-12 bước nhân quả từ mở đầu tới kết"],
  "sai_lam_lon": "Quyết định sai hoặc điểm mù của nhân vật chính",
  "buoc_ngoat": "Bước ngoặt giữa truyện",
  "cao_trao": "Hình thức và nội dung cảnh cao trào thật sự",
  "ket_cuc": "Ai được gì, mất gì, quan hệ cuối cùng",
  "vat_xuyen_suot": "Vật hoặc tín hiệu lặp lại xuyên suốt",
  "thong_diep_that_su": "Thông điệp mà câu chuyện thật sự truyền đạt ở phần cuối (1-2 câu chính xác)",
  "goc_nhin": "Ngôi kể và giọng kể",
  "mo_dau": "Cảnh mở đầu thật sự diễn ra thế nào",
  "ket_thuc": "Hình ảnh/hành động cuối cùng của Part C",
  "total_score": 0,
  "p0_count": 0
}}"""


def build_step5_blind_compare_prompt(idea: Dict[str, Any], extracted: Dict[str, Any]) -> str:
    """
    Bước 5.2 (ĐỐI CHIẾU THẺ): So bản rút trích mù từ kịch bản với THẺ TRUYỆN gốc.
    Nếu kịch bản tự bịa bí mật/vạch mặt hoặc đánh tráo thông điệp A12 -> chấm 0 và gắn khuon_cu=1.
    """
    card = card_of(idea)
    ext_json = json.dumps(extracted, ensure_ascii=False, indent=2)
    secret_rule = (
        "- Thẻ này KHÔNG có bí mật quá khứ/oan khuất (`has_secret=false`). Nếu `co_bi_mat_qua_khu_hoac_oan_khuat == 1` hoặc `co_canh_vach_mat_cong_khai == 1` -> BẮT BUỘC đặt `khuon_cu: 1` và chấm `A01=0, A02=0`!"
        if not card.get("has_secret", True)
        else "- Thẻ này có yếu tố bí mật/oan khuất, vẫn kiểm tra xem có bịa thêm cảnh tra cứu giấy tờ (`co_tra_cuu_giay_to_ho_so`) hay xin lỗi làm hòa trái thẻ (`A03`) không."
    )
    return f"""CHẠY STEP 5 BƯỚC 2 (ĐỐI CHIẾU THẺ NGHIÊM NGẶT) — MÃ {idea['ma_id']}
LOCKED_TITLE: 「{idea.get('draft_title_ja', '')}」

Bạn là người kiểm tra độc lập. Dưới đây là BẢN TÓM TẮT RÚT TRÍCH MÙ từ kịch bản hoàn chỉnh (do người đọc khác đọc mà không biết thẻ).
Hãy đối chiếu từng yếu tố A01–A18 của THẺ TRUYỆN với BẢN RÚT TRÍCH MÙ này. KHÔNG viết lại kịch bản, KHÔNG dùng Python.

========== {sc.render_card(card)}

========== BẢN RÚT TRÍCH MÙ TỪ KỊCH BẢN THẬT
{ext_json}

========== QUY TẮC CHẤM NGHIÊM NGẶT
- 1 = bản rút trích chứng minh kịch bản thể hiện ĐÚNG bản chất và mức độ của yếu tố.
- 0 = không có, bị làm nhẹ, bị đánh tráo sang ý khác hoặc mâu thuẫn. Nghi ngờ -> chấm 0.
- Đặc biệt kiểm tra `A12` (Thông điệp đọng lại): so trực tiếp `thong_diep_that_su` với `A12` trong thẻ. Nếu truyện trôi về khẩu hiệu cũ ("yêu thương không phải kiểm soát", "che giấu sai lầm là sai") mà thẻ không ghi thế -> BẮT BUỘC chấm `A12 = 0`!
- Kiểm tra khuôn cũ (`khuon_cu`):
  {secret_rule}
  - Nếu `co_tra_cuu_giay_to_ho_so == 1` làm cách lộ sự thật, hoặc `co_xin_loi_hoa_giai_cuoi == 1` mà `A03` không yêu cầu -> `khuon_cu: 1`.

Chỉ trả về đúng 1 khối JSON:
{{"dung_the": {_MARKS_JSON}, "khuon_cu": 0 hoặc 1, "loi": ["A..: lý do ngắn cho từng yếu tố chấm 0 hoặc khuôn cũ"]}}
Và dòng cuối cùng ghi: `AUDIT_RESULT: PASS_PUBLISH_READY` hoặc `AUDIT_RESULT: PATCH_REQUIRED`."""


def build_step5_prompt(
    idea: Dict[str, Any], counts: Tuple[int, int, int, int], parts: Tuple[str, str, str]
) -> str:
    card = card_of(idea)
    a, b, c, total = counts
    return f"""CHẠY STEP 5 (THẺ TRUYỆN) — CHẤM KỊCH BẢN {idea['ma_id']} TRONG ĐOẠN CHAT ĐỘC LẬP
LOCKED_TITLE: 「{idea.get('draft_title_ja', '')}」
Số ký tự thuần do code đếm: A {a:,} | B {b:,} | C {c:,} | TỔNG {total:,}

========== {sc.render_card(card)}

========== SKILL 05
{_skill_text(WRITER_SKILLS['step5'])}

========== PART A
{parts[0]}

========== PART B
{parts[1]}

========== PART C
{parts[2]}

========== ĐẦU RA
Không viết lại kịch bản, không dùng Python. Trả về theo đúng thứ tự:
1) Bảng điểm A–K, `TOTAL_SCORE`, `P0_COUNT`, tối đa 5 lỗi quan trọng (mỗi lỗi một dòng).
2) Một khối JSON: {{"dung_the": {_MARKS_JSON}, "khuon_cu": 0 hoặc 1, "loi": ["A..: lý do cho từng yếu tố chấm 0"]}}
3) Dòng cuối: `AUDIT_RESULT: PASS_PUBLISH_READY` hoặc `AUDIT_RESULT: PATCH_REQUIRED`"""


# ==============================================================================
# 2. ĐỌC JSON TỪ CHATGPT (không đoán: thiếu hoặc sai -> báo lỗi để hỏi lại)
# ==============================================================================
def extract_json(text: str, need: Callable[[Any], bool]) -> Any:
    """Tìm khối JSON CUỐI CÙNG thỏa điều kiện `need` trong câu trả lời."""
    dec = json.JSONDecoder()
    found = None
    s = text or ""
    pos = 0
    while pos < len(s):
        m = re.compile(r"[\[{]").search(s, pos)
        if not m:
            break
        try:
            obj, end = dec.raw_decode(s, m.start())
        except ValueError:
            pos = m.start() + 1
            continue
        if need(obj):
            found = obj
        pos = end
    if found is None:
        raise ValueError("ChatGPT không trả về JSON đúng mẫu.")
    return found


def parse_blind_extract(text: str) -> Dict[str, Any]:
    return extract_json(
        text,
        lambda o: isinstance(o, dict) and "thong_diep_that_su" in o and "dien_bien_chinh" in o,
    )


def parse_card_marks(text: str, pool_version: Optional[str] = None) -> Dict[str, Any]:
    obj = extract_json(text, lambda o: isinstance(o, dict) and isinstance(o.get("dung_the"), dict))
    pct = sc.adherence_pct(obj["dung_the"], pool_version=pool_version)
    errs = [str(x) for x in (obj.get("loi") or [])]
    return {
        "dung_the_pct": pct,
        "dat": pct >= sc.MIN_CARD_ADHERENCE_PCT and not obj.get("khuon_cu"),
        "nguong_pct": sc.MIN_CARD_ADHERENCE_PCT,
        "khuon_cu": int(bool(obj.get("khuon_cu"))),
        "yeu_to_sai": [k for k, v in obj["dung_the"].items() if v == 0],
        "chi_tiet": obj["dung_the"],
        "loi": errs,
    }


def _dims_text() -> str:
    return "\n".join(f"- {c}: {n}" for c, n, _ in sc.CONTENT_DIMS)


_SCORING_RULES = """- 0 = khác về bản chất (chỉ cùng thuộc thể loại drama gia đình/xã hội hoặc cùng có mâu thuẫn/cảm xúc thì PHẢI chấm 0).
- 1 = giống một phần đáng kể (cùng một mô-típ/hướng giải quyết chính nhưng khác cơ chế cốt lõi).
- 2 = giống về bản chất. Đổi tên, tuổi, giới tính, nghề, đồ vật hoặc địa điểm KHÔNG làm câu chuyện khác đi (chỉ riêng D6, D9 và D10 mới xét quan hệ, bối cảnh, vật).
- Hướng dẫn neo từng mục để chấm ổn định:
  + D3 (Chuỗi diễn biến): KHÔNG chấm 1 chỉ vì đều có mở đầu → khó khăn → cao trào → kết cục. Chỉ chấm 1 hoặc 2 khi chuỗi bước ngoặt/hành động cụ thể giống nhau.
  + D8 (Thông điệp): KHÔNG chấm 1 hoặc 2 chỉ vì đều nói về gia đình, trách nhiệm hay tình thương nói chung. Chỉ chấm 1 nếu trùng nửa luận điểm đạo đức; chấm 2 nếu truyền đạt đúng cùng một thông điệp cốt lõi.
- Chấm từng tiêu chí riêng, công bằng và nhất quán giữa các cặp. Không tự tính phần trăm."""


# ==============================================================================
# 3. DỊCH VỤ TẠO TIÊU ĐỀ + ĐO TRÙNG
# ==============================================================================
class StoryDiversityService:
    def __init__(self, engine: Any):
        self.engine = engine
        self.root_dir: Path = engine.root_dir
        self.history = sc.StoryHistory(self.root_dir / "lich_su_truyen" / "lich_su_truyen.db")
        self._lock = threading.Lock()
        self.should_stop = False
        self._auto_switched_to_web = False
        self.state: Dict[str, Any] = {"running": False, "task": "", "progress": 0, "message": "Sẵn sàng.", "result": None}

    def reset_runtime_fallback(self) -> None:
        with self._lock:
            self._auto_switched_to_web = False

    # ------------------------------------------------------------- trạng thái
    def get_state(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self.state)

    def _set(self, **kw: Any) -> None:
        with self._lock:
            self.state.update(kw)
        if kw.get("message"):
            log_info("SCRIPT", f"[Chống trùng] {kw['message']}")

    def _start(
        self,
        task: str,
        fn: Callable[[], Any],
        require_chatgpt: bool = True,
        require_nine_router: bool = False,
    ) -> Dict[str, Any]:
        with self._lock:
            if self.state["running"]:
                return {"ok": False, "message": f"Đang chạy: {self.state['task']}. Vui lòng đợi xong."}
            self.should_stop = False
            self.state = {"running": True, "task": task, "progress": 0, "message": f"Bắt đầu: {task}", "result": None}

        def _run() -> None:
            try:
                if require_nine_router:
                    nr.validate_nine_router_ready(self.root_dir)
                if require_chatgpt:
                    # Chỉ bật đủ số Chrome cần dùng (cụm 3 tab/Chrome) thay vì mở hàng loạt Chrome nhàn rỗi
                    from shared import shared_chatgpt_profiles as scp
                    from . import chatgpt_web_client as _cgw_mod

                    if not scp.call_ensure_chatgpt_accounts_for_jobs(_cgw_mod, max_accounts=1, run_hidden=False):
                        time.sleep(8)  # Chrome vừa mở có thể chưa tải xong trang -> kiểm tra lại đúng 1 lần
                        if not scp.call_ensure_chatgpt_accounts_for_jobs(_cgw_mod, max_accounts=1, run_hidden=False):
                            raise RuntimeError(
                                "Chưa có nick ChatGPT nào đăng nhập. Hãy đăng nhập trên cửa sổ Chrome của từng nick rồi chạy lại "
                                "(chưa cấp thẻ nào)."
                            )
                res = fn()
                self._set(running=False, progress=100, result=res, message=f"Xong: {task}.")
            except Exception as exc:  # noqa: BLE001 - phải báo lỗi ra giao diện
                log_error("SCRIPT", f"[Chống trùng] {task} lỗi: {exc}", exc=exc)
                self._set(running=False, result={"error": str(exc)}, message=f"Lỗi: {exc}")

        threading.Thread(target=_run, daemon=True).start()
        return {"ok": True, "message": f"Đã bắt đầu: {task}."}

    def stop(self) -> None:
        self.should_stop = True

    # ----------------------------------------------------------- gọi ChatGPT / 9router
    def _ask_nine_router(self, job: str, prompt: str, parse: Callable[[str], Any], save_to: Optional[Path] = None) -> Any:
        """Gửi lệnh qua API 9router (tự động chọn & xoay model sống) chuyên phục vụ khâu Check Trùng."""
        last: Optional[Exception] = None
        for attempt in range(1, 5):
            if self.should_stop:
                raise RuntimeError("Đã dừng theo yêu cầu người dùng.")
            try:
                out = nr.chat_completion(
                    prompt,
                    root_dir=self.root_dir,
                    should_stop_cb=lambda: self.should_stop,
                )
                if save_to is not None:
                    save_to.parent.mkdir(parents=True, exist_ok=True)
                    save_to.with_name(f"{save_to.stem}_9r_lan{attempt}{save_to.suffix}").write_text(out, encoding="utf-8")
                return parse(out)
            except nr.NineRouterExhaustedError:
                raise
            except nr.NineRouterError as exc:
                last = exc
                msg = str(exc)
                if any(tok in msg for tok in ("Chưa chọn Model", "Chưa cấu hình Model", "HTTP 401", "HTTP 403", "đang tạm hết hạn mức")):
                    raise
            except Exception as exc:  # noqa: BLE001
                if self.should_stop:
                    raise
                last = exc
            log_warn("CLUSTER", f"[9router Check Trùng] {job} lần {attempt} chưa đạt: {last}")
            if attempt < 4:
                time.sleep(2 * attempt)
        raise RuntimeError(f"{job} (9router) thất bại sau 4 lần: {last}")

    def _ask(
        self,
        job: str,
        prompt: str,
        parse: Callable[[str], Any],
        save_to: Optional[Path] = None,
        use_nine_router: bool = False,
    ) -> Any:
        """
        Gửi 1 lệnh trong ĐOẠN CHAT MỚI (hoặc qua API 9router nếu `use_nine_router=True`) và đọc kết quả.
        Tự động nối tiếp sang `5 Nick ChatGPT Web` nếu toàn bộ model 9router tạm hết quota.
        """
        if use_nine_router:
            if self._auto_switched_to_web:
                use_nine_router = False
            else:
                try:
                    return self._ask_nine_router(job, prompt, parse, save_to=save_to)
                except Exception as exc:
                    msg = str(exc)
                    is_exhausted = isinstance(exc, (nr.NineRouterExhaustedError, mr.AllNineRouterModelsExhaustedError)) or (
                        "hết hạn mức" in msg
                    )
                    if is_exhausted and mr.can_auto_fallback_to_chatgpt_web(nr.load_nine_router_config(self.root_dir)):
                        with self._lock:
                            if not self._auto_switched_to_web:
                                self._auto_switched_to_web = True
                                log_warn(
                                    "CLUSTER",
                                    "🔄 Toàn bộ model 9router tạm hết hạn mức -> Tự động nối tiếp sang 5 Nick ChatGPT Web!",
                                )
                        use_nine_router = False
                    else:
                        raise
        from .chatgpt_web_client import AccountRateLimitError, ChatGPTWebSession

        excluded: set = set()
        last: Optional[Exception] = None
        for attempt in range(1, 5):
            if self.should_stop:
                raise RuntimeError("Đã dừng theo yêu cầu người dùng.")
            session = ChatGPTWebSession(project_id=job, exclude_accs=excluded)
            ok = False
            try:
                if not session.open_session_tab():
                    raise RuntimeError(f"Không mở được khung chat trên {session.cfg['label']}.")
                # JSON phải đọc được trọn vẹn nên không cần bắt buộc dấu; dấu giúp nhận bài ngay khi viết xong
                out, _ = send_complete(
                    session, prompt, job, should_stop_cb=lambda: self.should_stop, need_mark=False
                )
                if save_to is not None:
                    save_to.parent.mkdir(parents=True, exist_ok=True)
                    save_to.with_name(f"{save_to.stem}_lan{attempt}{save_to.suffix}").write_text(out, encoding="utf-8")
                res = parse(out)
                ok = True
                return res
            except AccountRateLimitError as exc:
                last = exc
                excluded.add(session.acc_id)
            except Exception as exc:  # noqa: BLE001
                if self.should_stop:
                    raise
                last = exc
            finally:
                session.close_session_tab(keep_open=False)
            if not ok:
                log_warn("SCRIPT", f"[Chống trùng] {job} lần {attempt} chưa được: {last}")
                if len(excluded) >= 5:
                    excluded.clear()
                time.sleep(5 * attempt)
        raise RuntimeError(f"{job} thất bại sau 4 lần: {last}")

    def _parallel(
        self,
        jobs: List[Callable[[], Any]],
        workers: int = 6,
        on_done: Optional[Callable[[int, int, Any], None]] = None,
    ) -> List[Any]:
        if not jobs:
            return []
        total = len(jobs)
        results: List[Any] = [None] * total
        done = 0
        with ThreadPoolExecutor(max_workers=max(1, min(workers, total))) as ex:
            fut_to_idx = {ex.submit(j): idx for idx, j in enumerate(jobs)}
            try:
                for fut in as_completed(fut_to_idx):
                    idx = fut_to_idx[fut]
                    res = fut.result()
                    results[idx] = res
                    done += 1
                    if on_done is not None:
                        try:
                            on_done(done, total, res)
                        except Exception:
                            pass
            except BaseException:
                for f in fut_to_idx:
                    f.cancel()
                raise
        return results

    # ------------------------------------------------------- nhập truyện cũ
    def import_legacy(self) -> int:
        """Nhập tiêu đề + tóm tắt của các truyện cũ (không có thẻ) để truyện mới không trùng lại."""
        rows: Dict[str, Tuple[str, str, str, str]] = {}

        def _add(idea: Any, src: str) -> None:
            if not isinstance(idea, dict) or is_card_idea(idea) or not idea.get("ma_id"):
                return
            mid = str(idea["ma_id"])
            title = str(idea.get("locked_title") or idea.get("draft_title_ja") or "")
            keep = [
                ln for ln in str(idea.get("raw_input_text") or "").splitlines()
                if re.match(r"^(VI|Reveal|Reveal ladder|Evidence)\s*:", ln.strip(), re.IGNORECASE)
            ]
            syn = " ".join([title, *keep]) if keep else f"{title} {idea.get('summary_vi', '')}"
            if title:
                rows[mid] = (mid, title, syn.strip(), src)

        for path in sorted(self.engine.projects_dir.rglob("idea_info.json")):
            try:
                _add(json.loads(path.read_text(encoding="utf-8-sig")), str(path.parent.name))
            except (OSError, ValueError) as exc:
                log_warn("SCRIPT", f"[Chống trùng] Bỏ qua {path}: {exc}")
        for idea in self.engine.load_saved_ideas():
            _add(idea, "saved_ideas")
        return self.history.add_legacy(rows.values())

    # -------------------------------------------------------- tạo tiêu đề
    def generate_async(self, count: int, write_after: bool = False, run_opts: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        count = int(count)
        if not 1 <= count <= 200:
            return {"ok": False, "message": "Mỗi lần tạo từ 1 đến 200 tiêu đề."}
        return self._start(f"Tạo {count} tiêu đề", lambda: self._generate(count, write_after, run_opts or {}))

    def _draft_prompt(self, cards: List[Dict[str, Any]], feedback: Dict[int, Dict[str, Any]]) -> str:
        blocks = []
        for card in cards:
            txt = sc.render_card(card, with_title_style=True)
            fb = feedback.get(card["card_id"])
            if fb:
                txt += (
                    "\n>>> BẢN TRƯỚC BỊ LOẠI. Giữ nguyên thẻ, viết lại câu chuyện và tiêu đề để sửa các lỗi:\n"
                    + "\n".join(f"- {e}" for e in fb["errors"])
                    + "\nBản trước: " + json.dumps(fb["item"], ensure_ascii=False)
                )
            blocks.append(txt)
        joined = "\n\n".join(blocks)
        return f"""{_skill_text(TITLE_SKILL)}

========== CÁC THẺ TRUYỆN ĐÃ ĐƯỢC CODE CẤP ({len(cards)} thẻ)
{joined}

========== THỰC HIỆN NGAY
Làm bước 2, 3 và 4 của skill cho từng thẻ. Không chạy code, không dùng công cụ, không tạo file, không hỏi lại.
Các câu chuyện trong cùng lần trả lời cũng phải khác nhau rõ rệt.
Chỉ trả về khối JSON theo mục 9, gồm đúng {len(cards)} phần tử."""

    def _draft_batch(self, run_dir: Path, cards: List[Dict[str, Any]], feedback: Dict[int, Dict[str, Any]], tag: str) -> Dict[int, Dict[str, Any]]:
        want = {c["ma_id"]: c["card_id"] for c in cards}

        def _parse(out: str) -> Dict[int, Dict[str, Any]]:
            arr = extract_json(
                out, lambda o: isinstance(o, list) and o and all(isinstance(x, dict) and x.get("ma_id") for x in o)
            )
            res = {want[x["ma_id"]]: x for x in arr if x["ma_id"] in want}
            if len(res) != len(want):
                raise ValueError(f"Thiếu thẻ trong câu trả lời: {sorted(set(want) - {x['ma_id'] for x in arr})}")
            return res

        job = f"TIEUDE_{cards[0]['ma_id']}_{tag}"
        return self._ask(job, self._draft_prompt(cards, feedback), _parse, run_dir / f"{job}.txt")

    def _neighbors(
        self,
        card_id: int,
        item: Dict[str, Any],
        docs: List[Dict[str, str]],
        peer_keys: Optional[List[str]] = None,
        pool_version: Optional[str] = None,
    ) -> List[Dict[str, str]]:
        """
        Đưa toàn bộ các bài cùng đợt (`peer_keys`, nếu <= 25 bài) + tối đa 6 truyện lịch sử gần nhất
        theo nội dung chữ + 4 truyện cùng phiên bản kho trùng nhiều yếu tố thẻ nhất.
        """
        by_key = {d["key"]: d for d in docs}
        near: List[str] = []
        if peer_keys and len(peer_keys) <= 25:
            for pk in peer_keys:
                if pk in by_key and pk not in near:
                    near.append(pk)
        sim_hist = [
            k
            for k, _ in sc.rank_similar(
                f"{item.get('title_ja', '')} {sc.synopsis_text(item)}",
                [(d["key"], d["title"] + " " + d["synopsis"]) for d in docs],
                6,
            )
        ]
        for k in sim_hist:
            if k not in near:
                near.append(k)
        cur_ver = pool_version or sc.get_pool().version
        shared = sorted(
            (
                (
                    sc.card_overlap_pct(
                        card_id,
                        int(k[1:]),
                        ver_a=cur_ver,
                        ver_b=(by_key[k].get("pool_version") or cur_ver),
                    ),
                    k,
                )
                for k in by_key
                if re.fullmatch(r"S\d{5}", k)
            ),
            reverse=True,
        )
        added_shared = 0
        for pct, k in shared:
            if pct > 0 and k not in near and added_shared < 4:
                near.append(k)
                added_shared += 1
        return [by_key[k] for k in near]

    def _judge_item(self, run_dir: Path, card: Dict[str, Any], item: Dict[str, Any], near: List[Dict[str, str]], tag: str) -> Dict[str, Any]:
        others = "\n\n".join(f"[{d['key']}] {d['title']}\n{d['synopsis'][:1800]}" for d in near)
        no_secret_note = (
            "\n- Lưu ý QUAN TRỌNG: Thẻ này KHÔNG có bí mật quá khứ (`has_secret=false`). Nếu tóm tắt tự bịa ra án oan, bí mật che giấu nhiều năm hay vạch mặt trước đám đông -> bắt buộc ghi `khuon_cu: 1`."
            if not card.get("has_secret", True)
            else ""
        )
        prompt = f"""Bạn là người kiểm tra độc lập. Không viết lại, không dùng Python, không dùng công cụ.

========== TRUYỆN MỚI {card['ma_id']}
Tiêu đề: {item['title_ja']}
Nhân vật: {item.get('nhan_vat', '')}
{sc.synopsis_text(item)}

========== {sc.render_card(card)}

========== CÁC TRUYỆN ĐỂ SO SÁNH
{others}

========== VIỆC 1: TÓM TẮT CÓ ĐÚNG THẺ KHÔNG (chỉ A01–A12)
1 = thể hiện đúng bản chất và mức độ bằng sự kiện cụ thể. 0 = thiếu, chỉ nhắc tên, bị làm nhẹ hoặc thay bằng ý khác. Nghi ngờ thì chấm 0.
- Kiểm tra riêng `A12` (Thông điệp): nếu tóm tắt bị trôi về thông điệp quen tay ("che giấu sai lầm là sai", "yêu thương không phải kiểm soát") không khớp A12 của thẻ -> chấm `A12 = 0`.
- Kiểm tra khuôn cũ (`khuon_cu`): đặt `1` nếu sự thật lộ nhờ tra cứu giấy tờ/sổ sách, hoặc tự thêm xin lỗi/làm hòa trái A03.{no_secret_note}

========== VIỆC 2: SO TRUYỆN MỚI VỚI TỪNG TRUYỆN CÒN LẠI
{_dims_text()}
{_SCORING_RULES}

Chỉ trả về JSON:
{{"dung_the": {{"A01": 0 hoặc 1, "...": "...", "A12": 0 hoặc 1}}, "khuon_cu": 0 hoặc 1, "loi": ["A..: lý do cho yếu tố chấm 0 hoặc khuôn cũ"], "so_sanh": [{{"ma": "mã truyện", "D1": 0, "D2": 0, "D3": 0, "D4": 0, "D5": 0, "D6": 0, "D7": 0, "D8": 0, "D9": 0, "D10": 0, "giong": "điểm giống nhau nếu có"}}]}}
Mảng so_sanh phải có đủ {len(near)} truyện."""

        def _parse(out: str) -> Dict[str, Any]:
            obj = extract_json(out, lambda o: isinstance(o, dict) and "dung_the" in o and "so_sanh" in o)
            marks = {f"A{i:02d}": obj["dung_the"].get(f"A{i:02d}") for i in range(1, 13)}
            # A13–A18 là cách kể, chưa thể hiện trong tóm tắt -> kiểm tra ở dàn ý và kịch bản
            pct = sc.adherence_pct(
                {**marks, **{f"A{i:02d}": 1 for i in range(13, 19)}},
                pool_version=card.get("pool_version"),
            )
            got = {str(x.get("ma")): x for x in obj["so_sanh"] if isinstance(x, dict)}
            overlaps = {}
            for d in near:
                if d["key"] not in got:
                    raise ValueError(f"Thiếu điểm so với {d['key']}")
                overlaps[d["key"]] = {
                    "pct": sc.content_overlap_pct(got[d["key"]]), "giong": str(got[d["key"]].get("giong", ""))[:300]
                }
            return {
                "dung_the_pct": pct,
                "khuon_cu": int(bool(obj.get("khuon_cu"))),
                "sai": [k for k, v in marks.items() if v == 0],
                "loi": [str(x) for x in (obj.get("loi") or [])],
                "trung": overlaps,
            }

        job = f"KIEMTRA_{card['ma_id']}_{tag}"
        return self._ask(job, prompt, _parse, run_dir / f"{job}.txt")

    def _generate(self, count: int, write_after: bool, run_opts: Dict[str, Any]) -> Dict[str, Any]:
        legacy_added = self.import_legacy()
        run_dir = self.root_dir / "lich_su_truyen" / "phien_tao_tieu_de" / time.strftime("%Y%m%d_%H%M%S")
        run_dir.mkdir(parents=True, exist_ok=True)
        accepted: List[str] = []
        rejected: Dict[str, str] = {}
        while len(accepted) < count and not self.should_stop:
            need = count - len(accepted)
            ids = self.history.interrupted("app")[:need]
            for cid in ids:
                self.history.log(cid, "TIEP_TUC", "Làm tiếp thẻ bị gián đoạn vì lỗi kỹ thuật")
            if len(ids) < need:
                ids += self.history.reserve(need - len(ids), owner="app")
            self._set(
                message=f"Đã cấp thẻ {ids[0]}–{ids[-1]} (truyện cũ mới nhập: {legacy_added}). ChatGPT đang viết tóm tắt và tiêu đề...",
                progress=int(100 * len(accepted) / count),
            )
            cards = {cid: sc.make_card(cid) for cid in ids}
            pending = list(ids)
            drafts: Dict[int, Dict[str, Any]] = {}
            feedback: Dict[int, Dict[str, Any]] = {}
            for rnd in range(MAX_TITLE_REWRITES + 1):
                if not pending or self.should_stop:
                    break
                tag = f"V{rnd + 1}"
                batches = [pending[i : i + TITLE_BATCH_SIZE] for i in range(0, len(pending), TITLE_BATCH_SIZE)]
                for res in self._parallel(
                    [lambda b=b: self._draft_batch(run_dir, [cards[c] for c in b], feedback, tag) for b in batches]
                ):
                    drafts.update(res)

                base_docs = self.history.compare_docs()
                to_judge: List[int] = []
                errors: Dict[int, List[str]] = {}
                for cid in pending:
                    item = drafts[cid]
                    if item.get("trang_thai") == "KHONG_KHA_THI":
                        reason = f"Thẻ không khả thi: {item.get('ly_do', '')}"
                        self.history.reject(cid, reason)
                        rejected[cards[cid]["ma_id"]] = reason
                        continue
                    errs = sc.validate_item(item, cards[cid])
                    # Chỉ so với truyện đã lưu và bản nháp có mã NHỎ hơn để một cặp chỉ có một bên phải sửa
                    peers = [
                        {
                            "key": cards[o]["ma_id"],
                            "title": str(drafts[o].get("title_ja", "")),
                            "synopsis": sc.synopsis_text(drafts[o]),
                            "pool_version": cards[o].get("pool_version", ""),
                        }
                        for o in pending if o < cid and drafts[o].get("trang_thai") != "KHONG_KHA_THI"
                    ]
                    # Gom thêm các bài đã được duyệt trong các vòng trước của chính đợt này để Cổng 1 kiểm chéo đủ
                    accepted_peers = [
                        d for d in base_docs if d["key"] in accepted
                    ]
                    peer_keys = [p["key"] for p in peers] + [p["key"] for p in accepted_peers]
                    docs = base_docs + peers
                    dup, key, sim = sc.check_title_duplicate(str(item.get("title_ja", "")), docs)
                    if dup:
                        errs.append(f"Tiêu đề quá giống {key} ({sim:.0%}).")
                    if errs:
                        errors[cid] = errs
                    else:
                        item["_near"] = self._neighbors(
                            cid, item, docs, peer_keys=peer_keys, pool_version=cards[cid].get("pool_version")
                        )
                        item["_title_sim"] = round(sim, 3)
                        to_judge.append(cid)
                self._set(message=f"Vòng {rnd + 1}: đang kiểm tra đúng thẻ và so trùng {len(to_judge)} truyện...")
                judged = self._parallel(
                    [lambda c=c: self._judge_item(run_dir, cards[c], drafts[c], drafts[c]["_near"], tag) for c in to_judge]
                )
                for cid, res in zip(to_judge, judged):
                    errs = []
                    if res["dung_the_pct"] < sc.MIN_CARD_ADHERENCE_PCT:
                        errs.append(f"Chỉ đúng thẻ {res['dung_the_pct']:.0f}%, sai {', '.join(res['sai'])}. " + " | ".join(res["loi"]))
                    if res.get("khuon_cu"):
                        errs.append("Rơi về khuôn cũ / tự bịa bí mật trái thẻ: " + " | ".join(res["loi"]))
                    for key, ov in res["trung"].items():
                        if ov["pct"] > sc.MAX_SYNOPSIS_OVERLAP_PCT:
                            errs.append(
                                f"Trùng tóm tắt {ov['pct']:.0f}% với {key} (giới hạn {sc.MAX_SYNOPSIS_OVERLAP_PCT:.0f}%): {ov['giong']}"
                            )
                    if errs:
                        errors[cid] = errs
                        continue
                    item = {k: v for k, v in drafts[cid].items() if not k.startswith("_")}
                    worst = max(res["trung"].items(), key=lambda x: x[1]["pct"], default=("", {"pct": 0}))
                    check = {
                        "dung_the_pct": res["dung_the_pct"], "trung_cao_nhat_pct": worst[1]["pct"],
                        "gan_nhat": worst[0], "so_truyen_da_so": len(res["trung"]),
                        "giong_tieu_de": drafts[cid]["_title_sim"], "so_lan_viet": rnd + 1,
                    }
                    self.history.accept(cid, item, check)
                    self.engine.add_or_update_ideas_bulk_from_raw(export_block(item, cards[cid]))
                    accepted.append(cards[cid]["ma_id"])
                pending = [c for c in pending if c in errors]
                for cid in pending:
                    feedback[cid] = {
                        "errors": errors[cid],
                        "item": {k: v for k, v in drafts[cid].items() if not k.startswith("_")},
                    }
                    self.history.log(cid, f"LOAI_VONG_{rnd + 1}", " | ".join(errors[cid]))
                self._set(
                    message=f"Vòng {rnd + 1}: đạt {len(accepted)}/{count}, cần viết lại {len(pending)}.",
                    progress=int(100 * len(accepted) / count),
                )
            for cid in pending:
                reason = "Không đạt sau các lần viết lại: " + " | ".join(feedback.get(cid, {}).get("errors", []))
                self.history.reject(cid, reason)
                rejected[cards[cid]["ma_id"]] = reason
        if self.should_stop and len(accepted) < count:
            self._set(message=f"Đã dừng. Có {len(accepted)}/{count} tiêu đề đạt.")
        accepted.sort()
        cong1_report: Optional[Dict[str, Any]] = None
        cong1_dat = True
        if len(accepted) >= 2 and not self.should_stop:
            has_nr = bool(nr.load_nine_router_config(self.root_dir).get("model"))
            cong1_report = self._measure_synopses(
                accepted,
                f"tom_tat_{time.strftime('%Y%m%d_%H%M%S')}",
                use_nine_router=has_nr,
            )
            cong1_dat = bool(cong1_report.get("dat"))
        result: Dict[str, Any] = {
            "accepted": accepted,
            "rejected": rejected,
            "folder": str(run_dir),
            "legacy_added": legacy_added,
            "cong_1_dat": cong1_dat,
            "cong_1_tom_tat": cong1_report,
        }
        (run_dir / "ket_qua.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        if write_after and accepted and not self.should_stop:
            if not cong1_dat:
                self._set(
                    message=(
                        f"⚠️ DỪNG TỰ ĐỘNG VIẾT KỊCH BẢN: Cổng 1 (Tóm tắt <= {sc.MAX_SYNOPSIS_OVERLAP_PCT:.0f}%) CHƯA ĐẠT "
                        f"(cao nhất {cong1_report['trung_noi_dung_cao_nhat_pct']}%, vượt ngưỡng {cong1_report['so_cap_vuot_nguong']} cặp)."
                    )
                )
            else:
                result["run"] = self.engine.start_run_ideas_async(ma_ids=accepted, **run_opts)
        return result

    # ------------------------------------------------------ đo trùng tóm tắt & kịch bản
    def measure_synopses_async(self, ma_ids: List[str], label: str = "") -> Dict[str, Any]:
        """Cổng 1: Đo chéo toàn bộ các cặp tóm tắt trước khi cho viết kịch bản (ngưỡng <= 35%) bằng 9router."""
        ids = list(dict.fromkeys(str(x).strip() for x in ma_ids if str(x).strip()))
        if not 2 <= len(ids) <= 60:
            return {"ok": False, "message": "Chọn từ 2 đến 60 tiêu đề/tóm tắt để đo."}
        safe = re.sub(r"[^A-Za-z0-9_\-]", "_", label or f"tom_tat_{time.strftime('%Y%m%d_%H%M%S')}")
        return self._start(
            f"Đo trùng {len(ids)} tóm tắt (9router <= {sc.MAX_SYNOPSIS_OVERLAP_PCT:.0f}%)",
            lambda: self._measure_synopses(ids, safe, use_nine_router=True),
            require_chatgpt=False,
            require_nine_router=True,
        )

    def measure_async(self, ma_ids: List[str], label: str = "") -> Dict[str, Any]:
        ids = list(dict.fromkeys(str(x).strip() for x in ma_ids if str(x).strip()))
        if not 2 <= len(ids) <= 60:
            return {"ok": False, "message": "Chọn từ 2 đến 60 kịch bản để đo."}
        safe = re.sub(r"[^A-Za-z0-9_\-]", "_", label or time.strftime("%Y%m%d_%H%M%S"))
        return self._start(
            f"Đo trùng {len(ids)} kịch bản (9router)",
            lambda: self._measure(ids, safe),
            require_chatgpt=False,
            require_nine_router=True,
        )

    def _fingerprint(
        self,
        ma_id: str,
        text: str,
        use_nine_router: bool = True,
        force: bool = False,
    ) -> Dict[str, str]:
        """Đọc kịch bản mà KHÔNG biết thẻ, tiêu đề hay tóm tắt -> mô tả nội dung theo 10 tiêu chí."""
        path = self.engine.projects_dir / ma_id / FINGERPRINT_FILE
        sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if not force and path.exists():
            try:
                old = json.loads(path.read_text(encoding="utf-8"))
                if old.get("sha256") == sha and isinstance(old.get("noi_dung"), dict):
                    return old["noi_dung"]
            except Exception:
                pass
        keys = ", ".join(f'"{c}": "..."' for c, _, _ in sc.CONTENT_DIMS)
        prompt = f"""Đọc TOÀN BỘ kịch bản tiếng Nhật dưới đây và mô tả nội dung thật sự có trong truyện bằng tiếng Việt.
Không dùng Python hoặc công cụ. Không đánh giá hay hay dở. Không dùng tên riêng; gọi nhân vật theo vai trò.
TUYỆT ĐỐI CẤM tóm tắt chung chung sáo rỗng (phải ghi rõ hành động thật, âm mưu thật, cơ chế lật kèo, vật chứng và kết cục cụ thể).
Mỗi mục viết 1–3 câu thật cụ thể (riêng D3 viết 8–12 bước nhân quả ngắn, từ đầu đến cuối truyện) và bổ sung thêm mục "XƯƠNG_SỐNG" (~100–120 chữ tóm tắt xuyên suốt cốt lõi):
{_dims_text()}
- XƯƠNG_SỐNG: Hoàn cảnh thật -> âm mưu/xung đột -> bước ngoặt -> chứng cứ lật kèo -> hậu quả kẻ xấu.

Chỉ trả về JSON: {{"XƯƠNG_SỐNG": "...", {keys}}}

========== KỊCH BẢN
{text}"""

        def _parse(out: str) -> Dict[str, str]:
            def _flat(v: Any) -> str:
                return " → ".join(str(x) for x in v) if isinstance(v, list) else str(v or "")

            obj = extract_json(out, lambda o: isinstance(o, dict) and all(c in o for c, _, _ in sc.CONTENT_DIMS))
            res = {c: _flat(obj[c]).strip() for c, _, _ in sc.CONTENT_DIMS}
            short = [c for c, v in res.items() if len(v) < 5]
            if short:
                raise ValueError(f"Mô tả quá ngắn: {short}")
            spine = _flat(obj.get("XƯƠNG_SỐNG") or obj.get("core_spine") or "").strip()
            res["XƯƠNG_SỐNG"] = spine or df.extract_core_spine(res)
            return res

        res = self._ask(f"DOCMU_{ma_id}", prompt, _parse, use_nine_router=use_nine_router)
        meta: Dict[str, Any] = {"sha256": sha, "noi_dung": res}
        if use_nine_router:
            cfg = nr.load_nine_router_config(self.root_dir)
            meta["provider"] = "9router"
            meta["model"] = cfg.get("model", "")
        else:
            meta["provider"] = "chatgpt_web"
        path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return res

    def _judge_blocks(
        self,
        anchor: str,
        others: List[str],
        blocks_by_id: Dict[str, str],
        tag: str,
        out_dir: Path,
        kind_label: str = "TRUYỆN",
        use_nine_router: bool = True,
        details_out: Optional[Dict[Tuple[str, str], Dict[str, Any]]] = None,
    ) -> Dict[Tuple[str, str], float]:
        blocks = "\n\n".join(f"[{kind_label} {i + 1}]\n{blocks_by_id[m]}" for i, m in enumerate(others))
        prompt = f"""Bạn là người chấm mức trùng nội dung giữa các câu chuyện. Không dùng Python hoặc công cụ.

========== {kind_label} GỐC
{blocks_by_id[anchor]}

========== CÁC {kind_label} ĐỂ SO VỚI {kind_label} GỐC
{blocks}

========== TIÊU CHÍ
{_dims_text()}
{_SCORING_RULES}

Chỉ trả về JSON là mảng có đúng {len(others)} phần tử, "so" từ 1 đến {len(others)}:
[{{"so": 1, "D1": 0, "D2": 0, "D3": 0, "D4": 0, "D5": 0, "D6": 0, "D7": 0, "D8": 0, "D9": 0, "D10": 0}}]"""

        def _parse(out: str) -> Dict[Tuple[str, str], float]:
            arr = extract_json(out, lambda o: isinstance(o, list) and o and all(isinstance(x, dict) and "so" in x for x in o))
            got = {x["so"]: x for x in arr}
            res = {}
            for i, m in enumerate(others, 1):
                if i not in got:
                    raise ValueError(f"Thiếu điểm {kind_label.lower()} {i}")
                row_scores = got[i]
                pct = sc.content_overlap_pct(row_scores)
                pair = tuple(sorted((anchor, m)))
                res[pair] = pct
                if details_out is not None:
                    details_out[pair] = {
                        "pct": pct,
                        "core_pct": df.compute_core_overlap_pct(row_scores, sc.CONTENT_DIMS),
                        "dims": {c: row_scores.get(c) for c, _, _ in sc.CONTENT_DIMS},
                    }
            return res

        job = f"SOCAP_{anchor}_{tag}"
        return self._ask(job, prompt, _parse, out_dir / f"{job}.txt", use_nine_router=use_nine_router)

    def _judge_pairs(
        self,
        anchor: str,
        others: List[str],
        fps: Dict[str, Dict[str, str]],
        tag: str,
        out_dir: Path,
        use_nine_router: bool = True,
    ) -> Dict[Tuple[str, str], float]:
        formatted = {
            m: (
                (f"  XƯƠNG_SỐNG: {df.extract_core_spine(fps[m])}\n" if df.extract_core_spine(fps[m]) else "")
                + "\n".join(f"  {c}: {fps[m].get(c, '')}" for c, _, _ in sc.CONTENT_DIMS)
            )
            for m in [anchor, *others]
        }
        return self._judge_blocks(
            anchor, others, formatted, tag, out_dir, kind_label="TRUYỆN", use_nine_router=use_nine_router
        )

    def _run_pair_matrix(
        self,
        ids: List[str],
        blocks_by_id: Dict[str, str],
        out_dir: Path,
        recheck_from: float,
        kind_label: str = "TRUYỆN",
        use_nine_router: bool = True,
        batch_size: Optional[int] = None,
    ) -> Tuple[Dict[Tuple[str, str], float], Dict[Tuple[str, str], float], Dict[Tuple[str, str], float]]:
        """Hàm dùng chung cho cả đo cặp Tóm tắt (Cổng 1) và đo cặp Kịch bản (Cổng 2)."""
        cfg_nr = nr.load_nine_router_config(self.root_dir)
        workers = int(cfg_nr.get("workers") or 4) if use_nine_router else 5
        eff_batch = max(2, int(batch_size or cfg_nr.get("batch_size") or PAIR_BATCH_SIZE))
        jobs = []
        for i, anchor in enumerate(ids):
            rest = ids[i + 1 :]
            for k in range(0, len(rest), eff_batch):
                chunk = rest[k : k + eff_batch]
                jobs.append(
                    lambda a=anchor, c=chunk, t=f"1_{k}": self._judge_blocks(
                        a, c, blocks_by_id, t, out_dir, kind_label=kind_label, use_nine_router=use_nine_router
                    )
                )
        engine_lbl = "9router Antigravity" if use_nine_router else "ChatGPT"
        self._set(message=f"Đang so từng cặp bằng {engine_lbl} ({len(ids) * (len(ids) - 1) // 2} cặp)...", progress=45)
        first: Dict[Tuple[str, str], float] = {}
        for res in self._parallel(jobs, workers):
            first.update(res)

        high = [p for p, v in first.items() if v >= recheck_from]
        self._set(message=f"Chấm lại {len(high)} cặp từ {recheck_from:.0f}% trở lên...", progress=80)
        second: Dict[Tuple[str, str], float] = {}
        for res in self._parallel(
            [
                lambda p=p: self._judge_blocks(
                    p[1], [p[0]], blocks_by_id, f"2_{p[0]}", out_dir, kind_label=kind_label, use_nine_router=use_nine_router
                )
                for p in high
            ],
            workers,
        ):
            second.update(res)
        final = {p: max(v, second.get(p, v)) for p, v in first.items()}
        return first, second, final

    def _measure_synopses(
        self,
        ids: List[str],
        label: str,
        use_nine_router: bool = True,
    ) -> Dict[str, Any]:
        """Đo chéo N tóm tắt theo cặp ở Cổng 1 (ngưỡng <= MAX_SYNOPSIS_OVERLAP_PCT = 35%)."""
        blocks: Dict[str, str] = {}
        missing: List[str] = []
        ideas_map = {i.get("ma_id"): i for i in self.engine.load_saved_ideas()}
        for mid in ids:
            row = self.history.get(mid)
            if row and (row.get("synopsis") or "").strip():
                blocks[mid] = f"Tiêu đề: {row.get('title_ja', '')}\n{row['synopsis']}"
            elif mid in ideas_map and ideas_map[mid].get("story_synopsis"):
                blocks[mid] = f"Tiêu đề: {ideas_map[mid].get('draft_title_ja', '')}\n{_synopsis_block(ideas_map[mid])}"
            else:
                missing.append(mid)
        if missing:
            raise RuntimeError("Chưa có tóm tắt cho mã: " + ", ".join(missing))
        out_dir = self.root_dir / "lich_su_truyen" / "bao_cao_trung" / label
        out_dir.mkdir(parents=True, exist_ok=True)
        self._set(message=f"Cổng 1: đang đo chéo {len(ids)} tóm tắt...", progress=15)
        first, second, final = self._run_pair_matrix(
            ids,
            blocks,
            out_dir,
            recheck_from=SYNOPSIS_RECHECK_FROM_PCT,
            kind_label="TÓM TẮT",
            use_nine_router=use_nine_router,
        )
        ranked = sorted(final.items(), key=lambda x: -x[1])
        vals = [v for _, v in ranked]
        over = [(p, v) for p, v in ranked if v > sc.MAX_SYNOPSIS_OVERLAP_PCT]
        report = {
            "loai": "cong_1_tom_tat",
            "nhan": label,
            "so_tom_tat": len(ids),
            "so_cap": len(final),
            "nguong_pct": sc.MAX_SYNOPSIS_OVERLAP_PCT,
            "dat": not over,
            "trung_noi_dung_cao_nhat_pct": vals[0],
            "trung_noi_dung_trung_binh_pct": round(sum(vals) / len(vals), 1),
            "so_cap_vuot_nguong": len(over),
            "so_cap_cham_lai": len(second),
            "cap_giong_nhat": [
                {"cap": list(p), "pct": v, "lan_1": first[p], "lan_2": second.get(p)} for p, v in ranked[:20]
            ],
            "tat_ca_cap": {f"{a}|{b}": v for (a, b), v in sorted(final.items())},
        }
        (out_dir / "bao_cao.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return {k: v for k, v in report.items() if k != "tat_ca_cap"} | {"folder": str(out_dir)}

    def _verify_missing_cards(self, ids: List[str]) -> None:
        """Kịch bản có thẻ nhưng chưa có kết quả chấm thẻ -> chạy Chấm mù 2 bước độc lập."""
        from .adas_script_engine import pure_char_count

        ideas = {i.get("ma_id"): i for i in self.engine.load_saved_ideas()}

        def _one(mid: str) -> None:
            proj = self.engine.projects_dir / mid
            text = (proj / "script_clean.txt").read_text(encoding="utf-8", errors="ignore")
            total = pure_char_count(text)
            p1 = build_step5_blind_extract_prompt(mid, (0, 0, 0, total), (text, "(đã gộp trong PART A ở trên)", "(đã gộp trong PART A ở trên)"))
            extract_raw = self._ask(f"KIEMTHE_DOCMU_{mid}", p1, lambda out: out)
            extracted = parse_blind_extract(extract_raw)
            p2 = build_step5_blind_compare_prompt(ideas[mid], extracted)
            pool_ver = ideas[mid].get("story_pool_version") or None

            def _parse(out: str) -> str:
                parse_card_marks(out, pool_version=pool_ver)
                return out

            report = self._ask(f"KIEMTHE_SO_{mid}", p2, _parse)
            full_report = (
                "=== BƯỚC 5.1 (ĐỌC MÙ KHÔNG THẤY THẺ) ===\n"
                + extract_raw
                + "\n\n=== BƯỚC 5.2 (ĐỐI CHIẾU THẺ) ===\n"
                + report
            )
            (proj / "step5_audit_report.txt").write_text(full_report, encoding="utf-8")
            self.engine._save_card_check(mid, proj, report, pool_version=pool_ver)

        todo = [
            m for m in ids
            if is_card_idea(ideas.get(m)) and not (self.engine.projects_dir / m / CARD_CHECK_FILE).exists()
        ]
        if todo:
            from shared import shared_chatgpt_profiles as scp
            from . import chatgpt_web_client as _cgw_mod

            if not scp.call_ensure_chatgpt_accounts_for_jobs(_cgw_mod, needed_jobs=len(todo), run_hidden=False):
                time.sleep(8)
                if not scp.call_ensure_chatgpt_accounts_for_jobs(_cgw_mod, needed_jobs=len(todo), run_hidden=False):
                    raise RuntimeError("Có kịch bản Thẻ truyện chưa chấm STEP 5 trên ChatGPT. Hãy mở Chrome đăng nhập nick ChatGPT hoặc chấm STEP 5 trước.")
            self._parallel([lambda m=m: _one(m) for m in todo])

    def _measure(self, ids: List[str], label: str) -> Dict[str, Any]:
        texts: Dict[str, str] = {}
        missing: List[str] = []
        for mid in ids:
            path = self.engine.projects_dir / mid / "script_clean.txt"
            if path.exists():
                texts[mid] = path.read_text(encoding="utf-8", errors="ignore")
            else:
                missing.append(mid)
        if missing:
            raise RuntimeError("Chưa có kịch bản: " + ", ".join(missing))
        out_dir = self.root_dir / "lich_su_truyen" / "bao_cao_trung" / label
        out_dir.mkdir(parents=True, exist_ok=True)

        self._verify_missing_cards(ids)
        nr_workers = nr.load_nine_router_config(self.root_dir)["workers"]
        self._set(message=f"Đang đọc mù độc lập {len(ids)} kịch bản qua 9router Antigravity...", progress=5)
        fps = dict(
            zip(
                ids,
                self._parallel([lambda m=m: self._fingerprint(m, texts[m], use_nine_router=True) for m in ids], nr_workers),
            )
        )
        formatted = {
            m: "\n".join(f"  {c}: {fps[m][c]}" for c, _, _ in sc.CONTENT_DIMS)
            for m in ids
        }
        first, second, final = self._run_pair_matrix(
            ids, formatted, out_dir, recheck_from=RECHECK_FROM_PCT, kind_label="TRUYỆN", use_nine_router=True
        )

        grams = {m: sc._char_grams(t, 8) for m, t in texts.items()}
        verb = {
            (a, b): 100 * len(grams[a] & grams[b]) / max(1, min(len(grams[a]), len(grams[b])))
            for i, a in enumerate(ids) for b in ids[i + 1 :]
        }
        styles = {m: style_report(t) for m, t in texts.items()}
        cards: Dict[str, Any] = {}
        for m in ids:
            path = self.engine.projects_dir / m / CARD_CHECK_FILE
            if path.exists():
                cards[m] = json.loads(path.read_text(encoding="utf-8"))
        ranked = sorted(final.items(), key=lambda x: -x[1])
        vals = [v for _, v in ranked]
        over = [(p, v) for p, v in ranked if v > sc.MAX_OVERLAP_PCT]
        report = {
            "nhan": label,
            "so_kich_ban": len(ids),
            "so_cap": len(final),
            "nguong_pct": sc.MAX_OVERLAP_PCT,
            "dat": not over,
            "trung_noi_dung_cao_nhat_pct": vals[0],
            "trung_noi_dung_trung_binh_pct": round(sum(vals) / len(vals), 1),
            "so_cap_vuot_nguong": len(over),
            "so_cap_cham_lai": len(second),
            "trung_nguyen_van_cao_nhat_pct": round(max(verb.values()), 2),
            "cap_giong_nhat": [
                {"cap": list(p), "pct": v, "lan_1": first[p], "lan_2": second.get(p)} for p, v in ranked[:20]
            ],
            "tat_ca_cap": {f"{a}|{b}": v for (a, b), v in sorted(final.items())},
            "dung_the_pct": {m: c.get("dung_the_pct") for m, c in cards.items()},
            "loi_viet": styles,
        }
        (out_dir / "bao_cao.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return {k: v for k, v in report.items() if k not in ("tat_ca_cap", "loi_viet")} | {"folder": str(out_dir)}
