"""桌面联网问答的查询恢复、来源匹配与软件版本核验。"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

from ._compat import httpx


# 开关表示允许按需检索。先判断本轮是否需要外部信息，只有明确的复查指令可追溯历史。
_LEAD = r"(?:请|麻烦|帮我|给我|帮忙|你|去|再|重新|赶紧|快|继续|能否|能不能|\s)*"
_PREFIX = re.compile(
    r"^" + _LEAD + r"(?:(?:联网|上网|在网上|网上|在线|全网)\s*)?"
    r"(?:搜索|检索|查询|查找|搜搜|找找|查查|核实|搜|查(?!看|阅|重)|找(?:一找|一下|下|(?=\s*[a-z0-9])))"
    r"(?:一下|一遍|一查|一搜|下)?\s*[:：]?\s*"
    r"|^(?:please\s+)?(?:search(?:\s+(?:the\s+)?web)?(?:\s+for)?|look\s+up|google)\s+", re.I,
)
_FOLLOW = re.compile(
    _LEAD + r"(?:联网|上网|在网上|网上)?(?:查找|查询|搜索|检索|搜搜|查查|找找|查|找|搜|核实)"
    r"(?:一下|一遍|一次|下|一查|一找|一搜)?[啊呀吧呢嘛呗]*"
    r"|(?:你)?(?:确定|确认)?(?:你)?(?:找|查|搜)(?:对|准|到|错)(?:了)?(?:吗|么|没|没有)"
    r"|(?:再|重新|继续)(?:核实|验证|确认)(?:一下|一遍)?"
    r"|(?:search|look it up|check) again", re.I,
)
_DECLINE = re.compile(
    r"(?:别|不要|不用|无需|禁止|不必|不需要|不想|停止|关闭|取消)(?:再|去|用|帮我|进行|使用|\s)*"
    r"(?:联网|上网|查|搜|检索|网搜)|只用本地|仅用本地|离线回答"
    r"|\b(?:do not|don't|no|without)\s+(?:(?:use|using|the|web)\s+)*(?:search|brows|internet|look up|web)", re.I,
)
_FRESH = re.compile(
    r"最新(?:的)?(?:稳定|正式|测试)?(?:版本?|发布|消息|新闻|动态|进展|公告|价格|报价|排名|行情|政策|数据|资讯)"
    r"|(?:今天|明天|后天|昨天|今日|昨日|本周|当前|目前|现在|实时|最近|最新).{0,14}"
    r"(?:天气|气温|下雨|降雨|空气质量|汇率|股价|油价|金价|价格|报价|行情|比分|赛程|新闻|热搜|票价|路况)"
    r"|(?:天气|天气预报|天气怎么样|气温多少|汇率是多少|股价多少|多少钱一克)$"
    r"|\b(?:latest (?:version|release|news|price|updates?)|current (?:weather|price|exchange rate)|weather (?:today|tomorrow))\b",
    re.I,
)
_LOCAL_TASK = re.compile(
    r"本地文件|本机|当前目录|工作目录|工作区|文件夹|这个项目|这个仓库|我的电脑|我的文件|上传的|附件|聊天记录"
    r"|(?:写|编写|生成|修改|调试).{0,16}(?:代码|脚本|程序|函数|工具)|^(?:翻译|改写|润色|总结|解释一下)"
)
_TRIM = " \t\r\n？?。、！!，,~…"
_LOCAL = re.compile(r"(?i)(?:(?<![a-z])[a-z]:[\\/]|/(?:home|users|tmp|var)/|\blocalhost(?::\d+)?\b|\b127\.\d+\.\d+\.\d+\b|\b(?:token|password|api_key|secret)\s*[:=])")
_PACKAGE = r"[a-zA-Z][a-zA-Z0-9_.-]{0,80}"
_RELEASE = re.compile(
    rf"(?:(?P<registry>pypi|python\s*包)\s*)?(?P<name>{_PACKAGE}(?:/{_PACKAGE})?)"
    r"\s*(?:框架|库|包)?\s*(?:的|现在|目前|当前)?\s*(?:最新(?:的)?(?:稳定|正式)?版(?:本|号|本号)?|latest(?: stable)? (?:version|release))"
    r"\s*(?:(?:是|为|到|多少|哪个|什么|版本|了|啊|呢|吗|几|号|呀|发布|了吗|[？?。!！])*)", re.I,
)
# 未明确指名 PyPI 时，只查询已知属于 Python 生态的项目，避免同名包被当成其他软件。
_PYTHON_PROJECTS = frozenset({
    "flet", "fastapi", "django", "flask", "requests", "numpy", "pandas", "pillow",
    "pydantic", "httpx", "pytest", "scipy", "torch", "uv", "pip", "streamlit", "gradio",
})


def _search_topic(msg: dict[str, Any]) -> str:
    raw = str(msg.get("content") or "").strip(_TRIM)
    if not raw or _DECLINE.search(raw) or _LOCAL.search(raw) or _LOCAL_TASK.search(raw):
        return ""
    explicit = _PREFIX.match(raw)
    if not explicit:
        if any(msg.get(k) for k in ("images", "videos", "audios", "docs")):
            return ""
        if re.match(r"^(?:我是说|我说的是|我指的是|你说的|你刚才|刚才的|上次的|这次的|你为什么)", raw):
            return ""
        if not _FRESH.search(raw) and not release_target(raw):
            return ""
    topic = raw[explicit.end():].strip(_TRIM) if explicit else raw
    if not any(ch.isalnum() for ch in topic) or re.match(r"^(?:的|了|错了|到了|结果不对|(?:什么|怎么|为什么)$)", topic):
        return ""
    # 给中英文分词器明确的边界，防止只匹配“去”“找”等字。
    return re.sub(r"(?<=[A-Za-z0-9])(?=[\u4e00-\u9fff])|(?<=[\u4e00-\u9fff])(?=[A-Za-z0-9])", " ", topic)[:200]


def resolve_web_query(messages: list[dict[str, Any]]) -> str:
    """默认本地回答。指令“再查一下”只承接相邻检索，普通追问、纠正和标点不触发重搜。"""
    if not messages or messages[-1].get("role") != "user":
        return ""
    last = messages[-1]
    text = str(last.get("content") or "").strip(_TRIM)
    if not text or _DECLINE.search(text) or _LOCAL.search(text):
        return ""
    if not _FOLLOW.fullmatch(text):
        return _search_topic(last)
    if any(last.get(k) for k in ("images", "videos", "audios", "docs")):
        return ""

    for msg in reversed(messages[:-1]):
        if msg.get("role") == "assistant":
            # 仅取已发出的查询，绝不拼入助手的正文、推理或网页摘要。
            previous = str(msg.get("web_query") or "").strip()
            if previous and not _LOCAL.search(previous) and not _DECLINE.search(previous):
                return previous[:200]
        elif msg.get("role") == "user":
            raw = str(msg.get("content") or "").strip(_TRIM)
            if raw and _FOLLOW.fullmatch(raw):
                continue
            # 不跨过话题切换，也不把其他本地聊天交给搜索服务。
            return _search_topic(msg) if len(raw) <= 200 else ""
    return ""


def release_target(query: str) -> str:
    query = re.sub(r"^(?:https?://)?github\.com/", "", query.strip(), flags=re.I)
    match = _RELEASE.fullmatch(query)
    if not match:
        return ""
    name = match["name"].lower()
    if match["registry"] or "/" in name or name in _PYTHON_PROJECTS:
        return name
    return ""


def release_sources(target: str) -> list[dict[str, str]]:
    """版本号和发布日期直接来自发布元数据，只向固定的官方 API 域名发请求。"""
    sources = []
    repo = target if "/" in target else ""
    if not repo:
        try:
            response = httpx.get(f"https://pypi.org/pypi/{target}/json", timeout=4.0)
            response.raise_for_status()
            data = response.json()
            info = data["info"]
            version = str(info["version"])
            if not re.fullmatch(r"[0-9][A-Za-z0-9.+!-]{0,63}", version):
                return []
            date = next((f["upload_time_iso_8601"][:10] for f in data.get("urls", []) if f.get("upload_time_iso_8601")), "")
            sources.append({"provider": "PyPI", "version": version, "date": date,
                            "title": f"{target} {version} · PyPI", "url": f"https://pypi.org/project/{target}/{version}/",
                            "snippet": f"{target} {version} {date}"})
            urls = info.get("project_urls") or {}
            for label, url in urls.items():
                if label.lower() not in ("repository", "source", "source code", "github", "homepage"):
                    continue
                parsed = urlparse(str(url))
                if parsed.hostname == "github.com" and re.fullmatch(r"/[\w-][\w.-]*/[\w-][\w.-]*/?", parsed.path):
                    repo = parsed.path.strip("/").removesuffix(".git")
                    break
        except (httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError):
            return sources
    if repo:
        try:
            response = httpx.get(f"https://api.github.com/repos/{repo}/releases/latest", timeout=4.0)
            response.raise_for_status()
            data = response.json()
            version = str(data["tag_name"]).removeprefix("v")
            if not re.fullmatch(r"[0-9][A-Za-z0-9.+!-]{0,63}", version):
                return sources
            date = str(data.get("published_at") or "")[:10]
            sources.append({"provider": "GitHub", "version": version, "date": date,
                            "title": f"{repo} {version} · GitHub Releases",
                            "url": f"https://github.com/{repo}/releases/tag/{data['tag_name']}",
                            "snippet": f"{repo} {version} {date}"})
        except (httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError):
            pass
    return sources


def release_answer(query: str, sources: list[dict[str, str]]) -> str:
    target = release_target(query)
    if not target:
        return ""
    sources = [s for s in sources if s.get("provider") and s.get("version") and s.get("url")]
    if not sources:
        return f"未能从官方发布源核实 {target} 的最新版本，请稍后重试。"
    versions = {s["version"] for s in sources}
    refs = "、".join(f"[{s['provider']}]({s['url']})" for s in sources)
    if len(versions) == 1:
        date = sources[0].get("date")
        when = f"，发布于 {date}（UTC）" if date else ""
        return f"{target} 最新发布版本为 **{sources[0]['version']}**{when}。\n\n来源：{refs}"
    return "各发布源的版本号不同。\n\n" + "\n".join(
        f"- [{s['provider']}]({s['url']}) · **{s['version']}**" for s in sources
    )


def relevant_result(query: str, title: str, snippet: str, url: str) -> bool:
    if not url.startswith(("https://", "http://")) or not title:
        return False
    # 英文项目名必须在结果中出现；程序版本查询中的“最新”等通用词不能作为命中依据。
    haystack = f"{title} {snippet} {url}".casefold()
    names = [x for x in re.findall(r"[a-z][a-z0-9_+-]*", query.casefold())
             if len(x) > 1 and x not in {"the", "is", "what", "of", "for", "latest", "version", "release"}]
    if names:
        return any(re.search(r"(?<![a-z0-9])" + re.escape(name) + r"(?![a-z0-9])", haystack) for name in names)
    text = re.sub(r"最新|是什么|怎么|如何|有哪些|多少|的|吗|请问", " ", query)
    terms = re.findall(r"(?=([\u4e00-\u9fff]{2}))", text)
    return not terms or any(term in haystack for term in terms)
