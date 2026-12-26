# -*- coding: utf-8 -*-
"""随手记事本持久化与多进程同步服务（零新增依赖）。

支持应用内 `NotepadView` 与系统级全局热键悬浮便签窗（`utils.notepad_popup`）共享同一份本地数据：
- 原子落盘（`.tmp` -> `os.replace`），防止并发读写或异常断电损坏笔记；
- 基于文件 `mtime_ns` 的跨进程自动增量重载；
- 支持置顶、颜色标签、全文检索、导入文本文件、导出 `.md` / `.txt` 与字数/行数统计。
"""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import re
import threading
import uuid
from typing import Any, Callable, Dict, List, Optional


NOTE_COLOR_TAGS: Dict[str, str] = {
    "default": "默认",
    "blue": "蓝色",
    "green": "绿色",
    "amber": "橙色",
    "red": "红色",
}


class NotepadService:
    """本地多笔记随手记事本存储与检索服务。"""

    MAX_NOTES = 500
    _lock_cls = threading.RLock()
    _singleton: Optional["NotepadService"] = None

    @classmethod
    def instance(cls, config_service: Any = None) -> "NotepadService":
        with cls._lock_cls:
            if cls._singleton is None:
                cls._singleton = cls(config_service=config_service)
            elif config_service is not None and cls._singleton.config_service is None:
                cls._singleton.config_service = config_service
            return cls._singleton

    def __init__(
        self,
        config_service: Any = None,
        *,
        store_path: Optional[Path] = None,
    ) -> None:
        self.config_service = config_service
        if store_path is not None:
            self.store_path = Path(store_path)
        elif config_service is not None and hasattr(config_service, "get_data_dir"):
            self.store_path = Path(config_service.get_data_dir()) / "notepad_notes.json"
        else:
            self.store_path = Path.cwd() / "notepad_notes.json"

        self._lock = threading.RLock()
        self._listeners: List[Callable[[], None]] = []
        self._last_mtime_ns: int = -1
        self.active_id: str = ""
        self.notes: List[Dict[str, Any]] = []
        self.reload()

    # ------------------------------------------------------------------
    # 持久化与跨进程同步
    # ------------------------------------------------------------------

    def _file_mtime_ns(self) -> int:
        try:
            return self.store_path.stat().st_mtime_ns
        except OSError:
            return -1

    def reload(self) -> None:
        """从磁盘加载最新笔记数据（若磁盘文件被外部悬浮窗进程更新则自动同步）。"""
        with self._lock:
            if not self.store_path.is_file():
                self.notes = []
                self.active_id = ""
                self._last_mtime_ns = -1
                return
            try:
                raw = json.loads(self.store_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    notes = raw.get("notes") or []
                    self.active_id = str(raw.get("active_id") or "")
                elif isinstance(raw, list):
                    notes = raw
                    self.active_id = ""
                else:
                    notes = []
                cleaned: List[Dict[str, Any]] = []
                for item in notes[: self.MAX_NOTES]:
                    if isinstance(item, dict) and item.get("id"):
                        cleaned.append(self._normalize_note(item))
                self.notes = self._sorted_notes(cleaned)
                if self.active_id and not any(n["id"] == self.active_id for n in self.notes):
                    self.active_id = self.notes[0]["id"] if self.notes else ""
                elif not self.active_id and self.notes:
                    self.active_id = self.notes[0]["id"]
                self._last_mtime_ns = self._file_mtime_ns()
            except Exception:
                pass

    def _sync_if_stale_locked(self) -> None:
        cur_mtime = self._file_mtime_ns()
        if cur_mtime != self._last_mtime_ns:
            self.reload()

    def _save_locked(self) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self.notes = self._sorted_notes(self.notes)[: self.MAX_NOTES]
        payload = {
            "active_id": self.active_id,
            "notes": self.notes,
        }
        import uuid as _uuid
        tmp_path = self.store_path.with_name(f".{self.store_path.name}.{os.getpid()}.{_uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp_path, self.store_path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
        self._last_mtime_ns = self._file_mtime_ns()

    def reload_and_notify(self) -> None:
        self.reload()
        self._notify_listeners()

    def add_listener(self, cb: Callable[[], None]) -> None:
        if not callable(cb):
            return
        with self._lock:
            if cb not in self._listeners:
                self._listeners.append(cb)

    def remove_listener(self, cb: Callable[[], None]) -> None:
        with self._lock:
            if cb in self._listeners:
                self._listeners.remove(cb)

    def _notify_listeners(self) -> None:
        with self._lock:
            cbs = list(self._listeners)
        for cb in cbs:
            try:
                cb()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # 数据标准化与辅助统计
    # ------------------------------------------------------------------

    @staticmethod
    def _now_str() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def derive_title(title: str, content: str) -> str:
        t = (title or "").strip()
        if t:
            return t[:80]
        for line in (content or "").splitlines():
            s = line.strip().lstrip("#").strip()
            if s:
                return s[:40]
        return "未命名便签"

    @classmethod
    def _normalize_note(cls, raw: Dict[str, Any]) -> Dict[str, Any]:
        content = str(raw.get("content") or "")
        raw_title = str(raw.get("title") or "")
        tag = str(raw.get("color_tag") or "default")
        if tag not in NOTE_COLOR_TAGS:
            tag = "default"
        now = cls._now_str()
        created = str(raw.get("created_at") or now)
        updated = str(raw.get("updated_at") or created)
        return {
            "id": str(raw.get("id") or uuid.uuid4().hex[:12]),
            "title": raw_title,
            "display_title": cls.derive_title(raw_title, content),
            "content": content,
            "pinned": bool(raw.get("pinned", False)),
            "color_tag": tag,
            "created_at": created,
            "updated_at": updated,
        }

    @staticmethod
    def _sorted_notes(notes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return sorted(
            notes,
            key=lambda n: (0 if n.get("pinned") else 1, -(NotepadService._ts_key(n.get("updated_at", "")))),
        )

    @staticmethod
    def _ts_key(ts: str) -> float:
        try:
            return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").timestamp()
        except Exception:
            return 0.0

    @staticmethod
    def compute_stats(text: str) -> Dict[str, int]:
        s = text or ""
        chars = len(s)
        non_ws = len(re.sub(r"\s+", "", s))
        lines = len(s.splitlines()) if s else 0
        # 中英文混合词数统计：连续英文数字算 1 词，单个中日韩字符算 1 词
        cjk = len(re.findall(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]", s))
        latin_words = len(re.findall(r"[A-Za-z0-9_]+", s))
        return {
            "chars": chars,
            "non_ws_chars": non_ws,
            "lines": lines,
            "words": cjk + latin_words,
        }

    # ------------------------------------------------------------------
    # CRUD 与文件导入导出
    # ------------------------------------------------------------------

    def list_notes(self, query: str = "", color_tag: str = "") -> List[Dict[str, Any]]:
        with self._lock:
            self._sync_if_stale_locked()
            q = (query or "").strip().lower()
            tag = (color_tag or "").strip().lower()
            res: List[Dict[str, Any]] = []
            for n in self.notes:
                if tag and tag != "all" and n.get("color_tag") != tag:
                    continue
                if q:
                    hay = f"{n.get('display_title', '')}\n{n.get('title', '')}\n{n.get('content', '')}".lower()
                    if q not in hay:
                        continue
                res.append(dict(n))
            return res

    def get_note(self, note_id: str) -> Optional[Dict[str, Any]]:
        if not note_id:
            return None
        with self._lock:
            self._sync_if_stale_locked()
            for n in self.notes:
                if n["id"] == note_id:
                    return dict(n)
            return None

    def get_or_create_active_note(self) -> Dict[str, Any]:
        """获取当前激活的便签；若尚无任何笔记则自动初始化一条空白随手便签。"""
        with self._lock:
            self._sync_if_stale_locked()
            if self.active_id:
                for n in self.notes:
                    if n["id"] == self.active_id:
                        return dict(n)
            if self.notes:
                self.active_id = self.notes[0]["id"]
                self._save_locked()
                return dict(self.notes[0])
            created = self._create_note_locked(title="", content="", notify=False)
            return dict(created)

    def set_active_note(self, note_id: str) -> bool:
        with self._lock:
            self._sync_if_stale_locked()
            if any(n["id"] == note_id for n in self.notes):
                if self.active_id != note_id:
                    self.active_id = note_id
                    self._save_locked()
                return True
            return False

    def _create_note_locked(
        self,
        *,
        title: str = "",
        content: str = "",
        color_tag: str = "default",
        pinned: bool = False,
        notify: bool = True,
    ) -> Dict[str, Any]:
        now = self._now_str()
        note = self._normalize_note(
            {
                "id": uuid.uuid4().hex[:12],
                "title": title,
                "content": content,
                "color_tag": color_tag,
                "pinned": pinned,
                "created_at": now,
                "updated_at": now,
            }
        )
        self.notes.insert(0, note)
        self.active_id = note["id"]
        self._save_locked()
        if notify:
            self._notify_listeners()
        return dict(note)

    def create_note(
        self,
        title: str = "",
        content: str = "",
        *,
        color_tag: str = "default",
        pinned: bool = False,
    ) -> Dict[str, Any]:
        with self._lock:
            self._sync_if_stale_locked()
            created = self._create_note_locked(
                title=title,
                content=content,
                color_tag=color_tag,
                pinned=pinned,
                notify=False,
            )
        self._notify_listeners()
        return created

    def update_note(
        self,
        note_id: str,
        *,
        title: Optional[str] = None,
        content: Optional[str] = None,
        color_tag: Optional[str] = None,
        pinned: Optional[bool] = None,
        notify: bool = True,
    ) -> Optional[Dict[str, Any]]:
        if not note_id:
            return None
        updated_copy: Optional[Dict[str, Any]] = None
        changed = False
        with self._lock:
            self._sync_if_stale_locked()
            for idx, n in enumerate(self.notes):
                if n["id"] != note_id:
                    continue
                new_title = n["title"] if title is None else str(title)
                new_content = n["content"] if content is None else str(content)
                new_tag = n["color_tag"] if color_tag is None else (
                    color_tag if color_tag in NOTE_COLOR_TAGS else n["color_tag"]
                )
                new_pin = n["pinned"] if pinned is None else bool(pinned)
                if (
                    new_title == n["title"]
                    and new_content == n["content"]
                    and new_tag == n["color_tag"]
                    and new_pin == n["pinned"]
                ):
                    return dict(n)
                n["title"] = new_title
                n["content"] = new_content
                n["display_title"] = self.derive_title(new_title, new_content)
                n["color_tag"] = new_tag
                n["pinned"] = new_pin
                n["updated_at"] = self._now_str()
                self.notes[idx] = n
                self.active_id = note_id
                self._save_locked()
                updated_copy = dict(n)
                changed = True
                break
        if changed and notify:
            self._notify_listeners()
        return updated_copy

    def toggle_pin(self, note_id: str) -> Optional[Dict[str, Any]]:
        note = self.get_note(note_id)
        if note is None:
            return None
        return self.update_note(note_id, pinned=not bool(note.get("pinned")))

    def delete_note(self, note_id: str) -> bool:
        removed = False
        with self._lock:
            self._sync_if_stale_locked()
            before = len(self.notes)
            self.notes = [n for n in self.notes if n["id"] != note_id]
            if len(self.notes) < before:
                removed = True
                if self.active_id == note_id:
                    self.active_id = self.notes[0]["id"] if self.notes else ""
                self._save_locked()
        if removed:
            self._notify_listeners()
        return removed

    def import_files(self, paths: List[Path]) -> List[Dict[str, Any]]:
        """导入拖入或选中的本地文本/Markdown文件为新笔记。"""
        imported: List[Dict[str, Any]] = []
        for raw_p in paths:
            p = Path(raw_p)
            if not p.is_file():
                continue
            try:
                if p.stat().st_size > 10 * 1024 * 1024:
                    continue
            except OSError:
                continue
            text = None
            for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
                try:
                    text = p.read_text(encoding=enc)
                    break
                except Exception:
                    continue
            if text is None:
                continue
            created = self.create_note(title=p.stem, content=text[:500_000])
            imported.append(created)
        return imported

    def export_note(self, note_id: str, dest_path: Path) -> Path:
        note = self.get_note(note_id)
        if note is None:
            raise ValueError(f"未找到笔记: {note_id}")
        out = Path(dest_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(note.get("content") or "", encoding="utf-8")
        return out
