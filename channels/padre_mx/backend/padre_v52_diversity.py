# -*- coding: utf-8 -*-
"""
PADRE MX V5.2 — Controlled Diversity Layer Engine.
Tích hợp thư viện 80 trục / 545 lựa chọn gợi ý từ PADRE_MX_V5_2_DIVERSITY_ADDON:
- Sinh Design Seed tái lập (26 trục/seed) theo quota nhánh A(25%)/B(20%)/C(20%)/D(15%)/E(10%)/F(10%).
- Chặn trùng bộ ba cơ chế cốt lõi (`betrayal_mechanism|father_decision|payoff_type`) trước khi vào Dàn ý.
- Quản lý sổ đặt chỗ `RESERVED_CONCEPT` (tránh nhiều luồng AI viết trùng DNA khi chạy song song).
- Tính & xác minh `outline_sha256` khóa canon từ Stage A (Dàn ý) sang Stage B (Writer + QA).
"""

from __future__ import annotations

import hashlib
import json
import random
import threading
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


_ADDON_DIR_CANDIDATES = (
    lambda root: Path(root) / "adas_skills" / "V5_2_DIVERSITY_ADDON",
    lambda root: Path(root) / "adas_skills" / "01_tieu_de_padre_mx" / "references",
    lambda root: Path(root) / "adas_skills" / "02_gian_y_padre_mx" / "references",
)

# Bản đồ ràng buộc tương thích theo nhánh (đồng bộ từ diversity_seed_sampler.py)
BRANCH_ALLOWED: Dict[str, Dict[str, List[int]]] = {
    "A": {
        "betrayal_mechanism": [1, 3, 4, 7, 10, 14, 15],
        "asset_type": [1, 3, 4, 6, 8, 14],
        "legal_power_basis": [1, 2, 6, 10, 11],
        "father_decision": [1, 8, 9, 11, 12, 14],
        "payoff_type": [2, 4, 5, 7, 8, 12, 13],
    },
    "B": {
        "betrayal_mechanism": [1, 3, 4, 7, 10, 14],
        "asset_type": [1, 2, 4, 6, 8],
        "legal_power_basis": [1, 2, 6, 9, 11, 12],
        "father_decision": [2, 4, 8, 9, 11, 12],
        "payoff_type": [2, 4, 6, 7, 8, 13],
    },
    "C": {
        "betrayal_mechanism": [1, 2, 6, 8, 9, 11, 12, 16],
        "asset_type": [4, 5, 7, 8, 11, 12],
        "legal_power_basis": [2, 3, 5, 8, 11],
        "father_decision": [2, 3, 7, 8, 9, 13],
        "payoff_type": [1, 4, 10, 11, 12],
    },
    "D": {
        "betrayal_mechanism": [1, 5, 7, 9, 13],
        "asset_type": [3, 4, 9, 10, 13],
        "legal_power_basis": [2, 4, 7, 11, 12],
        "father_decision": [4, 5, 7, 9, 10, 13],
        "payoff_type": [3, 5, 8, 9, 12],
    },
    "E": {
        "betrayal_mechanism": [1, 7, 8, 10],
        "asset_type": [1, 2, 7, 11, 12, 13],
        "legal_power_basis": [2, 3, 4, 8, 10],
        "father_decision": [2, 3, 4, 7, 12, 13],
        "payoff_type": [7, 8, 10, 11, 12, 13],
    },
    "F": {
        "betrayal_mechanism": [2, 3, 6, 7, 11, 12, 14],
        "asset_type": [1, 3, 7, 9, 11, 12],
        "legal_power_basis": [2, 4, 5, 7, 8, 9],
        "father_decision": [2, 5, 8, 9, 10, 13],
        "payoff_type": [3, 4, 5, 7, 9, 12],
    },
}

REQUIRED_CORE_AXES: Tuple[str, ...] = (
    "relationship_configuration",
    "antagonist_motive",
    "father_imperfection",
    "father_reason_endure",
    "betrayal_mechanism",
    "asset_type",
    "legal_power_basis",
    "evidence_origin",
    "father_decision",
    "antagonist_countermove",
    "payoff_type",
    "ending_cost",
    "narrative_mode",
    "hook_pattern",
    "revelation_order",
    "professional_world",
    "setting_state",
)

