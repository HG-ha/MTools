# -*- coding: utf-8 -*-
"""局域网双向快传与共享剪贴板服务（电脑 ⇄ 手机扫码直连、流式分块上传下载、一次性 PIN 防护）。"""

from __future__ import annotations

import base64
import hmac
import io
import json
import mimetypes
import os
import secrets
import socket
import threading
import time
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, quote, unquote, urlparse

import qrcode


def detect_lan_ip() -> str:
    """探测本机局域网 IPv4 地址（失败时回退 127.0.0.1）。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except Exception:
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        pass
    return "127.0.0.1"


def format_bytes(size: int) -> str:
    val = float(max(0, int(size)))
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024.0 or unit == "GB":
            return f"{int(val)} B" if unit == "B" else f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{val:.1f} GB"


_MOBILE_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1">
<title>MTools 局域网快传</title>
<style>
:root{--bg:#0f172a;--card:#1e293b;--border:#334155;--txt:#f1f5f9;--sub:#94a3b8;--pri:#3b82f6;--ok:#10b981}
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--txt);padding:16px;max-width:640px;margin:0 auto}
h1{font-size:20px;margin-bottom:4px}
.sub{color:var(--sub);font-size:13px;margin-bottom:14px}
.card{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:14px;margin-bottom:14px}
.card h2{font-size:15px;margin-bottom:10px;display:flex;justify-content:space-between;align-items:center}
.btn{background:var(--pri);color:#fff;border:none;border-radius:8px;padding:9px 14px;font-size:14px;font-weight:600;cursor:pointer;text-decoration:none;display:inline-block}
.btn-sec{background:#334155;color:var(--txt)}
input[type=text],textarea{width:100%;background:#0f172a;color:var(--txt);border:1px solid var(--border);border-radius:8px;padding:10px;font-size:14px}
textarea{min-height:92px;resize:vertical;margin-bottom:8px}
.drop{border:2px dashed var(--pri);border-radius:10px;padding:22px 12px;text-align:center;cursor:pointer;background:rgba(59,130,246,0.06)}
.item{display:flex;justify-content:space-between;align-items:center;padding:9px 0;border-bottom:1px solid var(--border);gap:10px}
.item:last-child{border-bottom:none}
.name{font-size:14px;word-break:break-all}
.meta{font-size:12px;color:var(--sub)}
.bar-wrap{height:7px;background:#0f172a;border-radius:4px;overflow:hidden;margin-top:10px;display:none}
.bar{height:100%;background:var(--ok);width:0%;transition:width .15s}
#authBox{display:none}
</style>
</head>
<body>
<h1>MTools 局域网快传</h1>
<div class="sub" id="statusTxt">双向文件互传 · 共享剪贴板</div>

<div class="card" id="authBox">
  <h2>输入 6 位访问 PIN 码</h2>
  <div style="display:flex;gap:8px">
    <input type="text" id="pinInput" placeholder="查看电脑端显示的 6 位 PIN 码" maxlength="12">
    <button class="btn" onclick="savePin()">验证</button>
  </div>
</div>

<div id="mainBox">
  <div class="card">
    <h2>发送文件 / 照片到电脑</h2>
    <label class="drop" for="fileInput">
      <div style="font-size:15px;font-weight:600;margin-bottom:4px">点击选择文件或相册照片（支持多选）</div>
      <div class="meta">大文件分块直写电脑磁盘，不占内存</div>
    </label>
    <input type="file" id="fileInput" multiple style="display:none" onchange="uploadFiles(this.files)">
    <div class="bar-wrap" id="progWrap"><div class="bar" id="progBar"></div></div>
    <div class="meta" id="upMsg" style="margin-top:6px"></div>
  </div>

  <div class="card">
    <h2><span>电脑共享的文件</span><button class="btn btn-sec" style="padding:5px 10px;font-size:12px" onclick="loadState()">刷新</button></h2>
    <div id="sharedList" class="meta">暂无共享文件</div>
  </div>

  <div class="card">
    <h2>双向文本剪贴板</h2>
    <textarea id="clipTxt" placeholder="在此输入文字推送到电脑，或读取电脑发来的链接/文本..."></textarea>
    <div style="display:flex;gap:8px;flex-wrap:wrap">
      <button class="btn" onclick="pushClip()">发送到电脑</button>
      <button class="btn btn-sec" onclick="pullClip()">从电脑拉取</button>
      <button class="btn btn-sec" onclick="copyLocal()">复制文本</button>
    </div>
  </div>
</div>

<script>
const urlPin = new URLSearchParams(location.search).get('pin');
if (urlPin) {
  sessionStorage.setItem('mtools_pin', urlPin);
  history.replaceState(null, '', location.pathname);
}
function getPin(){ return sessionStorage.getItem('mtools_pin') || ''; }
function hdrs(extra){ return Object.assign({'X-Pin': getPin()}, extra || {}); }
function savePin(){
  sessionStorage.setItem('mtools_pin', document.getElementById('pinInput').value.trim());
  loadState();
}
async function downloadShared(fid, name){
  const r = await fetch('/api/download/' + encodeURIComponent(fid), {headers: hdrs()});
  if (!r.ok){
    document.getElementById('statusTxt').textContent = r.status === 429 ? '验证失败次数过多，请稍后再试' : '下载失败';
    return;
  }
  const blob = await r.blob();
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = name || 'download';
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
}
async function loadState(){
  const r = await fetch('/api/state', {headers: hdrs()});
  if (r.status === 429){
    document.getElementById('authBox').style.display = 'block';
    document.getElementById('mainBox').style.display = 'none';
    document.getElementById('statusTxt').textContent = 'PIN 错误次数过多，已临时锁定';
    return;
  }
  if (r.status === 401){
    document.getElementById('authBox').style.display = 'block';
    document.getElementById('mainBox').style.display = 'none';
    return;
  }
  document.getElementById('authBox').style.display = 'none';
  document.getElementById('mainBox').style.display = 'block';
  const data = await r.json();
  const box = document.getElementById('sharedList');
  if (!data.shared_files.length){
    box.innerHTML = '<div class="meta">电脑端暂未添加待发文件</div>';
  } else {
    box.innerHTML = '';
    data.shared_files.forEach(f => {
      const row = document.createElement('div');
      row.className = 'item';
      const info = document.createElement('div');
      const nm = document.createElement('div');
      nm.className = 'name';
      nm.textContent = f.name;
      const meta = document.createElement('div');
      meta.className = 'meta';
      meta.textContent = f.size_human;
      info.appendChild(nm);
      info.appendChild(meta);
      const btn = document.createElement('button');
      btn.className = 'btn';
      btn.textContent = '下载';
      btn.onclick = () => downloadShared(f.id, f.name);
      row.appendChild(info);
      row.appendChild(btn);
      box.appendChild(row);
    });
  }
  if (!document.getElementById('clipTxt').value && data.clipboard){
    document.getElementById('clipTxt').value = data.clipboard;
  }
}
function esc(s){ return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
async function uploadFiles(files){
  if (!files || !files.length) return;
  const wrap = document.getElementById('progWrap'), bar = document.getElementById('progBar'), msg = document.getElementById('upMsg');
  wrap.style.display = 'block';
  let okCnt = 0;
  for (let i = 0; i < files.length; i++){
    const f = files[i];
    msg.textContent = `正在上传 (${i+1}/${files.length}): ${f.name}`;
    await new Promise((resolve) => {
      const xhr = new XMLHttpRequest();
      xhr.open('POST', '/api/upload?name=' + encodeURIComponent(f.name));
      xhr.setRequestHeader('X-Pin', getPin());
      xhr.upload.onprogress = (e) => { if (e.lengthComputable) bar.style.width = Math.round(e.loaded / e.total * 100) + '%'; };
      xhr.onload = () => { if (xhr.status === 200) okCnt++; resolve(); };
      xhr.onerror = () => resolve();
      xhr.send(f);
    });
  }
  msg.textContent = `已完成上传 ${okCnt}/${files.length} 个文件`;
  document.getElementById('fileInput').value = '';
  loadState();
}
async function pushClip(){
  const text = document.getElementById('clipTxt').value;
  const r = await fetch('/api/clipboard', {method:'POST', headers: hdrs({'Content-Type':'application/json'}), body: JSON.stringify({text})});
  if (r.ok) document.getElementById('statusTxt').textContent = '已同步文本到电脑端';
}
async function pullClip(){
  const r = await fetch('/api/state', {headers: hdrs()});
  if (r.ok){ const d = await r.json(); document.getElementById('clipTxt').value = d.clipboard || ''; }
}
function copyLocal(){
  const el = document.getElementById('clipTxt'); el.select(); document.execCommand('copy');
}
loadState();
</script>
</body>
</html>
"""


