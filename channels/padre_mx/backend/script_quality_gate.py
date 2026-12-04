# -*- coding: utf-8 -*-
"""
Chốt chất lượng kịch bản dùng chung cho 3 kênh (Padre MX, Homeless, Mafia).

Module này không gọi ChatGPT và không import phần còn lại của backend, để có thể
kiểm thử độc lập. Nó quản lý:
- định mức độ dài của từng kênh;
- kiểm tra máy bằng chính các công cụ nằm trong `adas_skills`;
- đọc kết luận QA và áp dụng bản vá theo từng đoạn nguyên văn;
- hồ sơ phát hành `QA_RELEASE.json` dùng để quyết định có được render hay không.
"""

from __future__ import annotations

import difflib
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

RELEASE_RECORD_NAME = "QA_RELEASE.json"
RELEASE_SCHEMA = "SCRIPT_RELEASE_V1"
DECISION_READY = "READY"
DECISION_NOT_READY = "NOT_READY"
DECISION_PENDING = "PENDING"

STAGE_PARTS: Dict[str, Tuple[int, ...]] = {"A": (1, 2), "B": (3, 4, 5), "C": (6, 7)}
_WORD_RX = re.compile(r"[A-Za-z0-9]+(?:[’'\-][A-Za-z0-9]+)*")
_HEADING_LINE_RX = re.compile(r"(?m)^[ \t]*\[\s*PART\s*([1-7])\s*\][ \t]*$", re.IGNORECASE)
_MAX_PATCH_CHARS = 6000
_MIN_PATCH_ANCHOR_CHARS = 12

SCRIPT_LENGTH_PROFILES: Dict[str, Dict[str, Any]] = {
    "padre_mx": {
        "label": "PADRE MX",
        "language": "es-MX",
        "language_name": "tiếng Tây Ban Nha Mexico",
        "audit_skill": "04_kiem_dinh_kich_ban_padre_mx",
        "total_min": 70000,
        "total_max": 80000,
        "total_target": 75000,
        "hard_floor": 55000,
        "min_part": 8500,
        "max_words": None,
        "target_words": None,
        "score_min": 95,
        "verifier": "03_viet_kich_ban_padre_mx/scripts/verify_full_script.py",
        "stages": {
            "A": {"min": 20000, "max": 24000, "target": 22000, "accept": 17000, "part_floor": 8500},
            "B": {"min": 30000, "max": 35000, "target": 32500, "accept": 25500, "part_floor": 8500},
            "C": {"min": 20000, "max": 25000, "target": 22500, "accept": 17000, "part_floor": 8500},
        },
        "logic_focus": (
            "thứ trong tuần và ngày làm việc, giờ giấc, đường đi, tuổi, số năm, sổ tiền MXN, không gian từng phòng, "
            "ai biết gì nhờ đâu, đồ vật qua tay ai, kế hoạch phản diện có khả thi, mọi mối đe dọa được giải quyết, "
            "luật và ngân hàng Mexico, ngôi kể thứ nhất của người cha. Dựng sổ đối chiếu từ kịch bản; "
            "dàn ý có thể sai nên không dùng làm bằng chứng."
        ),
        "quality_focus": (
            "kiểm tra lại từng bản vá Vòng 1 và các lỗi logic bị sót; hook 90 giây vào thẳng bất công gia đình, "
            "nhịp truyện, đoạn lặp, cao trào PART 6 do chính người cha tạo ra và đúng lời hứa tiêu đề, "
            "PART 7 có cảnh đối thoại thật, mọi câu tối đa 35 từ, số và năm viết bằng chữ, es-MX tự nhiên khi đọc TTS."
        ),
    },
    "homeless": {
        "label": "HOMELESS",
        "language": "en-US",
        "language_name": "tiếng Anh Mỹ",
        "audit_skill": "04_auditor_homeless",
        "total_min": 70000,
        "total_max": 80000,
        "total_target": 75000,
        "hard_floor": 55000,
        "min_part": 200,
        "max_words": None,
        "target_words": None,
        "score_min": 98,
        "verifier": "03_writer_homeless/scripts/verify_full_script.py",
        "stages": {
            "A": {"min": 20000, "max": 23000, "target": 21500, "accept": 17000, "part_floor": 9500},
            "B": {"min": 30000, "max": 34000, "target": 32000, "accept": 25500, "part_floor": 9500},
            "C": {"min": 20000, "max": 23000, "target": 21500, "accept": 17000, "part_floor": 9500},
        },
        "logic_focus": (
            "tuổi, mốc năm, tiền USD, địa điểm tại Mỹ, ai biết gì từ khi nào, chuỗi manh mối, "
            "tính hợp lý của hồ sơ bất động sản/di sản và kỹ thuật phục chế."
        ),
        "quality_focus": (
            "90 giây đầu có đối đầu và mỏ neo tò mò, nhịp điều tra, đoạn lặp, cú lật di sản có gieo trước, "
            "cái kết chữa lành đĩnh đạc, tiếng Anh Mỹ tự nhiên khi đọc TTS."
        ),
    },
    "mafia": {
        "label": "MAFIA × MAID",
        "language": "en-US",
        "language_name": "tiếng Anh Mỹ",
        "audit_skill": "04_auditor_mafia",
        "total_min": 44000,
        "total_max": 48000,
        "total_target": 45000,
        "hard_floor": 40000,
        "min_part": 3000,
        "max_words": 7999,
        "target_words": 7600,
        "word_target_range": (7400, 7650),
        "score_min": None,
        "verifier": "03_writer_mafia/scripts/maid_pipeline.py",
        "stages": {
            "A": {"min": 12400, "max": 13800, "target": 12900, "accept": 10500, "part_floor": 5800, "words": 2180},
            "B": {"min": 18800, "max": 20400, "target": 19400, "accept": 16000, "part_floor": 5800, "words": 3280},
            "C": {"min": 12400, "max": 13800, "target": 12700, "accept": 10500, "part_floor": 5800, "words": 2140},
        },
        "logic_focus": (
            "tuổi, mốc thời gian, tiền USD, vị trí nhân vật, an ninh, thương tích, ai biết gì từ khi nào, "
            "vật chứng có gieo trước, nữ chính có hành động quyết định và ranh giới đồng thuận."
        ),
        "quality_focus": (
            "lời hứa của tiêu đề, hook đầu truyện, nhịp từng Part, đoạn lặp, nữ chính tự tạo cú lật, "
            "cái kết công lý và lãng mạn có đồng thuận, an toàn YouTube, tiếng Anh Mỹ tự nhiên khi đọc TTS."
        ),
    },
}

