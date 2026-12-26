# -*- coding: utf-8 -*-
"""智能发票 / 票据字段提取、去重与 Excel/CSV 导出服务（纯 Python，零额外依赖）。

支持类型：
- 增值税电子/纸质专用发票、普通发票、全电发票（数电票）
- 铁路电子客票 / 火车票
- 网约车行程报销单 / 出租车票据
- 通用机打发票 / 收据
"""

from __future__ import annotations

import csv
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from utils.logger import logger


IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}

_CN_DIGITS = {
    "零": 0, "〇": 0,
    "壹": 1, "一": 1,
    "贰": 2, "貳": 2, "二": 2, "两": 2,
    "叁": 3, "參": 3, "三": 3,
    "肆": 4, "四": 4,
    "伍": 5, "五": 5,
    "陆": 6, "陸": 6, "六": 6,
    "柒": 7, "七": 7,
    "捌": 8, "八": 8,
    "玖": 9, "九": 9,
}
_CN_SMALL_UNITS = {"拾": 10, "十": 10, "佰": 100, "百": 100, "仟": 1000, "千": 1000}


@dataclass
class InvoiceRecord:
    """单张发票/票据的结构化提取结果。"""

    file_path: str = ""
    file_name: str = ""
    invoice_type: str = ""
    invoice_code: str = ""
    invoice_number: str = ""
    issue_date: str = ""
    buyer_name: str = ""
    buyer_tax_id: str = ""
    seller_name: str = ""
    seller_tax_id: str = ""
    amount_without_tax: Optional[float] = None
    tax_amount: Optional[float] = None
    total_amount: Optional[float] = None
    check_code: str = ""
    remarks: str = ""
    raw_text: str = ""
    confidence: float = 0.0
    warnings: List[str] = field(default_factory=list)
    is_duplicate: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _cn_section_to_int(text: str) -> int:
    total = 0
    num = 0
    for ch in text:
        if ch in _CN_DIGITS:
            num = _CN_DIGITS[ch]
        elif ch in _CN_SMALL_UNITS:
            unit = _CN_SMALL_UNITS[ch]
            if num == 0:
                num = 1
            total += num * unit
            num = 0
    return total + num


def parse_chinese_amount(text: str) -> Optional[float]:
    """解析中文大写金额（如 `壹万贰仟叁佰肆拾伍元陆角柒分` / `伍佰元整`）为浮点数。"""
    if not text:
        return None
    s = re.sub(r"[\s⊗⊕￥¥,，]", "", str(text))
    s = s.replace("圆", "元").replace("整", "").replace("正", "")
    if not s or not any(ch in _CN_DIGITS or ch in "元角分拾佰仟万亿" for ch in s):
        return None

    m = re.search(
        r"([零〇壹贰貳叁參肆伍陆陸柒捌玖拾佰仟万亿一二两三四五六七八九十百千]+元"
        r"(?:[零〇壹贰貳叁參肆伍陆陸柒捌玖]角)?(?:[零〇壹贰貳叁參肆伍陆陸柒捌玖]分)?|"
        r"[零〇壹贰貳叁參肆伍陆陸柒捌玖拾佰仟万亿]+(?:元)?[零〇壹贰貳叁參肆伍陆陸柒捌玖][角分])",
        s,
    )
    if not m:
        return None
    expr = m.group(1)

    if "元" in expr:
        int_part, frac_part = expr.split("元", 1)
    else:
        int_part, frac_part = "", expr

    total_int = 0
    if int_part:
        if "亿" in int_part:
            yi_part, int_part = int_part.split("亿", 1)
            total_int += _cn_section_to_int(yi_part) * 100_000_000
        if "万" in int_part:
            wan_part, int_part = int_part.split("万", 1)
            total_int += _cn_section_to_int(wan_part) * 10_000
        total_int += _cn_section_to_int(int_part)

    jiao = 0
    fen = 0
    mj = re.search(r"([零〇壹贰貳叁參肆伍陆陸柒捌玖一二两三四五六七八九])角", frac_part)
    if mj:
        jiao = _CN_DIGITS.get(mj.group(1), 0)
    mf = re.search(r"([零〇壹贰貳叁參肆伍陆陸柒捌玖一二两三四五六七八九])分", frac_part)
    if mf:
        fen = _CN_DIGITS.get(mf.group(1), 0)

    val = round(total_int + jiao * 0.1 + fen * 0.01, 2)
    return val if val >= 0 else None