OPTIONAL_AXIS_GROUPS: Tuple[Tuple[str, int], ...] = (
    ("NARRATIVE_ARCHITECTURE", 1),
    ("WORLD_AND_CONTEXT", 2),
    ("SCENE_EXECUTION", 2),
    ("RELATIONAL_COMPLEXITY", 2),
    ("RHYTHM_AND_PART_BALANCE", 1),
)

_LOCK = threading.RLock()
_AXES_CACHE: Dict[str, Dict[str, Any]] = {}


def _find_addon_dir(root_dir: Path) -> Path:
    root = Path(root_dir)
    for fn in _ADDON_DIR_CANDIDATES:
        d = fn(root)
        if (d / "DIVERSITY_AXES_80.json").is_file():
            return d
    fallback = Path(__file__).resolve().parent.parent / "adas_skills" / "V5_2_DIVERSITY_ADDON"
    if (fallback / "DIVERSITY_AXES_80.json").is_file():
        return fallback
    raise FileNotFoundError("Không tìm thấy file DIVERSITY_AXES_80.json của bộ PADRE MX V5.2!")


def load_v52_axes_config(root_dir: Path) -> Dict[str, Any]:
    addon_dir = _find_addon_dir(root_dir)
    key = str(addon_dir.resolve())
    with _LOCK:
        if key not in _AXES_CACHE:
            cfg = json.loads((addon_dir / "DIVERSITY_AXES_80.json").read_text(encoding="utf-8"))
            cfg["_axes_by_id"] = {a["id"]: a for a in cfg.get("axes", [])}
            _AXES_CACHE[key] = cfg
        return _AXES_CACHE[key]


def load_v52_rule_doc(root_dir: Path, filename: str) -> str:
    try:
        addon_dir = _find_addon_dir(root_dir)
        p = addon_dir / filename
        if p.is_file():
            return p.read_text(encoding="utf-8-sig").strip()
    except Exception:
        pass
    return ""


def norm_profile(profile: Optional[Dict[str, Any]]) -> Dict[str, str]:
    if not isinstance(profile, dict):
        return {}
    return {
        str(k): str(v)
        for k, v in profile.items()
        if isinstance(k, str) and v is not None and str(v).strip()
    }


def core_signature(branch: str, profile: Dict[str, str]) -> str:
    b = str(branch or profile.get("primary_branch") or "A").strip().upper()
    parts = [
        b,
        str(profile.get("betrayal_mechanism", "")),
        str(profile.get("father_decision", "")),
        str(profile.get("payoff_type", "")),
    ]
    return "|".join(parts)


def compute_outline_sha256(outline_text: str) -> str:
    norm = "\n".join(line.rstrip() for line in (outline_text or "").replace("\r\n", "\n").splitlines()).strip()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def verify_outline_sha256(proj_dir: Path, outline_text: str) -> Tuple[bool, str, str]:
    """Kiểm tra SHA Dàn ý Stage A trước khi Stage B chạy (chống sửa trộm canon khi đang viết)."""
    proj_dir = Path(proj_dir)
    cand_f = proj_dir / "candidate_v52.json"
    sha_f = proj_dir / "outline_sha256.txt"
    actual = compute_outline_sha256(outline_text)
    expected = ""
    if sha_f.is_file():
        expected = sha_f.read_text(encoding="utf-8", errors="ignore").strip()
    elif cand_f.is_file():
        try:
            obj = json.loads(cand_f.read_text(encoding="utf-8"))
            expected = str(obj.get("outline_sha256") or "").strip()
        except Exception:
            expected = ""
    if not expected:
        return True, actual, actual
    return (expected == actual), expected, actual


