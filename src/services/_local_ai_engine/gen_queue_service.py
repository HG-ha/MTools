# -*- coding: utf-8 -*-
"""本地 AI 生图 / 生视频串行任务队列服务（仅服务于本地模型工作台，不影响其他界面）。"""

from __future__ import annotations

import copy
from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable, Optional
import uuid


QUEUE_ACTIVE_STATES = ("queued", "running")
QUEUE_FINISHED_STATES = ("done", "failed", "canceled")
_QUEUE_ALL_STATES = QUEUE_ACTIVE_STATES + QUEUE_FINISHED_STATES
_QUEUE_FILENAME = "local_ai_gen_queue.json"
_MAX_PERSISTED_TASKS = 200
_GLOBAL_EXEC_LOCK = threading.Lock()


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _rebase_media_path_str(raw: str, *, data_dir: Path, output_dir: Path) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    p = Path(s)
    if p.exists():
        return s
    norm = s.replace("\\", "/")
    for marker, target_root in (
        ("/output/ai_studio/", output_dir / "ai_studio"),
        ("/cache/pasted_media/", data_dir / "cache" / "pasted_media"),
        ("/cache/annotated_refs/", data_dir / "cache" / "annotated_refs"),
    ):
        idx = norm.rfind(marker)
        if idx >= 0:
            cand = target_root / norm[idx + len(marker):].lstrip("/")
            if cand.exists():
                return str(cand)
    return s


@dataclass
class GenQueueTask:
    """单个本地生图或生视频任务快照。"""

    id: str
    kind: str  # "image_gen" | "video_gen"
    session_id: str
    model_id: str
    model_title: str
    prompt: str
    params: dict[str, Any] = field(default_factory=dict)
    state: str = "queued"  # queued | running | done | failed | canceled
    progress: float = 0.0
    status_text: str = "等待排队执行…"
    output_path: str = ""
    metrics: str = ""
    error: str = ""
    created_at: float = 0.0
    started_at: float = 0.0
    finished_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "GenQueueTask":
        if not isinstance(raw, dict):
            raise ValueError("queue task entry must be a dict")
        raw_params = raw.get("params")
        safe_params = copy.deepcopy(raw_params) if isinstance(raw_params, dict) else {}
        raw_state = str(raw.get("state") or "").strip().lower()
        error_val = str(raw.get("error") or "")
        status_val = str(raw.get("status_text") or "")
        if raw_state not in _QUEUE_ALL_STATES:
            raw_state = "failed"
            if not error_val:
                error_val = "任务状态字段已损坏，已暂停自动执行"
            status_val = "状态异常"
        return cls(
            id=str(raw.get("id") or uuid.uuid4().hex[:12]),
            kind=str(raw.get("kind") or "image_gen"),
            session_id=str(raw.get("session_id") or ""),
            model_id=str(raw.get("model_id") or ""),
            model_title=str(raw.get("model_title") or ""),
            prompt=str(raw.get("prompt") or ""),
            params=safe_params,
            state=raw_state,
            progress=max(0.0, min(1.0, _safe_float(raw.get("progress"), 0.0))),
            status_text=status_val,
            output_path=str(raw.get("output_path") or ""),
            metrics=str(raw.get("metrics") or ""),
            error=error_val,
            created_at=_safe_float(raw.get("created_at"), 0.0),
            started_at=_safe_float(raw.get("started_at"), 0.0),
            finished_at=_safe_float(raw.get("finished_at"), 0.0),
        )

    def copy(self) -> "GenQueueTask":
        return GenQueueTask.from_dict(self.to_dict())