def _to_float(raw: str) -> Optional[float]:
    if not raw:
        return None
    cleaned = re.sub(r"[,\s￥¥元RMB]", "", str(raw))
    try:
        return round(float(cleaned), 2)
    except ValueError:
        return None


def _normalize_date(raw: str) -> str:
    m = re.search(r"(20\d{2})\s*[年\-/.]\s*(\d{1,2})\s*[月\-/.]\s*(\d{1,2})\s*日?", raw or "")
    if not m:
        return ""
    return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"


def _detect_invoice_type(text: str) -> str:
    t = text or ""
    if "电子发票" in t and "专用发票" in t:
        return "电子发票（增值税专用发票）"
    if "增值税专用发票" in t:
        return "增值税专用发票"
    if "增值税电子普通发票" in t:
        return "增值税电子普通发票"
    if "电子发票" in t and "普通发票" in t:
        return "电子发票（普通发票）"
    if "增值税普通发票" in t:
        return "增值税普通发票"
    if "电子发票" in t and re.search(r"20\d{18}|24\d{18}|25\d{18}|26\d{18}", t):
        return "全电发票"
    if any(k in t for k in ("铁路电子客票", "二等座", "一等座", "硬卧", "软卧", "列车")):
        return "火车票/铁路电子客票"
    if any(k in t for k in ("行程报销单", "网约车", "滴滴出行", "高德打车", "快车", "专车", "出租车")):
        return "出行/打车报销单"
    if any(k in t for k in ("通用机打发票", "通用定额发票")):
        return "通用发票"
    if any(k in t for k in ("收据", "小票", "实付", "支付金额", "Receipt", "RECEIPT")):
        return "通用收据"
    return "未识别票据"


def _clean_party_name(raw: str) -> str:
    s = re.sub(r"^(?:名称|名\s*称|抬头|购方|销方)[:：\s]*", "", (raw or "").strip())
    s = re.sub(r"\s*(?:纳税人识别号|统一社会信用代码|税号|地址|开户行|销|购).*$", "", s).strip()
    return s.strip(" ：:;；,，")


def _extract_tax_ids(text: str) -> List[str]:
    # 排除 20 位纯数字发票号码，优先匹配含字母或标准 18/15 位统一社会信用代码
    candidates = re.findall(r"(?<![A-Z0-9])([0-9A-HJ-NPQRTUWXY]{15}|[0-9A-HJ-NPQRTUWXY]{18}|[0-9A-HJ-NPQRTUWXY]{20})(?![A-Z0-9])", text.upper())
    results: List[str] = []
    for cand in candidates:
        # 20 位纯数字通常是全电发票号或校验码，不当作税号
        if len(cand) == 20 and cand.isdigit():
            continue
        if len(cand) == 18 and re.match(r"^(20\d{16}|1\d{17})$", cand):
            continue
        if cand not in results:
            results.append(cand)
    return results


