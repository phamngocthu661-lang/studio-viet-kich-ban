# -*- coding: utf-8 -*-
"""
Quản lý Pool ChatGPT Project (Project-Only Memory) & Ràng buộc 1 Tiêu đề = 1 Project cho Key Ông Già Mexico:
- Mỗi tài khoản ChatGPT chạy đồng thời tối đa `tabs_per_account` (mặc định 3) tab -> 3 Project-only khác nhau.
- Mỗi Project tối đa `max_items_per_cg_project` (mặc định 10) bài sạch; bài bị loại trùng / xóa tự trả slot.
- Khóa cứng 1 Tiêu đề (`ma_id`) = 1 (`bound_acc_id`, `bound_cg_project_id`, `bound_cg_project_url`), không nhảy nick/Project khác.
- Hỗ trợ thêm công tắc `run_qa_step5` (mặc định False cho nhanh, bật True để chạy QA Step 4/5 độc lập).
"""

from __future__ import annotations

import copy
import inspect
import json
import os
import re
import threading
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from shared import shared_chatgpt_profiles as scp


DEFAULT_ANTI_DUP_DIRECTIVE = (
    "[CHỈ THỊ BẮT BUỘC CHỐNG TRÙNG TRONG PROJECT — PADRE MX V5.2]\n"
    "Khi viết Dàn ý hoặc Kịch bản mới trong Project này:\n"
    "1. TUYỆT ĐỐI KHÔNG dùng lại dữ liệu, tên nhân vật (Don/Doña...), địa danh bang/colonia Mexico, nghề nghiệp, "
    "cơ chế giấy tờ/công chứng, xung đột gia đình, vật chứng hay lời thoại từ BẤT KỲ bài nào trước đó trong Project này.\n"
    "2. Mọi bài mới phải là câu chuyện es-MX mới hoàn toàn 100%, chỉ bám theo đúng Tiêu đề mới và Design Seed V5.2 bên dưới."
)

DEFAULT_PROJECT_WORKFLOW_CONFIG: Dict[str, Any] = {
    "use_project_only_workflow": True,
    "skip_step2_in_project_mode": True,
    "skip_step5_in_project_mode": True,
    "run_qa_step5": False,
    "generate_green_only_on_write": True,
    "auto_extract_d1_d10_web": True,
    "require_manual_outline_approval": True,
    "max_items_per_cg_project": 10,
    "tabs_per_account": 3,
    "anti_dup_project_directive": DEFAULT_ANTI_DUP_DIRECTIVE,
}

_CG_PROJECT_URL_RE = re.compile(r"/g/(g-p-[A-Za-z0-9_-]+)")
_CG_PROJECT_FALLBACK_RE = re.compile(r"/g/([A-Za-z0-9_-]+)/project(?:[/?#]|$)")


def parse_chatgpt_project_url(url: str) -> Tuple[str, str]:
    raw = str(url or "").strip()
    if not raw:
        return "", ""
    m = _CG_PROJECT_URL_RE.search(raw) or _CG_PROJECT_FALLBACK_RE.search(raw)
    if not m:
        return "", ""
    pid = m.group(1).strip()
    if not pid:
        return "", ""
    return pid, f"https://chatgpt.com/g/{pid}/project"


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