_REFERENCE_BUNDLES: Dict[Tuple[str, str], Tuple[str, Tuple[Tuple[str, int], ...]]] = {
    ("padre_mx", "outline"): (
        "02_gian_y_padre_mx",
        (("OUTLINE_CANON_HANDOFF.md", 1500), ("MEXICO_CHANNEL_DNA.md", 5500), ("MEXICO_REALITY_GUARD.md", 6000)),
    ),
    ("homeless", "outline"): (
        "02_outline_homeless",
        (
            ("V3_OUTLINE_HANDOFF.md", 600),
            ("MASTER_OUTLINE_ENGINE.md", 5400),
            ("CANON_FORENSIC_HANDOFF.md", 8200),
            ("HOMELESS_V3_CROSS_SKILL_CONTRACT.md", 4200),
            ("DNA_A_CoyotFrontierHearts.md", 1800),
            ("DNA_B_Forgotten_Fables.md", 1800),
            ("DNA_C_Forgotten_Trails.md", 1800),
            ("DNA_D_Secret_Legacy.md", 1800),
            ("DNA_E_Silences_Narratives.md", 1800),
        ),
    ),
    ("mafia", "outline"): (
        "02_outline_mafia",
        (
            ("V2_0_INTEGRATION_CONTRACT.md", 7000),
            ("V2_0_CREATIVE_BLUEPRINT.md", 2800),
            ("MASTER_PROMPT_UNIVERSAL_DNA_TO_STORY_OUTLINE_ENGINE.md", 6000),
            ("DNA_A_Mafia_Boss_Archives.txt", 2200),
            ("DNA_B_Mafia_Boss_Romance.txt", 2200),
            ("DNA_C_The_Mafias_Hidden_Heart.txt", 2200),
        ),
    ),
    ("padre_mx", "writer"): (
        "03_viet_kich_ban_padre_mx",
        (("ES_MX_TTS_STYLE_GUIDE.md", 6500), ("MEXICO_REALITY_GUARD.md", 6000), ("MEXICO_CHANNEL_DNA.md", 5500)),
    ),
    ("homeless", "writer"): (
        "03_writer_homeless",
        (
            ("V3_WRITER_HANDOFF.md", 600),
            ("CANON_STATE_MATRIX.md", 5700),
            ("FORENSIC_LOGIC_GATE.md", 6000),
            ("PART_QA_CHECKLIST.md", 5000),
            ("MASTER_SCRIPT_ENGINE.md", 9000),
        ),
    ),
    ("mafia", "writer"): (
        "03_writer_mafia",
        (
            ("V2_0_INTEGRATION_CONTRACT.md", 7000),
            ("V2_0_COUNTING_METHOD.md", 1200),
            ("V2_0_CREATIVE_BLUEPRINT.md", 2800),
            ("SHARED_PRODUCTION_CONTRACT.md", 5200),
            ("MASTER_PROMPT_WRITE_SCRIPT_FROM_OUTLINE.md", 8000),
        ),
    ),
    ("padre_mx", "audit_logic"): (
        "04_kiem_dinh_kich_ban_padre_mx",
        (("MEXICO_REALITY_GUARD.md", 6000), ("MEXICO_CHANNEL_DNA.md", 5500)),
    ),
    ("homeless", "audit_logic"): (
        "04_auditor_homeless",
        (("LOGIC_CHECKLIST.md", 7000), ("FORENSIC_REVIEW_ENGINE.md", 7000)),
    ),
    ("mafia", "audit_logic"): (
        "04_auditor_mafia",
        (
            ("FORENSIC_SCORE_RUBRIC.md", 3700),
            ("LOGIC_CHECKLIST.md", 4800),
            ("FORENSIC_REVIEW_ENGINE.md", 6300),
            ("V2_0_QA_REPAIR_PROTOCOL.md", 3000),
        ),
    ),
    ("padre_mx", "audit_quality"): (
        "04_kiem_dinh_kich_ban_padre_mx",
        (("ROUND2_LISTENER_CHECKLIST.md", 6000), ("MEXICO_REALITY_GUARD.md", 6000)),
    ),
    ("homeless", "audit_quality"): (
        "04_auditor_homeless",
        (("HUMAN_PROSE_CHECKLIST.md", 5500), ("YOUTUBE_AUDIENCE_READINESS.md", 6000)),
    ),
    ("mafia", "audit_quality"): (
        "04_auditor_mafia",
        (("HUMAN_PROSE_CHECKLIST.md", 3300), ("YOUTUBE_AUDIENCE_READINESS.md", 3800)),
    ),
}


def get_script_length_profile(channel_key: str) -> Dict[str, Any]:
    return SCRIPT_LENGTH_PROFILES.get(
        str(channel_key or "padre_mx").strip().lower(),
        SCRIPT_LENGTH_PROFILES["padre_mx"],
    )


def normalize_script_text(text: str) -> str:
    return unicodedata.normalize("NFC", text or "").replace("\r\n", "\n").replace("\r", "\n")


def assemble_stages(stages: Dict[str, str]) -> str:
    return "\n\n".join((stages.get(k) or "").strip() for k in ("A", "B", "C")).strip()


def split_script_parts(text: str) -> Tuple[List[int], Dict[int, str]]:
    norm = normalize_script_text(text)
    matches = list(_HEADING_LINE_RX.finditer(norm))
    numbers = [int(m.group(1)) for m in matches]
    parts: Dict[int, str] = {}
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(norm)
        parts[int(match.group(1))] = norm[match.end() : end].strip("\n")
    return numbers, parts


def count_script_metrics(text: str) -> Dict[str, Any]:
    """Đếm theo đúng quy ước của skill: body bỏ dòng [PART N], từ theo regex của Mafia V2."""
    norm = normalize_script_text(text)
    numbers, parts = split_script_parts(norm)
    body = _HEADING_LINE_RX.sub("", norm).strip()
    joined = "\n".join(parts.values()) if parts else body
    heading_chars = sum(len(f"PART {n} — Part {n}") for n in numbers)
    return {
        "headings": numbers,
        "body_chars": len(body),
        "visible_chars": len(joined.replace("\n", "")) + heading_chars,
        "words": len(_WORD_RX.findall(joined)),
        "part_chars": {n: len(p.strip()) for n, p in parts.items()},
    }


def _metric_chars(metrics: Dict[str, Any], channel_key: str) -> int:
    key = "visible_chars" if str(channel_key).lower() == "mafia" else "body_chars"
    return int(metrics[key])