def parse_invoice_text(raw_text: str, file_path: str = "") -> InvoiceRecord:
    """从发票/票据原始文本中提取结构化字段并做中文大写金额与税额交叉校验。"""
    text = (raw_text or "").replace("\r\n", "\n").replace("\r", "\n")
    norm_text = re.sub(r"[ \t]+", " ", text)
    p = Path(file_path) if file_path else None
    rec = InvoiceRecord(
        file_path=str(file_path or ""),
        file_name=p.name if p else "",
        raw_text=text,
    )

    if not text.strip():
        rec.invoice_type = "未识别票据"
        rec.warnings.append("文本为空，可能需要启用 OCR")
        return rec

    rec.invoice_type = _detect_invoice_type(norm_text)

    # 1. 发票代码 & 发票号码
    m_code = re.search(r"发票代码[:：\s]*(\d{10,12})", norm_text)
    if m_code:
        rec.invoice_code = m_code.group(1)

    m_num = re.search(r"发票号码[:：\s]*(\d{8,22})", norm_text)
    if m_num:
        rec.invoice_number = m_num.group(1)
        if len(rec.invoice_number) not in (8, 20):
            rec.warnings.append(f"发票号码位数非标准 ({len(rec.invoice_number)} 位)，请人工复核")
    else:
        m_elec = re.search(r"(?<!\d)(2[3-9]\d{18})(?!\d)", norm_text)
        if m_elec:
            rec.invoice_number = m_elec.group(1)
        elif "火车票" in rec.invoice_type:
            m_ticket = re.search(r"(?:票号|客票号)[:：\s]*([A-Z0-9]{6,22})", norm_text, re.I)
            if m_ticket:
                rec.invoice_number = m_ticket.group(1)

    # 2. 开票日期
    m_date = re.search(r"(?:开票日期|日期|乘车日期|行程日期)[:：\s]*(20\d{2}\s*[年\-/.]\s*\d{1,2}\s*[月\-/.]\s*\d{1,2}\s*日?)", norm_text)
    if m_date:
        rec.issue_date = _normalize_date(m_date.group(1))
    else:
        rec.issue_date = _normalize_date(norm_text)

    # 3. 校验码
    m_chk = re.search(r"校验码[:：\s]*([\d\s]{6,26})", norm_text)
    if m_chk:
        rec.check_code = re.sub(r"\s+", "", m_chk.group(1))

    # 4. 购买方 / 销售方名称与税号
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    buyer_names = re.findall(r"(?:购买方|购\s*买\s*方|付款方)[^\n]{0,20}?名\s*称[:：\s]*([^\n]+)", text)
    seller_names = re.findall(r"(?:销售方|销\s*售\s*方|收款方)[^\n]{0,20}?名\s*称[:：\s]*([^\n]+)", text)
    generic_names = re.findall(r"(?<!\w)名\s*称[:：\s]*([^\n]+)", text)

    if buyer_names:
        rec.buyer_name = _clean_party_name(buyer_names[0])
    if seller_names:
        rec.seller_name = _clean_party_name(seller_names[0])
    if not rec.buyer_name and len(generic_names) >= 1:
        rec.buyer_name = _clean_party_name(generic_names[0])
    if not rec.seller_name and len(generic_names) >= 2:
        rec.seller_name = _clean_party_name(generic_names[1])

    # 处理「购买方信息」区块换行排版（常见全电票 pypdf 提取格式）
    if not rec.buyer_name or not rec.seller_name:
        for i, ln in enumerate(lines):
            if "购买方" in ln and not rec.buyer_name:
                for nxt in lines[i : i + 5]:
                    m_n = re.search(r"名\s*称[:：\s]*(.+)", nxt)
                    if m_n:
                        rec.buyer_name = _clean_party_name(m_n.group(1))
                        break
            if "销售方" in ln and not rec.seller_name:
                for nxt in lines[i : i + 5]:
                    m_n = re.search(r"名\s*称[:：\s]*(.+)", nxt)
                    if m_n:
                        rec.seller_name = _clean_party_name(m_n.group(1))
                        break

    # 火车票/打车单卖方回退
    if not rec.seller_name:
        if "火车票" in rec.invoice_type:
            rec.seller_name = "中国国家铁路集团有限公司"
        elif "网约车" in norm_text or "滴滴" in norm_text:
            rec.seller_name = "滴滴出行" if "滴滴" in norm_text else "网约车平台"

    tax_ids = _extract_tax_ids(norm_text)
    m_bt = re.search(r"(?:购买方|购方)[\s\S]{0,160}?(?:纳税人识别号|统一社会信用代码|税号)[:：\s]*([0-9A-Za-z]{15,20})", text)
    m_st = re.search(r"(?:销售方|销方)[\s\S]{0,160}?(?:纳税人识别号|统一社会信用代码|税号)[:：\s]*([0-9A-Za-z]{15,20})", text)
    if m_bt:
        rec.buyer_tax_id = m_bt.group(1).upper()
    if m_st:
        rec.seller_tax_id = m_st.group(1).upper()
    if not rec.buyer_tax_id and tax_ids:
        rec.buyer_tax_id = tax_ids[0]
    if not rec.seller_tax_id:
        for tid in tax_ids:
            if tid != rec.buyer_tax_id:
                rec.seller_tax_id = tid
                break

    # 5. 金额提取
    # 5a. 价税合计（小写）
    m_total = re.search(
        r"(?:价税合计[^\n]{0,30}?(?:小写|¥|￥)|(?:\(小写\)|（小写）))[:：\s]*[¥￥]?\s*([0-9,]+(?:\.\d{1,2})?)",
        norm_text,
    )
    if m_total:
        rec.total_amount = _to_float(m_total.group(1))

    if rec.total_amount is None:
        m_total_fb = re.search(
            r"(?:实付金额|应付总额|订单总额|合计金额|总计|票价|金额合计)[:：\s]*[¥￥]?\s*([0-9,]+(?:\.\d{1,2})?)",
            norm_text,
        )
        if m_total_fb:
            rec.total_amount = _to_float(m_total_fb.group(1))

    # 5b. 合 计（不含税金额 + 税额）
    m_sum_line = re.search(
        r"合\s*计[^\d¥￥\n]{0,12}[¥￥]?\s*([0-9,]+(?:\.\d{2}))\s+[¥￥]?\s*([0-9,]+(?:\.\d{2}))",
        norm_text,
    )
    if m_sum_line:
        rec.amount_without_tax = _to_float(m_sum_line.group(1))
        rec.tax_amount = _to_float(m_sum_line.group(2))
    else:
        m_net = re.search(r"(?:不含税金额|合\s*计金额)[:：\s]*[¥￥]?\s*([0-9,]+(?:\.\d{1,2})?)", norm_text)
        if m_net:
            rec.amount_without_tax = _to_float(m_net.group(1))
        m_tax = re.search(r"(?:税\s*额|增值税税额)[:：\s]*[¥￥]?\s*([0-9,]+(?:\.\d{1,2})?)", norm_text)
        if m_tax:
            rec.tax_amount = _to_float(m_tax.group(1))

    # 5c. 中文大写金额提取与交叉校验
    cn_total: Optional[float] = None
    m_cn_line = re.search(r"(?:价税合计|大写)[:：\s⊗⊕]*([零〇壹贰貳叁參肆伍陆陸柒捌玖拾佰仟万亿圆元角分整正\s]{2,40})", norm_text)
    if m_cn_line:
        cn_total = parse_chinese_amount(m_cn_line.group(1))
    if cn_total is None:
        cn_total = parse_chinese_amount(norm_text)

    if rec.total_amount is None and cn_total is not None:
        rec.total_amount = cn_total
    elif rec.total_amount is not None and cn_total is not None:
        if abs(rec.total_amount - cn_total) > 0.02:
            rec.warnings.append(
                f"大写金额 ({cn_total:.2f}) 与小写金额 ({rec.total_amount:.2f}) 不一致"
            )

    # 5d. 不含税 + 税额 交叉校验
    if rec.amount_without_tax is not None and rec.tax_amount is not None:
        calc_total = round(rec.amount_without_tax + rec.tax_amount, 2)
        if rec.total_amount is None:
            rec.total_amount = calc_total
        elif abs(calc_total - rec.total_amount) > 0.05:
            rec.warnings.append(
                f"不含税 ({rec.amount_without_tax:.2f}) + 税额 ({rec.tax_amount:.2f}) != 价税合计 ({rec.total_amount:.2f})"
            )
    elif rec.total_amount is not None and rec.amount_without_tax is not None and rec.tax_amount is None:
        diff = round(rec.total_amount - rec.amount_without_tax, 2)
        if diff >= 0:
            rec.tax_amount = diff

    # 6. 备注
    m_rmk = re.search(r"备\s*注[:：\s]*([^\n]{1,180})", text)
    if m_rmk:
        rec.remarks = m_rmk.group(1).strip()

    # 7. 置信度评分
    score = 0.0
    if rec.invoice_type and rec.invoice_type != "未识别票据":
        score += 0.12
    if rec.invoice_number:
        score += 0.22
    if rec.issue_date:
        score += 0.14
    if rec.buyer_name or rec.seller_name:
        score += 0.14
    if rec.buyer_tax_id or rec.seller_tax_id:
        score += 0.10
    if rec.total_amount is not None:
        score += 0.20
    if rec.amount_without_tax is not None and rec.tax_amount is not None:
        score += 0.08
    if rec.warnings:
        score = max(0.1, score - 0.08 * min(2, len(rec.warnings)))
    rec.confidence = round(min(1.0, score), 2)
    return rec


