# -*- coding: utf-8 -*-
"""Git 工作台服务模块。

基于本机 `git` CLI 的安全子进程封装（无 shell=True、UTF-8 errors="replace"、
超时保护与清晰错误提示），提供仓库探测、状态/分支/暂存/提交/Stash/历史、
Commit Message 智能生成以及 Diff 风险体检摘要。
"""

from __future__ import annotations

import difflib
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

_FIELD_SEP = "\x1f"
_DEFAULT_TIMEOUT = 20
_MAX_UNTRACKED_PREVIEW_BYTES = 200 * 1024
_STASH_REF_RE = re.compile(r"^stash@\{\d+\}$")

_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("AWS Access Key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GitHub Token", re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b")),
    ("私钥块", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |)?PRIVATE KEY-----")),
    (
        "疑似硬编码凭证",
        re.compile(
            r"""(?i)\b(?:api[_-]?key|secret[_-]?key|client[_-]?secret|access[_-]?token|auth[_-]?token|password|passwd)\b\s*[:=]\s*["']([^"'\s]{8,})["']"""
        ),
    ),
]
_PLACEHOLDER_WORDS = (
    "example",
    "changeme",
    "your_",
    "your-",
    "placeholder",
    "dummy",
    "test_",
    "xxxx",
    "****",
    "<",
    "${",
    "{{",
)


class GitWorkbenchError(RuntimeError):
    """Git 工作台业务异常。"""


@dataclass
class GitReviewWarning:
    """Diff 体检单条风险提示。"""

    severity: str  # "error" | "warn" | "info"
    kind: str
    file: str
    line: int
    message: str


@dataclass
class GitStatusSnapshot:
    """仓库状态结构化快照（兼容转 dict）。"""

    branch: str = ""
    head_short: str = ""
    ahead: int = 0
    behind: int = 0
    staged: list[dict[str, Any]] = field(default_factory=list)
    unstaged: list[dict[str, Any]] = field(default_factory=list)
    untracked: list[dict[str, Any]] = field(default_factory=list)
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    is_dirty: bool = False
    remotes: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "branch": self.branch,
            "head_short": self.head_short,
            "ahead": self.ahead,
            "behind": self.behind,
            "staged": self.staged,
            "unstaged": self.unstaged,
            "untracked": self.untracked,
            "conflicts": self.conflicts,
            "is_dirty": self.is_dirty,
            "remotes": self.remotes,
        }