class CGProjectManager:
    """Thread-safe manager quản lý pool Project-only ChatGPT và mapping 1-1 cho từng ma_id."""

    def __init__(self, root_dir: Path):
        self.root_dir = Path(root_dir).resolve()
        if self.root_dir.name.lower() == "app":
            self.root_dir = self.root_dir.parent
        self.config_file = self.root_dir / "config.json"
        self.registry_file = self.root_dir / "lich_su_truyen" / "chatgpt_projects_registry.json"
        self.registry_file.parent.mkdir(parents=True, exist_ok=True)

        self._lock = threading.RLock()
        self._in_use_cond = threading.Condition(self._lock)
        self._in_use_projects: Dict[str, str] = {}
        self._creating_slots: Set[Tuple[str, int]] = set()
        self._slot_create_locks: Dict[Tuple[str, int], threading.Lock] = {}
        self._state: Dict[str, Any] = self._load_registry_from_disk()

    def _read_raw_config(self) -> Dict[str, Any]:
        if self.config_file.exists():
            try:
                data = json.loads(self.config_file.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {}

    def get_workflow_config(self) -> Dict[str, Any]:
        with self._lock:
            raw = self._read_raw_config()
            cfg = copy.deepcopy(DEFAULT_PROJECT_WORKFLOW_CONFIG)
            for k in DEFAULT_PROJECT_WORKFLOW_CONFIG:
                if k in raw and raw[k] is not None:
                    cfg[k] = raw[k]
            if "run_qa_step5" in raw and raw["run_qa_step5"] is not None:
                cfg["run_qa_step5"] = bool(raw["run_qa_step5"])
                cfg["skip_step5_in_project_mode"] = not bool(raw["run_qa_step5"])
            elif "skip_step5_in_project_mode" in raw:
                cfg["run_qa_step5"] = not bool(raw["skip_step5_in_project_mode"])
            cfg["max_items_per_cg_project"] = max(1, min(50, int(cfg.get("max_items_per_cg_project", 10) or 10)))
            cfg["tabs_per_account"] = max(1, min(6, int(cfg.get("tabs_per_account", 3) or 3)))
            if not str(cfg.get("anti_dup_project_directive") or "").strip():
                cfg["anti_dup_project_directive"] = DEFAULT_ANTI_DUP_DIRECTIVE
            return cfg

    def save_workflow_config(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            raw = self._read_raw_config()
            for k in DEFAULT_PROJECT_WORKFLOW_CONFIG:
                if k in updates and updates[k] is not None:
                    raw[k] = updates[k]
            if "run_qa_step5" in updates and updates["run_qa_step5"] is not None:
                raw["run_qa_step5"] = bool(updates["run_qa_step5"])
                raw["skip_step5_in_project_mode"] = not bool(updates["run_qa_step5"])
            elif "skip_step5_in_project_mode" in updates and updates["skip_step5_in_project_mode"] is not None:
                raw["skip_step5_in_project_mode"] = bool(updates["skip_step5_in_project_mode"])
                raw["run_qa_step5"] = not bool(updates["skip_step5_in_project_mode"])
            raw["max_items_per_cg_project"] = max(1, min(50, int(raw.get("max_items_per_cg_project", 10) or 10)))
            raw["tabs_per_account"] = max(1, min(6, int(raw.get("tabs_per_account", 3) or 3)))
            _atomic_write_json(self.config_file, raw)
            return self.get_workflow_config()

    def _load_registry_from_disk(self) -> Dict[str, Any]:
        if self.registry_file.exists():
            try:
                data = json.loads(self.registry_file.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("projects"), list):
                    data.setdefault("item_bindings", {})
                    deduped: List[Dict[str, Any]] = []
                    by_pid: Dict[str, Dict[str, Any]] = {}
                    for p in data["projects"]:
                        if not isinstance(p, dict):
                            continue
                        pid = str(p.get("cg_project_id") or "").strip()
                        if not pid:
                            continue
                        if pid not in by_pid:
                            by_pid[pid] = p
                            deduped.append(p)
                        else:
                            cur = by_pid[pid]
                            merged_items = list(dict.fromkeys((cur.get("active_items") or []) + (p.get("active_items") or [])))
                            cur["active_items"] = merged_items
                            if len(merged_items) >= int(cur.get("max_items") or 10):
                                cur["status"] = "full"
                    data["projects"] = deduped
                    return data
            except Exception:
                pass
        return {"version": 1, "projects": [], "item_bindings": {}}

    def _save_registry_locked(self) -> None:
        _atomic_write_json(self.registry_file, self._state)

    def _next_project_seq_locked(self, acc_id: str, tab_index: int) -> int:
        projs = [
            p for p in self._state["projects"]
            if p.get("acc_id") == acc_id and int(p.get("tab_index", 0)) == int(tab_index)
        ]
        return len(projs) + 1

    def _format_project_name(self, acc_id: str, tab_index: int, seq: int) -> str:
        acc_num = re.sub(r"\D+", "", str(acc_id)) or "1"
        return f"MX_N{acc_num}_Tab{int(tab_index) + 1}_P{int(seq):02d}"

    def list_projects(self, include_archived: bool = False) -> List[Dict[str, Any]]:
        with self._lock:
            out: List[Dict[str, Any]] = []
            for p in self._state["projects"]:
                if not include_archived and p.get("status") == "archived":
                    continue
                item = copy.deepcopy(p)
                item["active_items_count"] = len(item.get("active_items") or [])
                item["busy_by"] = self._in_use_projects.get(item.get("cg_project_id", ""), "")
                out.append(item)
            return out

    def get_binding_for_item(self, ma_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            b = (self._state.get("item_bindings") or {}).get(ma_id)
            return copy.deepcopy(b) if isinstance(b, dict) else None

    @staticmethod
    def _resolve_acc_identity_fields(
        acc_id: str,
        *,
        owner_email: str = "",
        owner_user_id: str = "",
        owner_identity: str = "",
        live_accounts_status: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, str]:
        em = str(owner_email or "").strip().lower()
        uid = str(owner_user_id or "").strip()
        ident = str(owner_identity or "").strip().lower()
        if not (em or uid or ident):
            saved = scp.get_account_saved_identity(acc_id, live_accounts_status=live_accounts_status)
            em = saved.get("user_email", "")
            uid = saved.get("user_id", "")
            ident = saved.get("identity_key", "")
        if not ident:
            ident = scp.build_account_identity_key(em, uid)
        return {"owner_email": em, "owner_user_id": uid, "owner_identity": ident}

    def register_manual_project(
        self,
        acc_id: str,
        project_url: str,
        name: Optional[str] = None,
        tab_index: Optional[int] = None,
        owner_email: str = "",
        owner_user_id: str = "",
        owner_identity: str = "",
        live_accounts_status: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        pid, canon_url = parse_chatgpt_project_url(project_url)
        if not pid:
            raise ValueError("URL ChatGPT Project không hợp lệ (cần có dạng https://chatgpt.com/g/g-p-.../project).")
        cfg = self.get_workflow_config()
        tabs_max = int(cfg["tabs_per_account"])
        max_items = int(cfg["max_items_per_cg_project"])
        id_fields = self._resolve_acc_identity_fields(
            acc_id,
            owner_email=owner_email,
            owner_user_id=owner_user_id,
            owner_identity=owner_identity,
            live_accounts_status=live_accounts_status,
        )

        with self._lock:
            for p in self._state["projects"]:
                if p.get("cg_project_id") == pid:
                    if p.get("acc_id") != acc_id:
                        raise ValueError(f"Project {pid} đang thuộc tài khoản {p.get('acc_id')}, không thể gắn sang {acc_id}.")
                    if name:
                        p["name"] = str(name).strip()
                    p["cg_project_url"] = canon_url
                    if id_fields["owner_email"] and not p.get("owner_email"):
                        p["owner_email"] = id_fields["owner_email"]
                    if id_fields["owner_user_id"] and not p.get("owner_user_id"):
                        p["owner_user_id"] = id_fields["owner_user_id"]
                    if id_fields["owner_identity"] and not p.get("owner_identity"):
                        p["owner_identity"] = id_fields["owner_identity"]
                    if p.get("status") == "archived":
                        p["status"] = "active"
                    self._save_registry_locked()
                    return copy.deepcopy(p)

            if tab_index is None:
                cnt_by_tab = {ti: 0 for ti in range(tabs_max)}
                for p in self._state["projects"]:
                    if p.get("acc_id") == acc_id and str(p.get("status") or "").lower() not in ("archived", "dead_account", "inaccessible", "identity_changed"):
                        ti = int(p.get("tab_index", 0)) % tabs_max
                        cnt_by_tab[ti] = cnt_by_tab.get(ti, 0) + 1
                tab_index = min(cnt_by_tab, key=lambda k: (cnt_by_tab[k], k))
            else:
                tab_index = int(tab_index) % tabs_max

            seq = self._next_project_seq_locked(acc_id, tab_index)
            proj_obj = {
                "cg_project_id": pid,
                "cg_project_url": canon_url,
                "name": str(name).strip() if name else self._format_project_name(acc_id, tab_index, seq),
                "acc_id": acc_id,
                "tab_index": tab_index,
                "owner_email": id_fields["owner_email"],
                "owner_user_id": id_fields["owner_user_id"],
                "owner_identity": id_fields["owner_identity"],
                "memory_mode": "project_only",
                "max_items": max_items,
                "active_items": [],
                "status": "active",
                "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            self._state["projects"].append(proj_obj)
            self._save_registry_locked()
            return copy.deepcopy(proj_obj)

    def archive_project(self, cg_project_id: str) -> bool:
        with self._lock:
            for p in self._state["projects"]:
                if p.get("cg_project_id") == cg_project_id:
                    p["status"] = "archived"
                    self._save_registry_locked()
                    return True
            return False

    def release_slot(self, ma_id: str, reason: str = "rejected_or_deleted") -> bool:
        changed = False
        with self._lock:
            for p in self._state["projects"]:
                items = list(p.get("active_items") or [])
                if ma_id in items:
                    items = [x for x in items if x != ma_id]
                    p["active_items"] = items
                    if p.get("status") == "full" and len(items) < int(p.get("max_items", 10) or 10):
                        p["status"] = "active"
                    changed = True
            if changed:
                self._save_registry_locked()
        return changed

    def sync_slot_statuses(
        self,
        ideas: List[Dict[str, Any]],
        live_accounts_status: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> None:
        cfg = self.get_workflow_config()
        default_max = int(cfg["max_items_per_cg_project"])
        idea_map = {str(it.get("ma_id") or ""): it for it in (ideas or []) if it.get("ma_id")}

        changed = False
        with self._lock:
            dead_map = self._state.get("dead_projects") or {}
            for p in self._state["projects"]:
                if str(p.get("status") or "").lower() in ("archived", "dead_account", "inaccessible", "identity_changed"):
                    continue
                old_items = list(p.get("active_items") or [])
                kept: List[str] = []
                for mid in old_items:
                    it = idea_map.get(mid)
                    if it is None or it.get("outline_pass") is False or it.get("outline_rejected") is True:
                        changed = True
                        continue
                    kept.append(mid)
                if kept != old_items:
                    p["active_items"] = kept
                    changed = True
                max_i = int(p.get("max_items") or default_max)
                new_status = "full" if len(kept) >= max_i else "active"
                if p.get("status") != new_status:
                    p["status"] = new_status
                    changed = True

            for mid, it in idea_map.items():
                pid = str(it.get("bound_cg_project_id") or "").strip()
                purl = str(it.get("bound_cg_project_url") or "").strip()
                acc = str(it.get("bound_acc_id") or "").strip()
                if pid and purl and acc and pid not in dead_map and mid not in (self._state.get("item_bindings") or {}):
                    self._state.setdefault("item_bindings", {})[mid] = {
                        "acc_id": acc,
                        "cg_project_id": pid,
                        "cg_project_url": purl,
                        "project_name": it.get("bound_project_name") or pid,
                        "tab_index": int(it.get("bound_tab_index", 0) or 0),
                        "owner_email": str(it.get("bound_owner_email") or ""),
                        "owner_user_id": str(it.get("bound_owner_user_id") or ""),
                        "owner_identity": str(it.get("bound_owner_identity") or ""),
                    }
                    changed = True
            if changed:
                self._save_registry_locked()

    def mark_project_dead(
        self,
        cg_project_id: str,
        dead_status: str = "dead_account",
        reason: str = "",
    ) -> Optional[Dict[str, Any]]:
        """Đánh dấu 1 ChatGPT Project đã chết (Nick Out / Đổi Email / 404) để không bao giờ gán lại cho bài khác."""
        pid = str(cg_project_id or "").strip()
        if not pid:
            return None
        s_low_in = str(dead_status).lower()
        st_low = (
            "inaccessible"
            if "inaccess" in s_low_in
            else ("identity_changed" if "ident" in s_low_in else "dead_account")
        )
        with self._lock:
            self._state.setdefault("dead_projects", {})[pid] = {
                "status": st_low.upper(),
                "reason": str(reason or ""),
                "marked_at": time.time(),
            }
            hit = None
            for p in self._state["projects"]:
                if p.get("cg_project_id") == pid:
                    p["status"] = st_low
                    p["dead_reason"] = str(reason or "")
                    p["dead_at"] = time.time()
                    hit = copy.deepcopy(p)
            self._save_registry_locked()
            return hit or {"cg_project_id": pid, "status": st_low}

    def restore_project_if_account_alive(self, cg_project_id: str) -> None:
        pid = str(cg_project_id or "").strip()
        if not pid:
            return
        cfg = self.get_workflow_config()
        max_items = int(cfg["max_items_per_cg_project"])
        with self._lock:
            (self._state.get("dead_projects") or {}).pop(pid, None)
            for p in self._state["projects"]:
                if p.get("cg_project_id") == pid and str(p.get("status") or "").lower() in ("dead_account", "inaccessible", "identity_changed"):
                    kept = list(p.get("active_items") or [])
                    p["status"] = "full" if len(kept) >= int(p.get("max_items") or max_items) else "active"
                    p.pop("dead_reason", None)
                    p.pop("dead_at", None)
            self._save_registry_locked()

    def unbind_item_project(
        self,
        ma_id: str,
        mark_project_dead: bool = False,
        dead_status: str = "dead_account",
        dead_reason: str = "",
    ) -> Optional[str]:
        with self._lock:
            old_b = (self._state.get("item_bindings") or {}).pop(ma_id, None)
            pid = str((old_b or {}).get("cg_project_id") or "").strip()
            for p in self._state["projects"]:
                if ma_id in (p.get("active_items") or []):
                    p["active_items"] = [x for x in p["active_items"] if x != ma_id]
                    if not pid:
                        pid = str(p.get("cg_project_id") or "")
                    if p.get("status") == "full" and len(p["active_items"]) < int(p.get("max_items") or 10):
                        p["status"] = "active"
            if pid and mark_project_dead:
                self.mark_project_dead(pid, dead_status=dead_status, reason=dead_reason)
            else:
                self._save_registry_locked()
            return pid or None

    def _get_slot_create_lock(self, acc_id: str, tab_index: int) -> threading.Lock:
        with self._lock:
            key = (acc_id, int(tab_index))
            lk = self._slot_create_locks.get(key)
            if lk is None:
                lk = threading.Lock()
                self._slot_create_locks[key] = lk
            return lk

    def get_busy_tab_indexes(self, acc_id: str) -> Set[int]:
        """Trả về tập `tab_index` đang có Project bị luồng khác chiếm giữ trên `acc_id`."""
        cfg = self.get_workflow_config()
        tabs_max = int(cfg["tabs_per_account"])
        busy: Set[int] = set()
        with self._lock:
            for p in self._state["projects"]:
                if p.get("acc_id") == acc_id and p.get("cg_project_id") in self._in_use_projects:
                    busy.add(int(p.get("tab_index", 0)) % max(1, tabs_max))
        return busy

    def acquire_project_for_item(
        self,
        ma_id: str,
        preferred_acc_id: Optional[str] = None,
        allowed_accs: Optional[List[str]] = None,
        create_fn: Optional[Callable[[str, str, int], Tuple[str, str]]] = None,
        idea_obj: Optional[Dict[str, Any]] = None,
        wait_timeout: float = 300.0,
        rebalance_if_busy: bool = False,
        should_stop_cb: Optional[Callable[[], bool]] = None,
        live_accounts_status: Optional[Dict[str, Dict[str, Any]]] = None,
        exclude_project_ids: Optional[Iterable[str]] = None,
        force_new_project: bool = False,
    ) -> Dict[str, Any]:
        """
        Cấp phát & khóa độc quyền 1 ChatGPT Project-Only theo nguyên tắc 3 Tab = 3 Project riêng biệt trên mỗi tài khoản.
        Nếu `force_new_project=True` hoặc Project cũ thuộc `exclude_project_ids`: gỡ Project cũ và bắt buộc tạo Project mới hoàn toàn.
        Nếu `ma_id` trước đó trót gắn chung vào 1 Project đang bị luồng khác chiếm (`_in_use_projects`)
        và `rebalance_if_busy=True` (VD: đã có sẵn Dàn ý chuẩn备 sang viết Kịch bản), tự động chuyển sang Project rảnh ở Tab 2/Tab 3
        hoặc tạo Project mới cho Tab trống để luôn mở đủ 3 Tab song song.
        """
        cfg = self.get_workflow_config()
        tabs_max = int(cfg["tabs_per_account"])
        max_items = int(cfg["max_items_per_cg_project"])
        excluded_pids = {str(x).strip() for x in (exclude_project_ids or ()) if str(x).strip()}
        was_rebalanced = bool(force_new_project)

        with self._lock:
            binding = copy.deepcopy((self._state.get("item_bindings") or {}).get(ma_id))
            if not binding and idea_obj:
                b_pid = str(idea_obj.get("bound_cg_project_id") or "").strip()
                b_url = str(idea_obj.get("bound_cg_project_url") or "").strip()
                b_acc = str(idea_obj.get("bound_acc_id") or "").strip()
                if b_pid and b_url and b_acc:
                    binding = {
                        "acc_id": b_acc,
                        "cg_project_id": b_pid,
                        "cg_project_url": b_url,
                        "project_name": idea_obj.get("bound_project_name") or b_pid,
                        "tab_index": int(idea_obj.get("bound_tab_index", 0) or 0),
                        "owner_email": str(idea_obj.get("bound_owner_email") or ""),
                        "owner_user_id": str(idea_obj.get("bound_owner_user_id") or ""),
                        "owner_identity": str(idea_obj.get("bound_owner_identity") or ""),
                    }
                    self._state.setdefault("item_bindings", {})[ma_id] = copy.deepcopy(binding)
                    self._save_registry_locked()

            if binding:
                b_acc = str(binding.get("acc_id") or "").strip()
                target_pid = str(binding.get("cg_project_id") or "").strip()
                old_proj = next((p for p in self._state["projects"] if p.get("cg_project_id") == target_pid), {})
                old_st_low = str(old_proj.get("status") or "").lower()
                is_dead_entry = target_pid in (self._state.get("dead_projects") or {})
                h_chk = scp.evaluate_project_health(
                    b_acc,
                    project_status=old_st_low,
                    inaccessible_flag=(old_st_low == "inaccessible"),
                    inaccessible_reason=str(old_proj.get("dead_reason") or ""),
                    live_accounts_status=live_accounts_status,
                    treat_no_profile_as_dead=False,
                    owner_email=str(binding.get("owner_email") or old_proj.get("owner_email") or ""),
                    owner_user_id=str(binding.get("owner_user_id") or old_proj.get("owner_user_id") or ""),
                    owner_identity=str(binding.get("owner_identity") or old_proj.get("owner_identity") or ""),
                )
                acc_not_in_allowed = bool(allowed_accs is not None and b_acc not in allowed_accs)
                user_switched_pref = bool(preferred_acc_id and str(preferred_acc_id).strip() != b_acc)
                dead_or_unusable = bool(
                    is_dead_entry
                    or old_st_low in ("archived", "dead_account", "inaccessible", "identity_changed")
                    or (not h_chk["usable"])
                    or acc_not_in_allowed
                    or user_switched_pref
                )
                rotate_forced = bool(force_new_project or target_pid in excluded_pids)
                if dead_or_unusable or rotate_forced:
                    # Nick/Project cũ đã Out, 404, đổi Email HOẶC quá ngưỡng lỗi -> TỰ GỠ link cũ!
                    ph = str(h_chk.get("health") or "").upper()
                    dead_st = (
                        "inaccessible"
                        if old_st_low == "inaccessible"
                        else ("identity_changed" if ph == "IDENTITY_CHANGED" else "dead_account")
                    )
                    excluded_pids.add(target_pid)
                    self.unbind_item_project(
                        ma_id,
                        mark_project_dead=bool(not h_chk["usable"] or old_st_low in ("dead_account", "inaccessible", "identity_changed") or is_dead_entry),
                        dead_status=dead_st,
                        dead_reason=(
                            h_chk.get("reason")
                            or (f"Project cũ {target_pid} lỗi quá ngưỡng -> xoay sang Project mới" if rotate_forced else f"Nick {b_acc} đã Out hoặc đổi Email")
                        ),
                    )
                    binding = None
                    was_rebalanced = True

            if binding:
                target_pid = binding["cg_project_id"]
                owner = self._in_use_projects.get(target_pid)
                if owner and owner != ma_id and rebalance_if_busy:
                    # Project cũ đang bận -> tháo khỏi Project cũ để phân sang Project/Tab khác chạy song song ngay
                    for p in self._state["projects"]:
                        if p.get("cg_project_id") == target_pid and ma_id in (p.get("active_items") or []):
                            p["active_items"] = [x for x in p["active_items"] if x != ma_id]
                            if p.get("status") == "full" and len(p["active_items"]) < int(p.get("max_items") or max_items):
                                p["status"] = "active"
                    (self._state.get("item_bindings") or {}).pop(ma_id, None)
                    self._save_registry_locked()
                    binding = None
                    was_rebalanced = True
                else:
                    deadline = time.time() + wait_timeout
                    while True:
                        if should_stop_cb and should_stop_cb():
                            raise RuntimeError("Đã dừng theo yêu cầu người dùng khi chờ Project.")
                        owner = self._in_use_projects.get(target_pid)
                        if not owner or owner == ma_id:
                            self._in_use_projects[target_pid] = ma_id
                            for p in self._state["projects"]:
                                if p.get("cg_project_id") == target_pid and ma_id not in (p.get("active_items") or []):
                                    p.setdefault("active_items", []).append(ma_id)
                                    p["status"] = "full" if len(p["active_items"]) >= int(p.get("max_items") or max_items) else "active"
                                    self._save_registry_locked()
                            res_b = copy.deepcopy(binding)
                            res_b["rebalanced"] = False
                            return res_b
                        rem = deadline - time.time()
                        if rem <= 0:
                            raise RuntimeError(f"ChatGPT Project {target_pid} đang bận bởi mã khác ({owner}).")
                        self._in_use_cond.wait(timeout=min(1.5, rem))

            acc_candidates: List[str] = []
            if preferred_acc_id:
                acc_candidates = [str(preferred_acc_id).strip()]
            elif allowed_accs:
                acc_candidates = [str(a).strip() for a in allowed_accs if str(a).strip()]
            if not acc_candidates:
                acc_candidates = ["acc_1"]

            selected_proj: Optional[Dict[str, Any]] = None
            dead_map_p = self._state.get("dead_projects") or {}
            open_projects: List[Dict[str, Any]] = []
            for p in self._state["projects"]:
                p_cid = str(p.get("cg_project_id") or "").strip()
                if p.get("acc_id") not in acc_candidates or p_cid in dead_map_p or p_cid in excluded_pids:
                    continue
                p_st_l = str(p.get("status") or "").lower()
                if p_st_l in ("archived", "full", "dead_account", "inaccessible", "identity_changed"):
                    continue
                if len(p.get("active_items") or []) >= int(p.get("max_items") or max_items):
                    continue
                h_open = scp.evaluate_project_health(
                    str(p.get("acc_id") or ""),
                    project_status=p_st_l,
                    inaccessible_reason=str(p.get("dead_reason") or ""),
                    live_accounts_status=live_accounts_status,
                    treat_no_profile_as_dead=False,
                    owner_email=str(p.get("owner_email") or ""),
                    owner_user_id=str(p.get("owner_user_id") or ""),
                    owner_identity=str(p.get("owner_identity") or ""),
                )
                if not h_open["usable"]:
                    if h_open.get("health") == "IDENTITY_CHANGED":
                        p["status"] = "identity_changed"
                        p["dead_reason"] = str(h_open.get("reason") or "")
                    continue
                open_projects.append(p)
            free_projects = [p for p in open_projects if p.get("cg_project_id") not in self._in_use_projects]
            usable_open_pids = {str(p.get("cg_project_id") or "") for p in open_projects}

            used_tabs_by_acc: Dict[str, Set[int]] = defaultdict(set)
            for p in self._state["projects"]:
                if p.get("cg_project_id") in self._in_use_projects:
                    used_tabs_by_acc[str(p.get("acc_id") or "")].add(int(p.get("tab_index", 0)) % max(1, tabs_max))
            for c_acc, c_ti in self._creating_slots:
                used_tabs_by_acc[str(c_acc)].add(int(c_ti) % max(1, tabs_max))

            # Rải đều theo Nick trước (mỗi Nick mở 1 Tab đầu -> Tab 2 -> Tab 3), không nhồi hết 3 tab vào Acc1 trước khi đụng Acc2!
            balanced_accs = sorted(
                acc_candidates,
                key=lambda a: (
                    len(used_tabs_by_acc.get(a, set())),
                    sum(
                        len(p.get("active_items") or [])
                        for p in open_projects
                        if p.get("acc_id") == a
                    ),
                ),
            )

            missing_slot_choice: Optional[Tuple[str, int]] = None
            for ti in range(tabs_max):
                for acc in balanced_accs:
                    busy_tabs = used_tabs_by_acc.get(acc, set())
                    if ti in busy_tabs:
                        continue
                    has_open_slot = any(
                        p.get("acc_id") == acc
                        and p.get("cg_project_id") in usable_open_pids
                        and int(p.get("tab_index", 0)) % max(1, tabs_max) == ti
                        for p in self._state["projects"]
                    )
                    if not has_open_slot:
                        missing_slot_choice = (acc, ti)
                        break
                if missing_slot_choice is not None:
                    break

            # Chỉ tái sử dụng Project rảnh ở slot KHÔNG trùng với slot đang chạy bận; ưu tiên Nick đang có ít tab chạy nhất!
            free_diff_slot = [
                p for p in free_projects
                if (int(p.get("tab_index", 0)) % max(1, tabs_max)) not in used_tabs_by_acc.get(str(p.get("acc_id") or ""), set())
            ]
            # Nếu bật force_new_project=True (do Project cũ lỗi liên tiếp) & có create_fn: bỏ qua dùng lại Project cũ, tạo Project MỚI TINH!
            allow_reuse = (not force_new_project) or (create_fn is None)
            if allow_reuse and free_diff_slot and (missing_slot_choice is None or create_fn is None):
                free_diff_slot.sort(
                    key=lambda p: (
                        len(used_tabs_by_acc.get(str(p.get("acc_id") or ""), set())),
                        len(p.get("active_items") or []),
                        int(p.get("tab_index", 0)),
                    )
                )
                selected_proj = free_diff_slot[0]
            elif allow_reuse and free_projects and missing_slot_choice is None and create_fn is None:
                free_projects.sort(key=lambda p: (len(used_tabs_by_acc.get(str(p.get("acc_id") or ""), set())), len(p.get("active_items") or []), int(p.get("tab_index", 0))))
                selected_proj = free_projects[0]
            else:
                chosen_acc = missing_slot_choice[0] if missing_slot_choice else balanced_accs[0]
                chosen_tab = missing_slot_choice[1] if missing_slot_choice else 0
                if missing_slot_choice is None:
                    best_score = (999, 999, 999)
                    for ti in range(tabs_max):
                        for acc in balanced_accs:
                            busy_tabs = used_tabs_by_acc.get(acc, set())
                            has_open = any(
                                p.get("acc_id") == acc
                                and p.get("cg_project_id") in usable_open_pids
                                and int(p.get("tab_index", 0)) % max(1, tabs_max) == ti
                                for p in self._state["projects"]
                            )
                            if allow_reuse and has_open and ti in busy_tabs:
                                continue
                            sc = (1 if ti in busy_tabs else 0, len(busy_tabs), ti)
                            if sc < best_score:
                                best_score = sc
                                chosen_acc = acc
                                chosen_tab = ti

                has_any_active_on_slot = allow_reuse and (missing_slot_choice is None) and any(
                    p.get("acc_id") == chosen_acc
                    and p.get("cg_project_id") in usable_open_pids
                    and int(p.get("tab_index", 0)) % max(1, tabs_max) == chosen_tab
                    for p in self._state["projects"]
                )
                if has_any_active_on_slot:
                    deadline = time.time() + wait_timeout
                    while True:
                        if should_stop_cb and should_stop_cb():
                            raise RuntimeError("Đã dừng theo yêu cầu người dùng khi chờ slot Project.")
                        avail = [
                            p for p in self._state["projects"]
                            if p.get("acc_id") in acc_candidates
                            and p.get("status") == "active"
                            and len(p.get("active_items") or []) < int(p.get("max_items") or max_items)
                            and p.get("cg_project_id") not in self._in_use_projects
                            and p.get("cg_project_id") not in dead_map_p
                            and p.get("cg_project_id") not in excluded_pids
                        ]
                        if avail:
                            selected_proj = avail[0]
                            break
                        rem = deadline - time.time()
                        if rem <= 0:
                            break
                        self._in_use_cond.wait(timeout=min(1.5, rem))

                if selected_proj is None:
                    if not create_fn:
                        if free_projects:
                            selected_proj = free_projects[0]
                        else:
                            raise RuntimeError("Chưa có Project-Only trống và không có hàm tạo Project mới trên ChatGPT Web.")
                    else:
                        slot_key = (chosen_acc, int(chosen_tab))
                        self._creating_slots.add(slot_key)
                        slot_lk = self._get_slot_create_lock(chosen_acc, chosen_tab)
                        self._lock.release()
                        try:
                            with slot_lk:
                                with self._lock:
                                    re_avail = (
                                        [
                                            p for p in self._state["projects"]
                                            if p.get("acc_id") == chosen_acc
                                            and int(p.get("tab_index", 0)) % max(1, tabs_max) == chosen_tab
                                            and p.get("status") == "active"
                                            and len(p.get("active_items") or []) < int(p.get("max_items") or max_items)
                                            and p.get("cg_project_id") not in self._in_use_projects
                                            and p.get("cg_project_id") not in dead_map_p
                                            and p.get("cg_project_id") not in excluded_pids
                                        ]
                                        if allow_reuse
                                        else []
                                    )
                                    if re_avail:
                                        selected_proj = re_avail[0]
                                    else:
                                        seq = self._next_project_seq_locked(chosen_acc, chosen_tab)
                                        proj_name = self._format_project_name(chosen_acc, chosen_tab, seq)
                                        self._lock.release()
                                        try:
                                            new_pid, new_url = create_fn(chosen_acc, proj_name, chosen_tab)
                                        finally:
                                            self._lock.acquire()
                                        if not new_pid or not new_url:
                                            self._creating_slots.discard(slot_key)
                                            return {
                                                "acc_id": chosen_acc,
                                                "cg_project_id": "",
                                                "cg_project_url": "",
                                                "project_name": proj_name,
                                                "tab_index": chosen_tab,
                                                "rebalanced": was_rebalanced,
                                            }
                                        id_new_f = self._resolve_acc_identity_fields(
                                            chosen_acc, live_accounts_status=live_accounts_status
                                        )
                                        existing_p = next(
                                            (p for p in self._state["projects"] if p.get("cg_project_id") == new_pid),
                                            None,
                                        )
                                        if existing_p is not None:
                                            existing_p["cg_project_url"] = new_url
                                            existing_p["name"] = existing_p.get("name") or proj_name
                                            existing_p["acc_id"] = chosen_acc
                                            existing_p["tab_index"] = chosen_tab
                                            existing_p["memory_mode"] = "project_only"
                                            if id_new_f["owner_email"]:
                                                existing_p["owner_email"] = id_new_f["owner_email"]
                                            if id_new_f["owner_user_id"]:
                                                existing_p["owner_user_id"] = id_new_f["owner_user_id"]
                                            if id_new_f["owner_identity"]:
                                                existing_p["owner_identity"] = id_new_f["owner_identity"]
                                            if existing_p.get("status") in ("archived", "identity_changed", "dead_account", "inaccessible"):
                                                existing_p["status"] = "active"
                                            selected_proj = existing_p
                                        else:
                                            selected_proj = {
                                                "cg_project_id": new_pid,
                                                "cg_project_url": new_url,
                                                "name": proj_name,
                                                "acc_id": chosen_acc,
                                                "tab_index": chosen_tab,
                                                "owner_email": id_new_f["owner_email"],
                                                "owner_user_id": id_new_f["owner_user_id"],
                                                "owner_identity": id_new_f["owner_identity"],
                                                "memory_mode": "project_only",
                                                "max_items": max_items,
                                                "active_items": [],
                                                "status": "active",
                                                "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                            }
                                            self._state["projects"].append(selected_proj)
                                        self._save_registry_locked()
                        finally:
                            self._lock.acquire()
                            self._creating_slots.discard(slot_key)

            pid = selected_proj["cg_project_id"]
            if ma_id not in (selected_proj.get("active_items") or []):
                selected_proj.setdefault("active_items", []).append(ma_id)
            selected_proj["status"] = (
                "full"
                if len(selected_proj.get("active_items") or []) >= int(selected_proj.get("max_items") or max_items)
                else "active"
            )
            id_sel_f = self._resolve_acc_identity_fields(
                str(selected_proj["acc_id"]),
                owner_email=str(selected_proj.get("owner_email") or ""),
                owner_user_id=str(selected_proj.get("owner_user_id") or ""),
                owner_identity=str(selected_proj.get("owner_identity") or ""),
                live_accounts_status=live_accounts_status,
            )
            if id_sel_f["owner_email"] and not selected_proj.get("owner_email"):
                selected_proj["owner_email"] = id_sel_f["owner_email"]
            if id_sel_f["owner_user_id"] and not selected_proj.get("owner_user_id"):
                selected_proj["owner_user_id"] = id_sel_f["owner_user_id"]
            if id_sel_f["owner_identity"] and not selected_proj.get("owner_identity"):
                selected_proj["owner_identity"] = id_sel_f["owner_identity"]
            binding_new = {
                "acc_id": selected_proj["acc_id"],
                "cg_project_id": pid,
                "cg_project_url": selected_proj["cg_project_url"],
                "project_name": selected_proj.get("name") or pid,
                "tab_index": int(selected_proj.get("tab_index", 0) or 0),
                "owner_email": str(selected_proj.get("owner_email") or id_sel_f["owner_email"] or ""),
                "owner_user_id": str(selected_proj.get("owner_user_id") or id_sel_f["owner_user_id"] or ""),
                "owner_identity": str(selected_proj.get("owner_identity") or id_sel_f["owner_identity"] or ""),
                "rebalanced": was_rebalanced,
            }
            self._state.setdefault("item_bindings", {})[ma_id] = {
                k: v for k, v in binding_new.items() if k != "rebalanced"
            }
            self._in_use_projects[pid] = ma_id
            self._save_registry_locked()
            return binding_new

    def release_project_in_use(self, cg_project_id: Optional[str], ma_id: Optional[str] = None) -> None:
        if not cg_project_id:
            return
        with self._lock:
            cur = self._in_use_projects.get(cg_project_id)
            if cur is not None and (ma_id is None or cur == ma_id):
                self._in_use_projects.pop(cg_project_id, None)
                self._in_use_cond.notify_all()

    def order_ideas_for_project_parallelism(
        self,
        ma_ids: List[str],
        ideas_by_id: Dict[str, Dict[str, Any]],
    ) -> List[str]:
        buckets: Dict[str, List[str]] = defaultdict(list)
        unbound: List[str] = []
        with self._lock:
            for mid in ma_ids:
                it = ideas_by_id.get(mid) or {}
                b = (self._state.get("item_bindings") or {}).get(mid) or {}
                pid = str(b.get("cg_project_id") or it.get("bound_cg_project_id") or "").strip()
                if pid:
                    buckets[pid].append(mid)
                else:
                    unbound.append(mid)

        ordered: List[str] = []
        keys = list(buckets.keys())
        while any(buckets[k] for k in keys):
            for k in keys:
                if buckets[k]:
                    ordered.append(buckets[k].pop(0))
        ordered.extend(unbound)
        return ordered

    def list_projects_summary(
        self,
        ideas: Any = None,
        live_accounts_status: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        ideas_map: Optional[Dict[str, Dict[str, Any]]] = None
        if isinstance(ideas, list):
            ideas_map = {str(it.get("ma_id")): it for it in ideas if isinstance(it, dict) and it.get("ma_id")}
        elif isinstance(ideas, dict):
            ideas_map = {str(k): v for k, v in ideas.items() if isinstance(v, dict)}

        cfg = self.get_workflow_config()
        default_max = int(cfg["max_items_per_cg_project"])
        with self._lock:
            dead_map = self._state.get("dead_projects") or {}
            projects_out: List[Dict[str, Any]] = []
            for p in self._state["projects"]:
                if str(p.get("status") or "").lower() == "archived":
                    continue
                item = copy.deepcopy(p)
                pid = str(item.get("cg_project_id") or "")
                item["active_count"] = len(item.get("active_items") or [])
                item["active_items_count"] = item["active_count"]
                item["max_items"] = int(item.get("max_items") or default_max)
                item["in_use_by"] = self._in_use_projects.get(pid, "")
                item["busy_by"] = item["in_use_by"]
                item["project_url"] = item.get("cg_project_url") or ""
                item["tab_slot"] = item.get("tab_index")
                dead_rec = dead_map.get(pid) or {}
                st_eff = str(dead_rec.get("status") or item.get("status") or "active").upper()
                h_info = scp.evaluate_project_health(
                    str(item.get("acc_id") or ""),
                    project_status=st_eff,
                    inaccessible_flag=(st_eff == "INACCESSIBLE"),
                    inaccessible_reason=str(item.get("dead_reason") or dead_rec.get("reason") or ""),
                    live_accounts_status=live_accounts_status,
                    owner_email=str(item.get("owner_email") or ""),
                    owner_user_id=str(item.get("owner_user_id") or ""),
                    owner_identity=str(item.get("owner_identity") or ""),
                )
                item["project_health"] = h_info["health"]
                item["project_usable"] = bool(h_info["usable"])
                item["project_health_label"] = h_info["label"]
                item["project_health_reason"] = h_info["reason"]
                projects_out.append(item)

            projects_out.sort(
                key=lambda x: (
                    0 if x.get("project_usable") else 1,
                    str(x.get("acc_id") or ""),
                    int(x.get("tab_index", 0) or 0),
                )
            )
            dead_bound_ideas: List[Dict[str, Any]] = []
            alive_bound_count = 0
            if ideas_map:
                by_pid = {p["cg_project_id"]: p for p in projects_out}
                for mid, it in ideas_map.items():
                    pid = str(it.get("bound_cg_project_id") or "").strip()
                    bacc = str(it.get("bound_acc_id") or "").strip()
                    if not pid:
                        continue
                    p_ref = by_pid.get(pid) or {}
                    dead_rec = dead_map.get(pid) or {}
                    st_eff = str(dead_rec.get("status") or p_ref.get("status") or "").upper()
                    h_it = scp.evaluate_project_health(
                        bacc,
                        project_status=st_eff,
                        inaccessible_flag=(st_eff == "INACCESSIBLE"),
                        inaccessible_reason=str(p_ref.get("dead_reason") or dead_rec.get("reason") or ""),
                        live_accounts_status=live_accounts_status,
                        owner_email=str(it.get("bound_owner_email") or p_ref.get("owner_email") or ""),
                        owner_user_id=str(it.get("bound_owner_user_id") or p_ref.get("owner_user_id") or ""),
                        owner_identity=str(it.get("bound_owner_identity") or p_ref.get("owner_identity") or ""),
                    )
                    if h_it["usable"]:
                        alive_bound_count += 1
                    else:
                        dead_bound_ideas.append(
                            {
                                "ma_id": mid,
                                "bound_acc_id": bacc,
                                "bound_cg_project_id": pid,
                                "bound_cg_project_url": str(it.get("bound_cg_project_url") or ""),
                                "has_outline": bool(it.get("has_outline")),
                                "has_script": bool(it.get("has_script")),
                                "health": h_it["health"],
                                "label": h_it["label"],
                                "reason": h_it["reason"],
                            }
                        )
            return {
                "ok": True,
                "config": cfg,
                "slots": projects_out,
                "projects": projects_out,
                "count": len(projects_out),
                "total_projects": len(projects_out),
                "open_projects": sum(1 for p in projects_out if str(p.get("status") or "").lower() in ("active", "open") and p.get("project_usable")),
                "full_projects": sum(1 for p in projects_out if str(p.get("status") or "").lower() == "full"),
                "dead_projects": sum(1 for p in projects_out if not p.get("project_usable")),
                "alive_bound_ideas": alive_bound_count,
                "dead_bound_ideas": dead_bound_ideas,
                "dead_bound_count": len(dead_bound_ideas),
            }

    def list_all_slots(
        self,
        ideas: Any = None,
        live_accounts_status: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Trả danh sách toàn bộ Project-Only slots kèm trạng thái sống/chết cho giao diện & API."""
        return self.list_projects_summary(ideas=ideas, live_accounts_status=live_accounts_status)

    def add_manual_project(
        self,
        acc_id: str,
        slot_num: int,
        project_url: str,
        project_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """API đăng ký thủ công ChatGPT Project URL theo acc_id + slot_num (1..3)."""
        tab_idx = max(0, int(slot_num or 1) - 1)
        return self.register_manual_project(
            acc_id=acc_id,
            project_url=project_url,
            name=project_name,
            tab_index=tab_idx,
        )

    def release_slot_by_ma_id(self, ma_id: str) -> bool:
        """Trả lại slot khi bài bị loại trùng hoặc bị xóa."""
        with self._lock:
            (self._state.get("item_bindings") or {}).pop(ma_id, None)
            self._save_registry_locked()
        return self.release_slot(ma_id, reason="manual_or_rejected")

    def get_or_assign_slot(
        self,
        ma_id: str,
        title_ja: str = "",
        preferred_acc_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Lấy Project-Only đã khóa cho `ma_id`, hoặc gán Project-Only còn chỗ (< max_items)."""
        cfg = self.get_workflow_config()
        tabs_max = int(cfg["tabs_per_account"])
        max_items = int(cfg["max_items_per_cg_project"])

        with self._lock:
            binding = (self._state.get("item_bindings") or {}).get(ma_id)
            if isinstance(binding, dict) and binding.get("cg_project_id"):
                return {
                    "ma_id": ma_id,
                    "acc_id": binding.get("acc_id") or preferred_acc_id or "acc_1",
                    "project_id": binding.get("cg_project_id", ""),
                    "project_url": binding.get("cg_project_url", ""),
                    "project_name": binding.get("project_name", ""),
                    "tab_index": int(binding.get("tab_index", 0) or 0),
                    "needs_project_init": False,
                }

            pref = str(preferred_acc_id or "").strip()
            candidates = [
                p for p in self._state["projects"]
                if p.get("status") not in ("archived", "full")
                and len(p.get("active_items") or []) < int(p.get("max_items") or max_items)
                and (not pref or p.get("acc_id") == pref)
            ]
            if not candidates and pref:
                candidates = [
                    p for p in self._state["projects"]
                    if p.get("status") not in ("archived", "full")
                    and len(p.get("active_items") or []) < int(p.get("max_items") or max_items)
                ]

            if candidates:
                candidates.sort(key=lambda p: (len(p.get("active_items") or []), int(p.get("tab_index", 0))))
                proj = candidates[0]
                if ma_id not in (proj.get("active_items") or []):
                    proj.setdefault("active_items", []).append(ma_id)
                proj["status"] = (
                    "full"
                    if len(proj.get("active_items") or []) >= int(proj.get("max_items") or max_items)
                    else "active"
                )
                b_new = {
                    "acc_id": proj.get("acc_id") or pref or "acc_1",
                    "cg_project_id": proj["cg_project_id"],
                    "cg_project_url": proj.get("cg_project_url") or "",
                    "project_name": proj.get("name") or proj["cg_project_id"],
                    "tab_index": int(proj.get("tab_index", 0) or 0),
                }
                self._state.setdefault("item_bindings", {})[ma_id] = copy.deepcopy(b_new)
                self._save_registry_locked()
                return {
                    "ma_id": ma_id,
                    "acc_id": b_new["acc_id"],
                    "project_id": b_new["cg_project_id"],
                    "project_url": b_new["cg_project_url"],
                    "project_name": b_new["project_name"],
                    "tab_index": b_new["tab_index"],
                    "needs_project_init": False,
                }

            chosen_acc = pref or "acc_1"
            next_tab = len(self._state["projects"]) % max(1, tabs_max)
            seq = self._next_project_seq_locked(chosen_acc, next_tab)
            return {
                "ma_id": ma_id,
                "acc_id": chosen_acc,
                "project_id": "",
                "project_url": "",
                "project_name": self._format_project_name(chosen_acc, next_tab, seq),
                "tab_index": next_tab,
                "needs_project_init": True,
            }

    def ensure_slot_project_ready(
        self,
        ma_id: str,
        slot_cfg: Optional[Dict[str, Any]] = None,
        cg_session: Optional[Any] = None,
        should_stop_cb: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """Khởi tạo Project-Only thật trên ChatGPT Web nếu session hỗ trợ, hoặc trả trạng thái slot hiện tại."""
        scfg = dict(slot_cfg or {})
        existing_url = str(scfg.get("project_url") or scfg.get("cg_project_url") or "").strip()
        if existing_url:
            if cg_session is not None and hasattr(cg_session, "set_project_url"):
                cg_session.set_project_url(existing_url)
            pid, canon_url = parse_chatgpt_project_url(existing_url)
            return {"ok": True, "project_url": canon_url or existing_url, "project_id": pid or scfg.get("project_id", ""), "cg_project_id": pid}
        create_fn = getattr(cg_session, "create_project_only_on_chatgpt", None) or getattr(cg_session, "create_project_only", None)
        if cg_session is not None and callable(create_fn):
            proj_name = str(scfg.get("project_name") or f"MX_{ma_id}").strip()
            call_kw: Dict[str, Any] = {}
            try:
                sig = inspect.signature(create_fn)
                if "should_stop_cb" in sig.parameters and should_stop_cb is not None:
                    call_kw["should_stop_cb"] = should_stop_cb
            except Exception:
                pass
            res = create_fn(proj_name, **call_kw)
            if isinstance(res, dict) and res.get("project_url"):
                pid, canon_url = parse_chatgpt_project_url(res["project_url"])
                if hasattr(cg_session, "set_project_url") and canon_url:
                    cg_session.set_project_url(canon_url)
                reg = self.register_manual_project(
                    acc_id=scfg.get("acc_id") or getattr(cg_session, "acc_id", "acc_1") or "acc_1",
                    project_url=canon_url or res["project_url"],
                    name=res.get("name") or scfg.get("project_name") or proj_name,
                    tab_index=scfg.get("tab_index", 0),
                )
                return {
                    "ok": True,
                    "slot": reg,
                    "cg_project_id": reg.get("cg_project_id") or pid,
                    "project_url": reg.get("cg_project_url") or canon_url or res["project_url"],
                }
        return {"ok": True, "deferred": True}