def _ocr_output_to_text(ocr_res: Any) -> str:
    """将 ocr_fn 输出（字符串或 [(quad, text, conf), ...]）整理为按行文本。"""
    if isinstance(ocr_res, str):
        return ocr_res
    if not ocr_res:
        return ""
    lines: List[Tuple[float, float, str]] = []
    for item in ocr_res:
        if isinstance(item, str):
            lines.append((float(len(lines)), 0.0, item))
        elif isinstance(item, (tuple, list)) and len(item) >= 2:
            quad, txt = item[0], str(item[1] or "").strip()
            if not txt:
                continue
            try:
                cy = sum(float(pt[1]) for pt in quad) / max(1, len(quad))
                x1 = min(float(pt[0]) for pt in quad)
            except Exception:
                cy, x1 = float(len(lines)), 0.0
            lines.append((cy, x1, txt))
    lines.sort(key=lambda t: (round(t[0] / 14.0), t[1]))
    # 同行合并
    merged: List[str] = []
    cur_band: Optional[int] = None
    cur_parts: List[str] = []
    for cy, _x1, txt in lines:
        band = int(round(cy / 14.0))
        if cur_band is None or abs(band - cur_band) <= 0:
            cur_band = band if cur_band is None else cur_band
            cur_parts.append(txt)
        else:
            merged.append(" ".join(cur_parts))
            cur_band = band
            cur_parts = [txt]
    if cur_parts:
        merged.append(" ".join(cur_parts))
    return "\n".join(merged)


