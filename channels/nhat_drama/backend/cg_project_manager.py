# -*- coding: utf-8 -*-
"""
Quản lý Pool ChatGPT Project (Project-Only Memory) & Ràng buộc 1 Tiêu đề = 1 Project:
- Mỗi tài khoản ChatGPT hỗ trợ chạy đồng thời tối đa `tabs_per_account` (mặc định 3) tab -> 3 Project khác nhau.
- Mỗi Project chứa tối đa `max_items_per_cg_project` (mặc định 10) bài sạch; bài bị loại trùng / xóa tự trả lại slot.
- Khóa cứng 1 Tiêu đề (`ma_id`) = 1 (`bound_acc_id`, `bound_cg_project_id`, `bound_cg_project_url`), không nhảy nick/Project khác.
- Lưu trữ bền vững tại `lich_su_truyen/chatgpt_projects_registry.json` và cấu hình người dùng tại `config.json`.
"""

from __future__ import annotations

import copy
import json
import os
import re
import threading
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from shared import shared_chatgpt_profiles as scp


DEFAULT_ANTI_DUP_DIRECTIVE = (
    "[CHỈ THỊ BẮT BUỘC CHỐNG TRÙNG TRONG PROJECT]\n"
    "Khi viết Dàn ý hoặc Kịch bản mới trong Project này:\n"
    "1. TUYỆT ĐỐI KHÔNG sử dụng lại dữ liệu, tên nhân vật, nghề nghiệp, bối cảnh, quan hệ gia đình, "
    "mâu thuẫn, vật chứng, bí mật, cao trào hay lời thoại từ BẤT KỲ dàn ý hoặc kịch bản nào đã viết trước đó trong Project này.\n"
    "2. Mọi bài mới phải là một câu chuyện mới hoàn toàn và độc lập 100%, chỉ bám theo đúng Tiêu đề mới được giao bên dưới."
)

DEFAULT_PROJECT_WORKFLOW_CONFIG: Dict[str, Any] = {
    "use_project_only_workflow": True,
    "skip_step2_in_project_mode": True,
    "skip_step5_in_project_mode": True,
    "auto_extract_d1_d10_web": True,
    "require_manual_outline_approval": False,
    "max_items_per_cg_project": 10,
    "tabs_per_account": 3,
    "anti_dup_project_directive": DEFAULT_ANTI_DUP_DIRECTIVE,
}

# Hỗ trợ định dạng URL Project của ChatGPT Web:
# - https://chatgpt.com/g/g-p-67abc123def-ten-project/project
# - https://chatgpt.com/g/g-p-67abc123def/c/67def...
_CG_PROJECT_URL_RE = re.compile(r"/g/(g-p-[A-Za-z0-9_-]+)")
_CG_PROJECT_FALLBACK_RE = re.compile(r"/g/([A-Za-z0-9_-]+)/project(?:[/?#]|$)")