def persist_outline_handoff_lock(
    proj_dir: Path,
    ma_id: str,
    outline_text: str,
    candidate_v52: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    proj_dir = Path(proj_dir)
    proj_dir.mkdir(parents=True, exist_ok=True)
    outline_sha = compute_outline_sha256(outline_text)
    (proj_dir / "outline_sha256.txt").write_text(outline_sha + "\n", encoding="utf-8")

    cand_file = proj_dir / "candidate_v52.json"
    existing: Dict[str, Any] = {}
    if cand_file.is_file():
        try:
            loaded = json.loads(cand_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except Exception:
            existing = {}

    if isinstance(candidate_v52, dict) and candidate_v52:
        existing.update(candidate_v52)
    existing.setdefault("diversity_engine_version", "5.2.0")
    existing["ma_id"] = ma_id
    existing["outline_sha256"] = outline_sha
    existing["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    if "diversity_seed_id" not in existing:
        existing["diversity_seed_id"] = f"V52-{ma_id}"
    existing.setdefault("portfolio_coverage", "NO_PORTFOLIO_PROVIDED")
    existing.setdefault("causal_validation_status", "STAGE_A_OUTLINE_LOCKED")
    cand_file.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
    return existing


def load_portfolio_dna_rows(
    root_dir: Path,
    extra_archive_items: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Thu thập toàn bộ `diversity_profile` / `candidate_v52.json` & `RESERVED_CONCEPT` hiện có trên kho."""
    root_dir = Path(root_dir)
    rows: List[Dict[str, Any]] = []
    seen_ids: set = set()

    for proj_sub in ("projects_kho", "projects"):
        p_root = root_dir / proj_sub
        if not p_root.is_dir():
            continue
        for c_file in p_root.glob("*/candidate_v52.json"):
            try:
                obj = json.loads(c_file.read_text(encoding="utf-8"))
                if isinstance(obj, dict) and (obj.get("diversity_profile") or obj.get("design_axes_selected")):
                    mid = str(obj.get("ma_id") or c_file.parent.name)
                    seen_ids.add(mid)
                    rows.append(obj)
            except Exception:
                pass

    res_file = root_dir / "lich_su_truyen" / "v52_reserved_concepts.json"
    if res_file.is_file():
        try:
            res_map = json.loads(res_file.read_text(encoding="utf-8"))
            if isinstance(res_map, dict):
                for mid, obj in res_map.items():
                    if mid not in seen_ids and isinstance(obj, dict):
                        seen_ids.add(mid)
                        rows.append(obj)
        except Exception:
            pass

    if extra_archive_items:
        for it in extra_archive_items:
            if not isinstance(it, dict):
                continue
            prof = it.get("diversity_profile") or it.get("design_axes_selected") or it.get("candidate_v52", {}).get("diversity_profile")
            sid = str(it.get("story_id") or it.get("ma_id") or "")
            if prof and sid not in seen_ids:
                seen_ids.add(sid)
                rows.append({"ma_id": sid, "diversity_profile": prof, "primary_branch": it.get("primary_branch") or prof.get("primary_branch")})
    return rows


def reserve_concept(root_dir: Path, ma_id: str, candidate: Dict[str, Any]) -> None:
    """Đánh dấu `RESERVED_CONCEPT` ngay khi chọn để các luồng AI song song không dùng trùng Core DNA."""
    res_file = Path(root_dir) / "lich_su_truyen" / "v52_reserved_concepts.json"
    res_file.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        data: Dict[str, Any] = {}
        if res_file.is_file():
            try:
                loaded = json.loads(res_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:
                data = {}
        entry = dict(candidate or {})
        entry["ma_id"] = ma_id
        entry["status"] = "RESERVED_CONCEPT"
        entry["reserved_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        data[ma_id] = entry
        res_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def check_hard_triple_collision(
    candidate_profile: Dict[str, Any],
    portfolio_rows: List[Dict[str, Any]],
    branch: str = "",
) -> Tuple[bool, Optional[str]]:
    """Kiểm tra va chạm cứng (Hard Triple Collision) trên bộ ba `betrayal_mechanism + father_decision + payoff_type`."""
    raw_cand = candidate_profile if isinstance(candidate_profile, dict) else {}
    inner = raw_cand.get("diversity_profile") or raw_cand.get("design_axes_selected") or raw_cand
    prof = norm_profile(inner)
    if not all(k in prof for k in ("betrayal_mechanism", "father_decision", "payoff_type")):
        return False, None
    br = str(branch or raw_cand.get("primary_branch") or raw_cand.get("branch") or prof.get("primary_branch") or "A").strip().upper()
    target_sig = core_signature(br, prof)
    for row in portfolio_rows or []:
        rp = norm_profile(row.get("diversity_profile") or row.get("design_axes_selected") or row.get("story_dna"))
        if not all(k in rp for k in ("betrayal_mechanism", "father_decision", "payoff_type")):
            continue
        rbr = str(row.get("primary_branch") or row.get("branch") or rp.get("primary_branch") or "A").strip().upper()
        if core_signature(rbr, rp) == target_sig:
            return True, str(row.get("ma_id") or row.get("design_seed_id") or row.get("story_id") or target_sig)
    return False, None


def _allocate_branches(cfg: Dict[str, Any], count: int, branch_override: Optional[str] = None) -> List[str]:
    if branch_override and branch_override in "ABCDEF":
        return [branch_override] * count
    ratios = cfg.get("target_branch_ratios") or {"A": 0.25, "B": 0.20, "C": 0.20, "D": 0.15, "E": 0.10, "F": 0.10}
    floors = {k: int(count * r) for k, r in ratios.items()}
    remaining = count - sum(floors.values())
    keys_order = list(ratios.keys())
    order = sorted(keys_order, key=lambda k: (count * ratios[k] - floors[k], -keys_order.index(k)), reverse=True)
    for k in order[:remaining]:
        floors[k] += 1
    out: List[str] = []
    for k in keys_order:
        out.extend([k] * floors[k])
    return out


def sample_v52_design_seeds(
    root_dir: Path,
    count: int = 20,
    seed: int = 20261204,
    branch: Optional[str] = None,
    portfolio_rows: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Sinh batch `Design Seeds` V5.2 (26 trục / 80 trục, không trùng Core Triple, ưu tiên mã hiếm)."""
    count = max(1, min(500, int(count or 20)))
    cfg = load_v52_axes_config(root_dir)
    ax_by_id: Dict[str, Dict[str, Any]] = cfg["_axes_by_id"]
    rng = random.Random(int(seed))

    rows = portfolio_rows if portfolio_rows is not None else load_portfolio_dna_rows(root_dir)
    coverage = "NO_PORTFOLIO_PROVIDED"
    if rows:
        complete = sum(bool(norm_profile(r.get("diversity_profile") or r.get("design_axes_selected"))) for r in rows)
        coverage = (
            "DECLARED_DNA_ROWS_AVAILABLE_NO_CORPUS_COMPLETENESS_PROOF"
            if complete == len(rows)
            else f"PARTIAL_DNA_COVERAGE_{complete}_OF_{len(rows)}"
        )

    counts: Dict[str, Counter] = defaultdict(Counter)
    seen_core: set = set()
    existing_profiles: set = set()
    for r in rows:
        rp = norm_profile(r.get("diversity_profile") or r.get("design_axes_selected") or r.get("story_dna"))
        for k, v in rp.items():
            if k in ax_by_id:
                counts[k][v] += 1
        br_r = str(r.get("branch") or r.get("primary_branch") or rp.get("primary_branch") or "").strip().upper()
        if br_r in "ABCDEF" and all(k in rp for k in ("betrayal_mechanism", "father_decision", "payoff_type")):
            seen_core.add(core_signature(br_r, rp))
        if rp:
            existing_profiles.add(hashlib.sha256(json.dumps(rp, sort_keys=True, ensure_ascii=False).encode()).hexdigest())

    branches = _allocate_branches(cfg, count, branch)
    rng.shuffle(branches)

    seeds_out: List[Dict[str, Any]] = []
    skipped = 0
    high_weight_axes = (
        "betrayal_mechanism",
        "father_decision",
        "payoff_type",
        "antagonist_motive",
        "legal_power_basis",
        "narrative_mode",
        "revelation_order",
    )

    for j, br in enumerate(branches):
        pool = []
        for _ in range(250):
            prof: Dict[str, str] = {"primary_branch": br}
            selected = set(REQUIRED_CORE_AXES)
            for grp_name, grp_cnt in OPTIONAL_AXIS_GROUPS:
                cands = [a["id"] for a in cfg["axes"] if a.get("group") == grp_name and a["id"] not in selected]
                if cands:
                    selected.update(rng.sample(cands, k=min(grp_cnt, len(cands))))
            for axis_id in sorted(selected):
                ax = ax_by_id[axis_id]
                choices = ax["options"]
                idx_list = BRANCH_ALLOWED.get(br, {}).get(axis_id)
                if idx_list:
                    choices = [choices[i - 1] for i in idx_list if 1 <= i <= len(choices)]
                weights = [(1 + counts[axis_id][opt["code"]]) ** (-0.65) for opt in choices]
                picked = rng.choices(choices, weights=weights, k=1)[0]
                prof[axis_id] = picked["code"]
            core = core_signature(br, prof)
            full_sha = hashlib.sha256(json.dumps(prof, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            if core in seen_core or full_sha in existing_profiles:
                skipped += 1
                continue
            penalty = sum(counts[k][prof[k]] for k in high_weight_axes if k in prof) / max(1, len(high_weight_axes))
            pool.append((penalty, rng.random(), prof, core, full_sha))
            if len(pool) >= 6:
                break

        if not pool:
            raise RuntimeError(
                f"Đã cạn tổ hợp Core Triple mới cho nhánh {br} (mẫu #{j + 1}); cần mở rộng taxonomy chứ không hạ gate."
            )

        _, _, prof, core, full_sha = min(pool)
        seen_core.add(core)
        existing_profiles.add(full_sha)
        for k, v in prof.items():
            if k in ax_by_id:
                counts[k][v] += 1

        labels_vi = {
            k: next((o.get("label_vi", v) for o in ax_by_id[k]["options"] if o["code"] == v), v)
            for k, v in prof.items()
            if k in ax_by_id
        }
        labels_vi["primary_branch"] = br

        seeds_out.append({
            "diversity_engine_version": "5.2.0",
            "diversity_seed_id": f"V52-SEED-{j + 1:05d}",
            "seed_value": int(seed),
            "status": "SEED_ONLY_NOT_AUDITED",
            "primary_branch": br,
            "diversity_profile": prof,
            "design_axes_selected": prof,
            "selected_options_vi": labels_vi,
            "core_signature": core,
            "core_signature_sha256": hashlib.sha256(core.encode()).hexdigest(),
            "portfolio_coverage": coverage,
            "structural_novelty_claim": "Cần nêu >=3 khác biệt thuộc cơ chế phản bội, lựa chọn cha và hậu quả pháp lý.",
            "causal_validation_status": "NEEDS_HUMAN_AND_QA_REVIEW",
        })

    return {
        "ok": True,
        "seed": int(seed),
        "design_seed_count": len(seeds_out),
        "branch_distribution": dict(Counter(x["primary_branch"] for x in seeds_out)),
        "axis_count_available": len(ax_by_id),
        "selected_axes_per_seed": len(seeds_out[0]["diversity_profile"]) if seeds_out else 0,
        "portfolio_row_count": len(rows),
        "portfolio_coverage": coverage,
        "exact_core_collisions_in_output": 0,
        "retries_skipped": skipped,
        "seeds": seeds_out,
    }


def format_seed_brief_lines(seed_obj: Dict[str, Any]) -> str:
    """Chuyển 1 Design Seed V5.2 thành chỉ dẫn gọn để chèn vào Prompt Tab 3 / Stage A Dàn ý."""
    if not isinstance(seed_obj, dict):
        return ""
    labels = seed_obj.get("selected_options_vi") or {}
    prof = seed_obj.get("diversity_profile") or seed_obj.get("design_axes_selected") or {}
    sid = seed_obj.get("diversity_seed_id") or "V52-SEED"
    br = seed_obj.get("primary_branch") or prof.get("primary_branch") or "A"
    core_keys = (
        "relationship_configuration",
        "betrayal_mechanism",
        "asset_type",
        "legal_power_basis",
        "evidence_origin",
        "father_decision",
        "antagonist_countermove",
        "payoff_type",
        "ending_cost",
        "narrative_mode",
        "hook_pattern",
        "revelation_order",
        "professional_world",
        "setting_state",
    )
    lines = [f"- `DIVERSITY_SEED_ID`: {sid} | Nhánh `{br}` ({len(prof)} trục V5.2)"]
    for k in core_keys:
        if k in prof:
            desc = labels.get(k, prof[k])
            lines.append(f"  + {k}: `{prof[k]}` — {desc}")
    return "\n".join(lines)


def build_stage_a_v52_prompt_block(root_dir: Path, seed_or_candidate: Optional[Dict[str, Any]] = None) -> str:
    """Tạo khối chỉ dẫn Stage A V5.2 đặt cùng Prompt Dàn Ý Step 3."""
    rules = load_v52_rule_doc(root_dir, "PROMPT_APP_A_DIV_SELECTION.md")
    seed_block = format_seed_brief_lines(seed_or_candidate) if seed_or_candidate else ""
    parts = [
        "========== LỚP ĐA DẠNG HÓA CÓ KIỂM SOÁT (`PADRE MX V5.2` — STAGE A) ==========",
        rules or (
            "Tuân thủ V5.2: Không random vô lý quyền sở hữu/luật Mexico/mốc thời gian/ngôi kể. "
            "Tập trung thay đổi CƠ CHẾ PHẢN BỘI, LÝ DO CHA CHỊU ĐỰNG, QUYỀN SỞ HỮU PHÁP LÝ, "
            "QUYẾT ĐỊNH CÓ CÁI GIÁ CỦA CHA, BẰNG CHỨNG & HẬU QUẢ — không chỉ đổi tên hay đổi bang."
        ),
    ]
    if seed_block:
        parts.append("HẠT GIỐNG THIẾT KẾ ĐÃ CHỌN CHO MÃ NÀY (`RESERVED_CONCEPT` — BẮT BUỘC KIỂM TRA NHÂN QUẢ):\n" + seed_block)
    parts.append(
        "Yêu cầu khai báo cuối phần DNA của Dàn ý block ngắn `V52_DIVERSITY_HANDOFF` gồm: "
        "`diversity_seed_id`, `primary_branch`, `betrayal_mechanism`, `father_decision`, `payoff_type`, `structural_novelty_claim`."
    )
    parts.append("================================================================================")
    return "\n\n".join(parts)


def build_stage_b_v52_prompt_block(
    root_dir: Path,
    candidate_v52: Optional[Dict[str, Any]] = None,
    outline_sha256: str = "",
) -> str:
    """Tạo khối ràng buộc Stage B V5.2 đặt vào Prompt Viết KB Part A/B/C (cấm đổi canon đã khóa SHA)."""
    rules = load_v52_rule_doc(root_dir, "RULES_APP_B_SCENE_VARIATION.md")
    sha_line = f"- KHÓA ĐỐI CHIẾU STAGE A (`OUTLINE_SHA256`): `{outline_sha256}`\n" if outline_sha256 else ""
    seed_id = str((candidate_v52 or {}).get("diversity_seed_id") or "")
    seed_line = f"- `DIVERSITY_SEED_ID`: `{seed_id}`\n" if seed_id else ""
    return (
        "\n\n========== RÀNG BUỘC STAGE B V5.2 (`RULES_APP_B_SCENE_VARIATION`) ==========\n"
        f"{sha_line}{seed_line}"
        f"{rules or 'Không random lại cốt truyện, quyền sở hữu, twist, kết cục đã khóa ở Stage A. Chỉ đa dạng hóa nhịp cảnh & thoại theo canon.'}\n"
        "=============================================================================="
    )