def _display_width(text: str) -> int:
    w = 0
    for ch in str(text or ""):
        w += 2 if ord(ch) > 0x2E80 else 1
    return w


class InvoiceExtractorService:
    """发票/票据批量提取、查重与报表导出服务。"""

    def __init__(self, pdf_service: Any = None) -> None:
        self._pdf_service = pdf_service

    def _get_pdf_service(self):
        if self._pdf_service is None:
            from services.pdf_service import PdfService

            self._pdf_service = PdfService()
        return self._pdf_service

    def extract_from_file(
        self,
        path: Path | str,
        *,
        ocr_fn: Optional[Callable[[Any], Any]] = None,
        llm_refine_fn: Optional[Callable[[str, Dict[str, Any]], Dict[str, Any]]] = None,
        password: str = "",
    ) -> InvoiceRecord:
        """提取单个 PDF 或图片中的发票字段。"""
        p = Path(path)
        if not p.is_file():
            raise FileNotFoundError(f"发票文件不存在: {p}")

        raw_text = ""
        suffix = p.suffix.lower()
        warnings: List[str] = []

        if suffix == ".pdf":
            pdf_svc = self._get_pdf_service()
            try:
                extracted = pdf_svc.extract_text(p, password=password)
                raw_text = "\n".join(pg.get("text", "") for pg in extracted.get("pages", [])).strip()
            except Exception as exc:
                warnings.append(f"PDF 文本提取异常: {exc}")

            if len(raw_text) < 40 and callable(ocr_fn):
                try:
                    imgs = pdf_svc.render_pages_to_images(p, dpi=180, max_pages=5, password=password)
                    ocr_chunks = [_ocr_output_to_text(ocr_fn(im)) for im in imgs]
                    ocr_text = "\n".join(c for c in ocr_chunks if c.strip())
                    if len(ocr_text) > len(raw_text):
                        raw_text = ocr_text
                except Exception as exc:
                    warnings.append(f"PDF 扫描件 OCR 失败: {exc}")
            elif len(raw_text) < 40:
                warnings.append("PDF 文本稀疏，建议传入 ocr_fn 以识别扫描件")
        elif suffix in IMAGE_EXTENSIONS:
            if not callable(ocr_fn):
                warnings.append("图片发票需要提供 ocr_fn")
            else:
                from PIL import Image

                with Image.open(p) as im:
                    raw_text = _ocr_output_to_text(ocr_fn(im.convert("RGB")))
        else:
            raw_text = p.read_text(encoding="utf-8", errors="replace")

        rec = parse_invoice_text(raw_text, file_path=str(p))
        for w in warnings:
            if w not in rec.warnings:
                rec.warnings.append(w)

        if callable(llm_refine_fn) and raw_text.strip():
            try:
                refined = llm_refine_fn(raw_text, rec.to_dict())
                if isinstance(refined, dict):
                    str_fields = (
                        "invoice_type", "invoice_code", "invoice_number", "issue_date",
                        "buyer_name", "buyer_tax_id", "seller_name", "seller_tax_id",
                        "check_code", "remarks",
                    )
                    num_fields = ("amount_without_tax", "tax_amount", "total_amount")
                    for f_name in str_fields:
                        val = refined.get(f_name)
                        if isinstance(val, str) and val.strip():
                            setattr(rec, f_name, val.strip())
                    for f_name in num_fields:
                        val = refined.get(f_name)
                        if val is not None and val != "":
                            parsed = _to_float(str(val))
                            if parsed is not None:
                                setattr(rec, f_name, parsed)
                    rec.confidence = max(rec.confidence, 0.85)
            except Exception as exc:
                logger.debug(f"LLM 发票字段精修失败，保留正则结果: {exc}")
                rec.warnings.append(f"LLM 精修未生效: {exc}")

        return rec

    def mark_duplicates(self, records: Sequence[InvoiceRecord]) -> int:
        """对一批发票记录进行重复检测并原地标记 `is_duplicate`，返回重复条数。"""
        seen: Dict[Tuple[str, ...], str] = {}
        dup_count = 0
        for rec in records:
            rec.is_duplicate = False
            key: Optional[Tuple[str, ...]] = None
            inv_num = (rec.invoice_number or "").strip()
            inv_code = (rec.invoice_code or "").strip()
            if inv_num:
                key = ("NUM", inv_code, inv_num)
            elif rec.issue_date and rec.seller_name and rec.total_amount is not None:
                key = ("FALLBACK", rec.issue_date, rec.seller_name.strip(), f"{rec.total_amount:.2f}")

            if key is None:
                continue
            if key in seen:
                rec.is_duplicate = True
                dup_count += 1
                msg = f"疑似重复发票（与 {seen[key]} 重复）"
                if msg not in rec.warnings:
                    rec.warnings.append(msg)
            else:
                seen[key] = rec.file_name or rec.file_path
        return dup_count

    def extract_batch(
        self,
        paths: Sequence[Path | str],
        *,
        ocr_fn: Optional[Callable[[Any], Any]] = None,
        llm_refine_fn: Optional[Callable[[str, Dict[str, Any]], Dict[str, Any]]] = None,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> List[InvoiceRecord]:
        """批量提取发票并自动执行重复票据检测。"""
        records: List[InvoiceRecord] = []
        total = len(paths)
        for idx, path in enumerate(paths, start=1):
            p = Path(path)
            if callable(progress_callback):
                progress_callback(idx - 1, total, f"正在解析 ({idx}/{total}): {p.name}")
            try:
                rec = self.extract_from_file(p, ocr_fn=ocr_fn, llm_refine_fn=llm_refine_fn)
            except Exception as exc:
                rec = InvoiceRecord(
                    file_path=str(p),
                    file_name=p.name,
                    invoice_type="解析失败",
                    warnings=[str(exc)],
                    confidence=0.0,
                )
            records.append(rec)
        self.mark_duplicates(records)
        if callable(progress_callback):
            progress_callback(total, total, f"完成，共处理 {total} 份票据")
        return records

    def export_to_excel(self, records: Sequence[InvoiceRecord], output_path: Path | str) -> Path:
        """导出带样式的 openpyxl 工作簿（含汇总 Sheet、合计公式、重复高亮、原始文本 Sheet）。"""
        import openpyxl
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        from openpyxl.utils import get_column_letter

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "发票汇总"

        headers = [
            "文件名",
            "票据类型",
            "发票代码",
            "发票号码",
            "开票日期",
            "购买方名称",
            "购买方税号",
            "销售方名称",
            "销售方税号",
            "不含税金额",
            "税额",
            "价税合计",
            "校验码",
            "重复状态",
            "置信度",
            "备注",
            "提示/警告",
        ]

        header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
        header_font = Font(color="FFFFFF", bold=True, size=11)
        dup_fill = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
        warn_fill = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
        sum_fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
        dup_font = Font(color="B91C1C", bold=True)
        thin_side = Side(style="thin", color="CBD5E1")
        border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

        ws.append(headers)
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = border
        ws.row_dimensions[1].height = 28

        def _escape_formula(val: Any) -> Any:
            if isinstance(val, str) and val and val[0] in ("=", "+", "-", "@", "\t", "\r"):
                return "'" + val
            return val

        for row_idx, rec in enumerate(records, start=2):
            row_vals = [
                _escape_formula(rec.file_name),
                _escape_formula(rec.invoice_type),
                _escape_formula(rec.invoice_code),
                _escape_formula(rec.invoice_number),
                _escape_formula(rec.issue_date),
                _escape_formula(rec.buyer_name),
                _escape_formula(rec.buyer_tax_id),
                _escape_formula(rec.seller_name),
                _escape_formula(rec.seller_tax_id),
                rec.amount_without_tax,
                rec.tax_amount,
                rec.total_amount,
                _escape_formula(rec.check_code),
                "重复" if rec.is_duplicate else "正常",
                rec.confidence,
                _escape_formula(rec.remarks),
                _escape_formula("; ".join(rec.warnings)),
            ]
            ws.append(row_vals)
            row_fill = dup_fill if rec.is_duplicate else (warn_fill if rec.warnings else None)
            for col_idx in range(1, len(headers) + 1):
                cell = ws.cell(row=row_idx, column=col_idx)
                cell.border = border
                if row_fill is not None:
                    cell.fill = row_fill
                if col_idx in (10, 11, 12):
                    cell.number_format = "#,##0.00"
                    cell.alignment = Alignment(horizontal="right", vertical="center")
                elif col_idx == 15:
                    cell.number_format = "0%"
                    cell.alignment = Alignment(horizontal="center", vertical="center")
                elif col_idx == 14:
                    cell.alignment = Alignment(horizontal="center", vertical="center")
                    if rec.is_duplicate:
                        cell.font = dup_font
                else:
                    cell.alignment = Alignment(vertical="center", wrap_text=col_idx >= 16)

        # 汇总行（SUM 公式）
        sum_row_idx = len(records) + 2
        last_data_row = max(2, len(records) + 1)
        ws.cell(row=sum_row_idx, column=1, value=f"合计（共 {len(records)} 张）")
        if records:
            ws.cell(row=sum_row_idx, column=10, value=f"=SUM(J2:J{last_data_row})")
            ws.cell(row=sum_row_idx, column=11, value=f"=SUM(K2:K{last_data_row})")
            ws.cell(row=sum_row_idx, column=12, value=f"=SUM(L2:L{last_data_row})")
        else:
            ws.cell(row=sum_row_idx, column=10, value=0)
            ws.cell(row=sum_row_idx, column=11, value=0)
            ws.cell(row=sum_row_idx, column=12, value=0)
        dup_total = sum(1 for r in records if r.is_duplicate)
        ws.cell(row=sum_row_idx, column=14, value=f"重复 {dup_total}")
        for col_idx in range(1, len(headers) + 1):
            c = ws.cell(row=sum_row_idx, column=col_idx)
            c.fill = sum_fill
            c.font = Font(bold=True, size=11)
            c.border = border
            if col_idx in (10, 11, 12):
                c.number_format = "#,##0.00"
                c.alignment = Alignment(horizontal="right", vertical="center")
            elif col_idx == 14:
                c.alignment = Alignment(horizontal="center", vertical="center")

        # 冻结首行 & 开启自动筛选
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(1, len(records) + 1)}"

        # 自动列宽（兼容中文双字节宽度）
        for col_idx in range(1, len(headers) + 1):
            col_letter = get_column_letter(col_idx)
            max_w = _display_width(headers[col_idx - 1])
            for r_idx in range(2, sum_row_idx + 1):
                val = ws.cell(row=r_idx, column=col_idx).value
                if val is None or (isinstance(val, str) and val.startswith("=")):
                    continue
                first_line = str(val).split("\n", 1)[0]
                max_w = max(max_w, _display_width(first_line))
            ws.column_dimensions[col_letter].width = max(10, min(42, max_w + 4))

        # Sheet 2: 原始文本
        ws_raw = wb.create_sheet(title="原始文本")
        raw_headers = ["文件名", "发票号码", "置信度", "重复状态", "警告", "原始文本"]
        ws_raw.append(raw_headers)
        for col_idx in range(1, len(raw_headers) + 1):
            cell = ws_raw.cell(row=1, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center")
            cell.border = border
        for row_idx, rec in enumerate(records, start=2):
            ws_raw.append([
                _escape_formula(rec.file_name),
                _escape_formula(rec.invoice_number),
                rec.confidence,
                "重复" if rec.is_duplicate else "正常",
                _escape_formula("; ".join(rec.warnings)),
                _escape_formula((rec.raw_text or "")[:32000]),
            ])
            for col_idx in range(1, len(raw_headers) + 1):
                c = ws_raw.cell(row=row_idx, column=col_idx)
                c.border = border
                c.alignment = Alignment(vertical="top", wrap_text=(col_idx >= 5))
        ws_raw.freeze_panes = "A2"
        ws_raw.column_dimensions["A"].width = 26
        ws_raw.column_dimensions["B"].width = 24
        ws_raw.column_dimensions["C"].width = 10
        ws_raw.column_dimensions["D"].width = 10
        ws_raw.column_dimensions["E"].width = 30
        ws_raw.column_dimensions["F"].width = 80

        out_p = Path(output_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        wb.save(out_p)
        return out_p

    def export_to_csv(self, records: Sequence[InvoiceRecord], output_path: Path | str) -> Path:
        """导出 UTF-8 BOM 编码的 CSV（Excel 直接双击打开中文不乱码）。"""
        out_p = Path(output_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        headers = [
            "文件名",
            "票据类型",
            "发票代码",
            "发票号码",
            "开票日期",
            "购买方名称",
            "购买方税号",
            "销售方名称",
            "销售方税号",
            "不含税金额",
            "税额",
            "价税合计",
            "校验码",
            "重复状态",
            "置信度",
            "备注",
            "提示/警告",
        ]
        def _csv_safe(val: Any) -> Any:
            if isinstance(val, str) and val and val[0] in ("=", "+", "-", "@", "\t", "\r"):
                return "'" + val
            return val

        with open(out_p, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(headers)
            for rec in records:
                writer.writerow([
                    _csv_safe(rec.file_name),
                    _csv_safe(rec.invoice_type),
                    _csv_safe(rec.invoice_code),
                    _csv_safe(rec.invoice_number),
                    _csv_safe(rec.issue_date),
                    _csv_safe(rec.buyer_name),
                    _csv_safe(rec.buyer_tax_id),
                    _csv_safe(rec.seller_name),
                    _csv_safe(rec.seller_tax_id),
                    "" if rec.amount_without_tax is None else f"{rec.amount_without_tax:.2f}",
                    "" if rec.tax_amount is None else f"{rec.tax_amount:.2f}",
                    "" if rec.total_amount is None else f"{rec.total_amount:.2f}",
                    _csv_safe(rec.check_code),
                    "重复" if rec.is_duplicate else "正常",
                    f"{rec.confidence:.2f}",
                    _csv_safe(rec.remarks),
                    _csv_safe("; ".join(rec.warnings)),
                ])
        return out_p