class GitWorkbenchService:
    """面向桌面端工作台的 Git CLI 封装服务。"""

    def __init__(self, timeout: int = _DEFAULT_TIMEOUT) -> None:
        self._timeout = max(5, int(timeout))

    # ------------------------------------------------------------------
    # 基础检测与安全执行
    # ------------------------------------------------------------------

    def is_git_available(self) -> bool:
        """检测系统 PATH 中是否可用 git 命令。"""
        return shutil.which("git") is not None

    def _git_bin(self) -> str:
        git_bin = shutil.which("git")
        if not git_bin:
            raise GitWorkbenchError("未检测到 git 命令，请先安装 Git 并确保已加入系统 PATH。")
        return git_bin

    def _creation_flags(self) -> int:
        if sys.platform == "win32":
            return getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return 0

    def _normalize_repo(self, repo: str | Path) -> Path:
        p = Path(repo).expanduser()
        if not p.exists():
            raise GitWorkbenchError(f"仓库路径不存在：{p}")
        return p.parent if p.is_file() else p

    def _run(
        self,
        repo: str | Path,
        args: list[str],
        *,
        timeout: Optional[int] = None,
        allow_fail: bool = False,
        stdin_text: Optional[str] = None,
        quotepath_false: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        git_bin = self._git_bin()
        cwd = self._normalize_repo(repo)
        cmd: list[str] = [git_bin]
        if quotepath_false:
            cmd.extend(["-c", "core.quotepath=false"])
        cmd.extend(args)

        env = os.environ.copy()
        env["GIT_TERMINAL_PROMPT"] = "0"

        try:
            proc = subprocess.run(
                cmd,
                cwd=str(cwd),
                input=stdin_text,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=False,
                timeout=timeout or self._timeout,
                env=env,
                creationflags=self._creation_flags(),
            )
        except FileNotFoundError as ex:
            raise GitWorkbenchError("未检测到 git 可执行文件，请检查 Git 安装。") from ex
        except subprocess.TimeoutExpired as ex:
            raise GitWorkbenchError(f"Git 命令执行超时（>{timeout or self._timeout}s）：{' '.join(args[:3])}") from ex
        except OSError as ex:
            raise GitWorkbenchError(f"启动 Git 命令失败：{ex}") from ex

        if proc.returncode != 0 and not allow_fail:
            err = (proc.stderr or proc.stdout or "").strip()
            if "not a git repository" in err.lower():
                raise GitWorkbenchError(f"当前目录不是 Git 仓库：{cwd}")
            raise GitWorkbenchError(err or f"Git 命令执行失败（退出码 {proc.returncode}）")
        return proc

    def _validate_rel_path(self, repo: Path, rel_path: str) -> str:
        clean = (rel_path or "").strip()
        if not clean:
            raise GitWorkbenchError("文件路径不能为空。")
        repo_root = repo.resolve()
        candidate = (repo_root / clean).resolve()
        try:
            candidate.relative_to(repo_root)
        except ValueError as ex:
            raise GitWorkbenchError(f"拒绝访问仓库目录外的路径：{clean}") from ex
        return clean

    def _has_head(self, repo: Path) -> bool:
        proc = self._run(repo, ["rev-parse", "--verify", "HEAD"], allow_fail=True)
        return proc.returncode == 0

    def discover_repo(self, path: str | Path) -> Optional[Path]:
        """从给定目录或文件路径向上探测所属 Git 仓库根目录。"""
        if not self.is_git_available():
            return None
        try:
            p = Path(path).expanduser()
        except Exception:
            return None
        start = p if p.is_dir() else p.parent
        while not start.exists():
            if start.parent == start:
                return None
            start = start.parent
        try:
            proc = self._run(
                start,
                ["rev-parse", "--show-toplevel"],
                timeout=8,
                allow_fail=True,
            )
        except GitWorkbenchError:
            return None
        if proc.returncode != 0:
            return None
        root = proc.stdout.strip()
        return Path(root) if root else None

    # ------------------------------------------------------------------
    # 状态与分支
    # ------------------------------------------------------------------

    def get_status(self, repo: Path) -> dict[str, Any]:
        """读取仓库状态（分支、Ahead/Behind、暂存/未暂存/未跟踪/冲突、远端）。"""
        repo_path = self._normalize_repo(repo)
        proc = self._run(repo_path, ["status", "--porcelain=v2", "--branch", "-z"])
        tokens = proc.stdout.split("\0")

        snap = GitStatusSnapshot()
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            i += 1
            if not tok:
                continue
            if tok.startswith("# "):
                if tok.startswith("# branch.oid "):
                    oid = tok[len("# branch.oid "):].strip()
                    snap.head_short = "" if oid == "(initial)" else oid[:7]
                elif tok.startswith("# branch.head "):
                    head = tok[len("# branch.head "):].strip()
                    snap.branch = "DETACHED" if head == "(detached)" else head
                elif tok.startswith("# branch.ab "):
                    parts = tok[len("# branch.ab "):].split()
                    for part in parts:
                        if part.startswith("+"):
                            snap.ahead = int(part[1:] or 0)
                        elif part.startswith("-"):
                            snap.behind = int(part[1:] or 0)
                continue

            kind = tok[0]
            if kind == "?":
                snap.untracked.append({"path": tok[2:], "code": "?"})
            elif kind == "!":
                continue
            elif kind == "1":
                parts = tok.split(" ", 8)
                if len(parts) < 9:
                    continue
                xy = parts[1]
                fpath = parts[8]
                if xy[0] != ".":
                    snap.staged.append({"path": fpath, "code": xy[0]})
                if xy[1] != ".":
                    snap.unstaged.append({"path": fpath, "code": xy[1]})
            elif kind == "2":
                parts = tok.split(" ", 9)
                if len(parts) < 10:
                    continue
                xy = parts[1]
                fpath = parts[9]
                orig_path = tokens[i] if i < len(tokens) else ""
                if i < len(tokens):
                    i += 1
                if xy[0] != ".":
                    snap.staged.append({"path": fpath, "code": xy[0], "orig_path": orig_path})
                if xy[1] != ".":
                    snap.unstaged.append({"path": fpath, "code": xy[1], "orig_path": orig_path})
            elif kind == "u":
                parts = tok.split(" ", 10)
                if len(parts) < 11:
                    continue
                snap.conflicts.append({"path": parts[10], "code": parts[1]})

        if snap.branch == "DETACHED" and snap.head_short:
            snap.branch = f"HEAD ({snap.head_short})"
        snap.is_dirty = bool(snap.staged or snap.unstaged or snap.untracked or snap.conflicts)
        snap.remotes = self._list_remotes(repo_path)
        return snap.to_dict()

    def _list_remotes(self, repo: Path) -> list[dict[str, str]]:
        proc = self._run(repo, ["remote", "-v"], allow_fail=True)
        if proc.returncode != 0:
            return []
        remotes: dict[str, dict[str, str]] = {}
        for line in proc.stdout.splitlines():
            parts = line.split()
            if len(parts) < 3:
                continue
            name, url, rtype = parts[0], parts[1], parts[2].strip("()")
            item = remotes.setdefault(name, {"name": name, "fetch": "", "push": ""})
            if rtype in ("fetch", "push"):
                item[rtype] = url
        return [remotes[k] for k in sorted(remotes)]

    def list_branches(self, repo: Path) -> dict[str, Any]:
        """列出当前分支、本地分支与远程分支。"""
        repo_path = self._normalize_repo(repo)
        local_proc = self._run(
            repo_path,
            ["branch", f"--format=%(HEAD){_FIELD_SEP}%(refname:short)"],
            allow_fail=True,
        )
        current = ""
        local: list[str] = []
        if local_proc.returncode == 0:
            for line in local_proc.stdout.splitlines():
                if not line.strip():
                    continue
                parts = line.split(_FIELD_SEP, 1)
                if len(parts) != 2:
                    continue
                head_flag, name = parts[0].strip(), parts[1].strip()
                if not name:
                    continue
                local.append(name)
                if head_flag == "*":
                    current = name

        remote_proc = self._run(
            repo_path,
            ["branch", "-r", "--format=%(refname:short)"],
            allow_fail=True,
        )
        remote: list[str] = []
        if remote_proc.returncode == 0:
            for line in remote_proc.stdout.splitlines():
                name = line.strip()
                if not name or "->" in name or name.endswith("/HEAD"):
                    continue
                remote.append(name)

        return {"current": current, "local": local, "remote": remote}

    def checkout_branch(self, repo: Path, name: str, *, create: bool = False) -> None:
        """切换分支或基于当前 HEAD 新建并切换到指定分支。"""
        repo_path = self._normalize_repo(repo)
        branch = (name or "").strip()
        if not branch:
            raise GitWorkbenchError("分支名称不能为空。")
        if branch.startswith("-"):
            raise GitWorkbenchError("分支名称不能以 '-' 开头。")
        if create:
            chk = self._run(repo_path, ["check-ref-format", "--branch", branch], allow_fail=True)
            if chk.returncode != 0:
                raise GitWorkbenchError(f"分支名称不合法：{branch}")
            self._run(repo_path, ["checkout", "-b", branch])
        else:
            self._run(repo_path, ["checkout", branch])

    # ------------------------------------------------------------------
    # Diff、暂存、丢弃与提交
    # ------------------------------------------------------------------

    def _preview_untracked_diff(self, repo: Path, rel_path: str) -> str:
        target = repo / rel_path
        if not target.exists() or target.is_dir():
            return f"# 未跟踪目录或路径：{rel_path}\n"
        try:
            with target.open("rb") as f:
                raw = f.read(_MAX_UNTRACKED_PREVIEW_BYTES + 1)
            total_size = target.stat().st_size
        except OSError as ex:
            return f"# 无法读取文件：{rel_path} ({ex})\n"
        if b"\x00" in raw[:4096]:
            return f"diff --git a/{rel_path} b/{rel_path}\nnew file mode 100644\nBinary file {rel_path} ({total_size} bytes)\n"
        truncated = len(raw) > _MAX_UNTRACKED_PREVIEW_BYTES
        text = raw[:_MAX_UNTRACKED_PREVIEW_BYTES].decode("utf-8", errors="replace")
        lines = text.splitlines(keepends=True)
        diff_lines = list(
            difflib.unified_diff(
                [],
                lines,
                fromfile="/dev/null",
                tofile=f"b/{rel_path}",
            )
        )
        header = f"diff --git a/{rel_path} b/{rel_path}\nnew file mode 100644\n"
        body = "".join(diff_lines)
        if truncated:
            body += f"\n# ... 文件超过 {_MAX_UNTRACKED_PREVIEW_BYTES // 1024} KB，仅预览前段\n"
        return header + body

    def get_diff(
        self,
        repo: Path,
        *,
        file_path: Optional[str] = None,
        staged: bool = False,
        commit: Optional[str] = None,
    ) -> str:
        """获取工作区、暂存区、单文件（含未跟踪预览）或指定提交的 unified diff。"""
        repo_path = self._normalize_repo(repo)
        rel = self._validate_rel_path(repo_path, file_path) if file_path else None

        if commit:
            rev = commit.strip()
            if not rev or rev.startswith("-"):
                raise GitWorkbenchError(f"无效的提交引用：{commit}")
            args = ["show", "--stat", "--patch", "--format=medium", rev]
            if rel:
                args.extend(["--", rel])
            return self._run(repo_path, args).stdout

        if staged:
            args = ["diff", "--cached"]
            if rel:
                args.extend(["--", rel])
            return self._run(repo_path, args).stdout

        args = ["diff"]
        if rel:
            args.extend(["--", rel])
        out = self._run(repo_path, args).stdout
        if not out and rel:
            untracked_chk = self._run(
                repo_path,
                ["ls-files", "--others", "--exclude-standard", "--", rel],
                allow_fail=True,
            )
            if untracked_chk.returncode == 0 and untracked_chk.stdout.strip():
                return self._preview_untracked_diff(repo_path, rel)
        return out

    def stage_files(self, repo: Path, paths: list[str] | None = None) -> None:
        """暂存指定文件列表；paths=None 时暂存全部变更。"""
        repo_path = self._normalize_repo(repo)
        if paths is None:
            self._run(repo_path, ["add", "-A"])
            return
        cleaned = [self._validate_rel_path(repo_path, p) for p in paths if p and p.strip()]
        if not cleaned:
            return
        self._run(repo_path, ["add", "-A", "--", *cleaned])

    def unstage_files(self, repo: Path, paths: list[str] | None = None) -> None:
        """取消暂存指定文件列表；paths=None 时取消全部暂存。"""
        repo_path = self._normalize_repo(repo)
        has_head = self._has_head(repo_path)
        if paths is None:
            if has_head:
                self._run(repo_path, ["reset", "-q", "HEAD"])
            else:
                self._run(repo_path, ["rm", "--cached", "-r", "-q", "--", "."], allow_fail=True)
            return
        cleaned = [self._validate_rel_path(repo_path, p) for p in paths if p and p.strip()]
        if not cleaned:
            return
        if has_head:
            self._run(repo_path, ["reset", "-q", "HEAD", "--", *cleaned])
        else:
            self._run(repo_path, ["rm", "--cached", "-r", "-q", "--", *cleaned])

    def discard_file(self, repo: Path, path: str, *, untracked: bool = False) -> None:
        """丢弃单个工作区文件的修改或删除未跟踪文件。"""
        repo_path = self._normalize_repo(repo)
        rel = self._validate_rel_path(repo_path, path)
        if untracked:
            self._run(repo_path, ["clean", "-fd", "--", rel])
        else:
            self._run(repo_path, ["checkout", "--", rel])

    def commit(self, repo: Path, message: str, *, amend: bool = False) -> str:
        """提交暂存区变更；支持 amend。"""
        repo_path = self._normalize_repo(repo)
        msg = (message or "").strip()
        if not msg and not amend:
            raise GitWorkbenchError("提交信息不能为空。")
        args = ["commit"]
        stdin_text: Optional[str] = None
        if amend:
            args.append("--amend")
            if msg:
                args.extend(["-F", "-"])
                stdin_text = msg + "\n"
            else:
                args.append("--no-edit")
        else:
            args.extend(["-F", "-"])
            stdin_text = msg + "\n"
        proc = self._run(repo_path, args, stdin_text=stdin_text)
        return (proc.stdout or proc.stderr or "提交完成").strip()

    # ------------------------------------------------------------------
    # Stash 与提交历史
    # ------------------------------------------------------------------

    def list_stashes(self, repo: Path) -> list[dict[str, str]]:
        """列出当前仓库全部 stash。"""
        repo_path = self._normalize_repo(repo)
        fmt = f"%gd{_FIELD_SEP}%H{_FIELD_SEP}%cr{_FIELD_SEP}%s"
        proc = self._run(repo_path, ["stash", "list", f"--format={fmt}"], allow_fail=True)
        if proc.returncode != 0:
            return []
        items: list[dict[str, str]] = []
        for line in proc.stdout.splitlines():
            parts = line.split(_FIELD_SEP, 3)
            if len(parts) < 4:
                continue
            items.append(
                {
                    "ref": parts[0].strip(),
                    "hash": parts[1].strip(),
                    "date": parts[2].strip(),
                    "message": parts[3].strip(),
                }
            )
        return items

    def stash_push(self, repo: Path, message: str = "") -> str:
        """将当前工作区变更（含未跟踪文件）压入 stash。"""
        repo_path = self._normalize_repo(repo)
        args = ["stash", "push", "-u"]
        msg = (message or "").strip()
        if msg:
            args.extend(["-m", msg])
        proc = self._run(repo_path, args)
        return (proc.stdout or proc.stderr or "已暂存到 Stash").strip()

    def stash_pop(self, repo: Path, ref: str = "stash@{0}") -> str:
        """弹出指定 stash 引用并应用回工作区。"""
        repo_path = self._normalize_repo(repo)
        target = (ref or "stash@{0}").strip()
        if not _STASH_REF_RE.match(target):
            raise GitWorkbenchError(f"无效的 stash 引用：{target}")
        proc = self._run(repo_path, ["stash", "pop", target])
        return (proc.stdout or proc.stderr or f"已弹出 {target}").strip()

    def get_log(self, repo: Path, limit: int = 40) -> list[dict[str, str]]:
        """读取提交历史列表；空仓库时返回空列表。"""
        repo_path = self._normalize_repo(repo)
        n = max(1, min(500, int(limit)))
        fmt = f"%H{_FIELD_SEP}%h{_FIELD_SEP}%an{_FIELD_SEP}%ad{_FIELD_SEP}%s{_FIELD_SEP}%D"
        proc = self._run(
            repo_path,
            ["log", f"-n{n}", "--date=short", f"--format={fmt}"],
            allow_fail=True,
        )
        if proc.returncode != 0:
            err = (proc.stderr or "").lower()
            if "does not have any commits yet" in err or "bad revision" in err or not self._has_head(repo_path):
                return []
            raise GitWorkbenchError((proc.stderr or "读取提交历史失败").strip())
        commits: list[dict[str, str]] = []
        for line in proc.stdout.splitlines():
            parts = line.split(_FIELD_SEP, 5)
            if len(parts) < 6:
                continue
            commits.append(
                {
                    "hash": parts[0].strip(),
                    "short_hash": parts[1].strip(),
                    "author": parts[2].strip(),
                    "date": parts[3].strip(),
                    "subject": parts[4].strip(),
                    "refs": parts[5].strip(),
                }
            )
        return commits

    # ------------------------------------------------------------------
    # Commit Message 智能建议 & Diff 体检
    # ------------------------------------------------------------------

    def _infer_scope(self, paths: list[str]) -> str:
        generic = {"src", "lib", "app", "pkg", "internal"}
        scopes: Counter[str] = Counter()
        for p in paths:
            parts = [seg for seg in p.replace("\\", "/").split("/") if seg]
            if len(parts) <= 1:
                continue
            chosen = parts[0]
            if chosen.lower() in generic and len(parts) >= 3:
                chosen = parts[1]
            scopes[chosen] += 1
        if not scopes:
            return ""
        top, count = scopes.most_common(1)[0]
        if count == 1 and len(paths) > 2:
            return ""
        return re.sub(r"[^a-zA-Z0-9_-]", "", top)[:20]

    def _build_heuristic_commit(self, status: dict[str, Any], diff_text: str) -> str:
        staged = list(status.get("staged") or [])
        target_items = staged if staged else (list(status.get("unstaged") or []) + list(status.get("untracked") or []))
        paths = [str(it.get("path") or "") for it in target_items if it.get("path")]
        codes = [str(it.get("code") or "") for it in target_items]

        if not paths:
            return "chore: update workspace"

        review = self.build_review_summary(diff_text or "")
        added_lines = "\n".join(
            ln[1:] for ln in (diff_text or "").splitlines() if ln.startswith("+") and not ln.startswith("+++")
        ).lower()

        low_paths = [p.lower() for p in paths]
        if all(p.endswith((".md", ".rst", ".txt")) or p.startswith("docs/") for p in low_paths):
            ctype = "docs"
        elif all("test" in p for p in low_paths):
            ctype = "test"
        elif any(p.startswith(".github/workflows/") or p.endswith((".yml", ".yaml")) and "ci" in p for p in low_paths):
            ctype = "ci"
        elif all(
            p.endswith(("pyproject.toml", "uv.lock", "package.json", "dockerfile", "makefile", "requirements.txt"))
            for p in low_paths
        ):
            ctype = "build"
        elif any(tok in added_lines for tok in ("fix", "bug", "error", "fallback", "except ", "修复", "异常处理")):
            ctype = "fix"
        elif any(c in ("A", "?") for c in codes):
            ctype = "feat"
        elif review["removed"] > review["added"] * 1.6 and review["removed"] > 10:
            ctype = "refactor"
        elif all(p.endswith((".css", ".scss", ".qss")) for p in low_paths):
            ctype = "style"
        else:
            ctype = "chore" if all(c == "D" for c in codes) else "feat"

        scope = self._infer_scope(paths)
        prefix = f"{ctype}({scope}): " if scope else f"{ctype}: "

        if len(paths) == 1:
            name = Path(paths[0]).name
            action_verb = {"A": "add", "?": "add", "D": "remove", "R": "rename"}.get(codes[0], "update")
            subject = f"{prefix}{action_verb} {name}"
        else:
            action_map = {
                "feat": f"update {len(paths)} files for new changes",
                "fix": f"fix issues across {len(paths)} files",
                "docs": f"update documentation ({len(paths)} files)",
                "test": f"update tests ({len(paths)} files)",
                "refactor": f"refactor {len(paths)} files",
                "build": f"update build configuration ({len(paths)} files)",
                "ci": f"update CI workflow ({len(paths)} files)",
                "style": f"adjust styles ({len(paths)} files)",
                "chore": f"update {len(paths)} files",
            }
            subject = f"{prefix}{action_map.get(ctype, f'update {len(paths)} files')}"

        subject = subject[:72].rstrip()
        if len(paths) <= 1:
            return subject

        listed = "\n".join(f"- {p}" for p in paths[:8])
        if len(paths) > 8:
            listed += f"\n- ... and {len(paths) - 8} more files"
        return f"{subject}\n\n{listed}"

    def _clean_llm_commit(self, raw: str) -> str:
        text = (raw or "").strip()
        if text.startswith("```"):
            lines = text.splitlines()
            if len(lines) == 1:
                text = text.strip("`").strip()
            else:
                if lines and lines[0].startswith("```"):
                    lines = lines[1:]
                if lines and lines[-1].strip().startswith("```"):
                    lines = lines[:-1]
                text = "\n".join(lines).strip()
        return text.strip("\"'` \n")

    def suggest_commit_message_with_meta(
        self,
        status: dict[str, Any],
        diff_text: str,
        *,
        llm_fn: Optional[Callable[[str], str]] = None,
    ) -> tuple[str, bool]:
        """根据状态与 diff 生成 Conventional Commit 提交信息，并返回 (message, used_llm)。"""
        heuristic = self._build_heuristic_commit(status, diff_text)
        if llm_fn is None:
            return heuristic, False

        staged = list(status.get("staged") or [])
        target_items = staged if staged else (list(status.get("unstaged") or []) + list(status.get("untracked") or []))
        file_list = "\n".join(f"- {it.get('code', '?')} {it.get('path', '')}" for it in target_items[:20])
        diff_snippet = (diff_text or "")[:6000]
        prompt = (
            "You are a senior software engineer. Write a concise Conventional Commit message "
            "(subject <= 72 chars, optional short bullet body). Output ONLY the commit message, "
            "no markdown fences or explanation.\n\n"
            f"Changed files:\n{file_list}\n\n"
            f"Heuristic draft:\n{heuristic}\n\n"
            f"Diff excerpt:\n{diff_snippet}"
        )
        try:
            refined = self._clean_llm_commit(llm_fn(prompt))
            if refined:
                return refined, True
        except Exception:
            pass
        return heuristic, False

    def suggest_commit_message(
        self,
        status: dict[str, Any],
        diff_text: str,
        *,
        llm_fn: Optional[Callable[[str], str]] = None,
    ) -> str:
        """根据状态与 diff 生成 Conventional Commit 提交信息；可选接入 LLM 润色。"""
        msg, _used_llm = self.suggest_commit_message_with_meta(status, diff_text, llm_fn=llm_fn)
        return msg

    def build_review_summary(self, diff_text: str) -> dict[str, Any]:
        """分析 unified diff 的增删行数并检测常见风险模式。"""
        added = 0
        removed = 0
        per_file_map: dict[str, dict[str, Any]] = {}
        warnings: list[dict[str, Any]] = []

        current_file = ""
        new_lineno = 0
        hunk_re = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")

        for raw_line in (diff_text or "").splitlines():
            if raw_line.startswith("diff --git "):
                parts = raw_line.split(" b/", 1)
                current_file = parts[1].strip() if len(parts) == 2 else ""
                if current_file:
                    per_file_map.setdefault(current_file, {"path": current_file, "added": 0, "removed": 0})
                new_lineno = 0
                continue
            if raw_line.startswith("+++ "):
                target = raw_line[4:].strip()
                if target.startswith("b/"):
                    current_file = target[2:]
                elif target != "/dev/null":
                    current_file = target
                if current_file:
                    per_file_map.setdefault(current_file, {"path": current_file, "added": 0, "removed": 0})
                continue
            if raw_line.startswith("--- "):
                continue
            if raw_line.startswith("@@ "):
                m = hunk_re.match(raw_line)
                if m:
                    new_lineno = int(m.group(1))
                continue

            if raw_line.startswith("+"):
                added += 1
                if current_file:
                    per_file_map.setdefault(current_file, {"path": current_file, "added": 0, "removed": 0})
                    per_file_map[current_file]["added"] += 1
                body = raw_line[1:]
                self._scan_added_line(current_file or "(diff)", new_lineno, body, warnings)
                new_lineno += 1
            elif raw_line.startswith("-"):
                removed += 1
                if current_file:
                    per_file_map.setdefault(current_file, {"path": current_file, "added": 0, "removed": 0})
                    per_file_map[current_file]["removed"] += 1
            else:
                if new_lineno > 0:
                    new_lineno += 1

        per_file = list(per_file_map.values())
        for item in per_file:
            total = item["added"] + item["removed"]
            if total >= 300:
                warnings.append(
                    {
                        "severity": "warn",
                        "kind": "huge_file",
                        "file": item["path"],
                        "line": 0,
                        "message": f"单文件变动较大（+{item['added']} / -{item['removed']} 行），建议拆分提交",
                    }
                )
        if added + removed >= 800:
            warnings.append(
                {
                    "severity": "warn",
                    "kind": "huge_diff",
                    "file": "(overall)",
                    "line": 0,
                    "message": f"本次 Diff 总变更达 {added + removed} 行，建议分批 Review",
                }
            )

        counts = {
            "error": sum(1 for w in warnings if w["severity"] == "error"),
            "warn": sum(1 for w in warnings if w["severity"] == "warn"),
            "info": sum(1 for w in warnings if w["severity"] == "info"),
            "secret": sum(1 for w in warnings if w["kind"] == "secret"),
            "debug": sum(1 for w in warnings if w["kind"] == "debug"),
            "todo": sum(1 for w in warnings if w["kind"] == "todo"),
        }
        if counts["error"] > 0:
            risk_level = "high"
        elif counts["warn"] > 0:
            risk_level = "medium"
        else:
            risk_level = "low"

        summary_text = f"{len(per_file)} 文件 · +{added} / -{removed}"
        if warnings:
            summary_text += f" · {len(warnings)} 条提示"
        return {
            "files_changed": len(per_file),
            "added": added,
            "removed": removed,
            "per_file": per_file,
            "warnings": warnings,
            "counts": counts,
            "risk_level": risk_level,
            "summary_text": summary_text,
        }

    def _scan_added_line(
        self,
        file_path: str,
        line_no: int,
        body: str,
        warnings: list[dict[str, Any]],
    ) -> None:
        stripped = body.strip()
        if not stripped:
            return
        for label, pat in _SECRET_PATTERNS:
            m = pat.search(body)
            if not m:
                continue
            if label == "疑似硬编码凭证" and m.lastindex:
                val = m.group(1).lower()
                if any(ph in val for ph in _PLACEHOLDER_WORDS):
                    continue
            warnings.append(
                {
                    "severity": "error",
                    "kind": "secret",
                    "file": file_path,
                    "line": line_no,
                    "message": f"检测到{label}，请勿直接提交明文密钥",
                }
            )
            break

        if re.search(r"\b(?:TODO|FIXME|HACK|XXX)\b", body):
            warnings.append(
                {
                    "severity": "info",
                    "kind": "todo",
                    "file": file_path,
                    "line": line_no,
                    "message": f"新增待办标记：{stripped[:64]}",
                }
            )

        if re.search(r"(?<![.\w])print\s*\(|\bconsole\.log\s*\(|\bbreakpoint\s*\(|\bdebugger\b|\bpdb\.set_trace\s*\(", body):
            if not file_path.endswith((".md", ".rst", ".txt")):
                warnings.append(
                    {
                        "severity": "warn",
                        "kind": "debug",
                        "file": file_path,
                        "line": line_no,
                        "message": f"疑似残留调试输出：{stripped[:64]}",
                    }
                )

        if re.search(r"\bshell\s*=\s*True\b", body) and file_path.endswith(".py"):
            warnings.append(
                {
                    "severity": "warn",
                    "kind": "security",
                    "file": file_path,
                    "line": line_no,
                    "message": "检测到 shell=True，请确认是否存在命令注入风险",
                }
            )
