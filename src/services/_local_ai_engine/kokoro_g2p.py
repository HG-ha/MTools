# -*- coding: utf-8 -*-
"""Kokoro-82M GGUF 中文与中英混合文本 -> IPA 音素离线转换器（零新增第三方依赖）。

背景：
官方 `ggml-org/Kokoro-82M-GGUF` 的词表仅包含 178 个 IPA 音素符号（不含汉字字符），且内置 GGUF Jinja 模板
`tokenizer.chat_template.tts` 仅实现了英文 G2P（注释明确声明非英文音色需由调用方直接传入 IPA 音素串）。
若直接向 `llama-tts` 传入中文汉字，英文模板会将其过滤为空串并报错：
`mtmd_helper_gen_audio: the prompt has no phoneme the model knows`。

本模块复用 MTools 官方 ModelScope 镜像的 6.8 万词多音字消歧词典 `lexicon-zh.txt`（下载或首次合成时自动落盘缓存，
支持完全离线运行）以及本地 Kokoro GGUF 头内自带的 18.3 万词英文 `gold/silver` IPA 词典，实现：
1. 中文词组正向最大匹配（自动处理常见多音字词组）+ 数字/年份/小数/百分比中文读法规范化；
2. 中英混排句子中的英文单词与大写缩写（如 AI / CPU / MTools）精准转写为 Kokoro IPA；
3. 未指定音色时按文本语种自动匹配中文音色（如 `zf_xiaoxiao`），并按 512 上下文上限安全切分长句拼接。
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import struct
import threading
import wave
from typing import Any, Optional

from utils.logger import logger

KOKORO_ZH_LEXICON_URL = (
    "https://www.modelscope.cn/models/yiminger/MyTools_Models/resolve/master/models/tts/kokoro-multi/lexicon-zh.txt"
)

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_JA_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_ASCII_WORD_RE = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)?")

_LEX_LOCK = threading.Lock()
_ZH_LEX_CACHE: Optional[tuple[dict[str, str], int]] = None
_EN_LEX_CACHE: dict[str, dict[str, str]] = {}

_ZH_DIGITS = "零一二三四五六七八九"
_ZH_PUNCT_TO_IPA: dict[str, str] = {
    "，": ", ",
    "。": ". ",
    "！": "! ",
    "？": "? ",
    "；": "; ",
    "：": ": ",
    "、": ", ",
    "“": "“",
    "”": "”",
    "‘": "“",
    "’": "”",
    "（": "(",
    "）": ")",
    "【": "(",
    "】": ")",
    "—": "—",
    "…": "…",
    "\n": ". ",
    "\r": " ",
}


def has_cjk_text(text: str) -> bool:
    return bool(_CJK_RE.search(text or ""))


def has_japanese_kana(text: str) -> bool:
    return bool(_JA_KANA_RE.search(text or ""))


def _int_to_zh(num: int) -> str:
    if num == 0:
        return "零"
    if num < 0:
        return "负" + _int_to_zh(-num)

    def _sec4(n: int) -> str:
        units = ("", "十", "百", "千")
        digits = [int(c) for c in f"{n:04d}"]
        res: list[str] = []
        zero_pending = False
        for idx, d in enumerate(digits):
            pos = 3 - idx
            if d == 0:
                if res:
                    zero_pending = True
            else:
                if zero_pending:
                    res.append("零")
                    zero_pending = False
                if d == 1 and pos == 1 and not res:
                    res.append("十")
                else:
                    res.append(_ZH_DIGITS[d] + units[pos])
        return "".join(res)

    if num >= 100_000_000:
        yi = num // 100_000_000
        rem = num % 100_000_000
        out = _int_to_zh(yi) + "亿"
        if rem > 0:
            if rem < 10_000_000:
                out += "零"
            out += _int_to_zh(rem)
        return out
    if num >= 10_000:
        wan = num // 10_000
        rem = num % 10_000
        out = _sec4(wan) + "万"
        if rem > 0:
            if rem < 1000:
                out += "零"
            out += _sec4(rem)
        return out
    return _sec4(num)


def normalize_zh_numbers(text: str) -> str:
    """将中文语境下的年份、百分比、小数与整数规范化为汉字读法，避免阿拉伯数字被音素词表丢弃。"""
    s = text or ""
    # 1) 四位年份（如 2026年 -> 二零二六年）
    s = re.sub(
        r"(?<!\d)([12]\d{3})\s*年",
        lambda m: "".join(_ZH_DIGITS[int(c)] for c in m.group(1)) + "年",
        s,
    )
    # 2) 百分比（如 15.5% -> 百分之十五点五）
    def _repl_pct(m: re.Match[str]) -> str:
        inner = normalize_zh_numbers(m.group(1))
        return f"百分之{inner}"

    s = re.sub(r"(\d+(?:\.\d+)?)\s*%", _repl_pct, s)

    # 3) 小数（如 3.14 -> 三点一四）
    def _repl_dec(m: re.Match[str]) -> str:
        ip, fp = m.group(1), m.group(2)
        i_zh = _int_to_zh(int(ip)) if len(ip) <= 12 else "".join(_ZH_DIGITS[int(c)] for c in ip)
        f_zh = "".join(_ZH_DIGITS[int(c)] for c in fp)
        return f"{i_zh}点{f_zh}"

    s = re.sub(r"(\d+)\.(\d+)", _repl_dec, s)

    # 4) 整数（超长号码按逐位读，常规数值按十进制读）
    def _repl_int(m: re.Match[str]) -> str:
        raw = m.group(0)
        if (raw.startswith("0") and len(raw) > 1) or len(raw) > 9:
            return "".join(_ZH_DIGITS[int(c)] for c in raw)
        return _int_to_zh(int(raw))

    s = re.sub(r"\d+", _repl_int, s)
    return s


def resolve_kokoro_zh_lexicon_path(data_dir: Path, *, allow_download: bool = True) -> Optional[Path]:
    """查找或按需拉取缓存 Kokoro 中文 IPA 词典文件。"""
    candidates = [
        Path(data_dir) / "models" / "gguf" / ".cache" / "kokoro_lexicon_zh.txt",
        Path(data_dir) / "models" / "tts" / "kokoro_multi" / "lexicon-zh.txt",
        Path(data_dir) / "models" / "tts" / "kokoro-multi" / "lexicon-zh.txt",
    ]
    for c in candidates:
        if c.is_file() and c.stat().st_size > 100_000:
            return c
    if not allow_download:
        return None

    target = candidates[0]
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".txt.tmp")
    try:
        import httpx

        with httpx.Client(follow_redirects=True, timeout=20.0, headers={"User-Agent": "MTools-Desktop"}) as client:
            r = client.get(KOKORO_ZH_LEXICON_URL)
            r.raise_for_status()
            if len(r.content) < 100_000:
                raise RuntimeError("下载的 Kokoro 中文音素词典体积异常")
            tmp.write_bytes(r.content)
            tmp.replace(target)
            return target
    except Exception as exc:
        logger.warning(f"拉取 Kokoro 中文音素词典失败: {exc}")
        tmp.unlink(missing_ok=True)
        return None


def get_kokoro_zh_lexicon(data_dir: Path) -> tuple[dict[str, str], int]:
    """加载并内存缓存 6.8 万词 Kokoro 中文音素词典。"""
    global _ZH_LEX_CACHE
    with _LEX_LOCK:
        if _ZH_LEX_CACHE is not None:
            return _ZH_LEX_CACHE
    lex_path = resolve_kokoro_zh_lexicon_path(data_dir, allow_download=True)
    if lex_path is None:
        return {}, 1
    lex: dict[str, str] = {}
    max_wlen = 1
    try:
        for line in lex_path.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.strip().split()
            if len(parts) >= 2:
                word = parts[0]
                lex[word] = "".join(parts[1:])
                if len(word) > max_wlen:
                    max_wlen = len(word)
    except Exception as exc:
        logger.warning(f"解析 Kokoro 中文音素词典失败: {exc}")
        return {}, 1

    with _LEX_LOCK:
        if lex:
            _ZH_LEX_CACHE = (lex, max_wlen)
        return lex, max_wlen


def load_kokoro_en_lexicon_from_gguf(gguf_path: Path) -> dict[str, str]:
    """直接从本地 Kokoro GGUF 权重文件头提取内置的 gold + silver 英文 IPA 词典（零额外下载）。"""
    key = str(Path(gguf_path).resolve())
    with _LEX_LOCK:
        cached = _EN_LEX_CACHE.get(key)
        if cached is not None:
            return cached

    en_lex: dict[str, str] = {}
    wanted = {
        "tokenizer.tts_dict.gold.keys",
        "tokenizer.tts_dict.gold.values",
        "tokenizer.tts_dict.silver.keys",
        "tokenizer.tts_dict.silver.values",
    }
    scalar_fmts = {
        0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i",
        6: "<f", 7: "<?", 10: "<Q", 11: "<q", 12: "<d",
    }
    try:
        with open(gguf_path, "rb") as f:
            hdr = f.read(24)
            if len(hdr) < 24 or hdr[:4] != b"GGUF":
                return {}
            _magic, _ver, _nt, n_kv = struct.unpack("<4sIQQ", hdr)

            def _r_str() -> str:
                ln = struct.unpack("<Q", f.read(8))[0]
                return f.read(ln).decode("utf-8", errors="replace")

            def _skip_or_read(vtype: int, keep: bool) -> Any:
                if vtype == 8:
                    ln = struct.unpack("<Q", f.read(8))[0]
                    if keep:
                        return f.read(ln).decode("utf-8", errors="replace")
                    f.seek(ln, 1)
                    return None
                if vtype == 9:
                    atype, alen = struct.unpack("<IQ", f.read(12))
                    if not keep and atype in scalar_fmts:
                        f.seek(struct.calcsize(scalar_fmts[atype]) * alen, 1)
                        return None
                    if keep:
                        return [_skip_or_read(atype, True) for _ in range(alen)]
                    for _ in range(alen):
                        _skip_or_read(atype, False)
                    return None
                fmt = scalar_fmts[vtype]
                sz = struct.calcsize(fmt)
                if keep:
                    return struct.unpack(fmt, f.read(sz))[0]
                f.seek(sz, 1)
                return None

            kvs: dict[str, list[str]] = {}
            for _ in range(min(int(n_kv), 500)):
                k = _r_str()
                vt = struct.unpack("<I", f.read(4))[0]
                keep = k in wanted
                val = _skip_or_read(vt, keep)
                if keep and isinstance(val, list):
                    kvs[k] = val
                if len(kvs) == 4:
                    break

        for tier in ("silver", "gold"):
            ks = kvs.get(f"tokenizer.tts_dict.{tier}.keys") or []
            vs = kvs.get(f"tokenizer.tts_dict.{tier}.values") or []
            for w, raw_v in zip(ks, vs):
                try:
                    parsed = json.loads(raw_v)
                    ipa = parsed.get("DEFAULT", "") if isinstance(parsed, dict) else str(parsed or "")
                except Exception:
                    ipa = ""
                if ipa:
                    en_lex[w] = ipa
    except Exception as exc:
        logger.debug(f"读取 Kokoro GGUF 内置英文词典跳过: {exc}")

    with _LEX_LOCK:
        if en_lex:
            if len(_EN_LEX_CACHE) >= 4:
                _EN_LEX_CACHE.clear()
            _EN_LEX_CACHE[key] = en_lex
    return en_lex


def _english_word_to_ipa(word: str, en_lex: dict[str, str]) -> str:
    if not word:
        return ""
    for cand in (word, word.lower(), word.capitalize()):
        hit = en_lex.get(cand)
        if hit:
            return hit
    # 驼峰词或全大写缩写（如 MTools -> M + Tools, CPU -> C + P + U）
    parts = re.findall(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+", word)
    if len(parts) > 1 or (word.isupper() and len(word) <= 6):
        letters_or_parts = list(word) if (word.isupper() and len(parts) <= 1) else parts
        sub_ipas: list[str] = []
        for p in letters_or_parts:
            if p.isupper() and len(p) > 1 and p not in en_lex:
                for ch in p:
                    sub_ipas.append(en_lex.get(ch.upper(), ch.lower()))
            else:
                sub_ipas.append(
                    en_lex.get(p)
                    or en_lex.get(p.lower())
                    or en_lex.get(p.capitalize())
                    or (en_lex.get(p.upper(), p.lower()) if len(p) == 1 else p.lower())
                )
        return "".join(sub_ipas)
    # 简易后缀回退（复数 s / 过去式 ed / 进行时 ing）
    low = word.lower()
    if low.endswith("s") and len(low) > 2 and low[:-1] in en_lex:
        return en_lex[low[:-1]] + "z"
    if low.endswith("ing") and len(low) > 4 and low[:-3] in en_lex:
        return en_lex[low[:-3]] + "ɪŋ"
    if low.endswith("ed") and len(low) > 3 and low[:-2] in en_lex:
        return en_lex[low[:-2]] + "d"
    return "".join(en_lex.get(ch.upper(), ch) for ch in low if ch.isalpha())


def convert_zh_bilingual_to_kokoro_ipa(
    text: str,
    *,
    data_dir: Path,
    model_path: Optional[Path] = None,
) -> str:
    """将中文或中英数字混排文本转换为 Kokoro 178-token 标准 IPA 音素串。"""
    zh_lex, max_wlen = get_kokoro_zh_lexicon(data_dir)
    if not zh_lex:
        raise RuntimeError(
            "当前 Kokoro 语音模型合成中文需要先下载约 2MB 的中文音素词典，请检查网络连接后重试。"
        )
    en_lex = load_kokoro_en_lexicon_from_gguf(model_path) if model_path and Path(model_path).is_file() else {}
    norm = normalize_zh_numbers(text)

    out: list[str] = []
    i = 0
    n = len(norm)
    while i < n:
        ch = norm[i]
        if ch in _ZH_PUNCT_TO_IPA:
            out.append(_ZH_PUNCT_TO_IPA[ch])
            i += 1
            continue
        if ch.isspace():
            if out and not out[-1].endswith(" "):
                out.append(" ")
            i += 1
            continue
        if ch in ";:,.!?—…“”()\"":
            out.append(ch + (" " if ch in ";:,.!?" else ""))
            i += 1
            continue
        m_en = _ASCII_WORD_RE.match(norm, i)
        if m_en:
            w_en = m_en.group(0)
            ipa_en = _english_word_to_ipa(w_en, en_lex)
            if ipa_en:
                out.append(ipa_en + " ")
            i = m_en.end()
            continue

        matched = False
        upper = min(max_wlen, n - i)
        for length in range(upper, 0, -1):
            sub = norm[i : i + length]
            ipa = zh_lex.get(sub)
            if ipa:
                out.append(ipa + " ")
                i += length
                matched = True
                break
        if not matched:
            i += 1

    res = re.sub(r"\s+", " ", "".join(out)).strip()
    return res


def split_kokoro_ipa_chunks(ipa_text: str, max_chars: int = 340) -> list[str]:
    """按句末或停顿标点将长 IPA 音素串切分为不超过 Kokoro 512 上下文窗口的安全分片。"""
    s = (ipa_text or "").strip()
    if not s:
        return []
    if len(s) <= max_chars:
        return [s]

    parts = re.split(r"(?<=[.!?;,])\s+", s)
    chunks: list[str] = []
    cur = ""
    for part in parts:
        p = part.strip()
        if not p:
            continue
        if len(p) > max_chars:
            # 极长无标点单句按空格词界二次切分；超长无空格词循环切片避免截断丢字
            words = p.split(" ")
            for w in words:
                if not w:
                    continue
                cand = f"{cur} {w}".strip() if cur else w
                if len(cand) <= max_chars:
                    cur = cand
                else:
                    if cur:
                        chunks.append(cur)
                        cur = ""
                    while len(w) > max_chars:
                        chunks.append(w[:max_chars])
                        w = w[max_chars:]
                    cur = w
            continue
        cand = f"{cur} {p}".strip() if cur else p
        if len(cand) <= max_chars:
            cur = cand
        else:
            if cur:
                chunks.append(cur)
            cur = p
    if cur:
        chunks.append(cur)
    return chunks


def pick_default_kokoro_voice(embedded_voices: list[str], *, prefer_zh: bool, prefer_ja: bool = False) -> str:
    """当用户未手动指定音色时，按输入文本的实际语种自动匹配最合适的 Kokoro 内嵌音色。"""
    voices = [str(v) for v in (embedded_voices or []) if str(v).strip()]
    vset = set(voices)
    if prefer_zh:
        for cand in ("zf_xiaoxiao", "zf_xiaobei", "zm_yunxi", "zf_xiaoni", "zf_xiaoyi"):
            if cand in vset:
                return cand
        z_any = next((v for v in voices if v.startswith(("zf_", "zm_"))), "")
        if z_any:
            return z_any
    if prefer_ja:
        for cand in ("jf_alpha", "jm_kumo"):
            if cand in vset:
                return cand
        j_any = next((v for v in voices if v.startswith(("jf_", "jm_"))), "")
        if j_any:
            return j_any
    if "af_heart" in vset:
        return "af_heart"
    return voices[0] if voices else ""


def concat_wav_files(wav_paths: list[Path], out_wav: Path, *, pause_ms: int = 160) -> None:
    """将多段同规格 PCM WAV 无缝拼接为一个 WAV 文件（句间自动留白自然停顿）。"""
    valid = [p for p in wav_paths if p.is_file() and p.stat().st_size > 128]
    if not valid:
        return
    if len(valid) == 1:
        if valid[0].resolve() != out_wav.resolve():
            out_wav.write_bytes(valid[0].read_bytes())
        return

    params = None
    frames_list: list[bytes] = []
    for idx, wp in enumerate(valid):
        with wave.open(str(wp), "rb") as wf:
            p = wf.getparams()
            if params is None:
                params = p
            raw = wf.readframes(wf.getnframes())
            frames_list.append(raw)
            if idx + 1 < len(valid) and pause_ms > 0:
                silence_samples = int(p.framerate * (pause_ms / 1000.0))
                frames_list.append(b"\x00" * (silence_samples * p.nchannels * p.sampwidth))

    if params is not None:
        with wave.open(str(out_wav), "wb") as out_wf:
            out_wf.setnchannels(params.nchannels)
            out_wf.setsampwidth(params.sampwidth)
            out_wf.setframerate(params.framerate)
            out_wf.writeframes(b"".join(frames_list))
