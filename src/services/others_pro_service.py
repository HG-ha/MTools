# -*- coding: utf-8 -*-
"""零依赖效率与系统服务：压缩包修复、目录对比同步、磁盘分析、文件加密保险箱、PII 脱敏、代码片段库、单位/公式计算。"""

from __future__ import annotations

import ast
import fnmatch
import hashlib
import json
import math
import operator
import os
import re
import secrets
import shutil
import statistics
import subprocess
import sys
import tarfile
import tempfile
import threading
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import chardet

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC


class SnippetVault:
    """本地 JSON 持久化的代码片段 / 常用命令收藏夹。"""

    DEFAULT_SNIPPETS: list[dict[str, Any]] = [
        {
            "id": "builtin-git-undo",
            "title": "Git 撤销最近一次提交（保留修改）",
            "tags": ["git", "shell"],
            "language": "bash",
            "content": "git reset --soft HEAD~1",
        },
        {
            "id": "builtin-docker-clean",
            "title": "Docker 清理悬空镜像与构建缓存",
            "tags": ["docker", "devops"],
            "language": "bash",
            "content": "docker system prune -af --volumes",
        },
        {
            "id": "builtin-find-large",
            "title": "查找当前目录大于 100MB 的文件",
            "tags": ["linux", "disk"],
            "language": "bash",
            "content": "find . -type f -size +100M -exec ls -lh {} +",
        },
        {
            "id": "builtin-py-http",
            "title": "Python 一行启动静态 HTTP 服务",
            "tags": ["python", "http"],
            "language": "bash",
            "content": "python3 -m http.server 8000",
        },
    ]

    def __init__(self, storage_path: Path) -> None:
        self.storage_path = Path(storage_path).expanduser().resolve()
        self.storage_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.storage_path.exists():
            self._save(list(self.DEFAULT_SNIPPETS))

    def _load(self) -> list[dict[str, Any]]:
        try:
            data = json.loads(self.storage_path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save(self, items: list[dict[str, Any]]) -> None:
        self.storage_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.storage_path.with_name(
            f".{self.storage_path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
        )
        try:
            tmp_path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            os.replace(tmp_path, self.storage_path)
            try:
                os.chmod(self.storage_path, 0o600)
            except OSError:
                pass
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    def list_snippets(self, query: str = "", tag: str = "") -> list[dict[str, Any]]:
        items = self._load()
        q = (query or "").strip().lower()
        t = (tag or "").strip().lower()
        res: list[dict[str, Any]] = []
        for item in items:
            if t and t not in [str(x).lower() for x in item.get("tags", [])]:
                continue
            if q:
                blob = f"{item.get('title','')} {' '.join(item.get('tags',[]))} {item.get('content','')}".lower()
                if q not in blob:
                    continue
            res.append(item)
        return res

    def upsert_snippet(
        self,
        title: str,
        content: str,
        tags: Optional[list[str]] = None,
        language: str = "text",
        snippet_id: str = "",
    ) -> dict[str, Any]:
        if not title.strip():
            raise ValueError("标题不能为空")
        items = self._load()
        sid = snippet_id.strip() or f"snip-{uuid.uuid4().hex[:8]}"
        entry = {
            "id": sid,
            "title": title.strip(),
            "tags": [t.strip() for t in (tags or []) if t.strip()],
            "language": (language or "text").strip(),
            "content": content,
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        updated = False
        for i, item in enumerate(items):
            if item.get("id") == sid:
                items[i] = entry
                updated = True
                break
        if not updated:
            items.insert(0, entry)
        self._save(items)
        return entry

    def delete_snippet(self, snippet_id: str) -> bool:
        items = self._load()
        new_items = [i for i in items if i.get("id") != snippet_id]
        if len(new_items) == len(items):
            return False
        self._save(new_items)
        return True


class OthersProService:
    """压缩包、目录同步、磁盘占用、AES-GCM 保险箱、PII 脱敏、单位换算与安全公式求值。"""

    # ==================== 1. 压缩包工具箱（预览/打包/解压/ZIP 中文乱码自动修复/7z 支持） ====================

    _7Z_MAGIC = b"7z\xbc\xaf'\x1c"
    _CANDIDATE_ZIP_ENCODINGS = ("utf-8", "gb18030", "big5", "shift_jis", "euc_kr")

    @classmethod
    def _is_7z_file(cls, path: Path) -> bool:
        if path.suffix.lower() == ".7z":
            return True
        try:
            with path.open("rb") as f:
                return f.read(6) == cls._7Z_MAGIC
        except Exception:
            return False

    @staticmethod
    def _find_7z_cli() -> Optional[str]:
        for cmd in ("7z", "7zz", "7za"):
            found = shutil.which(cmd)
            if found:
                return found
        if sys.platform == "win32":
            for candidate in (
                r"C:\Program Files\7-Zip\7z.exe",
                r"C:\Program Files (x86)\7-Zip\7z.exe",
            ):
                if Path(candidate).is_file():
                    return candidate
        return None

    @staticmethod
    def _score_decoded_filename(text: str) -> int:
        score = 0
        for ch in text:
            cp = ord(ch)
            if cp < 0x20 or ch == "\ufffd":
                score -= 20
            elif (
                0x4E00 <= cp <= 0x9FFF
                or 0x3040 <= cp <= 0x30FF
                or 0xAC00 <= cp <= 0xD7AF
                or 0x3000 <= cp <= 0x303F
                or 0xFF01 <= cp <= 0xFF5E
            ):
                score += 4
            elif ch.isprintable():
                score += 1
        return score

    @classmethod
    def detect_zip_encoding(cls, zf: zipfile.ZipFile) -> str:
        """自动识别 ZIP 内非 UTF-8 文件名的真实源编码（无需用户理解编码术语）。"""
        raw_chunks: list[bytes] = []
        for info in zf.infolist()[:200]:
            name = info.filename
            if name.isascii():
                continue
            if not (info.flag_bits & 0x800) or not re.search(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]", name):
                try:
                    raw_chunks.append(name.encode("cp437"))
                except Exception:
                    continue
        if not raw_chunks:
            return "utf-8"

        joined = b"\n".join(raw_chunks)
        candidates: list[str] = []
        try:
            det = chardet.detect(joined)
            guess = (det.get("encoding") or "").strip().lower()
            if guess and (det.get("confidence") or 0) >= 0.55:
                if guess in ("gb2312", "gbk", "gb18030"):
                    guess = "gb18030"
                candidates.append(guess)
        except Exception:
            pass
        for enc in cls._CANDIDATE_ZIP_ENCODINGS:
            if enc not in candidates:
                candidates.append(enc)

        best_enc = "gb18030"
        best_score = -10**9
        for enc in candidates:
            total_score = 0
            ok = True
            for chunk in raw_chunks:
                try:
                    dec = chunk.decode(enc)
                except Exception:
                    ok = False
                    break
                total_score += cls._score_decoded_filename(dec)
            if ok and total_score > best_score:
                best_score = total_score
                best_enc = enc
        return best_enc

    @classmethod
    def _resolve_zip_encoding(cls, zf: zipfile.ZipFile, source_encoding: str = "auto") -> str:
        enc = (source_encoding or "auto").strip().lower()
        if enc in ("", "auto"):
            return cls.detect_zip_encoding(zf)
        return "gb18030" if enc == "gbk" else enc

    @staticmethod
    def _decode_zip_filename(info: zipfile.ZipInfo, fallback_encoding: str = "gb18030") -> tuple[str, bool]:
        """检测并解码旧版非 UTF-8 编码或 CP437 乱码的 ZIP 文件名。"""
        name = info.filename
        if name.isascii():
            return name, False
        if not (info.flag_bits & 0x800):
            try:
                raw = name.encode("cp437")
                decoded = raw.decode(fallback_encoding)
                return decoded, decoded != name
            except Exception:
                return name, False
        if not re.search(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]", name):
            try:
                raw = name.encode("cp437")
                decoded = raw.decode(fallback_encoding)
                if decoded != name and re.search(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]", decoded):
                    return decoded, True
            except Exception:
                pass
        return name, False

    _ARCHIVE_STREAM_CHUNK = 1024 * 1024  # 1 MB 流式读写块，确保超大压缩包恒定低内存
    _ARCHIVE_PREVIEW_LIMIT = 500
    _ARCHIVE_EXTRACTED_LIST_LIMIT = 200

    @classmethod
    def _staging_parent_for(cls, target_dir: Path) -> Path:
        """优先在与目标目录同一磁盘分区下创建临时工作目录（使移动操作退化为 O(1) 原子重命名），回退至软件设置的 temp 目录。"""
        cand = target_dir.parent if target_dir.parent.is_dir() else target_dir
        if cand.is_dir() and os.access(cand, os.W_OK):
            return cand
        try:
            from services.config_service import ConfigService
            return ConfigService().get_temp_dir()
        except Exception:
            return Path(tempfile.gettempdir())

    @classmethod
    def _iter_7z_entries(cls, archive_path: Path, password: str = ""):
        """按行流式解析 7z / bsdtar 目录输出，避免百万条目压缩包一次性撑满内存。"""
        def _drain_stderr(pipe, chunks: list[str]) -> None:
            if pipe is None:
                return
            try:
                while True:
                    buf = pipe.read(8192)
                    if not buf:
                        break
                    if sum(len(x) for x in chunks) < 65536:
                        chunks.append(buf)
            except Exception:
                pass

        seven_z = cls._find_7z_cli()
        if seven_z:
            # Windows 版 7-Zip 默认按系统代码页输出，和下方的 UTF-8 解码保持一致。
            cmd = [seven_z, "l", "-slt", "-sccUTF-8", f"-p{password}", "-y", str(archive_path)]
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            err_chunks: list[str] = []
            err_thread = threading.Thread(target=_drain_stderr, args=(proc.stderr, err_chunks), daemon=True)
            err_thread.start()
            completed = False
            try:
                kv: dict[str, str] = {}
                assert proc.stdout is not None
                for raw_ln in proc.stdout:
                    ln = raw_ln.rstrip("\r\n")
                    if not ln.strip():
                        if "Path" in kv and kv.get("Path") != str(archive_path):
                            is_dir = kv.get("Folder") == "+" or kv.get("Attributes", "").startswith("D")
                            sz = int(kv.get("Size") or 0) if (kv.get("Size") or "").isdigit() else 0
                            csz = int(kv.get("Packed Size") or 0) if (kv.get("Packed Size") or "").isdigit() else sz
                            yield {
                                "name": kv["Path"],
                                "raw_name": kv["Path"],
                                "garbled": False,
                                "size": sz,
                                "compressed_size": csz,
                                "is_dir": is_dir,
                            }
                        kv.clear()
                    elif " = " in ln:
                        k, v = ln.split(" = ", 1)
                        kv[k.strip()] = v.strip()
                if "Path" in kv and kv.get("Path") != str(archive_path):
                    is_dir = kv.get("Folder") == "+" or kv.get("Attributes", "").startswith("D")
                    sz = int(kv.get("Size") or 0) if (kv.get("Size") or "").isdigit() else 0
                    csz = int(kv.get("Packed Size") or 0) if (kv.get("Packed Size") or "").isdigit() else sz
                    yield {
                        "name": kv["Path"],
                        "raw_name": kv["Path"],
                        "garbled": False,
                        "size": sz,
                        "compressed_size": csz,
                        "is_dir": is_dir,
                    }
                completed = True
            finally:
                if not completed and proc.poll() is None:
                    proc.terminate()
                try:
                    ret = proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    ret = proc.wait(timeout=2.0)
                err_thread.join(timeout=2.0)
            if completed and ret != 0:
                err = "".join(err_chunks).strip()
                raise ValueError(f"读取 7z 失败: {err[:240]}")
            return

        tar_bin = shutil.which("tar")
        if not tar_bin:
            raise ValueError("当前系统未检测到 7z 或 libarchive tar，无法读取 .7z 文件")
        proc = subprocess.Popen(
            [tar_bin, "-tvf", str(archive_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        err_chunks = []
        err_thread = threading.Thread(target=_drain_stderr, args=(proc.stderr, err_chunks), daemon=True)
        err_thread.start()
        completed = False
        try:
            assert proc.stdout is not None
            for raw_ln in proc.stdout:
                s = raw_ln.strip()
                if not s:
                    continue
                is_dir = s.startswith("d")
                parts = s.split(None, 8)
                if len(parts) >= 9:
                    sz = int(parts[4]) if parts[4].isdigit() else 0
                    name = parts[8]
                else:
                    sz = 0
                    name = parts[-1]
                yield {
                    "name": name,
                    "raw_name": name,
                    "garbled": False,
                    "size": sz,
                    "compressed_size": sz,
                    "is_dir": is_dir or name.endswith("/"),
                }
            completed = True
        finally:
            if not completed and proc.poll() is None:
                proc.terminate()
            try:
                ret = proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                ret = proc.wait(timeout=2.0)
            err_thread.join(timeout=2.0)
        if completed and ret != 0:
            err = "".join(err_chunks).strip()
            if "encrypted" in err.lower() or "password" in err.lower():
                raise ValueError("该 7z 压缩包已加密，请安装 7-Zip 以支持带密码解压")
            raise ValueError(f"读取 7z 失败: {err[:240]}")

    @classmethod
    def _list_7z_entries(cls, archive_path: Path, password: str = "") -> list[dict[str, Any]]:
        return list(cls._iter_7z_entries(archive_path, password=password))

    @classmethod
    def list_archive(cls, archive_path: Path, source_encoding: str = "auto", password: str = "") -> dict[str, Any]:
        """免解压预览 ZIP / 7Z / TAR / TAR.GZ / TAR.XZ 内部目录列表（流式统计，恒定低内存）。"""
        p = Path(archive_path).expanduser().resolve()
        if not p.exists():
            raise FileNotFoundError(f"压缩包不存在: {p}")

        entries: list[dict[str, Any]] = []
        entry_count = 0
        total_uncompressed_bytes = 0
        garbled_count = 0
        detected_enc = "utf-8"
        if cls._is_7z_file(p):
            kind = "7z"
            for item in cls._iter_7z_entries(p, password=password):
                entry_count += 1
                total_uncompressed_bytes += int(item.get("size") or 0)
                if len(entries) < cls._ARCHIVE_PREVIEW_LIMIT:
                    entries.append(item)
        elif zipfile.is_zipfile(p):
            kind = "zip"
            with zipfile.ZipFile(p, "r") as zf:
                detected_enc = cls._resolve_zip_encoding(zf, source_encoding)
                for info in zf.infolist():
                    entry_count += 1
                    total_uncompressed_bytes += int(info.file_size or 0)
                    fixed_name, was_garbled = cls._decode_zip_filename(info, detected_enc)
                    if was_garbled:
                        garbled_count += 1
                    if len(entries) < cls._ARCHIVE_PREVIEW_LIMIT:
                        entries.append({
                            "name": fixed_name,
                            "raw_name": info.filename,
                            "garbled": was_garbled,
                            "size": info.file_size,
                            "compressed_size": info.compress_size,
                            "is_dir": info.is_dir(),
                        })
        elif tarfile.is_tarfile(p):
            kind = "tar"
            with tarfile.open(p, "r:*") as tf:
                for m in tf:
                    entry_count += 1
                    total_uncompressed_bytes += int(m.size or 0)
                    if len(entries) < cls._ARCHIVE_PREVIEW_LIMIT:
                        entries.append({
                            "name": m.name,
                            "raw_name": m.name,
                            "garbled": False,
                            "size": m.size,
                            "compressed_size": m.size,
                            "is_dir": m.isdir(),
                        })
        else:
            raise ValueError("不支持的压缩包格式（支持 .zip / .7z / .tar / .tar.gz / .tgz / .tar.bz2 / .tar.xz）")

        return {
            "path": str(p),
            "kind": kind,
            "detected_encoding": detected_enc.upper(),
            "entry_count": entry_count,
            "total_uncompressed_bytes": total_uncompressed_bytes,
            "garbled_count": garbled_count,
            "entries": entries,
        }

    @classmethod
    def pack_archive(cls, paths: list[Path], output_path: Path, fmt: str = "zip") -> dict[str, Any]:
        """批量打包文件或目录为 ZIP、7Z 或 TAR.GZ。"""
        out = Path(output_path).expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        resolved = [Path(p).expanduser().resolve() for p in paths]
        if not resolved:
            raise ValueError("打包输入列表不能为空")

        count = 0
        f = (fmt or "zip").strip().lower()
        if f == "7z":
            for p in resolved:
                if p.is_dir():
                    count += sum(1 for sub in p.rglob("*") if sub.is_file())
                elif p.is_file():
                    count += 1
            if out.exists():
                out.unlink()
            seven_z = cls._find_7z_cli()
            if seven_z:
                cmd = [seven_z, "a", "-t7z", "-y", str(out), *[str(p) for p in resolved]]
                res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
                if res.returncode != 0:
                    raise ValueError(f"打包 7z 失败: {(res.stderr or res.stdout).strip()[:240]}")
            else:
                tar_bin = shutil.which("tar")
                if not tar_bin:
                    raise ValueError("当前系统未检测到 7z 或 libarchive tar，无法创建 .7z")
                stage_parent = cls._staging_parent_for(out)
                with tempfile.TemporaryDirectory(prefix=".mt_pack7z_", dir=str(stage_parent)) as stage_str:
                    stage = Path(stage_str)
                    names: list[str] = []
                    used_names: set[str] = set()
                    used_symlinks = False
                    for p in resolved:
                        cand_name = p.name
                        if cand_name in used_names:
                            seq = 1
                            while True:
                                alt = f"{p.stem}_{seq}{p.suffix}" if not p.is_dir() else f"{p.name}_{seq}"
                                if alt not in used_names:
                                    cand_name = alt
                                    break
                                seq += 1
                        used_names.add(cand_name)
                        dst = stage / cand_name
                        try:
                            dst.symlink_to(p, target_is_directory=p.is_dir())
                            used_symlinks = True
                        except OSError:
                            if p.is_dir():
                                shutil.copytree(p, dst)
                            elif p.is_file():
                                shutil.copy2(p, dst)
                        names.append(cand_name)
                    cmd = [
                        tar_bin,
                        *(["-L"] if used_symlinks else []),
                        "--format",
                        "7zip",
                        "-cf",
                        str(out),
                        "-C",
                        str(stage),
                        *names,
                    ]
                    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
                    if res.returncode != 0:
                        raise ValueError(f"打包 7z 失败: {(res.stderr or res.stdout).strip()[:240]}")
        elif f in ("tar.gz", "tgz"):
            with tarfile.open(out, "w:gz") as tf:
                for p in resolved:
                    tf.add(p, arcname=p.name)
                    count += 1
        else:
            with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for p in resolved:
                    if p.is_dir():
                        for sub in p.rglob("*"):
                            if sub.is_file():
                                zf.write(sub, arcname=str(Path(p.name) / sub.relative_to(p)))
                                count += 1
                    elif p.is_file():
                        zf.write(p, arcname=p.name)
                        count += 1
        return {"output_path": str(out), "format": f.upper(), "packed_count": count, "size_bytes": out.stat().st_size}

    @classmethod
    def extract_archive(
        cls,
        archive_path: Path,
        output_dir: Path,
        pattern: str = "",
        fix_encoding: bool = True,
        source_encoding: str = "auto",
        password: str = "",
    ) -> dict[str, Any]:
        """安全流式解压 ZIP / 7Z / TAR（防路径穿越、防压缩炸弹撑满磁盘、1MB 恒定内存块读写）。"""
        p = Path(archive_path).expanduser().resolve()
        out_root = Path(output_dir).expanduser().resolve()
        out_root.mkdir(parents=True, exist_ok=True)
        extracted: list[str] = []
        extracted_count = 0
        written_bytes = 0
        detected_enc = "UTF-8"

        try:
            disk_free = int(shutil.disk_usage(out_root).free)
            max_safe_bytes = max(64 * 1024 * 1024, disk_free - 64 * 1024 * 1024)
        except OSError:
            max_safe_bytes = 0

        def _check_budget(extra: int) -> None:
            nonlocal written_bytes
            written_bytes += max(0, int(extra))
            if max_safe_bytes > 0 and written_bytes > max_safe_bytes:
                raise ValueError("解压中止：解压后数据量超过目标磁盘可用剩余空间（疑似超大归档或压缩炸弹）")

        def _stream_to_dest(src_f, dest_path: Path) -> None:
            try:
                with dest_path.open("wb") as dst_f:
                    while True:
                        buf = src_f.read(cls._ARCHIVE_STREAM_CHUNK)
                        if not buf:
                            break
                        _check_budget(len(buf))
                        dst_f.write(buf)
            except Exception:
                dest_path.unlink(missing_ok=True)
                raise

        def _record_extracted(dest_path: Path) -> None:
            nonlocal extracted_count
            extracted_count += 1
            if len(extracted) < cls._ARCHIVE_EXTRACTED_LIST_LIMIT:
                extracted.append(str(dest_path))

        def _safe_target(rel: str) -> Path:
            clean_rel = rel.lstrip("/\\")
            target = (out_root / clean_rel).resolve()
            if out_root != target and out_root not in target.parents:
                raise ValueError(f"检测到非法解压路径穿越: {rel}")
            return target

        if cls._is_7z_file(p):
            # 预检 7z 声明的解压总大小与路径穿越，防御解压炸弹撑爆磁盘
            declared_total = 0
            for item in cls._iter_7z_entries(p, password=password):
                declared_total += max(0, int(item.get("size") or 0))
                if max_safe_bytes > 0 and declared_total > max_safe_bytes:
                    raise ValueError("解压中止：7z 声明解压体积超出目标磁盘剩余可用空间（疑似超大归档或压缩炸弹）")
                _safe_target(str(item.get("name") or ""))
            stage_parent = cls._staging_parent_for(out_root)
            with tempfile.TemporaryDirectory(prefix=".mt_ext7z_", dir=str(stage_parent)) as stage_str:
                stage = Path(stage_str)
                seven_z = cls._find_7z_cli()
                if seven_z:
                    cmd = [seven_z, "x", f"-o{stage}", f"-p{password}", "-y", str(p)]
                    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
                    if res.returncode != 0:
                        err = (res.stderr or res.stdout or "").strip()
                        if "wrong password" in err.lower() or "data error" in err.lower():
                            raise ValueError("解压失败：密码错误或压缩包已损坏")
                        raise ValueError(f"解压 7z 失败: {err[:240]}")
                else:
                    if password:
                        raise ValueError("当前系统未安装 7-Zip，无法解压带密码的 .7z 压缩包")
                    tar_bin = shutil.which("tar")
                    if not tar_bin:
                        raise ValueError("当前系统未检测到 7z 或 libarchive tar，无法解压 .7z")
                    res = subprocess.run([tar_bin, "-xf", str(p), "-C", str(stage)], capture_output=True, text=True, encoding="utf-8", errors="replace")
                    if res.returncode != 0:
                        err = (res.stderr or res.stdout or "").strip()
                        if "encrypted" in err.lower() or "password" in err.lower():
                            raise ValueError("该 7z 压缩包已加密，请输入正确密码（需系统安装 7-Zip）")
                        raise ValueError(f"解压 7z 失败: {err[:240]}")
                for cur_root, dirnames, filenames in os.walk(stage):
                    cur_p = Path(cur_root)
                    dirnames.sort()
                    filenames.sort()
                    for dn in dirnames:
                        dp = cur_p / dn
                        if dp.is_symlink():
                            continue
                        rel = str(dp.relative_to(stage))
                        if pattern and not fnmatch.fnmatch(rel, pattern) and not fnmatch.fnmatch(dn, pattern):
                            continue
                        _safe_target(rel).mkdir(parents=True, exist_ok=True)
                    for fn in filenames:
                        fp = cur_p / fn
                        if fp.is_symlink():
                            continue
                        rel = str(fp.relative_to(stage))
                        if pattern and not fnmatch.fnmatch(rel, pattern) and not fnmatch.fnmatch(fn, pattern):
                            continue
                        dest = _safe_target(rel)
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(fp), str(dest))
                        _record_extracted(dest)
        elif zipfile.is_zipfile(p):
            pwd_bytes = password.encode("utf-8") if password else None
            with zipfile.ZipFile(p, "r") as zf:
                enc = cls._resolve_zip_encoding(zf, source_encoding)
                detected_enc = enc.upper()
                for info in zf.infolist():
                    name, _ = cls._decode_zip_filename(info, enc) if fix_encoding else (info.filename, False)
                    if pattern and not fnmatch.fnmatch(name, pattern) and not fnmatch.fnmatch(Path(name).name, pattern):
                        continue
                    dest = _safe_target(name)
                    if info.is_dir():
                        dest.mkdir(parents=True, exist_ok=True)
                    else:
                        if max_safe_bytes > 0 and (written_bytes + int(info.file_size or 0)) > max_safe_bytes:
                            raise ValueError("解压中止：压缩包声明体积超出目标磁盘剩余可用空间")
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        try:
                            with zf.open(info, "r", pwd=pwd_bytes) as src_f:
                                _stream_to_dest(src_f, dest)
                        except RuntimeError as exc:
                            msg = str(exc).lower()
                            if "password" in msg or "encrypted" in msg:
                                raise ValueError("该压缩包已加密或输入的解压密码不正确") from exc
                            raise
                        _record_extracted(dest)
        elif tarfile.is_tarfile(p):
            with tarfile.open(p, "r:*") as tf:
                for m in tf:
                    if pattern and not fnmatch.fnmatch(m.name, pattern) and not fnmatch.fnmatch(Path(m.name).name, pattern):
                        continue
                    dest = _safe_target(m.name)
                    if m.isdir():
                        dest.mkdir(parents=True, exist_ok=True)
                    elif m.isfile():
                        if max_safe_bytes > 0 and (written_bytes + int(m.size or 0)) > max_safe_bytes:
                            raise ValueError("解压中止：压缩包声明体积超出目标磁盘剩余可用空间")
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        src_f = tf.extractfile(m)
                        if src_f is not None:
                            with src_f:
                                _stream_to_dest(src_f, dest)
                            _record_extracted(dest)
        else:
            raise ValueError("不支持的压缩包格式（支持 .zip / .7z / .tar / .tar.gz / .tgz / .tar.bz2 / .tar.xz）")
        return {
            "output_dir": str(out_root),
            "detected_encoding": detected_enc,
            "count": extracted_count,
            "extracted": extracted,
        }

    @classmethod
    def fix_zip_encoding(cls, src_zip: Path, dst_zip: Path, source_encoding: str = "auto") -> dict[str, Any]:
        """自动检测并将旧版乱码编码 ZIP 按 1MB 分块流式重写为标准 UTF-8 ZIP（超大归档零内存溢出）。"""
        src = Path(src_zip).expanduser().resolve()
        dst = Path(dst_zip).expanduser().resolve()
        dst.parent.mkdir(parents=True, exist_ok=True)
        in_place = src == dst
        write_target = (
            dst.with_name(f".{dst.name}.tmp.{os.getpid()}.{threading.get_ident()}")
            if in_place
            else dst
        )
        fixed = 0
        total = 0
        try:
            with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(write_target, "w", compression=zipfile.ZIP_DEFLATED) as zout:
                enc = cls._resolve_zip_encoding(zin, source_encoding)
                for info in zin.infolist():
                    total += 1
                    new_name, changed = cls._decode_zip_filename(info, enc)
                    if changed:
                        fixed += 1
                    new_info = zipfile.ZipInfo(new_name, date_time=info.date_time)
                    new_info.compress_type = zipfile.ZIP_DEFLATED if not info.is_dir() else zipfile.ZIP_STORED
                    new_info.external_attr = info.external_attr
                    new_info.flag_bits |= 0x800  # UTF-8 flag
                    if info.is_dir():
                        zout.writestr(new_info, b"")
                    else:
                        with zin.open(info, "r") as src_f, zout.open(new_info, "w") as dst_f:
                            shutil.copyfileobj(src_f, dst_f, length=cls._ARCHIVE_STREAM_CHUNK)
            if in_place:
                os.replace(write_target, dst)
        except Exception:
            if in_place and write_target.exists():
                write_target.unlink(missing_ok=True)
            raise
        return {"output_path": str(dst), "detected_encoding": enc.upper(), "total_entries": total, "fixed_entries": fixed}

    # ==================== 2. 目录对比与单向增量同步 ====================

    @staticmethod
    def _file_sha256(path: Path) -> str:
        h = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()

    @classmethod
    def compare_directories(cls, src_dir: Path, dst_dir: Path, use_hash: bool = False) -> dict[str, Any]:
        """对比两个目录的文件差异（新增/缺失/修改/一致）。"""
        s_root = Path(src_dir).expanduser().resolve()
        d_root = Path(dst_dir).expanduser().resolve()
        if not s_root.is_dir():
            raise ValueError(f"源目录不存在: {s_root}")
        if not d_root.is_dir():
            raise ValueError(f"目标目录不存在: {d_root}")
        if s_root == d_root:
            raise ValueError("源目录与目标目录不能相同")
        if s_root in d_root.parents:
            raise ValueError("目标目录不能位于源目录内部（避免递归同步）")
        if d_root in s_root.parents:
            raise ValueError("源目录不能位于目标目录内部（避免误删源数据）")

        src_files = {
            str(p.relative_to(s_root)): p
            for p in s_root.rglob("*")
            if p.is_file() and not p.is_symlink() and s_root in p.resolve().parents
        }
        dst_files = {
            str(p.relative_to(d_root)): p
            for p in d_root.rglob("*")
            if p.is_file() and not p.is_symlink() and d_root in p.resolve().parents
        }

        only_in_src = sorted(set(src_files) - set(dst_files))
        only_in_dst = sorted(set(dst_files) - set(src_files))
        modified: list[str] = []
        same_count = 0

        for rel in sorted(set(src_files) & set(dst_files)):
            sp, dp = src_files[rel], dst_files[rel]
            s_stat, d_stat = sp.stat(), dp.stat()
            if s_stat.st_size != d_stat.st_size:
                modified.append(rel)
            elif use_hash:
                if cls._file_sha256(sp) != cls._file_sha256(dp):
                    modified.append(rel)
                else:
                    same_count += 1
            else:
                if abs(s_stat.st_mtime - d_stat.st_mtime) > 2.0:
                    modified.append(rel)
                else:
                    same_count += 1

        return {
            "src_dir": str(s_root),
            "dst_dir": str(d_root),
            "only_in_src": only_in_src,
            "only_in_dst": only_in_dst,
            "modified": modified,
            "same_count": same_count,
        }

    @classmethod
    def sync_directories(
        cls,
        src_dir: Path,
        dst_dir: Path,
        dry_run: bool = True,
        delete_extra: bool = False,
        use_hash: bool = False,
    ) -> dict[str, Any]:
        """单向增量同步 src_dir -> dst_dir，默认 dry_run 仅预览。"""
        diff = cls.compare_directories(src_dir, dst_dir, use_hash=use_hash)
        s_root = Path(diff["src_dir"])
        d_root = Path(diff["dst_dir"])
        to_copy = diff["only_in_src"] + diff["modified"]
        to_delete = diff["only_in_dst"] if delete_extra else []

        copied = 0
        deleted = 0
        if not dry_run:
            for rel in to_copy:
                src_p = (s_root / rel)
                dst_p = (d_root / rel).resolve()
                if d_root not in dst_p.parents or src_p.is_symlink():
                    continue
                dst_p.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_p, dst_p)
                copied += 1
            for rel in to_delete:
                dst_p = d_root / rel
                if dst_p.is_symlink():
                    continue
                resolved_dst = dst_p.resolve()
                if d_root not in resolved_dst.parents:
                    continue
                if resolved_dst.exists():
                    resolved_dst.unlink()
                    deleted += 1

        return {
            "dry_run": dry_run,
            "planned_copy": len(to_copy),
            "planned_delete": len(to_delete),
            "copied": copied,
            "deleted": deleted,
            "diff": diff,
        }

    # ==================== 3. 磁盘空间占用分析 ====================

    @classmethod
    def analyze_disk_usage(cls, root_dir: Path, top_n: int = 20) -> dict[str, Any]:
        """扫描目录体积分布：子目录 Top 排行、扩展名占比、最大文件与空目录列表。"""
        root = Path(root_dir).expanduser().resolve()
        if not root.is_dir():
            raise ValueError(f"目录不存在: {root}")

        subdir_sizes: dict[str, int] = {}
        ext_stats: dict[str, dict[str, int]] = {}
        largest: list[tuple[int, str]] = []
        empty_dirs: list[str] = []
        total_bytes = 0
        total_files = 0
        total_dirs = 0

        for cur_str, dirnames, filenames in os.walk(root):
            cur = Path(cur_str)
            total_dirs += 1
            if not dirnames and not filenames and cur != root:
                empty_dirs.append(str(cur.relative_to(root)))

            rel_parts = cur.relative_to(root).parts
            top_bucket = rel_parts[0] if rel_parts else "(根目录文件)"

            for fn in filenames:
                fp = cur / fn
                try:
                    sz = fp.stat().st_size
                except OSError:
                    continue
                total_bytes += sz
                total_files += 1
                subdir_sizes[top_bucket] = subdir_sizes.get(top_bucket, 0) + sz
                ext = fp.suffix.lower() or "(无扩展名)"
                eb = ext_stats.setdefault(ext, {"count": 0, "bytes": 0})
                eb["count"] += 1
                eb["bytes"] += sz
                largest.append((sz, str(fp.relative_to(root))))

        n = max(5, min(int(top_n), 100))
        top_subdirs = [
            {"name": k, "bytes": v, "mb": round(v / (1024 * 1024), 2)}
            for k, v in sorted(subdir_sizes.items(), key=lambda kv: -kv[1])[:n]
        ]
        by_ext = [
            {"ext": k, "count": v["count"], "bytes": v["bytes"], "mb": round(v["bytes"] / (1024 * 1024), 2)}
            for k, v in sorted(ext_stats.items(), key=lambda kv: -kv[1]["bytes"])[:n]
        ]
        largest_files = [
            {"path": p, "bytes": sz, "mb": round(sz / (1024 * 1024), 2)}
            for sz, p in sorted(largest, reverse=True)[:n]
        ]
        return {
            "root": str(root),
            "total_bytes": total_bytes,
            "total_mb": round(total_bytes / (1024 * 1024), 2),
            "total_files": total_files,
            "total_dirs": total_dirs,
            "top_subdirs": top_subdirs,
            "by_extension": by_ext,
            "largest_files": largest_files,
            "empty_dirs": empty_dirs[:100],
        }

    # ==================== 4. 文件口令加密保险箱（AES-256-GCM） ====================

    _VAULT_MAGIC = b"MTENC1"
    _VAULT_STREAM_MAGIC = b"MTENC2"
    _VAULT_CHUNK_SIZE = 4 * 1024 * 1024  # 4 MB 分块认证加密，支持任意超大文件恒定低内存加解密

    @classmethod
    def _derive_vault_key(cls, password: str, salt: bytes) -> bytes:
        if not password:
            raise ValueError("加密/解密口令不能为空")
        kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=200_000)
        return kdf.derive(password.encode("utf-8"))

    @classmethod
    def encrypt_file(cls, input_path: Path, output_path: Path, password: str) -> dict[str, Any]:
        """使用 PBKDF2-SHA256 + AES-256-GCM 认证加密文件（>16MB 自动启用 MTENC2 4MB 分块流式加密，杜绝大文件内存溢出）。"""
        import struct

        src = Path(input_path).expanduser().resolve()
        dst = Path(output_path).expanduser().resolve()
        if not src.is_file():
            raise FileNotFoundError(f"输入文件不存在: {src}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        orig_size = src.stat().st_size

        salt = secrets.token_bytes(16)
        key = cls._derive_vault_key(password, salt)
        aesgcm = AESGCM(key)

        if orig_size <= 16 * 1024 * 1024:
            nonce = secrets.token_bytes(12)
            plaintext = src.read_bytes()
            ciphertext = aesgcm.encrypt(nonce, plaintext, cls._VAULT_MAGIC)
            dst.write_bytes(cls._VAULT_MAGIC + salt + nonce + ciphertext)
            return {"output_path": str(dst), "original_bytes": len(plaintext), "encrypted_bytes": dst.stat().st_size}

        nonce_prefix = secrets.token_bytes(8)
        tmp_dst = dst.with_name(f".{dst.name}.tmp.{os.getpid()}.{threading.get_ident()}")
        try:
            with src.open("rb") as fin, tmp_dst.open("wb") as fout:
                fout.write(cls._VAULT_STREAM_MAGIC + salt + nonce_prefix)
                chunk_idx = 0
                remaining = orig_size
                while True:
                    chunk = fin.read(cls._VAULT_CHUNK_SIZE)
                    if not chunk and chunk_idx > 0:
                        break
                    remaining -= len(chunk)
                    is_final = 1 if remaining <= 0 or len(chunk) < cls._VAULT_CHUNK_SIZE else 0
                    nonce = nonce_prefix + struct.pack(">I", chunk_idx)
                    aad = cls._VAULT_STREAM_MAGIC + struct.pack(">IB", chunk_idx, is_final)
                    ct = aesgcm.encrypt(nonce, chunk, aad)
                    fout.write(struct.pack(">IB", len(ct), is_final))
                    fout.write(ct)
                    chunk_idx += 1
                    if is_final:
                        break
            os.replace(tmp_dst, dst)
        except Exception:
            tmp_dst.unlink(missing_ok=True)
            raise
        return {"output_path": str(dst), "original_bytes": orig_size, "encrypted_bytes": dst.stat().st_size}

    @classmethod
    def decrypt_file(cls, input_path: Path, output_path: Path, password: str) -> dict[str, Any]:
        """解密由 encrypt_file 生成的 .mtenc 文件（同时兼容 MTENC1 单块与 MTENC2 流式分块格式）。"""
        import struct

        src = Path(input_path).expanduser().resolve()
        dst = Path(output_path).expanduser().resolve()
        if not src.is_file():
            raise FileNotFoundError(f"加密文件不存在: {src}")

        with src.open("rb") as fin:
            header_magic = fin.read(6)

        if header_magic == cls._VAULT_MAGIC:
            blob = src.read_bytes()
            if len(blob) < 6 + 16 + 12 + 16:
                raise ValueError("文件头不匹配，非有效的 MTools AES-GCM 加密文件")
            salt = blob[6:22]
            nonce = blob[22:34]
            ciphertext = blob[34:]
            key = cls._derive_vault_key(password, salt)
            try:
                plaintext = AESGCM(key).decrypt(nonce, ciphertext, cls._VAULT_MAGIC)
            except Exception as exc:
                raise ValueError("口令错误或加密文件已损坏/被篡改") from exc
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(plaintext)
            return {"output_path": str(dst), "decrypted_bytes": len(plaintext)}

        if header_magic != cls._VAULT_STREAM_MAGIC:
            raise ValueError("文件头不匹配，非有效的 MTools AES-GCM 加密文件")

        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp_dst = dst.with_name(f".{dst.name}.tmp.{os.getpid()}.{threading.get_ident()}")
        dec_bytes = 0
        try:
            with src.open("rb") as fin, tmp_dst.open("wb") as fout:
                hdr = fin.read(6 + 16 + 8)
                if len(hdr) < 30:
                    raise ValueError("加密文件头损坏")
                salt = hdr[6:22]
                nonce_prefix = hdr[22:30]
                key = cls._derive_vault_key(password, salt)
                aesgcm = AESGCM(key)
                chunk_idx = 0
                saw_final = False
                while True:
                    frame_hdr = fin.read(5)
                    if not frame_hdr:
                        break
                    if len(frame_hdr) < 5 or saw_final:
                        raise ValueError("加密文件分块结构损坏或被截断")
                    ct_len, is_final = struct.unpack(">IB", frame_hdr)
                    if ct_len < 16 or ct_len > cls._VAULT_CHUNK_SIZE + 64:
                        raise ValueError("加密文件分块长度异常")
                    ct = fin.read(ct_len)
                    if len(ct) != ct_len:
                        raise ValueError("加密文件数据不完整")
                    nonce = nonce_prefix + struct.pack(">I", chunk_idx)
                    aad = cls._VAULT_STREAM_MAGIC + struct.pack(">IB", chunk_idx, is_final)
                    try:
                        pt = aesgcm.decrypt(nonce, ct, aad)
                    except Exception as exc:
                        raise ValueError("口令错误或加密文件已损坏/被篡改") from exc
                    fout.write(pt)
                    dec_bytes += len(pt)
                    chunk_idx += 1
                    if is_final == 1:
                        saw_final = True
                if not saw_final:
                    raise ValueError("加密文件缺少结束认证块（文件可能被截断）")
            os.replace(tmp_dst, dst)
        except Exception:
            tmp_dst.unlink(missing_ok=True)
            raise
        return {"output_path": str(dst), "decrypted_bytes": dec_bytes}

    # ==================== 5. 敏感信息一键脱敏（PII Redactor） ====================

    # 使用 ASCII 字符边界（而非 \b），避免中文标签紧贴邮箱/身份证/密钥/IP 时漏检（如 "邮箱a@b.cn"）
    _PII_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
        ("jwt", re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}(?![A-Za-z0-9_-])"), "[JWT]"),
        ("api_key", re.compile(r"(?<![A-Za-z0-9_-])(?:sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16})(?![A-Za-z0-9_-])"), "[API_KEY]"),
        ("url_secret", re.compile(r"(https?|postgres(?:ql)?|mysql|redis|mongodb)://([^:\s/@]+):([^@\s/]+)@"), "[URL_CRED]"),
        ("email", re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![A-Za-z0-9.-])"), "[EMAIL]"),
        ("id_card_cn", re.compile(r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?![\dXx])"), "[ID_CARD]"),
        ("phone_cn", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "[PHONE]"),
        ("bank_card", re.compile(r"(?<!\d)(?:62|4\d|5[1-5])\d{14,17}(?!\d)"), "[BANK_CARD]"),
        ("ipv4", re.compile(r"(?<!\d)(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)(?!\d)"), "[IPV4]"),
    ]

    @classmethod
    def redact_pii(
        cls,
        text: str,
        rules: Optional[list[str]] = None,
        mode: str = "mask",
    ) -> dict[str, Any]:
        """识别并打码/占位替换文本中的手机号、身份证、银行卡、邮箱、IP、JWT、API Key 等隐私信息。"""
        active = set(r.strip().lower() for r in rules) if rules else None
        out = text or ""
        counts: dict[str, int] = {}

        for name, pat, placeholder in cls._PII_PATTERNS:
            if active is not None and name not in active:
                continue

            def _repl(m: re.Match[str], _name: str = name, _ph: str = placeholder) -> str:
                counts[_name] = counts.get(_name, 0) + 1
                if mode == "placeholder":
                    if _name == "url_secret":
                        return f"{m.group(1)}://{m.group(2)}:***@"
                    return _ph
                raw = m.group(0)
                if _name == "url_secret":
                    return f"{m.group(1)}://{m.group(2)}:****@"
                if _name == "phone_cn":
                    return f"{raw[:3]}****{raw[-4:]}"
                if _name == "id_card_cn":
                    return f"{raw[:4]}**********{raw[-4:]}"
                if _name == "email":
                    u, dom = raw.split("@", 1)
                    return f"{u[:2]}***@{dom}"
                if _name == "ipv4":
                    parts = raw.split(".")
                    return f"{parts[0]}.{parts[1]}.*.*"
                if len(raw) <= 8:
                    return "****"
                return f"{raw[:4]}****{raw[-4:]}"

            out = pat.sub(_repl, out)

        return {
            "redacted": out,
            "counts": counts,
            "total_redacted": sum(counts.values()),
        }

    # ==================== 6. 全能单位换算与安全数学表达式求值 ====================

    UNIT_FACTORS: dict[str, dict[str, float]] = {
        "length": {"mm": 0.001, "cm": 0.01, "m": 1.0, "km": 1000.0, "in": 0.0254, "ft": 0.3048, "yd": 0.9144, "mi": 1609.344},
        "weight": {"mg": 1e-6, "g": 0.001, "kg": 1.0, "t": 1000.0, "oz": 0.0283495, "lb": 0.45359237},
        "area": {"mm2": 1e-6, "cm2": 1e-4, "m2": 1.0, "ha": 10000.0, "km2": 1e6, "ft2": 0.092903, "acre": 4046.8564},
        "volume": {"ml": 0.001, "l": 1.0, "m3": 1000.0, "gal_us": 3.785411784, "cup": 0.236588},
        "speed": {"m/s": 1.0, "km/h": 1 / 3.6, "mph": 0.44704, "knot": 0.514444},
        "time": {"ms": 0.001, "s": 1.0, "min": 60.0, "h": 3600.0, "day": 86400.0, "week": 604800.0},
        "pressure": {"Pa": 1.0, "kPa": 1000.0, "MPa": 1e6, "bar": 1e5, "atm": 101325.0, "psi": 6894.757},
        "angle": {"deg": 1.0, "rad": 180.0 / math.pi, "grad": 0.9, "turn": 360.0},
    }

    @classmethod
    def convert_unit(
        cls,
        value: float,
        category: str,
        from_unit: str,
        to_unit: str = "",
        root_px: float = 16.0,
        viewport_w: float = 1920.0,
        viewport_h: float = 1080.0,
    ) -> dict[str, Any]:
        """支持物理单位、温度与 CSS (px/rem/em/vw/vh/pt) 双向换算。"""
        cat = (category or "length").strip().lower()
        val = float(value)

        if cat == "temperature":
            fu = from_unit.upper()
            if fu == "C":
                c = val
            elif fu == "F":
                c = (val - 32.0) * 5.0 / 9.0
            elif fu == "K":
                c = val - 273.15
            else:
                raise ValueError(f"不支持的温度单位: {from_unit}")
            all_vals = {"C": round(c, 4), "F": round(c * 9.0 / 5.0 + 32.0, 4), "K": round(c + 273.15, 4)}
            return {"category": cat, "from": from_unit, "value": val, "result": all_vals.get(to_unit.upper()) if to_unit else all_vals, "all": all_vals}

        if cat == "css":
            rpx = max(1.0, float(root_px))
            vw = max(1.0, float(viewport_w))
            vh = max(1.0, float(viewport_h))
            to_px = {"px": 1.0, "rem": rpx, "em": rpx, "pt": 96.0 / 72.0, "vw": vw / 100.0, "vh": vh / 100.0}
            if from_unit not in to_px:
                raise ValueError(f"不支持的 CSS 单位: {from_unit}")
            px_val = val * to_px[from_unit]
            all_vals = {u: round(px_val / f, 6) for u, f in to_px.items()}
            return {"category": cat, "from": from_unit, "value": val, "result": all_vals.get(to_unit) if to_unit else all_vals, "all": all_vals}

        table = cls.UNIT_FACTORS.get(cat)
        if not table or from_unit not in table:
            raise ValueError(f"不支持的单位换算: {category}/{from_unit}")
        base_val = val * table[from_unit]
        all_vals = {u: round(base_val / factor, 6) for u, factor in table.items()}
        return {"category": cat, "from": from_unit, "value": val, "result": all_vals.get(to_unit) if to_unit else all_vals, "all": all_vals}

    _SAFE_FUNCS: dict[str, Any] = {
        "abs": abs, "round": round, "min": min, "max": max, "sum": sum, "pow": pow,
        "sqrt": math.sqrt, "sin": math.sin, "cos": math.cos, "tan": math.tan,
        "asin": math.asin, "acos": math.acos, "atan": math.atan,
        "log": math.log, "log10": math.log10, "log2": math.log2, "exp": math.exp,
        "ceil": math.ceil, "floor": math.floor, "factorial": math.factorial,
        "gcd": math.gcd, "lcm": math.lcm, "degrees": math.degrees, "radians": math.radians,
        "mean": lambda *xs: statistics.mean(xs),
        "median": lambda *xs: statistics.median(xs),
        "stdev": lambda *xs: statistics.stdev(xs),
    }
    _SAFE_CONSTS: dict[str, float] = {"pi": math.pi, "e": math.e, "tau": math.tau}
    _BIN_OPS: dict[type, Any] = {
        ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
        ast.Mod: operator.mod, ast.Pow: operator.pow,
    }
    _UNARY_OPS: dict[type, Any] = {ast.UAdd: operator.pos, ast.USub: operator.neg}

    @classmethod
    def eval_math_expression(
        cls,
        expression: str,
        variables: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """基于 AST 白名单的安全数学表达式计算器（支持会话变量赋值与 ans 引用，禁止任意代码执行）。"""
        raw_expr = (expression or "").strip()
        if not raw_expr:
            raise ValueError("表达式不能为空")
        expr = raw_expr.replace("^", "**")
        env_vars = dict(variables) if variables is not None else {}
        assigned_var: Optional[str] = None

        stmt_tree = ast.parse(expr, mode="exec")
        if len(stmt_tree.body) != 1:
            raise ValueError("单次仅支持一条数学表达式或变量赋值")
        stmt = stmt_tree.body[0]
        if isinstance(stmt, ast.Assign):
            if len(stmt.targets) != 1 or not isinstance(stmt.targets[0], ast.Name):
                raise ValueError("仅支持单个变量名赋值，如 price = 199 * 0.85")
            var_name = stmt.targets[0].id
            if var_name in cls._SAFE_FUNCS or var_name in cls._SAFE_CONSTS:
                raise ValueError(f"不能覆盖内置常量或函数名: {var_name}")
            assigned_var = var_name
            eval_root = stmt.value
        elif isinstance(stmt, ast.Expr):
            eval_root = stmt.value
        else:
            raise ValueError(f"不支持的语句类型: {type(stmt).__name__}")

        def _eval(node: ast.AST) -> Any:
            if isinstance(node, ast.Expression):
                return _eval(node.body)
            if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
                return node.value
            if isinstance(node, ast.Name):
                if node.id in env_vars:
                    return env_vars[node.id]
                if node.id in cls._SAFE_CONSTS:
                    return cls._SAFE_CONSTS[node.id]
                raise ValueError(f"未定义的变量: {node.id}")
            if isinstance(node, ast.BinOp) and type(node.op) in cls._BIN_OPS:
                left = _eval(node.left)
                right = _eval(node.right)
                if isinstance(node.op, ast.Pow) and abs(float(right)) > 1000:
                    raise ValueError("指数过大（上限 1000）")
                return cls._BIN_OPS[type(node.op)](left, right)
            if isinstance(node, ast.UnaryOp) and type(node.op) in cls._UNARY_OPS:
                return cls._UNARY_OPS[type(node.op)](_eval(node.operand))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in cls._SAFE_FUNCS:
                args = [_eval(a) for a in node.args]
                return cls._SAFE_FUNCS[node.func.id](*args)
            if isinstance(node, (ast.List, ast.Tuple)):
                return [_eval(el) for el in node.elts]
            raise ValueError(f"不支持或不允许的表达式节点: {type(node).__name__}")

        result = _eval(eval_root)
        if isinstance(result, float) and result.is_integer() and abs(result) < 1e15:
            result = int(result)
        elif isinstance(result, float):
            result = round(result, 10)

        if variables is not None:
            if assigned_var:
                variables[assigned_var] = result
            variables["ans"] = result

        out: dict[str, Any] = {"expression": raw_expr, "result": result}
        if assigned_var:
            out["assigned"] = assigned_var
        return out