class LanTransferService:
    """局域网双向文件快传与共享剪贴板 HTTP 服务。"""

    CHUNK_SIZE = 65536
    MAX_CLIPBOARD_BYTES = 2 * 1024 * 1024
    MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024
    PIN_LOCKOUT_THRESHOLD = 5
    PIN_LOCKOUT_BASE_SEC = 30.0
    PIN_LOCKOUT_MAX_SEC = 1800.0

    def __init__(self, default_receive_dir: Optional[Path] = None) -> None:
        self._lock = threading.RLock()
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.receive_dir: Path = Path(default_receive_dir) if default_receive_dir else (Path.cwd() / "lan_received")
        self.port: int = 0
        self.require_pin: bool = True
        self.pin_code: str = ""
        self.shared_files: dict[str, Path] = {}
        self.received_files: list[dict[str, Any]] = []
        self.clipboard_text: str = ""
        self.on_event: Optional[Callable[[], None]] = None
        # per-source-IP PIN 失败计数与退避锁定: ip -> (fail_count, lock_until_monotonic)
        self._auth_failures: dict[str, tuple[int, float]] = {}

    @property
    def is_running(self) -> bool:
        return self._httpd is not None

    def _notify(self) -> None:
        cb = self.on_event
        if cb:
            try:
                cb()
            except Exception:
                pass

    def add_shared_files(self, paths: list[Path]) -> int:
        added = 0
        with self._lock:
            existing_resolved = {p.resolve() for p in self.shared_files.values()}
            for raw in paths:
                p = Path(raw).expanduser()
                if p.is_file() and p.resolve() not in existing_resolved:
                    fid = uuid.uuid4().hex[:10]
                    self.shared_files[fid] = p.resolve()
                    existing_resolved.add(p.resolve())
                    added += 1
        if added:
            self._notify()
        return added

    def remove_shared_file(self, file_id: str) -> None:
        with self._lock:
            self.shared_files.pop(file_id, None)
        self._notify()

    def clear_shared_files(self) -> None:
        with self._lock:
            self.shared_files.clear()
        self._notify()

    def set_clipboard(self, text: str) -> None:
        with self._lock:
            self.clipboard_text = text or ""
        self._notify()

    def get_snapshot(self) -> dict[str, Any]:
        with self._lock:
            lan_ip = detect_lan_ip()
            base_url = f"http://{lan_ip}:{self.port}" if self.is_running else ""
            # 不再将 PIN 拼入二维码/URL，手机扫码后通过界面输入 6 位 PIN（避免泄露至浏览器历史或代理日志）
            qr_url = base_url
            shared_list = []
            for fid, p in list(self.shared_files.items()):
                if p.is_file():
                    sz = p.stat().st_size
                    shared_list.append({
                        "id": fid,
                        "name": p.name,
                        "path": str(p),
                        "size_bytes": sz,
                        "size_human": format_bytes(sz),
                    })
            return {
                "running": self.is_running,
                "port": self.port,
                "lan_ip": lan_ip,
                "lan_url": base_url,
                "qr_url": qr_url,
                "require_pin": self.require_pin,
                "pin_code": self.pin_code if self.require_pin else "",
                "receive_dir": str(self.receive_dir),
                "shared_files": shared_list,
                "received_files": list(self.received_files),
                "clipboard": self.clipboard_text,
            }

    @staticmethod
    def build_qr_png_bytes(url: str) -> bytes:
        qr = qrcode.QRCode(box_size=8, border=2)
        qr.add_data(url)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    def start(
        self,
        *,
        receive_dir: Path,
        port: int = 0,
        require_pin: bool = True,
        custom_pin: str = "",
    ) -> dict[str, Any]:
        self.stop()
        target_dir = Path(receive_dir).expanduser().resolve()
        target_dir.mkdir(parents=True, exist_ok=True)

        with self._lock:
            self.receive_dir = target_dir
            self.require_pin = bool(require_pin)
            self.pin_code = (custom_pin.strip() or f"{secrets.randbelow(900000) + 100000}") if self.require_pin else ""
            self._auth_failures.clear()

        svc = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                pass

            def _client_ip(self) -> str:
                addr = getattr(self, "client_address", None)
                return str(addr[0]) if addr else "unknown"

            def _check_auth(self, parsed_query: dict[str, list[str]], *, allow_query_pin: bool = False) -> tuple[bool, int]:
                if not svc.require_pin:
                    return True, 0
                ip = self._client_ip()
                now = time.monotonic()
                with svc._lock:
                    fails, lock_until = svc._auth_failures.get(ip, (0, 0.0))
                    if lock_until > now:
                        return False, max(1, int(lock_until - now) + 1)
                hdr_pin = (self.headers.get("X-Pin") or "").strip()
                supplied = hdr_pin
                if not supplied and allow_query_pin:
                    supplied = (parsed_query.get("pin") or [""])[0].strip()
                if supplied and hmac.compare_digest(supplied, svc.pin_code):
                    with svc._lock:
                        svc._auth_failures.pop(ip, None)
                    return True, 0
                with svc._lock:
                    fails += 1
                    new_lock = 0.0
                    if fails >= svc.PIN_LOCKOUT_THRESHOLD:
                        exp = max(0, fails - svc.PIN_LOCKOUT_THRESHOLD)
                        dur = min(svc.PIN_LOCKOUT_MAX_SEC, svc.PIN_LOCKOUT_BASE_SEC * (2 ** exp))
                        new_lock = now + dur
                    svc._auth_failures[ip] = (fails, new_lock)
                    retry = max(1, int(new_lock - now) + 1) if new_lock > now else 0
                return False, retry

            def _send_auth_error(self, retry_after: int) -> None:
                if retry_after > 0:
                    body = json.dumps({"error": "PIN 验证失败次数过多，请稍后重试", "retry_after": retry_after}, ensure_ascii=False).encode("utf-8")
                    self.send_response(429)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Retry-After", str(retry_after))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self._send_json(401, {"error": "PIN 校验未通过"})

            def _send_json(self, status: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                if parsed.path in ("/", "/index.html"):
                    html_bytes = _MOBILE_HTML.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(html_bytes)))
                    self.end_headers()
                    self.wfile.write(html_bytes)
                    return

                if parsed.path.startswith("/api/download/"):
                    ok_auth, retry_after = self._check_auth(qs, allow_query_pin=True)
                    if not ok_auth:
                        self._send_auth_error(retry_after)
                        return
                    fid = unquote(parsed.path.removeprefix("/api/download/")).strip()
                    with svc._lock:
                        file_path = svc.shared_files.get(fid)
                    if not file_path or not file_path.is_file():
                        self._send_json(404, {"error": "文件不存在或已移除"})
                        return
                    size = file_path.stat().st_size
                    mime, _ = mimetypes.guess_type(file_path.name)
                    encoded_name = quote(file_path.name)
                    self.send_response(200)
                    self.send_header("Content-Type", mime or "application/octet-stream")
                    self.send_header("Content-Length", str(size))
                    self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{encoded_name}")
                    self.end_headers()
                    with file_path.open("rb") as fp:
                        while True:
                            chunk = fp.read(svc.CHUNK_SIZE)
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                    return

                ok_auth, retry_after = self._check_auth(qs)
                if not ok_auth:
                    self._send_auth_error(retry_after)
                    return

                if parsed.path == "/api/state":
                    snap = svc.get_snapshot()
                    self._send_json(200, {
                        "shared_files": [
                            {"id": f["id"], "name": f["name"], "size_human": f["size_human"]}
                            for f in snap["shared_files"]
                        ],
                        "received_count": len(snap["received_files"]),
                        "clipboard": snap["clipboard"],
                    })
                    return

                self._send_json(404, {"error": "Not Found"})

            def _parse_content_length(self) -> Optional[int]:
                raw_len = (self.headers.get("Content-Length") or "0").strip()
                try:
                    length = int(raw_len)
                except ValueError:
                    self._send_json(400, {"error": "非法的 Content-Length"})
                    return None
                if length < 0:
                    self._send_json(400, {"error": "非法的 Content-Length"})
                    return None
                return length

            def do_POST(self) -> None:
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                ok_auth, retry_after = self._check_auth(qs)
                if not ok_auth:
                    self._send_auth_error(retry_after)
                    return

                length = self._parse_content_length()
                if length is None:
                    return

                if parsed.path == "/api/clipboard":
                    if length > svc.MAX_CLIPBOARD_BYTES:
                        self._send_json(413, {"error": "剪贴板文本超出 2MB 上限"})
                        return
                    raw = self.rfile.read(length)
                    try:
                        data = json.loads(raw.decode("utf-8") or "{}")
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        self._send_json(400, {"error": "无效的 JSON 请求体"})
                        return
                    if not isinstance(data, dict):
                        self._send_json(400, {"error": "JSON 请求体必须为对象"})
                        return
                    svc.set_clipboard(str(data.get("text") or ""))
                    self._send_json(200, {"ok": True})
                    return

                if parsed.path == "/api/upload":
                    if length > svc.MAX_UPLOAD_BYTES:
                        self._send_json(413, {"error": "上传文件超出 2GB 上限"})
                        return
                    raw_name = (qs.get("name") or [self.headers.get("X-Filename") or ""])[0]
                    safe_name = Path(unquote(raw_name)).name.strip()
                    if not safe_name or safe_name in (".", ".."):
                        safe_name = f"upload_{int(time.time())}.bin"

                    recv_root = svc.receive_dir.resolve()
                    recv_root.mkdir(parents=True, exist_ok=True)
                    base_dest = (recv_root / safe_name)
                    stem, suf = base_dest.stem, base_dest.suffix
                    dest: Optional[Path] = None
                    out_fp = None
                    for counter in range(1000):
                        cand_name = safe_name if counter == 0 else f"{stem}_{counter}{suf}"
                        cand = (recv_root / cand_name).resolve()
                        if cand.parent != recv_root:
                            continue
                        try:
                            out_fp = cand.open("xb")
                            dest = cand
                            break
                        except FileExistsError:
                            continue
                    if out_fp is None or dest is None:
                        cand = (recv_root / f"{stem}_{uuid.uuid4().hex[:8]}{suf}").resolve()
                        if cand.parent != recv_root:
                            self._send_json(400, {"error": "非法文件名"})
                            return
                        out_fp = cand.open("xb")
                        dest = cand

                    remaining = length
                    written = 0
                    try:
                        with out_fp:
                            while remaining > 0:
                                chunk = self.rfile.read(min(svc.CHUNK_SIZE, remaining))
                                if not chunk:
                                    break
                                out_fp.write(chunk)
                                written += len(chunk)
                                remaining -= len(chunk)
                        if remaining != 0:
                            raise IOError("上传流提前中断")
                    except Exception:
                        try:
                            dest.unlink(missing_ok=True)
                        except OSError:
                            pass
                        self._send_json(400, {"error": "上传中断或写入失败"})
                        return

                    rec = {
                        "name": dest.name,
                        "path": str(dest),
                        "size_bytes": written,
                        "size_human": format_bytes(written),
                        "received_at": datetime.now().strftime("%H:%M:%S"),
                    }
                    with svc._lock:
                        svc.received_files.insert(0, rec)
                    svc._notify()
                    self._send_json(200, {"ok": True, "file": rec})
                    return

                self._send_json(404, {"error": "Not Found"})

        httpd = ThreadingHTTPServer(("0.0.0.0", int(port)), _Handler)
        with self._lock:
            self._httpd = httpd
            self.port = int(httpd.server_address[1])
            self._thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            self._thread.start()
        from utils.lifecycle import AppLifecycleRegistry
        AppLifecycleRegistry.register(f"lan_transfer:{id(self)}", self.stop)
        return self.get_snapshot()

    def stop(self) -> None:
        from utils.lifecycle import AppLifecycleRegistry
        AppLifecycleRegistry.unregister(f"lan_transfer:{id(self)}")
        with self._lock:
            httpd = self._httpd
            self._httpd = None
            self.port = 0
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass
        self._notify()