def _run_verifier_script(tool_path: Path, text: str) -> Tuple[Optional[bool], List[str]]:
    canonical = normalize_script_text(text).strip() + "\n"
    handle, temp_path = tempfile.mkstemp(prefix="script_gate_", suffix=".txt")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(canonical.encode("utf-8"))
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
        proc = subprocess.run(
            [sys.executable, "-B", "-I", str(tool_path), temp_path],
            capture_output=True,
            timeout=30,
            env=env,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        data = json.loads(proc.stdout.decode("utf-8", errors="replace"))
        return bool(data.get("pass")), [str(x) for x in data.get("failures", [])]
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return None, [f"Không chạy được công cụ kiểm tra: {exc}"]
    finally:
        try:
            os.unlink(temp_path)
        except OSError:
            pass


def _run_mafia_pipeline_check(tool_path: Path, text: str) -> Tuple[Optional[bool], List[str], List[str]]:
    try:
        spec = importlib.util.spec_from_file_location("maid_pipeline_release_gate", tool_path)
        if spec is None or spec.loader is None:
            return None, ["Không nạp được maid_pipeline.py"], []
        module = importlib.util.module_from_spec(spec)
        previous = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            spec.loader.exec_module(module)
        finally:
            sys.dont_write_bytecode = previous
        converted = _HEADING_LINE_RX.sub(
            lambda m: f"PART {m.group(1)} — Part {m.group(1)}",
            normalize_script_text(text).strip(),
        )
        metrics = module.metrics(converted)
        failures: List[str] = []
        warnings: List[str] = []
        for finding in module.length_findings(metrics):
            if finding.get("id") == "LENGTH_HARD":
                failures.append(str(finding.get("reason")))
            elif 44000 <= metrics["visible_characters"] <= 48000 and metrics["spoken_words"] < 8000:
                warnings.append(str(finding.get("reason")))
            else:
                failures.append(str(finding.get("reason")))
        return not failures, failures, warnings
    except Exception as exc:  # GateError của skill cũng là lỗi kịch bản cần báo lại.
        return False, [f"Kiểm tra Mafia không đạt: {exc}"], []


def run_machine_script_gate(full_script: str, channel_key: str, root_dir: Path) -> Dict[str, Any]:
    """Kiểm tra độ dài, cấu trúc bằng code; không đánh giá chất lượng văn."""
    profile = get_script_length_profile(channel_key)
    metrics = count_script_metrics(full_script)
    chars = _metric_chars(metrics, channel_key)
    failures: List[str] = []
    warnings: List[str] = []

    if metrics["headings"] != list(range(1, 8)):
        failures.append(f"Sai cấu trúc 7 PART: {metrics['headings']}")
    if not profile["total_min"] <= chars <= profile["total_max"]:
        failures.append(f"Độ dài {chars:,} ngoài {profile['total_min']:,}–{profile['total_max']:,} ký tự")
    short_parts = {n: c for n, c in metrics["part_chars"].items() if c < profile["min_part"]}
    if short_parts:
        failures.append(f"Có Part dưới {profile['min_part']:,} ký tự: {short_parts}")
    if profile["max_words"] and metrics["words"] > profile["max_words"]:
        failures.append(f"{metrics['words']:,} từ vượt giới hạn dưới 8.000 từ")
    word_range = profile.get("word_target_range")
    if word_range and not word_range[0] <= metrics["words"] <= word_range[1]:
        warnings.append(f"{metrics['words']:,} từ ngoài vùng khuyến nghị {word_range[0]:,}–{word_range[1]:,}")

    tool_path = Path(root_dir) / "adas_skills" / profile["verifier"]
    tool_status = "NOT_RUN"
    if not tool_path.is_file():
        failures.append(f"Thiếu công cụ kiểm tra: {profile['verifier']}")
    elif str(channel_key).lower() == "mafia":
        tool_ok, tool_failures, tool_warnings = _run_mafia_pipeline_check(tool_path, full_script)
        tool_status = "PASS" if tool_ok else ("NOT_RUN" if tool_ok is None else "FAIL")
        failures.extend(x for x in tool_failures if x not in failures)
        warnings.extend(x for x in tool_warnings if x not in warnings)
    else:
        tool_ok, tool_failures = _run_verifier_script(tool_path, full_script)
        tool_status = "PASS" if tool_ok else ("NOT_RUN" if tool_ok is None else "FAIL")
        failures.extend(x for x in tool_failures if x not in failures)

    return {
        "passed": not failures and tool_status == "PASS",
        "failures": failures,
        "warnings": warnings,
        "metrics": metrics,
        "chars": chars,
        "tool_status": tool_status,
    }


def _stage_and_part_targets(channel_key: str) -> Dict[int, Dict[str, int]]:
    """Tính ngân sách chuẩn từng [PART 1]..[PART 7] theo hồ sơ kênh."""
    profile = get_script_length_profile(channel_key)
    cfg = profile["stages"]
    result: Dict[int, Dict[str, int]] = {}
    for letter, p_nums in STAGE_PARTS.items():
        st_cfg = cfg[letter]
        cnt = max(1, len(p_nums))
        p_target = int(round(st_cfg["target"] / float(cnt), -2))
        p_min = max(int(st_cfg.get("part_floor") or profile.get("min_part") or 8500), int(round(st_cfg["min"] / float(cnt), -2)))
        p_max = int(round(st_cfg["max"] / float(cnt), -2))
        for p_no in p_nums:
            result[p_no] = {"stage": letter, "target": p_target, "min": p_min, "max": p_max}
    return result


def inspect_stage_part_lengths(
    stage_text: str, stage: str, channel_key: str, slack_ratio: float = 1.08
) -> Dict[str, Any]:
    """Kiểm tra ngay độ dài từng [PART N] bên trong 1 Stage vừa viết xong để sửa từng Part kịp thời."""
    st_up = str(stage or "A").strip().upper()
    expected = STAGE_PARTS.get(st_up, (1, 2))
    targets = _stage_and_part_targets(channel_key)
    profile = get_script_length_profile(channel_key)
    st_cfg = profile["stages"][st_up]

    norm = normalize_script_text(stage_text).strip()
    numbers, part_map = split_script_parts(norm)
    parts_info: List[Dict[str, Any]] = []
    stage_body_chars = 0
    for p_no in expected:
        p_body = (part_map.get(p_no) or "").strip()
        p_len = len(p_body)
        stage_body_chars += p_len
        t = targets[p_no]
        soft_max = int(round(t["max"] * slack_ratio))
        status = "ok"
        if p_len < t["min"]:
            status = "under"
        elif p_len > soft_max:
            status = "over"
        parts_info.append(
            {
                "part_num": p_no,
                "chars": p_len,
                "min": t["min"],
                "target": t["target"],
                "max": t["max"],
                "soft_max": soft_max,
                "status": status,
                "part_text": f"[PART {p_no}]\n\n{p_body}" if p_body else "",
            }
        )
    if not part_map and norm:
        stage_body_chars = len(_HEADING_LINE_RX.sub("", norm).strip())

    # Sắp xếp ưu tiên Part lệch xa mục tiêu nhất để sửa trước
    need_adjust = [
        p for p in parts_info if p["status"] in ("over", "under")
    ]
    need_adjust.sort(
        key=lambda x: abs(x["chars"] - x["target"]), reverse=True
    )
    return {
        "stage": st_up,
        "headings_valid": tuple(numbers) == expected,
        "headings_found": numbers,
        "stage_chars": stage_body_chars,
        "stage_min": int(st_cfg["min"]),
        "stage_target": int(st_cfg["target"]),
        "stage_max": int(st_cfg["max"]),
        "parts": parts_info,
        "need_adjust": need_adjust,
        "passed": (tuple(numbers) == expected and not need_adjust and int(st_cfg["min"]) <= stage_body_chars <= int(st_cfg["max"] * slack_ratio)),
    }


def _split_paragraphs_into_n_parts(body_text: str, part_nums: Tuple[int, ...]) -> str:
    """Chia văn bản thuần thành các `[PART N]` tại ranh giới đoạn văn tự nhiên khi file cũ bị mất nhãn."""
    norm = _HEADING_LINE_RX.sub("", normalize_script_text(body_text)).strip()
    if not norm:
        return ""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", norm) if p.strip()]
    k = len(part_nums)
    if len(paragraphs) < k:
        lines = [ln.strip() for ln in norm.splitlines() if ln.strip()]
        paragraphs = lines if len(lines) >= k else [norm]
    total_len = sum(len(p) for p in paragraphs)
    target_per = total_len / float(max(1, k))
    grouped: List[List[str]] = [[] for _ in range(k)]
    bucket_idx, cur_len = 0, 0
    for idx_p, para in enumerate(paragraphs):
        rem_paras = len(paragraphs) - idx_p
        rem_buckets = k - 1 - bucket_idx
        if bucket_idx < k - 1 and cur_len >= target_per * 0.88 and rem_paras > rem_buckets:
            bucket_idx += 1
            cur_len = 0
        grouped[bucket_idx].append(para)
        cur_len += len(para)
    out = []
    for p_no, grp in zip(part_nums, grouped):
        out.append(f"[PART {p_no}]\n\n" + ("\n\n".join(grp) if grp else ""))
    return "\n\n".join(out).strip()


def recover_stages_from_disk_texts(
    part_texts: Dict[str, str], full_fallback_text: str = ""
) -> Optional[Dict[str, str]]:
    """Khôi phục đủ 3 Stage A/B/C có đủ 7 nhãn `[PART 1]..[PART 7]` từ kịch bản cũ trên ổ cứng."""
    a_raw = normalize_script_text(part_texts.get("A") or "").strip()
    b_raw = normalize_script_text(part_texts.get("B") or "").strip()
    c_raw = normalize_script_text(part_texts.get("C") or "").strip()

    if a_raw and b_raw and c_raw:
        out: Dict[str, str] = {}
        for st_let, raw_s in (("A", a_raw), ("B", b_raw), ("C", c_raw)):
            expected = STAGE_PARTS[st_let]
            nums, _ = split_script_parts(raw_s)
            out[st_let] = raw_s if tuple(nums) == expected else _split_paragraphs_into_n_parts(raw_s, expected)
        return out

    full_norm = normalize_script_text(full_fallback_text).strip()
    if not full_norm:
        return None
    nums, part_map = split_script_parts(full_norm)
    if nums == list(range(1, 8)) and len(part_map) == 7:
        return {
            st_let: "\n\n".join(f"[PART {n}]\n\n{part_map[n].strip()}" for n in p_nums).strip()
            for st_let, p_nums in STAGE_PARTS.items()
        }

    # File cũ mất nhãn hoàn toàn (ví dụ script_clean.txt): tách đoạn văn tự nhiên theo tỷ lệ 2 : 3 : 2
    seven_text = _split_paragraphs_into_n_parts(full_norm, tuple(range(1, 8)))
    _, map7 = split_script_parts(seven_text)
    if len(map7) != 7:
        return None
    return {
        st_let: "\n\n".join(f"[PART {n}]\n\n{map7[n].strip()}" for n in p_nums).strip()
        for st_let, p_nums in STAGE_PARTS.items()
    }


def plan_part_resize(
    stages: Dict[str, str], channel_key: str, gate: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """Chọn đúng 1 [PART N] đang lệch xa đích nhất để thu gọn hoặc mở rộng độc lập (tỷ lệ thành công cao hơn sửa cả Stage)."""
    profile = get_script_length_profile(channel_key)
    metrics = gate.get("metrics") or {}
    if metrics.get("headings") != list(range(1, 8)):
        return None
    full_text = assemble_stages(stages)
    _, part_map = split_script_parts(full_text)
    if len(part_map) != 7:
        return None

    targets = _stage_and_part_targets(channel_key)
    chars = int(gate.get("chars") or 0)
    part_chars = {n: len(part_map[n].strip()) for n in range(1, 8)}

    for p_no in range(1, 8):
        if part_chars[p_no] < targets[p_no]["min"]:
            st_let = targets[p_no]["stage"]
            return {
                "stage": st_let,
                "part_num": p_no,
                "part_text": f"[PART {p_no}]\n\n{part_map[p_no]}",
                "part_chars": part_chars[p_no],
                "target_chars": targets[p_no]["target"],
                "action": "expand",
            }

    over_words = 0
    if profile.get("max_words") and metrics.get("words", 0) > profile["max_words"]:
        ratio = chars / max(1, int(metrics["words"]))
        over_words = int((int(metrics["words"]) - int(profile["target_words"])) * ratio)

    if chars > int(profile["total_max"]) or over_words > 0:
        excess = max(chars - int(profile["total_target"]), over_words)
        p_no = max(range(1, 8), key=lambda n: part_chars[n] - targets[n]["target"])
        over_part = part_chars[p_no] - targets[p_no]["target"]
        if over_part <= 400:
            return None
        reduce_amt = min(over_part, max(600, int(round(excess * 0.65))))
        target = max(targets[p_no]["min"] + 300, part_chars[p_no] - reduce_amt)
        if target >= part_chars[p_no] - 300:
            target = max(targets[p_no]["min"] + 300, targets[p_no]["target"])
        if target >= part_chars[p_no]:
            return None
        return {
            "stage": targets[p_no]["stage"],
            "part_num": p_no,
            "part_text": f"[PART {p_no}]\n\n{part_map[p_no]}",
            "part_chars": part_chars[p_no],
            "target_chars": int(target),
            "action": "condense",
        }

    if chars < int(profile["total_min"]):
        deficit = int(profile["total_target"]) - chars
        p_no = min(range(1, 8), key=lambda n: part_chars[n] - targets[n]["target"])
        add_amt = min(targets[p_no]["max"] - part_chars[p_no], max(600, int(round(deficit * 0.65))))
        target = min(targets[p_no]["max"], part_chars[p_no] + max(400, add_amt))
        if target <= part_chars[p_no]:
            return None
        return {
            "stage": targets[p_no]["stage"],
            "part_num": p_no,
            "part_text": f"[PART {p_no}]\n\n{part_map[p_no]}",
            "part_chars": part_chars[p_no],
            "target_chars": int(target),
            "action": "expand",
        }
    return None


def plan_shortest_part_expand(
    stages: Dict[str, str], channel_key: str, gate: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """Khi kịch bản bị THIẾU chữ (tổng hoặc một Part dưới sàn): chọn Part thiếu nhiều nhất để viết bù."""
    profile = get_script_length_profile(channel_key)
    metrics = gate.get("metrics") or {}
    if metrics.get("headings") != list(range(1, 8)):
        return None
    _, part_map = split_script_parts(assemble_stages(stages))
    if len(part_map) != 7:
        return None
    part_chars = {n: len(part_map[n].strip()) for n in range(1, 8)}
    below_floor = [n for n in range(1, 8) if part_chars[n] < int(profile["min_part"])]
    if not below_floor and int(gate.get("chars") or 0) >= int(profile["total_min"]):
        return None
    targets = _stage_and_part_targets(channel_key)
    p_no = min(below_floor or range(1, 8), key=lambda n: part_chars[n] - targets[n]["target"])
    # Dư 1.500 chữ tổng và 400 chữ ở Part để Vòng 2 còn chỗ cắt câu dài mà không tụt dưới sàn.
    need = max(
        int(profile["total_min"]) + 1500 - int(gate.get("chars") or 0),
        int(profile["min_part"]) + 400 - part_chars[p_no],
        800,
    )
    return {
        "stage": targets[p_no]["stage"],
        "part_num": p_no,
        "part_text": f"[PART {p_no}]\n\n{part_map[p_no]}",
        "part_chars": part_chars[p_no],
        "add_chars": min(int(need), 3600),
        "action": "expand",
    }


def apply_insert_patches(
    stages: Dict[str, str], patches: List[Dict[str, str]], stage: str, part_num: int
) -> Tuple[Dict[str, str], List[str], List[str]]:
    """Chỉ nhận bản vá CHÈN THÊM sau một đoạn có sẵn của đúng Part: giữ nguyên văn đoạn neo, không chèn sau đoạn kết."""
    updated = dict(stages)
    applied: List[str] = []
    failed: List[str] = []

    def _flat(text: str) -> str:
        return re.sub(r"\s+", " ", text).strip()

    for patch in patches:
        pid, old, new = patch["id"], _flat(patch["old"]), _flat(patch["new"])
        _, part_map = split_script_parts(normalize_script_text(updated.get(stage, "")).strip())
        body = _flat(part_map.get(int(part_num), ""))
        if patch["stage"] != stage or not old or body.count(old) != 1:
            failed.append(f"{pid}: đoạn neo không nằm đúng 1 lần trong [PART {part_num}]")
        elif not new.startswith(old) or len(new) - len(old) < 120:
            failed.append(f"{pid}: không giữ nguyên đoạn neo hoặc không chèn thêm")
        elif len(body) - (body.index(old) + len(old)) < 300:
            failed.append(f"{pid}: chèn vào đoạn kết của [PART {part_num}]")
        else:
            updated, ok, bad = apply_patch_ledger(updated, [patch])
            applied.extend(ok)
            failed.extend(bad)
    return updated, applied, failed


def stage_parts_have_endings(
    stage_text: str, stage: str, channel_key: str, min_ratio: float = 0.65
) -> bool:
    """Stage có đủ nhãn, Part nào cũng dài hơn `min_ratio` sàn và kết thúc bằng câu trọn vẹn (không bị cắt giữa câu)."""
    info = inspect_stage_part_lengths(stage_text, stage, channel_key)
    parts = info.get("parts") or []
    if not info.get("headings_valid") or not parts:
        return False
    stage_cfg = get_script_length_profile(channel_key)["stages"][str(stage).strip().upper()]
    floor = int(int(stage_cfg.get("part_floor") or 8500) * min_ratio)
    return all(
        int(it.get("chars") or 0) >= floor
        and re.search(r"[.!?…][\"'»”’)\]*_]*\s*$", str(it.get("part_text") or ""))
        for it in parts
    )


def replace_single_part_in_stage(
    stage_text: str, stage: str, part_num: int, new_part_text: str
) -> str:
    """Thay thế sạch nội dung của đúng 1 `[PART N]` trong Stage và giữ nguyên các Part còn lại."""
    norm_stage = normalize_script_text(stage_text).strip()
    numbers, part_map = split_script_parts(norm_stage)
    expected = STAGE_PARTS.get(stage.upper(), ())
    if not expected or tuple(numbers) != expected or part_num not in part_map:
        return stage_text
    _, new_parts = split_script_parts(normalize_script_text(new_part_text).strip())
    body_new = new_parts.get(part_num)
    if body_new is None:
        body_new = _HEADING_LINE_RX.sub("", normalize_script_text(new_part_text)).strip()
    part_map[part_num] = body_new.strip()
    rebuilt = [f"[PART {n}]\n\n{part_map[n].strip()}" for n in expected]
    return "\n\n".join(rebuilt).strip()


def plan_stage_resize(
    stages: Dict[str, str], channel_key: str, gate: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """Chọn đúng một Stage cần viết gọn hoặc mở rộng; trả về None nếu lỗi không phải độ dài."""
    profile = get_script_length_profile(channel_key)
    metrics = gate["metrics"]
    if metrics["headings"] != list(range(1, 8)):
        return None
    chars = int(gate["chars"])
    current = {k: len(normalize_script_text(v).strip()) for k, v in stages.items()}
    cfg = profile["stages"]

    for part, size in sorted(metrics["part_chars"].items()):
        if size < profile["min_part"]:
            letter = next(k for k, nums in STAGE_PARTS.items() if part in nums)
            target = min(cfg[letter]["max"], current[letter] + profile["min_part"] - size + 400)
            return {"stage": letter, "target_chars": target, "action": "expand"}

    over_words = 0
    if profile["max_words"] and metrics["words"] > profile["max_words"]:
        ratio = chars / max(1, metrics["words"])
        over_words = int((metrics["words"] - profile["target_words"]) * ratio)
    if chars > profile["total_max"] or over_words > 0:
        excess = max(chars - profile["total_target"], over_words)
        letter = max(cfg, key=lambda k: current[k] - cfg[k]["target"])
        target = max(cfg[letter]["min"], current[letter] - excess)
        if target >= current[letter]:
            return None
        return {"stage": letter, "target_chars": target, "action": "condense"}
    if chars < profile["total_min"]:
        deficit = profile["total_target"] - chars
        letter = min(cfg, key=lambda k: current[k] - cfg[k]["target"])
        target = min(cfg[letter]["max"], current[letter] + deficit)
        if target <= current[letter]:
            return None
        return {"stage": letter, "target_chars": target, "action": "expand"}
    return None


def extract_resized_stage(
    response: str,
    stage: str,
    original: str,
    target_chars: int,
    clean_func: Callable[[str], str],
    previous_chars: Optional[int] = None,
    single_part_num: Optional[int] = None,
) -> Tuple[Optional[str], str]:
    """Chỉ nhận bản đủ marker, đúng nhãn Part, đúng độ dài và giữ đoạn kết.

    - Giữ tương thích ngược 100% khi `single_part_num=None` (biên tập nguyên Stage).
    - Khi truyền `single_part_num`, biên tập gọn riêng 1 `[PART N]` với độ chính xác rất cao.
    - Chấp nhận bản đi được >= 15% quãng đường tới đích (cùng phía) để lượt kế tiếp co/giãn tiếp thay vì vứt bỏ công sức.
    """
    match = re.search(
        r"@@(?:STAGE|PART)_BEGIN\s*(.*?)\s*@@(?:STAGE|PART)_END",
        response or "",
        re.S,
    )
    if not match:
        return None, "Phản hồi thiếu @@STAGE_BEGIN/@@STAGE_END hoặc @@PART_BEGIN/@@PART_END hoặc bị cắt giữa chừng"
    # Giao diện chat có thể gộp dòng nhãn với câu đầu tiên của Part.
    separated = re.sub(
        r"(?m)^[ \t]*\[\s*PART\s*([1-7])\s*\][ \t]+(?=\S)", r"[PART \1]\n", match.group(1)
    )
    cleaned = normalize_script_text(clean_func(separated)).strip()
    if single_part_num is not None:
        numbers, part_map = split_script_parts(cleaned)
        if not numbers and cleaned:
            cleaned = f"[PART {int(single_part_num)}]\n\n{cleaned}"
            numbers, part_map = split_script_parts(cleaned)
        if tuple(numbers) != (int(single_part_num),):
            return None, f"Sai nhãn Part mục tiêu [PART {single_part_num}]: {numbers}"
        size = len(part_map.get(int(single_part_num), "").strip())
    else:
        numbers, _ = split_script_parts(cleaned)
        if tuple(numbers) != STAGE_PARTS[stage]:
            return None, f"Sai nhãn Part của Stage {stage}: {numbers}"
        size = len(cleaned)

    in_window = int(target_chars * 0.86) <= size <= int(target_chars * 1.14)
    if not in_window:
        gap_before = abs(int(previous_chars or 0) - target_chars)
        gap_after = abs(size - target_chars)
        same_side = (size - target_chars) * (int(previous_chars or 0) - target_chars) > 0
        made_progress = (
            previous_chars is not None
            and gap_before > 0
            and gap_after <= gap_before * 0.85
            and (same_side or in_window)
        )
        if not made_progress:
            return None, f"Độ dài {size:,} lệch xa đích {target_chars:,}"

    old_tail = re.sub(r"\s+", " ", normalize_script_text(original).strip())[-260:]
    new_tail = re.sub(r"\s+", " ", cleaned)[-360:]
    matcher = difflib.SequenceMatcher(None, old_tail, new_tail, autojunk=False)
    longest_tail_hit = matcher.find_longest_match(0, len(old_tail), 0, len(new_tail)).size
    # Khi model rút câu cuối gọn hơn, giữ ngưỡng 22 ký tự hoặc tỷ lệ từ chung >= 45% cuối đoạn.
    old_words = set(w.lower() for w in _WORD_RX.findall(old_tail[-140:]) if len(w) >= 3)
    new_words = set(w.lower() for w in _WORD_RX.findall(new_tail[-180:]) if len(w) >= 3)
    tail_word_overlap = (len(old_words & new_words) / float(max(1, len(old_words)))) if old_words else 1.0
    if longest_tail_hit < 22 and tail_word_overlap < 0.45:
        return None, "Bản mới không giữ đoạn kết"
    return cleaned, ""


def parse_qa_verdict(text: str) -> Optional[Dict[str, Any]]:
    """Đọc kết luận máy `QA_VERDICT: {...}` cuối cùng hợp lệ trong phản hồi."""
    normalized = (text or "").replace("“", '"').replace("”", '"')
    for raw in reversed(re.findall(r"QA_VERDICT\s*[:=]\s*(\{[^{}]*\})", normalized)):
        try:
            data = json.loads(raw)
            status = str(data.get("status", "")).strip().upper()
            if status not in ("PASS", "NEEDS_REPAIR", "FAIL"):
                continue
            return {
                "status": status,
                "score": int(data.get("score", 0)),
                "p0": int(data.get("p0", 0)),
                "p1": int(data.get("p1", 0)),
                "remaining_issues": int(data.get("remaining_issues", 0)),
            }
        except (ValueError, TypeError):
            continue
    return None


def extract_patch_ledger(text: str) -> Tuple[List[Dict[str, str]], int]:
    """Trả về các bản vá hoàn chỉnh và số khối bị cắt dở."""
    body = normalize_script_text(text)
    patches: List[Dict[str, str]] = []
    # Không phụ thuộc xuống dòng vì giao diện chat có thể gộp các dòng liền nhau.
    pattern = re.compile(
        r"@@PATCH\s+(\S+)\s+STAGE=([ABC])\s+@@OLD\s+(.*?)\s+@@NEW\s*(.*?)\s*@@END",
        re.S | re.I,
    )
    for match in pattern.finditer(body):
        patches.append(
            {
                "id": match.group(1),
                "stage": match.group(2).upper(),
                "old": match.group(3).strip(),
                "new": match.group(4).strip(),
            }
        )
    # Chỉ đếm khối vá thật. Tiêu đề kiểu "CÁC BẢN VÁ (@@PATCH)" hay lời giải thích có nhắc tới
    # @@PATCH không phải là khối bị cắt dở.
    segments = re.split(r"@@PATCH\b", body, flags=re.I)[1:]
    opened = 0
    for idx, segment in enumerate(segments):
        has_stage = re.match(r"\s+\S+\s+STAGE\b", segment, re.I)
        has_id = re.match(r"\s+[A-Za-z]{0,3}\d+\b", segment)
        has_old = re.search(r"@@OLD\b", segment, re.I)
        cut_at_end = idx == len(segments) - 1 and len(segment.strip()) <= 24
        if has_stage or (has_id and (has_old or cut_at_end)) or re.match(r"\s+@@OLD\b", segment, re.I):
            opened += 1
    return patches, max(0, opened - len(patches))


def apply_patch_ledger(
    stages: Dict[str, str], patches: List[Dict[str, str]]
) -> Tuple[Dict[str, str], List[str], List[str]]:
    """Chỉ thay đúng đoạn nguyên văn xuất hiện một lần; đoạn đã đạt không bị đụng tới."""
    updated = {k: normalize_script_text(v) for k, v in stages.items()}
    applied: List[str] = []
    failed: List[str] = []
    for patch in patches:
        pid, old, new = patch["id"], patch["old"], patch["new"]
        stage_text = updated.get(patch["stage"], "")
        if len(old) < _MIN_PATCH_ANCHOR_CHARS or len(old) > _MAX_PATCH_CHARS or len(new) > _MAX_PATCH_CHARS:
            failed.append(f"{pid}: độ dài đoạn sửa không hợp lệ")
            continue
        if _HEADING_LINE_RX.search(old) or _HEADING_LINE_RX.search(new) or "[PART" in new.upper():
            failed.append(f"{pid}: không được sửa nhãn PART")
            continue
        flexible = r"\s+".join(re.escape(token) for token in old.split())
        found = list(re.finditer(flexible, stage_text))
        if len(found) != 1:
            failed.append(f"{pid}: đoạn gốc xuất hiện {len(found)} lần")
            continue
        start, end = found[0].span()
        updated[patch["stage"]] = stage_text[:start] + new + stage_text[end:]
        applied.append(pid)
    return updated, applied, failed


def build_reference_block(root_dir: Path, channel_key: str, step: str) -> str:
    """Gửi bản rút gọn của tài liệu cốt lõi theo từng bước, không nhồi toàn bộ thư viện."""
    bundle = _REFERENCE_BUNDLES.get((str(channel_key).lower(), step))
    if not bundle:
        return ""
    folder, items = bundle
    blocks: List[str] = []
    for file_name, cap in items:
        rel = Path("adas_skills") / folder / "references" / file_name
        path = Path(root_dir) / rel
        if not path.exists():
            # Cùng cách dò với _load_skill_markdown khi mã nguồn nằm trong thư mục con `app`.
            path = Path(root_dir) / "app" / rel
        try:
            content = path.read_text(encoding="utf-8-sig").strip()
        except OSError:
            continue
        if len(content) > cap:
            cut = content.rfind("\n\n", 0, cap)
            content = content[: cut if cut > cap * 0.6 else cap].rstrip() + "\n[... phần sau được rút gọn ...]"
        blocks.append(f"--- TÀI LIỆU: {file_name} ---\n{content}")
    if not blocks:
        return ""
    return "\n\n========== TÀI LIỆU CỐT LÕI CỦA SKILL ==========\n" + "\n\n".join(blocks) + "\n================================================"


def build_runtime_adapter(channel_key: str, step: str) -> str:
    """Giải thích điều kiện chạy thật trong app để skill không tự nhận đã chạy công cụ."""
    profile = get_script_length_profile(channel_key)
    lines = [
        "",
        "",
        "========== QUY TẮC CHẠY TRONG ỨNG DỤNG (ƯU TIÊN CAO HƠN SKILL KHI MÂU THUẪN) ==========",
        "- Bạn đang ở ChatGPT Web, không có file cục bộ. Bỏ qua các lệnh `python scripts/...`, không tạo file và không tuyên bố đã chạy công cụ, đã lưu file hay đã khóa SHA.",
        "- Ứng dụng tự đếm ký tự, đếm từ và chạy công cụ kiểm tra sau khi nhận văn bản. Chỉ dùng các tài liệu được đính kèm trong tin nhắn này.",
        "- Ứng dụng luôn sản xuất đúng 7 PART `[PART 1]`..`[PART 7]`, viết theo 3 Stage: A = PART 1–2, B = PART 3–5, C = PART 6–7.",
        f"- Độ dài toàn kịch bản: {profile['total_min']:,}–{profile['total_max']:,} ký tự.",
    ]
    if profile.get("max_words"):
        low, high = profile["word_target_range"]
        lines.append(
            f"- Bắt buộc dưới 8.000 từ, nhắm {low:,}–{high:,} từ. Quy tắc độ dài này thay cho mọi con số 70.000–80.000 hoặc yêu cầu số Beat khác."
        )
        lines.append("- Quy tắc viết trọn trong một phản hồi không áp dụng vì ứng dụng chia 3 Stage.")
    if str(channel_key).lower() == "padre_mx":
        if step == "outline":
            lines.extend(
                [
                    "- Chữ 'Bảng', 'Matrix', 'Ledger' trong yêu cầu đều xuất thành các dòng gạch đầu dòng ngăn bằng `|`. TUYỆT ĐỐI KHÔNG dùng bảng Markdown vì khi chép về các cột bị dính chữ.",
                    "- Công chứng, di chúc, hợp đồng, sao kê trong yêu cầu chỉ là ví dụ; chỉ dùng loại hợp với câu chuyện này.",
                    "- Bắt buộc có `STRESS_TEST` đủ 12 dòng `ATTACK` (lỗ hổng thật của bản nháp và cách đã sửa trên cảnh), `PREFLIGHT_RESULT` G1–G12 kèm bằng chứng và khối `PART_LOCK` trong cả 7 Part.",
                    "- Giữ đúng ngân sách phức tạp của skill: ít mốc giờ, con số, giấy tờ và đồ vật; độ dài đến từ cảnh sâu.",
                ]
            )
        elif step == "writer":
            lines.extend(
                [
                    "- Toàn bộ luật của skill này áp dụng cho cả Stage A, B và C; các tin nhắn Stage B/C sau không gửi lại skill. Mỗi Stage đều phải bám `PART_LOCK` và tự kiểm thầm trước khi xuất.",
                    "- Khi lệnh của Stage nhắc công chứng, pháp lý, vật chứng: chỉ viết những gì dàn ý thật sự có, không tự thêm cảnh công chứng hay giấy tờ.",
                ]
            )
        elif step == "audit":
            lines.append(
                "- In đủ phần đối chiếu TRƯỚC khi viết bản vá và chấm điểm; các cặp trích dẫn phải lấy từ hai Part khác nhau để tìm mâu thuẫn. Không để lại NGHI VẤN. Không dùng bảng Markdown."
            )
    if step == "audit":
        lines.append("- Giám khảo không viết lại cả Part hay Stage. Mọi sửa đổi phải ở dạng bản vá đúng định dạng bên dưới.")
    lines.append("=" * 86)
    return "\n".join(lines)


def build_audit_output_contract(channel_key: str, allow_patches: bool = True) -> str:
    profile = get_script_length_profile(channel_key)
    score_rule = (
        f"score >= {profile['score_min']}"
        if profile.get("score_min") is not None
        else "không còn lỗi có thể hành động"
    )
    lines = ["ĐỊNH DẠNG ĐẦU RA BẮT BUỘC:", "1. Liệt kê lỗi đã xác nhận theo mức P0/P1/P2/P3, kèm trích dẫn và nguyên nhân."]
    verdict_step = 4 if allow_patches else 3
    if allow_patches:
        lines.extend(
            [
                "2. Chỉ sửa đúng đoạn lỗi. Mỗi bản vá viết thành một khối văn bản thường, không đặt trong bảng:",
                "@@PATCH L1 STAGE=B",
                "@@OLD",
                "(chép nguyên văn đoạn cần sửa, tối thiểu 30 ký tự, xuất hiện đúng 1 lần trong Stage đó)",
                "@@NEW",
                "(đoạn thay thế)",
                "@@END",
                "3. Không chép lại đoạn đã đạt, không sửa nhãn `[PART N]`, không làm tổng độ dài ra ngoài định mức.",
            ]
        )
    else:
        lines.append("2. Đây là lượt xác minh cuối: CHỈ ĐỌC, tuyệt đối không viết bản vá hay sửa văn bản.")
    lines.extend(
        [
            f"{verdict_step}. Dòng cuối cùng của phản hồi phải đúng một dòng JSON theo mẫu:",
            'QA_VERDICT: {"status":"<PASS|NEEDS_REPAIR|FAIL>","score":<0-100>,"p0":<số lỗi P0>,"p1":<số lỗi P1>,"remaining_issues":<số lỗi còn lại>}',
            "Thay mọi phần trong dấu <> bằng giá trị thật; chấm độc lập, không mặc định là đạt.",
            f"`status` chỉ được là PASS, NEEDS_REPAIR hoặc FAIL. Chỉ ghi PASS khi {score_rule} và không còn lỗi P0/P1. `remaining_issues` là số lỗi còn lại sau các bản vá của lượt này.",
        ]
    )
    return "\n".join(lines)


def drop_restarted_outline(channel_key: str, outline_text: str) -> Tuple[str, int]:
    """
    Gemini đôi khi bỏ dở dàn ý rồi viết lại từ đầu bằng MỘT TRUYỆN KHÁC ngay trong cùng câu trả lời.
    Chỉ giữ bản viết lại cuối cùng khi bản đó còn đủ [PART 1]..[PART 7]. Trả về (dàn ý, số ký tự đã bỏ).
    """
    text = outline_text or ""
    if str(channel_key).lower() != "padre_mx":
        return text, 0
    canon_hits = [m.start() for m in re.finditer(r"(?m)^\W*CANON_CONTINUITY_HANDOFF\b", text)]
    if len(canon_hits) < 2:
        return text, 0
    part_rx = re.compile(r"(?m)^\W{0,4}\[PART\s+([1-7])\]")
    marker_rx = re.compile(r"CURRENT_FINAL_TITLE|LOCKED_TITLE_PROMISE|LOCKED_TITLE|CREATIVE_DNA_SELECTION|STRESS_TEST")
    for idx in range(len(canon_hits) - 1, 0, -1):
        previous_canon, this_canon = canon_hits[idx - 1], canon_hits[idx]
        markers = [m.start() for m in marker_rx.finditer(text, previous_canon, this_canon)]
        if not markers:
            continue
        kept = text[markers[0] :]
        if [int(m.group(1)) for m in part_rx.finditer(kept)] != list(range(1, 8)):
            continue
        title = re.search(r"(?m)^\W*CURRENT_FINAL_TITLE\s*:.*$", text)
        if title and "CURRENT_FINAL_TITLE" not in kept[:400]:
            kept = title.group(0).strip() + "\n" + kept
        return kept, len(text) - len(kept)
    return text, 0


def count_repeated_paragraphs(text: str, min_chars: int = 45) -> int:
    """Đếm đoạn văn dài xuất hiện nguyên văn từ lần thứ hai trở đi (dấu hiệu AI viết lại nguyên một cảnh)."""
    seen = set()
    repeated = 0
    for para in normalize_script_text(text).split("\n"):
        key = re.sub(r"\s+", " ", para).strip().lower()
        if len(key) < min_chars:
            continue
        if key in seen:
            repeated += 1
        seen.add(key)
    return repeated


def build_script_scan_hints(channel_key: str, stages: Dict[str, str]) -> str:
    """Máy quét sẵn lỗi đếm được để QA không phải tự đếm: câu/đoạn dài, cụm lặp, nghe lén, mốc giờ, từ lặp (chỉ kênh Padre)."""
    if str(channel_key).lower() != "padre_mx":
        return ""
    _, part_map = split_script_parts(assemble_stages(stages))
    if not part_map:
        return ""
    word_rx = re.compile(r"[^\W\d_]+")
    long_sentences: List[str] = []
    long_paragraphs: List[str] = []
    eavesdrop: List[str] = []
    clock_times: List[str] = []
    repeated_words: List[str] = []
    phrase_places: Dict[str, List[Tuple[int, int]]] = {}
    eavesdrop_rx = re.compile(
        r"entreabiert\w+|entornad\w+|mal cerrada|sin que me vieran|sin hacer ruido|"
        r"(?:detrás|atrás) de (?:la|una) (?:puerta|cortina|pared)|por (?:la rendija|el hueco)|"
        r"(?:escuché|oí|alcancé a (?:oír|escuchar)) (?:la voz|las voces|a \w+ decir|una discusión)",
        re.I,
    )
    clock_rx = re.compile(
        r"(?:a las|eran las|dieron las|era la|a la) (?:una|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez|once|doce)\b"
        r"(?: (?:y|con) \w+| en punto| de la (?:mañana|tarde|noche))*|cuarto para las? \w+",
        re.I,
    )
    for part_num in sorted(part_map):
        body = part_map[part_num]
        low = body.lower()
        for para_idx, para in enumerate(p.strip() for p in body.split("\n") if p.strip()):
            words = word_rx.findall(para)
            if len(words) > 90:
                long_paragraphs.append(f'- P{part_num} ({len(words)} từ): "{" ".join(para.split()[:12])}…"')
            for sent in re.findall(r"[^.!?…]+[.!?…]+[»”\"]?|[^.!?…]+$", para):
                count = len(word_rx.findall(sent))
                if count > 35:
                    long_sentences.append(f'- P{part_num} ({count} từ): "{sent.strip()}"')
            lowered = [w.lower() for w in words]
            for i in range(len(lowered) - 5):
                phrase = " ".join(lowered[i : i + 6])
                places = phrase_places.setdefault(phrase, [])
                if not places or places[-1] != (part_num, para_idx):
                    places.append((part_num, para_idx))
        for hit in eavesdrop_rx.finditer(body):
            seg = re.sub(r"\s+", " ", body[max(0, hit.start() - 60) : hit.end() + 60])
            eavesdrop.append(f'- P{part_num}: "…{seg}…"')
        clock_times.extend(f"P{part_num}: {m.group(0)}" for m in clock_rx.finditer(body))
        for label, rx, limit in (
            ("despacio/lentamente", r"\bdespacio\b|\blentamente\b", 2),
            ("mirar/mirada", r"\bmir(?:ada|adas|é|ó|aba|ando|ándo\w+)\b", 5),
            ("manos", r"\bmanos?\b", 5),
            ("exacto/exactamente", r"\bexact\w+", 3),
            ("seco/en seco/de golpe", r"\bsec[oa]s?\b|\bde golpe\b", 3),
            ("silencio", r"\bsilencio\w*\b", 3),
            ("calma/firme", r"\bcalma\b|\bfirme\w*\b", 4),
            ("frío/helado", r"\bfr[ií][oa]s?\b|\bfrialdad\b|\bhelad\w+", 4),
        ):
            total = len(re.findall(rx, low))
            if total > limit:
                repeated_words.append(f"P{part_num} {label}: {total}")
    repeats: List[str] = []
    used: List[set] = []
    for phrase, places in sorted(phrase_places.items(), key=lambda kv: -len(kv[1])):
        if len(places) < 2:
            continue
        tokens = set(phrase.split())
        if any(len(tokens & prev) >= 4 for prev in used):
            continue
        used.append(tokens)
        repeats.append(f'- "{phrase}": ' + ", ".join(f"P{p}" for p, _ in places[:6]))
        if len(repeats) >= 10:
            break

    def _block(title: str, rows: List[str], cap: int) -> str:
        return f"{title}\n" + ("\n".join(rows[:cap]) if rows else "- Không có") + (
            f"\n- … còn {len(rows) - cap} mục khác" if len(rows) > cap else ""
        )

    return "\n\n".join(
        [
            "\n\n========== SỐ LIỆU MÁY QUÉT (ĐẾM CHÍNH XÁC, KHÔNG CẦN TỰ ĐẾM LẠI) ==========",
            _block("1. MỌI CÂU TRÊN 35 TỪ — phải vá từng câu, câu mới tối đa 28 từ:", long_sentences, 20),
            _block("2. ĐOẠN TRÊN 90 TỪ — tách đoạn khi hợp lý:", long_paragraphs, 10),
            _block("3. DẤU HIỆU NGHE LÉN HOẶC NGHE VỌNG — tự xác định đúng hay không; cả truyện chỉ được 1 lần:", eavesdrop, 14),
            _block("4. CỤM TỪ LẶP GIỮA CÁC ĐOẠN — chỉ sửa khi là kể lại hoặc đoạn kết thừa:", repeats, 10),
            "5. MỐC GIỜ CHÍNH XÁC (kiểm tra thời lượng từng việc): " + ("; ".join(clock_times[:24]) or "không có"),
            "6. TỪ LẶP NHIỀU TRONG MỘT PART — chỉ thay ở câu đọc lên thấy lặp: " + ("; ".join(repeated_words[:20]) or "không có"),
            "Số liệu này chỉ hỗ trợ phần ngôn ngữ. Lỗi logic vẫn phải tự tìm bằng cách đối chiếu các Part.",
            "=" * 78,
        ]
    )


def script_fingerprint(text: str) -> str:
    norm = _HEADING_LINE_RX.sub("", normalize_script_text(text))
    return hashlib.sha256(re.sub(r"\s+", " ", norm).strip().encode("utf-8")).hexdigest()


def build_pending_release_record(channel_key: str, script_text: str, reason: str) -> Dict[str, Any]:
    return {
        "schema": RELEASE_SCHEMA,
        "channel_key": channel_key,
        "release_decision": DECISION_PENDING,
        "script_fingerprint": script_fingerprint(script_text),
        "reasons": [reason],
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def decide_script_release(
    channel_key: str,
    script_text: str,
    machine_gate: Dict[str, Any],
    verdict: Optional[Dict[str, Any]],
    audit_error: str = "",
    patches_applied: int = 0,
    patches_failed: Optional[List[str]] = None,
    final_verify_ran: bool = False,
) -> Dict[str, Any]:
    profile = get_script_length_profile(channel_key)
    reasons: List[str] = list(machine_gate.get("failures") or [])
    decision = DECISION_READY

    if audit_error:
        reasons.append(f"Vòng kiểm định chưa hoàn tất: {audit_error[:180]}")
        decision = DECISION_PENDING
    elif not machine_gate.get("passed"):
        decision = DECISION_PENDING
    elif verdict is None:
        reasons.append("Không đọc được kết luận QA_VERDICT từ giám khảo")
        decision = DECISION_PENDING
    else:
        # Chế độ QA đúng 2 lượt (Logic + Truyền cảm/Giữ chân):
        # nếu lượt 2 vừa áp bản vá thành công (patches_applied > 0) và không có P0/P1 chưa vá hay lỗi bị chặn,
        # cho phép chốt đạt bằng kiểm tra cấu trúc máy mà không bắt gọi ChatGPT lượt 3.
        r2_clean_after_patches = (
            not final_verify_ran
            and patches_applied > 0
            and not (patches_failed or [])
            and verdict.get("p0", 0) == 0
            and verdict.get("p1", 0) == 0
            and verdict.get("remaining_issues", 0) == 0
        )
        if verdict["status"] != "PASS" and not r2_clean_after_patches:
            reasons.append(f"Giám khảo kết luận {verdict['status']}")
        if verdict["p0"] or verdict["p1"]:
            reasons.append(f"Còn lỗi nghiêm trọng: P0={verdict['p0']}, P1={verdict['p1']}")
        # Điểm và PASS của giám khảo giả định các bản vá đã vào kịch bản; cả lô không áp dụng được thì không được chốt đạt.
        # Chỉ cần 1 lỗi là chặn: patches_failed đếm dòng lỗi, "5 bản vá bị cắt dở" cũng chỉ là 1 dòng.
        if patches_applied == 0 and patches_failed:
            reasons.append(
                f"QA đề nghị sửa nhưng mọi bản vá đều không áp dụng được ({len(patches_failed)} lỗi) -> cần QA lại"
            )
        if verdict["remaining_issues"] and not r2_clean_after_patches:
            reasons.append(f"Còn {verdict['remaining_issues']} lỗi chưa xử lý")
        if (
            profile.get("score_min") is not None
            and verdict["score"] < profile["score_min"]
            and not r2_clean_after_patches
        ):
            reasons.append(f"Điểm {verdict['score']} dưới ngưỡng {profile['score_min']}")
        if reasons:
            decision = DECISION_NOT_READY

    return {
        "schema": RELEASE_SCHEMA,
        "channel_key": channel_key,
        "release_decision": decision,
        "script_fingerprint": script_fingerprint(script_text),
        "reasons": reasons,
        "warnings": list(machine_gate.get("warnings") or []),
        "machine_gate": {
            "passed": bool(machine_gate.get("passed")),
            "tool_status": machine_gate.get("tool_status"),
            "chars": machine_gate.get("chars"),
            "words": (machine_gate.get("metrics") or {}).get("words"),
        },
        "verdict": verdict,
        "patches_applied": patches_applied,
        "patches_failed": patches_failed or [],
        "final_verify_ran": final_verify_ran,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def write_script_release_record(proj_dir: Path, record: Dict[str, Any]) -> None:
    target = Path(proj_dir) / RELEASE_RECORD_NAME
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".json.tmp")
    temp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, target)


def read_script_release_record(proj_dir: Path) -> Optional[Dict[str, Any]]:
    path = Path(proj_dir) / RELEASE_RECORD_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("schema") == RELEASE_SCHEMA else None


def evaluate_render_gate(record: Optional[Dict[str, Any]], script_text: str) -> Dict[str, Any]:
    """Dự án cũ chưa có hồ sơ mới vẫn được render để không làm kẹt dữ liệu khách hàng."""
    if record is None:
        return {"allowed": True, "state": "LEGACY", "reason": ""}
    fingerprint = script_fingerprint(script_text)
    override = record.get("human_override")
    if isinstance(override, dict) and override.get("script_fingerprint") == fingerprint:
        return {"allowed": True, "state": "HUMAN_OVERRIDE", "reason": ""}
    if record.get("script_fingerprint") != fingerprint:
        return {
            "allowed": False,
            "state": "CHANGED",
            "reason": "Kịch bản đã thay đổi sau lần kiểm định",
        }
    decision = record.get("release_decision")
    if decision == DECISION_READY:
        return {"allowed": True, "state": DECISION_READY, "reason": ""}
    reasons = record.get("reasons") or []
    return {
        "allowed": False,
        "state": str(decision or DECISION_PENDING),
        "reason": "; ".join(str(x) for x in reasons[:3]) or "Chưa có kết luận kiểm định",
    }


def apply_human_override(proj_dir: Path, script_text: str) -> Optional[Dict[str, Any]]:
    """Ghi nhận người dùng chủ động cho render đúng phiên bản kịch bản này."""
    record = read_script_release_record(proj_dir)
    if record is None:
        return None
    record["human_override"] = {
        "script_fingerprint": script_fingerprint(script_text),
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    write_script_release_record(proj_dir, record)
    return record
