# -*- coding: utf-8 -*-
"""翻译服务模块。

采用多源高可用免费翻译链路（无需用户配置 API Key）：
1. 主引擎：Bing 网页大模型翻译接口（cn.bing.com / www.bing.com ttranslatev3，国内直连可用，带 12 分钟会话缓存）
2. 备用引擎：Google Translate GTX 接口（translate.googleapis.com，零鉴权秒级回退）
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx

from utils import logger


# 支持的语言列表
SUPPORTED_LANGUAGES: Dict[str, str] = {
    "zh-Hans": "简体中文",
    "zh-Hant": "繁体中文",
    "en": "英语",
    "ja": "日语",
    "ko": "韩语",
    "fr": "法语",
    "de": "德语",
    "es": "西班牙语",
    "it": "意大利语",
    "pt": "葡萄牙语",
    "ru": "俄语",
    "ar": "阿拉伯语",
    "th": "泰语",
    "vi": "越南语",
    "id": "印尼语",
    "ms": "马来语",
    "hi": "印地语",
    "nl": "荷兰语",
    "pl": "波兰语",
    "tr": "土耳其语",
}

_GOOGLE_LANG_MAP: Dict[str, str] = {
    "zh-Hans": "zh-CN",
    "zh-Hant": "zh-TW",
    "auto-detect": "auto",
    "": "auto",
}

_BING_LANG_MAP: Dict[str, str] = {
    "zh-CN": "zh-Hans",
    "zh-TW": "zh-Hant",
    "zh": "zh-Hans",
    "auto": "auto-detect",
    "": "auto-detect",
}

_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def resolve_smart_target_lang(text: str, configured_target: str = "zh-Hans", source_lang: str = "") -> str:
    """智能双向目标语种：当目标设为中文且识别出的原文已是纯中文（不含日文假名）时，自动互译为英文。"""
    tgt = (configured_target or "zh-Hans").strip()
    if source_lang.strip():
        return tgt
    if tgt not in ("zh-Hans", "zh-Hant", "zh", "zh-CN", "zh-TW"):
        return tgt
    cjk_cnt = 0
    kana_or_hangul = 0
    latin_or_other = 0
    for ch in text or "":
        cp = ord(ch)
        if (0x3040 <= cp <= 0x30FF) or (0xAC00 <= cp <= 0xD7AF):
            kana_or_hangul += 1
        elif (0x4E00 <= cp <= 0x9FFF) or (0x3400 <= cp <= 0x4DBF):
            cjk_cnt += 1
        elif ch.isalpha():
            latin_or_other += 1
    total_alpha = cjk_cnt + kana_or_hangul + latin_or_other
    if total_alpha > 0 and kana_or_hangul == 0 and (cjk_cnt / float(total_alpha)) >= 0.60:
        return "en"
    return tgt


class TranslateService:
    """多源高可用文本翻译服务（Bing Web LLM + Google GTX 自动故障切换）。"""

    # 进程级共享 Bing Web 会话缓存，避免每次快捷键触发都重新握手网页
    _bing_cache: Optional[Dict[str, Any]] = None
    _bing_cache_ts: float = 0.0
    _BING_TTL_SEC: float = 600.0

    def __init__(self) -> None:
        self._token_lock = asyncio.Lock()

    @classmethod
    def _clear_bing_cache(cls) -> None:
        cls._bing_cache = None
        cls._bing_cache_ts = 0.0

    async def _get_bing_web_session(self, *, force_refresh: bool = False) -> Optional[Dict[str, Any]]:
        async with self._token_lock:
            now = time.monotonic()
            if (
                not force_refresh
                and self.__class__._bing_cache is not None
                and (now - self.__class__._bing_cache_ts) < self._BING_TTL_SEC
            ):
                return self.__class__._bing_cache

            for entry_url in ("https://cn.bing.com/translator", "https://www.bing.com/translator"):
                try:
                    async with httpx.AsyncClient(
                        follow_redirects=True,
                        timeout=8.0,
                        headers={"User-Agent": _BROWSER_UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
                    ) as client:
                        resp = await client.get(entry_url)
                        if resp.status_code != 200:
                            continue
                        html = resp.text
                        ig_m = re.search(r'IG:"([^"]+)"', html)
                        prm_m = re.search(r'params_AbusePreventionHelper\s*=\s*\[(\d+),\s*"([^"]+)"', html)
                        if not (ig_m and prm_m):
                            continue
                        iid_m = re.search(r'data-iid="([^"]+)"', html)
                        session_info: Dict[str, Any] = {
                            "host": resp.url.host or "cn.bing.com",
                            "ig": ig_m.group(1),
                            "iid": iid_m.group(1) if iid_m else "translator.5024",
                            "key": prm_m.group(1),
                            "token": prm_m.group(2),
                            "cookies": dict(client.cookies),
                            "count": 1,
                        }
                        self.__class__._bing_cache = session_info
                        self.__class__._bing_cache_ts = time.monotonic()
                        return session_info
                except Exception as ex:
                    logger.debug(f"握手 Bing 翻译节点 {entry_url} 失败: {ex}")
            return None

    async def _translate_via_bing_web(
        self,
        text: str,
        target_lang: str,
        source_lang: str,
    ) -> Optional[str]:
        from_lang = _BING_LANG_MAP.get(source_lang, source_lang or "auto-detect")
        to_lang = _BING_LANG_MAP.get(target_lang, target_lang or "zh-Hans")

        for attempt in range(2):
            sess = await self._get_bing_web_session(force_refresh=(attempt > 0))
            if not sess:
                return None
            async with self._token_lock:
                req_idx = int(sess.get("count", 1))
                sess["count"] = req_idx + 1
            url = f"https://{sess['host']}/ttranslatev3"
            params = {
                "isVertical": "1",
                "IG": sess["ig"],
                "IID": f"{sess['iid']}.{req_idx}",
            }
            form_data = {
                "fromLang": from_lang,
                "text": text,
                "to": to_lang,
                "token": sess["token"],
                "key": sess["key"],
                "tryFetchingGenderDebiasedTranslations": "true",
            }
            headers = {
                "User-Agent": _BROWSER_UA,
                "Referer": f"https://{sess['host']}/translator",
                "Origin": f"https://{sess['host']}",
            }
            try:
                async with httpx.AsyncClient(
                    follow_redirects=True,
                    timeout=12.0,
                    cookies=sess.get("cookies"),
                    headers=headers,
                ) as client:
                    resp = await client.post(url, params=params, data=form_data)
                    if resp.status_code != 200:
                        self._clear_bing_cache()
                        continue
                    payload = resp.json()
                    if isinstance(payload, dict) and payload.get("statusCode"):
                        # token 过期 (如 statusCode=205)，刷新重试一次
                        self._clear_bing_cache()
                        continue
                    if isinstance(payload, list) and payload:
                        trans_list = payload[0].get("translations") or []
                        if trans_list and trans_list[0].get("text") is not None:
                            return str(trans_list[0]["text"])
            except Exception as ex:
                logger.debug(f"Bing 网页翻译请求异常 (attempt={attempt + 1}): {ex}")
                self._clear_bing_cache()
        return None

    async def _translate_via_google_gtx(
        self,
        text: str,
        target_lang: str,
        source_lang: str,
    ) -> Tuple[Optional[str], str]:
        sl = _GOOGLE_LANG_MAP.get(source_lang, source_lang or "auto")
        tl = _GOOGLE_LANG_MAP.get(target_lang, target_lang or "zh-CN")
        try:
            async with httpx.AsyncClient(
                timeout=12.0,
                headers={"User-Agent": _BROWSER_UA},
            ) as client:
                if len(text) > 1200:
                    resp = await client.post(
                        "https://translate.googleapis.com/translate_a/single",
                        params={
                            "client": "gtx",
                            "sl": sl,
                            "tl": tl,
                            "dt": "t",
                        },
                        data={"q": text},
                    )
                else:
                    resp = await client.get(
                        "https://translate.googleapis.com/translate_a/single",
                        params={
                            "client": "gtx",
                            "sl": sl,
                            "tl": tl,
                            "dt": "t",
                            "q": text,
                        },
                    )
                    if resp.status_code == 414:
                        resp = await client.post(
                            "https://translate.googleapis.com/translate_a/single",
                            params={
                                "client": "gtx",
                                "sl": sl,
                                "tl": tl,
                                "dt": "t",
                            },
                            data={"q": text},
                        )
                if resp.status_code != 200:
                    return None, f"HTTP {resp.status_code}"
                data = resp.json()
                if isinstance(data, list) and data and isinstance(data[0], list):
                    pieces = [str(seg[0]) for seg in data[0] if isinstance(seg, list) and seg and seg[0] is not None]
                    if pieces:
                        return "".join(pieces), ""
                return None, "响应格式异常"
        except httpx.TimeoutException:
            return None, "请求超时"
        except Exception as ex:
            return None, str(ex)

    async def translate(
        self,
        text: str,
        target_lang: str = "zh-Hans",
        source_lang: str = "",
    ) -> Dict[str, Any]:
        """翻译文本（异步，自动故障切换）。"""
        if not text or not text.strip():
            return {
                "code": 200,
                "message": "success",
                "data": {"text": ""},
            }

        # 1. 优先使用 Bing Web 大模型翻译（国内直连稳定、上下文自然）
        bing_out = await self._translate_via_bing_web(text, target_lang=target_lang, source_lang=source_lang)
        if bing_out is not None and bing_out.strip():
            return {
                "code": 200,
                "message": "success",
                "data": {"text": bing_out, "engine": "bing"},
            }

        # 2. 自动回退 Google GTX 免鉴权接口
        gtx_out, gtx_err = await self._translate_via_google_gtx(text, target_lang=target_lang, source_lang=source_lang)
        if gtx_out is not None and gtx_out.strip():
            return {
                "code": 200,
                "message": "success",
                "data": {"text": gtx_out, "engine": "google"},
            }

        logger.error(f"多源翻译均失败: {gtx_err or '网络不可达'}")
        return {
            "code": 503,
            "message": gtx_err or "翻译服务暂时不可用，请检查网络连接",
            "data": {"text": text},
        }

    async def translate_batch(
        self,
        texts: List[str],
        target_lang: str = "zh-Hans",
        source_lang: str = "",
        progress_callback=None,
    ) -> List[str]:
        """批量翻译文本列表（优先单次合并整段上下文极速翻译，行数不一致时自动逐条回退）。"""
        total = len(texts)
        if total == 0:
            return []

        # 单行无换行符的短句列表（如 OCR 逐框文本 / 字幕行）：合并为单次请求大幅提速并保持上下文一致
        non_empty_indices = [i for i, t in enumerate(texts) if t and str(t).strip()]
        if not non_empty_indices:
            return ["" for _ in texts]

        can_join_once = (
            1 < len(non_empty_indices) <= 60
            and all("\n" not in str(texts[i]) for i in non_empty_indices)
            and sum(len(str(texts[i])) for i in non_empty_indices) <= 3600
        )
        if can_join_once:
            joined_src = "\n".join(str(texts[i]).strip() for i in non_empty_indices)
            merged_res = await self.translate(joined_src, target_lang=target_lang, source_lang=source_lang)
            if merged_res.get("code") == 200:
                merged_txt = str((merged_res.get("data") or {}).get("text") or "")
                split_lines = [ln.strip() for ln in merged_txt.splitlines() if ln.strip()]
                if len(split_lines) == len(non_empty_indices):
                    out = list(texts)
                    for idx_pos, orig_idx in enumerate(non_empty_indices):
                        out[orig_idx] = split_lines[idx_pos]
                    if progress_callback:
                        progress_callback(total, total)
                    return out

        results: List[str] = []
        failed_count = 0
        last_err = ""
        for i, item in enumerate(texts):
            item_s = str(item)
            if not item_s.strip():
                results.append(item_s)
            else:
                res = await self.translate(item_s, target_lang=target_lang, source_lang=source_lang)
                if res.get("code") == 200:
                    results.append(str((res.get("data") or {}).get("text") or item_s))
                else:
                    failed_count += 1
                    last_err = str(res.get("message") or "翻译失败")
                    results.append(item_s)
            if progress_callback:
                progress_callback(i + 1, total)
            if i < total - 1:
                await asyncio.sleep(0.04)
        if failed_count and failed_count == len(non_empty_indices):
            raise RuntimeError(f"批量翻译全部失败 ({failed_count}/{len(non_empty_indices)}): {last_err}")
        if failed_count:
            logger.warning(f"批量翻译部分失败 ({failed_count}/{len(non_empty_indices)}): {last_err}")
        return results

    @staticmethod
    def get_supported_languages() -> Dict[str, str]:
        """获取支持的语言列表。"""
        return SUPPORTED_LANGUAGES.copy()