class LocalAiGenQueueService:
    """线程安全、JSON 持久化、单 worker 串行调度的本地生图/生视频任务队列。"""

    _instances: dict[str, "LocalAiGenQueueService"] = {}
    _instances_lock = threading.RLock()

    @classmethod
    def instance(cls, config_service: Any, engine_service: Any) -> "LocalAiGenQueueService":
        data_dir = str(Path(config_service.get_data_dir()).resolve())
        with cls._instances_lock:
            inst = cls._instances.get(data_dir)
            if inst is None:
                inst = cls(config_service=config_service, engine_service=engine_service)
                cls._instances[data_dir] = inst
            else:
                inst.config_service = config_service
                inst.engine_service = engine_service
                inst._stopped = False
            return inst

    @classmethod
    def pause_all_instances(cls) -> None:
        with cls._instances_lock:
            insts = list(cls._instances.values())
        for inst in insts:
            try:
                inst.set_paused(True)
            except Exception:
                pass

    @classmethod
    def has_any_active_task(cls) -> bool:
        with cls._instances_lock:
            insts = list(cls._instances.values())
        return any(inst.has_active_tasks() for inst in insts)

    @classmethod
    def has_any_running_task(cls) -> bool:
        with cls._instances_lock:
            insts = list(cls._instances.values())
        return any(inst.has_running_task() for inst in insts)

    @classmethod
    def stop_instance_for_dir(cls, data_dir: Path) -> None:
        key = str(Path(data_dir).resolve())
        with cls._instances_lock:
            inst = cls._instances.get(key)
        if inst is not None:
            inst.stop()

    @classmethod
    def rebase_persisted_paths(cls, old_dir: Path, new_dir: Path) -> int:
        """迁移 data_dir 后将新目录下 local_ai_gen_queue.json 中的旧绝对路径重定位到新目录。"""
        q_path = Path(new_dir) / _QUEUE_FILENAME
        if not q_path.is_file():
            return 0
        old_raw = str(Path(old_dir)).replace("\\", "/").rstrip("/")
        old_res = str(Path(old_dir).resolve()).replace("\\", "/").rstrip("/")
        old_prefixes = tuple(dict.fromkeys(p for p in (old_res, old_raw) if p))
        new_s = str(Path(new_dir).resolve()).replace("\\", "/").rstrip("/")
        if not old_prefixes or old_res == new_s:
            return 0
        try:
            payload = json.loads(q_path.read_text(encoding="utf-8"))
        except Exception:
            return 0
        tasks = payload.get("tasks") if isinstance(payload, dict) else None
        if not isinstance(tasks, list):
            return 0

        def _rewrite(val: str) -> tuple[str, bool]:
            nv = val.replace("\\", "/")
            for old_s in old_prefixes:
                if nv == old_s or nv.startswith(old_s + "/"):
                    return str(Path(new_s + nv[len(old_s):])), True
            return val, False

        changed = 0
        for item in tasks:
            if not isinstance(item, dict):
                continue
            out_p = item.get("output_path")
            if isinstance(out_p, str) and out_p:
                new_p, did = _rewrite(out_p)
                if did:
                    item["output_path"] = new_p
                    changed += 1
            params = item.get("params")
            if isinstance(params, dict):
                for list_k in ("ref_images", "ref_videos", "ref_audios"):
                    vals = params.get(list_k)
                    if isinstance(vals, list):
                        new_list = []
                        for x in vals:
                            if isinstance(x, str) and x:
                                np_s, did = _rewrite(x)
                                new_list.append(np_s)
                                if did:
                                    changed += 1
                            else:
                                new_list.append(x)
                        params[list_k] = new_list
                end_v = params.get("end_image")
                if isinstance(end_v, str) and end_v:
                    ne, did = _rewrite(end_v)
                    if did:
                        params["end_image"] = ne
                        changed += 1
        if changed > 0:
            tmp = q_path.with_name(f"{q_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            try:
                tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, q_path)
            except Exception:
                tmp.unlink(missing_ok=True)
        return changed

    def __init__(
        self,
        config_service: Any,
        engine_service: Any,
        *,
        persist_path: Optional[Path] = None,
        runner_fn: Optional[Callable[[GenQueueTask, threading.Event, Callable[[float, str], None]], dict[str, Any]]] = None,
    ) -> None:
        self.config_service = config_service
        self.engine_service = engine_service
        self._persist_path = (
            Path(persist_path)
            if persist_path is not None
            else (Path(config_service.get_data_dir()) / _QUEUE_FILENAME)
        )
        self._had_parent_dir: bool = self._persist_path.parent.exists()
        self._runner_fn = runner_fn

        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._tasks: list[GenQueueTask] = []
        self._paused: bool = False
        self._stopped: bool = False
        self._active_task_id: str = ""
        self._active_cancel_event: Optional[threading.Event] = None
        self._worker_thread: Optional[threading.Thread] = None
        self._listeners: list[Callable[[list[GenQueueTask]], None]] = []
        self._complete_listeners: list[Callable[[GenQueueTask], None]] = []
        self._last_progress_emit_ts: float = 0.0

        self._load()

    def stop(self) -> None:
        """停止调度器并阻止其后续写盘重建已被删除的旧目录。"""
        with self._cond:
            self._stopped = True
            self._paused = True
            if self._active_cancel_event is not None:
                self._active_cancel_event.set()
            self._cond.notify_all()

    shutdown = stop

    # ── 持久化 ────────────────────────────────────────────────────

    def _rebase_task_paths(self, task: GenQueueTask) -> bool:
        if self.config_service is None:
            return False
        try:
            d_dir = Path(self.config_service.get_data_dir())
            o_dir = Path(self.config_service.get_output_dir())
        except Exception:
            return False
        changed = False
        if task.output_path:
            rebased = _rebase_media_path_str(task.output_path, data_dir=d_dir, output_dir=o_dir)
            if rebased != task.output_path:
                task.output_path = rebased
                changed = True
        p = task.params
        if isinstance(p, dict):
            for list_k in ("ref_images", "ref_videos", "ref_audios"):
                vals = p.get(list_k)
                if isinstance(vals, list):
                    new_vals = []
                    for x in vals:
                        if isinstance(x, str) and x:
                            rx = _rebase_media_path_str(x, data_dir=d_dir, output_dir=o_dir)
                            if rx != x:
                                changed = True
                            new_vals.append(rx)
                        else:
                            new_vals.append(x)
                    p[list_k] = new_vals
            end_v = p.get("end_image")
            if isinstance(end_v, str) and end_v:
                re_end = _rebase_media_path_str(end_v, data_dir=d_dir, output_dir=o_dir)
                if re_end != end_v:
                    p["end_image"] = re_end
                    changed = True
        return changed

    def _load(self) -> None:
        if not self._persist_path.is_file():
            return
        try:
            payload = json.loads(self._persist_path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(payload, dict):
            return
        raw_tasks = payload.get("tasks")
        if not isinstance(raw_tasks, list):
            return
        loaded: list[GenQueueTask] = []
        had_pending = False
        dirty = False
        for item in raw_tasks:
            if not isinstance(item, dict):
                dirty = True
                continue
            try:
                task = GenQueueTask.from_dict(item)
            except Exception:
                dirty = True
                continue
            if self._rebase_task_paths(task):
                dirty = True
            if task.state == "running":
                task.state = "queued"
                task.progress = 0.0
                task.status_text = "上次退出时未完成，点击「继续队列」恢复"
                had_pending = True
                dirty = True
            elif task.state == "queued":
                had_pending = True
            loaded.append(task)
        trimmed = self._trim_tasks(loaded)
        if len(trimmed) != len(loaded):
            dirty = True
        self._tasks = trimmed
        persisted_paused = bool(payload.get("paused", False))
        # 尊重上次保存的 paused 状态；重启后若存在遗留任务，默认先暂停等待用户确认继续，避免开机即拉满 GPU
        if persisted_paused or had_pending:
            self._paused = True
        if dirty:
            with self._lock:
                self._save_locked()

    @staticmethod
    def _trim_tasks(tasks: list[GenQueueTask], limit: int = _MAX_PERSISTED_TASKS) -> list[GenQueueTask]:
        """超出持久化上限时优先保留全部活跃任务（queued/running），仅裁掉最旧的已结束记录。"""
        if len(tasks) <= limit:
            return list(tasks)
        excess = len(tasks) - limit
        drop_indices: set[int] = set()
        for idx, t in enumerate(tasks):
            if excess <= 0:
                break
            if t.state in QUEUE_FINISHED_STATES:
                drop_indices.add(idx)
                excess -= 1
        return [t for idx, t in enumerate(tasks) if idx not in drop_indices]

    def _save_locked(self) -> None:
        self._tasks = self._trim_tasks(self._tasks)
        if self._stopped:
            return
        if self._had_parent_dir and not self._persist_path.parent.exists():
            # 旧数据目录已被用户删除，避免重建空目录
            return
        tmp_path = self._persist_path.with_name(f"{self._persist_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            self._persist_path.parent.mkdir(parents=True, exist_ok=True)
            self._had_parent_dir = True
            data = {
                "version": 1,
                "paused": self._paused,
                "tasks": [t.to_dict() for t in self._tasks],
            }
            tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp_path, self._persist_path)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    # ── 监听订阅 ──────────────────────────────────────────────────

    def add_listener(self, cb: Callable[[list[GenQueueTask]], None]) -> None:
        with self._lock:
            if cb not in self._listeners:
                self._listeners.append(cb)

    def remove_listener(self, cb: Callable[[list[GenQueueTask]], None]) -> None:
        with self._lock:
            if cb in self._listeners:
                self._listeners.remove(cb)

    def add_complete_listener(self, cb: Callable[[GenQueueTask], None]) -> None:
        with self._lock:
            if cb not in self._complete_listeners:
                self._complete_listeners.append(cb)

    def remove_complete_listener(self, cb: Callable[[GenQueueTask], None]) -> None:
        with self._lock:
            if cb in self._complete_listeners:
                self._complete_listeners.remove(cb)

    def _emit_snapshot(self) -> None:
        with self._lock:
            snap = [t.copy() for t in self._tasks]
            cbs = list(self._listeners)
        for cb in cbs:
            try:
                cb(snap)
            except Exception:
                pass

    def _emit_complete(self, task_copy: GenQueueTask) -> None:
        with self._lock:
            cbs = list(self._complete_listeners)
        for cb in cbs:
            try:
                cb(task_copy)
            except Exception:
                pass

    # ── 查询接口 ──────────────────────────────────────────────────

    def list_tasks(self) -> list[GenQueueTask]:
        with self._lock:
            return [t.copy() for t in self._tasks]

    def get_task(self, task_id: str) -> Optional[GenQueueTask]:
        with self._lock:
            for t in self._tasks:
                if t.id == task_id:
                    return t.copy()
        return None

    def get_queue_position(self, task_id: str) -> int:
        """返回排队序号（从 1 开始）；不在排队状态时返回 0。"""
        with self._lock:
            pos = 0
            for t in self._tasks:
                if t.state == "queued":
                    pos += 1
                    if t.id == task_id:
                        return pos
        return 0

    def is_paused(self) -> bool:
        with self._lock:
            return self._paused

    def has_running_task(self) -> bool:
        with self._lock:
            return any(t.state == "running" for t in self._tasks)

    def has_active_tasks(self) -> bool:
        with self._lock:
            return any(t.state in QUEUE_ACTIVE_STATES for t in self._tasks)

    def summary(self) -> dict[str, Any]:
        with self._lock:
            counts = {"queued": 0, "running": 0, "done": 0, "failed": 0, "canceled": 0}
            for t in self._tasks:
                if t.state in counts:
                    counts[t.state] += 1
            return {
                **counts,
                "total": len(self._tasks),
                "paused": self._paused,
                "active_task_id": self._active_task_id,
            }

    # ── 入队与管理操作 ────────────────────────────────────────────

    def enqueue(
        self,
        *,
        kind: str,
        session_id: str,
        model_id: str,
        model_title: str,
        prompt: str,
        params: dict[str, Any],
        task_id: str = "",
    ) -> GenQueueTask:
        now = time.time()
        safe_params = copy.deepcopy(params) if isinstance(params, dict) else {}
        with self._cond:
            task = GenQueueTask(
                id=task_id or uuid.uuid4().hex[:12],
                kind=kind,
                session_id=session_id,
                model_id=model_id,
                model_title=model_title,
                prompt=prompt,
                params=safe_params,
                state="queued",
                progress=0.0,
                status_text="等待排队执行…" if not self._paused else "已加入队列（当前已暂停）",
                created_at=now,
            )
            self._tasks.append(task)
            self._save_locked()
            self._ensure_worker_locked()
            self._cond.notify_all()
            snap_copy = task.copy()
        self._emit_snapshot()
        return snap_copy

    def set_paused(self, paused: bool) -> None:
        with self._cond:
            self._paused = bool(paused)
            if not self._paused:
                for t in self._tasks:
                    if t.state == "queued" and ("暂停" in t.status_text or "恢复" in t.status_text):
                        t.status_text = "等待排队执行…"
                self._ensure_worker_locked()
                self._cond.notify_all()
            self._save_locked()
        self._emit_snapshot()

    def move_task(self, task_id: str, delta: int) -> bool:
        """在排队任务之间上移 (delta=-1) 或下移 (delta=+1)。"""
        if delta == 0:
            return False
        changed = False
        with self._cond:
            queued_indices = [i for i, t in enumerate(self._tasks) if t.state == "queued"]
            target_idx = next((i for i in queued_indices if self._tasks[i].id == task_id), None)
            if target_idx is None:
                return False
            q_pos = queued_indices.index(target_idx)
            new_q_pos = max(0, min(len(queued_indices) - 1, q_pos + (1 if delta > 0 else -1)))
            if new_q_pos != q_pos:
                swap_idx = queued_indices[new_q_pos]
                self._tasks[target_idx], self._tasks[swap_idx] = self._tasks[swap_idx], self._tasks[target_idx]
                self._save_locked()
                changed = True
        if changed:
            self._emit_snapshot()
        return changed

    def move_to_front(self, task_id: str) -> bool:
        """将排队任务置顶为下一个执行。"""
        changed = False
        with self._cond:
            queued_indices = [i for i, t in enumerate(self._tasks) if t.state == "queued"]
            target_idx = next((i for i in queued_indices if self._tasks[i].id == task_id), None)
            if target_idx is None or not queued_indices:
                return False
            first_q_idx = queued_indices[0]
            if target_idx != first_q_idx:
                item = self._tasks.pop(target_idx)
                self._tasks.insert(first_q_idx, item)
                self._save_locked()
                changed = True
        if changed:
            self._emit_snapshot()
        return changed

    def cancel_task(self, task_id: str) -> bool:
        """取消排队任务，或向当前运行中的任务发送中止信号。"""
        completed_copy: Optional[GenQueueTask] = None
        changed = False
        with self._cond:
            for t in self._tasks:
                if t.id != task_id:
                    continue
                if t.state == "queued":
                    t.state = "canceled"
                    t.status_text = "已取消"
                    t.finished_at = time.time()
                    completed_copy = t.copy()
                    changed = True
                elif t.state == "running":
                    t.status_text = "正在中止…"
                    if self._active_task_id == task_id and self._active_cancel_event is not None:
                        self._active_cancel_event.set()
                    changed = True
                break
            if changed:
                self._save_locked()
        if changed:
            self._emit_snapshot()
        if completed_copy is not None:
            self._emit_complete(completed_copy)
        return changed

    def cancel_session_tasks(self, session_id: str) -> int:
        """取消指定会话下的全部排队中或运行中任务。"""
        if not session_id:
            return 0
        with self._lock:
            tids = [t.id for t in self._tasks if t.session_id == session_id and t.state in QUEUE_ACTIVE_STATES]
        canceled = 0
        for tid in tids:
            if self.cancel_task(tid):
                canceled += 1
        return canceled

    def retry_task(self, task_id: str, *, new_task_id: str = "") -> Optional[GenQueueTask]:
        """将失败或已取消的任务重新入队（或原地重置为 queued）。"""
        created: Optional[GenQueueTask] = None
        with self._cond:
            for t in self._tasks:
                if t.id == task_id and t.state in ("failed", "canceled"):
                    if new_task_id:
                        clone = GenQueueTask(
                            id=new_task_id,
                            kind=t.kind,
                            session_id=t.session_id,
                            model_id=t.model_id,
                            model_title=t.model_title,
                            prompt=t.prompt,
                            params=copy.deepcopy(t.params),
                            state="queued",
                            progress=0.0,
                            status_text="等待排队执行…" if not self._paused else "已加入队列（当前已暂停）",
                            created_at=time.time(),
                        )
                        self._tasks.append(clone)
                        created = clone.copy()
                    else:
                        t.state = "queued"
                        t.progress = 0.0
                        t.error = ""
                        t.output_path = ""
                        t.metrics = ""
                        t.started_at = 0.0
                        t.finished_at = 0.0
                        t.status_text = "等待排队执行…" if not self._paused else "已加入队列（当前已暂停）"
                        created = t.copy()
                    self._save_locked()
                    self._ensure_worker_locked()
                    self._cond.notify_all()
                    break
        if created is not None:
            self._emit_snapshot()
        return created

    def duplicate_task_params(self, task_id: str) -> Optional[dict[str, Any]]:
        """导出任务参数快照供工作台一键回填微调。"""
        with self._lock:
            for t in self._tasks:
                if t.id == task_id:
                    return {
                        "kind": t.kind,
                        "model_id": t.model_id,
                        "prompt": t.prompt,
                        "params": copy.deepcopy(t.params),
                    }
        return None

    def remove_task(self, task_id: str) -> bool:
        """移除非运行中的任务记录。"""
        removed = False
        with self._cond:
            for i, t in enumerate(self._tasks):
                if t.id == task_id and t.state != "running":
                    self._tasks.pop(i)
                    self._save_locked()
                    removed = True
                    break
        if removed:
            self._emit_snapshot()
        return removed

    def clear_finished(self) -> int:
        with self._cond:
            before = len(self._tasks)
            self._tasks = [t for t in self._tasks if t.state in QUEUE_ACTIVE_STATES]
            removed = before - len(self._tasks)
            if removed > 0:
                self._save_locked()
        if removed > 0:
            self._emit_snapshot()
        return removed

    # ── 后台串行调度 ──────────────────────────────────────────────

    def _ensure_worker_locked(self) -> None:
        if self._worker_thread is not None and self._worker_thread.is_alive():
            return
        self._worker_thread = threading.Thread(
            target=self._worker_loop,
            daemon=True,
            name="local-ai-gen-queue",
        )
        self._worker_thread.start()

    def _next_runnable_locked(self) -> Optional[GenQueueTask]:
        if self._paused:
            return None
        for t in self._tasks:
            if t.state == "queued":
                return t
        return None

    def _worker_loop(self) -> None:
        while True:
            with self._cond:
                if self._stopped or self._paused or not any(t.state == "queued" for t in self._tasks):
                    self._active_task_id = ""
                    self._active_cancel_event = None
                    self._worker_thread = None
                    return

            # 进程级全局执行锁：避免切换 data_dir 时双队列 worker 并发抢占同一引擎单例
            if not _GLOBAL_EXEC_LOCK.acquire(blocking=True, timeout=0.25):
                continue
            lock_held = True

            try:
                # 若同一引擎正在执行对话或语音合成，暂缓抢占 GPU，避免误杀活跃会话
                eng = self.engine_service
                if self._runner_fn is None and eng is not None:
                    active_gen = int(getattr(eng, "_active_generations", 0) or 0)
                    tts_proc = getattr(eng, "_tts_proc", None)
                    tts_busy = tts_proc is not None and tts_proc.poll() is None
                    if active_gen > 0 or tts_busy:
                        _GLOBAL_EXEC_LOCK.release()
                        lock_held = False
                        time.sleep(0.25)
                        continue

                with self._cond:
                    task = None if self._stopped else self._next_runnable_locked()
                    if task is None:
                        self._active_task_id = ""
                        self._active_cancel_event = None
                        if self._stopped or self._paused or not any(t.state == "queued" for t in self._tasks):
                            self._worker_thread = None
                            return
                        self._cond.wait(timeout=0.3)
                        continue

                    cancel_ev = threading.Event()
                    task.state = "running"
                    task.progress = 0.02
                    task.status_text = "正在准备生成环境…"
                    task.started_at = time.time()
                    task.error = ""
                    self._active_task_id = task.id
                    self._active_cancel_event = cancel_ev
                    self._last_progress_emit_ts = 0.0
                    self._save_locked()
                    task_snapshot = task.copy()

                self._emit_snapshot()

                def _on_progress(ratio: float, msg: str, tid: str = task_snapshot.id) -> None:
                    if cancel_ev.is_set():
                        return
                    now = time.monotonic()
                    clamped = max(0.0, min(0.99, _safe_float(ratio, 0.0)))
                    should_emit = False
                    with self._lock:
                        if cancel_ev.is_set():
                            return
                        cur = next((x for x in self._tasks if x.id == tid), None)
                        if cur is not None and cur.state == "running" and not cancel_ev.is_set():
                            cur.progress = clamped
                            if msg:
                                cur.status_text = str(msg).strip()
                            if (now - self._last_progress_emit_ts) >= 0.15 or clamped >= 0.96:
                                self._last_progress_emit_ts = now
                                should_emit = True
                    if should_emit:
                        self._emit_snapshot()

                final_state = "done"
                output_path = ""
                metrics = ""
                error_msg = ""
                try:
                    if self._runner_fn is not None:
                        result = self._runner_fn(task_snapshot, cancel_ev, _on_progress)
                    else:
                        result = self._default_run_task(task_snapshot, cancel_ev, _on_progress)
                    if cancel_ev.is_set():
                        final_state = "canceled"
                    else:
                        output_path = str((result or {}).get("output_path") or "")
                        metrics = str((result or {}).get("metrics") or "")
                except InterruptedError:
                    final_state = "canceled"
                except Exception as exc:
                    if cancel_ev.is_set():
                        final_state = "canceled"
                    else:
                        final_state = "failed"
                        error_msg = str(exc)

                done_copy: Optional[GenQueueTask] = None
                with self._cond:
                    if cancel_ev.is_set():
                        final_state = "canceled"
                    cur = next((x for x in self._tasks if x.id == task_snapshot.id), None)
                    if cur is not None:
                        cur.state = final_state
                        cur.finished_at = time.time()
                        if final_state == "done":
                            cur.progress = 1.0
                            cur.status_text = "已完成"
                            cur.output_path = output_path
                            cur.metrics = metrics
                            cur.error = ""
                        elif final_state == "canceled":
                            cur.status_text = "已取消"
                            cur.error = ""
                        else:
                            cur.status_text = "生成失败"
                            cur.error = error_msg
                        done_copy = cur.copy()
                    self._active_task_id = ""
                    self._active_cancel_event = None
                    self._save_locked()

                self._emit_snapshot()
                if done_copy is not None:
                    self._emit_complete(done_copy)
            finally:
                if lock_held:
                    lock_held = False
                    try:
                        _GLOBAL_EXEC_LOCK.release()
                    except RuntimeError:
                        pass

    def _default_run_task(
        self,
        task: GenQueueTask,
        cancel_ev: threading.Event,
        on_progress: Callable[[float, str], None],
    ) -> dict[str, Any]:
        from services.gguf_model_service import GgufModelService

        gguf = GgufModelService.instance(self.config_service)
        rec = gguf.get_installed_model(task.model_id)
        if rec is None:
            raise FileNotFoundError(f"模型「{task.model_title or task.model_id}」已不存在或被移除，请重新选择模型后再试")

        on_progress(0.05, "正在检查推理引擎（sd_cpp）…")
        if not self.engine_service.is_engine_installed("sd_cpp"):
            on_progress(0.06, "正在自动安装 stable-diffusion.cpp 引擎…")
            self.engine_service.ensure_engine_installed(
                "sd_cpp",
                on_progress=lambda r, m: on_progress(0.04 + 0.08 * float(r or 0.0), m),
                cancel_event=cancel_ev,
            )

        p = task.params or {}

        def _validate_ref_paths(raw_items: Any, label: str, *, allow_dir: bool = False) -> list[Path]:
            out: list[Path] = []
            for x in (raw_items or []):
                s = str(x or "").strip()
                if not s:
                    continue
                rp = Path(s)
                if not (rp.is_file() or (allow_dir and rp.is_dir())):
                    raise FileNotFoundError(f"{label}不存在或已被删除：{rp.name}")
                out.append(rp)
            return out

        if task.kind == "image_gen":
            ref_imgs = _validate_ref_paths(p.get("ref_images"), "参考图片")
            on_progress(0.10, "正在规整参考素材并绘制画面…" if ref_imgs else "正在绘制画面…")
            raw_s = p.get("strength")
            strength = float(0.72 if raw_s in (None, "") else raw_s)
            res = self.engine_service.generate_image(
                rec,
                task.prompt,
                width=int(p.get("width") or 0),
                height=int(p.get("height") or 0),
                steps=int(p.get("steps") or 8),
                seed=-1,
                init_image=ref_imgs[0] if len(ref_imgs) == 1 else None,
                ref_images=ref_imgs if ref_imgs else None,
                strength=strength,
                output_format=str(p.get("output_format") or "png"),
                cancel_event=cancel_ev,
                on_progress=lambda r, m: on_progress(max(0.10, float(r or 0.0)), m),
            )
            out_fmt = str(res.get("format") or Path(res["image_path"]).suffix.lstrip(".") or "png").upper()
            return {
                "output_path": str(res["image_path"]),
                "metrics": f"用时 {res['elapsed_s']} 秒 · {res['width']}×{res['height']} · {res['steps']}步 · {out_fmt}",
            }

        ref_imgs = _validate_ref_paths(p.get("ref_images"), "参考图片")
        end_img = str(p.get("end_image") or "").strip()
        end_img_path: Optional[Path] = None
        if end_img:
            ep = Path(end_img)
            if not ep.is_file():
                raise FileNotFoundError(f"尾帧图片不存在或已被删除：{ep.name}")
            end_img_path = ep
        ref_vids = _validate_ref_paths(p.get("ref_videos"), "参考视频", allow_dir=True)
        ref_auds = _validate_ref_paths(p.get("ref_audios"), "参考音频")
        on_progress(0.10, "正在规整参考素材并合成动态视频画面…")
        v_mode = str(p.get("v_mode") or "").strip()
        if not v_mode:
            try:
                from services.gguf_model_service import resolve_model_reference_policy

                v_mode = str((resolve_model_reference_policy(rec) or {}).get("mode") or "")
            except Exception:
                v_mode = ""
        if v_mode != "ref2va":
            if len(ref_imgs) > 1:
                raise ValueError(f"当前视频模式（{v_mode or 'single'}）不支持传入多张参考图片（当前 {len(ref_imgs)} 张）。")
            if v_mode == "control_video" and len(ref_vids) > 1:
                raise ValueError(f"动作控制视频模式最多支持 1 段控制视频（当前 {len(ref_vids)} 段）。")
            if v_mode != "control_video" and ref_vids:
                raise ValueError(f"当前视频模式（{v_mode or 'single'}）不支持传入参考视频。")
            if v_mode == "speech_to_video" and len(ref_auds) > 1:
                raise ValueError(f"音频驱动视频模式最多支持 1 段驱动音频（当前 {len(ref_auds)} 段）。")
            if v_mode != "speech_to_video" and ref_auds:
                raise ValueError(f"当前视频模式（{v_mode or 'single'}）不支持传入参考音频。")
        res = self.engine_service.generate_video(
            rec,
            task.prompt,
            width=int(p.get("width") or 0),
            height=int(p.get("height") or 0),
            duration_seconds=float(p.get("duration_seconds") or 0.0),
            video_frames=int(p.get("video_frames") or 0),
            steps=int(p.get("steps") or 15),
            init_image=(ref_imgs[0] if (ref_imgs and v_mode != "ref2va") else None),
            end_image=end_img_path,
            ref_images=(ref_imgs if (ref_imgs and v_mode == "ref2va") else None),
            ref_videos=(ref_vids if (ref_vids and v_mode == "ref2va") else None),
            ref_audios=(ref_auds if (ref_auds and v_mode == "ref2va") else None),
            driving_audio=(ref_auds[0] if (ref_auds and v_mode == "speech_to_video") else None),
            control_video=(ref_vids[0] if (ref_vids and v_mode == "control_video") else None),
            strict_source_size=bool(p.get("strict_source_size", False)),
            output_format=str(p.get("output_format") or "mp4"),
            cancel_event=cancel_ev,
            on_progress=lambda r, m: on_progress(max(0.10, float(r or 0.0)), m),
        )
        out_frames = res.get("frames", int(p.get("video_frames") or 17))
        out_fps = res.get("fps", 16)
        out_dur = res.get("duration_s") or round(int(out_frames) / float(out_fps or 16), 1)
        out_w = res.get("width", int(p.get("width") or 0))
        out_h = res.get("height", int(p.get("height") or 0))
        out_fmt = str(res.get("format") or Path(res["video_path"]).suffix.lstrip(".") or "mp4").upper()
        return {
            "output_path": str(res["video_path"]),
            "metrics": f"用时 {res['elapsed_s']} 秒 · {out_w}×{out_h} · {out_dur}秒 ({out_frames}帧·{out_fps}fps) · {out_fmt}",
        }
