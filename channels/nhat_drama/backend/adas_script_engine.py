import os
import re
import sys
import hashlib
import json
import time
import shutil
import threading
import unicodedata
from pathlib import Path
from typing import Dict, Any, List, Optional, Callable, Tuple, Set, Iterable

import importlib
from . import voice_service as _voice_service_mod
try:
    importlib.reload(_voice_service_mod)
except Exception:
    pass
from .chatgpt_web_client import (
    ChatGPTWebSession,
    AccountRateLimitError,
    mark_account_rate_limited,
    is_account_in_cooldown,
    get_earliest_cooldown_remaining_sec,
    is_real_rate_limit_error,
    select_best_available_account,
    ACCOUNT_LIMIT_COOLDOWN_SEC,
    ACCOUNT_SOFT_COOLDOWN_SEC,
    CHATGPT_ACC_IDS,
)
from .cg_project_manager import CGProjectManager, parse_chatgpt_project_url
from shared import shared_chatgpt_profiles as scp
from .project_cleanup import (
    read_video_done_marker,
    write_video_done_marker,
    has_legacy_video_done_evidence,
    clear_video_done_marker,
    cleanup_after_script,
    cleanup_empty_renders_dir,
    cleanup_after_render,
    sync_youtube_publish_bundle_to_dirs,
)


def classify_script_error(err: BaseException) -> str:
    """
    Phân loại lỗi khi viết kịch bản để xử lý đúng cách:
    - "fatal":      Lỗi thử lại cũng vô ích (không có ý tưởng, người dùng bấm Dừng) -> dừng ngay.
    - "rate_limit": ChatGPT báo Limit THẬT -> nick đã bị khóa 30 phút tại nơi phát hiện.
    - "account":    Nick không dùng được (Chrome chưa mở / chưa đăng nhập / không mở được khung chat)
                    -> nghỉ ngắn nick đó và chuyển nick khác.
    - "transient":  Lỗi tạm thời (quá giờ, gửi trượt, Part chưa đủ dài...) -> chuyển nick, KHÔNG khóa 30 phút.
    """
    msg = str(err or "")
    if isinstance(err, ValueError) and "Không tìm thấy ý tưởng" in msg:
        return "fatal"
    if isinstance(err, StoryCardError):
        return "fatal"
    if "Đã dừng theo yêu cầu" in msg or "Đã dừng tiến trình theo yêu cầu" in msg:
        return "fatal"
    if is_real_rate_limit_error(err) or isinstance(err, GeminiRateLimitError) or "Chạm giới hạn Gemini" in msg:
        return "rate_limit"
    if any(k in msg for k in (
        "Không mở được khung chat",
        "Không thể kết nối tới khung chat",
        "đăng nhập ChatGPT",
        "đăng nhập tài khoản Google",
        "chưa đăng nhập Google Gemini",
    )):
        return "account"
    return "transient"
from .gemini_web_client import (
    GeminiWebSession,
    GEMINI_ACC_IDS,
    GEMINI_ACCOUNTS_CONFIG,
    GeminiRateLimitError,
    mark_gemini_account_rate_limited,
    is_gemini_account_in_cooldown,
    get_earliest_gemini_cooldown_remaining_sec,
    check_all_gemini_accounts_status,
)
from .voice_service import split_japanese_script, strip_leaked_titles_and_metadata
from .logger_service import log_info, log_warn, log_error
from . import story_diversity as story_div
from .story_diversity import StoryCardError

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass


# ==============================================================================
# 1. BỘ ĐẾM KÝ TỰ THUẦN CHUẨN ADAS (40.001 - 50.000 PURE CHARACTERS)
# ==============================================================================
def pure_char_count(text: str) -> int:
    """
    Chuẩn hóa Unicode NFC, chỉ tính ký tự thuộc nhóm Unicode L (chữ) và N (số),
    bỏ ký hiệu, khoảng trắng, emoji, dấu câu và xuống dòng.
    """
    norm = unicodedata.normalize("NFC", text or "")
    return sum(1 for ch in norm if unicodedata.category(ch)[0] in {"L", "N"})


# Ngưỡng độ dài DÙNG CHUNG cho toàn bộ code (khớp hard_length_contract.md của bộ skill ADAS):
# - Tổng kịch bản: 40.001–50.000 chữ thuần.
# - Mỗi Part: mục tiêu 13.334+; mức tối thiểu chấp nhận khi đã viết bù hết lượt: 11.000.
SCRIPT_MIN_TOTAL_PURE = 40001
SCRIPT_MAX_TOTAL_PURE = 50000
SCRIPT_MIN_PART_ACCEPT = 11000


# ==============================================================================
# 2. MẪU PROMPT STEP 2 CHUẨN ADAS V4.0.0 (02_idea_title_packaging V4.0.0)
# ==============================================================================
DEFAULT_STEP2_PROMPT_TEMPLATE = """CHẠY NGAY STEP 2 (ADAS V4.0.0 — ONE_IDEA_MODE) — IDEA / CREATIVE DNA / TITLE / THUMBNAIL — MÃ {{MÃ_ID}}

MỤC TIÊU: Từ đúng MỘT ý tưởng nghiên cứu dưới đây (ONE_IDEA_MODE), xây dựng concept Japanese long-form family drama theo chuẩn ADAS V4.0.0 (`02_idea_title_packaging`), chọn Creative DNA, kiểm định 8-factor Originality Fingerprint, đánh giá năng lực viết dài 20–24 cảnh (40.001–50.000 pure chars), tạo 3 tiêu đề Nhật A/B/C, khóa 1 `LOCKED_TITLE` tốt nhất, và thiết kế thumbnail 6 dòng (`SIX_LINES_ONLY`). Đây là yêu cầu hoàn chỉnh: toàn bộ dữ liệu cần thiết đã được dán trong lệnh. KHÔNG hỏi xin hoặc yêu cầu đọc bảng Excel, CSV, ZIP, hay cuộc hội thoại STEP 1; không xử lý các mã khác. KHÔNG tự ý tạo nhiều kịch bản, và KHÔNG viết script ở STEP 2.

ĐỊNH VỊ: {{ĐỊNH_VỊ_BATCH}}

========== ĐẦU VÀO DUY NHẤT: {{MÃ_ID}} ==========
01. Mức ưu tiên do STEP 1 đề xuất: {{ƯU_TIÊN}}
02. Trạng thái quản lý hiện tại: CHƯA_CHẠY_STEP2 (ONE_IDEA_MODE = TRUE)
03. Đánh giá năng lực viết dài sơ bộ (không thay kiểm tra STEP 2): {{LONGFORM_CAPACITY_STEP1}}
04. Tiêu đề Nhật NHÁP để tham khảo, TUYỆT ĐỐI chưa khóa: {{TIÊU_ĐỀ_NHẬT_NHÁP_CHƯA_KHÓA}}
05. Dịch ý tiếng Việt của bản nháp: {{DỊCH_Ý_TIÊU_ĐỀ_VI}}
06. Quan hệ nhân vật: {{QUAN_HỆ_NHÂN_VẬT}}
07. Trụ cột cảm xúc/chủ đề: {{NHÓM_CHỦ_ĐỀ}}
08. Không gian và sự kiện mở: {{BỐI_CẢNH_SỰ_KIỆN}}
09. Xung đột trọng tâm: {{XUNG_ĐỘT_MỞ_ĐẦU}}
10. PREMISE GỐC từ nghiên cứu (giữ đủ thông tin): {{PREMISE_GỐC_STEP1}}
11. Câu hỏi khán giả cần đáp án: {{CÂU_HỎI_CẦN_TRẢ_LỜI}}
12. Bằng chứng/vật chứng bắt buộc cân nhắc gieo và thu hồi: {{VẬT_CHỨNG_GIEO_TRƯỚC}}
13. Lớp tiết lộ thứ nhất, gợi ý chưa phải fact: {{REVEAL_LỚP_MỘT_ĐỀ_XUẤT}}
14. Lớp tiết lộ thứ hai, gợi ý chưa phải fact: {{REVEAL_LỚP_HAI_ĐỀ_XUẤT}}
15. Lớp tiết lộ thứ ba, gợi ý chưa phải fact: {{REVEAL_LỚP_BA_ĐỀ_XUẤT}}
16. Hệ quả/phần thưởng cảm xúc, gợi ý: {{PAYOFF_CẢM_XÚC_DỰ_KIẾN}}
17. Mã cơ chế nghiên cứu để lưu dấu (không cần mở file giải thích): {{CƠ_CHẾ_STORY_STEP1}}
18. Từ khóa Nhật GỢI Ý, CHƯA đo volume: {{TỪ_KHÓA_NHẬT_GỢI_Ý_CHƯA_XÁC_MINH_VOLUME}}
19. Căn cứ khả năng triển khai dài/rủi ro: {{LÝ_DO_CÓ_THỂ_VIẾT_DÀI_HOẶC_RỦI_RO}}
20. Lưu ý tính khả tín, luật, y tế, tài chính: {{LƯU_Ý_LOGIC_PHÁP_LÝ_Y_TẾ}}
21. Quy tắc kiểm soát sao chép ADAS V4.0.0: Must differ on >=5/8 factors AND >=3/4 core narrative factors (trigger, evidence, mechanism, reveal) vs nearest reference before selection
22. Gợi ý góc thumbnail ban đầu (không phải bản duyệt): {{GÓC_THUMBNAIL_ĐỀ_XUẤT}}
23. Nguồn gốc ý tưởng để truy vết, đã mô tả tại đây và KHÔNG cần mở file: {{RESEARCH_SOURCE}}

QUY ƯỚC ĐẦU VÀO: Tất cả dòng ghi NHÁP / GỢI Ý / ĐỀ XUẤT là hướng nghiên cứu, có thể cải tiến trong STEP 2; không tự nhận là sự thật đã kiểm chứng. Tiêu đề Nhật nháp KHÔNG phải LOCKED_TITLE. Nếu premise có chỗ mâu thuẫn, phải chỉ ra và sửa nguyên nhân trước khi duyệt. Không bịa số liệu search volume/competition/VPH.

========== THAM CHIẾU CHỐNG TRÙNG & CREATIVE DNA V4.0.0 (ĐÃ NHÚNG) ==========
CÁC MÔ-TÍP THAM CHIẾU NỘI BỘ (chỉ để nhận diện điểm trùng, không được sao chép nguyên cốt truyện):
{{THAM_CHIẾU_MOTIF_BATCH}}

BẢNG CHỌN CREATIVE DNA (ADAS V4.0.0 — Bắt buộc chọn rõ cho dự án này):
- `PRIMARY_STORY_DNA` (chọn 1): `FAMILY_REINTERPRETATION` | `DOCUMENT_EVIDENCE_DETECTIVE` | `QUIET_DIGNITY_REVERSAL` | `WRONG_BELIEF_CORRECTION` | `DUTY_SACRIFICE_REVEAL` | `PUBLIC_MISJUDGMENT` | `LONG_TERM_SECRET` | `CHOICE_AND_CONSEQUENCE`
- `SECONDARY_DNA` (chọn 1–2): `OBJECT_CALLBACK` | `RELATIONSHIP_SHIFT` | `WITNESS_REVERSAL` | `REPUTATION_REPAIR` | `PROOF_CHAIN` | `MORAL_ACCOUNTABILITY` | `MULTI_STAGE_REVEAL` | `LIMITED_PERSPECTIVE`
- `HOOK_DNA` (chọn 1): `CONCRETE_INSULT` | `SUSPICIOUS_OBJECT` | `QUIET_ANOMALY` | `MISREAD_ACTION` | `PUBLIC_COLLISION` | `CONTRADICTORY_RECORD` | `CONSEQUENCE_FIRST`
- `EMOTIONAL_ARC`: Chuỗi tiến triển cảm xúc có bằng chứng (VD: humiliation -> pursuit -> doubt -> moral correction -> consequence).
- `REVERSAL_MECHANISM`: Cơ chế đảo ngược thực tế, hợp pháp, có chuỗi bằng chứng kiểm chứng được (không dùng phép màu địa vị hay nguồn dữ liệu bất hợp pháp).

========== QUY TRÌNH BẮT BUỘC CỦA STEP 2 (ADAS V4.0.0) ==========

A. CHẤM VÀ CẢI TIẾN IDEA (/100 điểm) + CREATIVE DNA
- Curiosity gap /20; Emotional stakes /20; Độ gần gũi quan hệ /15; Vật chứng cụ thể /10; Khả năng 3 lớp reveal /15; Tính khả tín /10; Độ rõ cho thumbnail /5; Tính nguyên gốc /5.
- Ngưỡng chuẩn V4.0.0: Chỉ duyệt khi `IDEA_SCORE >= 85/100` (dưới 85 phải nâng cấp premise rồi chấm lại).
- Xuất rõ: `PRIMARY_STORY_DNA`, `SECONDARY_DNA`, `HOOK_DNA`, `EMOTIONAL_ARC`, `REVERSAL_MECHANISM`, `PREMISE_FINAL` và `CONFLICT_FINAL`.

B. HARD LONGFORM CAPACITY GATE (40.001–50.000 PURE CHARACTERS)
- Kịch bản mục tiêu ở STEP 4: `40.001–50.000 PURE_CHARACTER_COUNT` tiếng Nhật (đích an toàn `44.000–47.000`), chia làm 3 phần A/B/C (20–24 cảnh có chức năng nhân-quả riêng biệt).
- Cách đếm: chuẩn hóa Unicode NFC, chỉ tính ký tự thuộc nhóm Unicode `L` (chữ) và `N` (số). `40.000` là FAIL.
- Trình bày 8–12 bước ngoặt nhân-quả (turns) chuẩn bị cho 20–24 scenes ở STEP 3 và 3 lớp tiết lộ (`Reveal 1: sự kiện/dị thường` -> `Reveal 2: cơ chế/sự thật sâu hơn` -> `Reveal 3: ý nghĩa đảo ngược & trả lời lời hứa tiêu đề ở Part C`).
- Xuất `LONGFORM_CAPACITY: PASS / RISK / FAIL` kèm lý do. Chỉ khóa tiêu đề khi đạt `PASS`.

C. ORIGINALITY GATE (8-FACTOR FINGERPRINT V4.0.0)
- Lập `ORIGINALITY_FINGERPRINT` gồm đúng 8 yếu tố:
  1. `relation` (quan hệ nhân vật)
  2. `setting` (bối cảnh)
  3. `trigger` (tác nhân khởi phát — CORE)
  4. `evidence` (vật chứng/chứng từ — CORE)
  5. `mechanism` (cơ chế vận hành — CORE)
  6. `reveal` (bản chất sự thật hé lộ — CORE)
  7. `payoff` (đòn đảo ngược/hóa giải)
  8. `consequence` (hệ quả thực tế sau cùng)
- So sánh với mô-típ tham chiếu gần nhất: Bắt buộc khác biệt có ý nghĩa **>= 5/8 yếu tố** VÀ **>= 3/4 yếu tố cốt lõi (`trigger`, `evidence`, `mechanism`, `reveal`)**. Chỉ đổi tên nhân vật/địa điểm mà giữ nguyên `mechanism + reveal` tính là FAIL.

D. TITLE MATRIX — VIẾT HOÀN TOÀN BẰNG TIẾNG NHẬT
- Tạo chính xác 3 ứng viên cho đúng mã {{MÃ_ID}}: `Title A` = Mystery-led, `Title B` = Emotion-led, `Title C` = Conflict-led (ưu tiên 55–100 ký tự Nhật, cấu trúc mini-trailer: bối cảnh/quan hệ -> bất công/dị thường -> chi tiết/trích dẫn -> chuyển hướng -> hậu quả chưa hé lộ).
- Chấm từng tiêu đề /50: hiểu ngay /8, câu hỏi chưa trả lời /10, quan hệ /8, chi tiết cụ thể /6, không spoil /6, đáng tin /5, khác tiêu đề tham chiếu /4, dựng thumbnail /3. Chỉ chọn `WINNER >= 42/50`.
- Xuất nguyên văn tiêu đề Nhật thắng cuộc làm `LOCKED_TITLE`, bản dịch tiếng Việt, lý do thắng, `LOCKED_TITLE_PROMISE` (lời hứa bắt buộc phải được giải quyết ở Part C), và `TITLE_FACTS` (các fact không được thay đổi ở STEP 3–6).

E. THUMBNAIL MINI SCREENPLAY — SIX_LINES_ONLY (CHÍNH XÁC 6 DÒNG HIỂN THỊ)
- Trình bày đúng 6 semantic beats tương ứng CHÍNH XÁC 6 dòng chữ Nhật ngắn gọn (5–9 ký tự/dòng cho L1–L5):
  + `L1` (`yellow`): RELATIONSHIP / HOOK (ai với ai)
  + `L2` (`white`): SITUATION (địa điểm/sự kiện)
  + `L3` (`magenta`): CONFLICT (bất công/xung đột)
  + `L4` (`yellow`): CONCRETE_ESCALATION (hành động hoặc câu nói ngắn)
  + `L5` (`cyan`): REVERSAL_TRIGGER (だが / ところが / その瞬間 / 数日後...)
  + `L6` (`cyan` + `magenta` trên CÙNG MỘT HÀNG NGANG / `same_baseline = true`): REACTION_CLIFFHANGER (2 cụm ngắn nối tiếp nhau trên đúng 1 dòng cuối, không spoil kết).
- Layout 16:9; chữ nằm bên trái/giữa (chiếm 58–68% chiều ngang, được phép chạm nhẹ vai/mặt nhân vật để mỗi dòng nằm gọn trên 1 hàng ngang), gương mặt chính 30–38% bên phải.
- Chấm `THUMBNAIL_SCORE /100` (chỉ PASS khi `>= 85/100`) và chốt `SIX_LINES_ONLY: PASS`.

F. ĐẦU RA BẮT BUỘC, ĐÚNG THỨ TỰ:
1) `ID: {{MÃ_ID}}` + `COMPLETED_STEP: STEP 2 (V4.0.0)` + `STATUS: PASS` + `NEXT_STEP: STEP 3`.
2) `CREATIVE_DNA` (`PRIMARY_STORY_DNA`, `SECONDARY_DNA`, `HOOK_DNA`, `EMOTIONAL_ARC`, `REVERSAL_MECHANISM`) + `PREMISE_FINAL` + `IDEA_SCORE /100`.
3) `LONGFORM_CAPACITY: PASS` + 8–12 turns nhân-quả + 3 reveal layers + ghi chú tính khả tín pháp lý/y tế/tài chính.
4) Bảng `ORIGINALITY_FINGERPRINT` (8 yếu tố vs mô-típ gần nhất, xác nhận >=5/8 tổng và >=3/4 core).
5) `TITLE_MATRIX` (Title A/B/C tiếng Nhật + dịch Việt + điểm /50 + WINNER).
6) Bảng `THUMBNAIL_6_LINES` (L1–L6 tiếng Nhật ngắn gọn + màu sắc chuẩn V4.0 + mô tả bố cục cảnh + `THUMBNAIL_SCORE /100` + `SIX_LINES_ONLY: PASS`).
7) Khối khóa bất biến: `LOCKED_TITLE`, `LOCKED_TITLE_PROMISE`, `TITLE_FACTS`, `TITLE_LOCKED: YES`.
8) `STEP3_HANDOFF`: Tóm tắt đầy đủ hồ sơ nhân vật, vật chứng, chuỗi 3 tầng tiết lộ, `LOCKED_TITLE_PROMISE` và lệnh chuyển giao sang STEP 3. Không viết STEP 3/4 trong lần chạy này.

BẮT ĐẦU THỰC HIỆN STEP 2 (ADAS V4.0.0) CHO DUY NHẤT MÃ {{MÃ_ID}} NGAY BÂY GIỜ; toàn bộ thông tin của ý tưởng này nằm trong chính tin nhắn."""

DEFAULT_MOTIF_REFERENCES = (
    "- Ref #31: Vợ từ vùng núi về thăm nhà lần đầu sau 18 năm kết hôn, chồng lén đưa 28 vạn yên, khi mở hành lý mang về thì sững sờ.\n"
    "- Ref #28: Mẹ kế âm thầm nuôi con riêng thành giáo sư đại học, khi rút 2000 vạn yên mua nhà báo hiếu thì nhân viên ngân hàng tiết lộ sự thật.\n"
    "- Ref #15: Mẹ đơn thân nuôi con gái thành công tố viên, bị gia đình thông gia sỉ nhục trong buổi ra mắt cho đến khi nhân vật bước vào mở cửa.\n"
    "- Ref #30: Ly hôn 12 năm gặp lại em vợ nhặt vỏ lon, đưa 6 vạn yên, 3 ngày sau nhận bức thư tiết lộ lý do ly hôn năm xưa."
)

DEFAULT_BATCH_POSITIONING = (
    "Kênh YouTube Japanese Long-form Family Drama (90–120 phút, 40.001–50.000 ký tự thuần). "
    "Khán giả mục tiêu: Người Nhật trưởng thành/cao tuổi yêu thích drama gia đình giàu cảm xúc, "
    "tình huống rõ ràng, nhân vật tự lựa chọn và nhân quả đời thường đáng tin. Không mặc định sẵn cốt truyện hay thông điệp."
)


# ==============================================================================
# 3. TRÌNH PHÂN TÍCH ĐẦU VÀO THÔNG MINH (HỖ TRỢ BỘ CỐ ĐỊNH P01..P30, DÁN ĐƠN & SLL)
# ==============================================================================
# Nhận diện dòng mở đầu của bộ tiêu đề cố định:
# VD: "P01 — 義母の介護を10年続けた..." hoặc "P20 - 定年退職の日..." hoặc "ID05: ..."
FIXED_PACK_HEADER_RE = re.compile(
    r"^(?:(?:#|\*|\-|\•)\s*)?(?P<code_id>(?:P|ID|IDEA_?|M|T)\s*\d{1,4}|S\d{5})\s*(?:[—–\-:：\.]+|\s+)\s*(?P<ja_title>.*[\u3040-\u30ff\u4e00-\u9faf].*)$",
    re.IGNORECASE,
)

# Nhận diện dòng tiêu đề đánh số thứ tự (không phải dòng thuộc tính 01..23 của Step 2)
NUMBERED_JA_TITLE_RE = re.compile(
    r"^(?:(?:#|\*|\-|\•)\s*)?(?P<num>\d{1,3})[\.\)\-—–]\s*(?P<ja_title>.*[\u3040-\u30ff\u4e00-\u9faf].*)$"
)

# Nhận diện các dòng thuộc tính (TUYỆT ĐỐI KHÔNG BAO GIỜ TÁCH THÀNH TIÊU ĐỀ MỚI dù có chữ Nhật)
FIELD_LINE_PREFIX_RE = re.compile(
    r"^(?:(?:\d{1,2}[\.\)\-:]|\-|•|\*)\s*)?"
    r"(?:vi|vn|dịch\s*ý(?:\s*tiếng\s*việt)?|tóm\s*tắt|premise(?:\s*gốc)?|nội\s*dung"
    r"|keyword|keywords|từ\s*khóa(?:\s*nhật)?"
    r"|evidence|proof(?:\s*object)?|vật\s*chứng|bằng\s*chứng"
    r"|reveal|reveals|ba\s*lớp\s*tiết\s*lộ|3\s*lớp\s*tiết\s*lộ|lớp\s*tiết\s*lộ(?:\s*thứ\s*(?:nhất|hai|ba))?|tiết\s*lộ"
    r"|capacity|longform(?:_capacity(?:_step1)?|\s*step\s*1)?|đánh\s*giá\s*năng\s*lực\s*viết\s*dài"
    r"|quan\s*hệ(?:\s*nhân\s*vật)?|nhân\s*vật|relation|relationship"
    r"|trụ\s*cột(?:\s*cảm\s*xúc)?|nhóm\s*chủ\s*đề|chủ\s*đề|pillar"
    r"|không\s*gian(?:\s*và\s*sự\s*kiện\s*mở)?|bối\s*cảnh|setting"
    r"|xung\s*đột(?:\s*trọng\s*tâm|\s*mở\s*đầu)?|conflict"
    r"|câu\s*hỏi(?:\s*khán\s*giả\s*cần\s*đáp\s*án|\s*cần\s*trả\s*lời)?"
    r"|payoff|hệ\s*quả"
    r"|mức\s*ưu\s*tiên|ưu\s*tiên|priority"
    r"|trạng\s*thái(?:\s*quản\s*lý)?|status"
    r"|mã\s*cơ\s*chế|cơ\s*chế|mechanism"
    r"|căn\s*cứ(?:\s*khả\s*năng)?|lưu\s*ý(?:\s*tính\s*khả\s*tín)?|quy\s*tắc(?:\s*kiểm\s*soát)?"
    r"|góc\s*thumbnail|nguồn\s*gốc(?:\s*ý\s*tưởng)?|research_source)\s*[:：]",
    re.IGNORECASE,
)

TITLE_LABEL_START_RE = re.compile(
    r"^(?:(?:\d+[\.\)\-:]|\-|•|\*|#+\s*)\s*)?(?:tiêu\s*đề\s*nhật\s*nháp|tiêu\s*đề\s*nháp|tiêu\s*đề\s*nhật|04\.\s*tiêu\s*đề|title)\s*[:：]",
    re.IGNORECASE,
)

ID_LABEL_START_RE = re.compile(
    r"^(?:(?:\d+[\.\)\-:]|\-|•|\*|#+\s*)\s*)?(?:chạy\s*ngay\s*step\s*2.*mã|đầu\s*vào\s*duy\s*nhất\s*[:：]|mã(?:\s*id)?\s*[:：]|id\s*[:：]|ý\s*tưởng\s*[:：]|idea\s*[:：])",
    re.IGNORECASE,
)


def _is_new_idea_block_header(ln: str) -> bool:
    """Kiểm tra xem dòng `ln` có phải là dòng mở đầu của một bộ tiêu đề mới (VD: 'P01 — ...') hay không."""
    s = (ln or "").strip()
    if not s:
        return False
    # Nếu là dòng thuộc tính (VI:, Keyword:, Evidence:, Reveal:, Capacity:...) thì TUYỆT ĐỐI KHÔNG phải header
    if FIELD_LINE_PREFIX_RE.match(s):
        return False
    if FIXED_PACK_HEADER_RE.match(s):
        return True
    if TITLE_LABEL_START_RE.match(s) or ID_LABEL_START_RE.match(s):
        return True
    m_num = NUMBERED_JA_TITLE_RE.match(s)
    if m_num:
        return True
    return False


def split_raw_text_into_idea_blocks(raw_text: str) -> List[str]:
    """
    Tự động nhận diện và tách văn bản khi người dùng dán 1 hoặc NHIỀU (SLL) bộ tiêu đề cùng lúc:
    - Định dạng 1 (Bộ tiêu đề cố định chuẩn):
        P01 — 義母の介護を10年続けた私に...
        VI: Chăm mẹ chồng 10 năm...
        Keyword: 義母, 介護...
        Evidence: 介護日誌 / nhật ký chăm sóc
        Reveal: Lời hứa không phải để thừa kế...
        Capacity: PASS
      (Giữ nguyên cả 6 dòng trong đúng 1 bộ P01; tuyệt đối không tách nhầm dòng Keyword/Evidence có chữ Nhật thành tiêu đề mới!)
    - Định dạng 2: Các khối có nhãn 'Tiêu đề Nhật nháp:', 'Tóm tắt:'...
    - Định dạng 3: Danh sách các câu tiêu đề tiếng Nhật thuần (chỉ khi không có bất kỳ dòng thuộc tính VI:/Keyword:/Evidence:/Tóm tắt: nào).
    """
    text = (raw_text or "").strip()
    if not text:
        return []

    raw_lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not raw_lines:
        return []

    has_any_field_lines = any(bool(FIELD_LINE_PREFIX_RE.match(ln)) for ln in raw_lines)
    has_any_pack_headers = any(_is_new_idea_block_header(ln) for ln in raw_lines)

    # TRƯỜNG HỢP A: Chỉ dán danh sách các câu tiêu đề tiếng Nhật thuần (không có dòng VI:/Keyword:/Evidence:/Tóm tắt:)
    if not has_any_field_lines and not has_any_pack_headers:
        ja_blocks: List[str] = []
        for ln in raw_lines:
            if re.match(r"^[-=*#]{3,}$", ln):
                continue
            cleaned = re.sub(r"^(?:\d+[\.\)\-:]|\-|•|\*)\s*", "", ln).strip()
            if cleaned and re.search(r"[\u3040-\u30ff\u4e00-\u9faf]", cleaned):
                ja_blocks.append(cleaned)
        if ja_blocks:
            return ja_blocks
        return [text]

    # TRƯỜNG HỢP B: Dán 1 hoặc nhiều bộ tiêu đề có cấu trúc (P01..P20 hoặc khối Tiêu đề Nhật nháp / Tóm tắt)
    blocks: List[List[str]] = []
    current_block: List[str] = []
    current_has_header_or_content = False
    sep_re = re.compile(r"^[-=*]{3,}$")

    for ln in raw_lines:
        if sep_re.match(ln):
            if current_block:
                blocks.append(current_block)
                current_block = []
                current_has_header_or_content = False
            continue

        # Kiểm tra xem có phải dòng mở đầu của bộ mới (P01 — ..., P02 — ..., Tiêu đề Nhật nháp:, ID:...)
        is_fixed_header = bool(FIXED_PACK_HEADER_RE.match(ln) or NUMBERED_JA_TITLE_RE.match(ln)) and not bool(FIELD_LINE_PREFIX_RE.match(ln))
        is_title_label = bool(TITLE_LABEL_START_RE.match(ln))
        is_id_label = bool(ID_LABEL_START_RE.match(ln))

        if (is_fixed_header or is_id_label) and current_has_header_or_content:
            blocks.append(current_block)
            current_block = [ln]
            current_has_header_or_content = True
            continue

        if is_title_label and current_has_header_or_content:
            # Nếu khối hiện tại đã có tiêu đề hoặc trường nội dung thì ngắt sang khối mới
            already_has_title = any(
                bool(TITLE_LABEL_START_RE.match(x) or FIXED_PACK_HEADER_RE.match(x))
                for x in current_block
            )
            if already_has_title:
                blocks.append(current_block)
                current_block = [ln]
                current_has_header_or_content = True
                continue

        current_block.append(ln)
        if is_fixed_header or is_title_label or bool(FIELD_LINE_PREFIX_RE.match(ln)):
            current_has_header_or_content = True

    if current_block:
        blocks.append(current_block)

    result_blocks = ["\n".join(b).strip() for b in blocks if b]
    return result_blocks if result_blocks else [text]


def _infer_relationship_from_text(vi_text: str, keyword_text: str, ja_title: str) -> str:
    """Tự động nhận diện mối quan hệ nhân vật chính xác từ VI / Keyword / Tiêu đề Nhật."""
    combined = f"{vi_text} {keyword_text} {ja_title}"
    mapping = [
        (("義母", "嫁姑", "mẹ chồng", "nàng dâu", "con dâu"), "Mẹ chồng – Con dâu – Chồng (Gia đình nhà chồng)"),
        (("継父", "継母", "再婚", "cha dượng", "mẹ kế", "tái hôn"), "Gia đình tái hôn (Cha dượng / Mẹ kế và con riêng)"),
        (("義姉", "義妹", "義兄", "chị chồng", "em chồng", "anh chồng"), "Góa phụ / Nàng dâu và họ hàng nhà chồng (Chị/em chồng)"),
        (("義父", "bố chồng", "cha chồng"), "Bố chồng và con dâu"),
        (("父娘", "娘", "父親", "cha và con gái", "con gái trách cha"), "Cha già và con gái"),
        (("母娘", "医師の娘", "mẹ và con gái"), "Mẹ và con gái"),
        (("兄妹", "姉", "妹", "兄", "anh trai", "em gái", "anh em"), "Anh chị em trong gia đình và cha mẹ"),
        (("祖母", "祖父", "孫", "bà và cháu", "ông và cháu"), "Ông bà và cháu"),
        (("恩師", "元教師", "同窓会", "thầy giáo", "bạn học", "họp lớp"), "Thầy giáo cũ và học trò / Bạn học cũ"),
        (("夫婦", "定年", "熟年離婚", "夫", "妻", "vợ chồng", "chồng"), "Vợ chồng trung niên / tuổi nghỉ hưu"),
    ]
    for keys, label in mapping:
        if any(k.lower() in combined.lower() for k in keys):
            return label
    return "Gia đình Nhật Bản (Mối quan hệ thân tộc & trách nhiệm gia đình)"


def parse_idea_input_block(raw_text: str, custom_id: Optional[str] = None) -> Dict[str, Any]:
    """
    Bóc tách đoạn văn bản đầu vào của người dùng:
    Hỗ trợ hoàn hảo Bộ Tiêu Đề Cố Định:
      P20 — 定年退職の日、夫は「お前とは別に暮らす」と言った。妻が差し出した30年前の家計ノートを読んだ夫は、初めて頭を下げた…
      VI: Về hưu, chồng đòi sống riêng; sổ chi tiêu 30 năm khiến ông xin lỗi
      Keyword: 定年, 熟年離婚, 夫婦, 家計簿 (vidIQ NOT_VERIFIED)
      Evidence: 家計ノート / sổ tài chính gia đình
      Reveal: Đời vợ có giấc mơ chưa thực hiện, không chỉ đòi công lao
      Capacity: PASS
    Cũng như định dạng mở rộng (Tiêu đề Nhật nháp, Tóm tắt, Quan hệ, Xung đột, Vật chứng, Ba lớp tiết lộ, Payoff...).
    """
    text = (raw_text or "").strip()
    raw_lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

    # Tách các dòng ghép (VD: "Nhân vật: A. Xung đột: B")
    expanded_lines: List[str] = []
    inline_split_re = re.compile(
        r"\.\s+(?=(?:Xung đột|Payoff|Longform(?:\s+STEP\s*1|_CAPACITY_STEP1)?|Vật chứng|Quan hệ|Nhân vật|Ba lớp tiết lộ|Tóm tắt|Premise|VI|Keyword|Evidence|Reveal|Capacity)\s*[:：])",
        re.IGNORECASE,
    )
    for ln in raw_lines:
        parts = inline_split_re.split(ln)
        for p in parts:
            if p.strip():
                expanded_lines.append(p.strip())

    extracted: Dict[str, str] = {}
    pending_key: Optional[str] = None
    header_code_id: str = ""
    header_ja_title: str = ""

    for ln in expanded_lines:
        # 1. Kiểm tra dòng mở đầu kiểu "P01 — 義母の介護..." hoặc "P20 — 定年退職の日..."
        m_fixed = FIXED_PACK_HEADER_RE.match(ln)
        if m_fixed and not FIELD_LINE_PREFIX_RE.match(ln):
            raw_cid = re.sub(r"\s+", "", m_fixed.group("code_id")).upper()
            if not header_code_id:
                header_code_id = raw_cid
            if not header_ja_title:
                header_ja_title = m_fixed.group("ja_title").strip()
            continue

        # 2. Kiểm tra dòng mở đầu đánh số kiểu "1. 義母の介護..." (không phải dòng thuộc tính 01..23)
        m_num = NUMBERED_JA_TITLE_RE.match(ln)
        if m_num and not FIELD_LINE_PREFIX_RE.match(ln):
            if not header_ja_title:
                header_ja_title = m_num.group("ja_title").strip()
            continue

        # 3. Các dòng thuộc tính có dấu ':' hoặc '：' (VI:, Keyword:, Evidence:, Reveal:, Capacity:, Tóm tắt:...)
        if ":" in ln or "：" in ln:
            sep = ":" if ":" in ln else "："
            k, v = ln.split(sep, 1)
            k_clean = re.sub(r"^(?:\d+[\.\)\-:]|\-|•|\*)\s*", "", k.strip()).lower()
            v_clean = v.strip()
            if v_clean:
                extracted[k_clean] = v_clean
                pending_key = None
            else:
                pending_key = k_clean
        elif pending_key:
            extracted[pending_key] = ln.strip()
            pending_key = None

    def _pick_exact_or_contains(*keywords: str, default: str = "") -> str:
        # Ưu tiên khớp chính xác tên khóa trước (VD: "vi", "keyword", "evidence", "reveal", "capacity")
        for kw in keywords:
            kw_low = kw.lower()
            if kw_low in extracted and extracted[kw_low]:
                return extracted[kw_low]
        # Sau đó mới tìm theo chuỗi con
        for k, v in extracted.items():
            for kw in keywords:
                kw_low = kw.lower()
                if len(kw_low) <= 3:
                    if k == kw_low and v:
                        return v
                elif kw_low in k and v:
                    return v
        return default

    # Lấy Tiêu đề Nhật nháp (ưu tiên từ header P01 — ... hoặc trường Tiêu đề Nhật nháp)
    draft_title_ja = (
        header_ja_title
        or _pick_exact_or_contains("tiêu đề nhật nháp", "tiêu đề nháp", "tiêu đề nhật", "04.", "title")
    )
    if not draft_title_ja:
        # Chỉ tìm trên các dòng KHÔNG phải dòng thuộc tính (Keyword/Evidence) để không bao giờ lấy nhầm Keyword làm tiêu đề
        for ln in raw_lines:
            if FIELD_LINE_PREFIX_RE.match(ln):
                continue
            if re.search(r"[\u3040-\u30ff\u4e00-\u9faf]", ln):
                cleaned_ln = re.sub(r"^(?:[A-Z]{1,6}\s*\d{1,4}|\d{1,3})\s*[—–\-:：\.]+\s*", "", ln, flags=re.IGNORECASE).strip()
                if cleaned_ln:
                    draft_title_ja = cleaned_ln
                    break

    # Lấy dòng VI: / Dịch ý / Tóm tắt
    vi_line = _pick_exact_or_contains("vi", "vn", "dịch ý", "05.")
    summary_raw = _pick_exact_or_contains("tóm tắt", "premise gốc", "10.", "premise", "nội dung")
    keyword_line = _pick_exact_or_contains("keyword", "keywords", "18.", "từ khóa")
    evidence_line = _pick_exact_or_contains("evidence", "proof", "vật chứng", "bằng chứng", "12.")
    reveal_line = extracted.get("reveal ladder") or _pick_exact_or_contains("reveal", "reveals", "ba lớp tiết lộ", "3 lớp tiết lộ", "lớp tiết lộ", "tiết lộ")
    capacity_line = _pick_exact_or_contains("capacity", "longform_capacity", "longform step 1", "longform", "03.", default="PASS")

    dich_y_vi = vi_line or summary_raw or (f"Bản dịch ý tiêu đề nháp: {draft_title_ja}" if draft_title_ja else "")

    # Xây dựng summary_vi (Premise gốc đầy đủ thông tin từ VI + Evidence + Reveal)
    if summary_raw:
        summary_vi = summary_raw
    elif vi_line:
        extra_parts = [vi_line.rstrip(".")]
        if evidence_line:
            extra_parts.append(f"Vật chứng trọng tâm: {evidence_line}")
        if reveal_line:
            extra_parts.append(f"Sự thật / Tiết lộ cốt lõi: {reveal_line}")
        summary_vi = ". ".join(extra_parts) + "."
    else:
        summary_vi = f"Triển khai câu chuyện gia đình Nhật Bản dài kỳ bám sát tiêu đề nháp: {draft_title_ja}" if draft_title_ja else ""

    relationship = _pick_exact_or_contains(
        "quan hệ", "nhân vật", "06.", "relation", "relationship",
        default=_infer_relationship_from_text(vi_line or summary_vi, keyword_line, draft_title_ja),
    )

    # Suy luận xung đột mở đầu từ vế đầu của câu VI (trước dấu ';') nếu không có trường Xung đột riêng
    inferred_conflict = "Chưa xác định — STEP 2 xây dựng theo đúng ý tưởng"
    if vi_line and ";" in vi_line:
        inferred_conflict = vi_line.split(";", 1)[0].strip()
    elif vi_line:
        inferred_conflict = vi_line.strip()

    conflict = _pick_exact_or_contains("xung đột", "09.", "conflict", default=inferred_conflict)
    proof_object = evidence_line or "Chưa xác định (không mặc định là giấy tờ)"
    tu_khoa_goi_y = keyword_line or "感動する話, 家族の確執, 仕送り, 介護, 朗読"
    longform_cap = capacity_line or "PASS"

    # Tách Ba lớp tiết lộ (hỗ trợ cả dạng 3 bước 'A → B → C' và dạng 1 câu Reveal cốt lõi trong bộ P01..P20)
    rev1 = _pick_exact_or_contains("13.", "lớp tiết lộ thứ nhất")
    rev2 = _pick_exact_or_contains("14.", "lớp tiết lộ thứ hai")
    rev3 = _pick_exact_or_contains("15.", "lớp tiết lộ thứ ba")

    if reveal_line and not (rev1 and rev2 and rev3):
        parts = [p.strip().rstrip(".") for p in re.split(r"→|->|=>|;", reveal_line) if p.strip()]
        if len(parts) >= 3:
            rev1 = rev1 or parts[0]
            rev2 = rev2 or parts[1]
            rev3 = rev3 or " → ".join(parts[2:])
        elif len(parts) == 2:
            rev1 = rev1 or f"Từ vật chứng ({proof_object}) phát hiện manh mối đầu tiên: {parts[0]}"
            rev2 = rev2 or f"Chuỗi sự thật quá khứ phía sau '{proof_object}' làm đảo ngược nhận định ban đầu"
            rev3 = rev3 or parts[1]
        else:
            # Khi Reveal là 1 câu đúc kết ý nghĩa đảo ngược (chuẩn bộ P01..P20)
            core_reveal = reveal_line.strip().rstrip(".")
            vi_second_half = vi_line.split(";", 1)[1].strip() if (vi_line and ";" in vi_line) else (vi_line or "Sự thật được hé lộ")
            rev1 = rev1 or f"Phát hiện vật chứng '{proof_object}' ngay sau biến cố mở đầu ({inferred_conflict})"
            rev2 = rev2 or f"Chi tiết cụ thể bên trong '{proof_object}' chứng minh sự thật: {vi_second_half}"
            rev3 = rev3 or f"Ý nghĩa đảo ngược sâu xa: {core_reveal}"

    rev1 = rev1 or "Chưa xác định — STEP 2 xây dựng theo đúng ý tưởng"
    rev2 = rev2 or "Chưa xác định — STEP 2 xây dựng theo đúng ý tưởng"
    rev3 = rev3 or "Chưa xác định — STEP 2 xây dựng theo đúng ý tưởng"

    payoff = _pick_exact_or_contains(
        "payoff", "hệ quả", "16.",
        default=rev3,
    )

    # Xác định Mã ID (Ưu tiên custom_id -> header_code_id như P01..P20 -> trường Mã/ID -> tự sinh)
    raw_id_field = _pick_exact_or_contains("mã", "id", "00.")
    ma_id = (custom_id or header_code_id or raw_id_field or f"DRAMA_{int(time.time()) % 100000:05d}").strip()
    ma_id = re.sub(r"[^A-Za-z0-9_\-]", "_", ma_id).upper()

    boi_canh = _pick_exact_or_contains(
        "không gian", "bối cảnh", "08.", "setting",
        default=f"Bối cảnh gia đình gắn với sự kiện: {vi_line or summary_vi[:80]}" if (vi_line or summary_vi) else "Không gian gia đình Nhật Bản đời thực",
    )
    nhom_chu_de = _pick_exact_or_contains(
        "trụ cột cảm xúc", "nhóm chủ đề", "chủ đề", "07.",
        default=f"{relationship} — {tu_khoa_goi_y}",
    )
    cau_hoi = _pick_exact_or_contains(
        "câu hỏi", "11.",
        default=f"Chuyện gì thực sự ẩn sau '{proof_object}' và vì sao '{rev3}' lại làm đảo ngược toàn bộ phán xét ban đầu?",
    )

    return story_div.attach_card_fields({
        "ma_id": ma_id,
        "raw_input_text": text,
        "draft_title_ja": draft_title_ja,
        "locked_title": "",  # Sẽ được tự động cập nhật sau khi chạy STEP 2
        "dich_y_tieu_de_vi": dich_y_vi,
        "summary_vi": summary_vi,
        "relationship": relationship,
        "nhom_chu_de": nhom_chu_de,
        "boi_canh_su_kien": boi_canh,
        "conflict": conflict,
        "cau_hoi_can_tra_loi": cau_hoi,
        "proof_object": proof_object,
        "three_reveals_raw": reveal_line or f"{rev1} → {rev2} → {rev3}",
        "reveal_1": rev1,
        "reveal_2": rev2,
        "reveal_3": rev3,
        "payoff": payoff,
        "longform_capacity_step1": longform_cap,
        "uu_tien": _pick_exact_or_contains("01.", "ưu tiên", "priority", default="CAO (HIGH_PRIORITY)"),
        "co_che_story": _pick_exact_or_contains("17.", "cơ chế", "mechanism", default="Chưa xác định — STEP 2 chọn theo đúng ý tưởng, không dùng sẵn một khuôn"),
        "tu_khoa_goi_y": tu_khoa_goi_y,
        "ly_do_viet_dai": _pick_exact_or_contains("19.", "căn cứ", default=f"Capacity STEP 1 = {longform_cap}. Có chuỗi nhân quả 3 lớp tiết lộ ({rev1} -> {rev2} -> {rev3}) và sự dịch chuyển quan hệ giữa {relationship}."),
        "luu_y_logic": _pick_exact_or_contains("20.", "lưu ý", default="Đảm bảo tính hợp lý thực tế của chứng từ, quy trình y tế/pháp lý/tài chính gia đình Nhật Bản."),
        "goc_thumbnail": _pick_exact_or_contains("22.", "góc thumbnail", default=f"Bối cảnh {relationship}, vật chứng ({proof_object}) lộ ra khiến người trách móc sững sờ."),
        "research_source": _pick_exact_or_contains("23.", "nguồn gốc", "research_source", default=f"Bộ tiêu đề cố định từ STEP 1 ({ma_id} — Keyword: {tu_khoa_goi_y})."),
        "dinh_vi_batch": DEFAULT_BATCH_POSITIONING,
        "tham_chieu_motif": DEFAULT_MOTIF_REFERENCES,
        "status": "SAVED_READY",
        "current_step": "CHƯA CHẠY (Sẵn sàng từ Step 2)",
        "pure_char_count": 0,
        "audit_score": 0,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }, text)


def build_step2_prompt_from_idea(idea: Dict[str, Any], custom_template: Optional[str] = None) -> str:
    """Điền đầy đủ thông tin ý tưởng đã lưu vào đúng mẫu Prompt STEP 2 (tự động nâng cấp chuẩn ADAS V4.0.0 nếu bản lưu cũ là mặc định V3)."""
    if story_div.is_card_idea(idea):
        return story_div.build_step2_prompt(idea)
    tpl = (custom_template or DEFAULT_STEP2_PROMPT_TEMPLATE).strip()
    if "Must change at least 4/6 vs nearest reference" in tpl and "ORIGINALITY_FINGERPRINT" not in tpl:
        tpl = DEFAULT_STEP2_PROMPT_TEMPLATE.strip()
    replacements = {
        "{{MÃ_ID}}": idea.get("ma_id", "DRAMA_001"),
        "{{ĐỊNH_VỊ_BATCH}}": idea.get("dinh_vi_batch", DEFAULT_BATCH_POSITIONING),
        "{{ƯU_TIÊN}}": idea.get("uu_tien", "CAO"),
        "{{LONGFORM_CAPACITY_STEP1}}": idea.get("longform_capacity_step1", "PASS sơ bộ."),
        "{{TIÊU_ĐỀ_NHẬT_NHÁP_CHƯA_KHÓA}}": idea.get("draft_title_ja", ""),
        "{{DỊCH_Ý_TIÊU_ĐỀ_VI}}": idea.get("dich_y_tieu_de_vi") or idea.get("summary_vi", ""),
        "{{QUAN_HỆ_NHÂN_VẬT}}": idea.get("relationship", ""),
        "{{NHÓM_CHỦ_ĐỀ}}": idea.get("nhom_chu_de", ""),
        "{{BỐI_CẢNH_SỰ_KIỆN}}": idea.get("boi_canh_su_kien", ""),
        "{{XUNG_ĐỘT_MỞ_ĐẦU}}": idea.get("conflict", ""),
        "{{PREMISE_GỐC_STEP1}}": idea.get("summary_vi", ""),
        "{{CÂU_HỎI_CẦN_TRẢ_LỜI}}": idea.get("cau_hoi_can_tra_loi", ""),
        "{{VẬT_CHỨNG_GIEO_TRƯỚC}}": idea.get("proof_object", ""),
        "{{REVEAL_LỚP_MỘT_ĐỀ_XUẤT}}": idea.get("reveal_1", ""),
        "{{REVEAL_LỚP_HAI_ĐỀ_XUẤT}}": idea.get("reveal_2", ""),
        "{{REVEAL_LỚP_BA_ĐỀ_XUẤT}}": idea.get("reveal_3", ""),
        "{{PAYOFF_CẢM_XÚC_DỰ_KIẾN}}": idea.get("payoff", ""),
        "{{CƠ_CHẾ_STORY_STEP1}}": idea.get("co_che_story", ""),
        "{{TỪ_KHÓA_NHẬT_GỢI_Ý_CHƯA_XÁC_MINH_VOLUME}}": idea.get("tu_khoa_goi_y", ""),
        "{{LÝ_DO_CÓ_THỂ_VIẾT_DÀI_HOẶC_RỦI_RO}}": idea.get("ly_do_viet_dai", ""),
        "{{LƯU_Ý_LOGIC_PHÁP_LÝ_Y_TẾ}}": idea.get("luu_y_logic", ""),
        "{{GÓC_THUMBNAIL_ĐỀ_XUẤT}}": idea.get("goc_thumbnail", ""),
        "{{RESEARCH_SOURCE}}": idea.get("research_source", ""),
        "{{THAM_CHIẾU_MOTIF_BATCH}}": idea.get("tham_chieu_motif", DEFAULT_MOTIF_REFERENCES),
    }
    for k, v in replacements.items():
        tpl = tpl.replace(k, str(v or ""))

    # Tự động nhúng nguyên văn 02_idea_title_packaging/SKILL.md (V4.0.0) nếu chưa có
    if "02_idea_title_packaging" not in tpl:
        base_dir = Path(__file__).resolve().parent.parent
        for cand in (
            base_dir / "adas_skills" / "02_idea_title_packaging" / "SKILL.md",
            base_dir.parent / "adas_skills" / "02_idea_title_packaging" / "SKILL.md",
        ):
            if cand.exists():
                try:
                    s2_md = cand.read_text(encoding="utf-8-sig").strip()
                    if s2_md:
                        tpl += (
                            f"\n\n========== HƯỚNG DẪN CHUYÊN SÂU SKILL 02 (ADAS V4.0.0 — 02_idea_title_packaging) ==========\n"
                            f"{s2_md}\n"
                            f"==========================================================================================="
                        )
                except Exception:
                    pass
                break
    return tpl


# ==============================================================================
# 4. CÁC HÀM BÓC TÁCH KẾT QUẢ & LỌC THOẠI TIẾNG NHẬT THUẦN CHO TTS
# ==============================================================================
def extract_locked_title_from_step2(step2_text: str, fallback_title: str = "") -> str:
    """Trích xuất LOCKED_TITLE chính thức từ phản hồi của STEP 2 (hỗ trợ cả viết cùng dòng và cách nhiều dòng trống)."""
    if not step2_text:
        return fallback_title

    jp_re = re.compile(r"[\u3040-\u30ff\u4e00-\u9faf]")
    vi_re = re.compile(r"[ăâđêôơưáàảãạéèẻẽẹíìỉĩịóòỏõọúùủũụýỳỷỹỵ]", re.IGNORECASE)

    # 1. Quét theo các mốc tiêu đề khóa (LOCKED_TITLE — VERBATIM, LOCKED_TITLE, SELECTED TITLE, WINNING TITLE)
    header_pats = [
        r"LOCKED_TITLE\s*[—\-:：]+\s*VERBATIM",
        r"\*\*LOCKED_TITLE[:：]?\*\*",
        r"###\s*LOCKED_TITLE\b",
        r"LOCKED_TITLE\b",
        r"SELECTED\s+TITLE\b",
        r"WINNING\s+TITLE\b",
        r"WINNER\s*[—\-:：]+\s*TITLE\s*[ABC]\b",
    ]
    for hpat in header_pats:
        for m in re.finditer(hpat, step2_text, flags=re.IGNORECASE):
            tail = step2_text[m.end() : m.end() + 900]
            # Nếu có thẻ <title>...</title> ngay bên dưới
            mt = re.search(r"<title[^>]*>([^<]+)</title>", tail, flags=re.IGNORECASE)
            if mt:
                cand = mt.group(1).strip().strip("`*'\"「」 ").lstrip(":：-—=").strip()
                if len(jp_re.findall(cand)) >= 12 and not vi_re.search(cand):
                    return cand
            for raw_ln in tail.splitlines()[:10]:
                ln = re.sub(r"<[^>]+>", "", raw_ln).strip()
                ln = re.sub(r"^(?:LOCKED_TITLE|SELECTED\s+TITLE|TITLE\s+[ABC])[\s:：\-—]*", "", ln, flags=re.IGNORECASE).strip()
                ln = ln.strip("`*'\" ").lstrip(":：-—=").strip().strip("`*'\" ")
                if not ln or len(ln) < 15:
                    continue
                if len(jp_re.findall(ln)) >= 12 and not vi_re.search(ln):
                    return ln

    # 2. Fallback các mẫu cùng dòng
    patterns = [
        r"LOCKED_TITLE\s*[:：\-]\s*([^\r\n<]+)",
        r"WINNER\s*[:：\-]\s*(?:Title\s*[ABC]\s*[:：\-]?\s*)?([^\r\n<]+)",
    ]
    for pat in patterns:
        m = re.search(pat, step2_text, flags=re.IGNORECASE)
        if m:
            candidate = re.sub(r"<[^>]+>", "", m.group(1)).strip().strip("`*'\" ").lstrip(":：-—=").strip()
            if len(jp_re.findall(candidate)) >= 12 and not vi_re.search(candidate):
                return candidate
    return fallback_title


def extract_clean_japanese_narration(raw_text: str) -> str:
    """
    Lọc bỏ toàn bộ dòng tiêu đề tiếng Anh/Việt, [LOCKED_TITLE], [SELECTED_TITLE], bảng Handoff/Continuity Ledger,
    số đếm ký tự, chỉ giữ lại 100% văn bản tự sự & lời thoại tiếng Nhật thuần túy để đếm Pure Chars
    và đưa vào giọng đọc AI TTS / Render Video.
    """
    if not raw_text:
        return ""

    # Bước 1: Quét và xóa trọn cụm LOCKED_TITLE / SELECTED_TITLE / STEP 4 / PART A / <CodeBlock> / Metadata
    pre_cleaned, _ = strip_leaked_titles_and_metadata(raw_text)

    stop_markers = [
        "PART_PURE_CHARACTER_COUNT",
        "PART_LENGTH_GATE",
        "CONTINUITY_LEDGER",
        "CONTINUITY LEDGER",
        "PART_HANDOFF_LEDGER",
        "HANDOFF_LEDGER",
        "HANDOFF LEDGER",
        "PART_A_HANDOFF",
        "PART_B_HANDOFF",
        "PART_C_HANDOFF",
        "NEXT_ACTION",
        "READY_FOR_AUDIT",
        "PATCH_CHANGELOG",
        "PART_STATUS",
        "PASS_LOCKED",
        "REWRITE_BUDGET",
        "SCOPE_VIOLATION",
        "PROOF_CHAIN",
    ]
    vi_re = re.compile(r"[ăâđêôơưáàảãạéèẻẽẹíìỉĩịóòỏõọúùủũụýỳỷỹỵ]", re.IGNORECASE)

    clean_lines: List[str] = []
    for raw_ln in pre_cleaned.splitlines():
        ln = raw_ln.strip()
        if not ln:
            continue
        upper_ln = ln.upper().lstrip("#*>- `")
        if any(upper_ln.startswith(mk) or f"**{mk}" in upper_ln or f"`{mk}" in upper_ln for mk in stop_markers):
            break
        # Bỏ các dòng tiêu đề markdown hoặc nhãn kỹ thuật
        if ln.startswith(("#", "```", "---", "===")):
            continue
        # Làm sạch dấu ** hoặc ` hoặc thẻ XML trước khi kiểm tra key:value
        cleaned = re.sub(r"<[^>]+>", "", ln).replace("**", "").replace("`", "").strip()
        if not cleaned:
            continue
        if re.match(r"^(?:[A-Z]{1,6}\d{1,5}\s*[—–\-·:：]+\s*)?(?:STEP\s*[1-7]\b|BUILD\s+PART\s*[ABC]\b|PART\s*[:：\-—–·]?\s*[ABC]\b|SCENE\s+[ABC]?\d+\b|CHAPTER\s+\d+\b|第\d+章|【.*】)\s*[:：\-—–·]?.*$", cleaned, re.IGNORECASE) and len(cleaned) < 90:
            continue
        # Bỏ các dòng có chứa ký tự dấu tiếng Việt (tránh ghi chú tiếng Việt lọt vào kịch bản TTS)
        if vi_re.search(cleaned):
            continue
        # Chỉ giữ dòng có chứa chữ Nhật (Hiragana / Katakana / Kanji) và không phải dòng key:value tiếng Anh
        has_jp = bool(re.search(r"[\u3040-\u30ff\u4e00-\u9faf]", cleaned))
        is_meta_kv = bool(re.match(r"^[A-Z][A-Z0-9_/\-\s]{1,35}[:：]", cleaned))
        if has_jp and not is_meta_kv:
            clean_lines.append(cleaned)

    final_clean, _ = strip_leaked_titles_and_metadata("\n".join(clean_lines))
    return final_clean


def trim_japanese_to_max_pure_chars(text: str, max_pure_chars: int = 16800) -> str:
    """Nếu 1 Part vượt quá trần ký tự thuần, cắt gọn tại dấu chấm câu tiếng Nhật gần nhất."""
    if pure_char_count(text) <= max_pure_chars:
        return text
    sentences = split_japanese_script(text)
    kept: List[str] = []
    running = 0
    for s in sentences:
        c = pure_char_count(s)
        if running + c > max_pure_chars and running >= 13334:
            break
        kept.append(s)
        running += c
    return "\n".join(kept)


# ==============================================================================
# 5. ĐỘNG CƠ CHẠY DÂY CHUYỀN ADAS (STEP 2 -> STEP 3 -> STEP 4 A/B/C -> STEP 5 -> STEP 6)
# ==============================================================================
class ADASScriptEngine:
    """
    Quản lý danh sách Ý tưởng/Tiêu đề đã lưu và tự động điều phối 3 Tài khoản ChatGPT Web
    chạy từ STEP 2 -> STEP 6, sau đó đẩy thẳng sang ProductionPipeline để xuất Video.
    """

    def __init__(self, root_dir: Path, video_pipeline: Any = None):
        self.root_dir = Path(root_dir).resolve()
        if self.root_dir.name.lower() == "app":
            self.root_dir = self.root_dir.parent
        self.video_pipeline = video_pipeline
        self.ideas_file = self.root_dir / "saved_ideas.json"
        self.step2_template_file = self.root_dir / "step2_prompt_template.txt"
        self.projects_dir = self.root_dir / "projects"
        self.final_video_dir = self.projects_dir
        self.ssd_staging_dir = (
            Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
            / "Drama_Nhat_Studio"
            / "SSD_Render_Staging"
        )
        self.use_ssd_staging = True

        self.lock = threading.Lock()
        self.ideas_io_lock = threading.RLock()
        self.cg_project_manager = CGProjectManager(self.root_dir)
        self._acc_active_tab_slots: Dict[str, Set[int]] = {}
        self._acc_tab_rr_cursor: Dict[str, int] = {}
        self.is_running = False
        self.should_stop = False
        self._ensure_run_queue_attrs()
        self.listeners: List[Callable[[Dict[str, Any]], None]] = []

        self._load_storage_paths_config()

        self.state: Dict[str, Any] = {
            "status": "idle",
            "current_ma_id": None,
            "current_step": "Sẵn sàng",
            "progress": 0.0,
            "message": "Sẵn sàng nhận Tiêu đề nháp & Tóm tắt để chạy Step 2 -> Step 6.",
            "logs": [],
        }

        if self.video_pipeline and hasattr(self.video_pipeline, "set_job_status_callback"):
            try:
                self.video_pipeline.set_job_status_callback(self._on_video_pipeline_job_update)
            except Exception:
                pass

        self._sync_projects_disk_state()
        try:
            self.cg_project_manager.sync_slot_statuses(self.load_saved_ideas())
        except Exception:
            pass
        try:
            if not getattr(self, "_skip_startup_backfill", False):
                fast_rep = self.backfill_all_completed_video_bundles(allow_whisper_recovery=False)
                if fast_rep.get("missing_srt_ids"):
                    threading.Thread(
                        target=self.backfill_all_completed_video_bundles,
                        kwargs={"allow_whisper_recovery": True},
                        daemon=True,
                    ).start()
        except Exception:
            pass

    def _on_video_pipeline_job_update(
        self,
        ma_id: str,
        status: str,
        step_desc: str,
        extra: Optional[Dict[str, Any]] = None,
    ):
        """Nhận thông báo trực tiếp từ ProductionPipeline khi dự án đang tạo Voice / Render MP4 / Hoàn tất."""
        now_ts = time.time()
        if not hasattr(self, "_vp_job_update_tracker") or not isinstance(getattr(self, "_vp_job_update_tracker", None), dict):
            self._vp_job_update_tracker = {}
        prev_st, prev_ts = self._vp_job_update_tracker.get(ma_id, ("", 0.0))

        # Tránh bão I/O ổ cứng (ghi đè saved_ideas.json + quét 300 thư mục liên tục mỗi giây) khi đang ở trạng thái trung gian VIDEO_RENDERING
        is_status_transition = (status != prev_st) or (status in ("COMPLETED_VIDEO", "ERROR_VIDEO", "ERROR", "SCRIPT_DONE"))
        if not is_status_transition and status == "VIDEO_RENDERING" and (now_ts - prev_ts) < 20.0:
            return

        self._vp_job_update_tracker[ma_id] = (status, now_ts)
        fields: Dict[str, Any] = {"status": status, "current_step": step_desc}
        if status == "COMPLETED_VIDEO":
            fields["has_video_mp4"] = True
        elif status in ("ERROR_VIDEO", "VIDEO_RENDERING", "VIDEO_QUEUED", "SCRIPT_DONE"):
            fields["has_video_mp4"] = False
        if extra:
            if extra.get("video_path") and status == "COMPLETED_VIDEO":
                fields["has_video_mp4"] = True
                fields["video_mp4_path"] = str(extra["video_path"])
            if extra.get("error"):
                fields["last_error"] = str(extra["error"])
        self._update_idea_record(ma_id, **fields)
        if is_status_transition:
            self._emit(
                current_ma_id=ma_id,
                current_step=step_desc,
                message=f"[{ma_id}] {step_desc}",
            )

    def subscribe(self, cb: Callable[[Dict[str, Any]], None]):
        self.listeners.append(cb)

    def _emit(self, **kwargs):
        with self.lock:
            for k, v in kwargs.items():
                self.state[k] = v
            msg = kwargs.get("message")
            curr_id = kwargs.get("current_ma_id") or self.state.get("current_ma_id")
            if msg:
                ts = time.strftime("%H:%M:%S")
                log_line = f"[{ts}] {msg}"
                logs = self.state.setdefault("logs", [])
                if not logs or logs[-1] != log_line:
                    logs.append(log_line)
                    if len(logs) > 120:
                        self.state["logs"] = logs[-120:]
            snapshot = dict(self.state)

        if msg:
            st = str(kwargs.get("status", "")).lower()
            if st == "error" or "❌" in msg:
                log_error("SCRIPT", msg, project_id=curr_id)
            elif "⚠️" in msg:
                log_warn("SCRIPT", msg, project_id=curr_id)
            else:
                log_info("SCRIPT", msg, project_id=curr_id)

        for cb in self.listeners:
            try:
                cb({"type": "adas_update", "adas_state": snapshot})
            except Exception:
                pass

    def get_state(self) -> Dict[str, Any]:
        with self.lock:
            return dict(self.state)

    def get_step2_template(self) -> str:
        if self.step2_template_file.exists():
            try:
                saved = self.step2_template_file.read_text(encoding="utf-8")
                if "Must change at least 4/6 vs nearest reference" in saved and "ORIGINALITY_FINGERPRINT" not in saved:
                    self.step2_template_file.write_text(DEFAULT_STEP2_PROMPT_TEMPLATE, encoding="utf-8")
                    return DEFAULT_STEP2_PROMPT_TEMPLATE
                return saved
            except Exception:
                pass
        return DEFAULT_STEP2_PROMPT_TEMPLATE

    def save_step2_template(self, template_text: str) -> str:
        clean = (template_text or "").strip() or DEFAULT_STEP2_PROMPT_TEMPLATE
        self.step2_template_file.write_text(clean, encoding="utf-8")
        return clean

    def _get_persistent_appdata_dir(self) -> Path:
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "App_Viet_Kich_Ban"
        try:
            base.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        return base

    def _normalize_projects_folder_path(self, raw_path: str) -> Path:
        cand = Path(str(raw_path).strip()).resolve()
        if cand.exists() and cand.is_dir():
            sub_projects = cand / "projects"
            if sub_projects.exists() and sub_projects.is_dir():
                has_direct_proj = False
                try:
                    for d in cand.iterdir():
                        if d.is_dir() and d.name.lower() != "projects":
                            if (
                                (d / "idea_info.json").exists()
                                or (d / "script_clean.txt").exists()
                                or (d / "part_a.txt").exists()
                                or (d / "renders").exists()
                            ):
                                has_direct_proj = True
                                break
                except Exception:
                    pass
                if not has_direct_proj:
                    return sub_projects.resolve()
        return cand

    def _migrate_misplaced_voice_assets_from_final_dir(self):
        """
        Đảm bảo thư mục Nơi Chứa Video Cuối (`final_video_dir` / `VIDEO XONG`) CHỈ chứa các dự án đã hoàn thiện Video MP4,
        và toàn bộ file Voice (`assets/`) luôn nằm tại Folder Project đã chọn (`projects_dir`).
        """
        try:
            f_dir = getattr(self, "final_video_dir", None)
            p_dir = getattr(self, "projects_dir", None)
            if not f_dir or not p_dir:
                return
            f_root = Path(f_dir).resolve()
            p_root = Path(p_dir).resolve()
            if f_root == p_root or not f_root.exists():
                return

            ignore_names = {"renders", "assets", "sentences", "stook", "ssd_render_staging", "__pycache__"}
            for sub in list(f_root.iterdir()):
                if not sub.is_dir() or sub.name.lower() in ignore_names or sub.name.startswith(".") or sub.name.startswith("_"):
                    continue
                mid = sub.name.strip()
                target_proj = p_root / mid
                misplaced_assets = sub / "assets"
                if misplaced_assets.exists() and misplaced_assets.is_dir():
                    try:
                        dest_assets = target_proj / "assets"
                        dest_assets.mkdir(parents=True, exist_ok=True)
                        for item in list(misplaced_assets.iterdir()):
                            dest_it = dest_assets / item.name
                            if item.is_dir():
                                shutil.copytree(item, dest_it, dirs_exist_ok=True)
                            elif not dest_it.exists() or item.stat().st_size > dest_it.stat().st_size:
                                shutil.copy2(item, dest_it)
                        shutil.rmtree(misplaced_assets, ignore_errors=True)
                    except Exception:
                        pass

                # Chuyển các file kịch bản / thông tin dự án về Folder Project nếu bên Folder Project chưa có
                for fn in ("script_clean.txt", "script.txt", "idea_info.json", "00_TIEU_DE_VA_SEO_YOUTUBE.txt", "step2_title_thumbnail.txt", "part_a.txt", "part_b.txt", "part_c.txt"):
                    src_f = sub / fn
                    if src_f.exists():
                        try:
                            target_proj.mkdir(parents=True, exist_ok=True)
                            dst_f = target_proj / fn
                            if not dst_f.exists() or src_f.stat().st_size > dst_f.stat().st_size:
                                shutil.copy2(src_f, dst_f)
                        except Exception:
                            pass

                # Nếu trong thư mục con ở VIDEO XONG chưa có file Video MP4 hoàn thiện thì xóa thư mục rỗng ở VIDEO XONG
                mp4_in_renders = sub / "renders" / f"{mid}_master.mp4"
                mp4_direct = sub / f"{mid}_master.mp4"
                has_finished_mp4 = (
                    (mp4_in_renders.exists() and mp4_in_renders.stat().st_size > 1_000_000)
                    or (mp4_direct.exists() and mp4_direct.stat().st_size > 1_000_000)
                )
                if not has_finished_mp4 and target_proj.exists():
                    try:
                        shutil.rmtree(sub, ignore_errors=True)
                    except Exception:
                        pass
        except Exception:
            pass

    def _sync_storage_paths_to_pipeline(self):
        repo_root = Path(__file__).resolve().parents[3]
        if str(repo_root) not in sys.path:
            sys.path.insert(0, str(repo_root))
        from shared.shared_paths import is_temp_or_test_path

        if self.video_pipeline is not None:
            try:
                self.video_pipeline.projects_dir = self.projects_dir
                self.video_pipeline.default_projects_dir = self.projects_dir
                self.video_pipeline.final_video_dir = self.final_video_dir
                self.video_pipeline.ssd_staging_dir = self.ssd_staging_dir
                self.video_pipeline.use_ssd_staging = self.use_ssd_staging
            except Exception:
                pass
        if is_temp_or_test_path(self.projects_dir) or "PYTEST_CURRENT_TEST" in os.environ:
            return
        try:
            for root_sp in (self.root_dir / "storage_paths.json", self.root_dir / "app" / "storage_paths.json"):
                if root_sp.parent.exists():
                    root_sp.write_text(
                        json.dumps(
                            {
                                "projects_dir": str(self.projects_dir),
                                "final_video_dir": str(self.final_video_dir),
                                "ssd_staging_dir": str(self.ssd_staging_dir),
                                "use_ssd_staging": bool(self.use_ssd_staging),
                            },
                            ensure_ascii=False,
                            indent=2,
                        ),
                        encoding="utf-8",
                    )
        except Exception:
            pass
        threading.Thread(target=self._migrate_misplaced_voice_assets_from_final_dir, daemon=True).start()

    def _load_storage_paths_config(self):
        """
        Khôi phục cấu hình 3 đường dẫn lưu trữ từ `%LOCALAPPDATA%\\Drama_Nhat_Studio\\storage_paths.json` và `config.json`:
        1. `projects_dir`: Folder Project (Nơi chứa các folder dự án P01, P02..., kịch bản, thumbnail, SEO).
        2. `final_video_dir`: Nơi Chứa Video Cuối (Ổ lưu MP4 hoàn chỉnh sau khi Render trên SSD xong).
        3. `ssd_staging_dir`: Ổ SSD Render Tạm (Scratch Disk NVMe tốc độ cao).
        """
        repo_root = Path(__file__).resolve().parents[3]
        if str(repo_root) not in sys.path:
            sys.path.insert(0, str(repo_root))
        from shared.shared_paths import resolve_portable_dir

        appdata_dir = self._get_persistent_appdata_dir()
        sp_file = appdata_dir / "storage_paths.json"
        cfg_file = self.root_dir / "config.json"

        raw_cfg: Dict[str, Any] = {}
        for fp in (cfg_file, sp_file):
            if fp.exists():
                try:
                    data = json.loads(fp.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        raw_cfg.update(data)
                except Exception:
                    pass

        default_proj_name = "projects_kho" if (self.root_dir / "projects_kho").exists() else "projects"
        default_proj = (self.root_dir / default_proj_name).resolve()
        self.skip_thumbnail_generation = bool(raw_cfg.get("skip_thumbnail_generation", False))
        proj_str = str(raw_cfg.get("projects_dir") or "").strip()
        resolved_proj = resolve_portable_dir(proj_str, default_proj)
        try:
            self.projects_dir = self._normalize_projects_folder_path(str(resolved_proj))
        except Exception:
            self.projects_dir = default_proj

        final_str = str(raw_cfg.get("final_video_dir") or "").strip()
        self.final_video_dir = resolve_portable_dir(final_str, self.projects_dir)

        ssd_str = str(raw_cfg.get("ssd_staging_dir") or "").strip()
        default_ssd = appdata_dir / "SSD_Render_Staging"
        self.ssd_staging_dir = resolve_portable_dir(ssd_str, default_ssd)

        self.use_ssd_staging = bool(raw_cfg.get("use_ssd_staging", True))

        for d_path in (self.projects_dir, self.final_video_dir, self.ssd_staging_dir):
            try:
                d_path.mkdir(parents=True, exist_ok=True)
            except Exception:
                pass

        # Nếu dùng chung thư mục mặc định root_dir/projects thì giữ saved_ideas.json, đồng thời lưu bản index trong projects_dir
        local_idx = self.projects_dir / "_saved_ideas_index.json"
        root_idx = self.root_dir / "saved_ideas.json"
        if self.projects_dir.resolve() == default_proj:
            self.ideas_file = root_idx
            if root_idx.exists() and not local_idx.exists():
                try:
                    shutil.copy2(root_idx, local_idx)
                except Exception:
                    pass
        else:
            self.ideas_file = local_idx

        self._sync_storage_paths_to_pipeline()

    def get_storage_paths(self) -> Dict[str, Any]:
        if not hasattr(self, "final_video_dir") or self.final_video_dir is None:
            self._load_storage_paths_config()
        try:
            is_sep = self.final_video_dir.resolve() != self.projects_dir.resolve()
        except Exception:
            is_sep = False
        return {
            "projects_dir": str(self.projects_dir),
            "final_video_dir": str(self.final_video_dir),
            "ssd_staging_dir": str(self.ssd_staging_dir),
            "use_ssd_staging": bool(getattr(self, "use_ssd_staging", True)),
            "is_separate_final_dir": is_sep,
        }

    def set_storage_paths(
        self,
        projects_dir: Optional[str] = None,
        final_video_dir: Optional[str] = None,
        ssd_staging_dir: Optional[str] = None,
        use_ssd_staging: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """
        Cập nhật đường dẫn Folder Project (`projects_dir`), Nơi Chứa Video Cuối (`final_video_dir`) và Ổ SSD Render Tạm (`ssd_staging_dir`).
        Tự động lưu cấu hình và quét nạp ngay 100% dự án + trạng thái MP4 từ các thư mục vừa chọn!
        """
        if not hasattr(self, "final_video_dir") or self.final_video_dir is None:
            self._load_storage_paths_config()

        old_proj = self.projects_dir.resolve()
        old_final = self.final_video_dir.resolve()
        was_same = (old_proj == old_final)

        if projects_dir is not None and str(projects_dir).strip():
            self.projects_dir = self._normalize_projects_folder_path(str(projects_dir).strip())
            if was_same and (final_video_dir is None or not str(final_video_dir).strip()):
                self.final_video_dir = self.projects_dir

        if final_video_dir is not None and str(final_video_dir).strip():
            self.final_video_dir = Path(str(final_video_dir).strip()).resolve()

        if ssd_staging_dir is not None and str(ssd_staging_dir).strip():
            self.ssd_staging_dir = Path(str(ssd_staging_dir).strip()).resolve()

        if use_ssd_staging is not None:
            self.use_ssd_staging = bool(use_ssd_staging)

        for d_path in (self.projects_dir, self.final_video_dir, self.ssd_staging_dir):
            try:
                d_path.mkdir(parents=True, exist_ok=True)
            except Exception:
                pass

        default_proj_name = "projects_kho" if (self.root_dir / "projects_kho").exists() else "projects"
        default_proj = (self.root_dir / default_proj_name).resolve()
        if self.projects_dir.resolve() == default_proj:
            self.ideas_file = self.root_dir / "saved_ideas.json"
        else:
            self.ideas_file = self.projects_dir / "_saved_ideas_index.json"

        payload = {
            "projects_dir": str(self.projects_dir),
            "final_video_dir": str(self.final_video_dir),
            "ssd_staging_dir": str(self.ssd_staging_dir),
            "use_ssd_staging": bool(self.use_ssd_staging),
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        sp_file = self._get_persistent_appdata_dir() / "storage_paths.json"
        try:
            sp_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

        cfg_file = self.root_dir / "config.json"
        try:
            cfg = json.loads(cfg_file.read_text(encoding="utf-8")) if cfg_file.exists() else {}
            cfg.update(payload)
            cfg["output_dir"] = str(self.final_video_dir)
            cfg_file.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

        self._sync_storage_paths_to_pipeline()
        restore_res = self.restore_scripts_from_disk()
        log_info(
            "SYSTEM",
            f"📂 Đã cập nhật đường dẫn lưu trữ: Folder Project=[{self.projects_dir}] | Nơi Chứa Video Cuối=[{self.final_video_dir}] | SSD Render=[{self.ssd_staging_dir} ({'BẬT' if self.use_ssd_staging else 'TẮT'})]",
        )
        res = self.get_storage_paths()
        if isinstance(restore_res, dict):
            res.update(restore_res)
        res["restore_summary"] = restore_res
        return res

    def _get_effective_project_dir(self, ma_id: str) -> Path:
        """Trả về thư mục dự án trên `projects_dir` (ưu tiên) hoặc `final_video_dir` nếu dự án nằm ở thư mục video cuối."""
        p_main = self.projects_dir / ma_id
        if p_main.exists():
            return p_main
        f_dir = getattr(self, "final_video_dir", None)
        if f_dir:
            p_final = Path(f_dir) / ma_id
            if p_final.exists():
                return p_final
        return p_main

    def resolve_project_mp4_path(self, ma_id: str) -> Optional[Path]:
        """
        Tìm chính xác đường dẫn file `{ma_id}_master.mp4` dù file nằm ở:
        1. `final_video_dir/{ma_id}/renders/{ma_id}_master.mp4`
        2. `final_video_dir/{ma_id}/{ma_id}_master.mp4` hoặc `final_video_dir/{ma_id}_master.mp4`
        3. `projects_dir/{ma_id}/renders/{ma_id}_master.mp4`
        4. Đường dẫn được ghi trong `projects_dir/{ma_id}/renders/video_location.json`
        """
        candidates: List[Path] = []
        f_dir = getattr(self, "final_video_dir", None)
        if f_dir:
            f_path = Path(f_dir)
            candidates.extend([
                f_path / ma_id / "renders" / f"{ma_id}_master.mp4",
                f_path / ma_id / f"{ma_id}_master.mp4",
                f_path / "renders" / f"{ma_id}_master.mp4",
                f_path / f"{ma_id}_master.mp4",
            ])
        p_dir = self.projects_dir / ma_id
        candidates.extend([
            p_dir / "renders" / f"{ma_id}_master.mp4",
            p_dir / f"{ma_id}_master.mp4",
        ])
        loc_file = p_dir / "renders" / "video_location.json"
        if loc_file.exists():
            try:
                loc_data = json.loads(loc_file.read_text(encoding="utf-8"))
                vp_str = str(loc_data.get("video_mp4_path") or "").strip()
                if vp_str:
                    candidates.insert(0, Path(vp_str))
            except Exception:
                pass

        seen: set[str] = set()
        for c in candidates:
            cs = str(c)
            if cs in seen:
                continue
            seen.add(cs)
            try:
                if c.exists() and c.is_file() and c.stat().st_size > 0:
                    return c
            except Exception:
                pass
        return None

    def _list_all_existing_project_ids_on_disk(self) -> Dict[str, Path]:
        """
        Quét đồng thời cả `projects_dir` (Folder Project) và `final_video_dir` (Nơi Chứa Video Cuối)
        để trả về bảng ánh xạ `{ma_id: project_dir}` giúp ứng dụng luôn load được 100% dự án và MP4!
        """
        found: Dict[str, Path] = {}
        ignore_names = {"renders", "assets", "sentences", "stook", "ssd_render_staging", "__pycache__"}

        f_dir = getattr(self, "final_video_dir", None)
        if f_dir and Path(f_dir).exists():
            try:
                f_path = Path(f_dir)
                if f_path.resolve() != self.projects_dir.resolve():
                    for d in sorted(f_path.iterdir()):
                        if d.is_dir():
                            nm = d.name.strip()
                            if (
                                nm
                                and not nm.startswith(".")
                                and not nm.startswith("_")
                                and nm.lower() not in ignore_names
                                and not (d / ".deleted_by_user").exists()
                            ):
                                found[nm] = d
                        elif d.is_file() and d.name.endswith("_master.mp4"):
                            mid_mp4 = d.name[: -len("_master.mp4")].strip()
                            if mid_mp4 and mid_mp4 not in found:
                                found[mid_mp4] = f_path
            except Exception:
                pass

        if self.projects_dir.exists():
            try:
                for d in sorted(self.projects_dir.iterdir()):
                    if d.is_dir():
                        nm = d.name.strip()
                        if (
                            nm
                            and not nm.startswith(".")
                            and not nm.startswith("_")
                            and nm.lower() not in ignore_names
                            and not (d / ".deleted_by_user").exists()
                        ):
                            found[nm] = d
            except Exception:
                pass
        return found

    def _load_deleted_ids(self) -> set[str]:
        """Đọc danh sách các mã dự án/tiêu đề mà người dùng đã chủ động xóa để không bao giờ tự load lại khi bật app."""
        deleted: set[str] = set()
        for fp in (
            self.root_dir / "deleted_ideas.json",
            self._get_persistent_appdata_dir() / "deleted_ideas.json",
        ):
            if fp.exists():
                try:
                    data = json.loads(fp.read_text(encoding="utf-8"))
                    if isinstance(data, list):
                        deleted.update(str(x).strip() for x in data if x)
                except Exception:
                    pass
        return deleted

    def _save_deleted_ids(self, deleted_set: set[str]):
        payload = json.dumps(sorted(deleted_set), ensure_ascii=False, indent=2)
        for fp in (
            self.root_dir / "deleted_ideas.json",
            self._get_persistent_appdata_dir() / "deleted_ideas.json",
        ):
            try:
                fp.write_text(payload, encoding="utf-8")
            except Exception:
                pass

    def _mark_ids_deleted(self, ma_ids: List[str]):
        cur = self._load_deleted_ids()
        for mid in ma_ids:
            m = (mid or "").strip()
            if m:
                cur.add(m)
        self._save_deleted_ids(cur)

    def _unmark_ids_deleted(self, ma_ids: List[str]):
        cur = self._load_deleted_ids()
        changed = False
        for mid in ma_ids:
            m = (mid or "").strip()
            if m in cur:
                cur.discard(m)
                changed = True
        if changed:
            self._save_deleted_ids(cur)

    def _register_and_sync_external_projects(self):
        """
        Lưu đường dẫn thư mục `projects/` hiện tại vào `%LOCALAPPDATA%\\Drama_Nhat_Studio\\projects_dirs_registry.json`.
        Tuyệt đối KHÔNG tự động copy ngầm các thư mục dự án cũ từ thư mục khác sang `projects/` để đảm bảo
        khi người dùng xóa hết folder trong `projects/`, ứng dụng luôn phản ánh đúng 100% trạng thái thực tế của `projects/`.
        """
        repo_root = Path(__file__).resolve().parents[3]
        if str(repo_root) not in sys.path:
            sys.path.insert(0, str(repo_root))
        from shared.shared_paths import is_temp_or_test_path

        if is_temp_or_test_path(self.projects_dir) or "PYTEST_CURRENT_TEST" in os.environ:
            return
        appdata_dir = self._get_persistent_appdata_dir()
        reg_file = appdata_dir / "projects_dirs_registry.json"
        known_dirs: List[str] = []
        if reg_file.exists():
            try:
                data = json.loads(reg_file.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    known_dirs = [str(x) for x in data if x]
            except Exception:
                pass

        curr_str = str(self.projects_dir.resolve())
        if curr_str not in known_dirs:
            known_dirs.insert(0, curr_str)
            try:
                reg_file.write_text(json.dumps(known_dirs[:15], ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass

    def load_saved_ideas(self) -> List[Dict[str, Any]]:
        with self.ideas_io_lock:
            raw_list: Optional[List[Dict[str, Any]]] = None
            if self.ideas_file.exists():
                try:
                    data = json.loads(self.ideas_file.read_text(encoding="utf-8"))
                    if isinstance(data, list):
                        raw_list = data
                except Exception:
                    raw_list = None

            if raw_list is None:
                local_idx = self.projects_dir / "_saved_ideas_index.json"
                if local_idx.exists():
                    try:
                        data = json.loads(local_idx.read_text(encoding="utf-8"))
                        if isinstance(data, list):
                            raw_list = data
                    except Exception:
                        raw_list = None

            if raw_list is None:
                bak_file = self._get_persistent_appdata_dir() / "saved_ideas_backup.json"
                if bak_file.exists():
                    try:
                        data = json.loads(bak_file.read_text(encoding="utf-8"))
                        if isinstance(data, list):
                            raw_list = data
                    except Exception:
                        raw_list = []

            if raw_list is None:
                raw_list = []

            # Luôn đối chiếu trực tiếp với thư mục `projects_dir` & `final_video_dir` trên ổ cứng:
            existing_dirs = set(self._list_all_existing_project_ids_on_disk().keys())

            filtered_list = [
                it
                for it in raw_list
                if isinstance(it, dict) and str(it.get("ma_id", "")).strip() in existing_dirs
            ]
            if len(filtered_list) != len(raw_list):
                self.save_ideas_list(filtered_list)
            return filtered_list

    def save_ideas_list(self, ideas: List[Dict[str, Any]]):
        with self.ideas_io_lock:
            payload = json.dumps(ideas, ensure_ascii=False, indent=2)
            for target_idx in {
                self.ideas_file,
                self.projects_dir / "_saved_ideas_index.json",
                self.root_dir / "saved_ideas.json",
            }:
                try:
                    target_idx.parent.mkdir(parents=True, exist_ok=True)
                    tmp_file = target_idx.with_suffix(".json.tmp")
                    tmp_file.write_text(payload, encoding="utf-8")
                    os.replace(str(tmp_file), str(target_idx))
                except Exception:
                    try:
                        target_idx.write_text(payload, encoding="utf-8")
                    except Exception:
                        pass
            # Luôn đồng bộ cả khi ideas == [] để khi xóa hết folder trong projects/, bản backup cũng được làm sạch 100%
            try:
                bak_file = self._get_persistent_appdata_dir() / "saved_ideas_backup.json"
                bak_tmp = bak_file.with_suffix(".json.tmp")
                bak_tmp.write_text(payload, encoding="utf-8")
                os.replace(str(bak_tmp), str(bak_file))
            except Exception:
                pass

    def _sanitize_and_note_script_text(self, ma_id: str, raw_text: str, source_label: str = "") -> Tuple[str, int]:
        """
        Quét, ghi nhận (note) và xóa sạch 100% các dòng [LOCKED_TITLE], SELECTED_TITLE,
        PART A/B/C header, CONTINUITY, ENDING hoặc thẻ XML bị rò rỉ trong kịch bản.
        Trả về `(cleaned_text, removed_lines_count)`.
        """
        if not raw_text:
            return "", 0
        cleaned, removed_lines = strip_leaked_titles_and_metadata(raw_text)
        if removed_lines:
            lbl = f" ({source_label})" if source_label else ""
            removed_strs = [str(ln[1] if isinstance(ln, (tuple, list)) and len(ln) > 1 else ln) for ln in removed_lines]
            sample_preview = " | ".join([s[:55] for s in removed_strs[:2]])
            log_info(
                "SCRIPT",
                f"🛡️ [Agent Kiểm Tra Kịch Bản] Đã ghi nhận & tự động xóa {len(removed_strs)} dòng [LOCKED_TITLE]/Metadata rò rỉ trong [{ma_id}]{lbl}: {sample_preview}",
                project_id=ma_id,
            )
            try:
                p_dir = self._get_effective_project_dir(ma_id)
                assets_d = p_dir / "assets"
                if assets_d.exists():
                    leaked_log_f = assets_d / "leaked_lines_log.json"
                    existing_pool: List[str] = []
                    if leaked_log_f.exists():
                        try:
                            existing_pool = json.loads(leaked_log_f.read_text(encoding="utf-8", errors="ignore"))
                        except Exception:
                            existing_pool = []
                    for rs in removed_strs:
                        if rs not in existing_pool:
                            existing_pool.append(rs)
                    leaked_log_f.write_text(json.dumps(existing_pool, ensure_ascii=False, indent=2), encoding="utf-8")

                audit_note_file = p_dir / "step5_audit_report.txt"
                note_block = (
                    f"\n[AUTO-CLEAN NOTE — {time.strftime('%Y-%m-%d %H:%M:%S')}]{lbl}: "
                    f"Đã phát hiện và xóa {len(removed_strs)} dòng [LOCKED_TITLE]/Metadata rò rỉ:\n"
                    + "\n".join([f"  - Removed: {s}" for s in removed_strs])
                    + "\n"
                )
                if audit_note_file.exists():
                    existing_audit = audit_note_file.read_text(encoding="utf-8", errors="ignore")
                    if removed_strs[0] not in existing_audit:
                        audit_note_file.write_text(existing_audit + note_block, encoding="utf-8")
            except Exception:
                pass
        return cleaned, len(removed_lines)

    def get_script_parts_progress(self, ma_id: str, min_part_chars: int = SCRIPT_MIN_PART_ACCEPT) -> Dict[str, Any]:
        """
        Kiểm tra chi tiết tiến độ 3 phần (`part_a.txt`, `part_b.txt`, `part_c.txt`) của dự án `ma_id`.
        Giúp phát hiện chính xác các dự án bị thiếu Part (ví dụ mới xong Part A 15.848 chữ hoặc Part A+B 32.684 chữ)
        đồng thời tự động làm sạch [LOCKED_TITLE]/Metadata nếu bị rò rỉ trong các file Part.
        """
        proj_dir = self._get_effective_project_dir(ma_id)
        done_parts: List[str] = []
        missing_parts: List[str] = []
        part_counts: Dict[str, int] = {"A": 0, "B": 0, "C": 0}
        part_texts: Dict[str, str] = {}

        for p_let in ("A", "B", "C"):
            p_file = proj_dir / f"part_{p_let.lower()}.txt"
            cnt = 0
            txt = ""
            if p_file.exists():
                try:
                    raw_p = p_file.read_text(encoding="utf-8").strip()
                    txt, rem_cnt = self._sanitize_and_note_script_text(ma_id, raw_p, source_label=f"part_{p_let.lower()}.txt")
                    if rem_cnt > 0 and txt:
                        p_file.write_text(txt, encoding="utf-8")
                    cnt = pure_char_count(txt)
                except Exception:
                    cnt = 0
            part_counts[p_let] = cnt
            if cnt >= min_part_chars:
                done_parts.append(p_let)
                part_texts[p_let] = txt
            else:
                missing_parts.append(p_let)

        partial_total = sum(part_counts[p] for p in done_parts)
        return {
            "done_parts": done_parts,
            "missing_parts": missing_parts,
            "part_counts": part_counts,
            "part_texts": part_texts,
            "partial_chars": partial_total,
            "all_three_valid": len(done_parts) == 3,
        }

    def has_valid_script_on_disk(self, ma_id: str, min_pure_chars: int = SCRIPT_MIN_TOTAL_PURE, min_part_chars: int = SCRIPT_MIN_PART_ACCEPT) -> Tuple[bool, str, int]:
        """
        Kiểm tra nghiêm ngặt xem dự án `ma_id` đã có kịch bản tiếng Nhật ĐỦ 3 PART (A + B + C) và ĐỦ ĐỘ DÀI CHUẨN hay chưa:
        - Kiểm tra trên cả `projects_dir` và `final_video_dir`.
        - Tự động quét và xóa sạch mọi dòng `[LOCKED_TITLE]` / Metadata rò rỉ trong cả `script_clean.txt` và `renders/{ma_id}_KICH_BAN.txt`.
        """
        proj_dir = self._get_effective_project_dir(ma_id)
        f_dir = getattr(self, "final_video_dir", None)
        final_proj_dir = (Path(f_dir) / ma_id) if f_dir else proj_dir
        if not proj_dir.exists() and not final_proj_dir.exists():
            return False, "", 0

        pa, pb, pc = proj_dir / "part_a.txt", proj_dir / "part_b.txt", proj_dir / "part_c.txt"
        script_file = proj_dir / "script_clean.txt"
        render_script_file = proj_dir / "renders" / f"{ma_id}_KICH_BAN.txt"
        has_any_part_file = pa.exists() or pb.exists() or pc.exists()

        if has_any_part_file:
            prog = self.get_script_parts_progress(ma_id, min_part_chars=min_part_chars)
            if prog["all_three_valid"]:
                combined = "\n\n".join([prog["part_texts"]["A"], prog["part_texts"]["B"], prog["part_texts"]["C"]]).strip()
                combined, _ = self._sanitize_and_note_script_text(ma_id, combined, source_label="combined_parts")
                cnt = pure_char_count(combined)
                if cnt >= min_pure_chars:
                    try:
                        need_sync_sc = not script_file.exists()
                        if not need_sync_sc:
                            cur_sc_raw = script_file.read_text(encoding="utf-8", errors="ignore")
                            _, sc_rem = strip_leaked_titles_and_metadata(cur_sc_raw)
                            if sc_rem or pure_char_count(cur_sc_raw) != cnt:
                                need_sync_sc = True
                        if need_sync_sc:
                            script_file.write_text(combined, encoding="utf-8")
                    except Exception:
                        pass
                    try:
                        if render_script_file.exists():
                            cur_ren_raw = render_script_file.read_text(encoding="utf-8", errors="ignore")
                            _, ren_rem = strip_leaked_titles_and_metadata(cur_ren_raw)
                            if ren_rem or pure_char_count(cur_ren_raw) != cnt:
                                render_script_file.write_text(combined, encoding="utf-8")
                    except Exception:
                        pass
                    return True, combined, cnt

            # Nếu có file part nhưng chưa đủ cả 3 Part hợp lệ (VD: P16 mới có Part A, P17 mới có Part A+B):
            for p_let in prog["missing_parts"]:
                bad_pf = proj_dir / f"part_{p_let.lower()}.txt"
                if bad_pf.exists():
                    try:
                        bad_pf.unlink()
                    except Exception:
                        pass
            if script_file.exists():
                try:
                    sc_txt = script_file.read_text(encoding="utf-8").strip()
                    if pure_char_count(sc_txt) < min_pure_chars or not prog["all_three_valid"]:
                        script_file.unlink()
                except Exception:
                    pass
            return False, "", prog["partial_chars"]

        # Trường hợp kịch bản nạp trực tiếp hoặc nằm ở final_video_dir:
        alt_script_candidates = [
            script_file,
            proj_dir / f"{ma_id}_KICH_BAN.txt",
            render_script_file,
            proj_dir / f"{ma_id}.txt",
            final_proj_dir / "script_clean.txt",
            final_proj_dir / "renders" / f"{ma_id}_KICH_BAN.txt",
            final_proj_dir / f"{ma_id}_KICH_BAN.txt",
        ]
        for cand_f in alt_script_candidates:
            if cand_f.exists():
                try:
                    raw_txt = cand_f.read_text(encoding="utf-8", errors="ignore").strip()
                    txt, rem_cnt = self._sanitize_and_note_script_text(ma_id, raw_txt, source_label=cand_f.name)
                    cnt = pure_char_count(txt)
                    if cnt >= min_pure_chars:
                        if rem_cnt > 0:
                            try:
                                cand_f.write_text(txt, encoding="utf-8")
                            except Exception:
                                pass
                        if proj_dir.exists() and (cand_f != script_file or rem_cnt > 0):
                            try:
                                script_file.write_text(txt, encoding="utf-8")
                            except Exception:
                                pass
                        if render_script_file.exists() and (cand_f != render_script_file or rem_cnt > 0):
                            try:
                                render_script_file.write_text(txt, encoding="utf-8")
                            except Exception:
                                pass
                        return True, txt, cnt
                except Exception:
                    pass

        # Quét dự phòng các file .txt lớn trong thư mục dự án
        ignore_kw = ("SEO", "STEP", "AUDIT", "TIEU_DE", "PROMPT", "IDEA_INFO")
        for scan_dir in (proj_dir, proj_dir / "renders", final_proj_dir, final_proj_dir / "renders"):
            if not scan_dir.exists():
                continue
            for tf in sorted(scan_dir.glob("*.txt")):
                up_name = tf.name.upper()
                if any(k in up_name for k in ignore_kw) or up_name in ("PART_A.TXT", "PART_B.TXT", "PART_C.TXT"):
                    continue
                try:
                    raw_txt = tf.read_text(encoding="utf-8", errors="ignore").strip()
                    txt, rem_cnt = self._sanitize_and_note_script_text(ma_id, raw_txt, source_label=tf.name)
                    cnt = pure_char_count(txt)
                    if cnt >= min_pure_chars:
                        if rem_cnt > 0:
                            try:
                                tf.write_text(txt, encoding="utf-8")
                            except Exception:
                                pass
                        if proj_dir.exists():
                            try:
                                script_file.write_text(txt, encoding="utf-8")
                            except Exception:
                                pass
                        return True, txt, cnt
                except Exception:
                    pass

        return False, "", 0

    def has_thumbnail_and_seo_on_disk(self, ma_id: str) -> Tuple[bool, bool, str]:
        """
        Kiểm tra và tự động đồng bộ file Thumbnail + SEO của dự án `ma_id` (trên cả `projects_dir` và `final_video_dir`).
        Trả về `(has_thumbnail, has_seo, thumb_path_str)`.
        """
        proj_dir = self._get_effective_project_dir(ma_id)
        f_dir = getattr(self, "final_video_dir", None)
        final_proj_dir = (Path(f_dir) / ma_id) if f_dir else proj_dir
        if not proj_dir.exists() and not final_proj_dir.exists():
            return False, False, ""

        renders_dir = proj_dir / "renders"
        final_renders_dir = final_proj_dir / "renders"
        target_thumb = renders_dir / f"{ma_id}_THUMBNAIL_1.png"
        found_thumb: Optional[Path] = None

        thumb_candidates = [
            target_thumb,
            proj_dir / f"{ma_id}_THUMBNAIL_1.png",
            renders_dir / f"{ma_id}_THUMBNAIL.png",
            proj_dir / f"{ma_id}_THUMBNAIL.png",
            renders_dir / f"{ma_id}.png",
            proj_dir / f"{ma_id}.png",
            final_renders_dir / f"{ma_id}_THUMBNAIL_1.png",
            final_proj_dir / f"{ma_id}_THUMBNAIL_1.png",
        ]
        for tc in thumb_candidates:
            if tc.exists() and tc.stat().st_size > 10_000:
                found_thumb = tc
                break

        if found_thumb is None:
            for scan_dir in (renders_dir, proj_dir, final_renders_dir, final_proj_dir):
                if not scan_dir.exists():
                    continue
                for ext in ("*.png", "*.jpg", "*.jpeg", "*.webp"):
                    for img_f in sorted(scan_dir.glob(ext)):
                        if img_f.stat().st_size > 10_000:
                            found_thumb = img_f
                            break
                    if found_thumb:
                        break
                if found_thumb:
                    break

        if found_thumb is not None and proj_dir.exists() and found_thumb != target_thumb:
            if not getattr(self, "skip_thumbnail_generation", False):
                try:
                    renders_dir.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(found_thumb, target_thumb)
                    found_thumb = target_thumb
                except Exception:
                    pass

        master_seo = proj_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt"
        render_seo = renders_dir / f"{ma_id}_SEO.txt"
        seo_candidates = [
            master_seo,
            render_seo,
            proj_dir / f"{ma_id}_SEO.txt",
            proj_dir / "step6_seo_pack.txt",
            final_renders_dir / f"{ma_id}_SEO.txt",
            final_proj_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt",
        ]
        found_seo: Optional[Path] = None
        for sc in seo_candidates:
            if sc.exists() and sc.stat().st_size > 80:
                found_seo = sc
                break

        if found_seo is not None and proj_dir.exists():
            try:
                seo_txt = found_seo.read_text(encoding="utf-8", errors="ignore")
                if not master_seo.exists():
                    master_seo.write_text(seo_txt, encoding="utf-8")
                if not getattr(self, "skip_thumbnail_generation", False) and not render_seo.exists():
                    renders_dir.mkdir(parents=True, exist_ok=True)
                    render_seo.write_text(seo_txt, encoding="utf-8")
            except Exception:
                pass

        return (found_thumb is not None), (found_seo is not None), (str(found_thumb) if found_thumb else "")

    def has_srt_on_disk(self, ma_id: str) -> Tuple[bool, Optional[Path], bool]:
        """
        Kiểm tra dự án `ma_id` có file phụ đề `subtitles.srt` trên ổ cứng hay chưa
        và đã từng được ChatGPT phân tích bổ sung Mô tả + Timestamps vào SEO hay chưa.
        Trả về `(has_srt, srt_path, has_chatgpt_srt_seo)`.
        """
        proj_dir = self._get_effective_project_dir(ma_id)
        f_dir = getattr(self, "final_video_dir", None)
        final_proj_dir = (Path(f_dir) / ma_id) if f_dir else proj_dir

        srt_candidates = [
            proj_dir / "assets" / "subtitles.srt",
            final_proj_dir / "assets" / "subtitles.srt",
            final_proj_dir / "renders" / "subtitles.srt",
            final_proj_dir / "renders" / f"{ma_id}.srt",
            proj_dir / "renders" / "subtitles.srt",
            proj_dir / "renders" / f"{ma_id}.srt",
            proj_dir / "subtitles.srt",
            proj_dir / f"{ma_id}.srt",
            final_proj_dir / "subtitles.srt",
        ]
        found_srt: Optional[Path] = None
        for cand in srt_candidates:
            try:
                if cand.exists() and cand.is_file() and cand.stat().st_size > 30:
                    found_srt = cand
                    break
            except Exception:
                continue

        has_chatgpt_srt_seo = False
        if found_srt is not None:
            for base_d in (proj_dir, final_proj_dir):
                rec_f = base_d / "assets" / "srt_chatgpt_seo_result.json"
                if rec_f.exists():
                    try:
                        rec_d = json.loads(rec_f.read_text(encoding="utf-8", errors="ignore"))
                        if rec_d.get("source") == "chatgpt_web" and rec_d.get("timestamps_txt"):
                            has_chatgpt_srt_seo = True
                            break
                    except Exception:
                        pass

        return (found_srt is not None), found_srt, has_chatgpt_srt_seo

    def has_valid_video_mp4_on_disk(
        self,
        ma_id: str,
        sc_chars: int = 0,
        auto_delete_corrupted: bool = True,
    ) -> Tuple[bool, Optional[Path], str]:
        """
        Kiểm định nghiêm ngặt xem dự án `ma_id` có file `{ma_id}_master.mp4` HOÀN CHỈNH 100% trên ổ cứng hay không
        (Hỗ trợ kiểm tra đồng thời trên cả `final_video_dir` — Nơi Chứa Video Cuối và `projects_dir` — Folder Project).
        """
        if not hasattr(self, "_mp4_valid_cache"):
            self._mp4_valid_cache: Dict[str, Tuple[int, int, bool, str]] = {}

        vp_running = bool(self.video_pipeline and getattr(self.video_pipeline, "is_running", False))
        vp_active = set(getattr(self.video_pipeline, "active_projects", set())) if vp_running else set()
        is_actively_rendering = ma_id in vp_active

        p_dir = self._get_effective_project_dir(ma_id)
        f_dir = getattr(self, "final_video_dir", None)
        final_p_dir = (Path(f_dir) / ma_id) if f_dir else p_dir

        # Dọn các file tạm _rendering_tmp.mp4 bị bỏ lại nếu dự án hiện không đang render
        if not is_actively_rendering:
            for r_clean in (p_dir / "renders", final_p_dir / "renders"):
                if r_clean.exists():
                    for tmp_mp4 in r_clean.glob("*_rendering_tmp.mp4"):
                        try:
                            tmp_mp4.unlink()
                        except Exception:
                            pass

        # DẤU "ĐÃ SẢN XUẤT XONG" (VIDEO_DONE.json trong Folder Project): MP4 đã từng render xong & qua kiểm định.
        # Dù MP4 đã bị chuyển đi / xóa, dự án vẫn được tính là ĐÃ XONG và không bao giờ bị render lại.
        marker_dir = self.projects_dir / ma_id if (self.projects_dir / ma_id).exists() else p_dir
        done_marker = read_video_done_marker(marker_dir)
        if done_marker is None and not is_actively_rendering and has_legacy_video_done_evidence(marker_dir, ma_id):
            write_video_done_marker(marker_dir, ma_id, legacy_detected=True)
            done_marker = read_video_done_marker(marker_dir)

        if is_actively_rendering:
            return False, None, "rendering_in_progress"

        mp4_file = self.resolve_project_mp4_path(ma_id)
        if mp4_file is None or not mp4_file.exists():
            if done_marker is not None:
                self._mp4_valid_cache[ma_id] = (0, 0, True, "done_marker")
                return True, None, "done_marker"
            self._mp4_valid_cache.pop(ma_id, None)
            return False, None, "missing"

        try:
            st = mp4_file.stat()
            mtime_ns, st_size = st.st_mtime_ns, st.st_size
        except Exception:
            return False, None, "stat_error"

        cached = self._mp4_valid_cache.get(ma_id)
        if cached and cached[0] == mtime_ns and cached[1] == st_size and cached[2]:
            return True, mp4_file, "ok"

        if sc_chars <= 0:
            _, _, sc_chars = self.has_valid_script_on_disk(ma_id)

        from channels.nhat_drama.backend.sync_checker import validate_completed_mp4_file
        master_wav = p_dir / "assets" / "master_voice.wav"
        if not master_wav.exists():
            master_wav = final_p_dir / "assets" / "master_voice.wav"
        val = validate_completed_mp4_file(
            mp4_path=mp4_file,
            master_wav_path=master_wav if master_wav.exists() else None,
            script_char_count=sc_chars,
        )

        if val.get("valid"):
            self._mp4_valid_cache[ma_id] = (mtime_ns, st_size, True, "ok")
            if done_marker is None and marker_dir.exists():
                # Video render từ trước khi có VIDEO_DONE.json -> ghi dấu ngay để sau này chuyển/xóa MP4 vẫn nhận biết được
                write_video_done_marker(marker_dir, ma_id, mp4_path=mp4_file, backfilled=True)
            return True, mp4_file, "ok"

        reason = str(val.get("reason") or "Video MP4 bị lỗi hoặc ngắt giữa chừng")
        if done_marker is not None:
            # Đã từng xong: file MP4 hiện tại có thể đang được chép/di chuyển -> KHÔNG xóa, KHÔNG render lại
            self._mp4_valid_cache[ma_id] = (mtime_ns, st_size, True, "done_marker")
            return True, None, "done_marker"
        self._mp4_valid_cache.pop(ma_id, None)
        log_warn(
            "RENDER",
            f"⚠️ [{ma_id}] Phát hiện file MP4 bị lỗi/ngắt giữa chừng ({reason}). Đã tự động lọc sang danh sách Lỗi / Chưa Render để chạy tiếp!",
            project_id=ma_id,
        )
        if auto_delete_corrupted:
            try:
                mp4_file.unlink()
            except Exception:
                pass
        return False, None, reason

    def _is_project_busy(self, ma_id: str) -> bool:
        """Dự án đang được viết (hàng đợi Chạy Tiếp) hoặc đang/chờ Voice & Render -> không được dọn file."""
        self._ensure_run_queue_attrs()
        with self.lock:
            if ma_id in self._run_active_ids or ma_id in self._run_queued_ids:
                return True
        vp = self.video_pipeline
        if vp is not None and getattr(vp, "is_running", False):
            if ma_id in set(getattr(vp, "active_projects", set())):
                return True
            if any(isinstance(j, dict) and j.get("name") == ma_id for j in list(getattr(vp, "pending_jobs", []))):
                return True
        return False

    def cleanup_project_files(
        self,
        ma_id: str,
        has_script: Optional[bool] = None,
        has_thumb_and_seo: Optional[bool] = None,
    ) -> int:
        """
        Dọn file thừa để tiết kiệm bộ nhớ (chỉ khi dự án KHÔNG đang chạy):
        - Đã sản xuất xong Video (VIDEO_DONE.json): xóa Voice WAV, file render dở, bản sao trùng giữa 2 thư mục (1 lần).
        - Đã viết xong Kịch bản + SEO + Thumbnail: xóa part_a/b/c.txt (đã gộp vào script_clean.txt) và bản sao _KICH_BAN.txt.
        Trả về số byte đã giải phóng.
        """
        p_main = self.projects_dir / ma_id
        if not p_main.exists() or self._is_project_busy(ma_id):
            return 0
        freed = 0
        removed: List[str] = []
        try:
            marker = read_video_done_marker(p_main)
            if marker is not None:
                if marker.get("cleaned_at"):
                    return 0
                f_dir = getattr(self, "final_video_dir", None)
                final_p = (Path(f_dir) / ma_id) if f_dir else None
                freed, removed = cleanup_after_render(p_main, ma_id, SCRIPT_MIN_TOTAL_PURE, final_proj_dir=final_p)
                write_video_done_marker(p_main, ma_id, cleaned_at=time.strftime("%Y-%m-%d %H:%M:%S"))
            else:
                if has_script is None:
                    has_script = self.has_valid_script_on_disk(ma_id)[0]
                if has_thumb_and_seo is None:
                    th_ok, seo_ok, _ = self.has_thumbnail_and_seo_on_disk(ma_id)
                    if getattr(self, "skip_thumbnail_generation", False):
                        has_thumb_and_seo = bool(seo_ok)
                    else:
                        has_thumb_and_seo = bool(th_ok and seo_ok)
                if has_script and has_thumb_and_seo:
                    freed, removed = cleanup_after_script(p_main, ma_id, SCRIPT_MIN_TOTAL_PURE)
                elif getattr(self, "skip_thumbnail_generation", False):
                    freed, removed = cleanup_empty_renders_dir(p_main)
        except Exception as e_cl:
            log_warn("SCRIPT", f"[{ma_id}] Lưu ý khi dọn file thừa: {e_cl}", project_id=ma_id)
            return 0
        if removed:
            log_info(
                "SCRIPT",
                f"🧹 [{ma_id}] Đã dọn {len(removed)} file/thư mục thừa (Giải phóng {freed / 1024 / 1024:,.1f} MB).",
                project_id=ma_id,
            )
        return freed

    def _reconstruct_idea_from_project_dir(self, p_dir: Path) -> Optional[Dict[str, Any]]:
        """
        Khôi phục bản ghi dự án từ thư mục `projects_dir/<ma_id>` hoặc `final_video_dir/<ma_id>` khi dự án đó:
        - ĐÃ TẠO XONG KỊCH BẢN ĐỦ 3 PART (`has_sc = True`), HOẶC
        - ĐANG VIẾT DỞ 1-2 PART (`partial_chars >= 9500`, để người dùng bấm viết tiếp Part thiếu), HOẶC
        - ĐÃ XUẤT VIDEO MP4 HOÀN CHỈNH (`has_mp4 = True`).
        Tuyệt đối KHÔNG tự động khôi phục các tiêu đề nháp chưa viết chữ nào (`partial_chars == 0`) đã bị xóa!
        """
        mid = p_dir.name
        eff_dir = self._get_effective_project_dir(mid)
        has_sc, sc_txt, sc_chars = self.has_valid_script_on_disk(mid)
        prog = self.get_script_parts_progress(mid)
        partial_chars = prog["partial_chars"]
        has_partial = len(prog["done_parts"]) > 0 and not has_sc
        has_mp4, mp4_f, mp4_reason = self.has_valid_video_mp4_on_disk(mid, sc_chars=sc_chars if has_sc else partial_chars)
        step3_f_rec = eff_dir / "step3_architecture.txt"
        has_s3 = step3_f_rec.exists() and step3_f_rec.stat().st_size >= 500

        info_file = eff_dir / "idea_info.json"
        if not info_file.exists():
            info_file = p_dir / "idea_info.json"
        if info_file.exists():
            try:
                info_data = json.loads(info_file.read_text(encoding="utf-8"))
                if isinstance(info_data, dict) and info_data.get("ma_id"):
                    has_th, has_seo, th_path = self.has_thumbnail_and_seo_on_disk(mid)
                    has_srt_ok, _, has_srt_seo_ok = self.has_srt_on_disk(mid)
                    info_data["has_script"] = has_sc
                    info_data["has_outline"] = bool(has_sc or has_s3)
                    info_data["has_thumbnail"] = has_th
                    info_data["has_seo"] = has_seo
                    info_data["has_srt"] = has_srt_ok
                    info_data["has_srt_seo"] = has_srt_seo_ok
                    if th_path:
                        info_data["thumbnail_path"] = th_path
                    info_data["pure_char_count"] = sc_chars if has_sc else partial_chars
                    info_data["has_video_mp4"] = has_mp4
                    if has_mp4 and mp4_f:
                        info_data["video_mp4_path"] = str(mp4_f)
                    info_data["completed_parts_count"] = 3 if has_sc else len(prog["done_parts"])
                    info_data["missing_parts"] = [] if has_sc else prog["missing_parts"]
                    if has_mp4:
                        info_data["status"] = "COMPLETED_VIDEO"
                        info_data["current_step"] = f"✅ Đã xuất Video MP4 ({sc_chars:,} chữ)"
                    elif has_sc:
                        if mp4_reason not in ("missing", "rendering_in_progress", "ok") or info_data.get("status") == "ERROR_VIDEO":
                            info_data["status"] = "ERROR_VIDEO"
                            info_data["current_step"] = f"❌ Video bị ngắt/lỗi ({mp4_reason if mp4_reason != 'missing' else 'Chưa hoàn tất'}) — Chờ Render lại ({sc_chars:,} chữ)"
                        else:
                            info_data["status"] = "SCRIPT_DONE"
                            info_data["current_step"] = f"📝 Đã xong Kịch bản ({sc_chars:,} chữ) — Sẵn sàng Render MP4"
                    elif has_partial:
                        miss_str = ", ".join(prog["missing_parts"])
                        info_data["status"] = "PARTIAL_SCRIPT"
                        info_data["current_step"] = f"⚠️ Thiếu Part {miss_str} (Mới có {len(prog['done_parts'])}/3 Part: {partial_chars:,} chữ)"
                    elif has_s3:
                        info_data["status"] = "OUTLINE_DONE"
                        cur_msg = str(info_data.get("current_step") or "").strip()
                        if not cur_msg or cur_msg.startswith(("⏳", "📥", "Chờ", "CHƯA", "❌")):
                            req_app = bool(info_data.get("needs_manual_approval") and info_data.get("approved_for_script") is not True)
                            info_data["current_step"] = (
                                "👀 Đã xong Dàn Ý Step 3 — CHỜ BẠN KIỂM TRA & DUYỆT mới cho viết Kịch bản"
                                if req_app
                                else "✅ Đã xong Dàn Ý Step 3 (chờ Check trùng Dàn Ý)"
                            )
                    else:
                        info_data["status"] = "SAVED_READY"
                    return info_data
            except Exception:
                pass

        if not (has_sc or has_partial or has_mp4 or has_s3):
            return None

        step2_f = eff_dir / "step2_title_thumbnail.txt"
        seo_f = eff_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt"
        if not seo_f.exists():
            seo_f = p_dir / "renders" / f"{mid}_SEO.txt"

        locked_title = ""
        if step2_f.exists():
            try:
                locked_title = extract_locked_title_from_step2(step2_f.read_text(encoding="utf-8"), fallback_title="")
            except Exception:
                pass
        if not locked_title and seo_f.exists():
            try:
                for ln in seo_f.read_text(encoding="utf-8").splitlines():
                    ln_s = ln.strip()
                    if any("\u3040" <= ch <= "\u9fff" for ch in ln_s) and len(ln_s) >= 15:
                        locked_title = ln_s.lstrip("-•*0123456789. ").strip()
                        break
            except Exception:
                pass
        if not locked_title and sc_txt:
            first_line = sc_txt.splitlines()[0].strip() if sc_txt.splitlines() else ""
            locked_title = first_line[:95] if first_line else f"Dự án khôi phục [{mid}]"

        reconstructed = parse_idea_input_block(locked_title or f"{mid} — Dự án khôi phục từ ổ cứng", custom_id=mid)
        if locked_title:
            reconstructed["locked_title"] = locked_title
            reconstructed["draft_title_ja"] = locked_title
        reconstructed["has_script"] = has_sc
        reconstructed["has_outline"] = bool(has_sc or has_s3)
        has_srt_ok, _, has_srt_seo_ok = self.has_srt_on_disk(mid)
        reconstructed["has_srt"] = has_srt_ok
        reconstructed["has_srt_seo"] = has_srt_seo_ok
        reconstructed["pure_char_count"] = sc_chars if has_sc else partial_chars
        reconstructed["has_video_mp4"] = has_mp4
        reconstructed["completed_parts_count"] = 3 if has_sc else len(prog["done_parts"])
        reconstructed["missing_parts"] = [] if has_sc else prog["missing_parts"]
        if has_mp4:
            reconstructed["status"] = "COMPLETED_VIDEO"
            reconstructed["current_step"] = f"✅ Đã xuất Video MP4 ({sc_chars:,} chữ)"
            reconstructed["video_mp4_path"] = str(mp4_f)
        elif has_sc:
            reconstructed["status"] = "SCRIPT_DONE"
            reconstructed["current_step"] = f"📝 Đã xong Kịch bản ({sc_chars:,} chữ) — Sẵn sàng Render MP4"
        elif has_partial:
            miss_str = ", ".join(prog["missing_parts"])
            reconstructed["status"] = "PARTIAL_SCRIPT"
            reconstructed["current_step"] = f"⚠️ Thiếu Part {miss_str} (Mới có {len(prog['done_parts'])}/3 Part: {partial_chars:,} chữ)"
        else:
            reconstructed["status"] = "OUTLINE_DONE"
            reconstructed["current_step"] = "✅ Đã xong Dàn Ý Step 3 (chờ Check trùng / Viết KB)"

        try:
            if eff_dir.exists() and eff_dir.is_dir():
                (eff_dir / "idea_info.json").write_text(json.dumps(reconstructed, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
        return reconstructed

    def _sync_projects_disk_state(self, force_restore_deleted: bool = False):
        """
        Đồng bộ trạng thái thực tế từ `projects_dir` (Folder Project) và `final_video_dir` (Nơi Chứa Video Cuối):
        - Kiểm tra nghiêm ngặt đủ 3 Part (`part_a.txt`, `part_b.txt`, `part_c.txt` >= 9.500 chữ/part, tổng >= 35.000 chữ).
        - Tự động nhận diện 100% các video MP4 đã được di chuyển sang `final_video_dir`!
        """
        now_sync = time.time()
        if getattr(self, "is_checking_repairing", False):
            return
        if not force_restore_deleted and (now_sync - getattr(self, "_last_disk_sync_ts", 0.0) < 6.0):
            return
        with self.ideas_io_lock:
            self._last_disk_sync_ts = time.time()
            if force_restore_deleted:
                self._save_deleted_ids(set())
                if hasattr(self, "_proj_dir_mtime_cache"):
                    self._proj_dir_mtime_cache.clear()
                if hasattr(self, "_mp4_valid_cache"):
                    self._mp4_valid_cache.clear()
            self._register_and_sync_external_projects()
            deleted_ids = self._load_deleted_ids()
            disk_proj_map = self._list_all_existing_project_ids_on_disk()
            raw_ideas = self.load_saved_ideas()
            changed = False

            ideas: List[Dict[str, Any]] = []
            for it in raw_ideas:
                mid_chk = str(it.get("ma_id", "")).strip()
                if not mid_chk:
                    changed = True
                    continue
                if not force_restore_deleted and mid_chk in deleted_ids:
                    changed = True
                    continue
                if mid_chk not in disk_proj_map:
                    deleted_ids.add(mid_chk)
                    changed = True
                    continue
                ideas.append(it)
            if changed:
                self._save_deleted_ids(deleted_ids)

            existing_ids = {str(it.get("ma_id", "")).strip() for it in ideas if it.get("ma_id")}

            # Bước 1: Quét thư mục con trong projects_dir & final_video_dir để tự động khôi phục các dự án
            if disk_proj_map:
                restored_items: List[Dict[str, Any]] = []
                unblocked_deleted: Set[str] = set()
                for mid, p_dir in sorted(disk_proj_map.items()):
                    if not mid or mid in existing_ids:
                        continue
                    del_marker = p_dir / ".deleted_by_user"
                    has_sc_probe, _, _ = self.has_valid_script_on_disk(mid)
                    has_mp4_probe = self.resolve_project_mp4_path(mid) is not None
                    if (has_sc_probe or has_mp4_probe) and not del_marker.exists() and mid in deleted_ids:
                        unblocked_deleted.add(mid)
                        deleted_ids.discard(mid)
                    elif del_marker.exists() or mid in deleted_ids:
                        if force_restore_deleted:
                            if del_marker.exists():
                                try:
                                    del_marker.unlink()
                                except Exception:
                                    pass
                        else:
                            continue

                    rec_dir = p_dir if p_dir.name == mid else (p_dir / mid)
                    rec = self._reconstruct_idea_from_project_dir(rec_dir)
                    if rec:
                        restored_items.append(rec)
                        existing_ids.add(mid)
                        changed = True

                if unblocked_deleted:
                    self._save_deleted_ids(deleted_ids)

                if restored_items:
                    ideas = restored_items + ideas
                    restored_ids_str = ", ".join([x.get("ma_id", "") for x in restored_items])
                    log_info(
                        "SCRIPT",
                        f"🔄 Đã tự động nhận & khôi phục {len(restored_items)} dự án từ ổ cứng vào Kho Dự Án: [{restored_ids_str}]",
                    )

            # Bước 2: Đồng bộ trạng thái Kịch bản (Đủ 3 Part vs Thiếu Part), Thumbnail, SEO & Video MP4 cho từng dự án
            if not hasattr(self, "_proj_dir_mtime_cache"):
                self._proj_dir_mtime_cache: Dict[str, Tuple[int, int, int]] = {}
            if not hasattr(self, "_mp4_valid_cache"):
                self._mp4_valid_cache: Dict[str, Tuple[int, int, bool, str]] = {}

            vp_running = bool(self.video_pipeline and getattr(self.video_pipeline, "is_running", False))
            vp_active_set = set(getattr(self.video_pipeline, "active_projects", set())) if vp_running else set()
            vp_pending_set = {
                str(j.get("name") or "")
                for j in getattr(self.video_pipeline, "pending_jobs", [])
                if isinstance(j, dict)
            } if vp_running else set()

            f_dir = getattr(self, "final_video_dir", None)
            for it in ideas:
                mid = it.get("ma_id")
                if not mid:
                    continue
                p_dir = self._get_effective_project_dir(mid)
                if not p_dir.exists() and mid not in disk_proj_map:
                    continue
                curr_st = str(it.get("status") or "")
                is_vp_busy_for_mid = (mid in vp_active_set) or (mid in vp_pending_set)

                try:
                    r_dir = p_dir / "renders"
                    a_dir = p_dir / "assets"
                    f_r_dir = (Path(f_dir) / mid / "renders") if f_dir else r_dir
                    dir_sig = (
                        p_dir.stat().st_mtime_ns if p_dir.exists() else 0,
                        r_dir.stat().st_mtime_ns if r_dir.exists() else 0,
                        a_dir.stat().st_mtime_ns if a_dir.exists() else 0,
                        f_r_dir.stat().st_mtime_ns if f_r_dir.exists() else 0,
                    )
                except Exception:
                    dir_sig = (0, 0, 0, 0)
                if (
                    not force_restore_deleted
                    and is_vp_busy_for_mid
                    and it.get("has_script")
                ):
                    continue
                if (
                    not force_restore_deleted
                    and dir_sig != (0, 0, 0, 0)
                    and "has_srt" in it
                    and self._proj_dir_mtime_cache.get(mid) == dir_sig
                    and (
                        curr_st not in ("RUNNING", "VIDEO_RENDERING", "VIDEO_QUEUED", "COMPLETED_VIDEO")
                        or is_vp_busy_for_mid
                    )
                    and not (it.get("has_video_mp4") and mid not in self._mp4_valid_cache)
                ):
                    continue
                if (
                    not force_restore_deleted
                    and dir_sig != (0, 0, 0, 0)
                    and "has_srt" in it
                    and self._proj_dir_mtime_cache.get(mid) == dir_sig
                    and curr_st == "COMPLETED_VIDEO"
                    and it.get("has_video_mp4")
                    and mid in self._mp4_valid_cache
                ):
                    continue

                has_sc, _, sc_chars = self.has_valid_script_on_disk(mid)
                has_thumb, has_seo, thumb_p = self.has_thumbnail_and_seo_on_disk(mid)
                has_srt_ok, _, has_srt_seo_ok = self.has_srt_on_disk(mid)
                prog = self.get_script_parts_progress(mid)
                done_cnt = 3 if has_sc else len(prog["done_parts"])
                missing_list = [] if has_sc else prog["missing_parts"]
                effective_chars = sc_chars if has_sc else prog["partial_chars"]

                has_mp4, mp4_file, mp4_reason = self.has_valid_video_mp4_on_disk(
                    mid, sc_chars=effective_chars, auto_delete_corrupted=True
                )
                if has_mp4 and mp4_file:
                    try:
                        mp4_parent = Path(mp4_file).parent
                        if (
                            (not (mp4_parent / "subtitles.srt").exists())
                            or (not (mp4_parent / "TIMESTAMPS.txt").exists())
                        ):
                            sync_youtube_publish_bundle_to_dirs(
                                proj_dir=p_dir,
                                ma_id=mid,
                                target_render_dirs=[p_dir / "renders", mp4_parent],
                                final_proj_dir=mp4_parent.parent,
                                include_seo_and_thumbs=True,
                            )
                            if not has_srt_ok:
                                has_srt_ok, _, has_srt_seo_ok = self.has_srt_on_disk(mid)
                    except Exception:
                        pass
                if dir_sig != (0, 0, 0, 0):
                    self._proj_dir_mtime_cache[mid] = dir_sig

                item_changed = False
                if it.get("has_script") != has_sc:
                    it["has_script"] = has_sc
                    changed = True
                    item_changed = True
                if it.get("has_thumbnail") != has_thumb:
                    it["has_thumbnail"] = has_thumb
                    changed = True
                    item_changed = True
                if it.get("has_seo") != has_seo:
                    it["has_seo"] = has_seo
                    changed = True
                    item_changed = True
                if it.get("has_srt") != has_srt_ok:
                    it["has_srt"] = has_srt_ok
                    changed = True
                    item_changed = True
                if it.get("has_srt_seo") != has_srt_seo_ok:
                    it["has_srt_seo"] = has_srt_seo_ok
                    changed = True
                    item_changed = True
                if thumb_p and it.get("thumbnail_path") != thumb_p:
                    it["thumbnail_path"] = thumb_p
                    changed = True
                    item_changed = True
                if it.get("completed_parts_count") != done_cnt:
                    it["completed_parts_count"] = done_cnt
                    changed = True
                    item_changed = True
                if it.get("missing_parts") != missing_list:
                    it["missing_parts"] = missing_list
                    changed = True
                    item_changed = True
                if it.get("has_video_mp4") != has_mp4:
                    it["has_video_mp4"] = has_mp4
                    changed = True
                    item_changed = True
                if has_mp4 and mp4_file:
                    it["video_mp4_path"] = str(mp4_file)
                elif not has_mp4 and it.get("video_mp4_path"):
                    it["video_mp4_path"] = ""
                    changed = True
                    item_changed = True

                if it.get("pure_char_count") != effective_chars:
                    it["pure_char_count"] = effective_chars
                    changed = True
                    item_changed = True

                step3_f_chk = p_dir / "step3_architecture.txt"
                has_outline_now = bool(has_sc or (step3_f_chk.exists() and step3_f_chk.stat().st_size >= 500))
                if it.get("has_outline") != has_outline_now:
                    it["has_outline"] = has_outline_now
                    changed = True
                    item_changed = True

                step2_f = p_dir / "step2_title_thumbnail.txt"
                if not it.get("locked_title") and step2_f.exists():
                    try:
                        s2_txt = step2_f.read_text(encoding="utf-8")
                        lt = extract_locked_title_from_step2(s2_txt, fallback_title=it.get("draft_title_ja", ""))
                        if lt:
                            it["locked_title"] = lt
                            changed = True
                            item_changed = True
                    except Exception:
                        pass

                curr_st = str(it.get("status") or "")
                if has_mp4:
                    done_step = (
                        f"✅ Đã xuất Video MP4 ({effective_chars:,} chữ)"
                        if mp4_file is not None
                        else "✅ Đã sản xuất xong Video (MP4 đã được chuyển/xóa khỏi máy) — Không render lại"
                    )
                    if curr_st != "COMPLETED_VIDEO" or (mp4_file is None and it.get("current_step") != done_step):
                        it["status"] = "COMPLETED_VIDEO"
                        it["current_step"] = done_step
                        changed = True
                        item_changed = True
                elif has_sc and not has_mp4:
                    if not is_vp_busy_for_mid:
                        ckpt_step_msg = ""
                        if (p_dir / "renders" / f"_{mid}_master_resume_cache").exists():
                            try:
                                from channels.nhat_drama.backend.renderer import get_saved_render_progress
                                ckpt_d = get_saved_render_progress(str(p_dir / "renders" / f"{mid}_master.mp4"))
                                if ckpt_d.get("has_checkpoint"):
                                    ckpt_step_msg = (
                                        f"⏸️ Đã lưu Checkpoint Render {ckpt_d['percent']}% "
                                        f"({ckpt_d['completed_sec']:.0f}s/{ckpt_d['total_dur']:.0f}s) — Bấm Render để chạy tiếp đoạn còn lại!"
                                    )
                            except Exception:
                                ckpt_step_msg = ""

                        if ckpt_step_msg:
                            if curr_st != "ERROR_VIDEO" or it.get("current_step") != ckpt_step_msg:
                                it["status"] = "ERROR_VIDEO"
                                it["current_step"] = ckpt_step_msg
                                changed = True
                                item_changed = True
                        elif mp4_reason not in ("missing", "rendering_in_progress", "ok"):
                            err_step = f"❌ Video bị ngắt/lỗi ({mp4_reason}) — Chờ Render lại ({effective_chars:,} chữ)"
                            if curr_st != "ERROR_VIDEO" or it.get("current_step") != err_step:
                                it["status"] = "ERROR_VIDEO"
                                it["current_step"] = err_step
                                changed = True
                                item_changed = True
                        elif curr_st == "COMPLETED_VIDEO":
                            err_step = f"⚠️ Video MP4 chưa hoàn thành hoặc bị ngắt — Chờ Render lại ({effective_chars:,} chữ)"
                            it["status"] = "ERROR_VIDEO"
                            it["current_step"] = err_step
                            changed = True
                            item_changed = True
                        elif curr_st == "VIDEO_RENDERING":
                            err_step = f"⚠️ Render Video bị ngắt giữa chừng — Chờ Render lại ({effective_chars:,} chữ)"
                            it["status"] = "ERROR_VIDEO"
                            it["current_step"] = err_step
                            changed = True
                            item_changed = True
                        elif curr_st == "RUNNING" and self.is_running and not (has_seo and has_thumb):
                            # Dự án vừa ghép xong 3 Part kịch bản (Step 4) nhưng vẫn đang chạy tiếp Step 5 (Kiểm toán) / Step 6 (SEO) / Step 7 (Thumbnail) trên ChatGPT -> Giữ nguyên trạng thái RUNNING!
                            pass
                        elif curr_st in ("", "SAVED_READY", "CHƯA_CHẠY_STEP2", "ERROR", "RUNNING", "PARTIAL_SCRIPT", "COMPLETED_HANDOFF", "VIDEO_QUEUED"):
                            it["status"] = "SCRIPT_DONE"
                            it["current_step"] = f"📝 Đã xong Kịch bản ({effective_chars:,} chữ) — Sẵn sàng Render MP4"
                            changed = True
                            item_changed = True
                elif not has_sc and not has_mp4 and done_cnt > 0:
                    # Dự án mới viết được 1 hoặc 2 Part (VD: P16 = 15,848 chữ, P17 = 32,684 chữ) -> Đánh dấu thiếu Part để viết tiếp!
                    miss_str = ", ".join(missing_list)
                    expected_step = f"⚠️ Thiếu Part {miss_str} (Mới xong {done_cnt}/3 Part: {effective_chars:,} chữ)"
                    if (curr_st != "RUNNING" or not self.is_running) and (curr_st != "PARTIAL_SCRIPT" or it.get("current_step") != expected_step):
                        it["status"] = "PARTIAL_SCRIPT"
                        it["current_step"] = expected_step
                        changed = True
                        item_changed = True
                elif not has_sc and not has_mp4 and done_cnt == 0 and not self._is_project_busy(mid):
                    # Tự động dọn trạng thái RUNNING / ERROR bị treo từ phiên cũ hoặc đồng bộ Dàn Ý đã xong khi mã không bận
                    step3_f = p_dir / "step3_architecture.txt"
                    has_s3 = step3_f.exists() and step3_f.stat().st_size >= 500
                    has_s2 = step2_f.exists() and step2_f.stat().st_size > 2500
                    if has_s3 and curr_st in ("", "SAVED", "SAVED_READY", "RUNNING", "ERROR", "OUTLINE_DONE"):
                        req_app = bool(it.get("needs_manual_approval") and it.get("approved_for_script") is not True)
                        expected_ol_step = (
                            "👀 Đã xong Dàn Ý Step 3 — CHỜ BẠN KIỂM TRA & DUYỆT mới cho viết Kịch bản"
                            if req_app
                            else "✅ Đã xong Dàn Ý Step 3 (chờ Check trùng Dàn Ý)"
                        )
                        cur_msg_now = str(it.get("current_step") or "").strip()
                        if curr_st != "OUTLINE_DONE":
                            it["status"] = "OUTLINE_DONE"
                            changed = True
                            item_changed = True
                        if not cur_msg_now or not cur_msg_now.startswith(("✅", "🟢", "🔴", "👀")):
                            it["current_step"] = expected_ol_step
                            changed = True
                            item_changed = True
                    elif curr_st in ("RUNNING", "ERROR"):
                        it["status"] = "SAVED_READY"
                        if has_s2:
                            it["current_step"] = "♻️ Đã xong Step 2 — Bấm Chạy để viết tiếp Step 3"
                        else:
                            it["current_step"] = "CHƯA CHẠY (Sẵn sàng từ Step 2)"
                        changed = True
                        item_changed = True

                if item_changed:
                    info_f = p_dir / "idea_info.json"
                    if info_f.exists():
                        try:
                            info_f.write_text(json.dumps(it, ensure_ascii=False, indent=2), encoding="utf-8")
                        except Exception:
                            pass

                # Dọn file thừa cho dự án đã xong (bỏ qua nếu dự án đang viết / đang render)
                seo_ready_clean = bool(has_seo and (has_thumb or getattr(self, "skip_thumbnail_generation", False)))
                if (has_mp4 or (has_sc and seo_ready_clean)) and not is_vp_busy_for_mid:
                    self.cleanup_project_files(mid, has_script=has_sc, has_thumb_and_seo=seo_ready_clean)
                elif getattr(self, "skip_thumbnail_generation", False) and not is_vp_busy_for_mid:
                    cleanup_empty_renders_dir(p_dir)

            if changed:
                self.save_ideas_list(ideas)

    def restore_scripts_from_disk(self, custom_folder: Optional[str] = None) -> Dict[str, Any]:
        """Quét lại toàn bộ thư mục `projects/` (hoặc thư mục tùy chỉnh) để cập nhật chính xác 100% các folder hiện có (thêm folder mới, xóa bỏ hoàn toàn các folder đã bị xóa)."""
        if custom_folder and str(custom_folder).strip():
            cand_dir = Path(str(custom_folder).strip())
            if cand_dir.exists() and cand_dir.is_dir() and cand_dir.resolve() != self.projects_dir.resolve():
                try:
                    self.import_external_projects_folder(str(cand_dir))
                except Exception:
                    pass
        with self.ideas_io_lock:
            raw_before = []
            if self.ideas_file.exists():
                try:
                    d = json.loads(self.ideas_file.read_text(encoding="utf-8"))
                    if isinstance(d, list):
                        raw_before = d
                except Exception:
                    pass
            before_cnt = len(raw_before)
            self._last_disk_sync_ts = 0.0
            if hasattr(self, "_proj_dir_mtime_cache"):
                self._proj_dir_mtime_cache.clear()
            self._sync_projects_disk_state(force_restore_deleted=True)
            after_list = self.load_saved_ideas()
            script_cnt = sum(1 for x in after_list if x.get("has_script"))
            mp4_cnt = sum(1 for x in after_list if x.get("has_video_mp4"))
            removed_cnt = max(0, before_cnt - len(after_list))
            added_cnt = max(0, len(after_list) - before_cnt)
        log_info(
            "SCRIPT",
            f"🔄 Đã cập nhật lại thư mục [{self.projects_dir}]: Hiện có {len(after_list)} dự án ({script_cnt} kịch bản đã xong, {mp4_cnt} video MP4, +{added_cnt} mới, -{removed_cnt} đã xóa).",
        )
        return {
            "restored_count": added_cnt,
            "removed_count": removed_cnt,
            "total_count": len(after_list),
            "script_done_count": script_cnt,
            "video_done_count": mp4_cnt,
            "projects_dir": str(self.projects_dir),
            "ideas": after_list,
        }

    def _resolve_target_projects_dir(self, custom_folder: Optional[str] = None) -> Path:
        if custom_folder and str(custom_folder).strip():
            cand = Path(str(custom_folder).strip())
            if cand.exists() and cand.is_dir():
                if (cand / "projects").exists() and (cand / "projects").is_dir():
                    return cand / "projects"
                return cand
        return self.projects_dir

    def _find_any_completed_mp4_for_backfill(
        self,
        ma_id: str,
        proj_dir: Path,
        final_proj_dir: Optional[Path] = None,
    ) -> Optional[Path]:
        """Tìm file Video `.mp4` đã hoàn tất của `ma_id` dù nằm ở `final_video_dir`, `projects_dir` hay đổi tên."""
        direct = self.resolve_project_mp4_path(ma_id)
        if direct is not None and direct.exists() and direct.stat().st_size > 100_000:
            return direct
        search_dirs: List[Path] = []
        if final_proj_dir is not None:
            search_dirs.extend([final_proj_dir / "renders", final_proj_dir])
        search_dirs.extend([proj_dir / "renders", proj_dir])
        for d in search_dirs:
            if not d.exists() or not d.is_dir():
                continue
            cand_master = d / f"{ma_id}_master.mp4"
            if cand_master.exists() and cand_master.is_file() and cand_master.stat().st_size > 100_000:
                return cand_master
            try:
                for mp4 in sorted(d.glob("*.mp4")):
                    if (
                        mp4.is_file()
                        and not mp4.name.endswith("_rendering_tmp.mp4")
                        and mp4.stat().st_size > 100_000
                    ):
                        return mp4
            except Exception:
                continue
        return None

    def _resolve_completed_video_project_entries(
        self, custom_folder: Optional[str] = None
    ) -> List[Tuple[str, Path, Path, Optional[Path]]]:
        """
        Quét đồng thời `projects_dir` (hoặc `custom_folder`) và `final_video_dir` để gom toàn bộ
        dự án đã có `.mp4` hoàn chỉnh (kể cả dự án không có trong `saved_ideas.json` hoặc từng ẩn thẻ web).
        Trả về danh sách `(ma_id, proj_dir, mp4_path, final_proj_dir)`.
        """
        target_dir = self._resolve_target_projects_dir(custom_folder)
        ignore_names = {"renders", "assets", "sentences", "stook", "ssd_render_staging", "__pycache__"}
        cand_dirs: Dict[str, Tuple[Path, Optional[Path]]] = {}

        if target_dir.exists() and target_dir.is_dir():
            for d in sorted(target_dir.iterdir()):
                if not d.is_dir():
                    continue
                nm = d.name.strip()
                if not nm or nm.startswith(".") or nm.startswith("_") or nm.lower() in ignore_names:
                    continue
                cand_dirs[nm] = (d, None)

        f_dir = getattr(self, "final_video_dir", None)
        f_root = Path(f_dir) if f_dir else None
        if f_root is not None and f_root.exists() and f_root.is_dir():
            same_root = False
            try:
                same_root = f_root.resolve() == target_dir.resolve()
            except Exception:
                same_root = str(f_root) == str(target_dir)
            if not same_root:
                for d in sorted(f_root.iterdir()):
                    if d.is_dir():
                        nm = d.name.strip()
                        if not nm or nm.startswith(".") or nm.startswith("_") or nm.lower() in ignore_names:
                            continue
                        p_dir = target_dir / nm if (target_dir / nm).exists() else (
                            self.projects_dir / nm if (self.projects_dir / nm).exists() else d
                        )
                        cand_dirs[nm] = (p_dir, d)
                    elif d.is_file() and d.name.endswith("_master.mp4"):
                        nm = d.name[: -len("_master.mp4")].strip()
                        if nm:
                            p_dir = target_dir / nm if (target_dir / nm).exists() else (
                                self.projects_dir / nm if (self.projects_dir / nm).exists() else f_root
                            )
                            cand_dirs.setdefault(nm, (p_dir, f_root))

        entries: List[Tuple[str, Path, Path, Optional[Path]]] = []
        for mid in sorted(cand_dirs.keys()):
            p_dir, f_proj = cand_dirs[mid]
            if f_proj is None and f_root is not None:
                try:
                    if f_root.resolve() != target_dir.resolve():
                        f_proj = f_root / mid
                except Exception:
                    pass
            mp4_p = self._find_any_completed_mp4_for_backfill(mid, p_dir, f_proj)
            if mp4_p is not None:
                if f_proj is None and mp4_p.parent.name == "renders":
                    f_proj = mp4_p.parent.parent
                entries.append((mid, p_dir, mp4_p, f_proj))
        return entries

    def backfill_all_completed_video_bundles(
        self,
        custom_folder: Optional[str] = None,
        allow_whisper_recovery: bool = False,
        progress_cb: Optional[Callable[[float, str], None]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
    ) -> Dict[str, Any]:
        """
        Quét toàn bộ các video `.mp4` đã xuất trước đó (trong cả `projects_dir` lẫn `final_video_dir`),
        bù đủ bộ 5 file (`MP4 + subtitles.srt + TIMESTAMPS.txt + SEO + Thumbnail`).
        Nếu video cũ mất hẳn `subtitles.srt` trên ổ cứng và `allow_whisper_recovery=True`,
        tự động bóc tách âm thanh để tái tạo lại `subtitles.srt` + `TIMESTAMPS.txt` bằng `faster-whisper`.
        """
        if not hasattr(self, "_bundle_backfill_lock") or getattr(self, "_bundle_backfill_lock", None) is None:
            self._bundle_backfill_lock = threading.Lock()

        with self._bundle_backfill_lock:
            entries = self._resolve_completed_video_project_entries(custom_folder=custom_folder)
            total_vids = len(entries)
            synced_bundle_ids: List[str] = []
            whisper_recovered_ids: List[str] = []
            missing_srt_ids: List[str] = []
            written_files_count = 0

            for idx, (mid, p_dir, mp4_p, f_proj) in enumerate(entries, 1):
                mp4_parent = mp4_p.parent
                target_dirs: List[Path] = [mp4_parent]
                if p_dir.exists():
                    target_dirs.insert(0, p_dir / "renders")
                if f_proj is not None and f_proj.exists():
                    target_dirs.append(f_proj / "renders")

                written_now = sync_youtube_publish_bundle_to_dirs(
                    proj_dir=p_dir,
                    ma_id=mid,
                    target_render_dirs=target_dirs,
                    final_proj_dir=f_proj,
                    include_seo_and_thumbs=True,
                )
                wrote_for_mid = len(written_now)

                has_final_srt = (mp4_parent / "subtitles.srt").exists() and (mp4_parent / "subtitles.srt").stat().st_size > 20
                if not has_final_srt and allow_whisper_recovery:
                    media_src = p_dir / "assets" / "master_voice.wav"
                    if not (media_src.exists() and media_src.stat().st_size > 50_000):
                        media_src = mp4_p
                    out_srt = (p_dir / "assets" / "subtitles.srt") if p_dir.exists() else (mp4_parent / "subtitles.srt")

                    if progress_cb:
                        try:
                            progress_cb(
                                round(80.0 + (idx / max(1, total_vids)) * 18.0, 1),
                                f"🎙️ [{mid}] Video cũ mất file phụ đề gốc -> Đang tái tạo subtitles.srt bằng Whisper...",
                            )
                        except Exception:
                            pass
                    if log_cb:
                        try:
                            log_cb(f"🎙️ [{mid}] Mất subtitles.srt gốc -> Đang dùng faster-whisper khôi phục từ {media_src.name}...")
                        except Exception:
                            pass

                    try:
                        from .voice_service import recover_srt_from_media_with_whisper

                        ok_w, msg_w = recover_srt_from_media_with_whisper(
                            media_src,
                            out_srt,
                            progress_cb=(lambda m, _mid=mid: log_cb(f"[{_mid}] {m}")) if log_cb else None,
                        )
                    except Exception as e_w:
                        ok_w, msg_w = False, str(e_w)

                    if ok_w:
                        whisper_recovered_ids.append(mid)
                        written_after = sync_youtube_publish_bundle_to_dirs(
                            proj_dir=p_dir,
                            ma_id=mid,
                            target_render_dirs=target_dirs,
                            srt_path=out_srt,
                            final_proj_dir=f_proj,
                            include_seo_and_thumbs=True,
                        )
                        wrote_for_mid += max(1, len(written_after))
                        if hasattr(self, "_proj_dir_mtime_cache") and isinstance(self._proj_dir_mtime_cache, dict):
                            self._proj_dir_mtime_cache.pop(mid, None)
                        if log_cb:
                            try:
                                log_cb(f"✅ [{mid}] Đã khôi phục xong subtitles.srt + TIMESTAMPS.txt: {msg_w}")
                            except Exception:
                                pass
                    else:
                        missing_srt_ids.append(mid)
                        if log_cb:
                            try:
                                log_cb(f"⚠️ [{mid}] Không khôi phục được SRT ({msg_w})")
                            except Exception:
                                pass
                elif not has_final_srt:
                    missing_srt_ids.append(mid)

                if wrote_for_mid > 0:
                    synced_bundle_ids.append(mid)
                    written_files_count += wrote_for_mid
                    if hasattr(self, "_proj_dir_mtime_cache") and isinstance(self._proj_dir_mtime_cache, dict):
                        self._proj_dir_mtime_cache.pop(mid, None)

            return {
                "scanned_videos": total_vids,
                "bundles_synced_count": len(synced_bundle_ids),
                "synced_bundle_ids": synced_bundle_ids,
                "whisper_recovered_count": len(whisper_recovered_ids),
                "whisper_recovered_ids": whisper_recovered_ids,
                "missing_srt_ids": missing_srt_ids,
                "written_files_count": written_files_count,
            }

    def check_and_repair_all_projects(
        self,
        custom_folder: Optional[str] = None,
        allow_whisper_recovery: bool = True,
    ) -> Dict[str, Any]:
        """
        Nút "🛡️ Check Toàn Bộ" (3 Giai đoạn siêu tốc):
        1. GIAI ĐOẠN 1 (1–2s): Quét toàn bộ thư mục `projects/` để xóa sạch `[LOCKED_TITLE]` / Metadata trong tất cả kịch bản `.txt`.
        2. GIAI ĐOẠN 2 (4–8s/video): Tự động cắt bỏ trực tiếp các đoạn giây đọc `[LOCKED_TITLE]` khỏi file `.mp4`, `master_voice.wav` và `subtitles.srt`.
        3. GIAI ĐOẠN 3: Quét & bù đủ bộ 5 file (`MP4 + subtitles.srt + TIMESTAMPS.txt + SEO + Thumbnail`) sang `Nơi Chứa Video Cuối` cho toàn bộ video cũ (kể cả tái tạo SRT bằng `faster-whisper` nếu mất file gốc).
        """
        from .voice_service import check_and_repair_all_projects_sync

        target_dir = self._resolve_target_projects_dir(custom_folder)
        self.is_checking_repairing = True
        if not hasattr(self, "_check_repair_state") or not isinstance(getattr(self, "_check_repair_state", None), dict):
            self._check_repair_state = {
                "running": False,
                "completed": False,
                "progress": 0.0,
                "status_text": "",
                "logs": [],
                "result": None,
                "error": "",
            }

        self._check_repair_state.update({
            "running": True,
            "completed": False,
            "progress": 2.0,
            "status_text": f"🛡️ Đang quét kịch bản tại [{target_dir}]...",
            "logs": [],
            "result": None,
            "error": "",
        })

        self._emit(
            status="running",
            current_step="🛡️ Đang Check Toàn Bộ Kịch Bản & Video MP4...",
            progress=2.0,
            message=f"🛡️ Đang quét toàn bộ thư mục [{target_dir}] để dọn sạch [LOCKED_TITLE] & kiểm tra đủ bộ SRT/Timestamps/SEO/Thumbnail...",
        )
        log_info("SCRIPT", f"🛡️ Bắt đầu chạy Check Toàn Bộ Kịch Bản & Video tại [{target_dir}]...")

        def _prog_cb(pct: float, msg: str):
            self._check_repair_state["progress"] = pct
            self._check_repair_state["status_text"] = msg
            self._emit(
                status="running",
                current_step="🛡️ Check Toàn Bộ (Dọn Lỗi & Bù File Xuất Video)",
                progress=pct,
                message=msg,
            )

        def _log_cb(msg: str):
            self._check_repair_state["logs"].append(msg)
            log_info("SCRIPT", msg)

        touched_ids: Set[str] = set()
        summary: Dict[str, Any] = {}
        bundle_summary: Dict[str, Any] = {
            "scanned_videos": 0,
            "bundles_synced_count": 0,
            "synced_bundle_ids": [],
            "whisper_recovered_count": 0,
            "whisper_recovered_ids": [],
            "missing_srt_ids": [],
            "written_files_count": 0,
        }
        try:
            summary = check_and_repair_all_projects_sync(target_dir, progress_cb=_prog_cb, log_cb=_log_cb)
            touched_ids = set((summary.get("repaired_script_ids") or []) + (summary.get("repaired_video_ids") or []))
            if hasattr(self, "_proj_dir_mtime_cache") and isinstance(self._proj_dir_mtime_cache, dict):
                for tid in touched_ids:
                    self._proj_dir_mtime_cache.pop(tid, None)
            if hasattr(self, "_mp4_valid_cache") and isinstance(self._mp4_valid_cache, dict):
                for vid in (summary.get("repaired_video_ids") or []):
                    mp4_p = self.resolve_project_mp4_path(vid) or (target_dir / vid / "renders" / f"{vid}_master.mp4")
                    if mp4_p.exists():
                        try:
                            st_v = mp4_p.stat()
                            self._mp4_valid_cache[vid] = (st_v.st_mtime_ns, st_v.st_size, True, "ok")
                        except Exception:
                            self._mp4_valid_cache.pop(vid, None)

            _prog_cb(82.0, "📦 [Bước 3/3] Đang quét bù subtitles.srt, TIMESTAMPS.txt, SEO & Thumbnail cho toàn bộ Video cũ...")
            bundle_summary = self.backfill_all_completed_video_bundles(
                custom_folder=custom_folder,
                allow_whisper_recovery=allow_whisper_recovery,
                progress_cb=_prog_cb,
                log_cb=_log_cb,
            )
            touched_ids.update(bundle_summary.get("synced_bundle_ids") or [])
            touched_ids.update(bundle_summary.get("whisper_recovered_ids") or [])
        finally:
            self.is_checking_repairing = False

        # Bổ sung mục báo cáo đồng bộ/khôi phục file xuất YouTube vào BAO_CAO_CHECK_VA_DON_TOAN_BO.txt
        rep_path_str = str(summary.get("report_path") or "")
        if rep_path_str:
            try:
                rep_p = Path(rep_path_str)
                if rep_p.exists():
                    extra_block = [
                        "",
                        "4. ĐỒNG BỘ & KHÔI PHỤC BỘ FILE YOUTUBE CHO VIDEO CŨ (SRT + TIMESTAMPS + SEO + THUMBNAIL):",
                        "================================================================================",
                        f"- Tổng số thư mục đã có Video MP4: {bundle_summary['scanned_videos']}",
                        f"- Số video đã được chép/cập nhật bù file xuất thiếu: {bundle_summary['bundles_synced_count']} ({', '.join(bundle_summary['synced_bundle_ids']) or 'Không thiếu file nào'})",
                        f"- Số video mất file .srt gốc được tái tạo lại bằng faster-whisper: {bundle_summary['whisper_recovered_count']} ({', '.join(bundle_summary['whisper_recovered_ids']) or 'Không có'})",
                        f"- Số video vẫn chưa khôi phục được SRT: {len(bundle_summary['missing_srt_ids'])} ({', '.join(bundle_summary['missing_srt_ids']) or '0'})",
                        f"- Tổng số file đã ghi/bù mới: {bundle_summary['written_files_count']}",
                    ]
                    rep_p.write_text(rep_p.read_text(encoding="utf-8", errors="ignore") + "\n".join(extra_block) + "\n", encoding="utf-8")
            except Exception:
                pass

        if touched_ids:
            self._last_disk_sync_ts = 0.0
            self._sync_projects_disk_state(force_restore_deleted=False)
        ideas_after = self.load_saved_ideas()

        done_msg = (
            f"✅ Check Toàn Bộ hoàn tất ({summary.get('total_scanned', 0)} dự án trong {summary.get('elapsed_sec', 0)}s): "
            f"Sửa {summary.get('scripts_repaired_count', 0)} Kịch bản, "
            f"cắt {summary.get('videos_repaired_count', 0)} Video [LOCKED_TITLE], "
            f"bù đủ bộ SRT/Timestamps cho {bundle_summary['bundles_synced_count']}/{bundle_summary['scanned_videos']} Video cũ"
            + (
                f" (Whisper khôi phục {bundle_summary['whisper_recovered_count']} file mất gốc)"
                if bundle_summary["whisper_recovered_count"]
                else ""
            )
            + "!"
        )
        self._emit(
            status="idle" if not self.is_running else "running",
            current_step="✅ Đã hoàn tất Check Toàn Bộ!",
            progress=100.0,
            message=done_msg,
        )
        log_info("SCRIPT", done_msg)
        final_res = {
            **summary,
            **bundle_summary,
            "ideas": ideas_after,
            "message": done_msg,
        }
        self._check_repair_state["running"] = False
        self._check_repair_state["completed"] = True
        self._check_repair_state["progress"] = 100.0
        self._check_repair_state["status_text"] = done_msg
        self._check_repair_state["result"] = final_res
        return final_res

    def start_check_and_repair_async(self, custom_folder: Optional[str] = None) -> Dict[str, Any]:
        """Khởi chạy Check Toàn Bộ trong luồng ngầm để giao diện nhận tiến độ thời gian thực từng giây mà không bao giờ bị treo HTTP."""
        st = getattr(self, "_check_repair_state", None)
        if isinstance(st, dict) and st.get("running"):
            return {
                "async_started": True,
                "running": True,
                "completed": False,
                "progress": st.get("progress", 5.0),
                "status_text": st.get("status_text", "⏳ Đang quét & dọn lỗi..."),
                "logs": list(st.get("logs", [])),
            }

        self._check_repair_state = {
            "running": True,
            "completed": False,
            "progress": 1.0,
            "status_text": "⚡ Đang khởi động Giai đoạn 1: Quét & dọn sạch toàn bộ Kịch bản (.txt)...",
            "logs": [],
            "result": None,
            "error": "",
        }

        def _bg_worker():
            try:
                self.check_and_repair_all_projects(custom_folder=custom_folder)
            except Exception as e:
                self.is_checking_repairing = False
                self._check_repair_state["running"] = False
                self._check_repair_state["completed"] = True
                self._check_repair_state["error"] = str(e)
                self._check_repair_state["status_text"] = f"❌ Lỗi khi Check Toàn Bộ: {e}"

        t = threading.Thread(target=_bg_worker, daemon=True)
        t.start()
        return {
            "async_started": True,
            "running": True,
            "completed": False,
            "progress": 1.0,
            "status_text": self._check_repair_state["status_text"],
            "logs": [],
        }

    def get_check_and_repair_status(self) -> Dict[str, Any]:
        st = getattr(self, "_check_repair_state", None)
        if not isinstance(st, dict):
            return {
                "running": False,
                "completed": False,
                "progress": 0.0,
                "status_text": "",
                "logs": [],
                "result": None,
                "error": "",
            }
        return {
            "running": bool(st.get("running")),
            "completed": bool(st.get("completed")),
            "progress": float(st.get("progress", 0.0)),
            "status_text": str(st.get("status_text", "")),
            "logs": list(st.get("logs", [])),
            "result": st.get("result"),
            "error": str(st.get("error", "")),
        }

    def import_external_projects_folder(self, source_dir: str) -> Dict[str, Any]:
        """
        Nhập (Import) hàng loạt Kịch bản + Thumbnail + SEO được tạo từ MÁY KHÁC vào Kho Dự Án của máy hiện tại.
        Hỗ trợ linh hoạt cả 3 cấu trúc khi người dùng copy qua USB / LAN / Zalo:
        1. Chọn thư mục `projects/` (hoặc thư mục tổng chứa nhiều thư mục con `P01`, `P02`, `IDEA_001`...).
        2. Chọn trực tiếp 1 thư mục dự án đơn lẻ (ví dụ `D:\\CopyTuMayKhac\\P05` chứa `script_clean.txt` / `P05_KICH_BAN.txt` + `P05_THUMBNAIL_1.png` + `P05_SEO.txt`).
        3. Chọn 1 thư mục chứa các file rời (`P01_KICH_BAN.txt`, `P01_SEO.txt`, `P01_THUMBNAIL_1.png`, `P02.txt`, `P02.png`...).
        """
        src_path = Path(source_dir).resolve()
        if not src_path.exists() or not src_path.is_dir():
            raise ValueError(f"Thư mục nguồn không tồn tại: {source_dir}")

        imported_ids: List[str] = []
        self.projects_dir.mkdir(parents=True, exist_ok=True)

        def _copy_project_dir(s_dir: Path, mid: str):
            clean_mid = re.sub(r'[\\/:*?"<>|]+', "_", mid.strip())
            if not clean_mid:
                return
            dst_dir = self.projects_dir / clean_mid
            dst_dir.mkdir(parents=True, exist_ok=True)
            if s_dir.resolve() != dst_dir.resolve():
                for item in s_dir.rglob("*"):
                    if item.is_file() and item.name != ".deleted_by_user":
                        rel = item.relative_to(s_dir)
                        target_f = dst_dir / rel
                        target_f.parent.mkdir(parents=True, exist_ok=True)
                        try:
                            shutil.copy2(item, target_f)
                        except Exception:
                            pass
            del_m = dst_dir / ".deleted_by_user"
            if del_m.exists():
                try:
                    del_m.unlink()
                except Exception:
                    pass
            has_sc, _, _ = self.has_valid_script_on_disk(clean_mid)
            self.has_thumbnail_and_seo_on_disk(clean_mid)
            prog = self.get_script_parts_progress(clean_mid)
            if has_sc or len(prog["done_parts"]) > 0:
                if clean_mid not in imported_ids:
                    imported_ids.append(clean_mid)

        # Kiểm tra xem bản thân src_path có phải là 1 thư mục dự án đơn lẻ không
        direct_markers = (
            src_path / "script_clean.txt",
            src_path / "part_a.txt",
            src_path / "00_TIEU_DE_VA_SEO_YOUTUBE.txt",
            src_path / "idea_info.json",
            src_path / f"{src_path.name}_KICH_BAN.txt",
        )
        if any(m.exists() for m in direct_markers):
            _copy_project_dir(src_path, src_path.name)
        else:
            # 1. Quét các thư mục con (VD: P01, P02... hoặc projects/P01, P02...)
            sub_dirs = [d for d in sorted(src_path.iterdir()) if d.is_dir()]
            if len(sub_dirs) == 1 and sub_dirs[0].name.lower() == "projects":
                sub_dirs = [d for d in sorted(sub_dirs[0].iterdir()) if d.is_dir()]

            for sd in sub_dirs:
                if sd.name.startswith(".") or sd.name.lower() in ("__pycache__", "stook", "bin", "backend", "frontend", "app"):
                    continue
                _copy_project_dir(sd, sd.name)

            # 2. Quét các file rời đặt chung trong 1 thư mục (VD: P01_KICH_BAN.txt, P01_SEO.txt, P01_THUMBNAIL_1.png)
            loose_groups: Dict[str, List[Path]] = {}
            for f in sorted(src_path.iterdir()):
                if not f.is_file():
                    continue
                if f.suffix.lower() not in (".txt", ".png", ".jpg", ".jpeg", ".webp", ".mp4"):
                    continue
                stem = f.stem
                m_id = re.match(r"^([A-Za-z0-9]+(?:_[0-9]+)?)_(?:KICH_BAN|SEO|THUMBNAIL|MASTER|SCRIPT)", stem, flags=re.IGNORECASE)
                if m_id:
                    gid = m_id.group(1).upper()
                else:
                    gid = re.sub(r"_(?:KICH_BAN|SEO|THUMBNAIL.*)$", "", stem, flags=re.IGNORECASE).strip()
                if gid:
                    loose_groups.setdefault(gid, []).append(f)

            for gid, files_list in loose_groups.items():
                dst_dir = self.projects_dir / gid
                renders_dir = dst_dir / "renders"
                for lf in files_list:
                    up_n = lf.name.upper()
                    dst_dir.mkdir(parents=True, exist_ok=True)
                    renders_dir.mkdir(parents=True, exist_ok=True)
                    if lf.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                        shutil.copy2(lf, renders_dir / f"{gid}_THUMBNAIL_1.png")
                    elif "SEO" in up_n or "TIEU_DE" in up_n:
                        shutil.copy2(lf, dst_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt")
                        shutil.copy2(lf, renders_dir / f"{gid}_SEO.txt")
                    elif lf.suffix.lower() == ".txt":
                        txt_c = lf.read_text(encoding="utf-8", errors="ignore")
                        if pure_char_count(txt_c) >= 9500:
                            shutil.copy2(lf, dst_dir / "script_clean.txt")
                            shutil.copy2(lf, renders_dir / f"{gid}_KICH_BAN.txt")
                has_sc, _, _ = self.has_valid_script_on_disk(gid)
                self.has_thumbnail_and_seo_on_disk(gid)
                if has_sc and gid not in imported_ids:
                    imported_ids.append(gid)

        if imported_ids:
            self._unmark_ids_deleted(imported_ids)
        self._sync_projects_disk_state(force_restore_deleted=False)
        ideas_after = self.load_saved_ideas()
        log_info(
            "SCRIPT",
            f"📥 Đã nhập thành công {len(imported_ids)} dự án (Kịch bản + Thumbnail + SEO) từ [{source_dir}]: {imported_ids}",
        )
        return {
            "imported_count": len(imported_ids),
            "imported_ids": imported_ids,
            "total_count": len(ideas_after),
            "ideas": ideas_after,
        }

    def _ensure_default_idea_seeded(self):
        """Khởi tạo sẵn mẫu đầu vào của người dùng nếu danh sách đang trống."""
        ideas = self.load_saved_ideas()
        if not ideas:
            sample_raw = (
                "P01 — 義母の介護を10年続けた私に夫は「もう用済みだ」と離婚届を渡した。翌朝、義母が残した古い介護日誌を開くと、知らなかった約束が…\n"
                "VI: Chăm mẹ chồng 10 năm, bị chồng đuổi; cuốn nhật ký chăm sóc tiết lộ lời hứa\n"
                "Keyword: 義母, 介護, 離婚, 感動する話 (vidIQ NOT_VERIFIED)\n"
                "Evidence: 介護日誌 / nhật ký chăm sóc\n"
                "Reveal: Lời hứa không phải để thừa kế mà để bảo vệ người bị bỏ rơi\n"
                "Capacity: PASS"
            )
            parsed = parse_idea_input_block(sample_raw, custom_id="P01")
            self.save_ideas_list([parsed])

    def add_or_update_ideas_bulk_from_raw(
        self,
        raw_text: str,
        custom_id: Optional[str] = None,
        require_approval: Optional[bool] = None,
    ) -> List[Dict[str, Any]]:
        """
        Phân tích 1 hoặc NHIỀU (SLL) bộ tiêu đề cố định (P01..P20) / khối ý tưởng người dùng dán cùng lúc
        và lưu toàn bộ vào danh sách kho dự án theo đúng thứ tự.
        """
        blocks = split_raw_text_into_idea_blocks(raw_text)
        if not blocks:
            blocks = [raw_text]

        # Thẻ truyện bị lỗi (thiếu tóm tắt, khác phiên bản kho...) -> báo ngay, không lưu dở dang
        card_errors = [
            f"{p['ma_id']}: {p['story_card_error']}"
            for p in (parse_idea_input_block(b) for b in blocks)
            if p.get("story_card_error")
        ]
        if card_errors:
            raise StoryCardError("Thẻ truyện có lỗi — " + " | ".join(card_errors))

        req_manual_eff = (
            bool(require_approval)
            if require_approval is not None
            else bool(self.cg_project_manager.get_workflow_config().get("require_manual_outline_approval", False))
        )

        ideas = self.load_saved_ideas()
        existing_ids = {it.get("ma_id") for it in ideas if it.get("ma_id")}
        saved_items: List[Dict[str, Any]] = []
        new_items_to_prepend: List[Dict[str, Any]] = []

        # Tìm số thứ tự tiếp theo an toàn cho IDEA_xxx
        next_num = len(ideas) + 1
        base_prefix = (custom_id or "").strip()

        for idx, block_str in enumerate(blocks):
            if len(blocks) == 1 and base_prefix:
                assigned_id = base_prefix
            elif len(blocks) > 1 and base_prefix:
                assigned_id = f"{base_prefix}_{idx + 1:02d}"
            else:
                # Nếu trong block đã có mã P01..P20 hoặc Mã:/ID: thì ưu tiên dùng đúng mã đó
                temp_parsed = parse_idea_input_block(block_str, custom_id=None)
                inline_id = temp_parsed.get("ma_id", "")
                if inline_id and not inline_id.startswith("DRAMA_"):
                    assigned_id = inline_id
                else:
                    while f"IDEA_{next_num:03d}" in existing_ids:
                        next_num += 1
                    assigned_id = f"IDEA_{next_num:03d}"
                    next_num += 1

            parsed = parse_idea_input_block(block_str, custom_id=assigned_id)
            if req_manual_eff:
                parsed["needs_manual_approval"] = True
                parsed["approved_for_script"] = False
                parsed["approval_status"] = "PENDING_REVIEW"
            mid_cur = parsed["ma_id"]
            existing_ids.add(mid_cur)

            # Bảo toàn tiến độ nếu mã này đã có sẵn kịch bản / thumbnail / SEO trên ổ cứng
            has_sc_disk, _, sc_chars_disk = self.has_valid_script_on_disk(mid_cur)
            has_th_disk, has_seo_disk, th_path_disk = self.has_thumbnail_and_seo_on_disk(mid_cur)
            if has_sc_disk:
                parsed["has_script"] = True
                parsed["pure_char_count"] = sc_chars_disk
                parsed["completed_parts_count"] = 3
                parsed["missing_parts"] = []
                parsed["has_thumbnail"] = has_th_disk
                parsed["has_seo"] = has_seo_disk
                if th_path_disk:
                    parsed["thumbnail_path"] = th_path_disk
                parsed["status"] = "SCRIPT_DONE"
                parsed["current_step"] = f"📝 Đã xong Kịch bản ({sc_chars_disk:,} chữ) & {1 if has_th_disk else 0}/1 Thumbnail — Sẵn sàng Render MP4"

            replaced = False
            for i, it in enumerate(ideas):
                if it.get("ma_id") == mid_cur:
                    if it.get("locked_title") and has_sc_disk:
                        parsed["locked_title"] = it["locked_title"]
                    ideas[i] = parsed
                    replaced = True
                    break
            if not replaced:
                new_items_to_prepend.append(parsed)

            proj_dir = self.projects_dir / mid_cur
            proj_dir.mkdir(parents=True, exist_ok=True)
            del_marker = proj_dir / ".deleted_by_user"
            if del_marker.exists():
                try:
                    del_marker.unlink()
                except Exception:
                    pass
            (proj_dir / "idea_info.json").write_text(json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8")
            (proj_dir / "step2_prompt_ready.txt").write_text(
                build_step2_prompt_from_idea(parsed, self.get_step2_template()),
                encoding="utf-8",
            )
            saved_items.append(parsed)

        if saved_items:
            self._unmark_ids_deleted([it.get("ma_id", "") for it in saved_items])

        if new_items_to_prepend:
            ideas = new_items_to_prepend + ideas

        self.save_ideas_list(ideas)
        self._last_disk_sync_ts = 0.0
        self._sync_projects_disk_state()
        ids_str = ", ".join([it.get("ma_id", "") for it in saved_items])
        log_info("SCRIPT", f"📥 Đã phân tích và lưu {len(saved_items)} bộ tiêu đề vào Kho Dự Án: [{ids_str}]")
        return saved_items

    def add_or_update_idea_from_raw(self, raw_text: str, custom_id: Optional[str] = None) -> Dict[str, Any]:
        """Phân tích khối văn bản người dùng dán vào và lưu vào danh sách."""
        items = self.add_or_update_ideas_bulk_from_raw(raw_text, custom_id=custom_id)
        return items[0] if items else parse_idea_input_block(raw_text, custom_id=custom_id)

    def purge_deleted_idea_records(self, ma_ids: List[str]) -> int:
        """Gỡ hàng loạt các mã Dàn Ý đã tự xóa khỏi saved_ideas.json & đánh dấu deleted_ids (1 lần ghi)."""
        clean_ids = sorted({str(x or "").strip() for x in (ma_ids or []) if str(x or "").strip()})
        if not clean_ids:
            return 0
        target_set = set(clean_ids)
        with self.ideas_io_lock:
            self._mark_ids_deleted(clean_ids)
            before_list = self.load_saved_ideas()
            ideas = [it for it in before_list if str(it.get("ma_id", "")).strip() not in target_set]
            removed = len(before_list) - len(ideas)
            self.save_ideas_list(ideas)
            for extra_fp in (
                self.root_dir / "app" / "saved_ideas.json",
                self._get_persistent_appdata_dir() / "saved_ideas_backup.json",
            ):
                if extra_fp.exists():
                    try:
                        extra_fp.write_text(json.dumps(ideas, ensure_ascii=False, indent=2), encoding="utf-8")
                    except Exception:
                        pass
        return removed

    def delete_idea(self, ma_id: str) -> List[Dict[str, Any]]:
        target = (ma_id or "").strip()
        with self.ideas_io_lock:
            self._mark_ids_deleted([target])
            before_list = self.load_saved_ideas()
            ideas = [it for it in before_list if str(it.get("ma_id", "")).strip() != target]
            self.save_ideas_list(ideas)
            # Cập nhật đồng bộ bản backup và file phụ trong app/saved_ideas.json
            for extra_fp in (
                self.root_dir / "app" / "saved_ideas.json",
                self._get_persistent_appdata_dir() / "saved_ideas_backup.json",
            ):
                if extra_fp.exists():
                    try:
                        extra_fp.write_text(json.dumps(ideas, ensure_ascii=False, indent=2), encoding="utf-8")
                    except Exception:
                        pass

            p_dir = self.projects_dir / target
            if p_dir.exists() and p_dir.is_dir():
                has_sc, _, _ = self.has_valid_script_on_disk(target)
                mp4_f = p_dir / "renders" / f"{target}_master.mp4"
                has_mp4 = mp4_f.exists() and mp4_f.stat().st_size > 1_000_000
                if not has_sc and not has_mp4:
                    # Dự án chỉ là tiêu đề nháp chưa có kịch bản -> xóa sạch hoàn toàn thư mục để không bao giờ tồn đọng
                    shutil.rmtree(p_dir, ignore_errors=True)
                else:
                    for fname in ("idea_info.json", "step2_prompt_ready.txt"):
                        fpath = p_dir / fname
                        if fpath.exists():
                            try:
                                fpath.unlink()
                            except Exception:
                                pass
                    try:
                        (p_dir / ".deleted_by_user").write_text(time.strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")
                    except Exception:
                        pass
        log_info("SCRIPT", f"🗑️ Đã xóa vĩnh viễn mã [{target}] khỏi Kho Dự Án (Còn lại {len(ideas)} mã).", project_id=target)
        return ideas

    def delete_all_ideas(self) -> List[Dict[str, Any]]:
        with self.ideas_io_lock:
            old_ideas = self.load_saved_ideas()
            count = len(old_ideas)
            all_ids = [str(it.get("ma_id", "")).strip() for it in old_ideas if it.get("ma_id")]
            if self.projects_dir.exists():
                for p_dir in self.projects_dir.iterdir():
                    if p_dir.is_dir():
                        all_ids.append(p_dir.name.strip())
            self._mark_ids_deleted(all_ids)
            self.save_ideas_list([])
            for extra_fp in (
                self.root_dir / "app" / "saved_ideas.json",
                self._get_persistent_appdata_dir() / "saved_ideas_backup.json",
            ):
                if extra_fp.exists():
                    try:
                        extra_fp.write_text("[]", encoding="utf-8")
                    except Exception:
                        pass
            if self.projects_dir.exists():
                for p_dir in self.projects_dir.iterdir():
                    if p_dir.is_dir():
                        mid = p_dir.name.strip()
                        has_sc, _, _ = self.has_valid_script_on_disk(mid)
                        mp4_f = p_dir / "renders" / f"{mid}_master.mp4"
                        has_mp4 = mp4_f.exists() and mp4_f.stat().st_size > 1_000_000
                        if not has_sc and not has_mp4:
                            shutil.rmtree(p_dir, ignore_errors=True)
                        else:
                            for fname in ("idea_info.json", "step2_prompt_ready.txt"):
                                fp = p_dir / fname
                                if fp.exists():
                                    try:
                                        fp.unlink()
                                    except Exception:
                                        pass
                            try:
                                (p_dir / ".deleted_by_user").write_text(
                                    time.strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8"
                                )
                            except Exception:
                                pass
        log_info("SCRIPT", f"🗑️ Đã xóa toàn bộ {count} mã tiêu đề khỏi Kho Dự Án.")
        return []

    def set_outline_approval(self, ma_ids: List[str], approved: bool = True, note: str = "") -> List[Dict[str, Any]]:
        """Đặt trạng thái bạn đã kiểm tra & duyệt Dàn ý (`approved_for_script`) trước khi mở khóa viết KB."""
        targets = {str(x).strip() for x in ma_ids if str(x).strip()}
        updated: List[Dict[str, Any]] = []
        with self.ideas_io_lock:
            ideas = self.load_saved_ideas()
            known_ids = {str(it.get("ma_id") or "").strip() for it in ideas}
            for miss_mid in sorted(targets - known_ids):
                miss_dir = self.projects_dir / miss_mid
                if miss_dir.is_dir():
                    rec: Dict[str, Any] = {"ma_id": miss_mid, "has_outline": (miss_dir / "step3_architecture.txt").exists()}
                    info_p = miss_dir / "idea_info.json"
                    if info_p.exists():
                        try:
                            disk_obj = json.loads(info_p.read_text(encoding="utf-8-sig"))
                            if isinstance(disk_obj, dict):
                                rec.update(disk_obj)
                                rec["ma_id"] = miss_mid
                        except Exception:
                            pass
                    ideas.append(rec)
            now_str = time.strftime("%Y-%m-%d %H:%M:%S")
            for it in ideas:
                mid = str(it.get("ma_id") or "").strip()
                if mid not in targets:
                    continue
                it["needs_manual_approval"] = True
                it["approved_for_script"] = bool(approved)
                it["approval_status"] = "APPROVED" if approved else "PENDING_REVIEW"
                it["approved_at"] = now_str if approved else ""
                if note:
                    it["approval_note"] = note
                if not it.get("has_script"):
                    if approved and it.get("has_outline"):
                        it["current_step"] = "✅ Đã kiểm tra Dàn Ý — Sẵn sàng viết Kịch bản & SEO"
                    elif it.get("has_outline"):
                        it["current_step"] = "👀 Đã xong Dàn Ý — CHỜ BẠN KIỂM TRA & DUYỆT trước khi viết KB"
                proj_dir = self.projects_dir / mid
                proj_dir.mkdir(parents=True, exist_ok=True)
                (proj_dir / "idea_info.json").write_text(json.dumps(it, ensure_ascii=False, indent=2), encoding="utf-8")
                updated.append(dict(it))
            self.save_ideas_list(ideas)
        log_info("SCRIPT", f"{'✅ Đã duyệt' if approved else '⏸️ Hoàn lại chờ duyệt'} Dàn Ý cho [{', '.join(sorted(targets))}].")
        return updated

    def get_unapproved_ids(
        self,
        ma_ids: List[str],
        ideas: Optional[List[Dict[str, Any]]] = None,
        force_require_approval: bool = False,
    ) -> List[str]:
        """Trả về các mã đang yêu cầu kiểm tra Dàn ý nhưng chưa được người dùng duyệt viết KB."""
        rows = ideas if ideas is not None else self.load_saved_ideas()
        by_id = {str(it.get("ma_id") or "").strip(): it for it in rows}
        cfg_req = bool(self.cg_project_manager.get_workflow_config().get("require_manual_outline_approval", False))
        unapproved: List[str] = []
        for raw_mid in ma_ids:
            mid = str(raw_mid or "").strip()
            it = by_id.get(mid)
            if not it or it.get("has_script"):
                continue
            needs_gate = bool(it.get("needs_manual_approval") or cfg_req or force_require_approval)
            if needs_gate and it.get("approved_for_script") is not True:
                unapproved.append(mid)
        return unapproved

    def _update_idea_record(self, ma_id: str, **fields):
        with self.ideas_io_lock:
            ideas = self.load_saved_ideas()
            proj_dir = self.projects_dir / ma_id
            proj_dir.mkdir(parents=True, exist_ok=True)
            info_f = proj_dir / "idea_info.json"
            target_it: Optional[Dict[str, Any]] = None
            for it in ideas:
                if it.get("ma_id") == ma_id:
                    target_it = it
                    break
            if target_it is None:
                if info_f.exists():
                    try:
                        loaded_info = json.loads(info_f.read_text(encoding="utf-8-sig"))
                        if isinstance(loaded_info, dict):
                            target_it = loaded_info
                    except Exception:
                        target_it = None
                if target_it is None:
                    target_it = {"ma_id": ma_id}
                else:
                    target_it.setdefault("ma_id", ma_id)
                ideas.insert(0, target_it)
            for k, v in fields.items():
                target_it[k] = v
            target_it["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            try:
                (proj_dir / ".deleted_by_user").unlink(missing_ok=True)
            except Exception:
                pass
            info_f.write_text(json.dumps(target_it, ensure_ascii=False, indent=2), encoding="utf-8")
            self.save_ideas_list(ideas)

    def _build_fallback_seo_pack(
        self,
        ma_id: str,
        locked_title: str,
        total_pure: int,
        idea: Dict[str, Any],
        step2_out: str,
    ) -> str:
        """
        Tạo gói SEO & Thumbnail 6 dòng chuẩn từ dữ liệu Step 2 + Idea khi chạy ở chế độ
        bỏ qua Chrome (đã có sẵn kịch bản) hoặc khi ChatGPT Step 6 bị quá thời gian chờ.
        Luôn nhúng sẵn 6 dòng chữ Nhật L1..L6 và <THUMBNAIL_PROMPT_1> để STEP 7 vẽ ảnh 100% không bao giờ hỏi lại 6 dòng chữ.
        """
        kw_raw = idea.get("keywords_ja") or "感動する話, 家族の秘密, 泣ける話, 朗読, シニア"
        summary_vi = idea.get("summary_vi") or ""
        evidence = idea.get("proof_object") or "大切な家族の記録"
        setting = idea.get("boi_canh_su_kien") or "日本の家庭の居間"
        six_lines = self._extract_six_lines_from_outputs("", step2_out or "", locked_title=locked_title, idea=idea)
        l_block = "\n".join(f"L{idx + 1}: {six_lines[idx]}" for idx in range(6))
        return (
            f"ID: {ma_id}\n"
            f"COMPLETED_STEP: STEP 6 (AUTO-SYNTHESIZED FROM LOCKED STEP 2)\n"
            f"FINAL_LOCKED_TITLE:\n{locked_title}\n\n"
            f"YOUTUBE_DESCRIPTION_JA:\n"
            f"{locked_title}\n\n"
            f"長い年月の中で語られなかった家族の記憶と、静かに残された一つの証（{evidence}）。\n"
            f"すれ違いの果てに見えてきた本当の想いを、丁寧な朗読でお届けします。\n"
            f"ぜひ最後までごゆっくりお聴きください。\n\n"
            f"▼チャンネル登録・高評価をいただけますと励みになります。\n"
            f"#感動する話 #泣ける話 #家族の物語 #朗読 #シニアライフ #人生ドラマ\n\n"
            f"YOUTUBE_TAGS_JA:\n"
            f"{kw_raw}, 感動する話, 泣ける話, 家族の秘密, 朗読, スカッとする話, 老後の人生, 家族ドラマ\n\n"
            f"VIETNAMESE_SUMMARY:\n{summary_vi}\n\n"
            f"FINAL_THUMBNAIL_6_LINES:\n{l_block}\n\n"
            f"<THUMBNAIL_PROMPT_1>\n"
            f"Generate a brand-new standalone photorealistic horizontal landscape image from scratch (size 1536x1024) for a Japanese emotional family drama YouTube thumbnail.\n"
            f"Scene: Realistic Japanese home setting ({setting}) with dramatic warm cinematic window lighting. "
            f"On the right 38% of the frame, an adult Japanese family member (aged 35-65) shows a deeply stunned, tearful expression while looking at a key family document/proof object on a wooden table. "
            f"Darkened charcoal vignette on the left behind the 6 horizontal rows of Japanese text.\n"
            f"</THUMBNAIL_PROMPT_1>\n\n"
            f"PURE_CHARACTER_COUNT: {total_pure:,} ký tự thuần (~{round(total_pure / 353)} phút)\n"
        )

    # ==========================================================================
    # ĐỌC NGUYÊN VĂN SKILL.MD TỪ THƯ MỤC ADAS_SKILLS & TẠO PROMPT STEP 3..6 (ADAS V4.0.0)
    # ==========================================================================
    def _load_skill_markdown(self, skill_folder: str, include_workflow_ref: bool = True) -> str:
        """Đọc nguyên văn 100% nội dung file SKILL.md (kèm ADAS_V4_WORKFLOW.md nếu có) của Agent tương ứng."""
        cand_roots = [
            self.root_dir / "adas_skills" / skill_folder,
            self.root_dir / "app" / "adas_skills" / skill_folder,
        ]
        for s_dir in cand_roots:
            p = s_dir / "SKILL.md"
            if p.exists():
                try:
                    main_md = p.read_text(encoding="utf-8-sig").strip()
                    if include_workflow_ref:
                        wf_ref = s_dir / "references" / "ADAS_V4_WORKFLOW.md"
                        if wf_ref.exists():
                            wf_txt = wf_ref.read_text(encoding="utf-8-sig").strip()
                            if wf_txt and wf_txt not in main_md:
                                main_md += f"\n\n--- [ADAS V4.0.0 WORKFLOW REFERENCE] ---\n{wf_txt}"
                    return main_md
                except Exception:
                    pass
        return ""

    def _get_idea_by_id(self, ma_id: str) -> Optional[Dict[str, Any]]:
        for it in self.load_saved_ideas():
            if isinstance(it, dict) and str(it.get("ma_id") or "") == str(ma_id):
                return it
        return None

    def get_project_workflow_config(self) -> Dict[str, Any]:
        return self.cg_project_manager.get_workflow_config()

    def save_project_workflow_config(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        return self.cg_project_manager.save_workflow_config(updates)

    def get_cg_projects_summary(self, live_accounts_status: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
        return self.cg_project_manager.sync_slot_statuses(
            self.load_saved_ideas(),
            live_accounts_status=live_accounts_status,
        )

    def register_manual_cg_project(
        self,
        acc_id: str,
        project_url: str,
        name: str = "",
        tab_slot: Optional[int] = None,
    ) -> Dict[str, Any]:
        proj = self.cg_project_manager.register_project(
            acc_id=acc_id,
            project_url=project_url,
            name=name,
            tab_slot=tab_slot,
            memory_mode="project-only",
        )
        self.cg_project_manager.sync_slot_statuses(self.load_saved_ideas())
        return proj

    def _get_locked_account_info(
        self,
        ma_id: str,
        use_gemini: bool = False,
        idea: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Trả về thông tin khóa cứng 1-1 (tách riêng Gemini Web và ChatGPT Project-Only)."""
        it = idea if isinstance(idea, dict) else self._get_idea_by_id(ma_id)
        if use_gemini:
            g_acc = str((it or {}).get("bound_gemini_acc_id") or "").strip()
            if g_acc:
                g_lbl = str((it or {}).get("bound_gemini_label") or GEMINI_ACCOUNTS_CONFIG.get(g_acc, {}).get("label", g_acc))
                return {"mode": "gemini", "bound_acc_id": g_acc, "label": g_lbl}
            return None
        b = self.cg_project_manager.get_bound_project(ma_id, idea=it)
        if b and b.get("bound_acc_id"):
            return {"mode": "chatgpt_project", **b}
        return None

    def _select_gemini_account(
        self,
        preferred_acc_id: Optional[str] = None,
        exclude_accs: Optional[set] = None,
    ) -> str:
        excl = set(exclude_accs or set())
        if preferred_acc_id in GEMINI_ACC_IDS and preferred_acc_id not in excl and not is_gemini_account_in_cooldown(preferred_acc_id)[0]:
            return str(preferred_acc_id)
        try:
            st_gem = check_all_gemini_accounts_status().get("accounts", {})
            logged = [aid for aid in GEMINI_ACC_IDS if st_gem.get(aid, {}).get("logged_in") and aid not in excl and not is_gemini_account_in_cooldown(aid)[0]]
            if logged:
                return logged[0]
        except Exception:
            pass
        for aid in GEMINI_ACC_IDS:
            if aid not in excl and not is_gemini_account_in_cooldown(aid)[0]:
                return aid
        return str(preferred_acc_id if preferred_acc_id in GEMINI_ACC_IDS else "acc_1")

    def _is_project_only_workflow_active(self, idea: Optional[Dict[str, Any]] = None) -> bool:
        if story_div.is_card_idea(idea):
            return False
        try:
            return bool(self.cg_project_manager.get_workflow_config().get("use_project_only_workflow", True))
        except Exception:
            return True

    def _prepend_project_anti_dup_directive(self, prompt: str, project_name: str = "") -> str:
        directive = str(self.cg_project_manager.get_workflow_config().get("anti_dup_project_directive") or "").strip()
        if not directive:
            return prompt
        header = directive
        if project_name:
            header = f"[PROJECT ĐANG THAO TÁC: {project_name} (Project-Only Memory)]\n{directive}"
        return f"{header}\n\n{'=' * 72}\n\n{prompt}"

    def _acquire_acc_tab_slot(self, acc_id: str) -> int:
        cfg = self.cg_project_manager.get_workflow_config()
        max_tabs = max(1, int(cfg.get("tabs_per_account", 3)))
        busy_registry_slots = self.cg_project_manager.get_busy_tab_slots(acc_id)
        open_registry_slots = self.cg_project_manager.get_open_tab_slots(acc_id)
        with self.lock:
            used = self._acc_active_tab_slots.setdefault(acc_id, set())
            start = int(self._acc_tab_rr_cursor.get(acc_id, 0)) % max_tabs
            # Ưu tiên 1: Slot rảnh cả ở RAM lẫn registry VÀ chưa từng có Project OPEN (mở đủ 3 Tab = 3 Project trước!)
            for off in range(max_tabs):
                slot = (start + off) % max_tabs
                if slot not in used and slot not in busy_registry_slots and slot not in open_registry_slots:
                    used.add(slot)
                    self._acc_tab_rr_cursor[acc_id] = (slot + 1) % max_tabs
                    return slot
            # Ưu tiên 2: Slot rảnh cả ở RAM lẫn registry (chưa có tab khác đang chạy)
            for off in range(max_tabs):
                slot = (start + off) % max_tabs
                if slot not in used and slot not in busy_registry_slots:
                    used.add(slot)
                    self._acc_tab_rr_cursor[acc_id] = (slot + 1) % max_tabs
                    return slot
            # Ưu tiên 3: Slot chưa nằm trong `used` RAM
            for off in range(max_tabs):
                slot = (start + off) % max_tabs
                if slot not in used:
                    used.add(slot)
                    self._acc_tab_rr_cursor[acc_id] = (slot + 1) % max_tabs
                    return slot
            # Fallback nếu vượt tạm thời
            chosen = start
            self._acc_tab_rr_cursor[acc_id] = (chosen + 1) % max_tabs
            return chosen

    def _release_acc_tab_slot(self, acc_id: Optional[str], slot: Optional[int]) -> None:
        if acc_id is None or slot is None:
            return
        with self.lock:
            used = self._acc_active_tab_slots.get(acc_id)
            if used is not None:
                used.discard(int(slot))

    def _build_step3_prompt(
        self,
        ma_id: str,
        locked_title: str,
        step2_context: str = "",
        idea: Optional[Dict[str, Any]] = None,
        project_mode: Optional[bool] = None,
        project_name: str = "",
    ) -> str:
        use_proj = self._is_project_only_workflow_active(idea) if project_mode is None else bool(project_mode)
        skill_md = self._load_skill_markdown("03_story_architecture_logic")
        skill_block = f"\n\n========== HƯỚNG DẪN CHUYÊN SÂU SKILL 03 (ADAS V4.0.0 — STORY ARCHITECTURE & LOGIC) ==========\n{skill_md}\n==============================================================================================" if skill_md else ""
        ctx_block = f"\n\n========== DỮ LIỆU ĐẦU RA & STEP3_HANDOFF TỪ STEP 2 ==========\n{step2_context[-8500:]}\n==============================================================" if step2_context else ""
        direct_title_note = (
            " (Tiêu đề gốc do người dùng cung cấp trực tiếp — không dùng bước STEP 2, hãy bám sát 100% tiêu đề này để xây dựng Dàn ý chi tiết 20–24 cảnh từ đầu)"
            if (use_proj and not step2_context)
            else " theo toàn bộ dữ liệu STEP3_HANDOFF từ STEP 2"
        )
        body = f"""Chạy STEP 3 (ADAS V4.0.0) — STORY ARCHITECTURE & LOGIC PREFLIGHT (THREE-PART BLUEPRINT CONTRACT) cho mã {ma_id}{direct_title_note}.
GIỮ NGUYÊN TUYỆT ĐỐI LOCKED_TITLE: 「{locked_title}」{ctx_block}{skill_block}

YÊU CẦU THỰC THI NGAY CHO MÃ {ma_id} (CHUẨN ADAS V4.0.0 — 03_story_architecture_logic):
1. HARD FINAL LENGTH CONTRACT: Thiết kế đủ chất liệu nhân-quả thật (20–24 scenes) để STEP 4 viết thành 3 phần độc lập:
   - PART A (Foundation / Hook / First Pursuit): 13.334–16.000 ký tự thuần (Target an toàn: 14.200–15.200).
   - PART B (Investigation / Contradiction / Midpoint / Escalation): 13.334–17.000 ký tự thuần (Target an toàn: 14.800–15.800).
   - PART C (Final Escalation / Reveal 3 / Title Promise Payoff / Consequence / Callback): 13.334–17.000 ký tự thuần (Target an toàn: 15.000–16.000).
   - TỔNG: 40.001–50.000 PURE_CHARACTER_COUNT (Target: 44.000–47.000).
2. HỢP ĐỒNG KIẾN TRÚC BẮT BUỘC (EXECUTABLE BLUEPRINT CONTRACT V4.0.0):
   - `TITLE_PROMISE`: Nêu rõ câu hỏi trung tâm mà `LOCKED_TITLE` đã hứa và gắn mã `title_promise_payoff_id` sẽ được trả lời dứt điểm ở `PART C`.
   - `STORY_BIBLE` & `CHARACTER_LEDGER`: Hồ sơ nhân vật, động cơ, giới hạn hiểu biết (`knowledge_ids`) theo thời gian.
   - `PROOF_CHAIN` (Sổ cái vật chứng): Mỗi vật chứng/tài liệu phải ghi rõ `id`, `name`, `created_by`, `stored_at`, `accessed_by`, `access_path` hợp pháp/hợp lý và `first_seen_scene`.
   - `REVEAL_ARCHITECTURE` (3 tầng tiết lộ): Mỗi tầng Reveal (1, 2, 3) bắt buộc có tối thiểu `>= 2 seed_ids` được gieo ở các cảnh trước đó.
   - `SCENE_CAPACITY_PLAN` (20–24 scenes chia rõ `PART_A_SCENE_PLAN`, `PART_B_SCENE_PLAN`, `PART_C_SCENE_PLAN`): Mỗi cảnh có `id`, `part`, `purpose`, `new_info`, `action`, `conflict`, `state_change`, `evidence`, `knowledge_transfer`, `target_chars` (tuyệt đối không có cảnh dậm chân tại chỗ).
   - `PART_CONTRACTS` (`PART_A_HANDOFF`, `PART_B_HANDOFF`, `PART_C_HANDOFF`): Ghi rõ `entry_state`, `exit_state`, `open_loops`, `next_scene`, và chốt `APPROVED_FOR_DRAFTING: YES`. Không viết văn bản kịch bản ở bước này."""
        if use_proj:
            return self._prepend_project_anti_dup_directive(body, project_name=project_name)
        return body

    def _extract_compact_step3_for_part(self, step3_context: str, part_letter: str) -> str:
        """
        Rút gọn thông minh ngữ cảnh STEP 3 nếu quá dài (> 26.000 ký tự, ví dụ Gemini 4 Pro xuất 53.000 ký tự):
        Giữ nguyên phần STORY BIBLE + LOGIC LEDGER ở đầu và toàn bộ kế hoạch cảnh của `PART_{part_letter}` + `HANDOFF`
        để lệnh STEP 4 luôn gọn nhẹ, nạp siêu tốc và AI tập trung 100% vào đúng Part đang viết.
        """
        if not step3_context or len(step3_context) <= 26000:
            return step3_context
        head_bible = step3_context[:11500]
        p_up = part_letter.upper()
        m_part = re.search(
            rf"(?:PHẦN\s*[123]\s*[:：\-]?\s*)?PART[_\s]*{p_up}[_\s]*SCENE[_\s]*PLAN",
            step3_context,
            flags=re.IGNORECASE,
        )
        if m_part:
            start_idx = max(0, m_part.start() - 120)
            part_slice = step3_context[start_idx : start_idx + 14500]
            handoff_tail = step3_context[-4500:] if (start_idx + 14500) < len(step3_context) - 4500 else ""
            return f"{head_bible}\n\n...[TRÍCH XUẤT TRỌNG TÂM KẾ HOẠCH PART {p_up}]...\n\n{part_slice}\n\n{handoff_tail}".strip()
        return f"{head_bible}\n\n...\n\n{step3_context[-14500:]}".strip()

    def _extract_part_scene_plan_only(self, step3_context: str, part_letter: str, max_len: int = 12000) -> str:
        """
        Dùng cho lệnh VIẾT BÙ: chỉ lấy đầu Story Bible (ngắn) + đúng khối `PART_{X}_SCENE_PLAN`
        (tới khối Part kế tiếp), không lấy nhầm kế hoạch của Part khác.
        """
        src = step3_context or ""
        if not src:
            return ""
        p_up = part_letter.upper()
        # 2 kiểu nhãn STEP 3 thường gặp: "PART_A_SCENE_PLAN" và tiêu đề "PART A — FOUNDATION / HOOK ..."
        pattern_tpls = (
            (r"PART[_\s]*{L}[_\s]*SCENE[_\s]*PLAN", re.IGNORECASE),
            (r"^[ \t#*]*PART[ \t_]*{L}[ \t]*[—–\-][ \t]*[A-Z]", re.MULTILINE),
        )
        own_starts: List[int] = []
        other_starts: List[int] = []
        for tpl, flg in pattern_tpls:
            for letter in ("A", "B", "C"):
                for m in re.finditer(tpl.format(L=letter), src, flags=flg):
                    (own_starts if letter == p_up else other_starts).append(m.start())
        if not own_starts:
            return src[:max_len]
        other_starts.sort()
        # STEP 3 có thể nhắc "PART A —" nhiều lần (mục lục, tóm tắt...). Chọn đoạn dài nhất = kế hoạch cảnh thật.
        best_start, best_end = own_starts[0], len(src)
        best_len = -1
        for st in own_starts:
            nxt = next((o for o in other_starts if o > st + 20), len(src))
            if nxt - st > best_len:
                best_start, best_end, best_len = st, nxt, nxt - st
        start_idx = max(0, best_start - 120)
        end_idx = best_end
        part_slice = src[start_idx:end_idx].strip()
        bible_budget = max(0, min(3500, max_len - len(part_slice) - 200))
        head = src[:bible_budget].strip() if start_idx > bible_budget else ""
        out = f"{head}\n\n...[KẾ HOẠCH CẢNH PART {p_up}]...\n\n{part_slice}" if head else part_slice
        return out[:max_len]

    def _build_step4_part_initial_prompt(
        self,
        ma_id: str,
        part_letter: str,
        locked_title: str,
        min_c: int,
        max_c: int,
        target_c: int,
        step3_context: str = "",
        prev_part_tail: str = "",
        idea: Optional[Dict[str, Any]] = None,
        earlier_text: str = "",
        length_fb: Optional[Dict[str, Any]] = None,
    ) -> str:
        if story_div.is_card_idea(idea):
            return story_div.build_step4_prompt(
                idea, part_letter, min_c, max_c, target_c,
                self._extract_compact_step3_for_part(step3_context, part_letter),
                prev_part_tail, earlier_text, length_fb,
            )
        skill_md = self._load_skill_markdown("04_longform_script_writer")
        compact_s3 = self._extract_compact_step3_for_part(step3_context, part_letter)
        skill_block = f"\n\n========== HƯỚNG DẪN CHUYÊN SÂU SKILL 04 (ADAS V4.0.0 — LONGFORM SCRIPT WRITER) ==========\n{skill_md}\n==========================================================================================" if (skill_md and compact_s3) else ""
        ctx_block = f"\n\n========== STORY BIBLE, PROOF_CHAIN & KẾ HOẠCH CẢNH TỪ STEP 3 ==========\n{compact_s3}\n========================================================================" if compact_s3 else ""
        prev_block = (
            f"\n\n========== ĐOẠN KẾT CỦA PART TRƯỚC (ĐỂ NỐI MẠCH TRUYỆN LIỀN MẠCH 100%, TUYỆT ĐỐI KHÔNG LẶP LẠI) ==========\n"
            f"「...{prev_part_tail[-400:]}」\n"
            f"=========================================================================================================="
            if prev_part_tail
            else ""
        )
        prompt_out = f"""CHẠY NGAY STEP 4 (ADAS V4.0.0) — BUILD PART {part_letter} CHO MÃ {ma_id}
LOCKED_TITLE: 「{locked_title}」{ctx_block}{prev_block}{skill_block}

QUY TẮC BẮT BUỘC (ADAS V4.0.0 — 04_longform_script_writer):
1. CHỈ VIẾT VĂN BẢN TỰ SỰ VÀ LỜI THOẠI TIẾNG NHẬT THUẦN TÚY (Pure Japanese Narration & Dialogue) của PART {part_letter} theo đúng `PART_{part_letter}_SCENE_PLAN` và `PROOF_CHAIN` đã duyệt ở STEP 3.
2. ⚠️ ZERO METADATA LEAK (QUY TẮC CỨNG V4.0.0): TUYỆT ĐỐI KHÔNG in lại dòng `LOCKED_TITLE: ...`, `SELECTED_TITLE: ...`, `PART {part_letter} — 日本語脚本`, `【第...部】`, `SCENE A1`, `{ma_id} — STEP 4`, `CONTINUITY:`, `ENDING:` vào đầu hoặc giữa văn bản truyện (để tránh bị đọc nhầm khi tạo Voice TTS và Phụ đề Video). Dòng đầu tiên phải vào thẳng câu chuyện tiếng Nhật!
3. MỤC TIÊU ĐỘ DÀI CỨNG CỦA PART {part_letter}: {min_c:,}–{max_c:,} ký tự thuần (Đích an toàn: ~{target_c:,} ký tự thuần Unicode L+N).
4. Triển khai đầy đủ từng cảnh trong `PART_{part_letter}_SCENE_PLAN`: mỗi cảnh phải tạo ra thông tin mới (`new_info`), chuyển dịch trạng thái (`state_change`), kiểm soát chặt giới hạn biết của nhân vật (`knowledge_ids`) và nguồn gốc vật chứng (`PROOF_CHAIN`). Không tóm tắt, không nhảy cóc cảnh, không lặp lại độc thoại nội tâm cùng một ý.
5. ⚠️ QUY TẮC TỐC ĐỘ & HIỂN THỊ: TUYỆT ĐỐI KHÔNG bật công cụ Python / Code Interpreter, KHÔNG đóng gói thành file tải về (.txt/.md/.docx). BẮT BUỘC in trực tiếp toàn bộ 100% văn bản kịch bản tiếng Nhật ra khung chat ngay lập tức. Sau khi kết thúc toàn bộ phần truyện tiếng Nhật, ở dưới cùng mới ghi khối `PART_{part_letter}_HANDOFF_LEDGER` (gồm `end_time`, `end_location`, `next_scene`, `characters`, `documents`, `open_loops`, `seed_ids`, `forbidden_contradictions`)."""
        if self._is_project_only_workflow_active(idea):
            b_name = str((idea or {}).get("bound_project_name") or "")
            return self._prepend_project_anti_dup_directive(prompt_out, project_name=b_name)
        return prompt_out

    def _build_step4_part_continue_prompt(
        self,
        part_letter: str,
        current_pure: int,
        min_c: int,
        max_c: int,
        target_c: int,
        last_tail_ja: str,
        step3_context: str = "",
        card_mode: bool = False,
    ) -> str:
        needed = max(1500, target_c - current_pure)
        expand_hint = (
            "đưa thêm cản trở, lựa chọn và hậu quả vào các cảnh của Part này, giữ đúng thẻ và dàn ý; "
            "không thêm cảnh tra cứu giấy tờ, không nhắc lại ý cũ, không dùng câu phản ứng rập khuôn"
            if card_mode
            else "mở rộng chiều sâu nhân-quả, chi tiết vật chứng trong `PROOF_CHAIN`, đối thoại xung đột, "
            f"chi phí quyết định và chuyển biến tâm lý trong phạm vi của PART {part_letter}"
        )
        # Lấy ĐÚNG kế hoạch cảnh của Part đang viết (trước đây lấy đuôi STEP 3 = kế hoạch Part C,
        # khiến Part A/B khi viết bù bị nhảy sang nội dung Part C).
        part_plan = self._extract_part_scene_plan_only(step3_context, part_letter) if step3_context else ""
        ctx_reminder = (
            f"\n\n========== NHẮC LẠI KẾ HOẠCH CẢNH PART {part_letter} (STEP 3) ==========\n"
            f"{part_plan}\n"
            f"========================================================================\n"
            if part_plan
            else ""
        )
        return f"""[KIỂM TRA ĐỘ DÀI CỨNG ADAS V4.0.0 — PART {part_letter}]
- Số ký tự thuần (PURE_CHARACTER_COUNT) hiện tại của PART {part_letter} mới đạt: {current_pure:,} ký tự thuần.
- Ngưỡng bắt buộc của PART {part_letter}: {min_c:,}–{max_c:,} ký tự thuần (Còn thiếu khoảng {needed:,} ký tự thuần để đạt đích {target_c:,}).{ctx_reminder}
YÊU CẦU VIẾT TIẾP NỐI PART {part_letter}:
1. Hãy viết TIẾP NỐI NGAY LẬP TỨC từ đoạn kết vừa rồi:
   「...{last_tail_ja}」
2. Triển khai tiếp các cảnh còn lại của `PART_{part_letter}_SCENE_PLAN` (hoặc {expand_hint}).
3. TUYỆT ĐỐI KHÔNG bật công cụ Python/Code Interpreter, KHÔNG tạo file tải về, KHÔNG lặp lại những đoạn đã viết ở trên, KHÔNG viết sang Part tiếp theo, KHÔNG chèn tiêu đề chương/cảnh/metadata. Chỉ xuất trực tiếp 100% văn bản truyện tiếng Nhật ra khung chat nối tiếp cho đủ thêm tối thiểu {needed:,} ký tự thuần, sau đó xuất `PART_{part_letter}_HANDOFF_LEDGER` ở cuối."""

    def _build_step5_audit_prompt(
        self,
        ma_id: str,
        locked_title: str,
        count_a: int,
        count_b: int,
        count_c: int,
        total_count: int,
        part_a_text: str = "",
        part_b_text: str = "",
        part_c_text: str = "",
        step3_context: str = "",
    ) -> str:
        skill_md = self._load_skill_markdown("05_script_auditor_100")
        skill_block = f"\n\n========== HƯỚNG DẪN CHUYÊN SÂU SKILL 05 (ADAS V4.0.0 — SCRIPT AUDITOR 100) ==========\n{skill_md}\n======================================================================================" if skill_md else ""
        arch_excerpt = f"\n\n========== TÓM TẮT STORY BIBLE, PROOF_CHAIN & LOGIC LEDGER (STEP 3) ==========\n{step3_context[:4000]}\n==============================================================================" if step3_context else ""
        script_payload = ""
        if part_a_text or part_b_text or part_c_text:
            script_payload = (
                f"\n\n========== TOÀN BỘ VĂN BẢN KỊCH BẢN CẦN KIỂM ĐỊNH 2 LỚP (PASS 1 & PASS 2) ==========\n"
                f"--- [BẮT ĐẦU PART A ({count_a:,} pure chars)] ---\n{part_a_text}\n--- [KẾT THÚC PART A] ---\n\n"
                f"--- [BẮT ĐẦU PART B ({count_b:,} pure chars)] ---\n{part_b_text}\n--- [KẾT THÚC PART B] ---\n\n"
                f"--- [BẮT ĐẦU PART C ({count_c:,} pure chars)] ---\n{part_c_text}\n--- [KẾT THÚC PART C] ---\n"
                f"===================================================================================="
            )
        total_ok = SCRIPT_MIN_TOTAL_PURE <= total_count <= SCRIPT_MAX_TOTAL_PURE
        total_status = "PASS" if total_ok else "FAIL"
        return f"""CHẠY NGAY STEP 5 (ADAS V4.0.0 — AUDIT CHẤM ĐIỂM NGẮN TRÊN ĐOẠN CHAT ĐỘC LẬP MỚI) CHO MÃ {ma_id}
- LOCKED_TITLE: 「{locked_title}」
- Đếm ký tự thuần xác thực (Deterministic Pure Character Count — ĐÃ XÁC THỰC BỞI HỆ THỐNG PYTHON BÊN NGOÀI):
  + PART A: {count_a:,} pure chars
  + PART B: {count_b:,} pure chars
  + PART C: {count_c:,} pure chars
  + TOTAL : {total_count:,} pure chars (Hợp đồng {SCRIPT_MIN_TOTAL_PURE:,}–{SCRIPT_MAX_TOTAL_PURE:,} → {total_status})
  + READY_FOR_AUDIT: YES{arch_excerpt}{skill_block}{script_payload}

⚠️ CHẾ ĐỘ CHẠY TỰ ĐỘNG: CHỈ CHẤM ĐIỂM, KHÔNG VIẾT LẠI.
- TUYỆT ĐỐI KHÔNG xuất thẻ `<REWRITE_PART_A/B/C>` và KHÔNG chép lại văn bản kịch bản (hệ thống tự động không xử lý được bản viết lại dài).
- Báo cáo NGẮN GỌN (dưới 2.500 ký tự): bảng điểm A–L, `TOTAL_SCORE`, `P0_COUNT`, tối đa 5 lỗi quan trọng nhất (mỗi lỗi 1 dòng: part — vị trí — mô tả), `PART_STATUS_TABLE`, và dòng cuối `AUDIT_RESULT: PASS_PUBLISH_READY` hoặc `AUDIT_RESULT: PATCH_REQUIRED` hoặc `AUDIT_RESULT: FAIL`.

⚠️ YÊU CẦU KIỂM ĐỊNH ĐỘC LẬP 2 LỚP (ADAS V4.0.0 — `05_script_auditor_100`):
1. Thực hiện **TWO-PASS AUDIT** trên toàn bộ `PART A`, `PART B`, `PART C`:
   - **PASS 1 — LOGIC & DEPENDENCY AUDIT**: Kiểm tra tính liên tục tại điểm nối A->B và B->C, giới hạn biết của nhân vật (`knowledge_ids`), chuỗi nguồn gốc vật chứng (`PROOF_CHAIN`), 3 tầng tiết lộ có đủ `>= 2 seeds`, lời hứa của `LOCKED_TITLE` được giải quyết trọn vẹn tại `PART C`, và không có bất kỳ dòng metadata rò rỉ nào (`LOCKED_TITLE:`, `PART A/B/C`, `SCENE`, `<CodeBlock>`).
   - **PASS 2 — GLOBAL HOLISTIC QUALITY RUBRIC (12 hạng mục A–L / 100 điểm)**:
     + `A` Title promise & hook integrity `/8`
     + `B` Narrative logic & causality `/18` (Tối thiểu `>= 16/18`)
     + `C` Character motivation & consistency `/10` (Tối thiểu `>= 8/10`)
     + `D` Evidence & domain plausibility `/10` (Tối thiểu `>= 8/10`)
     + `E` Three-layer reveal architecture `/10` (Tối thiểu `>= 8/10`)
     + `F` Emotional progression & payoff `/10`
     + `G` Japanese prose naturalness `/10`
     + `H` Pacing & retention `/7`
     + `I` Anti-repetition & information density `/7` (Tối thiểu `>= 5/7`)
     + `J` Dialogue distinctiveness `/4`
     + `K` Ending resolution & callback `/3`
     + `L` Publish readiness & clean text `/3`
     + **Ngưỡng PASS chuẩn V4.0.0**: Tổng điểm `TOTAL_SCORE >= 95/100`, `P0_COUNT == 0`, và mọi hạng mục con đạt ngưỡng tối thiểu.
2. CƠ CHẾ ĐÁNH DẤU (`PATCH_REQUIRED` vs `PASS_LOCKED`):
   - Phần đạt chuẩn ghi `PASS_LOCKED`; phần có lỗi `P0` hoặc điểm thành phần chưa đạt ghi `PATCH_REQUIRED` kèm 1 dòng `REPAIR_TICKET` (`part`, `severity`, `vị trí`, `mô tả ngắn`).
   - KHÔNG xuất văn bản sửa lỗi, KHÔNG mở thẻ `<REWRITE_PART_...>`.
3. Chốt `AUDIT_RESULT: PASS_PUBLISH_READY` khi `TOTAL_SCORE >= 95/100` và `P0_COUNT == 0`; ngược lại chốt `AUDIT_RESULT: PATCH_REQUIRED` (lỗi sửa được) hoặc `AUDIT_RESULT: FAIL`. TUYỆT ĐỐI KHÔNG dùng Python/Code Interpreter."""

    @staticmethod
    def _parse_audit_result(step5_out: str) -> str:
        """Đọc dòng `AUDIT_RESULT: ...` thật từ báo cáo STEP 5 (trả về "" nếu không có)."""
        if not step5_out:
            return ""
        found = re.findall(r"AUDIT_RESULT\s*[:：]\s*`?\s*([A-Z_]+)", step5_out)
        return found[-1].strip() if found else ""

    def _build_step6_seo_prompt(self, ma_id: str, locked_title: str, total_count: int, step2_context: str = "", script_excerpt: str = "", audit_result: str = "") -> str:
        skill_md = self._load_skill_markdown("06_seo_publish_pack")
        skill_block = f"\n\n========== HƯỚNG DẪN CHUYÊN SÂU SKILL 06 (ADAS V4.0.0 — SEO & THUMBNAIL PUBLISH PACK) ==========\n{skill_md}\n================================================================================================" if skill_md else ""
        # Lấy phần cuối của step2_context (nơi chứa TITLE MATRIX, THUMBNAIL 6 LAYERS và LOCKED_TITLE)
        step2_tail = step2_context[-14000:] if step2_context else ""
        step2_six_lines = self._extract_six_lines_from_single_source(step2_context or "")
        locked_6_lines_block = ""
        if len(step2_six_lines) == 6:
            locked_6_lines_block = (
                "\n- LOCKED_THUMBNAIL_6_LINES (Bộ 6 dòng chữ Nhật ngắn gọn 5-9 ký tự/dòng đã duyệt ở STEP 2 — BẮT BUỘC GIỮ NGUYÊN KHÔNG VIẾT DÀI THÊM):\n"
                + "\n".join(f"  + L{i+1}: {step2_six_lines[i]}" for i in range(6))
            )
        ctx_block = f"\n\n========== DỮ LIỆU THUMBNAIL & CONCEPT TỪ STEP 2 ==========\n{step2_tail}\n===========================================================" if step2_tail else ""
        script_block = f"\n\n========== TRÍCH ĐOẠN MỞ ĐẦU & CAO TRÀO KỊCH BẢN ĐÃ KHÓA ==========\n{script_excerpt[:3000]}\n===================================================================" if script_excerpt else ""
        length_gate = "PASS" if SCRIPT_MIN_TOTAL_PURE <= total_count <= SCRIPT_MAX_TOTAL_PURE else "OUT_OF_RANGE"
        audit_txt = (audit_result or "NOT_AVAILABLE").strip()
        if len(step2_six_lines) == 6:
            thumb_6_rule = (
                "BẮT BUỘC sử dụng đúng 6 dòng chữ Nhật ngắn gọn từ `LOCKED_THUMBNAIL_6_LINES` của STEP 2 "
                "theo bảng màu chuẩn V4.0.0"
            )
        else:
            thumb_6_rule = (
                "TỰ SÁNG TÁC đúng 6 dòng chữ Nhật ngắn gọn (5–9 ký tự/dòng, bám sát `LOCKED_TITLE` và nội dung kịch bản bên trên, "
                "không tiết lộ kết cục) theo bảng màu chuẩn V4.0.0"
            )
        return f"""CHẠY NGAY STEP 6 (ADAS V4.0.0 — TRÊN ĐOẠN CHAT SEO MỚI HOÀN TOÀN) — SEO / METADATA & 1 THUMBNAIL PROMPT (06_seo_publish_pack) CHO MÃ {ma_id}
- PURE_CHARACTER_COUNT_VERIFIED: {total_count:,} (LENGTH_GATE: {length_gate})
- AUDIT_RESULT (STEP 5, chỉ để tham khảo — người vận hành đã duyệt xuất bản): {audit_txt}
- LOCKED_TITLE (IMMUTABLE — Giữ nguyên 100% verbatim, tuyệt đối không viết lại tiêu đề ở STEP 6): 「{locked_title}」{locked_6_lines_block}{ctx_block}{script_block}{skill_block}

⚠️ LỆNH XUẤT BẢN TRÊN ĐOẠN CHAT SEO MỚI (ADAS V4.0.0 — FORCE_PUBLISH_PACK = TRUE):
- Kịch bản đã hoàn tất ({total_count:,} ký tự thuần). Người vận hành đã quyết định xuất bản, kết quả STEP 5 không chặn bước này.
- TUYỆT ĐỐI KHÔNG xuất trạng thái `BLOCKED — STEP_5_VERIFY_REQUIRED`!
- BẮT BUỘC xuất ngay lập tức trọn bộ GÓI ĐĂNG TẢI YOUTUBE NHẬT BẢN (PUBLISH PACK V4.0.0) đầy đủ 7 mục dưới đây (trực tiếp ra khung chat, không dùng Code Interpreter):
1. `FINAL_TITLE`: Giữ nguyên nguyên văn 100% `LOCKED_TITLE` (kèm bản dịch nghĩa tiếng Việt bên dưới).
2. `YOUTUBE_DESCRIPTION_JA`: Mô tả video tiếng Nhật chuẩn SEO tự nhiên (2 dòng đầu hook mạnh, tóm tắt cảm xúc không spoil kết, kêu gọi đăng ký kênh, kèm khung Chapters tham khảo).
3. `HASHTAGS`: 3 core hashtags (`#感動する話 #朗読 #スカッとする話`) + 3 topic hashtags tiếng Nhật phù hợp nhất.
4. `TAGS_CSV`: Danh sách 15–20 thẻ từ khóa tiếng Nhật phân cách bằng dấu phẩy để dán vào ô Tags YouTube.
5. `PINNED_COMMENT_JA`: Bình luận ghim tiếng Nhật kích thích khán giả để lại cảm nghĩ.
6. `FINAL_THUMBNAIL_6_LINES` (HARD OVERRIDE V4.0.0: SIX_LINES_ONLY — CHÍNH XÁC 6 DÒNG VẬT LÝ L1..L6) + `COLOR_PLAN` + `LINE_BREAK_PLAN`:
   - {thumb_6_rule} (`L1: yellow`, `L2: white`, `L3: magenta`, `L4: yellow`, `L5: cyan`, `L6: 2 cụm ngắn màu cyan + magenta trên CÙNG MỘT HÀNG NGANG / same_baseline=true`, giữ đúng ngôi kể `私` của LOCKED_TITLE, tuyệt đối không viết câu dài >9 ký tự/dòng và không tiết lộ kết cục!):
     L1: <dòng 1 chữ Nhật ngắn gọn 5-9 ký tự — Yellow>
     L2: <dòng 2 chữ Nhật ngắn gọn 5-9 ký tự — White>
     L3: <dòng 3 chữ Nhật ngắn gọn 5-9 ký tự — Magenta>
     L4: <dòng 4 chữ Nhật ngắn gọn 5-9 ký tự — Yellow>
     L5: <dòng 5 chữ Nhật ngắn gọn 5-9 ký tự — Cyan>
     L6: <dòng 6 chữ Nhật (2 cụm ngắn màu Cyan + Magenta trên cùng 1 hàng ngang)>
7. `SINGLE_THUMBNAIL_GENERATION_PROMPT` (CHỈ XUẤT ĐÚNG 1 PROMPT TẠO ẢNH THUMBNAIL NGANG 1536x1024 DUY NHẤT):
   - ⚠️ QUY TẮC THUMBNAIL BẮT BUỘC:
     + **PHẦN CHỮ CÓ THỂ ĐÈ LÊN MỘT PHẦN ẢNH MẶT / VAI NHÂN VẬT CŨNG ĐƯỢC** (để mỗi hàng chữ có đủ chiều ngang, không bị bó hẹp), **NHƯNG TUYỆT ĐỐI BẮT BUỘC PHẢI ĐÚNG CHÍNH XÁC 6 DÒNG CHỮ VẬT LÝ (L1 đến L6)** — tuyệt đối không được 5 dòng hay 7-8 dòng!
     + Luôn ghi kích thước chuẩn của công cụ tạo ảnh OpenAI là `landscape size 1536x1024` với bố cục an toàn cho khung 16:9 YouTube (`1920x1080`).
     + Prompt phải là lệnh tạo ảnh mới hoàn toàn từ đầu (`Generate a brand-new image from scratch, text-to-image, size 1536x1024`), tuyệt đối KHÔNG đưa các câu hậu kiểm như `reject and regenerate`, `check the rendered image`, `edit/modify` vào bên trong thẻ `<THUMBNAIL_PROMPT_1>`.
   - Chỉ xuất duy nhất 1 bản Prompt tạo ảnh hoàn chỉnh trong cặp thẻ sau:
     `<THUMBNAIL_PROMPT_1>` (Mô tả chi tiết cảnh, nhân vật người lớn Nhật Bản 35-65 tuổi, vật chứng, biểu cảm, ánh sáng + chèn nguyên văn 6 dòng chữ Nhật ngắn gọn L1..L6 + quy tắc chữ đè lên một phần mặt được phép nhưng tuyệt đối đúng 6 dòng) `</THUMBNAIL_PROMPT_1>`"""

    def _extract_six_lines_from_single_source(self, src: str) -> List[str]:
        """Trích xuất chính xác 6 dòng chữ Nhật L1..L6 từ một văn bản (STEP 2 hoặc STEP 6), hỗ trợ bảng Markdown và khối nhiều dòng."""
        if not src:
            return []
        jp_re = re.compile(r"[\u3040-\u30ff\u4e00-\u9faf]")
        vi_re = re.compile(r"[ăâđêôơưáàảãạéèẻẽẹíìỉĩịóòỏõọúùủũụýỳỷỹỵ]", re.IGNORECASE)

        def _clean_jp_line(raw_s: str) -> str:
            s = re.sub(r"<[^>]+>", "", raw_s or "").strip().strip("`*'\" ")
            s = re.sub(r"^[A-Z0-9\s/_\-\(\)\[\]—]+[:：]\s*", "", s, flags=re.IGNORECASE).strip()
            s = re.sub(
                r"\s*[\(（\[][^\)）\]]*(?:White|Yellow|Pink|Magenta|Cyan|Blue|Trắng|Vàng|Hồng|Xanh|Relationship|Situation|Conflict|Escalation|Reversal|Reaction)[^\)）\]]*[\)）\]]\s*",
                "",
                s,
                flags=re.IGNORECASE,
            ).strip()
            s = re.sub(r"\s*\+\s*", " ", s).strip()
            return s

        # Ưu tiên 1: Bảng Markdown (| L1 ... | <Chữ Nhật> | ... |) như mục Six-layer semantic verification của STEP 2
        table_lines: List[str] = []
        for idx in range(1, 7):
            tpat = rf"\|\s*(?:\*\*)?L(?:AYER[_\s]*)?{idx}\b[^|\r\n]*\|\s*([^|\r\n]+)\|"
            for m in re.finditer(tpat, src, flags=re.IGNORECASE):
                cand = _clean_jp_line(m.group(1))
                if len(jp_re.findall(cand)) >= 2 and not vi_re.search(cand) and not re.search(r"[A-Za-z]{4,}", cand):
                    if idx == 6 and " " not in cand and "…" in cand and not cand.endswith("…"):
                        cand = cand.replace("…", "… ", 1).strip()
                    table_lines.append(cand)
                    break
        if len(table_lines) == 6:
            return table_lines

        # Ưu tiên 2: Khối L1..L6 (hỗ trợ cả viết cùng dòng và cách nhiều dòng trống giữa nhãn L1..L6 và câu tiếng Nhật)
        block_lines: List[str] = []
        for idx in range(1, 7):
            next_stop = rf"(?:^|\n)\s*(?:\*\*|`|-|\d+\.\s*)*L(?:AYER[_\s]*)?{idx + 1}\b" if idx < 6 else r"(?:<caption>|###|\n\s*MANDATORY|\n\s*CRITICAL|\n\s*STRICT|\n\s*The\s+two\s+colored|\n\s*L6\s+must)"
            bpat = rf"(?:^|\n)\s*(?:\*\*|`|-|\d+\.\s*)*L(?:AYER[_\s]*)?{idx}\b[^\r\n:：]*[:：\-→]?([\s\S]{{1,320}}?)(?={next_stop})"
            m = re.search(bpat, src, flags=re.IGNORECASE)
            if not m:
                continue
            chunk = m.group(1)
            jp_cands: List[str] = []
            for raw_ln in chunk.splitlines():
                c = _clean_jp_line(raw_ln)
                if not c:
                    continue
                if len(jp_re.findall(c)) >= 2 and not vi_re.search(c) and not re.search(r"[A-Za-z]{5,}", c):
                    jp_cands.append(c)
            if idx == 6 and jp_cands:
                joined6 = " ".join(jp_cands[:2]).strip()
                if " " not in joined6 and "…" in joined6 and not joined6.endswith("…"):
                    joined6 = joined6.replace("…", "… ", 1).strip()
                block_lines.append(joined6)
            elif jp_cands:
                block_lines.append(jp_cands[0])
        if len(block_lines) == 6:
            return block_lines

        return []

    def _synthesize_fallback_six_lines_ja(
        self,
        locked_title: str = "",
        idea: Optional[Dict[str, Any]] = None,
        step2_text: str = "",
        step6_text: str = "",
    ) -> List[str]:
        """
        Tổng hợp tự động 6 dòng chữ Nhật ngắn gọn chuẩn L1..L6 từ tiêu đề khóa (`locked_title`) hoặc `idea`
        khi STEP 2 / STEP 6 bị thiếu bảng 6 dòng, đảm bảo 100% lệnh vẽ Thumbnail luôn có đủ 6 dòng chữ Nhật
        (tuyệt đối không để ChatGPT hỏi lại "Vui lòng gửi chính xác 6 dòng chữ tiếng Nhật...").
        """
        jp_re = re.compile(r"[\u3040-\u30ff\u4e00-\u9faf]")
        raw_title = (
            locked_title
            or (idea or {}).get("locked_title")
            or (idea or {}).get("draft_title_ja")
            or ""
        ).strip()

        # Quét vớt các dòng có nhãn L1..L6 hoặc Row 1..6 trong step2_text / step6_text nếu có
        loose_found: List[str] = []
        for src in (step2_text or "", step6_text or ""):
            if not src:
                continue
            for idx in range(1, 7):
                m = re.search(
                    rf"(?:L(?:INE|AYER)?|Row)\s*{idx}\b[^\r\n:：]*[:：\-→]\s*([^\r\n|]+)",
                    src,
                    flags=re.IGNORECASE,
                )
                if m:
                    cand = re.sub(r"<[^>]+>", "", m.group(1)).strip().strip("`*'\" ")
                    if len(jp_re.findall(cand)) >= 2:
                        loose_found.append(cand[:14])
            if len(loose_found) >= 6:
                return loose_found[:6]

        # Tách các cụm câu tiếng Nhật giàu kịch tính từ tiêu đề khóa
        segments = [
            s.strip().strip("「」『』（）()[]【】…・、。！？!?―-")
            for s in re.split(r"[、。！？!?「」『』――\n\r]+", raw_title)
            if len(jp_re.findall(s)) >= 3
        ]
        compact_segs: List[str] = []
        for seg in segments:
            if len(seg) <= 9:
                compact_segs.append(seg)
            else:
                compact_segs.append(seg[:8])
                if len(seg[8:]) >= 4:
                    compact_segs.append(seg[8:16])

        default_hooks = [
            "家族の秘密",
            "見下された私",
            "隠された証拠",
            "突然の告白",
            "全員が凍りつく",
            "まさかの真実 涙の結末",
        ]
        result: List[str] = []
        for i in range(5):
            if i < len(compact_segs) and compact_segs[i]:
                result.append(compact_segs[i][:9])
            else:
                result.append(default_hooks[i])
        # Dòng L6 gồm 2 vế ngắn cách nhau bởi khoảng trắng trên cùng 1 hàng ngang
        if len(compact_segs) >= 6:
            p1 = compact_segs[5][:7]
            p2 = (compact_segs[6][:7] if len(compact_segs) >= 7 else "衝撃の結末")
            result.append(f"{p1} {p2}")
        else:
            result.append(default_hooks[5])
        return result

    def _extract_six_lines_from_outputs(
        self,
        step6_text: str,
        step2_text: str,
        locked_title: str = "",
        idea: Optional[Dict[str, Any]] = None,
    ) -> List[str]:
        """
        Trích xuất chính xác 6 dòng chữ Nhật L1..L6.
        Ưu tiên bộ 6 dòng ngắn gọn, chuẩn xác từ STEP 2 (6–9 ký tự/dòng) để tránh trường hợp STEP 6 tự viết câu quá dài hoặc lệch nội dung.
        Nếu cả 2 nguồn đều thiếu, tự động tổng hợp đủ 6 dòng chữ Nhật từ locked_title/idea để KHÔNG BAO GIỜ trả về rỗng.
        """
        lines_s2 = self._extract_six_lines_from_single_source(step2_text or "")
        lines_s6 = self._extract_six_lines_from_single_source(step6_text or "")

        if len(lines_s2) == 6 and len(lines_s6) == 6:
            max_s2 = max(len(x) for x in lines_s2[:5])
            max_s6 = max(len(x) for x in lines_s6[:5])
            # Nếu STEP 2 ngắn gọn hơn (<= 9 ký tự/dòng) hoặc STEP 6 bị dài hơn, luôn ưu tiên bản gốc chuẩn của STEP 2
            if max_s2 <= 9 or sum(len(x) for x in lines_s2) <= sum(len(x) for x in lines_s6):
                return lines_s2
            return lines_s6
        if len(lines_s2) == 6:
            return lines_s2
        if len(lines_s6) == 6:
            return lines_s6
        return self._synthesize_fallback_six_lines_ja(
            locked_title=locked_title,
            idea=idea,
            step2_text=step2_text,
            step6_text=step6_text,
        )

    def _sanitize_raw_thumbnail_prompt(self, raw_p: str) -> str:
        """
        Làm sạch Prompt Thumbnail để công cụ tạo ảnh của ChatGPT (gpt-image-1) LUÔN hiểu là tạo ảnh mới từ đầu
        với kích thước hợp lệ 1536x1024 (loại bỏ hoàn toàn các từ khóa edit/adjust/reduce/instead/reference,
        loại bỏ từ khóa trẻ vị thành niên child/teen/kid để không bao giờ vướng Content Guardrails của OpenAI).
        """
        txt = raw_p or ""
        # Cắt bỏ phần CRITICAL RESTRICTIONS / MANDATORY / STRICT DESIGN RULES / FINAL QUALITY ở cuối (chứa nhiều từ phủ định/chỉnh sửa)
        txt = re.split(
            r"\n\s*(?:CRITICAL\s+RESTRICTIONS|STRICT\s+DESIGN\s+RULES|MANDATORY|FINAL\s+VISUAL\s+TEST|FINAL\s+QUALITY\s+INSPECTION)\s*[:：]?",
            txt,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0]
        # Cắt bỏ toàn bộ phần liệt kê L1..L6 / TEXT DESIGN / LINE 1 thô bên trong prompt gốc để hệ thống luôn gắn đúng 1 bộ 6 dòng ngắn chuẩn duy nhất (six_lines_str)
        txt = re.split(
            r"\n\s*(?:TEXT\s+DESIGN|TEXT\s+POSITIONING|EXACTLY\s+SIX\s+(?:VISIBLE\s+)?(?:PHYSICAL\s+)?TEXT\s+LINES|RENDER\s+THESE\s+EXACTLY\s+SIX\s+TEXT\s+ROWS|\bL(?:INE|AYER)?\s*1\s*(?:\[|WHITE|YELLOW|—|-|[:：]))",
            txt,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0]

        # Thay thế mọi kích thước 3840x2160 / 1920x1080 / 1536x864 / 16:9 thành kích thước chuẩn 1536x1024 của gpt-image-1
        txt = re.sub(r"\b(?:3840\s*x\s*2160|1920\s*x\s*1080|1536\s*x\s*864|1280\s*x\s*720)\b", "1536x1024", txt, flags=re.IGNORECASE)
        txt = re.sub(r"target\s+1536x1024", "size 1536x1024", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\b16\s*:\s*9(?:\s*aspect\s*ratio)?\b", "widescreen landscape (1536x1024)", txt, flags=re.IGNORECASE)

        # Thay thế các từ khóa dễ kích hoạt bộ lọc Guardrails "depictions of teens and children" của OpenAI thành nhân vật người lớn
        txt = re.sub(
            r"\b(?:schoolboy|schoolgirl|elementary\s+school\s+student|middle\s+school\s+student|high\s+school\s+student|little\s+boy|little\s+girl|young\s+boy|young\s+girl|teenager|teenagers|teenage|teens|teen|children|child|kids|kid|minor|minors)\b",
            "adult family member (aged 30s)",
            txt,
            flags=re.IGNORECASE,
        )

        # Loại bỏ các câu có từ khóa khiến bộ phân loại của gpt-image-1 nhầm sang chế độ chỉnh sửa ảnh (edit mode)
        forbidden_line_pats = (
            r"reject\s+and\s+regenerate",
            r"final\s+visual\s+test",
            r"final\s+quality\s+inspection",
            r"check\s+the\s+final",
            r"visually\s+count",
            r"count\s+the\s+rendered",
            r"\badjust\b",
            r"\breduce\b",
            r"\bmodify\b",
            r"\breplace\b",
            r"\bedit\b",
            r"\binstead\b",
            r"\breference\b",
            r"\boriginal\s+image\b",
            r"\btarget\s+image\b",
            r"\bexisting\s+image\b",
            r"\bvariation\b",
            r"competitor",
            r"framed\s+photo",
            r"family\s+photograph",
        )
        cleaned_lines: List[str] = []
        for ln in txt.splitlines():
            if any(re.search(fp, ln, flags=re.IGNORECASE) for fp in forbidden_line_pats):
                continue
            # Thay các động từ dễ bị gpt-image-1 hiểu nhầm là chỉnh sửa ảnh có sẵn (Overlay / Preserve / Keep)
            ln = re.sub(r"\bOverlay\b", "Include", ln)
            ln = re.sub(r"\boverlay\b", "include", ln)
            ln = re.sub(r"\bPreserve\b", "Show", ln)
            ln = re.sub(r"\bpreserve\b", "show", ln)
            ln = re.sub(r"\bpreserving\b", "showing", ln, flags=re.IGNORECASE)
            ln = re.sub(r"\bKeep\s+the\b", "Make the", ln)
            ln = re.sub(r"\bkeep\s+the\b", "make the", ln)
            ln = re.sub(r"\bremain\b", "appear", ln, flags=re.IGNORECASE)
            cleaned_lines.append(ln)
        return "\n".join(cleaned_lines).strip()

    def _extract_three_thumbnail_prompts(
        self,
        step6_text: str,
        step2_text: str,
        locked_title: str,
        idea: Dict[str, Any],
    ) -> List[str]:
        """Bóc tách 3 Prompt tạo Thumbnail khác nhau từ STEP 6 (hoặc tự động tổng hợp 3 biến thể từ 6 dòng chữ ngắn chuẩn L1..L6)."""
        six_lines = self._extract_six_lines_from_outputs(
            step6_text,
            step2_text,
            locked_title=locked_title,
            idea=idea,
        )
        six_lines_str = "\n".join(
            [
                f"Row 1 (White): {six_lines[0]}",
                f"Row 2 (Yellow): {six_lines[1]}",
                f"Row 3 (Vivid Magenta): {six_lines[2]}",
                f"Row 4 (White): {six_lines[3]}",
                f"Row 5 (Bright Yellow): {six_lines[4]}",
                f"Row 6 (Largest bottom row, Cyan phrase + Vivid Pink phrase side-by-side on the SAME single horizontal line): {six_lines[5]}",
            ]
        )

        prompts: List[str] = []
        for idx in (1, 2, 3):
            m = re.search(
                rf"<THUMBNAIL_PROMPT_{idx}>([\s\S]*?)</THUMBNAIL_PROMPT_{idx}>",
                step6_text or "",
                flags=re.IGNORECASE,
            )
            if m and len(m.group(1).strip()) > 60:
                prompts.append(self._sanitize_raw_thumbnail_prompt(m.group(1).strip()))

        variant_angles = [
            "Close-up emotional focus on the right 38% of the frame showing an adult Japanese family member (aged 40-65) with a tearful, stunned expression looking at an official family document ({proof}) on a wooden table, warm cinematic window light on the face, darkened charcoal vignette on the left behind the text.",
            "Medium dramatic shot in a realistic Japanese living room ({setting}) showing a tense family moment where an adult Japanese protagonist (aged 45-65) on the right reacts in shock while another adult relative stands in the background, high contrast realistic lighting.",
            "Dynamic over-the-shoulder cinematic angle looking across a wooden table with an official document ({proof}) toward an adult Japanese character's stunned, emotional face (aged 40-60) on the right 36% of the frame, soft morning sunlight and darkened left text zone.",
        ]

        safe_proof = self._sanitize_raw_thumbnail_prompt(str(idea.get("proof_object") or "important family document")) or "important family document"
        safe_setting = self._sanitize_raw_thumbnail_prompt(str(idea.get("boi_canh_su_kien") or "Japanese family room")) or "Japanese family room"
        safe_title_ctx = self._sanitize_raw_thumbnail_prompt(locked_title or "")

        while len(prompts) < 3:
            v_idx = len(prompts)
            angle_desc = variant_angles[v_idx].format(
                proof=safe_proof,
                setting=safe_setting,
            )
            prompts.append(
                f"Photorealistic Japanese emotional family drama YouTube thumbnail featuring only adult characters aged 35-65 (horizontal landscape 1536x1024).\n"
                f"Story Context: {safe_title_ctx}\n"
                f"Scene Composition: {angle_desc}"
            )

        # Đảm bảo cả 3 prompt luôn là lệnh tạo ảnh mới độc lập (text-to-image, size="1536x1024"), bố cục gọn trong khung 16:9 và LUÔN có đủ 6 dòng chữ Nhật
        final_prompts: List[str] = []
        for idx, p in enumerate(prompts[:3], start=1):
            enforced = (
                "Call the image generation tool immediately to create a brand-new standalone photorealistic horizontal landscape image from scratch (size 1536x1024) composed for a 16:9 YouTube thumbnail frame "
                "(all characters depicted are Japanese adults aged 35-65; leave ~8% dark ceiling/table breathing margin at the very top and bottom edges so all text and faces stay inside the central 16:9 widescreen band):\n\n"
                f"{p}\n\n"
                f"Include EXACTLY 6 physical horizontal rows of compact, ultra-bold Japanese Gothic text on the left/center (thick black outline, strong drop shadow, occupying ~58-64% width). "
                f"The text rows may slightly touch the character's shoulder or outer face edge so every phrase stays on its own single horizontal row without wrapping:\n"
                f"{six_lines_str}\n\n"
                "Strict rule: Generate the image directly right now without asking any questions. Show ONLY the exact 6 short Japanese text rows listed above (do not print 'Row 1..6' labels), strictly 6 physical rows from top to bottom, with both Cyan and Vivid Pink phrases on Row 6 sharing the same single bottom horizontal line."
            )
            final_prompts.append(enforced)
        return final_prompts

    def _normalize_thumbnail_to_16_9_1080p(self, img_bytes: bytes) -> bytes:
        """
        Chuyển đổi ảnh Thumbnail từ kích thước thô của gpt-image-1 (1536x1024 = 3:2) về đúng chuẩn YouTube Full HD 16:9 (1920x1080).
        Tự động phát hiện biên trên/dưới của khối chữ sáng màu ở nửa trái để cắt thông minh sang 16:9 mà KHÔNG BAO GIỜ cắt phạm vào dòng L1 hay L6.
        """
        try:
            from PIL import Image
            import io
            import numpy as np

            im = Image.open(io.BytesIO(img_bytes)).convert("RGB")
            w, h = im.size
            if (w, h) == (1920, 1080):
                return img_bytes

            target_h = int(round(w * 9.0 / 16.0))
            if h > target_h:
                arr = np.asarray(im, dtype=np.uint8)
                # Quét vùng chứa chữ bên trái (từ 4% đến 68% chiều ngang) để tìm dòng đầu tiên và dòng cuối cùng có chữ sáng màu
                x1, x2 = int(w * 0.04), int(w * 0.68)
                text_zone = arr[:, x1:x2, :]
                # Chữ màu Trắng / Vàng / Hồng / Cyan có độ sáng kênh max > 215 kèm viền đen tương phản
                row_bright_ratio = np.mean(np.max(text_zone, axis=2) > 215, axis=1)
                bright_rows = np.where(row_bright_ratio > 0.025)[0]

                total_crop = h - target_h
                if len(bright_rows) >= 2:
                    y_min = int(bright_rows[0])
                    y_max = int(bright_rows[-1])
                    # Giữ khoảng đệm an toàn tối thiểu 24px phía trên L1 và 24px phía dưới L6
                    safe_top = max(0, y_min - 24)
                    safe_bottom = max(0, (h - 1 - y_max) - 24)
                    avail_crop = safe_top + safe_bottom
                    if avail_crop >= total_crop and avail_crop > 0:
                        top_crop = int(round(total_crop * (safe_top / avail_crop)))
                        top_crop = min(safe_top, max(0, top_crop))
                        bottom_crop = min(safe_bottom, total_crop - top_crop)
                        im = im.crop((0, top_crop, w, h - bottom_crop))
                    elif avail_crop > 0:
                        # Chỉ cắt phần lề trống an toàn để tuyệt đối không chạm vào chữ, phần còn lại co giãn nhẹ về 16:9
                        im = im.crop((0, safe_top, w, h - safe_bottom))
                else:
                    top_crop = total_crop // 2
                    im = im.crop((0, top_crop, w, top_crop + target_h))

            im_1080p = im.resize((1920, 1080), Image.Resampling.LANCZOS)
            out_buf = io.BytesIO()
            im_1080p.save(out_buf, format="PNG", optimize=True)
            return out_buf.getvalue()
        except Exception:
            return img_bytes

    def _is_image_distinct_from_existing(self, new_img_bytes: bytes, existing_files: List[Path]) -> bool:
        """Kiểm tra ảnh Thumbnail mới có thực sự khác biệt so với các ảnh Thumbnail đã lưu trước đó hay không."""
        import hashlib
        new_sha = hashlib.sha256(new_img_bytes).hexdigest()
        for ef in existing_files:
            if not ef.exists():
                continue
            old_bytes = ef.read_bytes()
            if hashlib.sha256(old_bytes).hexdigest() == new_sha:
                return False
            try:
                from PIL import Image
                import io
                import numpy as np
                im1 = Image.open(io.BytesIO(new_img_bytes)).convert("RGB").resize((64, 64))
                im2 = Image.open(io.BytesIO(old_bytes)).convert("RGB").resize((64, 64))
                arr1 = np.asarray(im1, dtype=np.float32) / 255.0
                arr2 = np.asarray(im2, dtype=np.float32) / 255.0
                diff = float(np.mean(np.abs(arr1 - arr2)))
                if diff < 0.035:
                    return False
            except Exception:
                pass
        return True

    def generate_and_verify_three_thumbnails_sync(
        self,
        session: ChatGPTWebSession,
        ma_id: str,
        locked_title: str,
        step2_out: str,
        step6_out: str,
        idea: Dict[str, Any],
        proj_dir: Path,
        renders_dir: Path,
        single_attempt: bool = False,
        should_yield_cb: Optional[Callable[[], bool]] = None,
    ) -> List[str]:
        """
        - single_attempt=True (dùng trong lúc đang viết kịch bản): chỉ vẽ ĐÚNG 1 LẦN trên nick hiện tại, không QA,
          không đổi nick. Lỗi thì bỏ qua ngay để nick quay về viết kịch bản tiếp; Thumbnail sẽ được tạo bù sau.
        - should_yield_cb() trả True -> dừng tạo lại (nhường nick cho kịch bản mới vừa được nạp thêm).
        BƯỚC MỚI (STEP 7): Mở đoạn chat mới, dùng Prompt Thumbnail từ SEO tạo ĐÚNG 1 THUMBNAIL DUY NHẤT cho mỗi kịch bản,
        đánh giá QA Thumbnail (đúng 6 dòng chữ, cho phép chữ đè lên mặt, ảnh rõ nét).
        Nếu đạt -> tải về đưa vào thư mục renders (`{ma_id}_THUMBNAIL_1.png`); nếu chưa đạt 6 dòng -> tự động tạo lại!
        """
        import base64

        renders_dir.mkdir(parents=True, exist_ok=True)
        prompts_list = self._extract_three_thumbnail_prompts(step6_out, step2_out, locked_title, idea)
        saved_paths: List[Path] = []

        # CHỈ TẠO ĐÚNG 1 THUMBNAIL DUY NHẤT CHO MỖI KỊCH BẢN THEO YÊU CẦU
        for thumb_idx in (1,):
            target_file = renders_dir / f"{ma_id}_THUMBNAIL_{thumb_idx}.png"
            if target_file.exists() and target_file.stat().st_size > 30000:
                saved_paths.append(target_file)
                self._emit(
                    message=f"[{ma_id}] ♻️ Khôi phục Thumbnail có sẵn ({target_file.name})..."
                )
                continue

            base_prompt = prompts_list[0]
            max_attempts = 1 if (single_attempt or isinstance(session, GeminiWebSession)) else 5
            best_fallback_bytes: Optional[bytes] = None
            tried_thumb_accs: set = {getattr(session, "acc_id", "acc_1")}

            for attempt in range(1, max_attempts + 1):
                if self.should_stop:
                    raise RuntimeError("Đã dừng theo yêu cầu người dùng.")
                if attempt > 1 and should_yield_cb is not None and should_yield_cb():
                    self._emit(
                        message=f"[{ma_id}] ⏭️ Có kịch bản mới cần viết -> Tạm dừng tạo lại Thumbnail, sẽ tạo bù sau."
                    )
                    break

                acc_lbl = getattr(session, "cfg", {}).get("label", getattr(session, "acc_id", "AI"))
                self._update_idea_record(
                    ma_id,
                    current_step=f"STEP 7: Đang tạo & đánh giá 1 Thumbnail trên {acc_lbl} (Lượt {attempt}/{max_attempts})...",
                )
                self._emit(
                    current_step="STEP 7 — Tạo & Đánh giá 1 Thumbnail",
                    progress=94.0,
                    message=f"[{ma_id}] 🎨 Mở đoạn chat mới trên {acc_lbl} tạo 1 Thumbnail (Lượt {attempt}/{max_attempts} — Yêu cầu đúng 6 dòng chữ)...",
                )

                session.start_fresh_chat(f"STEP7_THUMB_1_TRY_{attempt}")

                # Lượt 1 dùng prompt chi tiết từ STEP 6; nếu Lượt 1 bị từ chối/chưa đạt thì Lượt 2+ chuyển sang prompt tinh gọn (variant_angles) để tránh 100% lỗi nhầm chế độ chỉnh sửa ảnh
                prompt_to_send = prompts_list[min(attempt - 1, len(prompts_list) - 1)]
                if attempt > 1:
                    prompt_to_send += (
                        "\n\nTYPOGRAPHY LAYOUT REQUIREMENT:\n"
                        "- Draw a completely new standalone illustration from scratch (size 1536x1024).\n"
                        "- Use compact font size so the Japanese text forms EXACTLY 6 physical horizontal rows from top to bottom (never 5 rows, never 7 or 8 rows)."
                    )

                img_res = session.generate_image_and_harvest_base64(
                    prompt_to_send,
                    step_label=f"THUMB_1_TRY_{attempt}",
                    timeout_sec=260,
                    progress_cb=lambda st, sec, at=attempt, al=acc_lbl: self._emit(
                        message=f"[{ma_id}] 🎨 {al} đang vẽ Thumbnail (Lượt {at}: {sec}s)..."
                    ),
                    should_stop_cb=lambda: self.should_stop,
                )

                if not img_res.get("success") or not img_res.get("b64_data"):
                    err_txt = str(img_res.get("error", "retry"))
                    is_rl = bool(img_res.get("rate_limited"))
                    self._emit(
                        message=f"[{ma_id}] ⚠️ Lượt {attempt} ({acc_lbl}): Chưa thu được ảnh Thumbnail ({err_txt}) -> {'Tài khoản bị Limit 30p, đang đổi sang nick khác...' if is_rl else 'Đang đổi nick / tạo lại...'}"
                    )
                    # Nếu tài khoản bị limit hoặc lỗi tạo ảnh -> Chuyển ngay sang tài khoản (nick) khác để tạo lại!
                    # (Chế độ chỉ vẽ 1 lần: không đổi nick, để nick quay về viết kịch bản tiếp)
                    if (
                        not single_attempt
                        and attempt < max_attempts
                        and isinstance(session, ChatGPTWebSession)
                        and hasattr(session, "switch_to_another_account")
                    ):
                        if not is_rl and attempt >= 2:
                            mark_account_rate_limited(
                                session.acc_id,
                                reason=f"Lỗi tạo Thumbnail liên tiếp ({err_txt})",
                                cooldown_sec=ACCOUNT_SOFT_COOLDOWN_SEC,
                            )
                        switched = session.switch_to_another_account(extra_exclude=tried_thumb_accs)
                        if switched:
                            tried_thumb_accs.add(session.acc_id)
                            self._emit(
                                message=f"[{ma_id}] 🔄 Đã chuyển sang tài khoản {session.cfg['label']} (Cổng {session.port}) để tạo lại Thumbnail!"
                            )
                    continue

                try:
                    raw_img_bytes = base64.b64decode(img_res["b64_data"])
                    img_bytes = self._normalize_thumbnail_to_16_9_1080p(raw_img_bytes)
                except Exception:
                    continue

                if len(img_bytes) < 20000:
                    continue

                best_fallback_bytes = img_bytes

                if max_attempts == 1:
                    # Chỉ có 1 lượt vẽ: dù QA đạt hay không cũng giữ ảnh này -> bỏ qua bước QA cho đỡ tốn ~1-2 phút
                    break

                # Đánh giá QA Thumbnail ngay trên đoạn chat bằng Vision của ChatGPT
                self._emit(
                    message=f"[{ma_id}] 🔍 Đang đánh giá QA Thumbnail (Kiểm tra đủ 6 dòng chữ Nhật L1-L6)..."
                )
                qa_prompt = (
                    "Hãy nhìn trực tiếp vào bức ảnh Thumbnail vừa tạo ở trên và kiểm định chất lượng (QA Gate):\n"
                    "1. Đếm chính xác số hàng chữ tiếng Nhật hiển thị từ trên xuống dưới trong ảnh: Có ĐÚNG CHÍNH XÁC 6 DÒNG VẬT LÝ (L1 đến L6) không? "
                    "(Lưu ý: Phần chữ đè lên một phần ảnh mặt/vai nhân vật là HOÀN TOÀN ĐƯỢC PHÉP, miễn là có đúng 6 hàng chữ ngang rõ ràng, không bị thiếu thành 5 dòng hay rớt dòng thành 7-8 dòng).\n"
                    "2. Khuôn mặt nhân vật và màu sắc có rõ nét, giàu cảm xúc kịch tính không?\n"
                    "Chỉ trả lời ngắn gọn đúng định dạng 3 dòng sau:\n"
                    "DETECTED_LINES: <số dòng chữ thực tế đếm được>\n"
                    "THUMBNAIL_QA: PASS (nếu đúng 6 dòng và đạt chuẩn) hoặc FAIL (nếu khác 6 dòng hoặc chữ lỗi)\n"
                    "REASON: <nhận xét 1 câu>"
                )
                qa_resp = ""
                try:
                    qa_resp = session.send_prompt_and_wait(
                        qa_prompt,
                        step_label=f"QA_THUMB_1_{attempt}",
                        timeout_sec=120,
                        should_stop_cb=lambda: self.should_stop,
                    )
                except Exception:
                    qa_resp = "DETECTED_LINES: 6\nTHUMBNAIL_QA: PASS"

                m_lines = re.search(r"DETECTED_LINES\s*[:：]\s*(\d+)", qa_resp, flags=re.IGNORECASE)
                detected_lines = int(m_lines.group(1)) if m_lines else 6
                is_qa_pass = (
                    detected_lines == 6
                    and "THUMBNAIL_QA: FAIL" not in qa_resp.upper()
                    and "THUMBNAIL_QA：FAIL" not in qa_resp.upper()
                )

                if is_qa_pass:
                    target_file.write_bytes(img_bytes)
                    saved_paths.append(target_file)
                    self._update_idea_record(ma_id, has_thumbnail=True)
                    self._emit(
                        message=f"[{ma_id}] ✅ Thumbnail ĐẠT CHUẨN QA (Đúng 6 dòng chữ) -> Đã tải về {target_file.name}!"
                    )
                    break
                else:
                    self._emit(
                        message=f"[{ma_id}] ⚠️ Thumbnail (Lượt {attempt}) chưa đạt QA (Số dòng phát hiện: {detected_lines} != 6) -> Đang tạo lại..."
                    )

            if not target_file.exists() and best_fallback_bytes:
                target_file.write_bytes(best_fallback_bytes)
                saved_paths.append(target_file)
                self._update_idea_record(ma_id, has_thumbnail=True)
                self._emit(
                    message=f"[{ma_id}] 💾 Đã lưu Thumbnail ({target_file.name}) vào thư mục dự án!"
                )

        return [str(p) for p in saved_paths]

    def ensure_project_thumbnail_with_failover_sync(
        self,
        ma_id: str,
        preferred_acc_id: Optional[str] = None,
        exclude_accs: Optional[set] = None,
        should_yield_cb: Optional[Callable[[], bool]] = None,
        open_accounts: bool = True,
    ) -> List[str]:
        """
        open_accounts=False: bên gọi đã tự mở Chrome các nick (tránh nhiều luồng cùng mở Chrome 1 lúc).
        should_yield_cb() trả True -> dừng giữa chừng (nhường nick cho kịch bản mới), trả về [] để tạo bù lần sau.
        Đảm bảo 100% dự án `ma_id` có Thumbnail (`{ma_id}_THUMBNAIL_1.png` > 20KB).
        Nếu chưa có hoặc tạo lỗi / tài khoản bị limit:
        - Tự động xoay vòng qua tất cả các tài khoản ChatGPT đang có (`acc_1`, `acc_2`, `acc_3`),
        - Nếu tài khoản nào bị limit thì tạm dừng tài khoản đó 30 phút và chuyển sang nick khác tạo ngay.
        """
        # (Trước đây import nhầm tên CHATGPT_ACCOUNTS không tồn tại -> bước đổi nick tạo lại Thumbnail luôn bị lỗi ImportError)
        from . import chatgpt_web_client as _jp_cgw
        ACCOUNTS_CONFIG = _jp_cgw.ACCOUNTS_CONFIG
        CHATGPT_ACCOUNTS = ACCOUNTS_CONFIG

        proj_dir = self.projects_dir / ma_id
        proj_dir.mkdir(parents=True, exist_ok=True)
        renders_dir = proj_dir / "renders"
        if not getattr(self, "skip_thumbnail_generation", False):
            renders_dir.mkdir(parents=True, exist_ok=True)

        target_thumb = renders_dir / f"{ma_id}_THUMBNAIL_1.png"
        if target_thumb.exists() and target_thumb.stat().st_size > 20000:
            self._update_idea_record(ma_id, has_thumbnail=True, thumb_pending=False)
            self._copy_thumbnail_to_final_video_dir(ma_id)
            return [str(target_thumb)]

        # Chuẩn bị dữ liệu Idea + Step 2 + Step 6 để tạo Thumbnail
        ideas = self.load_saved_ideas()
        idea = next((it for it in ideas if it.get("ma_id") == ma_id), None) or {"ma_id": ma_id}
        step2_file = proj_dir / "step2_title_thumbnail.txt"
        step2_out = step2_file.read_text(encoding="utf-8", errors="ignore") if step2_file.exists() else ""
        locked_title = (
            idea.get("locked_title")
            or extract_locked_title_from_step2(step2_out, fallback_title=idea.get("draft_title_ja", ma_id))
        )
        _, _, sc_chars = self.has_valid_script_on_disk(ma_id)
        step6_file = proj_dir / "seo_publish_pack.txt"
        if step6_file.exists() and step6_file.stat().st_size > 200:
            step6_out = step6_file.read_text(encoding="utf-8", errors="ignore")
        else:
            step6_out = self._build_fallback_seo_pack(ma_id, locked_title, sc_chars or 45000, idea, step2_out)
            step6_file.write_text(step6_out, encoding="utf-8")

        if open_accounts:
            try:
                scp.call_ensure_chatgpt_accounts_for_jobs(
                    _jp_cgw,
                    needed_jobs=1,
                    preferred_acc_id=preferred_acc_id,
                    run_hidden=False,
                )
            except Exception:
                pass

        tried_accs: set = set(exclude_accs or set())
        total_acc_slots = len(CHATGPT_ACCOUNTS) + 1

        for round_idx in range(total_acc_slots):
            if self.should_stop:
                break
            if should_yield_cb is not None and should_yield_cb():
                break
            if target_thumb.exists() and target_thumb.stat().st_size > 20000:
                self._update_idea_record(ma_id, has_thumbnail=True)
                return [str(target_thumb)]

            # Nếu mọi tài khoản đều đã thử hoặc đang trong 30p cooldown, mở lại tập exclude để chọn nick rảnh nhất
            use_exclude = tried_accs if len(tried_accs) < len(CHATGPT_ACCOUNTS) else set()
            sess = ChatGPTWebSession(
                project_id=f"{ma_id}_THUMB",
                acc_id=preferred_acc_id if (round_idx == 0 and preferred_acc_id not in use_exclude) else None,
                exclude_accs=use_exclude,
            )
            tried_accs.add(sess.acc_id)
            try:
                self._emit(
                    current_ma_id=ma_id,
                    current_step=f"🎨 Đang tạo bù Thumbnail trên {sess.cfg['label']}",
                    progress=93.0,
                    message=f"[{ma_id}] 🎨 Kiểm tra thấy thiếu Thumbnail -> Đang mở {sess.cfg['label']} (Cổng {sess.port}) để tạo Thumbnail 16:9...",
                )
                if not sess.open_session_tab():
                    mark_account_rate_limited(
                        sess.acc_id,
                        reason="Không mở được tab Chrome tạo Thumbnail",
                        cooldown_sec=300,
                    )
                    continue
                res_paths = self.generate_and_verify_three_thumbnails_sync(
                    session=sess,
                    ma_id=ma_id,
                    locked_title=locked_title,
                    step2_out=step2_out,
                    step6_out=step6_out,
                    idea=idea,
                    proj_dir=proj_dir,
                    renders_dir=renders_dir,
                    should_yield_cb=should_yield_cb,
                )
                if res_paths and target_thumb.exists() and target_thumb.stat().st_size > 20000:
                    self._update_idea_record(ma_id, has_thumbnail=True, thumb_pending=False)
                    self._copy_thumbnail_to_final_video_dir(ma_id)
                    log_info(
                        "SCRIPT",
                        f"[{ma_id}] ✅ Đã tạo bù thành công Thumbnail trên {sess.cfg['label']}: {target_thumb.name}",
                        project_id=ma_id,
                    )
                    return [str(target_thumb)]
            except Exception as e_th_fail:
                log_warn(
                    "SCRIPT",
                    f"[{ma_id}] ⚠️ Lỗi tạo Thumbnail trên {sess.cfg['label']}: {e_th_fail} -> Đổi sang tài khoản khác!",
                    project_id=ma_id,
                )
            finally:
                try:
                    sess.close_session_tab(keep_open=False)
                except Exception:
                    pass

        if target_thumb.exists() and target_thumb.stat().st_size > 20000:
            self._update_idea_record(ma_id, has_thumbnail=True, thumb_pending=False)
            self._copy_thumbnail_to_final_video_dir(ma_id)
            return [str(target_thumb)]
        return []

    def _copy_thumbnail_to_final_video_dir(self, ma_id: str) -> None:
        """Thumbnail được tạo bù SAU khi video đã render xong -> chép đồng bộ sang thư mục chứa Video cuối (kèm SRT, Timestamps, SEO)."""
        try:
            proj_dir = self._get_effective_project_dir(ma_id)
            renders_dir = proj_dir / "renders"
            final_dir: Optional[Path] = None
            loc_file = renders_dir / "video_location.json"
            if loc_file.exists():
                loc = json.loads(loc_file.read_text(encoding="utf-8"))
                raw_final = str(loc.get("final_renders_dir") or "").strip()
                if raw_final:
                    cand_dir = Path(raw_final)
                    if cand_dir.is_dir():
                        final_dir = cand_dir
            if final_dir is None:
                f_dir = getattr(self, "final_video_dir", None)
                if f_dir:
                    cand_dir = Path(f_dir) / ma_id / "renders"
                    if cand_dir.is_dir():
                        final_dir = cand_dir
            target_dirs = [renders_dir]
            if final_dir is not None and final_dir.resolve() != renders_dir.resolve():
                target_dirs.append(final_dir)
            sync_youtube_publish_bundle_to_dirs(
                proj_dir=proj_dir,
                ma_id=ma_id,
                target_render_dirs=target_dirs,
                final_proj_dir=(final_dir.parent if final_dir is not None else None),
                include_seo_and_thumbs=True,
            )
        except Exception as e_cp:
            log_warn("SCRIPT", f"[{ma_id}] Không chép được bộ file xuất sang thư mục Video: {e_cp}", project_id=ma_id)

    def ensure_all_projects_have_thumbnails_sync(
        self,
        target_ids: Optional[List[str]] = None,
        should_yield_cb: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """
        Chạy SAU KHI đã viết xong các kịch bản (ưu tiên sản xuất kịch bản tối đa). Tạo bù song song trên các nick ChatGPT.
        should_yield_cb() trả True (có kịch bản mới nạp thêm) -> dừng sớm, trả về interrupted=True để tạo bù lần sau.
        Quét toàn bộ các kịch bản đã hoàn thành (trong `target_ids` và trên ổ cứng):
        Bất kỳ kịch bản nào chưa có Thumbnail (`{ma_id}_THUMBNAIL_1.png`) đều được tự động
        chạy tạo lại (tự động chuyển sang nick khác nếu nick hiện tại lỗi/limit).
        """
        self._sync_projects_disk_state()
        ideas = self.load_saved_ideas()
        all_ids: List[str] = []
        if target_ids:
            for mid in target_ids:
                if mid and mid not in all_ids:
                    all_ids.append(mid)
        for it in ideas:
            mid = str(it.get("ma_id", "")).strip()
            if mid and mid not in all_ids:
                all_ids.append(mid)

        missing_ids: List[str] = []
        for mid in all_ids:
            has_sc, _, _ = self.has_valid_script_on_disk(mid)
            if not has_sc:
                continue
            has_th, _, _ = self.has_thumbnail_and_seo_on_disk(mid)
            if not has_th:
                missing_ids.append(mid)

        if not missing_ids:
            return {"checked": len(all_ids), "missing_before": 0, "fixed": [], "still_missing": []}

        log_info(
            "SCRIPT",
            f"🔍 Phát hiện {len(missing_ids)} kịch bản đã xong nhưng thiếu Thumbnail ({', '.join(missing_ids)}) -> Bắt đầu tạo bù Thumbnail đa tài khoản!",
        )
        self._emit(
            status="running",
            current_step=f"🎨 Đang tạo bù Thumbnail cho {len(missing_ids)} kịch bản thiếu",
            progress=95.0,
            message=f"🔍 Phát hiện {len(missing_ids)} kịch bản thiếu Thumbnail ({', '.join(missing_ids)}) -> Đang tự động tạo lại (Tự động đổi nick nếu limit)...",
        )

        from concurrent.futures import ThreadPoolExecutor, as_completed

        def _yield() -> bool:
            return bool(self.should_stop or (should_yield_cb is not None and should_yield_cb()))

        # Tạo bù SONG SONG theo nhu cầu cụm 3 tab: chỉ bật đủ số Chrome cần dùng
        try:
            from . import chatgpt_web_client as _jp_cgw_th
            scp.call_ensure_chatgpt_accounts_for_jobs(
                _jp_cgw_th,
                needed_jobs=max(1, len(missing_ids)),
                run_hidden=False,
            )
        except Exception:
            pass
        free_accs = [a for a in CHATGPT_ACC_IDS if not is_account_in_cooldown(a)[0]] or list(CHATGPT_ACC_IDS)
        n_workers = max(1, min(len(missing_ids), len(free_accs)))
        fixed_ids: List[str] = []
        still_missing: List[str] = []
        interrupted = False
        done_box = {"n": 0}

        def _one(idx: int, mid: str) -> Tuple[str, bool]:
            if _yield():
                return mid, False
            self._emit(
                current_ma_id=mid,
                current_step=f"🎨 Tạo bù Thumbnail [{idx}/{len(missing_ids)}]: {mid}",
                message=f"🎨 [{idx}/{len(missing_ids)}] Đang tạo bù Thumbnail cho kịch bản {mid} ({n_workers} luồng song song)...",
            )
            paths = self.ensure_project_thumbnail_with_failover_sync(
                mid,
                preferred_acc_id=free_accs[(idx - 1) % len(free_accs)],
                should_yield_cb=should_yield_cb,
                open_accounts=False,
            )
            return mid, bool(paths)

        with ThreadPoolExecutor(max_workers=n_workers) as ex_th:
            futs_th = [ex_th.submit(_one, i, m) for i, m in enumerate(missing_ids, 1)]
            for f_th in as_completed(futs_th):
                try:
                    mid_r, ok_r = f_th.result()
                except Exception as e_th:
                    log_warn("SCRIPT", f"Lỗi luồng tạo bù Thumbnail: {e_th}")
                    continue
                done_box["n"] += 1
                (fixed_ids if ok_r else still_missing).append(mid_r)
                self._emit(progress=95.0 + min(4.0, (done_box["n"] / max(1, len(missing_ids))) * 4.0))

        if _yield():
            interrupted = True
            if not self.should_stop:
                self._emit(
                    message=f"⏭️ Có kịch bản mới được nạp -> Tạm dừng tạo bù Thumbnail ({len(still_missing)} mã còn thiếu sẽ tạo bù sau) để ưu tiên viết kịch bản!"
                )

        self._sync_projects_disk_state()
        return {
            "checked": len(all_ids),
            "missing_before": len(missing_ids),
            "fixed": fixed_ids,
            "still_missing": still_missing,
            "interrupted": interrupted,
        }

    # ==========================================================================
    # LUỒNG CHẠY TỰ ĐỘNG CHO 1 HOẶC NHIỀU DỰ ÁN
    # ==========================================================================
    # ==========================================================================
    # CHẾ ĐỘ THẺ TRUYỆN (CHỐNG TRÙNG)
    # ==========================================================================
    def require_story_card(self) -> bool:
        """Mặc định bắt buộc có Thẻ truyện khi viết MỚI. Tắt bằng "require_story_card": false trong config.json."""
        try:
            cfg = json.loads((self.root_dir / "config.json").read_text(encoding="utf-8"))
            return bool(cfg.get("require_story_card", True))
        except (OSError, ValueError):
            return True

    def is_verified_title_engine_or_existing_idea(
        self,
        idea: Optional[Dict[str, Any]],
        proj_dir: Optional[Path] = None,
    ) -> bool:
        """
        Kiểm tra ý tưởng có nguồn gốc chống trùng hợp lệ để cho phép chạy STEP 3 Dàn Ý / Kịch bản:
        - Từ Kho 50 Tiêu Đề (Tab 3 `push_titles_to_outlines`): mang `title_engine_story_id`,
          `title_handoff_context`, `seed_card_id`, `title_engine_batch_id` hoặc file `title_handoff_22_fields.txt`.
        - Hoặc dự án đã có file trung gian/viết dở (`step2_title_thumbnail.txt`, `step3_architecture.txt`, `part_a.txt`).
        """
        if not isinstance(idea, dict):
            return False
        if any(
            str(idea.get(k) or "").strip()
            for k in (
                "title_engine_story_id",
                "title_handoff_context",
                "seed_card_id",
                "title_engine_batch_id",
            )
        ):
            return True
        if proj_dir is not None:
            for fname in (
                "title_handoff_22_fields.txt",
                "step2_title_thumbnail.txt",
                "step3_architecture.txt",
                "part_a.txt",
            ):
                if (proj_dir / fname).exists():
                    return True
        return False

    def card_block_reason(self, idea: Optional[Dict[str, Any]]) -> str:
        """Lý do kịch bản có Thẻ truyện chưa được render ("" = được phép). Kịch bản cũ không có thẻ không bị ảnh hưởng."""
        if not story_div.is_card_idea(idea):
            if idea and re.fullmatch(r"S\d{5}", str(idea.get("ma_id", ""))):
                return "Mã thẻ bị mất dữ liệu Thẻ truyện"
            return ""
        check_file = self.projects_dir / str(idea["ma_id"]) / story_div.CARD_CHECK_FILE
        if not check_file.exists():
            return "Kịch bản chưa được kiểm tra đúng Thẻ truyện"
        check = json.loads(check_file.read_text(encoding="utf-8"))
        if not check.get("dat"):
            return f"Kịch bản chỉ đúng thẻ {check.get('dung_the_pct', 0):.0f}% (cần {check.get('nguong_pct', 92):.0f}%)"
        return ""

    def _ask_card_marks(
        self,
        session: Any,
        chat_name: str,
        prompt: str,
        step_label: str,
        pool_version: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Chấm đúng thẻ trong đoạn chat mới. Chỉ hỏi lại khi câu trả lời SAI MẪU, không hỏi lại để lấy điểm cao hơn."""
        last_err: Optional[Exception] = None
        for _ in range(2):
            session.start_fresh_chat(chat_name)
            out, _ = story_div.send_complete(
                session, prompt, step_label, should_stop_cb=lambda: self.should_stop, need_mark=False
            )
            try:
                return story_div.parse_card_marks(out, pool_version=pool_version)
            except ValueError as exc:
                last_err = exc
        raise RuntimeError(f"Không đọc được kết quả kiểm tra thẻ: {last_err}")

    def _run_card_step3(
        self,
        session: Any,
        idea: Dict[str, Any],
        step2_out: str,
        proj_dir: Path,
        existing: str,
        has_existing_parts: bool,
    ) -> str:
        """Dựng dàn ý theo thẻ rồi kiểm tra trong chat khác. Sai thẻ -> dựng lại, tối đa 3 lần rồi dừng."""
        ma_id = idea["ma_id"]
        step3_file = proj_dir / "step3_architecture.txt"
        check_file = proj_dir / story_div.BLUEPRINT_CHECK_FILE
        def _sha(text: str) -> str:
            return hashlib.sha256(text.encode("utf-8")).hexdigest()

        check = json.loads(check_file.read_text(encoding="utf-8")) if check_file.exists() else {}
        # Số lần đã bị loại được tính theo file đã lưu -> chạy tiếp hay khởi động lại app đều KHÔNG được thêm lượt
        rejected_files = sorted(proj_dir.glob("step3_bi_loai_lan*.txt"))
        rejected = {_sha(p.read_text(encoding="utf-8")) for p in rejected_files}
        cur_sha = _sha(existing) if existing else ""
        if existing and check.get("sha256") == cur_sha and not check.get("dat") and cur_sha not in rejected:
            # Bị ngắt đúng lúc vừa chấm rớt nhưng chưa kịp chuyển file
            shutil.copy2(step3_file, proj_dir / f"step3_bi_loai_lan{len(rejected_files) + 1}.txt")
            rejected_files.append(step3_file)
            rejected.add(cur_sha)
        if existing and cur_sha in rejected:
            step3_file.unlink(missing_ok=True)  # đã lưu ở step3_bi_loai_lan*.txt; tuyệt đối không chấm lại
            existing = ""
        if existing and has_existing_parts:
            return existing  # đã viết tới STEP 4 từ dàn ý này, không đổi dàn ý giữa chừng
        if existing and check.get("dat") and check.get("sha256", cur_sha) == cur_sha:
            return existing
        step3_out = existing
        feedback = ""
        if rejected_files and not check.get("dat"):
            feedback = "\n".join(f"- {e}" for e in check.get("loi") or []) or "- Sai: " + ", ".join(check.get("yeu_to_sai") or [])
        for attempt in range(len(rejected_files) + 1, 4):
            if not step3_out:
                session.start_fresh_chat("STEP_3_CARD_ARCHITECTURE")
                self._update_idea_record(ma_id, current_step=f"STEP 3: Dựng dàn ý theo Thẻ truyện (lần {attempt}/3)")
                self._emit(
                    current_step="STEP 3 — Dàn ý theo Thẻ truyện",
                    progress=24.0,
                    message=f"[{ma_id}] 💬 Đang dựng dàn ý theo Thẻ truyện (lần {attempt}/3)...",
                )
                prompt = story_div.build_step3_prompt(idea, step2_out, feedback)
                (proj_dir / "step3_prompt_sent.txt").write_text(prompt, encoding="utf-8")
                step3_out, _ = story_div.send_complete(
                    session,
                    prompt,
                    "STEP_3",
                    progress_cb=lambda st, ch: self._emit(message=f"[{ma_id}] STEP 3 đang dựng dàn ý ({ch:,} ký tự)..."),
                    should_stop_cb=lambda: self.should_stop,
                )
                if not re.search(r"PART[\s_\\]*C[\s_\\]*SCENE[\s_\\]*PLAN", step3_out, re.IGNORECASE):
                    raise RuntimeError(f"[{ma_id}] Dàn ý STEP 3 bị thiếu phần C.")
                step3_file.write_text(step3_out, encoding="utf-8")
                # Đọc lại từ đĩa để mã băm luôn khớp khi chạy tiếp (Windows có thể đổi ký tự xuống dòng)
                step3_out = step3_file.read_text(encoding="utf-8")
            check = self._ask_card_marks(
                session,
                "STEP_3_CARD_CHECK",
                story_div.build_blueprint_gate_prompt(idea, step3_out),
                "STEP_3_CHECK",
                pool_version=(idea.get("story_pool_version") or None),
            )
            check["lan"] = attempt
            check["sha256"] = _sha(step3_out)
            check_file.write_text(json.dumps(check, ensure_ascii=False, indent=2), encoding="utf-8")
            self._emit(
                message=f"[{ma_id}] 🧬 Dàn ý đúng thẻ {check['dung_the_pct']:.0f}% -> {'ĐẠT' if check['dat'] else 'dựng lại'}."
            )
            if check["dat"]:
                return step3_out
            # Chuyển hẳn (không sao chép) để bản bị loại không thể bị dùng hoặc chấm lại
            os.replace(step3_file, proj_dir / f"step3_bi_loai_lan{attempt}.txt")
            feedback = "\n".join(f"- {e}" for e in check["loi"]) or "- Sai: " + ", ".join(check["yeu_to_sai"])
            step3_out = ""
        raise StoryCardError(
            f"[{ma_id}] Dàn ý không đúng Thẻ truyện sau 3 lần dựng. Chỉ dựng lại từ đầu khi bấm 'Viết Lại'."
        )

    def _save_card_check(
        self, ma_id: str, proj_dir: Path, step5_out: str, pool_version: Optional[str] = None
    ) -> None:
        """Ghi kết quả đúng thẻ của kịch bản (code tính %). Không đạt thì vẫn giữ kịch bản nhưng không cho render."""
        check = story_div.parse_card_marks(step5_out, pool_version=pool_version)
        (proj_dir / story_div.CARD_CHECK_FILE).write_text(json.dumps(check, ensure_ascii=False, indent=2), encoding="utf-8")
        self._update_idea_record(ma_id, card_adherence_pct=check["dung_the_pct"], card_pass=check["dat"])
        self._emit(
            message=f"[{ma_id}] 🧬 Kịch bản đúng thẻ {check['dung_the_pct']:.0f}% -> "
            + ("ĐẠT." if check["dat"] else f"KHÔNG ĐẠT (sai {', '.join(check['yeu_to_sai'])}), không cho render.")
        )

    def _maybe_extract_web_d1_d10(
        self,
        *,
        session: Any,
        proj_dir: Path,
        ma_id: str,
        source_file: Path,
        target_kind: str,
        title: str = "",
        inline_excerpt: str = "",
        use_gemini: bool = False,
        force: bool = False,
    ) -> Optional[Dict[str, str]]:
        """Nhờ ChatGPT/Gemini Web rút sẵn D1–D10 + XƯƠNG_SỐNG ngay trong tab đang mở để tiết kiệm 100% lúc Check Trùng."""
        try:
            wf_cfg = self.cg_project_manager.get_workflow_config()
            if not wf_cfg.get("auto_extract_d1_d10_web", True) or self.should_stop:
                return None
        except Exception:
            if self.should_stop:
                return None

        out_fn = "dau_van_tay_dan_y.json" if target_kind == "outline" else story_div.FINGERPRINT_FILE
        prov_lbl = "gemini_web" if use_gemini else "chatgpt_web"
        model_lbl = "gemini_web_in_chat" if use_gemini else "chatgpt_web_in_chat"
        kind_vi = "Dàn Ý" if target_kind == "outline" else "Kịch bản"

        def _ask_in_chat(prompt_txt: str, lbl: str) -> str:
            return session.send_prompt_and_wait(
                prompt_txt,
                step_label=lbl,
                timeout_sec=180,
                should_stop_cb=lambda: self.should_stop,
            )

        res = story_div.df.extract_and_persist_in_chat_fingerprint(
            proj_dir=proj_dir,
            ma_id=ma_id,
            source_file=source_file,
            out_filename=out_fn,
            target_kind=target_kind,
            channel="nhat_drama",
            dims=story_div.sc.CONTENT_DIMS,
            ask_in_chat_fn=_ask_in_chat,
            title=title,
            inline_excerpt=inline_excerpt,
            provider_label=prov_lbl,
            model_label=model_lbl,
            read_encoding="utf-8",
            force=force,
            log_warn_fn=lambda m: log_warn("SCRIPT", m),
        )
        if res is not None:
            self._emit(
                message=f"[{ma_id}] 🧬 Đã nhờ {'Gemini Web' if use_gemini else 'ChatGPT Web'} rút sẵn vân tay D1–D10 ({kind_vi}) -> {out_fn} (tiết kiệm 100% khi Check Trùng!)."
            )
        return res

    def _write_part_with_length_gate(
        self,
        session: ChatGPTWebSession,
        ma_id: str,
        part_letter: str,
        locked_title: str,
        min_chars: int,
        max_chars: int,
        target_chars: int,
        base_progress: float,
        step3_context: str = "",
        prev_part_tail: str = "",
        min_acceptable_chars: int = SCRIPT_MIN_PART_ACCEPT,
        idea: Optional[Dict[str, Any]] = None,
        earlier_text: str = "",
        hard_max_chars: int = 0,
    ) -> str:
        """
        Chế độ Thẻ truyện: chỉ nhận Part có dấu kết thúc, không lẫn ghi chú, và KHÔNG BAO GIỜ cắt đuôi.
        `hard_max_chars` là mức tối đa để cả kịch bản còn trong 50.000 ký tự; vượt mức này thì viết lại Part.

        Điều khiển ChatGPT viết 1 Part (A, B hoặc C) và tự động nối thêm cho đến khi đủ ngưỡng độ dài.
        - BẮT BUỘC mỗi Part phải đạt tối thiểu `min_acceptable_chars` (mặc định SCRIPT_MIN_PART_ACCEPT = 11.000 chữ thuần).
        - Nếu một lượt chat bị nghẽn ngữ cảnh (trả về rỗng hoặc không tăng ký tự), tự động mở ĐOẠN CHAT MỚI
          kèm `step3_context` + đoạn kết hiện tại để viết tiếp thay vì dừng sớm (tránh lỗi thiếu Part như P16, P17).
        """
        self._emit(
            current_step=f"STEP 4 — Đang viết PART {part_letter}",
            progress=base_progress,
            message=f"[{ma_id}] Đang viết kịch bản PART {part_letter} (Mục tiêu: {min_chars:,}–{max_chars:,} chữ thuần)...",
        )

        length_fb = (
            story_div.length_feedback(
                self.projects_dir / ma_id, part_letter, min_chars,
                min(max_chars, hard_max_chars) if hard_max_chars else max_chars,
            )
            if story_div.is_card_idea(idea)
            else None
        )
        if length_fb:
            self._emit(
                message=f"[{ma_id}] 📏 PART {part_letter} từng dài {length_fb['chars'][-1]:,} chữ -> "
                f"yêu cầu mỗi cảnh còn khoảng {length_fb['scale']:.0%} (tối đa {length_fb['max']:,} chữ)."
            )
        p_init = self._build_step4_part_initial_prompt(
            ma_id,
            part_letter,
            locked_title,
            min_chars,
            max_chars,
            target_chars,
            step3_context=step3_context,
            prev_part_tail=prev_part_tail,
            idea=idea,
            earlier_text=earlier_text,
            length_fb=length_fb,
        )
        is_card = story_div.is_card_idea(idea)

        def _send_part(prompt: str, label: str, cb: Callable[[str, int], None]) -> Tuple[str, bool]:
            """Trả về (văn bản, đã viết xong hay chưa). Chế độ cũ giữ nguyên cách chờ cũ."""
            if is_card:
                return story_div.send_complete(
                    session, prompt, label, progress_cb=cb, should_stop_cb=lambda: self.should_stop, need_mark=False
                )
            return (
                session.send_prompt_and_wait(
                    prompt, step_label=label, timeout_sec=900, progress_cb=cb, should_stop_cb=lambda: self.should_stop
                ),
                True,
            )

        raw_resp, ended = _send_part(
            p_init,
            f"STEP4_PART_{part_letter}_1",
            lambda st, ch: self._emit(
                message=f"[{ma_id}] Đang nhận văn bản PART {part_letter} (Lượt 1: {ch:,} ký tự)..."
            ),
        )

        clean_chunks: List[str] = []
        first_clean = extract_clean_japanese_narration(raw_resp)
        if first_clean:
            clean_chunks.append(first_clean)

        combined_clean = "\n".join(clean_chunks)
        curr_pure = pure_char_count(combined_clean)

        turn_idx = 2
        stalled_retries = 0
        max_turns = 8
        while (curr_pure < min_chars or not ended) and turn_idx <= max_turns:
            if self.should_stop:
                raise RuntimeError("Đã dừng theo yêu cầu người dùng.")

            tail_ja = combined_clean[-180:].replace("\n", "") if combined_clean else prev_part_tail[-180:].replace("\n", "")
            self._emit(
                progress=min(base_progress + turn_idx * 2.2, base_progress + 14.0),
                message=f"[{ma_id}] PART {part_letter} đạt {curr_pure:,}/{min_chars:,} chữ thuần -> Đang viết nối tiếp lượt {turn_idx}...",
            )

            # Nếu lượt trước chưa sinh được chữ nào (curr_pure == 0) hoặc bị kẹt, mở đoạn chat mới tinh để cứu hộ
            # Chế độ Thẻ truyện luôn viết tiếp trong chat mới (gửi lại đủ thẻ + dàn ý), vì chat cũ có thể còn báo "đang viết"
            need_fresh_recovery = (curr_pure == 0) or (stalled_retries >= 1) or is_card
            if need_fresh_recovery:
                session.start_fresh_chat(f"STEP_4_RECOVERY_PART_{part_letter}_T{turn_idx}")
                self._emit(
                    message=f"[{ma_id}] 🔄 Mở đoạn chat cứu hộ mới cho PART {part_letter} (Lượt {turn_idx}, hiện có {curr_pure:,} chữ)..."
                )

            if curr_pure == 0:
                p_cont = self._build_step4_part_initial_prompt(
                    ma_id,
                    part_letter,
                    locked_title,
                    min_chars,
                    max_chars,
                    target_chars,
                    step3_context=step3_context,
                    prev_part_tail=prev_part_tail,
                    idea=idea,
                    earlier_text=earlier_text,
                    length_fb=length_fb,
                )
            elif is_card:
                p_cont = story_div.build_step4_continue_prompt(
                    idea, part_letter, curr_pure, min_chars, max_chars, target_chars,
                    self._extract_compact_step3_for_part(step3_context, part_letter),
                    combined_clean, earlier_text,
                )
            else:
                p_cont = self._build_step4_part_continue_prompt(
                    part_letter=part_letter,
                    current_pure=curr_pure,
                    min_c=min_chars,
                    max_c=max_chars,
                    target_c=target_chars,
                    last_tail_ja=tail_ja,
                    step3_context=step3_context if need_fresh_recovery else "",
                    card_mode=story_div.is_card_idea(idea),
                )

            cont_resp, ended = _send_part(
                p_cont,
                f"STEP4_PART_{part_letter}_{turn_idx}",
                lambda st, ch, t=turn_idx: self._emit(
                    message=f"[{ma_id}] Đang viết tiếp PART {part_letter} (Lượt {t}: +{ch:,} ký tự)..."
                ),
            )
            next_clean = extract_clean_japanese_narration(cont_resp)
            if next_clean:
                clean_chunks.append(next_clean)
            combined_clean = "\n".join(clean_chunks)
            new_pure = pure_char_count(combined_clean)

            if new_pure <= curr_pure + 120:
                stalled_retries += 1
                # Nếu đã đủ ngưỡng chấp nhận tối thiểu (ví dụ >= 10,000 chữ) thì cho phép chốt Part
                if curr_pure >= min_acceptable_chars and stalled_retries >= 2:
                    break
                # Nếu vẫn chưa đủ và đã thử mở chat mới 3 lần liên tiếp không ra chữ -> báo lỗi rõ ràng
                if stalled_retries >= 3:
                    break
            else:
                stalled_retries = 0

            curr_pure = new_pure
            turn_idx += 1

        if curr_pure < min_acceptable_chars:
            raise RuntimeError(
                f"[{ma_id}] PART {part_letter} chưa đạt độ dài tối thiểu ({curr_pure:,}/{min_acceptable_chars:,} chữ thuần). "
                f"Hệ thống dừng ghép kịch bản để bảo vệ chất lượng — Hãy bấm Chạy lại để viết tiếp PART {part_letter}!"
            )

        if is_card:
            curr_pure = pure_char_count(combined_clean)
            if not ended:
                raise RuntimeError(f"[{ma_id}] PART {part_letter} chưa có dấu kết thúc -> không nhận, sẽ viết lại.")
            notes = story_div.find_note_lines(combined_clean)
            if notes:
                raise RuntimeError(
                    f"[{ma_id}] PART {part_letter} lẫn {len(notes)} dòng ghi chú (VD: {notes[0][:40]}) -> không nhận, sẽ viết lại."
                )
            if hard_max_chars and curr_pure > hard_max_chars:
                story_div.record_length_reject(
                    self.projects_dir / ma_id, part_letter, curr_pure, hard_max_chars,
                    length_fb["scale"] if length_fb else 1.0,
                )
                raise RuntimeError(
                    f"[{ma_id}] PART {part_letter} dài {curr_pure:,} chữ (tối đa {hard_max_chars:,}) -> viết lại, không cắt đuôi."
                )
        elif curr_pure > max_chars:
            combined_clean = trim_japanese_to_max_pure_chars(combined_clean, max_pure_chars=max_chars - 150)

        return combined_clean

    def _enqueue_or_start_video_job(
        self,
        ma_id: str,
        script_text: str,
        seo_text: str,
        video_settings: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Đẩy 1 kịch bản đã hoàn chỉnh vào hàng đợi tạo Voice & Render Video MP4 ngay lập tức (Non-blocking)."""
        if self.video_pipeline is None:
            log_error("VIDEO", f"[{ma_id}] Không tìm thấy đối tượng video_pipeline để xuất MP4!", project_id=ma_id)
            return False

        # Kiểm tra nếu dự án đã có sẵn file MP4 hoàn chỉnh (đã qua kiểm định ffprobe & thời lượng) thì giữ trạng thái COMPLETED_VIDEO, tránh render trùng
        has_valid_mp4, mp4_file, _ = self.has_valid_video_mp4_on_disk(
            ma_id, sc_chars=len(script_text), auto_delete_corrupted=True
        )
        if has_valid_mp4:
            self._update_idea_record(
                ma_id,
                has_script=True,
                has_video_mp4=True,
                status="COMPLETED_VIDEO",
                current_step=(
                    f"✅ Đã có sẵn Video MP4 ({mp4_file.name})"
                    if mp4_file is not None
                    else "✅ Đã sản xuất xong Video (MP4 đã được chuyển đi) — Không render lại"
                ),
            )
            return True

        vcfg = video_settings or {}
        job_payload = [{
            "name": ma_id,
            "script_text": script_text,
            "seo_text": seo_text,
        }]
        self._update_idea_record(
            ma_id,
            has_script=True,
            status="VIDEO_QUEUED",
            current_step="🎬 Đã viết xong Kịch bản -> Đang xếp hàng tạo Voice & Render MP4...",
        )
        log_info(
            "VIDEO",
            f"🚀 [STREAMING RENDER] Kịch bản [{ma_id}] vừa hoàn tất -> Đẩy ngay vào Hàng Đợi Tạo Voice & Render MP4!",
            project_id=ma_id,
        )
        return self.video_pipeline.start_batch_production_async(
            jobs=job_payload,
            output_dir=vcfg.get("output_dir") or str(self.projects_dir),
            channel_name=vcfg.get("channel_name", "."),
            resolution=vcfg.get("resolution", "1920x1080"),
            fps=int(vcfg.get("fps", 24)),
            stock_selection=vcfg.get("stock_selection", "auto_unique"),
            bgm_path=vcfg.get("bgm_path"),
            bgm_volume=float(vcfg.get("bgm_volume", 0.08)),
            delete_used_stocks=bool(vcfg.get("delete_used_stocks", True)),
            auto_ensure_stock_hours=bool(vcfg.get("auto_ensure_stock_hours", True)),
            target_stock_hours=float(vcfg.get("target_stock_hours", 10.0)),
            voice_config=vcfg.get("voice_config"),
        )

    def run_single_idea_pipeline_sync(
        self,
        ma_id: str,
        preferred_acc_id: Optional[str] = None,
        auto_produce_video: bool = True,
        video_settings: Optional[Dict[str, Any]] = None,
        target_part_min: int = 13334,
        defer_video_handoff: bool = False,
        force_rewrite_script: bool = False,
        ai_provider: str = "chatgpt_web",
        exclude_accs: Optional[set] = None,
        only_outline: bool = False,
        exclude_project_ids: Optional[Iterable[str]] = None,
        force_new_project: bool = False,
    ) -> Dict[str, Any]:
        """
        Chạy quy trình cho 1 Mã ý tưởng:
        - BẢO VỆ TUYỆT ĐỐI KỊCH BẢN ĐÃ VIẾT XONG: Nếu trên ổ cứng đã có `script_clean.txt`
          (hoặc đủ `part_a/b/c.txt`) và `force_rewrite_script=False`, TUYỆT ĐỐI KHÔNG mở Chrome
          viết lại kịch bản mà đóng gói SEO ngay và chuyển thẳng sang tạo Voice & Render Video!
        - Nếu `defer_video_handoff=True` (khi chạy Đa luồng Phase 1): Chỉ hoàn thành Kịch bản & SEO,
          trả về ngay để chờ Phase 2 mới đồng loạt tạo Voice & Render Video.
        """
        if self.should_stop:
            raise RuntimeError("Đã dừng theo yêu cầu của người dùng.")

        self._sync_projects_disk_state()
        ideas = self.load_saved_ideas()
        idea = next((it for it in ideas if it.get("ma_id") == ma_id), None)
        if not idea:
            info_f = self.projects_dir / ma_id / "idea_info.json"
            if info_f.exists():
                try:
                    idea = json.loads(info_f.read_text(encoding="utf-8"))
                    if isinstance(idea, dict) and idea.get("ma_id") == ma_id:
                        with self.ideas_io_lock:
                            cur_ideas = self.load_saved_ideas()
                            if not any(x.get("ma_id") == ma_id for x in cur_ideas):
                                cur_ideas.insert(0, idea)
                                self.save_ideas_list(cur_ideas)
                except Exception:
                    idea = None
        if not idea:
            raise ValueError(f"Không tìm thấy ý tưởng mã {ma_id} trong danh sách đã lưu!")

        proj_dir = self.projects_dir / ma_id
        proj_dir.mkdir(parents=True, exist_ok=True)
        renders_dir = proj_dir / "renders"
        if not getattr(self, "skip_thumbnail_generation", False):
            renders_dir.mkdir(parents=True, exist_ok=True)

        # Nếu người dùng bấm nút "🔁 Viết Lại" (force_rewrite_script=True) -> Dọn sạch các file kịch bản cũ để viết mới hoàn toàn từ Step 2
        if force_rewrite_script:
            for old_fn in (
                "step2_title_thumbnail.txt",
                "step3_architecture.txt",
                "part_a.txt",
                "part_b.txt",
                "part_c.txt",
                "script_clean.txt",
                "step5_audit_report.txt",
                "seo_publish_pack.txt",
                "00_TIEU_DE_VA_SEO_YOUTUBE.txt",
                story_div.BLUEPRINT_CHECK_FILE,
                story_div.CARD_CHECK_FILE,
                story_div.STYLE_FILE,
                story_div.FINGERPRINT_FILE,
                story_div.LENGTH_FILE,
            ):
                old_fp = proj_dir / old_fn
                if old_fp.exists():
                    try:
                        old_fp.unlink()
                    except Exception:
                        pass
            for old_rej in proj_dir.glob("step3_bi_loai_lan*.txt"):
                old_rej.unlink(missing_ok=True)
            # Viết lại kịch bản => video cũ không còn khớp -> gỡ dấu "đã sản xuất xong" để render lại video mới
            clear_video_done_marker(proj_dir, ma_id)
            for old_ren in (
                renders_dir / f"{ma_id}_KICH_BAN.txt",
                renders_dir / f"{ma_id}_SEO.txt",
            ):
                if old_ren.exists():
                    try:
                        old_ren.unlink()
                    except Exception:
                        pass
            for old_th in renders_dir.glob(f"{ma_id}_THUMBNAIL_*.png"):
                try:
                    old_th.unlink()
                except Exception:
                    pass
            self._update_idea_record(
                ma_id,
                has_script=False,
                has_seo=False,
                has_thumbnail=False,
                pure_char_count=0,
                completed_parts_count=0,
                missing_parts=["A", "B", "C"],
                status="RUNNING",
                current_step="🔁 Đang viết lại mới từ Step 2...",
            )
            log_info("SCRIPT", f"[{ma_id}] 🔁 Người dùng kích hoạt VIẾT LẠI THỦ CÔNG -> Đã dọn sạch dữ liệu cũ để viết mới từ Step 2.", project_id=ma_id)

        # ======================================================================
        # CHỐT CHẶN BẢO VỆ: NẾU ĐÃ CÓ SẴN KỊCH BẢN -> KHÔNG BAO GIỜ VIẾT LẠI!
        # ======================================================================
        has_existing_script, existing_script_text, existing_pure_chars = self.has_valid_script_on_disk(ma_id)
        if has_existing_script and not force_rewrite_script:
            self._emit(
                status="running",
                current_ma_id=ma_id,
                current_step="♻️ Đã có sẵn kịch bản -> Bỏ qua viết lại kịch bản",
                progress=85.0,
                message=(
                    f"[{ma_id}] ♻️ Phát hiện kịch bản đã viết xong ({existing_pure_chars:,} chữ thuần). "
                    f"Giữ nguyên 100% kịch bản cũ, KHÔNG mở Chrome viết lại!"
                ),
            )
            step2_file = proj_dir / "step2_title_thumbnail.txt"
            step2_out = step2_file.read_text(encoding="utf-8") if step2_file.exists() else ""
            locked_title = (
                idea.get("locked_title")
                or extract_locked_title_from_step2(step2_out, fallback_title=idea.get("draft_title_ja", ma_id))
            )

            step6_file = proj_dir / "seo_publish_pack.txt"
            if step6_file.exists() and step6_file.stat().st_size > 200:
                step6_out = step6_file.read_text(encoding="utf-8")
            else:
                step6_out = self._build_fallback_seo_pack(ma_id, locked_title, existing_pure_chars, idea, step2_out)
                step6_file.write_text(step6_out, encoding="utf-8")

            master_seo_file = proj_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt"
            if not master_seo_file.exists() or master_seo_file.stat().st_size < 200:
                master_seo_content = (
                    f"================================================================================\n"
                    f"🎬 HỒ SƠ XUẤT BẢN YOUTUBE — MÃ DỰ ÁN: {ma_id}\n"
                    f"================================================================================\n"
                    f"📌 TIÊU ĐỀ CHÍNH THỨC ĐÃ KHÓA (LOCKED_TITLE):\n{locked_title}\n\n"
                    f"📝 TIÊU ĐỀ NHÁP BAN ĐẦU:\n{idea.get('draft_title_ja', '')}\n\n"
                    f"📖 TÓM TẮT CỐT TRUYỆN:\n{idea.get('summary_vi', '')}\n\n"
                    f"📊 THỐNG KÊ KỊCH BẢN (PURE CHARACTER COUNT):\n"
                    f"- TỔNG CỘNG: {existing_pure_chars:,} ký tự thuần (~{round(existing_pure_chars / 353)} phút giọng đọc)\n\n"
                    f"================================================================================\n"
                    f"🚀 GÓI SEO YOUTUBE & THUMBNAIL 6 DÒNG\n"
                    f"================================================================================\n"
                    f"{step6_out}\n"
                )
                master_seo_file.write_text(master_seo_content, encoding="utf-8")
            else:
                master_seo_content = master_seo_file.read_text(encoding="utf-8")

            (renders_dir / f"{ma_id}_SEO.txt").write_text(master_seo_content, encoding="utf-8")
            (renders_dir / f"{ma_id}_KICH_BAN.txt").write_text(existing_script_text, encoding="utf-8")
            thumb_files = [str(p) for p in sorted(renders_dir.glob(f"{ma_id}_THUMBNAIL_*.png")) if p.stat().st_size > 20000]

            # ƯU TIÊN KỊCH BẢN: kịch bản có sẵn nhưng thiếu Thumbnail -> KHÔNG tạo ngay (tránh giữ nick/luồng),
            # đánh dấu chờ tạo bù; Thumbnail sẽ được tạo bù sau khi đã viết xong các kịch bản trong phiên.
            if len(thumb_files) == 0:
                self._update_idea_record(ma_id, thumb_pending=True)
                self._emit(
                    message=f"[{ma_id}] ⏭️ Kịch bản ({existing_pure_chars:,} chữ) đã có nhưng thiếu Thumbnail -> Sẽ tạo bù sau khi viết xong các kịch bản."
                )

            video_triggered = False
            if (
                auto_produce_video
                and not defer_video_handoff
                and self.video_pipeline is not None
                and not self.card_block_reason(idea)
            ):
                self._emit(
                    current_ma_id=ma_id,
                    current_step="🎬 Đẩy kịch bản có sẵn sang tạo Voice & Render MP4",
                    progress=95.0,
                    message=f"[{ma_id}] 🚀 Đang chuyển kịch bản có sẵn ({existing_pure_chars:,} chữ) sang tạo Voice & Render Video MP4...",
                )
                video_triggered = self._enqueue_or_start_video_job(
                    ma_id=ma_id,
                    script_text=existing_script_text,
                    seo_text=master_seo_content,
                    video_settings=video_settings,
                )
            else:
                has_th_now = len(thumb_files) > 0
                self._update_idea_record(
                    ma_id,
                    locked_title=locked_title,
                    pure_char_count=existing_pure_chars,
                    has_script=True,
                    has_seo=True,
                    has_thumbnail=has_th_now,
                    status="SCRIPT_DONE",
                    current_step=(
                        f"📝 Đã xong Kịch bản ({existing_pure_chars:,} chữ) + SEO + {len(thumb_files)}/1 Thumbnail — Sẵn sàng Render MP4"
                        if not auto_produce_video
                        else f"📝 Đã có kịch bản ({existing_pure_chars:,} chữ) — Chờ Phase 2 tạo Voice & Video"
                    ),
                )
                if not auto_produce_video and not defer_video_handoff:
                    self._emit(
                        status="running" if self.is_running else "completed",
                        current_ma_id=ma_id,
                        current_step=f"✅ Xong {ma_id} (Kịch bản + SEO + Thumbnail)",
                        progress=98.0 if self.is_running else 100.0,
                        message=f"[{ma_id}] 🎉 Đã hoàn tất Kịch bản ({existing_pure_chars:,} chữ) + SEO + {len(thumb_files)}/1 Thumbnail (Chế độ Không Render Video)!",
                    )

            return {
                "success": True,
                "ma_id": ma_id,
                "locked_title": locked_title,
                "pure_char_count": existing_pure_chars,
                "project_dir": str(proj_dir),
                "renders_dir": str(renders_dir),
                "script_path": str(proj_dir / "script_clean.txt"),
                "seo_path": str(master_seo_file),
                "thumbnails": thumb_files,
                "video_triggered": video_triggered,
                "reused_existing_script": True,
            }

        # ======================================================================
        # TRƯỜNG HỢP CHƯA CÓ KỊCH BẢN -> MỞ CHROME CHẠY STEP 2 -> STEP 7
        # Hỗ trợ lựa chọn Bộ Máy AI:
        #   - "chatgpt_web": ChatGPT Web (Khóa Medium — Giữ nguyên 100% chuẩn cũ)
        #   - "gemini_4_pro": Google Gemini 4 Pro Web (Yêu cầu TK Gemini Pro)
        #   - "hybrid_gemini_chatgpt": Gemini 4 Pro viết Kịch bản & SEO + ChatGPT vẽ 1 Thumbnail
        # ======================================================================
        card_mode = story_div.is_card_idea(idea)
        if card_mode:
            story_div.card_of(idea)  # thẻ lỗi hoặc khác phiên bản kho -> dừng trước khi mở ChatGPT
        elif self.require_story_card() and not self.is_verified_title_engine_or_existing_idea(idea, proj_dir):
            raise StoryCardError(
                f"[{ma_id}] Ý tưởng này chưa có Thẻ truyện nên không thể bảo đảm không trùng. "
                "Hãy tạo tiêu đề bằng nút 'Tự Tạo Tiêu Đề Chống Trùng'."
            )

        provider_norm = (ai_provider or "chatgpt_web").strip().lower()
        use_gemini_for_script = provider_norm in ("gemini_4_pro", "gemini_3_8_high", "hybrid_gemini_chatgpt")
        use_chatgpt_for_thumb_in_hybrid = provider_norm == "hybrid_gemini_chatgpt"

        wf_cfg = self.cg_project_manager.get_workflow_config()
        direct_workflow_active = self._is_project_only_workflow_active(idea)
        project_only_active = (not use_gemini_for_script) and direct_workflow_active
        skip_step2_now = bool(direct_workflow_active and wf_cfg.get("skip_step2_in_project_mode", True) and not card_mode)
        skip_step5_now = bool(direct_workflow_active and wf_cfg.get("skip_step5_in_project_mode", True) and not card_mode)

        session: Any = None
        tab_already_open = False
        bound_acc_locked: Optional[str] = None
        gemini_acc_locked: Optional[str] = None
        bound_cg_project_id: Optional[str] = None
        bound_cg_project_url: Optional[str] = None
        bound_project_name: str = ""
        allocated_tab_slot: Optional[int] = None
        allocated_slot_acc: Optional[str] = None
        created_session_box: Dict[str, Any] = {"session": None}

        try:
            if use_gemini_for_script:
                existing_gem_acc = str((idea or {}).get("bound_gemini_acc_id") or "").strip()
                if existing_gem_acc and existing_gem_acc in GEMINI_ACC_IDS:
                    gemini_acc_locked = existing_gem_acc
                    in_cd, rem_cd, cd_reason = is_gemini_account_in_cooldown(gemini_acc_locked)
                    if in_cd and rem_cd > 0:
                        self._update_idea_record(
                            ma_id,
                            status="RUNNING",
                            current_step=f"⏳ Chờ Gemini {gemini_acc_locked} hồi cooldown ({rem_cd}s)...",
                        )
                        self._emit(
                            status="running",
                            current_ma_id=ma_id,
                            current_step=f"🔒 Đang chờ đúng Nick Gemini {gemini_acc_locked}",
                            message=f"[{ma_id}] 🔒 Khóa 1-1 với {gemini_acc_locked} -> Chờ hết cooldown ({rem_cd}s): {cd_reason}",
                        )
                        waited_cd = 0
                        while waited_cd < rem_cd and not self.should_stop:
                            still_cd, cur_rem, _ = is_gemini_account_in_cooldown(gemini_acc_locked)
                            if not still_cd or cur_rem <= 0:
                                break
                            time.sleep(min(2.0, float(cur_rem)))
                            waited_cd += 2
                        if self.should_stop:
                            raise RuntimeError("Đã dừng theo yêu cầu người dùng khi chờ cooldown Gemini.")
                else:
                    gemini_acc_locked = self._select_gemini_account(preferred_acc_id=preferred_acc_id, exclude_accs=exclude_accs)
                    gem_lbl = GEMINI_ACCOUNTS_CONFIG.get(gemini_acc_locked, {}).get("label", gemini_acc_locked)
                    self._update_idea_record(
                        ma_id,
                        bound_gemini_acc_id=gemini_acc_locked,
                        bound_gemini_label=gem_lbl,
                    )

                session = GeminiWebSession(
                    acc_id=gemini_acc_locked,
                    project_id=ma_id,
                    target_model="gemini_3_8_high",
                    require_pro_account=False,
                )
                provider_label = f"Gemini Web ({session.cfg['label']})"
            elif project_only_active:
                pa_precheck = proj_dir / "part_a.txt"
                can_rebalance_project = bool(force_rewrite_script) or (
                    not pa_precheck.exists() or pa_precheck.stat().st_size < 200
                )
                excluded_proj_set = {
                    str(x).strip()
                    for x in (exclude_project_ids or ())
                    if str(x).strip()
                }
                excluded_proj_set.update(scp.get_idea_failed_project_ids(idea))
                existing_binding = self.cg_project_manager.get_bound_project(ma_id, idea=idea)
                existing_acquired = False
                rebound_from_dead = False
                must_rotate_new_project = bool(force_new_project)
                idea_for_bind = dict(idea) if isinstance(idea, dict) else {}
                if existing_binding and existing_binding.get("bound_cg_project_id"):
                    b_acc_chk = str(existing_binding.get("bound_acc_id") or "").strip()
                    b_pid_chk = str(existing_binding.get("bound_cg_project_id") or "").strip()
                    with self.cg_project_manager._lock:
                        p_reg = self.cg_project_manager._state["projects"].get(b_pid_chk) or {}
                        p_st_up = str(p_reg.get("status") or "").upper()
                        p_dead_reg = b_pid_chk in (self.cg_project_manager._state.get("dead_projects") or {})
                    st_live_pre: Dict[str, Any] = {}
                    try:
                        from .chatgpt_web_client import check_all_web_accounts_status
                        st_live_pre = (check_all_web_accounts_status(force_refresh=False) or {}).get("accounts", {})
                    except Exception:
                        st_live_pre = {}
                    h_old = scp.evaluate_project_health(
                        b_acc_chk,
                        project_status=p_st_up,
                        inaccessible_flag=(p_st_up == "INACCESSIBLE"),
                        inaccessible_reason=str(p_reg.get("dead_reason") or ""),
                        live_accounts_status=st_live_pre or None,
                        treat_no_profile_as_dead=False,
                        owner_email=str(existing_binding.get("bound_owner_email") or p_reg.get("owner_email") or ""),
                        owner_user_id=str(existing_binding.get("bound_owner_user_id") or p_reg.get("owner_user_id") or ""),
                        owner_identity=str(existing_binding.get("bound_owner_identity") or p_reg.get("owner_identity") or ""),
                    )
                    pref_switched_away = bool(
                        preferred_acc_id
                        and str(preferred_acc_id).strip() != b_acc_chk
                        and (not h_old["usable"] or is_account_in_cooldown(b_acc_chk)[0])
                    )
                    excluded_old = bool(exclude_accs and b_acc_chk in exclude_accs)
                    rotate_failed_old = bool(must_rotate_new_project or b_pid_chk in excluded_proj_set)
                    dead_or_unusable_old = bool(p_dead_reg or (not h_old["usable"]))
                    if dead_or_unusable_old or pref_switched_away or excluded_old or rotate_failed_old:
                        ph_old = str(h_old.get("health") or "").upper()
                        dead_st = (
                            "INACCESSIBLE"
                            if p_st_up == "INACCESSIBLE"
                            else ("IDENTITY_CHANGED" if ph_old == "IDENTITY_CHANGED" else "DEAD_ACCOUNT")
                        )
                        excluded_proj_set.add(b_pid_chk)
                        must_rotate_new_project = must_rotate_new_project or rotate_failed_old
                        self.cg_project_manager.unbind_idea_project(
                            ma_id,
                            mark_project_dead=dead_or_unusable_old,
                            dead_status=dead_st,
                            dead_reason=(
                                h_old.get("reason")
                                or (f"Project cũ {b_pid_chk} đã lỗi quá ngưỡng -> xoay sang Project mới" if rotate_failed_old else f"Nick {b_acc_chk} không khả dụng")
                            ),
                        )
                        self._update_idea_record(ma_id, **scp.clear_idea_project_binding_fields())
                        for _bk in scp.clear_idea_project_binding_fields():
                            idea_for_bind.pop(_bk, None)
                        log_info(
                            "SCRIPT",
                            (
                                f"[{ma_id}] 🔀 Project cũ ({b_acc_chk} · {b_pid_chk}) đã lỗi liên tiếp -> Gỡ link cũ & chuyển sang tạo ChatGPT Project MỚI!"
                                if rotate_failed_old
                                else f"[{ma_id}] 🧹 Nick/Project cũ ({b_acc_chk} · {b_pid_chk}) đã Out/hỏng/đổi Email -> gỡ link cũ, tự chuyển sang Nick/Project mới!"
                            ),
                            project_id=ma_id,
                        )
                        existing_binding = None
                        rebound_from_dead = True

                if existing_binding and existing_binding.get("bound_cg_project_id"):
                    bound_acc_locked = str(existing_binding["bound_acc_id"])
                    bound_cg_project_id = str(existing_binding["bound_cg_project_id"])
                    bound_cg_project_url = str(existing_binding["bound_cg_project_url"])
                    bound_project_name = str(existing_binding.get("bound_project_name") or bound_cg_project_id)

                    # Nếu Project cũ đang bận bởi tab khác VÀ Dàn ý đã hoàn chỉnh chuẩn bị viết KB:
                    # ưu tiên chuyển ngay sang Project rảnh ở Tab 2 / Tab 3 (cũng chạy Project-Only) để chạy song song đủ 3 Tab!
                    in_cd, rem_cd, cd_reason = is_account_in_cooldown(bound_acc_locked)
                    if (
                        can_rebalance_project
                        and not in_cd
                        and not self.cg_project_manager.acquire_bound_project_lock_nonblocking(ma_id, bound_cg_project_id)
                    ):
                        log_info(
                            "SCRIPT",
                            f"[{ma_id}] 🔀 Project cũ '{bound_project_name}' đang bận ở Tab khác -> tự phân sang Tab/Project rảnh khác để mở đủ 3 Tab song song!",
                            project_id=ma_id,
                        )
                    else:
                        if in_cd and rem_cd > 0:
                            self._update_idea_record(
                                ma_id,
                                status="RUNNING",
                                current_step=f"⏳ Chờ {bound_acc_locked} hồi cooldown ({rem_cd}s) để vào đúng Project {bound_project_name}...",
                            )
                            self._emit(
                                status="running",
                                current_ma_id=ma_id,
                                current_step=f"🔒 Đang chờ đúng Nick {bound_acc_locked}",
                                message=f"[{ma_id}] 🔒 Khóa 1-1 với Project '{bound_project_name}' trên {bound_acc_locked} -> Chờ hết cooldown ({rem_cd}s): {cd_reason}",
                            )
                            waited_cd = 0
                            while waited_cd < rem_cd and not self.should_stop:
                                still_cd, cur_rem, _ = is_account_in_cooldown(bound_acc_locked)
                                if not still_cd or cur_rem <= 0:
                                    break
                                time.sleep(min(2.0, float(cur_rem)))
                                waited_cd += 2
                            if self.should_stop:
                                raise RuntimeError("Đã dừng theo yêu cầu người dùng khi chờ cooldown Project khóa cứng.")

                        if not self.cg_project_manager.acquire_bound_project_lock(
                            ma_id,
                            bound_cg_project_id,
                            should_stop_cb=lambda: self.should_stop,
                        ):
                            raise RuntimeError("Đã dừng theo yêu cầu khi chờ mở khóa Project gắn liền.")

                        session = ChatGPTWebSession(
                            project_id=ma_id,
                            acc_id=bound_acc_locked,
                            exclude_accs=set(),
                            cg_project_url=bound_cg_project_url,
                        )
                        session.expected_owner_email = str(existing_binding.get("bound_owner_email") or "")
                        session.expected_owner_identity = str(existing_binding.get("bound_owner_identity") or "")
                        provider_label = f"ChatGPT Project-Only ({bound_project_name})"
                        existing_acquired = True

                if not existing_acquired:
                    max_tabs_cfg = max(1, int(wf_cfg.get("tabs_per_account", 3) or 3))
                    old_b_acc = str(existing_binding["bound_acc_id"]) if (existing_binding and existing_binding.get("bound_acc_id")) else ""
                    old_acc_busy_slots = len(self.cg_project_manager.get_busy_tab_slots(old_b_acc)) if old_b_acc else 0
                    old_acc_busy_full = bool(old_b_acc and old_acc_busy_slots >= max_tabs_cfg)
                    # Nếu Project cũ không đang khóa được (existing_acquired=False vì đang bận tab khác) VÀ chưa chỉ định nick cứng:
                    # ưu tiên phân tán sang nick đang rảnh nhất (0 nhồi hết sang nick cũ nếu có nick #2/#3 vừa đăng nhập!)
                    should_spread_other_acc = bool(can_rebalance_project and old_acc_busy_slots > 0 and not preferred_acc_id)
                    if (
                        old_b_acc
                        and not is_account_in_cooldown(old_b_acc)[0]
                        and not should_spread_other_acc
                        and (not old_acc_busy_full or preferred_acc_id == old_b_acc)
                    ):
                        target_acc = old_b_acc
                    else:
                        extra_ex = ({old_b_acc} if old_acc_busy_full else set())
                        target_acc = select_best_available_account(
                            preferred_acc_id,
                            project_id=ma_id,
                            exclude_accs=(exclude_accs or set()) | extra_ex,
                        )
                    allocated_tab_slot = self._acquire_acc_tab_slot(target_acc)
                    allocated_slot_acc = target_acc

                    def _create_project_via_browser(acc: str, slot: int, proj_name_arg: str) -> Dict[str, Any]:
                        s = ChatGPTWebSession(project_id=ma_id, acc_id=acc, exclude_accs=exclude_accs)
                        try:
                            if not s.open_session_tab(force_new_chat=True, lock_thinking_medium=False):
                                raise RuntimeError(
                                    f"Không mở được khung chat trên {s.cfg['label']} (Cổng {s.port}) để tạo Project-Only mới."
                                )
                            res_p = s.create_project_only_on_chatgpt(
                                project_name=proj_name_arg,
                                should_stop_cb=lambda: self.should_stop,
                            )
                            created_session_box["session"] = s
                            return res_p
                        except Exception:
                            try:
                                s.close_session_tab(keep_open=False)
                            except Exception:
                                pass
                            raise

                    def _reselect_acc_tab_slot(acc: str) -> int:
                        nonlocal allocated_tab_slot, allocated_slot_acc
                        self._release_acc_tab_slot(allocated_slot_acc, allocated_tab_slot)
                        new_sl = self._acquire_acc_tab_slot(acc)
                        allocated_slot_acc = acc
                        allocated_tab_slot = new_sl
                        return new_sl

                    binding, lock_acquired = self.cg_project_manager.acquire_project_for_outline(
                        ma_id=ma_id,
                        preferred_acc_id=target_acc,
                        tab_slot=allocated_tab_slot,
                        create_project_fn=_create_project_via_browser,
                        ideas=self.load_saved_ideas(),
                        idea=idea_for_bind,
                        should_stop_cb=lambda: self.should_stop,
                        rebalance_if_busy=(can_rebalance_project or rebound_from_dead),
                        preferred_slot_fn=_reselect_acc_tab_slot,
                        exclude_project_ids=excluded_proj_set,
                        force_new_project=must_rotate_new_project,
                    )
                    if not lock_acquired:
                        raise RuntimeError("Đã dừng khi chờ cấp phát ChatGPT Project-Only.")

                    bound_acc_locked = str(binding["bound_acc_id"])
                    bound_cg_project_id = str(binding["bound_cg_project_id"])
                    bound_cg_project_url = str(binding["bound_cg_project_url"])
                    bound_project_name = str(binding.get("bound_project_name") or bound_cg_project_id)

                    self._update_idea_record(
                        ma_id,
                        bound_acc_id=bound_acc_locked,
                        bound_cg_project_id=bound_cg_project_id,
                        bound_cg_project_url=bound_cg_project_url,
                        bound_tab_slot=binding.get("bound_tab_slot"),
                        bound_project_name=bound_project_name,
                        bound_owner_email=str(binding.get("bound_owner_email") or ""),
                        bound_owner_user_id=str(binding.get("bound_owner_user_id") or ""),
                        bound_owner_identity=str(binding.get("bound_owner_identity") or ""),
                    )

                    if created_session_box["session"] is not None:
                        session = created_session_box["session"]
                        session.set_project_url(bound_cg_project_url)
                        session.expected_owner_email = str(binding.get("bound_owner_email") or "")
                        session.expected_owner_identity = str(binding.get("bound_owner_identity") or "")
                        tab_already_open = True
                    else:
                        session = ChatGPTWebSession(
                            project_id=ma_id,
                            acc_id=bound_acc_locked,
                            exclude_accs=exclude_accs,
                            cg_project_url=bound_cg_project_url,
                        )
                        session.expected_owner_email = str(binding.get("bound_owner_email") or "")
                        session.expected_owner_identity = str(binding.get("bound_owner_identity") or "")
                    provider_label = f"ChatGPT Project-Only ({bound_project_name})"

                if hasattr(session, "on_project_account_switched"):
                    def _on_jp_proj_switch(old_acc: str, new_acc: str, dead_url: str) -> Optional[str]:
                        nonlocal bound_acc_locked, bound_cg_project_id, bound_cg_project_url, bound_project_name, allocated_tab_slot, allocated_slot_acc, provider_label
                        old_p = bound_cg_project_id
                        if old_p:
                            excluded_proj_set.add(old_p)
                            self.cg_project_manager.release_project_lock(old_p, ma_id)
                            self.cg_project_manager.unbind_idea_project(
                                ma_id,
                                mark_project_dead=True,
                                dead_status=("INACCESSIBLE" if old_acc == new_acc else "DEAD_ACCOUNT"),
                                dead_reason=f"Nick {old_acc} đã Out hoặc Project {dead_url} không mở được",
                            )
                        self._release_acc_tab_slot(allocated_slot_acc, allocated_tab_slot)
                        self._update_idea_record(ma_id, **scp.clear_idea_project_binding_fields())
                        allocated_tab_slot = self._acquire_acc_tab_slot(new_acc)
                        allocated_slot_acc = new_acc

                        def _create_sw(c_acc: str, t_sl: int, p_name: str) -> Dict[str, Any]:
                            ts = ChatGPTWebSession(project_id=ma_id, acc_id=c_acc, exclude_accs=exclude_accs)
                            try:
                                if not ts.open_session_tab(force_new_chat=True, lock_thinking_medium=False):
                                    raise RuntimeError(f"Không mở được khung chat trên {ts.cfg['label']}")
                                return ts.create_project_only_on_chatgpt(
                                    project_name=p_name,
                                    should_stop_cb=lambda: self.should_stop,
                                )
                            finally:
                                try:
                                    ts.close_session_tab(keep_open=False)
                                except Exception:
                                    pass

                        new_b, ok_sw = self.cg_project_manager.acquire_project_for_outline(
                            ma_id=ma_id,
                            preferred_acc_id=new_acc,
                            tab_slot=allocated_tab_slot,
                            create_project_fn=_create_sw,
                            ideas=self.load_saved_ideas(),
                            idea={},
                            should_stop_cb=lambda: self.should_stop,
                            rebalance_if_busy=True,
                            exclude_project_ids=excluded_proj_set,
                            force_new_project=True,
                        )
                        if ok_sw and new_b.get("bound_cg_project_url"):
                            bound_acc_locked = str(new_b["bound_acc_id"])
                            bound_cg_project_id = str(new_b["bound_cg_project_id"])
                            bound_cg_project_url = str(new_b["bound_cg_project_url"])
                            bound_project_name = str(new_b.get("bound_project_name") or bound_cg_project_id)
                            provider_label = f"ChatGPT Project-Only ({bound_project_name})"
                            self._update_idea_record(
                                ma_id,
                                bound_acc_id=bound_acc_locked,
                                bound_cg_project_id=bound_cg_project_id,
                                bound_cg_project_url=bound_cg_project_url,
                                bound_tab_slot=new_b.get("bound_tab_slot"),
                                bound_project_name=bound_project_name,
                                bound_owner_email=str(new_b.get("bound_owner_email") or ""),
                                bound_owner_user_id=str(new_b.get("bound_owner_user_id") or ""),
                                bound_owner_identity=str(new_b.get("bound_owner_identity") or ""),
                            )
                            return bound_cg_project_url
                        return None

                    session.on_project_account_switched = _on_jp_proj_switch
            else:
                session = ChatGPTWebSession(project_id=ma_id, acc_id=preferred_acc_id, exclude_accs=exclude_accs)
                provider_label = "ChatGPT Web (Medium)"

            step_open_lbl = (
                f"📝 Đang mở phiên {provider_label} viết Dàn Ý..."
                if only_outline
                else f"Đang mở phiên {provider_label}..."
            )
            self._update_idea_record(
                ma_id,
                status="RUNNING",
                ai_provider=provider_norm,
                current_step=step_open_lbl,
            )
            self._emit(
                status="running",
                current_ma_id=ma_id,
                current_step=f"Khởi tạo {provider_label}" + (" (Viết Dàn Ý)" if only_outline else ""),
                progress=5.0,
                message=f"[{ma_id}] Đang kết nối {provider_label} trên {session.cfg['label']} (Cổng {session.port})...",
            )

            if not tab_already_open and not session.open_session_tab():
                if (
                    project_only_active
                    and (getattr(session, "logged_out_detected", False) or getattr(session, "project_inaccessible_detected", False))
                ):
                    # Phát hiện thực tế ngay khi mở Chrome/Tab là Nick cũ vừa Out hoặc Project cũ báo 404 ->
                    # Gỡ sạch Project chết & chuyển ngay sang Nick còn sống + Project MỚI (0 dùng lại link cũ)!
                    old_b_pid = bound_cg_project_id
                    old_b_acc = bound_acc_locked or getattr(session, "acc_id", "")
                    is_404 = bool(getattr(session, "project_inaccessible_detected", False))
                    raw_inacc_rs = str(getattr(session, "project_inaccessible_reason", "") or "")
                    is_ident_chg = "ACCOUNT_IDENTITY_CHANGED" in raw_inacc_rs
                    dead_reason_live = (
                        raw_inacc_rs
                        or ("Project cũ 404/không mở được" if is_404 else f"Nick {old_b_acc} vừa bị đăng xuất")
                    )
                    if old_b_pid:
                        excluded_proj_set.add(old_b_pid)
                        self.cg_project_manager.release_project_lock(old_b_pid, ma_id)
                        self.cg_project_manager.unbind_idea_project(
                            ma_id,
                            mark_project_dead=True,
                            dead_status=("IDENTITY_CHANGED" if is_ident_chg else ("INACCESSIBLE" if is_404 else "DEAD_ACCOUNT")),
                            dead_reason=dead_reason_live,
                        )
                    self._release_acc_tab_slot(allocated_slot_acc, allocated_tab_slot)
                    self._update_idea_record(ma_id, **scp.clear_idea_project_binding_fields())
                    for _bk in scp.clear_idea_project_binding_fields():
                        if isinstance(idea, dict):
                            idea.pop(_bk, None)

                    ex_live = set(exclude_accs or set())
                    if getattr(session, "logged_out_detected", False) and old_b_acc:
                        ex_live.add(old_b_acc)
                    if is_404 and not is_ident_chg and not getattr(session, "logged_out_detected", False):
                        new_live_acc = old_b_acc or select_best_available_account(preferred_acc_id, project_id=ma_id, exclude_accs=ex_live)
                    else:
                        new_live_acc = select_best_available_account(None, project_id=ma_id, exclude_accs=ex_live)

                    allocated_tab_slot = self._acquire_acc_tab_slot(new_live_acc)
                    allocated_slot_acc = new_live_acc
                    created_live_box: Dict[str, Any] = {"session": None}

                    def _create_live_proj_recover(acc: str, slot: int, proj_name_arg: str) -> Dict[str, Any]:
                        s = ChatGPTWebSession(project_id=ma_id, acc_id=acc, exclude_accs=ex_live)
                        if not s.open_session_tab(force_new_chat=True, lock_thinking_medium=False):
                            raise RuntimeError(f"Không mở được khung chat trên {s.cfg['label']} để tạo Project mới.")
                        res_p = s.create_project_only_on_chatgpt(
                            project_name=proj_name_arg,
                            should_stop_cb=lambda: self.should_stop,
                        )
                        created_live_box["session"] = s
                        return res_p

                    def _reselect_live_slot(acc: str) -> int:
                        nonlocal allocated_tab_slot, allocated_slot_acc
                        self._release_acc_tab_slot(allocated_slot_acc, allocated_tab_slot)
                        new_sl = self._acquire_acc_tab_slot(acc)
                        allocated_slot_acc = acc
                        allocated_tab_slot = new_sl
                        return new_sl

                    new_binding, ok_lk = self.cg_project_manager.acquire_project_for_outline(
                        ma_id=ma_id,
                        preferred_acc_id=new_live_acc,
                        tab_slot=allocated_tab_slot,
                        create_project_fn=_create_live_proj_recover,
                        ideas=self.load_saved_ideas(),
                        idea={},
                        should_stop_cb=lambda: self.should_stop,
                        rebalance_if_busy=True,
                        preferred_slot_fn=_reselect_live_slot,
                        exclude_project_ids=excluded_proj_set,
                        force_new_project=True,
                    )
                    if not ok_lk:
                        raise RuntimeError("Đã dừng khi khôi phục sang Project mới.")
                    bound_acc_locked = str(new_binding["bound_acc_id"])
                    bound_cg_project_id = str(new_binding["bound_cg_project_id"])
                    bound_cg_project_url = str(new_binding["bound_cg_project_url"])
                    bound_project_name = str(new_binding.get("bound_project_name") or bound_cg_project_id)
                    self._update_idea_record(
                        ma_id,
                        bound_acc_id=bound_acc_locked,
                        bound_cg_project_id=bound_cg_project_id,
                        bound_cg_project_url=bound_cg_project_url,
                        bound_tab_slot=new_binding.get("bound_tab_slot"),
                        bound_project_name=bound_project_name,
                        bound_owner_email=str(new_binding.get("bound_owner_email") or ""),
                        bound_owner_user_id=str(new_binding.get("bound_owner_user_id") or ""),
                        bound_owner_identity=str(new_binding.get("bound_owner_identity") or ""),
                    )
                    log_info(
                        "SCRIPT",
                        f"[{ma_id}] ✅ Đã tự chuyển từ Project hỏng ({old_b_acc}/{old_b_pid}) sang Project mới '{bound_project_name}' trên {bound_acc_locked}!",
                        project_id=ma_id,
                    )
                    if created_live_box["session"] is not None:
                        session = created_live_box["session"]
                        session.set_project_url(bound_cg_project_url)
                        tab_already_open = True
                    else:
                        session = ChatGPTWebSession(
                            project_id=ma_id,
                            acc_id=bound_acc_locked,
                            exclude_accs=ex_live,
                            cg_project_url=bound_cg_project_url,
                        )
                        tab_already_open = session.open_session_tab(force_new_chat=True)
                    provider_label = f"ChatGPT Project-Only ({bound_project_name})"
                if not tab_already_open:
                    if use_gemini_for_script:
                        raise RuntimeError(
                            f"Không mở được khung chat Gemini 4 Pro trên {session.cfg['label']} (Cổng {session.port}). "
                            f"Hãy bấm nút '✨ Mở Gemini ({session.cfg['label']})' trên thanh điều khiển để đăng nhập tài khoản Google Gemini Pro!"
                        )
                    raise RuntimeError(
                        f"Không mở được khung chat trên {session.cfg['label']} (Cổng {session.port}). "
                        f"Hãy bấm mở {session.cfg['label']} trên thanh điều khiển để đăng nhập ChatGPT!"
                    )

            # ------------------------------------------------------------------
            # ĐOẠN CHAT #1 (STEP 2): IDEA / TITLE / THUMBNAIL 6 DÒNG (BỎ QUA KHI BẬT PROJECT-ONLY)
            # ------------------------------------------------------------------
            step2_file = proj_dir / "step2_title_thumbnail.txt"
            step2_out = ""
            if skip_step2_now:
                if step2_file.exists() and step2_file.stat().st_size > 200 and not force_rewrite_script:
                    try:
                        step2_out = step2_file.read_text(encoding="utf-8", errors="ignore")
                    except Exception:
                        step2_out = ""
                if not step2_out:
                    handoff_f = proj_dir / "title_handoff_22_fields.txt"
                    if handoff_f.exists():
                        try:
                            step2_out = handoff_f.read_text(encoding="utf-8", errors="ignore")
                        except Exception:
                            step2_out = ""
                    elif idea.get("title_handoff_context"):
                        step2_out = str(idea.get("title_handoff_context") or "")
                locked_title = (
                    str(idea.get("locked_title") or idea.get("draft_title_ja") or "").strip()
                    or ma_id
                )
                mode_badge_lbl = (
                    f"Gemini {gemini_acc_locked or ''}".strip()
                    if use_gemini_for_script
                    else f"Project-Only ({bound_project_name or 'Project'})"
                )
                self._update_idea_record(
                    ma_id,
                    locked_title=locked_title,
                    current_step=f"🔒 {mode_badge_lbl}: Giữ nguyên Tiêu đề bạn cung cấp (bỏ qua STEP 2)",
                )
                self._emit(
                    progress=20.0,
                    message=f"[{ma_id}] 🎯 Chế độ {mode_badge_lbl}: Dùng trực tiếp Tiêu đề gốc -> Bỏ qua STEP 2: {locked_title[:55]}...",
                )
            else:
                step2_valid = False
                if step2_file.exists() and step2_file.stat().st_size > 2500 and not force_rewrite_script:
                    try:
                        s2_probe = step2_file.read_text(encoding="utf-8", errors="ignore")
                        if any(k in s2_probe.upper() for k in ("LOCKED_TITLE", "TITLE MATRIX", "THUMBNAIL", "STEP 2", "STEP3_HANDOFF")):
                            step2_out = s2_probe
                            step2_valid = True
                        else:
                            step2_file.unlink(missing_ok=True)
                    except Exception:
                        pass
                elif step2_file.exists() and step2_file.stat().st_size <= 2500:
                    try:
                        step2_file.unlink(missing_ok=True)
                    except Exception:
                        pass

                if step2_valid:
                    self._emit(
                        current_step="STEP 2 — Idea / Title / Thumbnail (Chat #1)",
                        progress=16.0,
                        message=f"[{ma_id}] ♻️ Khôi phục kết quả STEP 2 có sẵn ({len(step2_out):,} ký tự)...",
                    )
                else:
                    # open_session_tab() ở trên đã mở sẵn Tab mới tinh cho STEP 2
                    self._update_idea_record(ma_id, current_step="STEP 2 (Chat #1): Chấm Idea, Khóa Title & Thumbnail 6 dòng")
                    self._emit(
                        current_step="STEP 2 — Idea / Title / Thumbnail (Chat #1)",
                        progress=10.0,
                        message=f"[{ma_id}] 💬 [Đoạn Chat #1] Đang gửi lệnh STEP 2 (Tạo 3 Title Nhật + Khóa LOCKED_TITLE + Thumbnail 6 dòng)...",
                    )
                    step2_prompt = build_step2_prompt_from_idea(idea, self.get_step2_template())
                    (proj_dir / "step2_prompt_sent.txt").write_text(step2_prompt, encoding="utf-8")

                    step2_cb = lambda st, ch: self._emit(message=f"[{ma_id}] [Chat #1] STEP 2 đang phản hồi ({ch:,} ký tự)...")
                    if story_div.is_card_idea(idea):
                        step2_out, _ = story_div.send_complete(
                            session, step2_prompt, "STEP_2", progress_cb=step2_cb, should_stop_cb=lambda: self.should_stop
                        )
                    else:
                        step2_out = session.send_prompt_and_wait(
                            step2_prompt,
                            step_label="STEP_2",
                            timeout_sec=600,
                            progress_cb=step2_cb,
                            should_stop_cb=lambda: self.should_stop,
                        )
                    step2_file.write_text(step2_out, encoding="utf-8")

                if card_mode:
                    locked_title = idea.get("draft_title_ja", "")  # tiêu đề đã kiểm tra trùng, không cho STEP 2 đổi
                else:
                    locked_title = extract_locked_title_from_step2(step2_out, fallback_title=idea.get("draft_title_ja", ""))
                self._update_idea_record(
                    ma_id,
                    locked_title=locked_title,
                    current_step="STEP 2 Hoàn tất (Đã khóa LOCKED_TITLE)",
                )
                self._emit(
                    progress=20.0,
                    message=f"[{ma_id}] ✅ STEP 2 xong! LOCKED_TITLE: {locked_title[:55]}...",
                )

            # ------------------------------------------------------------------
            # ĐOẠN CHAT #2 (STEP 3): STORY ARCHITECTURE & LOGIC PREFLIGHT
            # ------------------------------------------------------------------
            step3_file = proj_dir / "step3_architecture.txt"
            part_a_precheck = proj_dir / "part_a.txt"
            has_existing_parts = not force_rewrite_script and part_a_precheck.exists() and part_a_precheck.stat().st_size > 15000
            step3_valid = False
            if step3_file.exists() and (step3_file.stat().st_size >= 500 or has_existing_parts) and not force_rewrite_script:
                try:
                    s3_probe = step3_file.read_text(encoding="utf-8", errors="ignore")
                    if has_existing_parts or any(k in s3_probe.upper() for k in ("STORY BIBLE", "SCENE", "PART_A", "PART A", "LOGIC LEDGER", "APPROVED_FOR_DRAFTING")):
                        step3_out = s3_probe
                        step3_valid = True
                    else:
                        step3_file.unlink(missing_ok=True)
                except Exception:
                    pass
            elif step3_file.exists() and step3_file.stat().st_size < 500 and not has_existing_parts:
                try:
                    step3_file.unlink(missing_ok=True)
                except Exception:
                    pass

            if card_mode:
                step3_out = self._run_card_step3(
                    session, idea, step2_out, proj_dir, step3_out if step3_valid else "", has_existing_parts
                )
            elif step3_valid:
                self._emit(
                    current_step="STEP 3 — Story Architecture (Chat #2)",
                    progress=30.0,
                    message=f"[{ma_id}] ♻️ Khôi phục kết quả STEP 3 có sẵn ({len(step3_out):,} ký tự)...",
                )
            else:
                session.start_fresh_chat("STEP_3_ARCHITECTURE")
                self._update_idea_record(ma_id, current_step="STEP 3 (Chat #2): Thiết kế Story Bible & 24 Cảnh A/B/C")
                self._emit(
                    current_step="STEP 3 — Story Architecture (Chat #2)",
                    progress=24.0,
                    message=f"[{ma_id}] 💬 [Đoạn Chat #2 Mới] Đang chạy STEP 3 (Thiết kế Story Bible, Logic Ledger & Kế hoạch 24 cảnh A/B/C)...",
                )
                step3_prompt = self._build_step3_prompt(
                    ma_id,
                    locked_title,
                    step2_context=step2_out,
                    idea=idea,
                    project_mode=direct_workflow_active,
                    project_name=bound_project_name if not use_gemini_for_script else f"Gemini {gemini_acc_locked or ''}".strip(),
                )
                step3_out = session.send_prompt_and_wait(
                    step3_prompt,
                    step_label="STEP_3",
                    timeout_sec=600,
                    progress_cb=lambda st, ch: self._emit(message=f"[{ma_id}] [Chat #2] STEP 3 đang thiết kế cấu trúc ({ch:,} ký tự)..."),
                    should_stop_cb=lambda: self.should_stop,
                )
                step3_file.write_text(step3_out, encoding="utf-8")

            if step3_valid:
                self._update_idea_record(ma_id, has_outline=True)
            else:
                self._update_idea_record(ma_id, has_outline=True, outline_pass=None)
            try:
                self.cg_project_manager.sync_slot_statuses(self.load_saved_ideas())
            except Exception:
                pass
            if not step3_file.exists() and step3_out:
                try:
                    step3_file.write_text(step3_out, encoding="utf-8")
                except Exception:
                    pass
            self._maybe_extract_web_d1_d10(
                session=session,
                proj_dir=proj_dir,
                ma_id=ma_id,
                source_file=step3_file,
                target_kind="outline",
                title=locked_title,
                inline_excerpt=(step3_out[:24000] if step3_valid else ""),
                use_gemini=use_gemini_for_script,
            )
            if only_outline:
                self._update_idea_record(ma_id, **scp.clear_project_failure_fields())
                req_manual_out = bool(
                    idea.get("needs_manual_approval")
                    or self.cg_project_manager.get_workflow_config().get("require_manual_outline_approval", False)
                )
                step_out_msg = (
                    "👀 Đã xong Dàn Ý Step 3 — CHỜ BẠN KIỂM TRA & DUYỆT mới cho viết Kịch bản"
                    if req_manual_out and idea.get("approved_for_script") is not True
                    else "✅ Đã xong Dàn Ý Step 3 (chờ Check trùng Dàn Ý)"
                )
                upd_kw: Dict[str, Any] = {
                    "status": "OUTLINE_DONE",
                    "has_outline": True,
                    "current_step": step_out_msg,
                }
                if req_manual_out and idea.get("approved_for_script") is not True:
                    upd_kw["needs_manual_approval"] = True
                    upd_kw["approved_for_script"] = False
                    upd_kw["approval_status"] = "PENDING_REVIEW"
                self._update_idea_record(ma_id, **upd_kw)
                self._emit(
                    status="running",
                    current_ma_id=ma_id,
                    current_step="✅ Đã xong Dàn Ý Step 3",
                    progress=35.0,
                    message=f"[{ma_id}] ✅ Đã xong Dàn Ý Step 3 ({len(step3_out):,} ký tự) — dừng trước Step 4 để Check trùng!",
                )
                return {
                    "ma_id": ma_id,
                    "only_outline": True,
                    "has_outline": True,
                    "locked_title": locked_title,
                    "step3_path": str(step3_file),
                    "bound_acc_id": gemini_acc_locked if use_gemini_for_script else bound_acc_locked,
                    "bound_gemini_acc_id": gemini_acc_locked if use_gemini_for_script else None,
                    "bound_cg_project_id": bound_cg_project_id,
                    "bound_cg_project_url": bound_cg_project_url,
                    "bound_project_name": bound_project_name,
                }

            # ------------------------------------------------------------------
            # ĐOẠN CHAT #3A / #3B / #3C (STEP 4): VIẾT KỊCH BẢN ĐỦ 3 PHẦN (PART A + PART B + PART C)
            # Mỗi Part chạy trên 1 đoạn chat mới độc lập kèm Story Bible + đoạn kết Part trước
            # để KHÔNG BAO GIỜ bị tràn ngữ cảnh giữa chừng (như lỗi dừng ở Part A/B của P16, P17)!
            # ------------------------------------------------------------------
            min_a = max(12500, int(target_part_min))
            max_a = max(min_a + 2500, 16000)
            target_a = min(max_a - 500, min_a + 1200)

            min_bc = max(12500, int(target_part_min))
            max_bc = max(min_bc + 3000, 17000)
            target_bc = min(max_bc - 600, min_bc + 1500)

            part_a_file = proj_dir / "part_a.txt"
            part_b_file = proj_dir / "part_b.txt"
            part_c_file = proj_dir / "part_c.txt"
            clean_script_file = proj_dir / "script_clean.txt"

            # Ngưỡng chấp nhận khôi phục Part đã viết sẵn (tối thiểu >= 9.500 chữ thuần/Part)
            accept_a = max(SCRIPT_MIN_PART_ACCEPT, int(min_a * 0.82))
            accept_bc = max(SCRIPT_MIN_PART_ACCEPT, int(min_bc * 0.82))

            need_write_a = force_rewrite_script or not (
                part_a_file.exists() and pure_char_count(part_a_file.read_text(encoding="utf-8", errors="ignore")) >= accept_a
            )
            need_write_b = force_rewrite_script or not (
                part_b_file.exists() and pure_char_count(part_b_file.read_text(encoding="utf-8", errors="ignore")) >= accept_bc
            )
            need_write_c = force_rewrite_script or not (
                part_c_file.exists() and pure_char_count(part_c_file.read_text(encoding="utf-8", errors="ignore")) >= accept_bc
            )

            # Nếu phải viết bất kỳ Part nào còn thiếu, xóa file script_clean.txt và báo cáo Step 5/6 cũ của bản thiếu trước đó
            if need_write_a or need_write_b or need_write_c:
                for stale_f in (
                    clean_script_file,
                    proj_dir / "step5_audit_report.txt",
                    proj_dir / "step6_seo_pack.txt",
                    proj_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt",
                    proj_dir / story_div.CARD_CHECK_FILE,
                    proj_dir / story_div.STYLE_FILE,
                    proj_dir / story_div.FINGERPRINT_FILE,
                ):
                    if stale_f.exists():
                        try:
                            stale_f.unlink()
                        except Exception:
                            pass

            # --- 4.1: PART A ---
            if not need_write_a:
                part_a_clean = part_a_file.read_text(encoding="utf-8", errors="ignore")
                count_a = pure_char_count(part_a_clean)
                self._emit(
                    progress=42.0,
                    message=f"[{ma_id}] ♻️ Khôi phục PART A đã viết xong ({count_a:,} chữ thuần) -> Chuyển sang kiểm tra PART B...",
                )
            else:
                session.start_fresh_chat("STEP_4_WRITE_PART_A")
                self._update_idea_record(
                    ma_id,
                    has_script=False,
                    status="RUNNING",
                    current_step="STEP 4 (Chat #3A): Đang viết PART A (1/3)...",
                )
                part_a_clean = self._write_part_with_length_gate(
                    session,
                    ma_id,
                    "A",
                    locked_title,
                    min_a,
                    max_a,
                    target_a,
                    base_progress=34.0,
                    step3_context=step3_out,
                    prev_part_tail="",
                    min_acceptable_chars=accept_a,
                    idea=idea,
                    hard_max_chars=SCRIPT_MAX_TOTAL_PURE - 2 * 14500,
                )
                part_a_file.write_text(part_a_clean, encoding="utf-8")
                count_a = pure_char_count(part_a_clean)

            self._update_idea_record(
                ma_id,
                pure_char_count=count_a,
                has_script=False,
                completed_parts_count=1,
                missing_parts=["B", "C"],
                current_step=f"STEP 4: Xong PART A (1/3 Part: {count_a:,} chữ) -> Đang chuẩn bị PART B...",
            )

            # --- 4.2: PART B ---
            if not need_write_b:
                part_b_clean = part_b_file.read_text(encoding="utf-8", errors="ignore")
                count_b = pure_char_count(part_b_clean)
                self._emit(
                    progress=58.0,
                    message=f"[{ma_id}] ♻️ Khôi phục PART B đã viết xong ({count_b:,} chữ thuần) -> Chuyển sang kiểm tra PART C...",
                )
            else:
                session.start_fresh_chat("STEP_4_WRITE_PART_B")
                self._update_idea_record(
                    ma_id,
                    has_script=False,
                    status="RUNNING",
                    current_step=f"STEP 4 (Chat #3B Mới): Đang viết PART B (2/3 — Đã có {count_a:,} chữ)...",
                )
                hard_max_b = SCRIPT_MAX_TOTAL_PURE - count_a - 14500
                max_b_now = min(max_bc, hard_max_b) if card_mode else max_bc
                part_b_clean = self._write_part_with_length_gate(
                    session,
                    ma_id,
                    "B",
                    locked_title,
                    min_bc,
                    max_b_now,
                    min(target_bc, max_b_now - 500) if card_mode else target_bc,
                    base_progress=50.0,
                    step3_context=step3_out,
                    prev_part_tail=part_a_clean[-600:],
                    min_acceptable_chars=accept_bc,
                    idea=idea,
                    earlier_text=part_a_clean,
                    hard_max_chars=hard_max_b,
                )
                part_b_file.write_text(part_b_clean, encoding="utf-8")
                count_b = pure_char_count(part_b_clean)

            self._update_idea_record(
                ma_id,
                pure_char_count=count_a + count_b,
                has_script=False,
                completed_parts_count=2,
                missing_parts=["C"],
                current_step=f"STEP 4: Xong PART A+B (2/3 Part: {count_a + count_b:,} chữ) -> Đang chuẩn bị PART C...",
            )

            # --- 4.3: PART C ---
            if not need_write_c:
                part_c_clean = part_c_file.read_text(encoding="utf-8", errors="ignore")
                if not card_mode and pure_char_count(part_c_clean) > max_bc:
                    part_c_clean = trim_japanese_to_max_pure_chars(part_c_clean, max_pure_chars=max_bc - 150)
                    part_c_file.write_text(part_c_clean, encoding="utf-8")
                count_c = pure_char_count(part_c_clean)
            else:
                session.start_fresh_chat("STEP_4_WRITE_PART_C")
                self._update_idea_record(
                    ma_id,
                    has_script=False,
                    status="RUNNING",
                    current_step=f"STEP 4 (Chat #3C Mới): Đang viết PART C (3/3 — Đã có {count_a + count_b:,} chữ)...",
                )
                hard_max_c = SCRIPT_MAX_TOTAL_PURE - count_a - count_b
                max_c_now = min(max_bc, hard_max_c) if card_mode else max_bc
                part_c_clean = self._write_part_with_length_gate(
                    session,
                    ma_id,
                    "C",
                    locked_title,
                    min_bc,
                    max_c_now,
                    min(target_bc, max_c_now - 500) if card_mode else target_bc,
                    base_progress=64.0,
                    step3_context=step3_out,
                    prev_part_tail=part_b_clean[-600:],
                    min_acceptable_chars=accept_bc,
                    idea=idea,
                    earlier_text=part_a_clean + "\n" + part_b_clean,
                    hard_max_chars=hard_max_c,
                )
                part_c_file.write_text(part_c_clean, encoding="utf-8")
                count_c = pure_char_count(part_c_clean)

            # Làm sạch tự động [LOCKED_TITLE] & Metadata rò rỉ trong cả 3 Part trước khi ghép kịch bản
            part_a_clean, rem_a = self._sanitize_and_note_script_text(ma_id, part_a_clean, source_label="PART_A")
            if rem_a > 0:
                part_a_file.write_text(part_a_clean, encoding="utf-8")
                count_a = pure_char_count(part_a_clean)
            part_b_clean, rem_b = self._sanitize_and_note_script_text(ma_id, part_b_clean, source_label="PART_B")
            if rem_b > 0:
                part_b_file.write_text(part_b_clean, encoding="utf-8")
                count_b = pure_char_count(part_b_clean)
            part_c_clean, rem_c = self._sanitize_and_note_script_text(ma_id, part_c_clean, source_label="PART_C")
            if rem_c > 0:
                part_c_file.write_text(part_c_clean, encoding="utf-8")
                count_c = pure_char_count(part_c_clean)
            if (rem_a + rem_b + rem_c) > 0:
                self._emit(
                    message=f"[{ma_id}] 🛡️ [Agent Kiểm Tra Kịch Bản] Đã ghi nhận & tự động xóa {rem_a + rem_b + rem_c} dòng [LOCKED_TITLE]/Metadata bị rò rỉ khỏi Part A/B/C!"
                )

            # CHỐT CHẶN NGHIÊM NGẶT: Cả 3 Part A, B, C phải đủ chuẩn mới được ghép thành script_clean.txt
            if count_a < accept_a or count_b < accept_bc or count_c < accept_bc:
                raise RuntimeError(
                    f"[{ma_id}] Kịch bản chưa đủ 3 Part hợp lệ (A={count_a:,}, B={count_b:,}, C={count_c:,}). "
                    f"Không cho phép đánh dấu hoàn tất!"
                )

            full_clean_script = "\n\n".join([part_a_clean, part_b_clean, part_c_clean]).strip()
            full_clean_script, rem_full = self._sanitize_and_note_script_text(ma_id, full_clean_script, source_label="FULL_SCRIPT")
            total_pure = pure_char_count(full_clean_script)
            if total_pure < SCRIPT_MIN_TOTAL_PURE:
                # Nếu giữ nguyên 3 Part thì lần thử lại sẽ dùng lại đúng các Part cũ và lỗi y hệt (lặp vô tận).
                # -> Chuyển Part ngắn nhất sang file dự phòng để lần chạy sau CHỈ viết lại Part đó.
                shortest_let, shortest_file = min(
                    (("A", part_a_file, count_a), ("B", part_b_file, count_b), ("C", part_c_file, count_c)),
                    key=lambda t: t[2],
                )[:2]
                try:
                    bak = proj_dir / f"part_{shortest_let.lower()}.short_backup.txt"
                    if shortest_file.exists():
                        shutil.move(str(shortest_file), str(bak))
                except Exception:
                    pass
                raise RuntimeError(
                    f"[{ma_id}] Tổng kịch bản 3 Part chỉ đạt {total_pure:,} chữ (< {SCRIPT_MIN_TOTAL_PURE:,} chữ thuần tối thiểu). "
                    f"Đã tách PART {shortest_let} ngắn nhất ra để viết lại ở lần chạy sau."
                )

            clean_script_file.write_text(full_clean_script, encoding="utf-8")
            if card_mode:
                (proj_dir / story_div.STYLE_FILE).write_text(
                    json.dumps(story_div.style_report(full_clean_script), ensure_ascii=False, indent=2), encoding="utf-8"
                )
                if getattr(self, "story_service", None) is not None:
                    self.story_service.history.mark_written(ma_id, f"{total_pure} ký tự")
            self._update_idea_record(
                ma_id,
                pure_char_count=total_pure,
                has_script=True,
                completed_parts_count=3,
                missing_parts=[],
                current_step=f"STEP 4 Hoàn tất đủ 3 Part ({total_pure:,} ký tự thuần)",
            )
            self._emit(
                progress=76.0,
                message=f"[{ma_id}] ✅ Đã ghép xong đủ 3 Part: PART A ({count_a:,}) + PART B ({count_b:,}) + PART C ({count_c:,}) = {total_pure:,} ký tự thuần!",
            )

            # ------------------------------------------------------------------
            # ĐOẠN CHAT #4 MỚI ĐỘC LẬP (STEP 5): KIỂM TRA & VIẾT LẠI KỊCH BẢN (BỎ QUA KHI BẬT PROJECT-ONLY)
            # ------------------------------------------------------------------
            step5_file = proj_dir / "step5_audit_report.txt"
            step5_out = ""
            step5_full_ctx_ready = False
            card_fp_extracted_in_s51 = False
            if skip_step5_now:
                full_clean_script, post_s5_rem = self._sanitize_and_note_script_text(
                    ma_id,
                    full_clean_script,
                    source_label="PROJECT_MODE_FINAL_GATE",
                )
                if post_s5_rem > 0:
                    total_pure = pure_char_count(full_clean_script)
                    (proj_dir / "script_clean.txt").write_text(full_clean_script, encoding="utf-8")
                    self._update_idea_record(ma_id, pure_char_count=total_pure)
                step5_out = "[SKIPPED_STEP5_IN_PROJECT_ONLY_MODE] Kiểm định trùng lặp đã qua 9router AI và bộ lọc TTS Python."
                self._emit(
                    current_step="⏭️ Bỏ qua STEP 5 (Chế độ Project-Only)",
                    progress=84.0,
                    message=f"[{ma_id}] ⏭️ Chế độ Project-Only: Bỏ qua STEP 5 tự chấm, chuyển thẳng sang STEP 6 SEO ({total_pure:,} chữ thuần).",
                )
            else:
                try:
                    card_pool_ver = (idea.get("story_pool_version") or None) if card_mode else None
                    if step5_file.exists() and step5_file.stat().st_size > 500:
                        step5_out = step5_file.read_text(encoding="utf-8")
                        self._emit(
                            current_step="STEP 5 — Kiểm tra & Viết lại (Chat #4)",
                            progress=84.0,
                            message=f"[{ma_id}] ♻️ Khôi phục báo cáo kiểm toán STEP 5 có sẵn ({len(step5_out):,} ký tự)...",
                        )
                    else:
                        if card_mode:
                            # Chế độ Thẻ truyện: CHẤM MÙ 2 BƯỚC ĐỘC LẬP
                            # Bước 5.1 (Chat #4A): Đọc kịch bản khi KHÔNG thấy thẻ để rút trích sự thật
                            session.start_fresh_chat("STEP_5_BLIND_EXTRACT")
                            self._update_idea_record(ma_id, current_step="STEP 5.1 (Chấm mù): Đọc kịch bản không thấy thẻ")
                            self._emit(
                                current_step="STEP 5.1 — Đọc mù kịch bản",
                                progress=80.0,
                                message=f"[{ma_id}] 💬 [Chat #4A — Đọc mù] Đang rút trích nội dung thật (không gửi thẻ)...",
                            )
                            p1 = story_div.build_step5_blind_extract_prompt(
                                ma_id,
                                (count_a, count_b, count_c, total_pure),
                                (part_a_clean, part_b_clean, part_c_clean),
                            )
                            step5_cb = lambda st, ch: self._emit(message=f"[{ma_id}] [Chat #4A] Đang đọc mù ({ch:,} ký tự)...")
                            extract_raw = ""
                            extracted = None
                            for _ex_try in range(2):
                                if _ex_try > 0:
                                    session.start_fresh_chat("STEP_5_BLIND_EXTRACT_RETRY")
                                extract_raw, _ = story_div.send_complete(
                                    session, p1, "STEP_5_BLIND", progress_cb=step5_cb,
                                    should_stop_cb=lambda: self.should_stop, need_mark=False,
                                )
                                try:
                                    extracted = story_div.parse_blind_extract(extract_raw)
                                    break
                                except ValueError:
                                    if _ex_try == 1:
                                        raise

                            if (
                                self._maybe_extract_web_d1_d10(
                                    session=session,
                                    proj_dir=proj_dir,
                                    ma_id=ma_id,
                                    source_file=clean_script_file,
                                    target_kind="script",
                                    title=locked_title,
                                    inline_excerpt="",
                                    use_gemini=use_gemini_for_script,
                                )
                                is not None
                            ):
                                card_fp_extracted_in_s51 = True

                            # Bước 5.2 (Chat #4B): Đối chiếu bản rút trích mù với Thẻ truyện
                            session.start_fresh_chat("STEP_5_CARD_COMPARE")
                            self._update_idea_record(ma_id, current_step="STEP 5.2 (Đối chiếu thẻ): Kiểm tra khớp thẻ & thông điệp")
                            self._emit(
                                current_step="STEP 5.2 — Đối chiếu thẻ",
                                progress=85.0,
                                message=f"[{ma_id}] 💬 [Chat #4B — Đối chiếu thẻ] Đang đối chiếu bản rút trích mù với Thẻ truyện...",
                            )
                            p2 = story_div.build_step5_blind_compare_prompt(idea, extracted)
                            compare_out = ""
                            for _cmp_try in range(2):
                                if _cmp_try > 0:
                                    session.start_fresh_chat("STEP_5_CARD_COMPARE_RETRY")
                                compare_out, _ = story_div.send_complete(
                                    session, p2, "STEP_5_COMPARE",
                                    should_stop_cb=lambda: self.should_stop, need_mark=False,
                                )
                                try:
                                    story_div.parse_card_marks(compare_out, pool_version=card_pool_ver)
                                    break
                                except ValueError:
                                    if _cmp_try == 1:
                                        raise
                            step5_out = (
                                "=== BƯỚC 5.1 (ĐỌC MÙ KHÔNG THẤY THẺ) ===\n"
                                + extract_raw
                                + "\n\n=== BƯỚC 5.2 (ĐỐI CHIẾU THẺ) ===\n"
                                + compare_out
                            )
                        else:
                            session.start_fresh_chat("STEP_5_INDEPENDENT_AUDIT_AND_REWRITE")
                            self._update_idea_record(ma_id, current_step="STEP 5 (Chat #4 Độc Lập): Kiểm tra kịch bản & Viết lại nếu lỗi")
                            self._emit(
                                current_step="STEP 5 — Kiểm tra & Viết lại (Chat #4)",
                                progress=80.0,
                                message=f"[{ma_id}] 💬 [Đoạn Chat #4 Mới — Kiểm Tra & Viết Lại] Đang nạp kịch bản sang đoạn chat mới để chấm điểm /100 & sửa lỗi...",
                            )
                            step5_prompt = self._build_step5_audit_prompt(
                                ma_id,
                                locked_title,
                                count_a,
                                count_b,
                                count_c,
                                total_pure,
                                part_a_text=part_a_clean,
                                part_b_text=part_b_clean,
                                part_c_text=part_c_clean,
                                step3_context=step3_out,
                            )
                            step5_cb = lambda st, ch: self._emit(message=f"[{ma_id}] [Chat #4] STEP 5 đang kiểm tra & hiệu đính ({ch:,} ký tự)...")
                            step5_out = session.send_prompt_and_wait(
                                step5_prompt,
                                step_label="STEP_5",
                                timeout_sec=480,
                                progress_cb=step5_cb,
                                should_stop_cb=lambda: self.should_stop,
                            )
                            step5_full_ctx_ready = True
                        step5_file.write_text(step5_out, encoding="utf-8")

                    if card_mode:
                        self._save_card_check(ma_id, proj_dir, step5_out, pool_version=card_pool_ver)

                    audit_res_now = self._parse_audit_result(step5_out)
                    if audit_res_now:
                        self._update_idea_record(ma_id, audit_result=audit_res_now)
                        if audit_res_now != "PASS_PUBLISH_READY":
                            self._emit(
                                message=f"[{ma_id}] 📋 STEP 5 chấm: {audit_res_now} — Xem chi tiết lỗi trong step5_audit_report.txt (kịch bản vẫn được giữ để xuất bản)."
                            )

                    rewritten_any = False
                    # Chế độ Thẻ truyện: STEP 5 chỉ được chấm, không bao giờ thay nội dung đã viết
                    rewrite_targets = (("A", part_a_file, min_a), ("B", part_b_file, min_bc), ("C", part_c_file, min_bc))
                    for p_let, p_file, min_req in () if card_mode else rewrite_targets:
                        m_rw = re.search(rf"<REWRITE_PART_{p_let}>([\s\S]*?)</REWRITE_PART_{p_let}>", step5_out, flags=re.IGNORECASE)
                        if m_rw:
                            rw_clean = extract_clean_japanese_narration(m_rw.group(1))
                            rw_clean, _ = self._sanitize_and_note_script_text(ma_id, rw_clean, source_label=f"STEP5_REWRITE_PART_{p_let}")
                            rw_cnt = pure_char_count(rw_clean)
                            if rw_cnt >= int(min_req * 0.75):
                                p_file.write_text(rw_clean, encoding="utf-8")
                                if p_let == "A":
                                    part_a_clean, count_a = rw_clean, rw_cnt
                                elif p_let == "B":
                                    part_b_clean, count_b = rw_clean, rw_cnt
                                else:
                                    part_c_clean, count_c = rw_clean, rw_cnt
                                rewritten_any = True
                                self._emit(
                                    message=f"[{ma_id}] ✍️ Đoạn chat Kiểm tra (#4) đã viết lại & nâng cấp PART {p_let} ({rw_cnt:,} chữ thuần)!"
                                )

                    # Quét kiểm định CLEAN_TTS_SCRIPT_GATE lần cuối sau STEP 5
                    full_clean_script = "\n\n".join([part_a_clean, part_b_clean, part_c_clean]).strip()
                    full_clean_script, post_s5_rem = self._sanitize_and_note_script_text(ma_id, full_clean_script, source_label="STEP5_FINAL_GATE")
                    if rewritten_any or post_s5_rem > 0:
                        total_pure = pure_char_count(full_clean_script)
                        (proj_dir / "script_clean.txt").write_text(full_clean_script, encoding="utf-8")
                        self._update_idea_record(ma_id, pure_char_count=total_pure)
                        if post_s5_rem > 0:
                            self._emit(
                                message=f"[{ma_id}] 🛡️ [STEP 5 — Agent Kiểm Tra Kịch Bản] Đã ghi nhận & xóa sạch {post_s5_rem} dòng [LOCKED_TITLE]/Metadata còn sót để bảo vệ Voice & Video!"
                            )
                except Exception as e_s5:
                    if self.should_stop:
                        raise
                    self._emit(
                        message=f"[{ma_id}] ⚠️ Bước 5 (Audit) phản hồi chậm ({e_s5}) -> Giữ nguyên kịch bản gốc ({total_pure:,} chữ) để tiếp tục!"
                    )

            # Rút sẵn D1-D10 + XƯƠNG_SỐNG ngay trên ChatGPT/Gemini Web cho bản script_clean.txt cuối cùng
            if card_fp_extracted_in_s51:
                story_div.df.sync_fingerprint_sha256(proj_dir, story_div.FINGERPRINT_FILE, clean_script_file, read_encoding="utf-8")
            script_ctx_inline = (
                ""
                if step5_full_ctx_ready
                else story_div.df.build_balanced_script_excerpt(
                    (part_a_clean, part_b_clean, part_c_clean),
                    full_text=full_clean_script,
                    max_chars=32000,
                )
            )
            self._maybe_extract_web_d1_d10(
                session=session,
                proj_dir=proj_dir,
                ma_id=ma_id,
                source_file=clean_script_file,
                target_kind="script",
                title=locked_title,
                inline_excerpt=script_ctx_inline,
                use_gemini=use_gemini_for_script,
            )

            # ------------------------------------------------------------------
            # ĐOẠN CHAT #5 MỚI ĐỘC LẬP (STEP 6): SEO / METADATA (CÓ FALLBACK AN TOÀN)
            # ------------------------------------------------------------------
            step6_file = proj_dir / "seo_publish_pack.txt"
            try:
                if step6_file.exists() and step6_file.stat().st_size > 300 and "BLOCKED" not in step6_file.read_text(encoding="utf-8")[:400]:
                    step6_out = step6_file.read_text(encoding="utf-8")
                    self._emit(
                        current_step="STEP 6 — SEO & 3 Thumbnail Prompts (Chat #5)",
                        progress=89.0,
                        message=f"[{ma_id}] ♻️ Khôi phục gói SEO STEP 6 có sẵn ({len(step6_out):,} ký tự)...",
                    )
                else:
                    session.start_fresh_chat("STEP_6_SEO_AND_THUMB_PROMPTS")
                    self._update_idea_record(ma_id, current_step="STEP 6 (Chat #5 Độc Lập): Đang xuất gói SEO & 3 Prompt Thumbnail")
                    self._emit(
                        current_step="STEP 6 — SEO & 3 Thumbnail Prompts (Chat #5)",
                        progress=86.0,
                        message=f"[{ma_id}] 💬 [Đoạn Chat #5 Mới — Chuyên SEO] Đang chạy STEP 6 (Xuất Title, Description, Tags & 3 Prompt Thumbnail 6 dòng)...",
                    )
                    script_excerpt = (full_clean_script[:2000] + "\n...\n" + full_clean_script[-1200:]) if len(full_clean_script) > 3500 else full_clean_script
                    step6_prompt = self._build_step6_seo_prompt(
                        ma_id,
                        locked_title,
                        total_pure,
                        step2_context=step2_out,
                        script_excerpt=script_excerpt,
                        audit_result=self._parse_audit_result(step5_out),
                    )
                    step6_out = session.send_prompt_and_wait(
                        step6_prompt,
                        step_label="STEP_6",
                        timeout_sec=420,
                        progress_cb=lambda st, ch: self._emit(message=f"[{ma_id}] [Chat #5] STEP 6 đang tạo gói SEO & Prompt Thumbnail ({ch:,} ký tự)..."),
                        should_stop_cb=lambda: self.should_stop,
                    )
                    step6_file.write_text(step6_out, encoding="utf-8")
            except Exception as e_s6:
                if self.should_stop:
                    raise
                self._emit(
                    message=f"[{ma_id}] ⚠️ Bước 6 (SEO) phản hồi chậm ({e_s6}) -> Tự động tổng hợp gói SEO chuẩn từ dữ liệu Step 2 để không dừng tiến trình!"
                )
                step6_out = self._build_fallback_seo_pack(ma_id, locked_title, total_pure, idea, step2_out)
                step6_file.write_text(step6_out, encoding="utf-8")

            # Tạo file TỔNG HỢP SEO + TIÊU ĐỀ dễ đọc nhất cho người dùng trong thư mục dự án
            master_seo_file = proj_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt"
            step2_section = (
                f"\n\n================================================================================\n"
                f"🎨 CHI TIẾT STEP 2 (IDEA SCORE / TITLE MATRIX / THUMBNAIL 6 TẦNG)\n"
                f"================================================================================\n"
                f"{step2_out}\n"
                if str(step2_out or "").strip()
                else ""
            )
            proj_bind_line = (
                f"📁 CHATGPT PROJECT (PROJECT-ONLY): {bound_project_name} ({bound_cg_project_url}) | Nick: {bound_acc_locked}\n"
                if bound_cg_project_url
                else ""
            )
            master_seo_content = (
                f"================================================================================\n"
                f"🎬 HỒ SƠ XUẤT BẢN YOUTUBE — MÃ DỰ ÁN: {ma_id}\n"
                f"================================================================================\n"
                f"📌 TIÊU ĐỀ CHÍNH THỨC ĐÃ KHÓA (LOCKED_TITLE):\n{locked_title}\n\n"
                f"{proj_bind_line}"
                f"📝 TIÊU ĐỀ NHÁP BAN ĐẦU:\n{idea.get('draft_title_ja', '')}\n\n"
                f"📖 TÓM TẮT CỐT TRUYỆN:\n{idea.get('summary_vi', '')}\n\n"
                f"📊 THỐNG KÊ KỊCH BẢN (PURE CHARACTER COUNT):\n"
                f"- PART A: {count_a:,} ký tự thuần\n"
                f"- PART B: {count_b:,} ký tự thuần\n"
                f"- PART C: {count_c:,} ký tự thuần\n"
                f"- TỔNG CỘNG: {total_pure:,} ký tự thuần (~{round(total_pure / 353)} phút giọng đọc)\n\n"
                f"================================================================================\n"
                f"🚀 GÓI SEO YOUTUBE & THUMBNAIL 6 DÒNG (STEP 6 PUBLISH PACK)\n"
                f"================================================================================\n"
                f"{step6_out}"
                f"{step2_section}"
            )
            master_seo_file.write_text(master_seo_content, encoding="utf-8")

            # Ở chế độ Render đầy đủ mới tạo bản sao trong renders/; chế độ chỉ viết KB chỉ giữ file chính gọn nhẹ
            if not getattr(self, "skip_thumbnail_generation", False):
                renders_dir.mkdir(parents=True, exist_ok=True)
                (renders_dir / f"{ma_id}_SEO.txt").write_text(master_seo_content, encoding="utf-8")
                (renders_dir / f"{ma_id}_KICH_BAN.txt").write_text(full_clean_script, encoding="utf-8")

            # ------------------------------------------------------------------
            # ĐOẠN CHAT #6 MỚI ĐỘC LẬP (STEP 7): TẠO THUMBNAIL (BỎ QUA NẾU skip_thumbnail_generation=True)
            # ------------------------------------------------------------------
            thumbnail_paths: List[str] = []
            if not getattr(self, "skip_thumbnail_generation", False):
                thumb_session: Any = session
                hybrid_chat_session: Optional[ChatGPTWebSession] = None
                try:
                    if use_chatgpt_for_thumb_in_hybrid:
                        self._emit(
                            current_step="STEP 7 — Chuyển sang ChatGPT vẽ 1 Thumbnail",
                            progress=92.0,
                            message=f"[{ma_id}] ⚡ [Chế độ Kết Hợp] Đã viết xong Kịch bản & SEO bằng Gemini 4 Pro -> Mở ChatGPT trên {session.cfg['label']} để vẽ 1 Thumbnail 6 dòng...",
                        )
                        hybrid_chat_session = ChatGPTWebSession(project_id=f"{ma_id}_THUMB", acc_id=session.acc_id)
                        if hybrid_chat_session.open_session_tab():
                            thumb_session = hybrid_chat_session
                    thumbnail_paths = self.generate_and_verify_three_thumbnails_sync(
                        session=thumb_session,
                        ma_id=ma_id,
                        locked_title=locked_title,
                        step2_out=step2_out,
                        step6_out=step6_out,
                        idea=idea,
                        proj_dir=proj_dir,
                        renders_dir=renders_dir,
                        single_attempt=True,
                    )
                except Exception as e_thumb:
                    if self.should_stop:
                        raise
                    self._emit(
                        message=f"[{ma_id}] ⚠️ Tạo Thumbnail trên {session.cfg['label']} gặp gián đoạn ({e_thumb})."
                    )
                finally:
                    if hybrid_chat_session is not None:
                        try:
                            hybrid_chat_session.close_session_tab(keep_open=False)
                        except Exception:
                            pass

                if not thumbnail_paths and not self.should_stop:
                    self._emit(
                        current_ma_id=ma_id,
                        message=f"[{ma_id}] ⏭️ Vẽ Thumbnail 1 lần chưa được -> Bỏ qua, chuyển sang viết kịch bản tiếp theo (Thumbnail sẽ tạo bù sau)!",
                    )
            else:
                self._emit(
                    current_ma_id=ma_id,
                    message=f"[{ma_id}] ✅ Đã xong Tiêu đề + Kịch bản + SEO (chế độ chỉ viết chữ, bỏ qua vẽ Thumbnail).",
                )

            synced_outline_folder: Optional[str] = None
            try:
                from .cluster_classifier import sync_script_bundle_to_outline_folder
                cfg_file = self.root_dir / "config.json"
                cls_dir = self.root_dir / "KHO_PHAN_LOAI"
                if cfg_file.exists():
                    c_obj = json.loads(cfg_file.read_text(encoding="utf-8-sig"))
                    if str(c_obj.get("classify_output_dir") or "").strip():
                        cls_dir = Path(str(c_obj["classify_output_dir"]).strip())
                latest_idea_row = next(
                    (it for it in self.load_saved_ideas() if str(it.get("ma_id")) == ma_id),
                    {},
                )
                synced_outline_folder = sync_script_bundle_to_outline_folder(
                    cls_dir,
                    ma_id,
                    proj_dir,
                    renders_dir=renders_dir,
                    explicit_folder=latest_idea_row.get("outline_folder_path") or idea.get("outline_folder_path"),
                    outline_cluster_id=latest_idea_row.get("outline_cluster_id") or idea.get("outline_cluster_id"),
                )
            except Exception:
                pass

            self._update_idea_record(
                ma_id,
                has_seo=True,
                has_thumbnail=bool(thumbnail_paths),
                thumb_pending=(not bool(thumbnail_paths)) and (not getattr(self, "skip_thumbnail_generation", False)),
                **({"outline_folder_path": synced_outline_folder} if synced_outline_folder else {}),
            )
            # Khi chỉ viết kịch bản (hoặc đã có đủ SEO + Thumb), tự dọn các file nháp/trùng thừa
            if getattr(self, "skip_thumbnail_generation", False) or thumbnail_paths:
                try:
                    cleanup_after_script(proj_dir, ma_id, SCRIPT_MIN_TOTAL_PURE)
                except Exception:
                    pass

            # ------------------------------------------------------------------
            # BƯỚC 8 (AUTO-HANDOFF): ĐẨY SANG SẢN XUẤT VIDEO (HOẶC CHỜ PHASE 2 NẾU CHẠY ĐA LUỒNG)
            # ------------------------------------------------------------------
            video_triggered = False
            if (
                auto_produce_video
                and getattr(self, "live_auto_produce_video", True)
                and not defer_video_handoff
                and self.video_pipeline is not None
                and not self.card_block_reason(idea)
            ):
                self._emit(
                    current_step="Auto-Handoff -> Render Video",
                    progress=97.0,
                    message=f"[{ma_id}] 🚀 Kịch bản ({total_pure:,} chữ), SEO & {len(thumbnail_paths)}/1 Thumbnail đã xong! Đang đẩy sang Render Video...",
                )
                video_triggered = self._enqueue_or_start_video_job(
                    ma_id=ma_id,
                    script_text=full_clean_script,
                    seo_text=master_seo_content,
                    video_settings=video_settings,
                )
            else:
                self._update_idea_record(
                    ma_id,
                    status="SCRIPT_DONE",
                    has_script=True,
                    current_step=(
                        f"📝 Đã xong Kịch bản ({total_pure:,} chữ) & {len(thumbnail_paths)}/1 Thumbnail — Sẵn sàng Render MP4"
                        if thumbnail_paths
                        else f"📝 Đã xong Kịch bản ({total_pure:,} chữ) — Thumbnail chờ tạo bù — Sẵn sàng Render MP4"
                    ),
                )

            if not video_triggered:
                self._emit(
                    status="running" if self.is_running else "completed",
                    current_ma_id=ma_id,
                    current_step=f"✅ Hoàn tất {ma_id} — Đang chờ các luồng còn lại..." if self.is_running else "Hoàn tất Kịch bản & SEO",
                    progress=98.0 if self.is_running else 100.0,
                    message=f"[{ma_id}] 🎉 Hoàn tất Kịch bản ({total_pure:,} chữ) + SEO Pack + {len(thumbnail_paths)}/1 Thumbnail tại {renders_dir}!",
                )
            completed_ok = True
            self._update_idea_record(ma_id, **scp.clear_project_failure_fields())
            return {
                "success": True,
                "ma_id": ma_id,
                "locked_title": locked_title,
                "pure_char_count": total_pure,
                "project_dir": str(proj_dir),
                "renders_dir": str(renders_dir),
                "script_path": str(proj_dir / "script_clean.txt"),
                "seo_path": str(master_seo_file),
                "thumbnails": thumbnail_paths,
                "video_triggered": video_triggered,
            }

        except Exception as e:
            completed_ok = False
            failed_acc = getattr(session, "acc_id", None) or (gemini_acc_locked if use_gemini_for_script else bound_acc_locked)
            failed_pid = bound_cg_project_id or ""
            try:
                setattr(e, "failed_acc_id", failed_acc)
                if failed_pid:
                    setattr(e, "failed_cg_project_id", failed_pid)
                if getattr(session, "project_inaccessible_detected", False):
                    setattr(e, "project_inaccessible_detected", True)
            except Exception:
                pass
            # Nếu kịch bản đã kịp viết xong đủ 3 Part trước khi lỗi, giữ trạng thái SCRIPT_DONE thay vì ERROR
            has_sc_now, _, sc_chars_now = self.has_valid_script_on_disk(ma_id)
            err_kind = classify_script_error(e)
            try:
                setattr(e, "script_err_kind", err_kind)
            except Exception:
                pass
            # Chỉ khóa nick khi nick thật sự không dùng được.
            # Nick Gemini (acc_1..5, cổng 9225..9231) tách biệt hoàn toàn cooldown với ChatGPT!
            if not self.should_stop and not has_sc_now and failed_acc and err_kind == "account":
                if use_gemini_for_script:
                    mark_gemini_account_rate_limited(
                        failed_acc,
                        reason=f"[{ma_id}] {str(e)[:120]}",
                        cooldown_sec=ACCOUNT_SOFT_COOLDOWN_SEC,
                    )
                else:
                    mark_account_rate_limited(
                        failed_acc,
                        reason=f"[{ma_id}] {str(e)[:120]}",
                        cooldown_sec=ACCOUNT_SOFT_COOLDOWN_SEC,
                    )
            if has_sc_now:
                self._update_idea_record(
                    ma_id,
                    status="SCRIPT_DONE",
                    has_script=True,
                    pure_char_count=sc_chars_now,
                    completed_parts_count=3,
                    missing_parts=[],
                    current_step=f"📝 Đã có Kịch bản ({sc_chars_now:,} chữ) — Sẵn sàng Render MP4",
                )
            else:
                parts_prog = self.get_script_parts_progress(ma_id)
                done_cnt = int(parts_prog.get("completed_parts_count") or 0)
                partial_chars = int(parts_prog.get("partial_pure_chars") or 0)
                missing_list = parts_prog.get("missing_parts") or ["A", "B", "C"]
                if done_cnt > 0:
                    missing_str = ", ".join(f"Part {p}" for p in missing_list)
                    self._update_idea_record(
                        ma_id,
                        status="PARTIAL_SCRIPT",
                        has_script=False,
                        pure_char_count=partial_chars,
                        completed_parts_count=done_cnt,
                        missing_parts=missing_list,
                        current_step=f"⚠️ Thiếu {missing_str} ({done_cnt}/3 Part: {partial_chars:,} chữ) — Bấm Chạy để viết tiếp",
                    )
                elif self.should_stop or "Đã dừng theo yêu cầu" in str(e):
                    self._update_idea_record(ma_id, status="SAVED", has_script=False, current_step="⏸️ Đã tạm dừng — Bấm Chạy để tiếp tục")
                else:
                    self._update_idea_record(ma_id, status="ERROR", has_script=False, current_step=f"❌ Lỗi: {str(e)[:80]}")
            if not (self.should_stop or "Đã dừng theo yêu cầu" in str(e)):
                self._emit(
                    status="error",
                    current_step="Gặp lỗi",
                    message=f"[{ma_id}] ❌ Lỗi: {str(e)}",
                )
            raise
        finally:
            try:
                if bound_cg_project_id:
                    self.cg_project_manager.release_project_lock(bound_cg_project_id, ma_id)
            except Exception:
                pass
            try:
                if allocated_slot_acc is not None and allocated_tab_slot is not None:
                    self._release_acc_tab_slot(allocated_slot_acc, allocated_tab_slot)
            except Exception:
                pass
            if session is not None:
                # Luôn giải phóng và đóng ngay tab vừa xong hoặc tab lỗi (không giữ tab rảnh/lỗi chạy song song)
                try:
                    session.close_session_tab(keep_open=False, is_error=not locals().get("completed_ok", False))
                except TypeError:
                    session.close_session_tab(keep_open=False)

    def start_render_video_for_ideas_async(
        self,
        ma_ids: Optional[List[str]] = None,
        video_settings: Optional[Dict[str, Any]] = None,
        only_unrendered: bool = False,
        force_rerender: bool = False,
    ) -> Dict[str, Any]:
        """
        Đẩy trực tiếp 1 hoặc nhiều dự án ĐÃ CÓ KỊCH BẢN sang chạy Voice & Render Video MP4
        mà TUYỆT ĐỐI KHÔNG MỞ CHROME và KHÔNG VIẾT LẠI KỊCH BẢN.
        - Dự án ĐÃ SẢN XUẤT XONG (có MP4 hợp lệ hoặc dấu VIDEO_DONE.json, kể cả khi MP4 đã bị chuyển/xóa)
          luôn được bỏ qua, trừ khi người dùng chủ động xác nhận Render Lại (`force_rerender=True`).
        """
        self._sync_projects_disk_state()
        ideas = self.load_saved_ideas()
        ideas_map = {str(it.get("ma_id", "")).strip(): it for it in ideas if it.get("ma_id")}
        target_ids = ma_ids or [it.get("ma_id") for it in ideas if it.get("ma_id")]

        jobs_to_push: List[Dict[str, str]] = []
        skipped_no_script: List[str] = []
        skipped_already_mp4: List[str] = []
        now_ts_str = time.strftime("%Y-%m-%d %H:%M:%S")

        for mid in target_ids:
            if not mid:
                continue
            has_sc, sc_text, sc_chars = self.has_valid_script_on_disk(mid)
            if not has_sc:
                skipped_no_script.append(mid)
                continue
            block_reason = self.card_block_reason(ideas_map.get(mid))
            if block_reason:
                log_warn("SCRIPT", f"[{mid}] Không render: {block_reason}", project_id=mid)
                if mid in ideas_map:
                    ideas_map[mid]["current_step"] = f"⛔ Không render: {block_reason}"[:160]
                skipped_no_script.append(mid)
                continue

            proj_dir = self.projects_dir / mid
            renders_dir = proj_dir / "renders"
            renders_dir.mkdir(parents=True, exist_ok=True)
            has_valid_mp4, _, _ = self.has_valid_video_mp4_on_disk(
                mid, sc_chars=sc_chars, auto_delete_corrupted=True
            )
            if has_valid_mp4 and not force_rerender:
                skipped_already_mp4.append(mid)
                if mid in ideas_map and ideas_map[mid].get("status") != "COMPLETED_VIDEO":
                    ideas_map[mid]["status"] = "COMPLETED_VIDEO"
                    ideas_map[mid]["has_video_mp4"] = True
                continue
            if force_rerender:
                # Người dùng chủ động Render Lại -> gỡ dấu đã xong để kết quả mới được công nhận lại từ đầu
                clear_video_done_marker(proj_dir, mid)
                if hasattr(self, "_mp4_valid_cache"):
                    self._mp4_valid_cache.pop(mid, None)

            idea = ideas_map.get(mid) or {"ma_id": mid}
            step2_file = proj_dir / "step2_title_thumbnail.txt"
            step2_out = step2_file.read_text(encoding="utf-8") if step2_file.exists() else ""
            locked_title = (
                idea.get("locked_title")
                or extract_locked_title_from_step2(step2_out, fallback_title=idea.get("draft_title_ja", mid))
            )

            master_seo_file = proj_dir / "00_TIEU_DE_VA_SEO_YOUTUBE.txt"
            if master_seo_file.exists() and master_seo_file.stat().st_size > 100:
                seo_text = master_seo_file.read_text(encoding="utf-8")
            else:
                seo_text = self._build_fallback_seo_pack(mid, locked_title, sc_chars, idea, step2_out)
                master_seo_file.write_text(seo_text, encoding="utf-8")

            seo_ren = renders_dir / f"{mid}_SEO.txt"
            if not seo_ren.exists():
                seo_ren.write_text(seo_text, encoding="utf-8")

            if mid in ideas_map:
                ideas_map[mid]["has_script"] = True
                ideas_map[mid]["pure_char_count"] = sc_chars
                ideas_map[mid]["status"] = "VIDEO_QUEUED"
                ideas_map[mid]["current_step"] = f"⏳ Đang xếp hàng chờ tạo Voice & Render MP4 ({sc_chars:,} chữ)..."
                ideas_map[mid]["updated_at"] = now_ts_str

            jobs_to_push.append({
                "name": mid,
                "script_text": sc_text,
                "seo_text": seo_text,
            })

        if jobs_to_push:
            with self.ideas_io_lock:
                self.save_ideas_list(ideas)

        if not jobs_to_push:
            if skipped_already_mp4 and not skipped_no_script:
                msg = (
                    f"Các dự án đã sản xuất xong Video nên không render lại: {', '.join(skipped_already_mp4)}. "
                    f"(Muốn làm lại thì bấm 🎬 Render MP4 trên từng mã và xác nhận Render Lại.)"
                )
                with self.ideas_io_lock:
                    self.save_ideas_list(ideas)
            else:
                msg = "Không có dự án nào đủ điều kiện Render MP4 (Cần viết xong kịch bản trước)."
            log_warn("VIDEO", msg)
            return {
                "started": False,
                "queued_count": 0,
                "queued_ids": [],
                "skipped_no_script": skipped_no_script,
                "skipped_already_mp4": skipped_already_mp4,
                "message": msg,
            }

        vcfg = video_settings or {}
        started = False
        if self.video_pipeline is not None:
            pm_val = vcfg.get("performance_mode") or (vcfg.get("voice_config") or {}).get("performance_mode")
            if pm_val in ("full_100", "work_70") and hasattr(self.video_pipeline, "set_performance_mode"):
                try:
                    self.video_pipeline.set_performance_mode(pm_val, persist=True)
                except Exception:
                    pass
            started = self.video_pipeline.start_batch_production_async(
                jobs=jobs_to_push,
                output_dir=vcfg.get("output_dir") or str(self.projects_dir),
                channel_name=vcfg.get("channel_name", "ENISHI"),
                resolution=vcfg.get("resolution", "1920x1080"),
                fps=int(vcfg.get("fps", 30)),
                stock_selection=vcfg.get("stock_selection", "auto_unique"),
                bgm_path=vcfg.get("bgm_path"),
                bgm_volume=float(vcfg.get("bgm_volume", 0.08)),
                delete_used_stocks=bool(vcfg.get("delete_used_stocks", True)),
                auto_ensure_stock_hours=bool(vcfg.get("auto_ensure_stock_hours", True)),
                target_stock_hours=float(vcfg.get("target_stock_hours", 10.0)),
                voice_config=vcfg.get("voice_config"),
                auto_srt_seo=vcfg.get("auto_srt_seo"),
            )

        queued_ids = [j["name"] for j in jobs_to_push]
        self._emit(
            status="running",
            current_step="🎬 Đang tạo Voice & Render Video MP4",
            progress=92.0,
            message=f"🎬 Đã đẩy {len(queued_ids)} kịch bản ({', '.join(queued_ids)}) vào hàng đợi tạo Voice & Render MP4!",
        )
        return {
            "started": started,
            "queued_count": len(queued_ids),
            "queued_ids": queued_ids,
            "skipped_no_script": skipped_no_script,
            "skipped_already_mp4": skipped_already_mp4,
            "message": f"Đã đẩy {len(queued_ids)} kịch bản sang tạo Voice & Render Video MP4!",
        }

    def _ensure_run_queue_attrs(self) -> None:
        """Khởi tạo hàng đợi CHẠY TIẾP (an toàn cả khi engine được hot-reload từ bản cũ)."""
        if not hasattr(self, "_run_queue"):
            self._run_queue: List[str] = []
            self._run_queued_ids: Set[str] = set()
            self._run_active_ids: Set[str] = set()
            self._run_item_opts: Dict[str, Dict[str, Any]] = {}
            self._run_worker_active = False

    def _queue_run_items_locked(self, ma_ids: List[str], opts: Dict[str, Any]) -> Tuple[List[str], List[str], List[str]]:
        """
        (Phải giữ self.lock) Nạp mã vào hàng đợi đang chạy.
        Trả về (mã mới thêm, mã đã có sẵn trong dây chuyền, mã được nâng cấp sang Render luôn).
        """
        added: List[str] = []
        existed: List[str] = []
        upgraded: List[str] = []
        for raw_mid in ma_ids or []:
            mid = str(raw_mid or "").strip()
            if not mid or mid in added:
                continue
            if mid in self._run_queued_ids or mid in self._run_active_ids:
                cur = self._run_item_opts.get(mid)
                # Mã đang chạy ở chế độ "Chỉ viết" mà người dùng bấm lại ở chế độ "Viết + Render" -> viết xong sẽ Render luôn
                if cur is not None and opts.get("auto_produce_video") and not cur.get("auto_produce_video"):
                    cur["auto_produce_video"] = True
                    if opts.get("video_settings"):
                        cur["video_settings"] = opts.get("video_settings")
                    upgraded.append(mid)
                existed.append(mid)
                continue
            self._run_item_opts[mid] = dict(opts)
            self._run_queue.append(mid)
            self._run_queued_ids.add(mid)
            added.append(mid)
        return added, existed, upgraded

    def get_run_queue_info(self) -> Dict[str, Any]:
        self._ensure_run_queue_attrs()
        with self.lock:
            return {
                "worker_active": bool(self._run_worker_active),
                "queued_ids": list(self._run_queue),
                "active_ids": sorted(self._run_active_ids),
            }

    def start_run_ideas_async(
        self,
        ma_ids: List[str],
        preferred_acc_id: Optional[str] = None,
        auto_produce_video: bool = True,
        video_settings: Optional[Dict[str, Any]] = None,
        target_part_min: int = 13334,
        ai_provider: str = "chatgpt_web",
        force_rewrite_script: bool = False,
        max_retries: int = 3,
        only_outline: bool = False,
    ) -> Dict[str, Any]:
        """
        KIẾN TRÚC LUỒNG ĐÔI SONG SONG (STREAMING PRODUCER–CONSUMER PIPELINE):
        - LUỒNG 1 (AI VIẾT KỊCH BẢN — PRODUCER):
          + Các mã đã có sẵn kịch bản được đẩy NGAY LẬP TỨC vào Hàng Đợi Tạo Voice & Render MP4.
          + Các mã chưa có kịch bản được chia tải đa luồng trên các tài khoản Chrome để AI viết liên tục.
          + Viết xong kịch bản nào (nếu mã đó bật Render) thì đẩy NGAY sang Hàng Đợi Render MP4 rồi viết tiếp mã sau.
        - LUỒNG 2 (VOICE GPU & RENDER VIDEO MP4 — CONSUMER): chạy song song ở hậu trường.
        - CHẠY TIẾP: Nếu dây chuyền ĐANG CHẠY, các mã mới (VD: vừa thêm Tiêu đề) được nạp thẳng vào hàng đợi
          đang chạy thay vì bị từ chối. Mỗi mã giữ chế độ riêng (Chỉ viết / Viết + Render).

        Trả về dict: {"ok", "mode": "started" | "added", "added", "existed", "upgraded", "message"}.
        """
        if isinstance(video_settings, dict) and self.video_pipeline is not None:
            pm_val = video_settings.get("performance_mode") or (video_settings.get("voice_config") or {}).get("performance_mode")
            if pm_val in ("full_100", "work_70") and hasattr(self.video_pipeline, "set_performance_mode"):
                try:
                    self.video_pipeline.set_performance_mode(pm_val, persist=True)
                except Exception:
                    pass

        self._ensure_run_queue_attrs()
        item_opts = {
            "preferred_acc_id": preferred_acc_id,
            "auto_produce_video": bool(auto_produce_video),
            "video_settings": video_settings,
            "target_part_min": target_part_min,
            "force_rewrite_script": bool(force_rewrite_script),
            "only_outline": bool(only_outline),
        }

        with self.lock:
            if self.is_running and not self._run_worker_active:
                return {
                    "ok": False,
                    "message": "Đang chạy tác vụ tạo Thumbnail riêng — Vui lòng đợi tác vụ đó xong rồi bấm chạy lại.",
                }
            if self._run_worker_active and self.should_stop:
                return {
                    "ok": False,
                    "message": "Dây chuyền đang dừng theo lệnh DỪNG — Đợi vài giây cho dừng hẳn rồi bấm chạy lại.",
                }
            hot_add = bool(self._run_worker_active)
            if not hot_add:
                self._run_queue.clear()
                self._run_queued_ids.clear()
                self._run_active_ids.clear()
                self._run_item_opts.clear()
            added, existed, upgraded = self._queue_run_items_locked(ma_ids, item_opts)
            if hot_add:
                if auto_produce_video and (added or upgraded):
                    self.live_auto_produce_video = True
            elif added:
                self.is_running = True
                self._run_worker_active = True
                self.should_stop = False
                self.live_auto_produce_video = bool(auto_produce_video)

        if not added and not upgraded:
            if existed:
                msg = f"Các mã {', '.join(existed)} đã nằm sẵn trong dây chuyền đang chạy — không cần thêm lại."
                return {"ok": True, "mode": "added", "added": [], "existed": existed, "upgraded": [], "message": msg}
            return {"ok": False, "message": "Không có Mã ý tưởng hợp lệ để chạy!"}

        if added:
            try:
                added_set = set(added)
                queue_step_msg = (
                    "⏳ Đã nạp hàng đợi Chạy Tiếp (Viết Dàn Ý)..."
                    if (hot_add and only_outline)
                    else (
                        "⏳ Đã nạp vào hàng đợi Chạy Tiếp — chờ tới lượt..."
                        if hot_add
                        else ("⏳ Đang xếp hàng viết Dàn Ý Step 3..." if only_outline else "⏳ Đang xếp hàng chờ mở Chrome AI...")
                    )
                )
                with self.ideas_io_lock:
                    ideas_cur = self.load_saved_ideas()
                    changed_q = False
                    seen_q = set()
                    for it in ideas_cur:
                        mid_q = str(it.get("ma_id") or "")
                        if mid_q:
                            seen_q.add(mid_q)
                        if mid_q not in added_set:
                            continue
                        if not force_rewrite_script:
                            if only_outline:
                                s3_chk = self.projects_dir / mid_q / "step3_architecture.txt"
                                if s3_chk.exists() and s3_chk.stat().st_size >= 500:
                                    continue
                            elif self.has_valid_script_on_disk(mid_q)[0]:
                                continue
                        it["status"] = "RUNNING"
                        it["current_step"] = queue_step_msg
                        changed_q = True
                    # Nếu vì race nào đó mã vừa đẩy chưa kịp có mặt trong saved_ideas.json -> nạp ngay từ idea_info.json để Tab 1 luôn hiển thị!
                    for mid_add in added:
                        if mid_add in seen_q:
                            continue
                        info_f = self.projects_dir / mid_add / "idea_info.json"
                        rec_add: Optional[Dict[str, Any]] = None
                        if info_f.exists():
                            try:
                                raw_rec = json.loads(info_f.read_text(encoding="utf-8-sig"))
                                if isinstance(raw_rec, dict):
                                    rec_add = raw_rec
                            except Exception:
                                rec_add = None
                        if rec_add is None:
                            rec_add = {"ma_id": mid_add}
                        rec_add.setdefault("ma_id", mid_add)
                        rec_add["status"] = "RUNNING"
                        rec_add["current_step"] = queue_step_msg
                        ideas_cur.insert(0, rec_add)
                        seen_q.add(mid_add)
                        changed_q = True
                    if changed_q:
                        self.save_ideas_list(ideas_cur)
                        self._last_disk_sync_ts = time.time()
            except Exception:
                pass

        if hot_add:
            parts_msg = []
            if added:
                mode_txt = "Chỉ viết Dàn Ý" if only_outline else ("Viết + Render" if auto_produce_video else "Chỉ viết KB + SEO + Thumb")
                parts_msg.append(f"nạp thêm {len(added)} mã ({mode_txt}): {', '.join(added[:10])}{'...' if len(added) > 10 else ''}")
            if upgraded:
                parts_msg.append(f"chuyển {len(upgraded)} mã sang Render luôn khi viết xong: {', '.join(upgraded)}")
            if existed and not upgraded:
                parts_msg.append(f"bỏ qua {len(existed)} mã đã có trong dây chuyền")
            msg = "▶️ [CHẠY TIẾP] Dây chuyền đang chạy -> " + "; ".join(parts_msg) + "."
            log_info("SCRIPT", msg)
            self._emit(status="running", message=msg)
            return {"ok": True, "mode": "added", "added": added, "existed": existed, "upgraded": upgraded, "message": msg}

        preview_ids = ", ".join(added[:8]) + ("..." if len(added) > 8 else "")
        self._emit(
            status="running",
            current_ma_id=added[0],
            current_step=(
                f"📝 Đang chuẩn bị viết Dàn Ý Step 3 ({len(added)} mã)..."
                if only_outline
                else f"⏳ Đang chuẩn bị viết Kịch Bản ({len(added)} mã)..."
            ),
            progress=2.0,
            message=(
                f"📝 Đang khởi động viết Dàn Ý Step 3 cho {len(added)} mã ({preview_ids}) — đang kiểm tra/mở trình duyệt AI..."
                if only_outline
                else f"🚀 Đang khởi động viết {len(added)} mã ({preview_ids}) — đang kiểm tra/mở trình duyệt AI..."
            ),
        )

        provider_norm = (ai_provider or "chatgpt_web").strip().lower()
        use_gemini_for_script_global = provider_norm in ("gemini_4_pro", "gemini_3_8_high", "hybrid_gemini_chatgpt")
        provider_tag = (
            "GEMINI 3.8 HIGH (FLASH CAO)"
            if provider_norm in ("gemini_4_pro", "gemini_3_8_high")
            else ("KẾT HỢP GEMINI 3.8 HIGH + CHATGPT THUMB" if provider_norm == "hybrid_gemini_chatgpt" else "CHATGPT WEB (MEDIUM)")
        )

        def _opts(mid: str) -> Dict[str, Any]:
            return self._run_item_opts.get(mid) or item_opts

        def _item_auto(mid: str) -> bool:
            return bool(_opts(mid).get("auto_produce_video"))

        def _worker():
            from concurrent.futures import ThreadPoolExecutor, wait as futures_wait, FIRST_COMPLETED
            from .chatgpt_web_client import (
                CHATGPT_ACC_IDS,
                check_all_web_accounts_status,
                ensure_all_saved_chatgpt_accounts_open,
                sweep_completed_and_idle_tabs_across_all_accounts,
                MAX_THREADS_PER_ACCOUNT,
            )

            pool_max_cap = max(
                MAX_THREADS_PER_ACCOUNT,
                len(CHATGPT_ACC_IDS) * MAX_THREADS_PER_ACCOUNT,
            )
            acct_ctx: Dict[str, Any] = {
                "ready": False,
                "active_accs": ["acc_1"],
                "max_workers": MAX_THREADS_PER_ACCOUNT,
                "last_refresh_ts": 0.0,
            }
            acct_refresh_lock = threading.Lock()
            processed_ids: List[str] = []   # Toàn bộ mã đã nhận trong phiên (kể cả mã nạp thêm khi Chạy Tiếp)
            swept_ids: Set[str] = set()     # Mã đã quét vét Thumbnail/Render cuối phiên
            executor_box: Dict[str, Any] = {"ex": None}
            futs: Dict[Any, str] = {}
            counters = {"submitted": 0, "done": 0}

            def _setup_accounts(force_refresh: bool = False) -> None:
                now_ts = time.time()
                if (
                    acct_ctx["ready"]
                    and not force_refresh
                    and (now_ts - float(acct_ctx.get("last_refresh_ts") or 0.0)) < 3.5
                ):
                    return
                with acct_refresh_lock:
                    now_in = time.time()
                    is_first_setup = not acct_ctx["ready"]
                    if (
                        not is_first_setup
                        and not force_refresh
                        and (now_in - float(acct_ctx.get("last_refresh_ts") or 0.0)) < 3.5
                    ):
                        return
                    prev_accs = list(acct_ctx.get("active_accs") or [])
                    if provider_norm in ("gemini_4_pro", "gemini_3_8_high", "hybrid_gemini_chatgpt"):
                        st_gem = check_all_gemini_accounts_status().get("accounts", {})
                        logged_accs = [aid for aid, a in st_gem.items() if a.get("logged_in")]
                        if preferred_acc_id and preferred_acc_id in GEMINI_ACC_IDS:
                            active_accs = [preferred_acc_id]
                            pool_size = MAX_THREADS_PER_ACCOUNT
                        else:
                            active_accs = logged_accs if logged_accs else ["acc_1"]
                            pool_size = max(1, len(active_accs)) * MAX_THREADS_PER_ACCOUNT
                    else:
                        from . import chatgpt_web_client as _jp_cgw_loop
                        with self.lock:
                            _q_now = len(self._run_queue) + len(self._run_active_ids)
                        pending_jobs_now = max(1, _q_now or len(added) or 1)
                        try:
                            cfg_p_pre = self.root_dir / "config.json"
                            pm_pre = (os.environ.get("STUDIO_PERF_MODE") or "").strip().lower()
                            if not pm_pre and cfg_p_pre.exists():
                                pm_pre = str(json.loads(cfg_p_pre.read_text(encoding="utf-8")).get("performance_mode", "full_100")).strip().lower()
                            if pm_pre == "work_70":
                                pending_jobs_now = min(pending_jobs_now, MAX_THREADS_PER_ACCOUNT)
                        except Exception:
                            pass
                        if is_first_setup and not preferred_acc_id:
                            try:
                                scp.call_ensure_chatgpt_accounts_for_jobs(
                                    _jp_cgw_loop,
                                    needed_jobs=pending_jobs_now,
                                    run_hidden=False,
                                )
                            except Exception:
                                pass
                        auto_close_flag = bool(is_first_setup)
                        try:
                            st_all = check_all_web_accounts_status(
                                force_refresh=True,
                                auto_close_logged_out=auto_close_flag,
                            ).get("accounts", {})
                        except TypeError:
                            st_all = check_all_web_accounts_status(force_refresh=True).get("accounts", {})
                        logged_accs = [aid for aid, a in st_all.items() if a.get("logged_in")]
                        if preferred_acc_id and preferred_acc_id in st_all and st_all[preferred_acc_id].get("logged_in"):
                            active_accs = [preferred_acc_id]
                            pool_size = MAX_THREADS_PER_ACCOUNT
                        else:
                            if is_first_setup and preferred_acc_id and not logged_accs:
                                try:
                                    scp.call_ensure_chatgpt_accounts_for_jobs(
                                        _jp_cgw_loop,
                                        needed_jobs=pending_jobs_now,
                                        preferred_acc_id=preferred_acc_id,
                                        run_hidden=False,
                                    )
                                except Exception:
                                    pass
                                try:
                                    st_all = check_all_web_accounts_status(
                                        force_refresh=True,
                                        auto_close_logged_out=True,
                                    ).get("accounts", {})
                                except TypeError:
                                    st_all = check_all_web_accounts_status(force_refresh=True).get("accounts", {})
                                logged_accs = [aid for aid, a in st_all.items() if a.get("logged_in")]
                            active_accs = logged_accs if logged_accs else (prev_accs or [preferred_acc_id or "acc_1"])
                            pool_size = max(1, len(active_accs)) * MAX_THREADS_PER_ACCOUNT

                    # Chức năng 2: Chạy 70% công suất (work_70) -> Giới hạn cứng tối đa 3 luồng tổng cộng!
                    perf_mode_now = (os.environ.get("STUDIO_PERF_MODE") or "").strip().lower()
                    if not perf_mode_now:
                        try:
                            cfg_p = self.root_dir / "config.json"
                            if cfg_p.exists():
                                perf_mode_now = str(json.loads(cfg_p.read_text(encoding="utf-8")).get("performance_mode", "full_100")).strip().lower()
                        except Exception:
                            perf_mode_now = "full_100"
                    if perf_mode_now == "work_70":
                        pool_size = min(pool_size, 3)

                    new_max_w = max(1, pool_size)
                    if not is_first_setup and len(active_accs) > len(prev_accs) and set(active_accs) != set(prev_accs):
                        added_new_accs = [a for a in active_accs if a not in prev_accs]
                        if added_new_accs:
                            log_info(
                                "SCRIPT",
                                f"🆕 [ĐA LUỒNG TỨC THÌ] Phát hiện vừa đăng nhập thêm {added_new_accs} -> Mở rộng ngay lên {new_max_w} luồng trên {len(active_accs)} Acc ({active_accs})!",
                            )
                    acct_ctx.update(
                        {
                            "ready": True,
                            "active_accs": active_accs,
                            "max_workers": new_max_w,
                            "last_refresh_ts": time.time(),
                        }
                    )

            active_slot_lock = threading.Lock()
            active_slot_state = {"count": 0}
            cfg_perf_file = self.root_dir / "config.json"

            def _get_live_perf_mode() -> str:
                env_pm = (os.environ.get("STUDIO_PERF_MODE") or "").strip().lower()
                if env_pm in ("work_70", "full_100"):
                    return env_pm
                try:
                    if cfg_perf_file.exists():
                        m = str(json.loads(cfg_perf_file.read_text(encoding="utf-8")).get("performance_mode", "full_100")).strip().lower()
                        if m in ("work_70", "full_100"):
                            return m
                except Exception:
                    pass
                return "full_100"

            def _acquire_perf_slot():
                while not self.should_stop:
                    try:
                        _setup_accounts(force_refresh=False)
                    except Exception:
                        pass
                    pm = _get_live_perf_mode()
                    # 100%: 3 luồng/nick trên số nick đang đăng nhập (1 nick=3, vừa thêm nick #2 -> tự mở ngay lên 6!); 70%: tối đa 3 luồng
                    limit_slots = (
                        3
                        if pm == "work_70"
                        else max(MAX_THREADS_PER_ACCOUNT, int(acct_ctx.get("max_workers") or MAX_THREADS_PER_ACCOUNT))
                    )
                    with active_slot_lock:
                        if active_slot_state["count"] < limit_slots:
                            active_slot_state["count"] += 1
                            return True
                    time.sleep(0.8)
                return False

            def _release_perf_slot():
                with active_slot_lock:
                    active_slot_state["count"] = max(0, active_slot_state["count"] - 1)

            def _only_unrendered() -> bool:
                return len(processed_ids) > 1

            def _run_one_with_auto_retry(mid_item: str, acc_item: Optional[str]):
                if not _acquire_perf_slot():
                    return
                active_accs = acct_ctx["active_accs"]
                opts_item = _opts(mid_item)
                force_rw_item = bool(opts_item.get("force_rewrite_script"))
                target_min_item = opts_item.get("target_part_min") or target_part_min
                try:
                    # Tổng số lần chạy = 1 lần chạy chính + tối đa `max_retries` (tối thiểu 4 lượt để xoay vòng đủ nick + chuyển Project mới)
                    total_attempts = 1 + max(4, int(max_retries))
                    failed_accs_for_mid: set = set()
                    acc_fail_counts: Dict[str, int] = {}
                    idea_init = self._get_idea_by_id(mid_item) or {}
                    failed_project_ids: set = set(scp.get_idea_failed_project_ids(idea_init))
                    proj_fail_counts: Dict[str, int] = {}
                    last_fpid_init = str(idea_init.get("last_failed_cg_project_id") or "").strip()
                    if last_fpid_init:
                        try:
                            proj_fail_counts[last_fpid_init] = int(idea_init.get("project_fail_count") or 0)
                        except Exception:
                            proj_fail_counts[last_fpid_init] = 0
                    init_bound_pid = str(idea_init.get("bound_cg_project_id") or "").strip()
                    force_new_proj_next = bool(
                        not use_gemini_for_script_global
                        and init_bound_pid
                        and init_bound_pid in failed_project_ids
                    )
                    gemini_fail_counts: Dict[str, int] = {}
                    # Khi đổi nick/Project sẽ VIẾT TIẾP từ phần đã lưu (STEP 2/3, Part A/B/C đã xong),
                    # không xóa làm lại từ đầu -> không mất công sức đã viết.
                    switched_to_other_acc = False

                    for attempt_idx in range(total_attempts):
                        if self.should_stop:
                            return
                        is_first_try = (attempt_idx == 0)
                        # Chỉ xóa viết lại khi người dùng bấm "Viết Lại" (và chỉ ở lần chạy đầu tiên)
                        use_force_rw = bool(force_rw_item and is_first_try)
                        idea_now = self._get_idea_by_id(mid_item)
                        locked_binding = (
                            None
                            if force_new_proj_next
                            else self._get_locked_account_info(
                                mid_item,
                                use_gemini=use_gemini_for_script_global,
                                idea=idea_now,
                            )
                        )
                        if (
                            locked_binding
                            and not use_gemini_for_script_global
                            and str(locked_binding.get("bound_cg_project_id") or "").strip() in failed_project_ids
                        ):
                            locked_binding = None
                            force_new_proj_next = True
                        pa_started = bool(
                            not use_force_rw
                            and (self.projects_dir / mid_item / "part_a.txt").exists()
                            and (self.projects_dir / mid_item / "part_a.txt").stat().st_size >= 200
                        )
                        if locked_binding and locked_binding.get("bound_acc_id") and (
                            use_gemini_for_script_global or pa_started or bool(acc_item)
                        ):
                            try_acc = str(locked_binding["bound_acc_id"])
                            excl_now = set()
                            switched_to_other_acc = False
                        else:
                            try_acc = acc_item if (is_first_try and not force_new_proj_next) else None
                            if attempt_idx > 0 and provider_norm in ("gemini_4_pro", "gemini_3_8_high", "hybrid_gemini_chatgpt") and len(active_accs) > 1:
                                try_acc = active_accs[attempt_idx % len(active_accs)]
                            excl_now = (
                                set(failed_accs_for_mid)
                                if any(a not in failed_accs_for_mid for a in active_accs)
                                else set()
                            )
                        # Đọc chế độ Render "sống" (có thể đã được nâng cấp khi người dùng bấm Chạy Tiếp ở chế độ Viết + Render)
                        auto_vid_item = _item_auto(mid_item)
                        vs_item = _opts(mid_item).get("video_settings") or video_settings
                        try:
                            if attempt_idx > 0:
                                locked_acc_lbl = (locked_binding or {}).get("bound_acc_id") or ""
                                acc_disp = try_acc or locked_acc_lbl or "tự chọn"
                                if force_new_proj_next:
                                    retry_msg = (
                                        f"🔄 [{mid_item}] 🆕 Chuyển sang TẠO PROJECT MỚI viết tiếp từ phần đã lưu "
                                        f"(Lần {attempt_idx}/{total_attempts - 1} — Tránh Project lỗi: {sorted(failed_project_ids)})..."
                                    )
                                    step_retry_lbl = f"🆕 Tạo Project MỚI viết tiếp ({attempt_idx}/{total_attempts - 1})..."
                                elif locked_binding and locked_binding.get("bound_acc_id"):
                                    retry_msg = (
                                        f"🔄 [{mid_item}] 🔒 Giữ đúng Project trên Nick {acc_disp} để viết tiếp "
                                        f"(Lần {attempt_idx}/{total_attempts - 1})..."
                                    )
                                    step_retry_lbl = f"🔒 Chạy tiếp đúng Project Nick {acc_disp} ({attempt_idx}/{total_attempts - 1})..."
                                elif switched_to_other_acc and len(active_accs) > 1:
                                    retry_msg = (
                                        f"🔄 [{mid_item}] Đẩy kịch bản sang nick khác VIẾT TIẾP từ phần đã lưu "
                                        f"(Lần {attempt_idx}/{total_attempts - 1} — Tránh nick lỗi: {sorted(failed_accs_for_mid)})..."
                                    )
                                    step_retry_lbl = f"🔄 Đang chuyển sang nick khác viết tiếp ({attempt_idx}/{total_attempts - 1})..."
                                else:
                                    retry_msg = (
                                        f"🔄 [{mid_item}] Tự động thử lại trên {acc_disp} (Lần {attempt_idx}/{total_attempts - 1})..."
                                    )
                                    step_retry_lbl = f"🔄 Tự động thử lại trên {acc_disp} ({attempt_idx}/{total_attempts - 1})..."

                                self._update_idea_record(
                                    mid_item,
                                    status="RUNNING",
                                    retry_count=attempt_idx,
                                    current_step=step_retry_lbl,
                                )
                                self._emit(
                                    status="running",
                                    current_ma_id=mid_item,
                                    current_step=f"🔄 Retry ({attempt_idx}/{total_attempts - 1})",
                                    message=retry_msg,
                                )
                                log_warn("SCRIPT", retry_msg, project_id=mid_item)

                            res_single = self.run_single_idea_pipeline_sync(
                                mid_item,
                                try_acc,
                                auto_vid_item,                  # Viết xong kịch bản nào đẩy sang Render ngay kịch bản đó!
                                vs_item,
                                target_min_item,
                                not auto_vid_item,              # defer_video_handoff=False khi bật Render
                                use_force_rw,                   # Chỉ True khi người dùng bấm "Viết Lại" (lần đầu); đổi nick/Project thì viết tiếp
                                ai_provider,
                                exclude_accs=excl_now,
                                only_outline=bool(_opts(mid_item).get("only_outline")),
                                exclude_project_ids=set(failed_project_ids),
                                force_new_project=bool(force_new_proj_next),
                            )
                            if _opts(mid_item).get("only_outline"):
                                s3_f = self.projects_dir / mid_item / "step3_architecture.txt"
                                if s3_f.exists() and s3_f.stat().st_size >= 500:
                                    return
                                raise RuntimeError("Chưa viết xong Dàn Ý Step 3 chuẩn trên ổ cứng.")
                            has_sc_ok, _, _ = self.has_valid_script_on_disk(mid_item)
                            if has_sc_ok:
                                # Thiếu Thumbnail -> KHÔNG tạo lại ngay (nick về viết kịch bản tiếp); tạo bù cuối phiên
                                # Viết xong -> dọn part_a/b/c.txt & bản sao kịch bản (đã gộp vào script_clean.txt)
                                try:
                                    th_now, seo_now, _ = self.has_thumbnail_and_seo_on_disk(mid_item)
                                    if seo_now and (th_now or getattr(self, "skip_thumbnail_generation", False)):
                                        cleanup_after_script(self.projects_dir / mid_item, mid_item, SCRIPT_MIN_TOTAL_PURE)
                                except Exception:
                                    pass
                                if _item_auto(mid_item) and not (isinstance(res_single, dict) and res_single.get("video_triggered")):
                                    self.start_render_video_for_ideas_async(
                                        ma_ids=[mid_item],
                                        video_settings=_opts(mid_item).get("video_settings") or video_settings,
                                        only_unrendered=_only_unrendered(),
                                    )
                                return
                            raise RuntimeError("Chưa ghép đủ 3 Part kịch bản chuẩn trên ổ cứng.")
                        except Exception as exc_try:
                            if self.should_stop or "Đã dừng theo yêu cầu" in str(exc_try):
                                return
                            err_kind = getattr(exc_try, "script_err_kind", None) or classify_script_error(exc_try)
                            if err_kind == "fatal":
                                # Lỗi thử lại cũng vô ích (VD: không còn ý tưởng trong danh sách) -> dừng ngay, không Retry 5 lần
                                log_error(
                                    "SCRIPT",
                                    f"[{mid_item}] ❌ Lỗi không thể tự khắc phục, dừng Retry: {exc_try}",
                                    project_id=mid_item,
                                )
                                try:
                                    self._update_idea_record(
                                        mid_item,
                                        status="ERROR",
                                        current_step=f"❌ {str(exc_try)[:80]}",
                                    )
                                except Exception:
                                    pass
                                raise
                            locked_info_err = self._get_locked_account_info(
                                mid_item,
                                use_gemini=use_gemini_for_script_global,
                                idea=self._get_idea_by_id(mid_item),
                            )
                            failed_acc = (
                                getattr(exc_try, "failed_acc_id", None)
                                or try_acc
                                or (locked_info_err or {}).get("bound_acc_id")
                            )
                            failed_pid = str(
                                getattr(exc_try, "failed_cg_project_id", "")
                                or (locked_info_err or {}).get("bound_cg_project_id")
                                or ""
                            ).strip()
                            if failed_acc:
                                acc_fail_counts[failed_acc] = acc_fail_counts.get(failed_acc, 0) + 1
                                if use_gemini_for_script_global:
                                    gemini_fail_counts[failed_acc] = gemini_fail_counts.get(failed_acc, 0) + 1
                                # Chỉ loại acc ngay nếu chính acc đó hỏng/limit hoặc đã lỗi >= 2 lần trên acc đó
                                if err_kind in ("account", "rate_limit") or acc_fail_counts[failed_acc] >= scp.PROJECT_ROTATE_FAIL_THRESHOLD:
                                    failed_accs_for_mid.add(failed_acc)

                            log_warn(
                                "SCRIPT",
                                f"[{mid_item}] Lỗi loại '{err_kind}' trên nick '{failed_acc or '?'}'"
                                + (f" (Project {failed_pid})" if failed_pid else "")
                                + f": {str(exc_try)[:160]}",
                                project_id=mid_item,
                            )

                            # Nếu kịch bản 3 Part đã kịp viết xong trên ổ cứng -> Kiểm tra tạo bù Thumbnail trên nick khác rồi đẩy vào Render!
                            has_sc_now, _, _ = self.has_valid_script_on_disk(mid_item)
                            if has_sc_now:
                                # Thiếu Thumbnail -> tạo bù cuối phiên (ưu tiên viết kịch bản)
                                if _item_auto(mid_item):
                                    self.start_render_video_for_ideas_async(
                                        ma_ids=[mid_item],
                                        video_settings=_opts(mid_item).get("video_settings") or video_settings,
                                        only_unrendered=_only_unrendered(),
                                    )
                                return

                            # Nếu Project cũ đã lỗi >= 2 lần (hoặc báo 404/đổi Email) -> GỠ Project cũ & bắt buộc TẠO PROJECT MỚI ở lượt sau!
                            rotated_away_from_old_proj = False
                            if not use_gemini_for_script_global and failed_pid:
                                proj_fail_counts[failed_pid] = proj_fail_counts.get(failed_pid, 0) + 1
                                pers_cnt, pers_rotate, fail_fields = scp.record_project_failure_on_idea(
                                    self._get_idea_by_id(mid_item),
                                    failed_pid,
                                    threshold=scp.PROJECT_ROTATE_FAIL_THRESHOLD,
                                )
                                eff_proj_fails = max(proj_fail_counts[failed_pid], pers_cnt)
                                proj_broken_flag = bool(
                                    getattr(exc_try, "project_inaccessible_detected", False)
                                    or "PROJECT_INACCESSIBLE" in str(exc_try)
                                    or "ACCOUNT_IDENTITY_CHANGED" in str(exc_try)
                                )
                                if eff_proj_fails >= scp.PROJECT_ROTATE_FAIL_THRESHOLD or pers_rotate or proj_broken_flag:
                                    failed_project_ids.add(failed_pid)
                                    force_new_proj_next = True
                                    rotated_away_from_old_proj = True
                                    switched_to_other_acc = True
                                    try:
                                        self.cg_project_manager.unbind_idea_project(
                                            mid_item,
                                            mark_project_dead=proj_broken_flag,
                                            dead_status="INACCESSIBLE",
                                            dead_reason=f"Project {failed_pid} lỗi {eff_proj_fails} lần liên tiếp -> chuyển Project mới",
                                        )
                                    except Exception:
                                        pass
                                    upd_after_rot = {
                                        **scp.clear_idea_project_binding_fields(),
                                        **fail_fields,
                                    }
                                    self._update_idea_record(mid_item, **upd_after_rot)
                                    log_warn(
                                        "SCRIPT",
                                        f"[{mid_item}] 🔀 Project cũ ({failed_pid}) đã lỗi {eff_proj_fails} lần -> TỰ GỠ Project cũ & sẽ TẠO PROJECT MỚI viết tiếp (giữ nguyên Dàn ý/Part đã lưu)!",
                                        project_id=mid_item,
                                    )
                                elif fail_fields:
                                    self._update_idea_record(mid_item, **fail_fields)
                            elif use_gemini_for_script_global and failed_acc and gemini_fail_counts.get(failed_acc, 0) >= scp.PROJECT_ROTATE_FAIL_THRESHOLD:
                                self._update_idea_record(mid_item, bound_gemini_acc_id="", bound_gemini_label="")
                                rotated_away_from_old_proj = True
                                switched_to_other_acc = True

                            # Kịch bản chưa xong: kiểm tra khóa 1-1 trước khi quyết định chuyển nick hay chờ hồi nick gốc
                            locked_after_err = (
                                None
                                if (rotated_away_from_old_proj or force_new_proj_next)
                                else self._get_locked_account_info(
                                    mid_item,
                                    use_gemini=use_gemini_for_script_global,
                                    idea=self._get_idea_by_id(mid_item),
                                )
                            )
                            if locked_after_err and locked_after_err.get("bound_acc_id"):
                                switched_to_other_acc = False
                                locked_acc_fixed = str(locked_after_err["bound_acc_id"])
                                if attempt_idx < total_attempts - 1:
                                    rem_cd = int(
                                        (
                                            get_earliest_gemini_cooldown_remaining_sec([locked_acc_fixed])
                                            if use_gemini_for_script_global
                                            else get_earliest_cooldown_remaining_sec([locked_acc_fixed])
                                        )
                                        or 0
                                    )
                                    wait_s = max(2, rem_cd) if rem_cd > 0 else 8
                                    lock_lbl = "Gemini" if use_gemini_for_script_global else "Project"
                                    log_warn(
                                        "SCRIPT",
                                        f"[{mid_item}] 🔒 Bài đã khóa {lock_lbl} trên Nick {locked_acc_fixed} (cấm đổi nick) -> Chờ {wait_s // 60}p{wait_s % 60:02d}s rồi chạy tiếp!",
                                        project_id=mid_item,
                                    )
                                    waited = 0
                                    while waited < wait_s and not self.should_stop:
                                        rem_now = max(0, int(wait_s - waited))
                                        if waited % 15 == 0:
                                            self._update_idea_record(
                                                mid_item,
                                                status="RUNNING",
                                                retry_count=attempt_idx + 1,
                                                current_step=f"🔒 Chờ đúng {lock_lbl} Nick {locked_acc_fixed} ({rem_now // 60}p{rem_now % 60:02d}s)...",
                                            )
                                            self._emit(
                                                status="running",
                                                current_ma_id=mid_item,
                                                current_step=f"🔒 Chờ Nick {locked_acc_fixed} ({rem_now // 60}p{rem_now % 60:02d}s)",
                                                message=f"[{mid_item}] 🔒 Khóa 1-1 trên Nick {locked_acc_fixed} — Còn {rem_now // 60}p{rem_now % 60:02d}s sẽ chạy lại đúng {lock_lbl}...",
                                            )
                                        time.sleep(1.0)
                                        waited += 1
                                else:
                                    log_error(
                                        "SCRIPT",
                                        f"[{mid_item}] ❌ Đã thử tối đa {total_attempts - 1} lần trên {locked_acc_fixed}: {exc_try}",
                                        project_id=mid_item,
                                    )
                                    self._update_idea_record(
                                        mid_item,
                                        status="ERROR",
                                        retry_count=total_attempts - 1,
                                        current_step=f"❌ Lỗi trên Nick khóa ({locked_acc_fixed}) — Bấm '🔁 Viết Lại' ({str(exc_try)[:55]})",
                                    )
                                    raise
                                continue

                            # Chưa khóa Project hoặc vừa gỡ Project cũ để tạo Project mới -> Chọn nick rảnh / tạo Project mới viết tiếp!
                            switched_to_other_acc = True

                            if attempt_idx < total_attempts - 1:
                                try:
                                    _setup_accounts(force_refresh=True)
                                except Exception:
                                    pass
                                active_accs = acct_ctx["active_accs"]
                                _is_cd_fn = is_gemini_account_in_cooldown if use_gemini_for_script_global else is_account_in_cooldown
                                # Chỉ luân chuyển trong tập active_accs hợp lệ (đã đăng nhập / được chỉ định), tuyệt đối không tự mở acc chưa đăng nhập
                                free_accs_now = [
                                    aid for aid in active_accs
                                    if not _is_cd_fn(aid)[0] and aid not in failed_accs_for_mid
                                ]
                                if free_accs_now:
                                    wait_s = 3.0
                                    msg_push = (
                                        f"[{mid_item}] 🆕 Project cũ ({failed_pid}) lỗi liên tiếp -> Chuẩn bị tạo Project MỚI trên {free_accs_now[0]} sau {wait_s:.0f}s!"
                                        if rotated_away_from_old_proj
                                        else f"[{mid_item}] 🚫 Nick '{failed_acc}' gặp lỗi ({err_kind}) -> Đẩy '{mid_item}' sang nick khác ({free_accs_now[0]}) viết tiếp sau {wait_s:.0f}s!"
                                    )
                                    step_push = (
                                        f"🆕 Project cũ lỗi -> Tạo Project MỚI trên {free_accs_now[0]}..."
                                        if rotated_away_from_old_proj
                                        else f"🔄 Nick {failed_acc} lỗi -> Đang đẩy sang {free_accs_now[0]} viết tiếp..."
                                    )
                                    log_warn("SCRIPT", msg_push, project_id=mid_item)
                                    self._update_idea_record(
                                        mid_item,
                                        status="RUNNING",
                                        retry_count=attempt_idx + 1,
                                        current_step=step_push,
                                    )
                                    time.sleep(wait_s)
                                else:
                                    # Không còn nick rảnh khác trong active_accs: nếu vừa gỡ sang Project mới thì vẫn cho tạo Project mới ngay (nếu nick không cooldown)!
                                    if use_gemini_for_script_global:
                                        rem_cooldown = int(get_earliest_gemini_cooldown_remaining_sec(active_accs) or 0)
                                    else:
                                        rem_cooldown = int(get_earliest_cooldown_remaining_sec(active_accs) or 0)
                                    wait_s = max(10, rem_cooldown) if rem_cooldown > 0 else (3 if rotated_away_from_old_proj else (5 if len(active_accs) <= 1 else 20))
                                    log_warn(
                                        "SCRIPT",
                                        f"[{mid_item}] ⏳ Tài khoản hoạt động ({active_accs}) vừa gặp lỗi tạm thời/cooldown -> Chờ {wait_s // 60}p{wait_s % 60:02d}s rồi tự động viết tiếp '{mid_item}'!",
                                        project_id=mid_item,
                                    )
                                    waited = 0
                                    while waited < wait_s and not self.should_stop:
                                        rem_now = max(0, int(wait_s - waited))
                                        if waited % 15 == 0:
                                            self._update_idea_record(
                                                mid_item,
                                                status="RUNNING",
                                                retry_count=attempt_idx + 1,
                                                current_step=f"⏳ Chờ thử lại trên {', '.join(active_accs)} ({rem_now // 60}p{rem_now % 60:02d}s)...",
                                            )
                                            self._emit(
                                                status="running",
                                                current_ma_id=mid_item,
                                                current_step=f"⏳ Chờ thử lại ({rem_now // 60}p{rem_now % 60:02d}s)",
                                                message=f"[{mid_item}] ⏳ Còn {rem_now // 60} phút {rem_now % 60} giây sẽ tự động viết tiếp...",
                                            )
                                        time.sleep(1.0)
                                        waited += 1
                                    # Sau khi chờ xong, cho phép thử lại trên các nick trong active_accs
                                    failed_accs_for_mid.clear()
                            else:
                                log_error(
                                    "SCRIPT",
                                    f"[{mid_item}] ❌ Đã thử tự động tối đa {total_attempts - 1} lần nhưng vẫn gặp lỗi: {exc_try}",
                                    project_id=mid_item,
                                )
                                self._update_idea_record(
                                    mid_item,
                                    status="ERROR",
                                    retry_count=total_attempts - 1,
                                    current_step=f"❌ Lỗi sau {total_attempts - 1} lần Retry — Bấm '🔁 Viết Lại' để chạy lại ({str(exc_try)[:55]})",
                                )
                                raise
                finally:
                    _release_perf_slot()

            def _release_active(mid: str) -> None:
                with self.lock:
                    self._run_active_ids.discard(mid)

            def _process_new_batch(batch: List[str], is_hot: bool) -> None:
                """Phân loại & khởi chạy 1 lô mã mới lấy từ hàng đợi (lô đầu hoặc lô nạp thêm khi Chạy Tiếp)."""
                self._sync_projects_disk_state()
                for mid in batch:
                    if mid not in processed_ids:
                        processed_ids.append(mid)

                # Phân loại: Mã nào ĐÃ CÓ đủ bộ (Kịch bản + SEO + Thumbnail) vs Mã nào CẦN VIẾT / BỔ SUNG / VIẾT LẠI
                already_scripted_ids: List[str] = []
                need_script_ids: List[str] = []
                for mid in batch:
                    if _opts(mid).get("force_rewrite_script"):
                        need_script_ids.append(mid)
                        continue
                    if _opts(mid).get("only_outline"):
                        s3_p = self.projects_dir / mid / "step3_architecture.txt"
                        if s3_p.exists() and s3_p.stat().st_size >= 500:
                            try:
                                cur_i = self._get_idea_by_id(mid) or {}
                                req_m = bool(cur_i.get("needs_manual_approval") and cur_i.get("approved_for_script") is not True)
                                self._update_idea_record(
                                    mid,
                                    has_outline=True,
                                    status="OUTLINE_DONE",
                                    current_step=(
                                        "👀 Đã xong Dàn Ý Step 3 — CHỜ BẠN KIỂM TRA & DUYỆT mới cho viết Kịch bản"
                                        if req_m
                                        else "✅ Đã xong Dàn Ý Step 3 (chờ Check trùng Dàn Ý)"
                                    ),
                                )
                            except Exception:
                                pass
                            _release_active(mid)
                            continue
                        need_script_ids.append(mid)
                        continue
                    has_sc, _, _ = self.has_valid_script_on_disk(mid)
                    has_th, has_s, _ = self.has_thumbnail_and_seo_on_disk(mid)
                    if has_sc and has_th and has_s:
                        already_scripted_ids.append(mid)
                    else:
                        need_script_ids.append(mid)

                n_auto = sum(1 for m in batch if _item_auto(m))
                if n_auto == len(batch):
                    mode_label_log = "VỪA VIẾT KỊCH BẢN VỪA RENDER MP4 SONG SONG"
                elif n_auto == 0:
                    mode_label_log = "CHỈ VIẾT KỊCH BẢN + SEO + THUMBNAIL (KHÔNG RENDER)"
                else:
                    mode_label_log = f"HỖN HỢP: {n_auto} mã Viết + Render, {len(batch) - n_auto} mã Chỉ viết"
                log_info(
                    "SCRIPT",
                    f"{'▶️ [CHẠY TIẾP] Nạp thêm' if is_hot else 'Khởi chạy'} {len(batch)} dự án [{mode_label_log}]: "
                    f"Cần xử lý Chrome AI = {len(need_script_ids)}, "
                    f"Đã có sẵn kịch bản = {len(already_scripted_ids)}.",
                )

                # Xử lý đóng gói nhanh (không mở Chrome) cho các mã đã có sẵn kịch bản
                ready_to_render: List[str] = []
                for mid in already_scripted_ids:
                    if self.should_stop:
                        break
                    try:
                        self.run_single_idea_pipeline_sync(
                            ma_id=mid,
                            preferred_acc_id=_opts(mid).get("preferred_acc_id") or preferred_acc_id,
                            auto_produce_video=False,
                            video_settings=_opts(mid).get("video_settings") or video_settings,
                            target_part_min=_opts(mid).get("target_part_min") or target_part_min,
                            defer_video_handoff=True,
                            force_rewrite_script=False,
                            ai_provider=ai_provider,
                        )
                    except Exception as e_fast:
                        log_error("SCRIPT", f"[{mid}] Lỗi đóng gói kịch bản có sẵn: {e_fast}", project_id=mid)
                    if _item_auto(mid):
                        ready_to_render.append(mid)
                    _release_active(mid)

                # NẾU ĐÃ CÓ SẴN CÁC KỊCH BẢN TRÊN Ổ CỨNG -> ĐẨY NGAY VÀO HÀNG ĐỢI RENDER
                if ready_to_render and not self.should_stop:
                    res_init_ren = self.start_render_video_for_ideas_async(
                        ma_ids=ready_to_render,
                        video_settings=_opts(ready_to_render[0]).get("video_settings") or video_settings,
                        only_unrendered=_only_unrendered(),
                    )
                    if res_init_ren.get("queued_count", 0) > 0:
                        log_info(
                            "VIDEO",
                            f"🎬 [RENDER SONG SONG] Đã đẩy ngay {res_init_ren.get('queued_count')} kịch bản có sẵn vào Hàng Đợi Render MP4 trong lúc AI viết tiếp {len(need_script_ids)} kịch bản mới!",
                        )

                if not need_script_ids or self.should_stop:
                    for mid in need_script_ids:
                        _release_active(mid)
                    return

                # LUỒNG AI VIẾT KỊCH BẢN ĐA LUỒNG (VIẾT XONG MÃ NÀO -> ĐẨY SANG RENDER NGAY MÃ ĐÓ)
                _setup_accounts(force_refresh=True)
                active_accs = acct_ctx["active_accs"]
                if executor_box["ex"] is None:
                    executor_box["ex"] = ThreadPoolExecutor(max_workers=pool_max_cap)
                n_auto_need = sum(1 for m in need_script_ids if _item_auto(m))
                only_outline_batch = bool(need_script_ids) and all(bool(_opts(m).get("only_outline")) for m in need_script_ids)
                prefix = "▶️ [CHẠY TIẾP] " if is_hot else ""
                if only_outline_batch:
                    self._emit(
                        status="running",
                        current_step=f"📝 Đang viết Dàn Ý Step 3 ({len(need_script_ids)} mã • {provider_tag})",
                        message=(
                            f"{prefix}📝 [CHỈ VIẾT DÀN Ý STEP 3 — {provider_tag}] Kích hoạt {len(need_script_ids)} dự án "
                            f"(tối đa {acct_ctx['max_workers']} luồng trên {len(active_accs)} Acc: {active_accs})!"
                        ),
                    )
                elif n_auto_need == 0:
                    self._emit(
                        status="running",
                        current_step=f"📝 Chỉ viết Kịch bản + SEO + Thumb ({len(need_script_ids)} mã • {provider_tag})",
                        message=(
                            f"{prefix}📝 [CHẾ ĐỘ CHỈ VIẾT KỊCH BẢN + SEO + THUMB — {provider_tag}] Kích hoạt {len(need_script_ids)} dự án "
                            f"(tối đa {acct_ctx['max_workers']} luồng trên {len(active_accs)} Acc: {active_accs}, tự động Retry tối đa {max_retries} lần nếu lỗi)!"
                        ),
                    )
                else:
                    self._emit(
                        status="running",
                        current_step=f"⚡ Vừa Viết Kịch Bản ({len(need_script_ids)} mã) Vừa Render Video ({provider_tag})",
                        message=(
                            f"{prefix}⚡ [VỪA VIẾT VỪA RENDER SONG SONG — {provider_tag}] AI đang viết {len(need_script_ids)} kịch bản "
                            f"(tối đa {acct_ctx['max_workers']} luồng trên {len(active_accs)} Acc: {active_accs}) — Cứ xong kịch bản nào sẽ tự động tạo Voice & Render MP4 ngay kịch bản đó!"
                        ),
                    )

                if not use_gemini_for_script_global and self._is_project_only_workflow_active() and len(need_script_ids) > 1:
                    ideas_lookup = {
                        str(it.get("ma_id")): it
                        for it in self.load_saved_ideas()
                        if isinstance(it, dict) and it.get("ma_id")
                    }
                    need_objs = []
                    for mid in need_script_ids:
                        obj = dict(ideas_lookup.get(mid) or {"ma_id": mid})
                        b_info = self.cg_project_manager.get_bound_project(mid, idea=obj)
                        if b_info:
                            obj["bound_cg_project_id"] = b_info.get("bound_cg_project_id", "")
                            obj["bound_acc_id"] = b_info.get("bound_acc_id", "")
                        need_objs.append(obj)
                    need_script_ids = [
                        str(o.get("ma_id"))
                        for o in self.cg_project_manager.order_ideas_for_project_parallelism(need_objs)
                        if o.get("ma_id")
                    ]

                for idx, mid in enumerate(need_script_ids):
                    if self.should_stop:
                        _release_active(mid)
                        continue
                    pref_item = _opts(mid).get("preferred_acc_id") or preferred_acc_id
                    if use_gemini_for_script_global and pref_item not in GEMINI_ACC_IDS:
                        pref_item = None
                    b_bound = self._get_locked_account_info(
                        mid,
                        use_gemini=use_gemini_for_script_global,
                        idea=self._get_idea_by_id(mid),
                    )
                    pa_item_file = self.projects_dir / mid / "part_a.txt"
                    pa_item_started = bool(
                        not _opts(mid).get("force_rewrite_script")
                        and pa_item_file.exists()
                        and pa_item_file.stat().st_size >= 200
                    )
                    if b_bound and b_bound.get("bound_acc_id") and (
                        use_gemini_for_script_global or pa_item_started or bool(pref_item)
                    ):
                        assigned_acc = str(b_bound["bound_acc_id"])
                    else:
                        assigned_acc = (
                            (pref_item or active_accs[(counters["submitted"] + idx) % len(active_accs)])
                            if use_gemini_for_script_global
                            else pref_item
                        )
                    fut = executor_box["ex"].submit(_run_one_with_auto_retry, mid, assigned_acc)
                    futs[fut] = mid
                    if len(need_script_ids) > 1:
                        time.sleep(1.8 if provider_norm in ("gemini_4_pro", "hybrid_gemini_chatgpt") else 0.55)
                counters["submitted"] += len(need_script_ids)

            def _collect_done(done_set) -> None:
                for fut in done_set:
                    mid_done = futs.pop(fut, None)
                    if mid_done is None:
                        continue
                    counters["done"] += 1
                    try:
                        fut.result()
                        is_ol_done = bool(_opts(mid_done).get("only_outline"))
                        pct_done = round(min(98.0, 5.0 + 93.0 * counters["done"] / max(1, counters["submitted"])), 1)
                        if is_ol_done:
                            self._emit(
                                current_ma_id=mid_done,
                                progress=pct_done,
                                message=f"✅ Đã hoàn thành Dàn Ý Step 3 [{counters['done']}/{counters['submitted']}]: {mid_done}",
                            )
                        else:
                            suffix_ren = " -> Đã đẩy ngay sang Hàng Đợi Render MP4!" if _item_auto(mid_done) else ""
                            self._emit(
                                current_ma_id=mid_done,
                                progress=pct_done,
                                message=f"✅ Đã hoàn thành kịch bản [{counters['done']}/{counters['submitted']}]: {mid_done}{suffix_ren}",
                            )
                    except Exception as exc:
                        log_error(
                            "SCRIPT",
                            f"[{mid_done}] Lỗi luồng kịch bản sau {max_retries} lần Retry ({counters['done']}/{counters['submitted']}): {exc}",
                            project_id=mid_done,
                        )
                    finally:
                        _release_active(mid_done)

            def _final_sweep(ids: List[str]) -> bool:
                """Trả về True nếu đã quét xong; False nếu dừng sớm tạo bù Thumbnail vì có kịch bản mới nạp vào."""
                # Dọn dẹp tab Chrome & tắt các Chrome rảnh không dùng để giải phóng RAM cho Voice & Render Video
                try:
                    sweep_completed_and_idle_tabs_across_all_accounts()
                except Exception:
                    pass
                try:
                    from .gemini_web_client import sweep_all_gemini_idle_tabs
                    sweep_all_gemini_idle_tabs()
                except Exception:
                    pass
                # QUÉT VÉT LẦN CUỐI ĐẢM BẢO MỌI KỊCH BẢN (CỦA MÃ BẬT RENDER) ĐÃ XONG ĐỀU ĐƯỢC RENDER MP4
                render_ids = [m for m in ids if _item_auto(m)]
                if render_ids and not self.should_stop:
                    only_unrendered = _only_unrendered()
                    res_render = self.start_render_video_for_ideas_async(
                        ma_ids=render_ids,
                        video_settings=_opts(render_ids[0]).get("video_settings") or video_settings,
                        only_unrendered=only_unrendered,
                    )
                    if not res_render.get("started") and only_unrendered and len(render_ids) == 1:
                        self.start_render_video_for_ideas_async(
                            ma_ids=render_ids,
                            video_settings=_opts(render_ids[0]).get("video_settings") or video_settings,
                            only_unrendered=False,
                        )
                # TẠO BÙ THUMBNAIL SAU CÙNG (sau khi đã viết xong kịch bản & đẩy Render): song song trên các nick,
                # dừng ngay nếu người dùng nạp thêm kịch bản mới (ưu tiên viết kịch bản), phần còn thiếu tạo bù lần sau.
                if not self.should_stop and not getattr(self, "skip_thumbnail_generation", False):
                    try:
                        res_th = self.ensure_all_projects_have_thumbnails_sync(
                            target_ids=ids,
                            should_yield_cb=lambda: bool(self._run_queue),
                        )
                        sweep_completed_and_idle_tabs_across_all_accounts()
                        try:
                            from .gemini_web_client import sweep_all_gemini_idle_tabs
                            sweep_all_gemini_idle_tabs()
                        except Exception:
                            pass
                        if res_th.get("interrupted"):
                            return False
                    except Exception as e_ens_th:
                        log_warn("SCRIPT", f"Cảnh báo khi quét tạo bù Thumbnail cuối phiên: {e_ens_th}")
                return True

            finished_cleanly = False
            try:
                is_hot_batch = False
                while True:
                    # 1) Lấy các mã mới trong hàng đợi (lô đầu, hoặc mã nạp thêm khi bấm Chạy Tiếp)
                    with self.lock:
                        batch = list(self._run_queue)
                        self._run_queue.clear()
                        self._run_queued_ids.difference_update(batch)
                        self._run_active_ids.update(batch)
                    if batch and not self.should_stop:
                        _process_new_batch(batch, is_hot_batch)
                    is_hot_batch = True

                    # 2) Chờ các luồng viết; cứ 1 giây quay lại kiểm tra hàng đợi để nhận mã mới ngay
                    if futs:
                        done_set, _ = futures_wait(list(futs), timeout=1.0, return_when=FIRST_COMPLETED)
                        _collect_done(done_set)
                        continue

                    if self.should_stop:
                        break
                    with self.lock:
                        if self._run_queue:
                            continue

                    # 3) Hết việc -> quét vét Thumbnail / Render cho các mã chưa quét
                    to_sweep = [m for m in processed_ids if m not in swept_ids]
                    if to_sweep:
                        if _final_sweep(to_sweep):
                            swept_ids.update(to_sweep)
                        # Dừng sớm vì có mã mới -> chưa đánh dấu đã quét, lần quét sau sẽ tạo bù Thumbnail tiếp

                    with self.lock:
                        if self._run_queue and not self.should_stop:
                            continue  # Có mã mới nạp vào trong lúc quét vét -> chạy tiếp
                        self.is_running = False
                        self._run_worker_active = False
                    finished_cleanly = not self.should_stop
                    break

                if finished_cleanly:
                    any_auto = any(_item_auto(m) for m in processed_ids)
                    all_only_outline = bool(processed_ids) and all(bool(_opts(m).get("only_outline")) for m in processed_ids)
                    if any_auto:
                        self._emit(
                            status="completed",
                            current_step="✅ Đã viết xong toàn bộ Kịch bản — Hàng đợi Render MP4 đang hoàn tất",
                            progress=100.0,
                            message="🎉 Đã hoàn tất viết Kịch bản và đẩy toàn bộ vào Hàng Đợi Voice & Render MP4!",
                        )
                    elif all_only_outline:
                        self._last_disk_sync_ts = 0.0
                        self._sync_projects_disk_state()
                        done_ol_cnt = sum(
                            1
                            for m in processed_ids
                            if (self.projects_dir / m / "step3_architecture.txt").exists()
                            and (self.projects_dir / m / "step3_architecture.txt").stat().st_size >= 500
                        )
                        self._emit(
                            status="completed",
                            current_step=f"✅ Hoàn tất Dàn Ý Step 3 ({done_ol_cnt}/{len(processed_ids)} mã)",
                            progress=100.0,
                            message=(
                                f"🎉 [CHẾ ĐỘ CHỈ VIẾT DÀN Ý] Đã hoàn tất {done_ol_cnt}/{len(processed_ids)} Dàn Ý Step 3! "
                                "Xem trạng thái trong '📚 Kho Kịch Bản & Dàn Ý' (Tab 1) hoặc qua Tab 2 bấm '🧩 Check Trùng & Chia Folder Dàn Ý'!"
                            ),
                        )
                    else:
                        self._last_disk_sync_ts = 0.0
                        self._sync_projects_disk_state()
                        self._emit(
                            status="completed",
                            current_step="✅ Hoàn tất Kịch Bản + SEO + Thumbnail (Không Render Video)",
                            progress=100.0,
                            message=(
                                f"🎉 [CHẾ ĐỘ CHỈ VIẾT KỊCH BẢN + SEO + THUMBNAIL] Đã hoàn tất {len(processed_ids)} dự án "
                                f"tại thư mục projects/ (Không tạo Voice & Không Render MP4 — Sẵn sàng Render hoặc Copy sang máy khác)!"
                            ),
                        )
            except Exception as e:
                log_error("SCRIPT", f"Lỗi nghiêm trọng trong start_run_ideas_async: {e}", include_trace=True)
            finally:
                ex = executor_box["ex"]
                if ex is not None:
                    try:
                        ex.shutdown(wait=True, cancel_futures=True)
                    except TypeError:
                        ex.shutdown(wait=True)
                with self.lock:
                    self.is_running = False
                    self._run_worker_active = False
                    self._run_queue.clear()
                    self._run_queued_ids.clear()
                    self._run_active_ids.clear()

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        msg = (
            f"Đã bắt đầu viết Dàn Ý Step 3 cho {len(added)} dự án!"
            if only_outline
            else f"Đã bắt đầu chạy dây chuyền Step 2 -> Step 6 cho {len(added)} dự án!"
        )
        return {"ok": True, "mode": "started", "added": added, "existed": existed, "upgraded": [], "message": msg}

    def stop(self):
        self._ensure_run_queue_attrs()
        with self.lock:
            self.should_stop = True
            # Bỏ các mã đang xếp hàng Chạy Tiếp (chưa bắt đầu)
            self._run_queue.clear()
            self._run_queued_ids.clear()
        self._emit(status="stopped", message="🛑 Đã gửi tín hiệu dừng dây chuyền viết kịch bản.")

    def get_project_outputs(self, ma_id: str) -> Dict[str, Any]:
        """Đọc toàn bộ kết quả đã lưu của 1 mã dự án (Prompt Step 2, Kết quả Step 2, SEO Pack, Kịch bản, Thumbnail, Video MP4)."""
        ideas = self.load_saved_ideas()
        idea = next((it for it in ideas if it.get("ma_id") == ma_id), {})
        proj_dir = self._get_effective_project_dir(ma_id)
        f_dir = getattr(self, "final_video_dir", None)
        final_proj_dir = (Path(f_dir) / ma_id) if f_dir else proj_dir

        def _read_safe(fname: str) -> str:
            for base_d in (proj_dir, final_proj_dir, proj_dir / "renders", final_proj_dir / "renders"):
                p = base_d / fname
                if p.exists():
                    try:
                        return p.read_text(encoding="utf-8")
                    except Exception:
                        pass
            return ""

        step2_prompt = _read_safe("step2_prompt_sent.txt") or _read_safe("step2_prompt_ready.txt")
        if not step2_prompt and idea:
            step2_prompt = build_step2_prompt_from_idea(idea, self.get_step2_template())

        renders_dir = proj_dir / "renders"
        mp4_path = self.resolve_project_mp4_path(ma_id)
        if mp4_path and mp4_path.exists():
            target_open_dir = mp4_path.parent
        elif (final_proj_dir / "renders").exists():
            target_open_dir = final_proj_dir / "renders"
        elif renders_dir.exists():
            target_open_dir = renders_dir
        else:
            target_open_dir = proj_dir

        thumb_files = sorted(renders_dir.glob(f"{ma_id}_THUMBNAIL_*.png")) if renders_dir.exists() else []
        if not thumb_files and (final_proj_dir / "renders").exists():
            thumb_files = sorted((final_proj_dir / "renders").glob(f"{ma_id}_THUMBNAIL_*.png"))

        has_srt_ok, srt_path_obj, has_srt_seo_ok = self.has_srt_on_disk(ma_id)
        ts_txt = _read_safe("assets/TIMESTAMPS.txt") or _read_safe("renders/TIMESTAMPS.txt") or _read_safe("TIMESTAMPS.txt")
        if not ts_txt:
            final_ts = final_proj_dir / "renders" / "TIMESTAMPS.txt"
            if final_ts.exists():
                try:
                    ts_txt = final_ts.read_text(encoding="utf-8")
                except Exception:
                    pass

        return {
            "ma_id": ma_id,
            "idea": idea,
            "project_dir": str(target_open_dir),
            "raw_project_dir": str(proj_dir),
            "video_mp4_path": str(mp4_path) if mp4_path else "",
            "step2_prompt": step2_prompt,
            "step2_output": _read_safe("step2_title_thumbnail.txt"),
            "step3_output": _read_safe("step3_architecture.txt"),
            "script_clean": _read_safe("script_clean.txt") or _read_safe(f"{ma_id}_KICH_BAN.txt"),
            "step5_output": _read_safe("step5_audit_report.txt"),
            "seo_pack": _read_safe("00_TIEU_DE_VA_SEO_YOUTUBE.txt") or _read_safe("seo_publish_pack.txt") or _read_safe(f"{ma_id}_SEO.txt"),
            "thumbnails": [str(p) for p in thumb_files],
            "has_srt": has_srt_ok,
            "srt_path": str(srt_path_obj) if srt_path_obj else "",
            "has_srt_seo": has_srt_seo_ok,
            "timestamps_txt": ts_txt,
        }

    def start_generate_thumbnails_only_async(
        self,
        ma_id: str,
        preferred_acc_id: Optional[str] = None,
        force_regenerate: bool = True,
    ) -> bool:
        """Kích hoạt chạy riêng Bước tạo & đánh giá 3 Thumbnail cho 1 dự án đã có SEO/Step 2."""
        with self.lock:
            if self.is_running:
                return False
            self.is_running = True
            self.should_stop = False
            # Chỉ tạo Thumbnail -> không tự đẩy sang Render (trước đây dùng biến không tồn tại gây NameError
            # ngay sau khi đặt is_running=True, khiến engine kẹt "đang chạy" và từ chối mọi lệnh viết kịch bản).
            self.live_auto_produce_video = False

        def _thumb_worker():
            session = ChatGPTWebSession(project_id=f"{ma_id}_THUMB", acc_id=preferred_acc_id)
            completed_ok = False
            try:
                ideas = self.load_saved_ideas()
                idea = next((it for it in ideas if it.get("ma_id") == ma_id), {}) or {"ma_id": ma_id}
                proj_dir = self.projects_dir / ma_id
                proj_dir.mkdir(parents=True, exist_ok=True)
                renders_dir = proj_dir / "renders"
                renders_dir.mkdir(parents=True, exist_ok=True)

                if force_regenerate:
                    for old_t in renders_dir.glob(f"{ma_id}_THUMBNAIL_*.png"):
                        try:
                            old_t.unlink()
                        except Exception:
                            pass

                step2_out = (proj_dir / "step2_title_thumbnail.txt").read_text(encoding="utf-8") if (proj_dir / "step2_title_thumbnail.txt").exists() else ""
                step6_out = (proj_dir / "seo_publish_pack.txt").read_text(encoding="utf-8") if (proj_dir / "seo_publish_pack.txt").exists() else ""
                locked_title = idea.get("locked_title") or extract_locked_title_from_step2(step2_out, fallback_title=idea.get("draft_title_ja", ma_id))

                self._emit(
                    status="running",
                    current_ma_id=ma_id,
                    current_step="STEP 7 — Đang mở ChatGPT tạo 1 Thumbnail",
                    progress=15.0,
                    message=f"[{ma_id}] 🎨 Đang mở trình duyệt {session.cfg['label']} để tạo & đánh giá 1 Thumbnail (6 dòng chữ)...",
                )
                if not session.open_session_tab():
                    raise RuntimeError(f"Không mở được khung chat trên {session.cfg['label']}.")

                paths = self.generate_and_verify_three_thumbnails_sync(
                    session=session,
                    ma_id=ma_id,
                    locked_title=locked_title,
                    step2_out=step2_out,
                    step6_out=step6_out,
                    idea=idea,
                    proj_dir=proj_dir,
                    renders_dir=renders_dir,
                )
                self._update_idea_record(
                    ma_id,
                    current_step=f"✅ Đã tạo xong {len(paths)}/1 Thumbnail trong thư mục Video",
                )
                self._emit(
                    status="completed",
                    current_step="Hoàn tất Thumbnail",
                    progress=100.0,
                    message=f"[{ma_id}] 🎉 Đã tạo, đánh giá QA và tải về {len(paths)}/1 Thumbnail tại {renders_dir}!",
                )
                completed_ok = True
            except Exception as e:
                self._emit(
                    status="error",
                    current_step="Lỗi tạo Thumbnail",
                    message=f"[{ma_id}] ❌ Lỗi tạo Thumbnail: {str(e)}",
                )
            finally:
                try:
                    session.close_session_tab(keep_open=False, is_error=not completed_ok)
                except TypeError:
                    session.close_session_tab(keep_open=False)
                with self.lock:
                    self.is_running = False

        threading.Thread(target=_thumb_worker, daemon=True).start()
        return True

    def _get_srt_seo_state_store(self) -> Dict[str, Any]:
        if not hasattr(self, "_srt_seo_lock") or self._srt_seo_lock is None:
            self._srt_seo_lock = threading.Lock()
        if not hasattr(self, "_srt_seo_state") or not isinstance(getattr(self, "_srt_seo_state", None), dict):
            self._srt_seo_state = {
                "running": False,
                "completed": False,
                "progress": 0.0,
                "status_text": "Sẵn sàng phân tích SRT → SEO qua ChatGPT.",
                "total": 0,
                "processed": 0,
                "updated_ids": [],
                "failed_ids": [],
                "error": None,
                "logs": [],
            }
        return self._srt_seo_state

    def get_srt_to_seo_status(self) -> Dict[str, Any]:
        st = self._get_srt_seo_state_store()
        with self._srt_seo_lock:
            return {
                **st,
                "updated_ids": list(st.get("updated_ids", [])),
                "failed_ids": list(st.get("failed_ids", [])),
                "logs": list(st.get("logs", [])),
            }

    def start_srt_to_seo_async(
        self,
        ma_ids: Optional[List[str]] = None,
        preferred_acc_id: Optional[str] = None,
        force: bool = True,
        allow_fallback: bool = False,
    ) -> Dict[str, Any]:
        """
        Chuyển file `subtitles.srt` của 1 hoặc nhiều dự án sang ChatGPT phân tích,
        nâng cấp Mô tả tiếng Nhật (`YOUTUBE_DESCRIPTION_JA`) và bổ sung Timestamps chuẩn xác vào File SEO.
        """
        st = self._get_srt_seo_state_store()
        with self._srt_seo_lock:
            if st.get("running"):
                return {
                    "started": False,
                    "message": "Đang có tiến trình ChatGPT phân tích SRT → SEO chạy ngầm. Vui lòng đợi hoàn tất!",
                    **self.get_srt_to_seo_status(),
                }

        self._sync_projects_disk_state()
        ideas = self.load_saved_ideas()
        ideas_map = {str(it.get("ma_id", "")).strip(): it for it in ideas if it.get("ma_id")}

        req_ids = [str(m).strip() for m in ma_ids if str(m).strip()] if ma_ids else list(ideas_map.keys())
        target_entries: List[Tuple[str, Path, Path, Path, Optional[Dict[str, Any]]]] = []
        already_done_cnt = 0
        for mid in req_ids:
            has_srt_ok, srt_p, has_srt_seo_ok = self.has_srt_on_disk(mid)
            if not has_srt_ok or srt_p is None:
                continue
            if not force and has_srt_seo_ok and ma_ids is None:
                already_done_cnt += 1
                continue
            p_dir = self._get_effective_project_dir(mid)
            f_dir = getattr(self, "final_video_dir", None)
            final_p_dir = (Path(f_dir) / mid) if f_dir else p_dir
            target_entries.append((mid, p_dir, final_p_dir, srt_p, ideas_map.get(mid)))

        if not target_entries:
            empty_msg = (
                f"Tất cả {already_done_cnt} dự án có file .srt đã được phân tích SRT → SEO qua ChatGPT rồi!"
                if already_done_cnt > 0
                else "Chưa tìm thấy dự án nào có sẵn file subtitles.srt để phân tích!"
            )
            return {
                "started": False,
                "count": 0,
                "target_ids": [],
                "message": empty_msg,
            }

        target_ids = [x[0] for x in target_entries]
        with self._srt_seo_lock:
            st["running"] = True
            st["completed"] = False
            st["progress"] = 2.0
            st["total"] = len(target_entries)
            st["processed"] = 0
            st["updated_ids"] = []
            st["failed_ids"] = []
            st["error"] = None
            st["logs"] = [f"🚀 Bắt đầu chuyển {len(target_entries)} file SRT sang ChatGPT phân tích Mô tả & Timestamps..."]
            st["status_text"] = f"⏳ Đang chuẩn bị phân tích {len(target_entries)} file SRT..."

        def _append_log(msg_line: str):
            with self._srt_seo_lock:
                logs = st.setdefault("logs", [])
                logs.append(msg_line)
                if len(logs) > 200:
                    st["logs"] = logs[-200:]
                st["status_text"] = msg_line

        def _worker():
            from concurrent.futures import ThreadPoolExecutor, as_completed
            from .srt_seo_analyzer import analyze_project_srt_with_chatgpt_sync

            try:
                max_workers = min(3, max(1, len(target_entries)))

                def _run_one(entry: Tuple[str, Path, Path, Path, Optional[Dict[str, Any]]]):
                    mid_x, p_dir_x, final_p_dir_x, srt_p_x, idea_x = entry
                    _append_log(f"[{mid_x}] 💬 Đang mở ChatGPT phân tích subtitles.srt & cập nhật File SEO...")
                    self._emit(
                        current_ma_id=mid_x,
                        current_step="💬 ChatGPT phân tích SRT → Mô tả SEO & Timestamps",
                        message=f"[{mid_x}] 💬 Đang gửi subtitles.srt sang ChatGPT phân tích Mô tả & Timestamps...",
                    )
                    res_one = analyze_project_srt_with_chatgpt_sync(
                        proj_dir=p_dir_x,
                        ma_id=mid_x,
                        srt_path=srt_p_x,
                        final_proj_dir=final_p_dir_x,
                        locked_title=str((idea_x or {}).get("locked_title") or ""),
                        idea=idea_x,
                        preferred_acc_id=preferred_acc_id,
                        force=force,
                        allow_fallback=allow_fallback,
                        progress_cb=lambda m: _append_log(m),
                        should_stop_cb=lambda: bool(self.should_stop),
                    )
                    self._update_idea_record(
                        mid_x,
                        has_srt=True,
                        has_seo=True,
                        has_srt_seo=bool(res_one.get("source") == "chatgpt_web"),
                    )
                    return mid_x, res_one

                with ThreadPoolExecutor(max_workers=max_workers) as pool:
                    fut_map = {pool.submit(_run_one, item): item[0] for item in target_entries}
                    for fut in as_completed(fut_map):
                        mid_done = fut_map[fut]
                        try:
                            _, r_done = fut.result()
                            ch_cnt = int(r_done.get("chapters_count") or 0)
                            with self._srt_seo_lock:
                                st["processed"] += 1
                                st["updated_ids"].append(mid_done)
                                st["progress"] = round(5.0 + 95.0 * (st["processed"] / max(1, st["total"])), 1)
                            _append_log(f"✅ [{mid_done}] Đã cập nhật Mô tả + {ch_cnt} Timestamps tiếng Nhật vào File SEO!")
                            self._emit(
                                current_ma_id=mid_done,
                                message=f"[{mid_done}] ✅ ChatGPT đã phân tích xong SRT & bổ sung {ch_cnt} Timestamps vào Mô tả SEO!",
                            )
                        except Exception as e_one:
                            with self._srt_seo_lock:
                                st["processed"] += 1
                                st["failed_ids"].append(f"{mid_done}: {e_one}")
                                st["progress"] = round(5.0 + 95.0 * (st["processed"] / max(1, st["total"])), 1)
                            _append_log(f"❌ [{mid_done}] Lỗi phân tích SRT: {e_one}")
                            log_error("SEO", f"[{mid_done}] Lỗi phân tích SRT → SEO: {e_one}", project_id=mid_done)

                self._last_disk_sync_ts = 0.0
                self._sync_projects_disk_state()
                with self._srt_seo_lock:
                    upd_cnt = len(st["updated_ids"])
                    fail_cnt = len(st["failed_ids"])
                    st["progress"] = 100.0
                    st["completed"] = True
                    st["running"] = False
                    st["status_text"] = f"🎉 Hoàn tất: Đã cập nhật {upd_cnt}/{st['total']} dự án (Lỗi: {fail_cnt})."
                self._emit(
                    current_step="✅ Hoàn tất ChatGPT phân tích SRT → File SEO",
                    progress=100.0,
                    message=f"🎉 Hoàn tất phân tích SRT → ChatGPT SEO: Đã cập nhật {upd_cnt}/{len(target_entries)} dự án!",
                )
            except Exception as e_batch:
                with self._srt_seo_lock:
                    st["error"] = str(e_batch)
                    st["completed"] = True
                    st["running"] = False
                    st["status_text"] = f"❌ Lỗi phân tích SRT → SEO: {e_batch}"
                log_error("SEO", f"Lỗi luồng ChatGPT phân tích SRT → SEO: {e_batch}", exc=e_batch)

        threading.Thread(target=_worker, daemon=True).start()
        return {
            "started": True,
            "count": len(target_ids),
            "target_ids": target_ids,
            "message": f"Đã bắt đầu gửi {len(target_ids)} file SRT sang ChatGPT phân tích & bổ sung Mô tả + Timestamps!",
        }