def parse_chatgpt_project_url(url: str) -> Tuple[str, str]:
    """Chuẩn hóa URL Project ChatGPT về `(cg_project_id, canonical_project_url)`. Trả về `(\"\", \"\")` nếu không hợp lệ."""
    raw = str(url or "").strip()
    if not raw:
        return "", ""
    m = _CG_PROJECT_URL_RE.search(raw)
    if not m:
        m = _CG_PROJECT_FALLBACK_RE.search(raw)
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
    """Thread-safe manager quản lý pool Project-only trên từng tài khoản ChatGPT và mapping 1-1 cho từng ma_id."""

    def __init__(self, root_dir: Path):
        self.root_dir = Path(root_dir).resolve()
        if self.root_dir.name.lower() == "app":
            self.root_dir = self.root_dir.parent
        self.config_file = self.root_dir / "config.json"
        self.registry_file = self.root_dir / "lich_su_truyen" / "chatgpt_projects_registry.json"
        self.registry_file.parent.mkdir(parents=True, exist_ok=True)

        self._lock = threading.RLock()
        self._in_use_cond = threading.Condition(self._lock)
        self._in_use_projects: Dict[str, str] = {}  # cg_project_id -> ma_id đang chạy trên Chrome
        self._creating_slots: Set[Tuple[str, int]] = set()
        self._slot_create_locks: Dict[Tuple[str, int], threading.Lock] = {}

        self._state: Dict[str, Any] = self._load_registry_from_disk()

    # ------------------------------------------------------------------
    # Config (đồng bộ an toàn vào config.json, giữ nguyên các key khác)
    # ------------------------------------------------------------------
    def _read_raw_config(self) -> Dict[str, Any]:
        if self.config_file.exists():
            try:
                data = json.loads(self.config_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {}

    def get_workflow_config(self) -> Dict[str, Any]:
        with self._lock:
            raw = self._read_raw_config()
            cfg = copy.deepcopy(DEFAULT_PROJECT_WORKFLOW_CONFIG)
            for k, default_v in DEFAULT_PROJECT_WORKFLOW_CONFIG.items():
                if k in raw:
                    val = raw[k]
                    if isinstance(default_v, bool):
                        cfg[k] = bool(val)
                    elif isinstance(default_v, int):
                        try:
                            parsed = int(val)
                            if k == "max_items_per_cg_project":
                                cfg[k] = max(1, min(50, parsed))
                            elif k == "tabs_per_account":
                                cfg[k] = max(1, min(6, parsed))
                            else:
                                cfg[k] = parsed
                        except Exception:
                            cfg[k] = default_v
                    elif isinstance(default_v, str):
                        s = str(val or "").strip()
                        cfg[k] = s if s else default_v
            return cfg

    def save_workflow_config(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            raw = self._read_raw_config()
            for k, default_v in DEFAULT_PROJECT_WORKFLOW_CONFIG.items():
                if k not in updates:
                    continue
                val = updates[k]
                if isinstance(default_v, bool):
                    raw[k] = bool(val)
                elif isinstance(default_v, int):
                    try:
                        parsed = int(val)
                        if k == "max_items_per_cg_project":
                            raw[k] = max(1, min(50, parsed))
                        elif k == "tabs_per_account":
                            raw[k] = max(1, min(6, parsed))
                        else:
                            raw[k] = parsed
                    except Exception:
                        raw[k] = default_v
                elif isinstance(default_v, str):
                    s = str(val or "").strip()
                    raw[k] = s if s else default_v
            _atomic_write_json(self.config_file, raw)
            return self.get_workflow_config()

    # ------------------------------------------------------------------
    # Registry Persistence
    # ------------------------------------------------------------------
    def _load_registry_from_disk(self) -> Dict[str, Any]:
        default_state = {"version": 1, "projects": {}, "idea_bindings": {}}
        if not self.registry_file.exists():
            return default_state
        try:
            data = json.loads(self.registry_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                projects = data.get("projects") if isinstance(data.get("projects"), dict) else {}
                bindings = data.get("idea_bindings") if isinstance(data.get("idea_bindings"), dict) else {}
                return {
                    "version": int(data.get("version", 1) or 1),
                    "projects": projects,
                    "idea_bindings": bindings,
                }
        except Exception:
            pass
        return default_state

    def _save_registry_locked(self) -> None:
        _atomic_write_json(self.registry_file, self._state)

    def _get_slot_create_lock(self, acc_id: str, tab_slot: int) -> threading.Lock:
        key = (str(acc_id), int(tab_slot))
        with self._lock:
            lk = self._slot_create_locks.get(key)
            if lk is None:
                lk = threading.Lock()
                self._slot_create_locks[key] = lk
            return lk

    # ------------------------------------------------------------------
    # Slot Counting & Hygiene
    # ------------------------------------------------------------------
    @staticmethod
    def _is_idea_occupying_slot(ma_id: str, ideas_map: Optional[Dict[str, Dict[str, Any]]]) -> bool:
        """
        Một bài chiếm 1 slot trong Project khi:
        - Nếu chưa truyền `ideas_map` (offline inspect): tạm tính các bài đã assign là chiếm slot.
        - Nếu có `ideas_map`:
          + Bài bị xóa (không còn trong `ideas_map`) -> KHÔNG chiếm slot (giải phóng slot).
          + Bài bị 9router đánh trượt trùng (`outline_pass is False`) VÀ không đang viết/đã xong kịch bản
            -> KHÔNG chiếm slot (giải phóng slot cho bài thay thế, nhưng vẫn giữ `idea_bindings[ma_id]`
               để nếu sau này user bấm Viết lại dàn ý cho đúng `ma_id` đó thì vẫn quay lại đúng Project này).
        """
        if ideas_map is None:
            return True
        item = ideas_map.get(ma_id)
        if not item:
            return False
        st = str(item.get("status") or "").strip().upper()
        if item.get("outline_pass") is False and st not in ("SCRIPT_DONE", "COMPLETED_VIDEO", "WRITING"):
            return False
        return True

    def _recompute_project_status_locked(
        self,
        proj: Dict[str, Any],
        ideas_map: Optional[Dict[str, Dict[str, Any]]],
        max_items: int,
    ) -> int:
        assigned = [str(m).strip() for m in (proj.get("assigned_ma_ids") or []) if str(m).strip()]
        # Deduplicate while preserving order
        seen = set()
        unique_assigned = []
        for m in assigned:
            if m not in seen:
                seen.add(m)
                unique_assigned.append(m)

        # Nếu có ideas_map, bỏ khỏi assigned những ma_id đã bị xóa hẳn khỏi Kho
        if ideas_map is not None:
            freed = list(proj.get("freed_ma_ids") or [])
            kept = []
            for m in unique_assigned:
                if m not in ideas_map:
                    if m not in freed:
                        freed.append(m)
                else:
                    kept.append(m)
            unique_assigned = kept
            proj["freed_ma_ids"] = freed

        proj["assigned_ma_ids"] = unique_assigned
        active_ids = [m for m in unique_assigned if self._is_idea_occupying_slot(m, ideas_map)]
        rejected_held_ids = [m for m in unique_assigned if m not in active_ids]
        proj["active_ma_ids"] = active_ids
        proj["rejected_ma_ids"] = rejected_held_ids
        proj["active_count"] = len(active_ids)

        cur_status = str(proj.get("status") or "OPEN").upper()
        if cur_status not in ("ARCHIVED_MANUAL", "DEAD_ACCOUNT", "INACCESSIBLE"):
            proj["status"] = "FULL" if len(active_ids) >= max_items else "OPEN"
        return len(active_ids)

    def mark_project_dead(
        self,
        cg_project_id: str,
        dead_status: str = "DEAD_ACCOUNT",
        reason: str = "",
    ) -> Optional[Dict[str, Any]]:
        """Đánh dấu 1 ChatGPT Project đã chết (Nick Out / Đổi Email / 404) để không bao giờ gán lại cho bài khác."""
        pid = str(cg_project_id or "").strip()
        if not pid:
            return None
        st_norm = str(dead_status or "DEAD_ACCOUNT").strip().upper()
        if st_norm not in ("DEAD_ACCOUNT", "INACCESSIBLE", "ARCHIVED_MANUAL", "IDENTITY_CHANGED"):
            st_norm = "DEAD_ACCOUNT"
        with self._lock:
            proj = self._state["projects"].get(pid)
            self._state.setdefault("dead_projects", {})[pid] = {
                "status": st_norm,
                "reason": str(reason or ""),
                "marked_at": time.time(),
            }
            if proj:
                proj["status"] = st_norm
                proj["dead_reason"] = str(reason or "")
                proj["dead_at"] = time.time()
                proj["updated_at"] = time.time()
            self._save_registry_locked()
            return copy.deepcopy(proj) if proj else {"cg_project_id": pid, "status": st_norm}

    def restore_project_if_account_alive(self, cg_project_id: str) -> None:
        """Khôi phục trạng thái OPEN/FULL nếu nick (đúng Email) đã đăng nhập lại & verify Project mở được."""
        pid = str(cg_project_id or "").strip()
        if not pid:
            return
        cfg = self.get_workflow_config()
        max_items = int(cfg.get("max_items_per_cg_project", 10))
        with self._lock:
            self._state.get("dead_projects", {}).pop(pid, None)
            proj = self._state["projects"].get(pid)
            if proj and str(proj.get("status") or "").upper() in ("DEAD_ACCOUNT", "INACCESSIBLE", "IDENTITY_CHANGED"):
                proj["status"] = "OPEN"
                proj.pop("dead_reason", None)
                proj.pop("dead_at", None)
                self._recompute_project_status_locked(proj, None, max_items)
                self._save_registry_locked()

    def unbind_idea_project(
        self,
        ma_id: str,
        mark_project_dead: bool = False,
        dead_status: str = "DEAD_ACCOUNT",
        dead_reason: str = "",
        ideas_map: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Optional[str]:
        """Gỡ ràng buộc Project khỏi `ma_id` (giữ nguyên file Dàn ý), tùy chọn đánh dấu Project cũ đã chết."""
        cfg = self.get_workflow_config()
        max_items = int(cfg.get("max_items_per_cg_project", 10))
        with self._lock:
            old_b = self._state.get("idea_bindings", {}).pop(ma_id, None)
            pid = str((old_b or {}).get("bound_cg_project_id") or "").strip()
            for k_pid, proj in self._state["projects"].items():
                if ma_id in (proj.get("assigned_ma_ids") or []):
                    proj["assigned_ma_ids"] = [x for x in proj["assigned_ma_ids"] if x != ma_id]
                    if ma_id not in (proj.get("freed_ma_ids") or []):
                        proj.setdefault("freed_ma_ids", []).append(ma_id)
                    if not pid:
                        pid = k_pid
                    self._recompute_project_status_locked(proj, ideas_map, max_items)
            if pid and mark_project_dead:
                self.mark_project_dead(pid, dead_status=dead_status, reason=dead_reason)
            else:
                self._save_registry_locked()
            return pid or None

    def sync_slot_statuses(
        self,
        ideas: Any = None,
        live_accounts_status: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Đồng bộ số slot thực tế dựa trên danh sách ideas hiện tại (giải phóng slot bài bị loại trùng hoặc bị xóa)."""
        ideas_map: Optional[Dict[str, Dict[str, Any]]] = None
        if isinstance(ideas, list):
            ideas_map = {str(it.get("ma_id")): it for it in ideas if isinstance(it, dict) and it.get("ma_id")}
        elif isinstance(ideas, dict):
            ideas_map = {str(k): v for k, v in ideas.items() if isinstance(v, dict)}

        cfg = self.get_workflow_config()
        max_items = int(cfg.get("max_items_per_cg_project", 10))
        with self._lock:
            changed = False
            if ideas_map is not None:
                # Phục hồi binding từ idea_info/saved_ideas nếu registry chưa có
                for ma_id, it in ideas_map.items():
                    pid = str(it.get("bound_cg_project_id") or "").strip()
                    purl = str(it.get("bound_cg_project_url") or "").strip()
                    bacc = str(it.get("bound_acc_id") or "").strip()
                    if not pid and purl:
                        pid, purl = parse_chatgpt_project_url(purl)
                    if pid and bacc and pid not in (self._state.get("dead_projects") or {}):
                        if ma_id not in self._state["idea_bindings"]:
                            self._state["idea_bindings"][ma_id] = {
                                "bound_acc_id": bacc,
                                "bound_cg_project_id": pid,
                                "bound_cg_project_url": purl or f"https://chatgpt.com/g/{pid}/project",
                                "bound_tab_slot": it.get("bound_tab_slot"),
                                "bound_project_name": str(it.get("bound_project_name") or ""),
                                "bound_owner_email": str(it.get("bound_owner_email") or ""),
                                "bound_owner_user_id": str(it.get("bound_owner_user_id") or ""),
                                "bound_owner_identity": str(it.get("bound_owner_identity") or ""),
                                "bound_at": time.time(),
                            }
                            changed = True
                        if pid not in self._state["projects"]:
                            self._state["projects"][pid] = {
                                "cg_project_id": pid,
                                "project_url": purl or f"https://chatgpt.com/g/{pid}/project",
                                "acc_id": bacc,
                                "tab_slot": it.get("bound_tab_slot"),
                                "name": str(it.get("bound_project_name") or f"Recovered_{pid[-6:]}"),
                                "owner_email": str(it.get("bound_owner_email") or ""),
                                "owner_user_id": str(it.get("bound_owner_user_id") or ""),
                                "owner_identity": str(it.get("bound_owner_identity") or ""),
                                "memory_mode": "project-only",
                                "status": "OPEN",
                                "created_at": time.time(),
                                "updated_at": time.time(),
                                "assigned_ma_ids": [ma_id],
                                "freed_ma_ids": [],
                            }
                            changed = True
                        elif ma_id not in (self._state["projects"][pid].get("assigned_ma_ids") or []):
                            self._state["projects"][pid].setdefault("assigned_ma_ids", []).append(ma_id)
                            changed = True

            for pid, proj in self._state["projects"].items():
                old_active = proj.get("active_count")
                old_status = proj.get("status")
                new_active = self._recompute_project_status_locked(proj, ideas_map, max_items)
                if new_active != old_active or proj.get("status") != old_status:
                    proj["updated_at"] = time.time()
                    changed = True

            if changed:
                self._save_registry_locked()
            return self.list_projects_summary(ideas=ideas_map, live_accounts_status=live_accounts_status)

    # ------------------------------------------------------------------
    # Manual & Auto Registration
    # ------------------------------------------------------------------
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

    def register_project(
        self,
        acc_id: str,
        project_url: str,
        name: str = "",
        tab_slot: Optional[int] = None,
        memory_mode: str = "project-only",
        owner_email: str = "",
        owner_user_id: str = "",
        owner_identity: str = "",
        live_accounts_status: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Đăng ký hoặc cập nhật một ChatGPT Project (tự động hoặc dán URL thủ công), gắn kèm danh tính Email chủ sở hữu."""
        pid, canonical_url = parse_chatgpt_project_url(project_url)
        if not pid:
            raise ValueError(
                "URL ChatGPT Project không hợp lệ. Phải có dạng https://chatgpt.com/g/g-p-xxxx/project"
            )
        mode_norm = str(memory_mode or "project-only").strip().lower()
        if mode_norm not in ("project-only", "project_only", "project only"):
            raise ValueError("Chế độ bộ nhớ bắt buộc phải là Project-only.")

        cfg = self.get_workflow_config()
        max_items = int(cfg.get("max_items_per_cg_project", 10))
        acc_norm = str(acc_id or "acc_1").strip()
        id_fields = self._resolve_acc_identity_fields(
            acc_norm,
            owner_email=owner_email,
            owner_user_id=owner_user_id,
            owner_identity=owner_identity,
            live_accounts_status=live_accounts_status,
        )
        with self._lock:
            existing = self._state["projects"].get(pid)
            now = time.time()
            if existing:
                if name.strip():
                    existing["name"] = name.strip()
                if acc_id.strip():
                    existing["acc_id"] = acc_id.strip()
                if tab_slot is not None:
                    existing["tab_slot"] = int(tab_slot)
                if id_fields["owner_email"] and not existing.get("owner_email"):
                    existing["owner_email"] = id_fields["owner_email"]
                if id_fields["owner_user_id"] and not existing.get("owner_user_id"):
                    existing["owner_user_id"] = id_fields["owner_user_id"]
                if id_fields["owner_identity"] and not existing.get("owner_identity"):
                    existing["owner_identity"] = id_fields["owner_identity"]
                existing["project_url"] = canonical_url
                existing["memory_mode"] = "project-only"
                existing["updated_at"] = now
                self._recompute_project_status_locked(existing, None, max_items)
                proj = copy.deepcopy(existing)
            else:
                same_acc_count = sum(
                    1 for p in self._state["projects"].values() if p.get("acc_id") == acc_norm
                )
                auto_name = name.strip() or (
                    f"{acc_norm}_T{(int(tab_slot) + 1) if tab_slot is not None else 'X'}_P{same_acc_count + 1:02d}"
                )
                proj_obj = {
                    "cg_project_id": pid,
                    "project_url": canonical_url,
                    "acc_id": acc_norm,
                    "tab_slot": int(tab_slot) if tab_slot is not None else None,
                    "name": auto_name,
                    "owner_email": id_fields["owner_email"],
                    "owner_user_id": id_fields["owner_user_id"],
                    "owner_identity": id_fields["owner_identity"],
                    "memory_mode": "project-only",
                    "status": "OPEN",
                    "created_at": now,
                    "updated_at": now,
                    "assigned_ma_ids": [],
                    "freed_ma_ids": [],
                    "active_ma_ids": [],
                    "rejected_ma_ids": [],
                    "active_count": 0,
                }
                self._state["projects"][pid] = proj_obj
                proj = copy.deepcopy(proj_obj)
            self._save_registry_locked()
            return proj

    def set_project_archived(self, cg_project_id: str, archived: bool = True) -> Optional[Dict[str, Any]]:
        cfg = self.get_workflow_config()
        max_items = int(cfg.get("max_items_per_cg_project", 10))
        with self._lock:
            proj = self._state["projects"].get(cg_project_id)
            if not proj:
                return None
            proj["status"] = "ARCHIVED_MANUAL" if archived else "OPEN"
            if not archived:
                self._recompute_project_status_locked(proj, None, max_items)
            proj["updated_at"] = time.time()
            self._save_registry_locked()
            return copy.deepcopy(proj)

    # ------------------------------------------------------------------
    # Binding & Locking Rules
    # ------------------------------------------------------------------
    def get_bound_project(
        self,
        ma_id: str,
        idea: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Lấy thông tin khóa cứng Project của `ma_id` (nếu đã từng viết dàn ý trong 1 Project)."""
        with self._lock:
            b = self._state["idea_bindings"].get(ma_id)
            if b and b.get("bound_cg_project_id"):
                res = copy.deepcopy(b)
                pid = res["bound_cg_project_id"]
                proj = self._state["projects"].get(pid)
                if proj:
                    res["bound_project_name"] = proj.get("name") or res.get("bound_project_name") or ""
                    res["bound_cg_project_url"] = proj.get("project_url") or res.get("bound_cg_project_url") or ""
                    if not res.get("bound_owner_email") and proj.get("owner_email"):
                        res["bound_owner_email"] = proj.get("owner_email") or ""
                    if not res.get("bound_owner_user_id") and proj.get("owner_user_id"):
                        res["bound_owner_user_id"] = proj.get("owner_user_id") or ""
                    if not res.get("bound_owner_identity") and proj.get("owner_identity"):
                        res["bound_owner_identity"] = proj.get("owner_identity") or ""
                return res
        if isinstance(idea, dict):
            pid = str(idea.get("bound_cg_project_id") or "").strip()
            purl = str(idea.get("bound_cg_project_url") or "").strip()
            bacc = str(idea.get("bound_acc_id") or "").strip()
            if not pid and purl:
                pid, purl = parse_chatgpt_project_url(purl)
            if pid and bacc:
                return {
                    "bound_acc_id": bacc,
                    "bound_cg_project_id": pid,
                    "bound_cg_project_url": purl or f"https://chatgpt.com/g/{pid}/project",
                    "bound_tab_slot": idea.get("bound_tab_slot"),
                    "bound_project_name": str(idea.get("bound_project_name") or ""),
                    "bound_owner_email": str(idea.get("bound_owner_email") or ""),
                    "bound_owner_user_id": str(idea.get("bound_owner_user_id") or ""),
                    "bound_owner_identity": str(idea.get("bound_owner_identity") or ""),
                }
        return None

    def bind_idea_to_project(
        self,
        ma_id: str,
        cg_project_id: str,
        acc_id: Optional[str] = None,
        ideas_map: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Khóa vĩnh viễn 1 `ma_id` vào đúng `cg_project_id`."""
        cfg = self.get_workflow_config()
        max_items = int(cfg.get("max_items_per_cg_project", 10))
        with self._lock:
            proj = self._state["projects"].get(cg_project_id)
            if not proj:
                raise KeyError(f"Không tìm thấy ChatGPT Project `{cg_project_id}` trong registry.")
            existing_b = self._state["idea_bindings"].get(ma_id)
            if existing_b and existing_b.get("bound_cg_project_id") and existing_b["bound_cg_project_id"] != cg_project_id:
                raise RuntimeError(
                    f"Tiêu đề {ma_id} đã được khóa cứng trên Project `{existing_b['bound_cg_project_id']}` "
                    f"(Nick {existing_b.get('bound_acc_id')}), nghiêm cấm chuyển sang Project khác `{cg_project_id}`."
                )

            if ma_id not in (proj.get("assigned_ma_ids") or []):
                proj.setdefault("assigned_ma_ids", []).append(ma_id)
            if ma_id in (proj.get("freed_ma_ids") or []):
                proj["freed_ma_ids"].remove(ma_id)

            b_acc = str(acc_id or proj.get("acc_id") or "acc_1")
            id_fields = self._resolve_acc_identity_fields(
                b_acc,
                owner_email=str(proj.get("owner_email") or ""),
                owner_user_id=str(proj.get("owner_user_id") or ""),
                owner_identity=str(proj.get("owner_identity") or ""),
            )
            if id_fields["owner_email"] and not proj.get("owner_email"):
                proj["owner_email"] = id_fields["owner_email"]
            if id_fields["owner_user_id"] and not proj.get("owner_user_id"):
                proj["owner_user_id"] = id_fields["owner_user_id"]
            if id_fields["owner_identity"] and not proj.get("owner_identity"):
                proj["owner_identity"] = id_fields["owner_identity"]

            binding = {
                "bound_acc_id": b_acc,
                "bound_cg_project_id": cg_project_id,
                "bound_cg_project_url": proj["project_url"],
                "bound_tab_slot": proj.get("tab_slot"),
                "bound_project_name": proj.get("name") or cg_project_id,
                "bound_owner_email": str(proj.get("owner_email") or id_fields["owner_email"] or ""),
                "bound_owner_user_id": str(proj.get("owner_user_id") or id_fields["owner_user_id"] or ""),
                "bound_owner_identity": str(proj.get("owner_identity") or id_fields["owner_identity"] or ""),
                "bound_at": time.time(),
            }
            self._state["idea_bindings"][ma_id] = binding
            proj["updated_at"] = time.time()
            self._recompute_project_status_locked(proj, ideas_map, max_items)
            self._save_registry_locked()
            return copy.deepcopy(binding)

    def acquire_bound_project_lock_nonblocking(self, ma_id: str, cg_project_id: str) -> bool:
        """Kiểm tra tức thì và chiếm khóa `cg_project_id` nếu đang rảnh (trả False ngay nếu tab khác đang chạy)."""
        with self._in_use_cond:
            holder = self._in_use_projects.get(cg_project_id)
            if holder is None or holder == ma_id:
                self._in_use_projects[cg_project_id] = ma_id
                return True
            return False

    def get_busy_tab_slots(self, acc_id: str) -> Set[int]:
        """Trả về tập `tab_slot` đang bận trên `acc_id` (đang chạy hoặc đang khởi tạo Project mới)."""
        cfg = self.get_workflow_config()
        tabs_per_acc = max(1, int(cfg.get("tabs_per_account", 3)))
        busy: Set[int] = set()
        with self._lock:
            for pid, _holder in self._in_use_projects.items():
                proj = self._state["projects"].get(pid)
                if proj and proj.get("acc_id") == acc_id and proj.get("tab_slot") is not None:
                    busy.add(int(proj["tab_slot"]) % tabs_per_acc)
            for c_acc, c_slot in self._creating_slots:
                if c_acc == acc_id:
                    busy.add(int(c_slot) % tabs_per_acc)
        return busy

    def get_open_tab_slots(self, acc_id: str) -> Set[int]:
        """Trả về tập `tab_slot` của `acc_id` đã có ít nhất 1 Project OPEN (< max_items)."""
        cfg = self.get_workflow_config()
        max_items = int(cfg.get("max_items_per_cg_project", 10))
        tabs_per_acc = max(1, int(cfg.get("tabs_per_account", 3)))
        slots: Set[int] = set()
        with self._lock:
            for proj in self._state["projects"].values():
                if proj.get("acc_id") != acc_id:
                    continue
                active_cnt = self._recompute_project_status_locked(proj, None, max_items)
                if proj.get("status") == "OPEN" and active_cnt < max_items and proj.get("tab_slot") is not None:
                    slots.add(int(proj["tab_slot"]) % tabs_per_acc)
        return slots

    def acquire_bound_project_lock(
        self,
        ma_id: str,
        cg_project_id: str,
        should_stop_cb: Optional[Callable[[], bool]] = None,
    ) -> bool:
        """
        Khóa độc quyền `cg_project_id` cho `ma_id` đang chạy trên trình duyệt,
        bảo đảm không bao giờ có 2 tab của cùng 1 nick thao tác đồng thời trong cùng 1 Project URL.
        """
        with self._in_use_cond:
            while True:
                holder = self._in_use_projects.get(cg_project_id)
                if holder is None or holder == ma_id:
                    self._in_use_projects[cg_project_id] = ma_id
                    return True
                if should_stop_cb and should_stop_cb():
                    return False
                self._in_use_cond.wait(timeout=1.0)

    def release_project_lock(self, cg_project_id: Optional[str], ma_id: Optional[str] = None) -> None:
        if not cg_project_id:
            return
        with self._in_use_cond:
            holder = self._in_use_projects.get(cg_project_id)
            if holder is not None and (ma_id is None or holder == ma_id):
                self._in_use_projects.pop(cg_project_id, None)
                self._in_use_cond.notify_all()

    def _find_reusable_open_project_locked(
        self,
        acc_id: str,
        tab_slot: int,
        max_items: int,
        ideas_map: Optional[Dict[str, Dict[str, Any]]],
        live_accounts_status: Optional[Dict[str, Dict[str, Any]]] = None,
        exclude_project_ids: Optional[Iterable[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Tìm Project OPEN (< max_items slot sạch) của đúng `acc_id` & đúng Email chủ sở hữu và KHÔNG đang bị tab khác chiếm giữ."""
        excluded_pids = {str(x).strip() for x in (exclude_project_ids or ()) if str(x).strip()}
        same_acc_candidates: List[Dict[str, Any]] = []
        dead_map = self._state.get("dead_projects") or {}
        for proj in self._state["projects"].values():
            if proj.get("acc_id") != acc_id:
                continue
            pid = proj["cg_project_id"]
            if pid in self._in_use_projects or pid in dead_map or pid in excluded_pids:
                continue
            st_cur = str(proj.get("status") or "").upper()
            if st_cur in ("DEAD_ACCOUNT", "INACCESSIBLE", "ARCHIVED_MANUAL", "IDENTITY_CHANGED"):
                continue
            h_chk = scp.evaluate_project_health(
                acc_id,
                project_status=st_cur,
                inaccessible_flag=(st_cur == "INACCESSIBLE"),
                inaccessible_reason=str(proj.get("dead_reason") or ""),
                live_accounts_status=live_accounts_status,
                treat_no_profile_as_dead=False,
                owner_email=str(proj.get("owner_email") or ""),
                owner_user_id=str(proj.get("owner_user_id") or ""),
                owner_identity=str(proj.get("owner_identity") or ""),
            )
            if not h_chk["usable"]:
                if h_chk.get("health") == "IDENTITY_CHANGED":
                    proj["status"] = "IDENTITY_CHANGED"
                    proj["dead_reason"] = str(h_chk.get("reason") or "")
                continue
            active_cnt = self._recompute_project_status_locked(proj, ideas_map, max_items)
            if proj.get("status") != "OPEN" or active_cnt >= max_items:
                continue
            same_acc_candidates.append(proj)

        if not same_acc_candidates:
            return None

        # Ưu tiên đúng `tab_slot`, sau đó đến project đang gần đầy hơn (giữ Project tập trung) nhưng phải trống lock
        exact_slot = [p for p in same_acc_candidates if p.get("tab_slot") == tab_slot]
        if exact_slot:
            exact_slot.sort(key=lambda p: (-int(p.get("active_count", 0)), float(p.get("created_at", 0.0))))
            return exact_slot[0]

        # Nếu có project thủ công chưa gán tab_slot (None) -> gán vào tab_slot hiện tại nếu tab_slot chưa có owner OPEN nào
        unslotted = [p for p in same_acc_candidates if p.get("tab_slot") is None]
        if unslotted:
            has_open_for_slot = any(
                p.get("acc_id") == acc_id and p.get("status") == "OPEN" and p.get("tab_slot") == tab_slot
                for p in self._state["projects"].values()
            )
            if not has_open_for_slot:
                chosen = unslotted[0]
                chosen["tab_slot"] = int(tab_slot)
                return chosen

        # Fallback: chỉ dùng project khác slot nếu tab_slot này thực sự đang thiếu project mà vẫn rảnh hoàn toàn?
        # Khoan: quy tắc người dùng nói rõ "1 lần viết của 1 nick chia làm 3 tab, 3 tab phải tạo 3 project khác nhau".
        # Nếu `tab_slot` hiện tại (ví dụ tab 1 hoặc tab 2) chưa từng có project OPEN riêng và tab 0 mới có 1 project,
        # ta chỉ trả về unslotted; còn nếu có slot khác rảnh và cùng acc đã có >= `tabs_per_account` OPEN project rồi thì dùng lại để tránh đẻ vô tận project thừa.
        cfg = self.get_workflow_config()
        tabs_per_acc = int(cfg.get("tabs_per_account", 3))
        busy_slots_now = self.get_busy_tab_slots(acc_id)
        open_slots_for_acc = {
            int(p["tab_slot"]) % max(1, tabs_per_acc)
            for p in self._state["projects"].values()
            if p.get("acc_id") == acc_id and p.get("status") == "OPEN" and p.get("tab_slot") is not None
        }
        # Nếu nick đã có đủ `tabs_per_acc` slot OPEN khác nhau (đã mở đủ 3 Project cho 3 Tab),
        # chỉ dùng lại project ở slot KHÔNG đang chạy bận để tránh gom về cùng 1 tab!
        if len(open_slots_for_acc) >= tabs_per_acc:
            non_busy = [
                p for p in same_acc_candidates
                if p.get("tab_slot") is None or (int(p["tab_slot"]) % max(1, tabs_per_acc)) not in busy_slots_now
            ]
            pool = non_busy or same_acc_candidates
            pool.sort(key=lambda p: (-int(p.get("active_count", 0)), float(p.get("created_at", 0.0))))
            return pool[0]
        return None

    def next_project_name(self, acc_id: str, tab_slot: int) -> str:
        with self._lock:
            seq = sum(1 for p in self._state["projects"].values() if p.get("acc_id") == acc_id) + 1
        acc_short = acc_id.replace("acc_", "N")
        return f"KB_{acc_short}_Tab{int(tab_slot) + 1}_P{seq:02d}"

    def acquire_project_for_outline(
        self,
        ma_id: str,
        preferred_acc_id: str,
        tab_slot: int,
        create_project_fn: Optional[Callable[[str, int, str], Dict[str, Any]]] = None,
        ideas: Any = None,
        idea: Optional[Dict[str, Any]] = None,
        should_stop_cb: Optional[Callable[[], bool]] = None,
        rebalance_if_busy: bool = False,
        preferred_slot_fn: Optional[Callable[[str], int]] = None,
        is_acc_usable_fn: Optional[Callable[[str], bool]] = None,
        live_accounts_status: Optional[Dict[str, Dict[str, Any]]] = None,
        exclude_project_ids: Optional[Iterable[str]] = None,
        force_new_project: bool = False,
    ) -> Tuple[Dict[str, Any], bool]:
        """
        Cấp phát & khóa độc quyền 1 ChatGPT Project (Project-Only, < 10 bài sạch) để chạy Dàn ý/Kịch bản cho `ma_id`.
        Trả về `(binding_dict, locked_acquired)`:
        - Nếu `ma_id` đã khóa cứng với 1 Project trước đó và Project đó đang RẢNH -> dùng lại đúng Project & Nick đó.
        - Nếu `force_new_project=True` hoặc Project cũ nằm trong `exclude_project_ids` -> GỠ Project cũ & bắt buộc tạo Project mới hoàn toàn.
        - Nếu Project cũ ĐANG BẬN bởi tab khác và `rebalance_if_busy=True` (Dàn ý đã sẵn sàng viết KB):
          tự động chuyển `ma_id` sang Project rảnh khác ở Tab 2 / Tab 3 (hoặc tạo mới cho Tab còn trống)
          để luôn chạy song song đủ `tabs_per_account` (3 Tab = 3 Project).
        """
        ideas_map: Optional[Dict[str, Dict[str, Any]]] = None
        if isinstance(ideas, list):
            ideas_map = {str(it.get("ma_id")): it for it in ideas if isinstance(it, dict) and it.get("ma_id")}
        elif isinstance(ideas, dict):
            ideas_map = {str(k): v for k, v in ideas.items() if isinstance(v, dict)}

        excluded_pids = {str(x).strip() for x in (exclude_project_ids or ()) if str(x).strip()}
        was_rebalanced = bool(force_new_project)
        cfg = self.get_workflow_config()
        max_items = int(cfg.get("max_items_per_cg_project", 10))
        tabs_per_acc = int(cfg.get("tabs_per_account", 3))
        acc_id = str(preferred_acc_id or "acc_1").strip()
        slot_idx = int(tab_slot) % max(1, tabs_per_acc)

        # 1. Nếu `ma_id` đã có Project từ trước — kiểm tra trước xem Nick/Project cũ có bị Out, hỏng, ĐỔI EMAIL hoặc bị yêu cầu xoay Project mới không!
        existing_binding = self.get_bound_project(ma_id, idea=idea)
        if existing_binding and existing_binding.get("bound_cg_project_id"):
            pid = existing_binding["bound_cg_project_id"]
            b_acc = str(existing_binding.get("bound_acc_id") or "").strip()
            with self._lock:
                old_p_obj = self._state["projects"].get(pid) or {}
                old_st = str(old_p_obj.get("status") or "").upper()
                is_dead_entry = pid in (self._state.get("dead_projects") or {})
            health_chk = scp.evaluate_project_health(
                b_acc,
                project_status=old_st,
                inaccessible_flag=(old_st == "INACCESSIBLE"),
                inaccessible_reason=str(old_p_obj.get("dead_reason") or ""),
                live_accounts_status=live_accounts_status,
                treat_no_profile_as_dead=False,
                owner_email=str(existing_binding.get("bound_owner_email") or old_p_obj.get("owner_email") or ""),
                owner_user_id=str(existing_binding.get("bound_owner_user_id") or old_p_obj.get("owner_user_id") or ""),
                owner_identity=str(existing_binding.get("bound_owner_identity") or old_p_obj.get("owner_identity") or ""),
            )
            acc_usable_ok = health_chk["usable"] and (
                True if not callable(is_acc_usable_fn) else bool(is_acc_usable_fn(b_acc))
            )
            dead_or_unusable = bool(is_dead_entry or not acc_usable_ok)
            rotate_forced = bool(force_new_project or pid in excluded_pids)
            if dead_or_unusable or rotate_forced:
                # Nick/Project cũ đã Out / 404 / đổi Email HOẶC quá ngưỡng lỗi -> TỰ GỠ link cũ!
                ph = str(health_chk.get("health") or "").upper()
                dead_st = (
                    "INACCESSIBLE"
                    if old_st == "INACCESSIBLE"
                    else ("IDENTITY_CHANGED" if ph == "IDENTITY_CHANGED" else "DEAD_ACCOUNT")
                )
                excluded_pids.add(pid)
                self.unbind_idea_project(
                    ma_id,
                    mark_project_dead=dead_or_unusable,
                    dead_status=dead_st,
                    dead_reason=(
                        health_chk.get("reason")
                        or (f"Project cũ {pid} đã lỗi quá ngưỡng -> xoay sang Project mới" if rotate_forced else f"Nick {b_acc} đã Out hoặc đổi Email")
                    ),
                    ideas_map=ideas_map,
                )
                was_rebalanced = True
                existing_binding = None

        if existing_binding and existing_binding.get("bound_cg_project_id"):
            pid = existing_binding["bound_cg_project_id"]
            if self.acquire_bound_project_lock_nonblocking(ma_id, pid):
                with self._lock:
                    if pid not in self._state["projects"]:
                        self._state["projects"][pid] = {
                            "cg_project_id": pid,
                            "project_url": existing_binding["bound_cg_project_url"],
                            "acc_id": existing_binding["bound_acc_id"],
                            "tab_slot": existing_binding.get("bound_tab_slot"),
                            "name": existing_binding.get("bound_project_name") or pid,
                            "memory_mode": "project-only",
                            "status": "OPEN",
                            "created_at": time.time(),
                            "updated_at": time.time(),
                            "assigned_ma_ids": [],
                            "freed_ma_ids": [],
                        }
                    bound = self.bind_idea_to_project(ma_id, pid, acc_id=existing_binding["bound_acc_id"], ideas_map=ideas_map)
                    bound["rebalanced"] = False
                return bound, True

            if rebalance_if_busy:
                # Project cũ đang chạy mã khác -> tháo khỏi Project cũ để phân sang Tab/Project khác chạy song song ngay!
                with self._lock:
                    old_proj = self._state["projects"].get(pid)
                    if old_proj:
                        if ma_id in (old_proj.get("assigned_ma_ids") or []):
                            old_proj["assigned_ma_ids"] = [x for x in old_proj["assigned_ma_ids"] if x != ma_id]
                        if ma_id not in (old_proj.get("freed_ma_ids") or []):
                            old_proj.setdefault("freed_ma_ids", []).append(ma_id)
                        self._recompute_project_status_locked(old_proj, ideas_map, max_items)
                    self._state["idea_bindings"].pop(ma_id, None)
                    self._save_registry_locked()
                was_rebalanced = True
                busy_s = self.get_busy_tab_slots(acc_id)
                if slot_idx in busy_s:
                    if callable(preferred_slot_fn):
                        slot_idx = int(preferred_slot_fn(acc_id)) % max(1, tabs_per_acc)
                    else:
                        free_slots = [s for s in range(tabs_per_acc) if s not in busy_s]
                        if free_slots:
                            slot_idx = free_slots[0]
            else:
                if not self.acquire_bound_project_lock(ma_id, pid, should_stop_cb=should_stop_cb):
                    return existing_binding, False
                with self._lock:
                    if pid not in self._state["projects"]:
                        self._state["projects"][pid] = {
                            "cg_project_id": pid,
                            "project_url": existing_binding["bound_cg_project_url"],
                            "acc_id": existing_binding["bound_acc_id"],
                            "tab_slot": existing_binding.get("bound_tab_slot"),
                            "name": existing_binding.get("bound_project_name") or pid,
                            "memory_mode": "project-only",
                            "status": "OPEN",
                            "created_at": time.time(),
                            "updated_at": time.time(),
                            "assigned_ma_ids": [],
                            "freed_ma_ids": [],
                        }
                    bound = self.bind_idea_to_project(ma_id, pid, acc_id=existing_binding["bound_acc_id"], ideas_map=ideas_map)
                    bound["rebalanced"] = False
                return bound, True

        # 2. Tuần tự hóa việc tìm/tạo theo (acc_id, slot_idx) để tránh 2 thread cùng tạo trùng cho 1 slot
        create_lk = self._get_slot_create_lock(acc_id, slot_idx)
        slot_key = (acc_id, slot_idx)
        with self._lock:
            self._creating_slots.add(slot_key)
        try:
            with create_lk:
                with self._lock:
                    # Double check nếu ma_id vừa được bind trong lúc đợi lock
                    existing_binding = None if force_new_project else self.get_bound_project(ma_id, idea=idea)
                    if existing_binding and existing_binding.get("bound_cg_project_id"):
                        pid = existing_binding["bound_cg_project_id"]
                        if pid not in excluded_pids:
                            if self.acquire_bound_project_lock_nonblocking(ma_id, pid):
                                existing_binding["rebalanced"] = was_rebalanced
                                return existing_binding, True
                            if not rebalance_if_busy:
                                if not self.acquire_bound_project_lock(ma_id, pid, should_stop_cb=should_stop_cb):
                                    return existing_binding, False
                                return existing_binding, True

                    reusable = None
                    if (not force_new_project) or (create_project_fn is None):
                        reusable = self._find_reusable_open_project_locked(
                            acc_id,
                            slot_idx,
                            max_items,
                            ideas_map,
                            live_accounts_status=live_accounts_status,
                            exclude_project_ids=excluded_pids,
                        )
                    if reusable is not None:
                        pid = reusable["cg_project_id"]
                        self._in_use_projects[pid] = ma_id
                        bound = self.bind_idea_to_project(ma_id, pid, acc_id=acc_id, ideas_map=ideas_map)
                        bound["rebalanced"] = was_rebalanced
                        return bound, True

                # Không có Project OPEN nào phù hợp cho (acc_id, slot_idx) -> tạo mới trên ChatGPT Web
                if create_project_fn is None:
                    raise RuntimeError(
                        f"Chưa có ChatGPT Project-Only rảnh (<{max_items} bài) cho Nick {acc_id} Tab {slot_idx + 1} "
                        "và không có hàm tạo Project tự động."
                    )

                suggested_name = self.next_project_name(acc_id, slot_idx)
                created = create_project_fn(acc_id, slot_idx, suggested_name)
                purl = str(created.get("project_url") or "").strip()
                mem_mode = str(created.get("memory_mode") or "project-only").strip()
                reg_proj = self.register_project(
                    acc_id=acc_id,
                    project_url=purl,
                    name=str(created.get("name") or suggested_name),
                    tab_slot=slot_idx,
                    memory_mode=mem_mode,
                    owner_email=str(created.get("owner_email") or ""),
                    owner_user_id=str(created.get("owner_user_id") or ""),
                    owner_identity=str(created.get("owner_identity") or ""),
                    live_accounts_status=live_accounts_status,
                )
                pid = reg_proj["cg_project_id"]
                if not self.acquire_bound_project_lock(ma_id, pid, should_stop_cb=should_stop_cb):
                    raise RuntimeError(f"Đã dừng khi chờ khóa Project mới `{pid}`.")
                bound = self.bind_idea_to_project(ma_id, pid, acc_id=acc_id, ideas_map=ideas_map)
                bound["rebalanced"] = was_rebalanced
                return bound, True
        finally:
            with self._lock:
                self._creating_slots.discard(slot_key)

    # ------------------------------------------------------------------
    # Scheduler Helper: 3 Tabs = 3 Distinct Projects
    # ------------------------------------------------------------------
    @staticmethod
    def order_ideas_for_project_parallelism(pending_ideas: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Sắp xếp xen kẽ (round-robin) theo `bound_cg_project_id` để khi mở 3 tab song song,
        mỗi tab lấy ngay 1 bài thuộc Project khác nhau (thay vì kẹt chờ cùng 1 Project).
        Những bài chưa có `bound_cg_project_id` (lượt tạo Dàn ý mới) giữ nguyên thứ tự gốc ở đầu/sau hợp lý.
        """
        if len(pending_ideas) <= 1:
            return list(pending_ideas)
        unbound: List[Dict[str, Any]] = []
        buckets: Dict[str, deque] = defaultdict(deque)
        bucket_order: List[str] = []
        for it in pending_ideas:
            pid = str(it.get("bound_cg_project_id") or "").strip()
            if not pid:
                unbound.append(it)
            else:
                if pid not in buckets:
                    bucket_order.append(pid)
                buckets[pid].append(it)

        interleaved: List[Dict[str, Any]] = []
        active_keys = list(bucket_order)
        while active_keys:
            next_keys = []
            for k in active_keys:
                q = buckets[k]
                if q:
                    interleaved.append(q.popleft())
                if q:
                    next_keys.append(k)
            active_keys = next_keys
        return unbound + interleaved

    # ------------------------------------------------------------------
    # Reporting / UI Payload
    # ------------------------------------------------------------------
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
        max_items = int(cfg.get("max_items_per_cg_project", 10))
        with self._lock:
            dead_map = self._state.get("dead_projects") or {}
            projects_out: List[Dict[str, Any]] = []
            for pid, proj in self._state["projects"].items():
                active_cnt = self._recompute_project_status_locked(proj, ideas_map, max_items)
                item = copy.deepcopy(proj)
                item["max_items"] = max_items
                item["active_count"] = active_cnt
                item["in_use_by"] = self._in_use_projects.get(pid)
                dead_rec = dead_map.get(pid) or {}
                st_eff = str(dead_rec.get("status") or item.get("status") or "OPEN").upper()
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
                key=lambda p: (
                    0 if p.get("project_usable") else 1,
                    str(p.get("acc_id") or ""),
                    99 if p.get("tab_slot") is None else int(p.get("tab_slot")),
                    0 if p.get("status") == "OPEN" else 1,
                    float(p.get("created_at") or 0.0),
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
                "config": cfg,
                "projects": projects_out,
                "total_projects": len(projects_out),
                "open_projects": sum(1 for p in projects_out if p.get("status") == "OPEN" and p.get("project_usable")),
                "full_projects": sum(1 for p in projects_out if p.get("status") == "FULL"),
                "dead_projects": sum(1 for p in projects_out if not p.get("project_usable")),
                "alive_bound_ideas": alive_bound_count,
                "dead_bound_ideas": dead_bound_ideas,
                "dead_bound_count": len(dead_bound_ideas),
                "bindings_count": len(self._state.get("idea_bindings") or {}),
            }
