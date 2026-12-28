"""从权威站点抓取粮油产业样例数据。

覆盖四类内容：
    政策法规 —— 国家粮食和物资储备局 政策文件栏
    农业经济 —— 国家统计局 年度统计公报
    行业年鉴 —— 中国统计年鉴 2023 农业章（说明文本与目录）
    全球情报 —— FAO 世界粮食形势 + 世界银行公开指标 API

设计要点：
    1. 原始字节归档到 samples/raw/，并计算 sha256 作为指纹；
    2. 结构化结果写入 samples/{category}/{id}.json，清洗后文本与元数据分离；
    3. 单个源失败不阻断整体流程，错误汇总进 manifest；
    4. 请求间隔 1 秒，避免对政府站点造成压力。

运行：
    python samples/fetch_samples.py
"""

import hashlib
import json
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent
RAW_DIR = BASE_DIR / "raw"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
REQUEST_INTERVAL_SECONDS = 1.0
REQUEST_TIMEOUT_SECONDS = 30

POLICY_LIST_URLS = [
    "https://www.lswz.gov.cn/html/zcfb/wenjian.shtml",
    "https://www.lswz.gov.cn/html/zcfb/index.shtml",
]
POLICY_LIMIT = 12
POLICY_ARTICLE_PATTERN = r"/html/zcfb/20\d{2}-\d{2}/\d{2}/content_\d+\.shtml"
BODY_START_MARKERS = ("第一条", "第一章")
BODY_PREFIX_MARKERS = ("（此件公开发布）", "此件公开发布")
BODY_TRIM_CHARS = 1500

ECON_SOURCES = [
    ("gb2023", "https://www.stats.gov.cn/sj/zxfb/202402/t20240228_1947915.html",
     "中华人民共和国2023年国民经济和社会发展统计公报"),
    ("gb2022", "https://www.stats.gov.cn/sj/zxfb/202302/t20230228_1919011.html",
     "中华人民共和国2022年国民经济和社会发展统计公报"),
]

YEARBOOK_SOURCES = [
    ("ndsj2023_agri_note", "https://www.stats.gov.cn/sj/ndsj/2023/html/sm12.htm",
     "中国统计年鉴2023 农业章 简要说明", "gb18030"),
    ("ndsj2023_catalog", "https://www.stats.gov.cn/sj/ndsj/2023/left.htm",
     "中国统计年鉴2023 目录", "gb18030"),
]

GLOBAL_SOURCES = [
    ("fao_wfs", "https://www.fao.org/worldfoodsituation/csdb/en/",
     "FAO World Food Situation - Cereal Supply and Demand Brief", "utf-8"),
    ("worldbank_chn_cereal", "https://api.worldbank.org/v2/country/CHN/indicator/"
     "AG.PRD.FOOD.XD?format=json&per_page=20",
     "World Bank: Cereal production index, China", "utf-8"),
]

CLAUSE_PATTERN = re.compile(r"第[一二三四五六七八九十百零〇0-9]{1,4}条")


def now_iso() -> str:
    """返回带时区的当前时间字符串。"""
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def http_get(url: str) -> bytes:
    """发起 GET 请求并返回原始字节。"""
    request = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/json,*/*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    })
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
        return response.read()


def decode_bytes(raw: bytes, preferred: str = "utf-8") -> str:
    """按首选编码解码，失败时依次尝试常见中文编码。"""
    for encoding in [preferred, "utf-8", "gb18030", "gb2312"]:
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="ignore")


def html_to_text(html: str) -> str:
    """去除脚本、样式与标签，压缩空白，保留段落边界。"""
    cleaned = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html)
    cleaned = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>", "\n", cleaned)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = cleaned.replace("&ensp;", " ").replace("&nbsp;", " ")
    cleaned = cleaned.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    cleaned = re.sub(r"[ \t\u00a0]+", " ", cleaned)
    cleaned = re.sub(r"\n\s*\n+", "\n", cleaned)
    return cleaned.strip()


def split_clauses(text: str) -> list:
    """按“第X条”切分条款，返回条款编号与正文。"""
    matches = list(CLAUSE_PATTERN.finditer(text))
    clauses = []
    for index, match in enumerate(matches):
        start = match.start()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        body = text[start:end].strip()
        if len(body) < 8:
            continue
        clause_no = match.group(0)
        clause_text = body[len(clause_no):].strip() if body.startswith(clause_no) else body
        clauses.append({
            "clause_no": clause_no,
            "clause_text": clause_text[:2000],
            "char_start": start,
            "char_end": end,
        })
    return clauses


def save_raw(category: str, name: str, raw: bytes, source_url: str) -> dict:
    """归档原始字节并返回指纹信息。"""
    target_dir = RAW_DIR / category
    target_dir.mkdir(parents=True, exist_ok=True)
    suffix = ".json" if source_url.endswith("format=json&per_page=20") or "/api/" in source_url else ".html"
    file_path = target_dir / f"{name}{suffix}"
    file_path.write_bytes(raw)
    return {
        "raw_file": str(file_path.relative_to(BASE_DIR)).replace("\\", "/"),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "bytes": len(raw),
    }


def build_record(category: str, item_id: str, title: str, source_url: str,
                 raw: bytes, text: str, extra: dict) -> dict:
    """组装单条样例记录。"""
    fingerprint = save_raw(category, item_id, raw, source_url)
    record = {
        "id": item_id,
        "category": category,
        "title": title,
        "source_url": source_url,
        "fetched_at": now_iso(),
        "content": text[:12000],
        "char_count": len(text),
        **fingerprint,
        **extra,
    }
    output_dir = BASE_DIR / category
    output_dir.mkdir(parents=True, exist_ok=True)
    output_file = output_dir / f"{item_id}.json"
    output_file.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "id": item_id,
        "category": category,
        "title": title,
        "source_url": source_url,
        "file": str(output_file.relative_to(BASE_DIR)).replace("\\", "/"),
        "sha256": fingerprint["sha256"],
        "char_count": len(text),
    }


def extract_body_paragraphs(html: str) -> str:
    """按段落提取正文，过滤导航、页脚与版权声明。"""
    noise_markers = (
        "网站地图", "版权所有", "加入收藏", "ICP备", "京公网安备", "字号：",
        "来源：", "相关链接", "扫一扫", "打印本页", "关闭窗口", "网站标识码",
    )
    paragraphs = []
    for raw in re.findall(r"(?is)<p[^>]*>(.*?)</p>", html):
        text = html_to_text(raw).strip()
        if len(text) < 10:
            continue
        if any(marker in text for marker in noise_markers):
            continue
        paragraphs.append(text)
    return "\n".join(paragraphs)


def infer_doc_type(title: str) -> str:
    """依据标题推断文件类型，便于后续按类型分流处理。"""
    for keyword, doc_type in (
        ("条例", "条例"), ("办法", "办法"), ("规定", "规定"),
        ("细则", "细则"), ("清单", "清单"), ("通知", "通知"),
    ):
        if keyword in title:
            return doc_type
    return "其他"


def trim_article_body(text: str, title: str) -> str:
    """裁掉站点导航与页脚，保留政策正文。"""
    start = 0
    trimmed = False
    for marker in BODY_START_MARKERS:
        pos = text.find(marker)
        if pos > 0:
            start = max(0, pos - BODY_TRIM_CHARS)
            trimmed = True
            break
    if not trimmed:
        for marker in BODY_PREFIX_MARKERS:
            pos = text.find(marker)
            if pos > 0:
                start = pos + len(marker)
                trimmed = True
                break
    if not trimmed:
        second = text.find(title, text.find(title) + 1) if text.count(title) >= 2 else -1
        if second > 0:
            start = second + len(title)

    body = text[start:]
    for footer in ("扫一扫在手机打开当前页", "网站地图", "版权所有"):
        cut = body.find(footer)
        if cut > 200:
            body = body[:cut]
    return body.strip()


def fetch_policy(manifest: list, errors: list) -> None:
    """抓取政策文件列表与正文。"""
    print("[政策法规] 读取列表页")
    unique_links = []
    seen = set()
    for list_url in POLICY_LIST_URLS:
        try:
            html = decode_bytes(http_get(list_url))
        except Exception as exc:
            errors.append({"stage": "policy_list", "url": list_url,
                           "error": f"{type(exc).__name__}: {exc}"})
            continue
        time.sleep(REQUEST_INTERVAL_SECONDS)
        for href, title in re.findall(r"href=['\"]([^'\"]+)['\"][^>]*>([^<]{8,120})</a>", html):
            if not re.search(POLICY_ARTICLE_PATTERN, href):
                continue
            url = href if href.startswith("http") else f"https://www.lswz.gov.cn{href}"
            clean_title = title.strip()
            if url in seen or "更多" in clean_title:
                continue
            seen.add(url)
            unique_links.append((url, clean_title))

    print(f"[政策法规] 列表命中 {len(unique_links)} 条，抓取前 {POLICY_LIMIT} 条")
    for index, (url, title) in enumerate(unique_links[:POLICY_LIMIT], start=1):
        try:
            raw = http_get(url)
            page = decode_bytes(raw)
            paragraph_text = extract_body_paragraphs(page)
            if len(paragraph_text) >= 200:
                text = paragraph_text
                extraction_status = "paragraph_extracted"
            else:
                fallback_text = trim_article_body(html_to_text(page), title)
                if len(fallback_text) >= 200 and "版权所有" not in fallback_text:
                    text = fallback_text
                    extraction_status = "fallback_trimmed"
                else:
                    text = ""
                    extraction_status = "table_or_image_only"

            clauses = split_clauses(text)
            doc_no_match = re.search(r"([\u4e00-\u9fa5]{2,12}[〔\[]\d{4}[〕\]]\d+号)", text)
            item_id = f"policy_{index:02d}"
            manifest.append(build_record(
                category="policy",
                item_id=item_id,
                title=title,
                source_url=url,
                raw=raw,
                text=text,
                extra={
                    "doc_type": infer_doc_type(title),
                    "extraction_status": extraction_status,
                    "doc_number": doc_no_match.group(1) if doc_no_match else None,
                    "clause_count": len(clauses),
                    "clauses": clauses,
                    "published_hint": re.search(r"(20\d{2}-\d{2}-\d{2})", page).group(1)
                    if re.search(r"(20\d{2}-\d{2}-\d{2})", page) else None,
                },
            ))
            print(f"  [{index:02d}] {title[:32]} 条款{len(clauses)} [{extraction_status}]")
        except Exception as exc:
            errors.append({"stage": "policy", "url": url, "error": f"{type(exc).__name__}: {exc}"})
            print(f"  [{index:02d}] 失败 {type(exc).__name__}")
        time.sleep(REQUEST_INTERVAL_SECONDS)


def fetch_econ(manifest: list, errors: list) -> None:
    """抓取统计公报并提取粮食相关段落。"""
    print("[农业经济] 抓取统计公报")
    for item_id, url, title in ECON_SOURCES:
        try:
            raw = http_get(url)
            text = html_to_text(decode_bytes(raw))
            grain_keywords = ("粮食", "谷物", "稻谷", "小麦", "玉米", "大豆", "油料")
            grain_paragraphs = list(dict.fromkeys(
                paragraph.strip() for paragraph in text.split("\n")
                if len(paragraph.strip()) > 20 and any(k in paragraph for k in grain_keywords)
            ))
            manifest.append(build_record(
                category="econ",
                item_id=item_id,
                title=title,
                source_url=url,
                raw=raw,
                text=text,
                extra={
                    "grain_paragraphs": grain_paragraphs[:20],
                    "grain_paragraph_count": len(grain_paragraphs),
                },
            ))
            print(f"  {item_id} 粮食段落 {len(grain_paragraphs)}")
        except Exception as exc:
            errors.append({"stage": "econ", "url": url, "error": f"{type(exc).__name__}: {exc}"})
            print(f"  {item_id} 失败 {type(exc).__name__}")
        time.sleep(REQUEST_INTERVAL_SECONDS)


def fetch_yearbook(manifest: list, errors: list) -> None:
    """抓取年鉴说明与目录。"""
    print("[行业年鉴] 抓取说明与目录")
    for item_id, url, title, encoding in YEARBOOK_SOURCES:
        try:
            raw = http_get(url)
            raw_html = decode_bytes(raw, preferred=encoding)
            text = html_to_text(raw_html)
            extra = {}
            if item_id.endswith("catalog"):
                sections = re.findall(r"href='html/([^']+)'>([^<]{2,80})</a>", raw_html)
                extra["table_count"] = len(sections)
                extra["agri_tables"] = [
                    {"file": f, "label": label.strip()}
                    for f, label in sections if label.strip().startswith("12-")
                ][:20]
            manifest.append(build_record(
                category="yearbook",
                item_id=item_id,
                title=title,
                source_url=url,
                raw=raw,
                text=text,
                extra=extra,
            ))
            print(f"  {item_id} 字符 {len(text)}")
        except Exception as exc:
            errors.append({"stage": "yearbook", "url": url, "error": f"{type(exc).__name__}: {exc}"})
            print(f"  {item_id} 失败 {type(exc).__name__}")
        time.sleep(REQUEST_INTERVAL_SECONDS)


def fetch_global(manifest: list, errors: list) -> None:
    """抓取全球农业情报。"""
    print("[全球情报] 抓取 FAO 与世界银行数据")
    for item_id, url, title, encoding in GLOBAL_SOURCES:
        try:
            raw = http_get(url)
            text = decode_bytes(raw, preferred=encoding)
            if item_id.startswith("worldbank"):
                payload = json.loads(text)
                observations = []
                for row in (payload[1] or [])[:20]:
                    observations.append({
                        "country": row.get("country", {}).get("value"),
                        "indicator": row.get("indicator", {}).get("value"),
                        "date": row.get("date"),
                        "value": row.get("value"),
                    })
                extra = {"observations": observations, "series_note": "谷物产量指数（2014-2016=100）"}
                text = json.dumps(payload, ensure_ascii=False)
            else:
                cleaned = html_to_text(text)
                headlines = re.findall(r"(?i)(cereal[^<]{10,160})", text)
                extra = {"headlines": list(dict.fromkeys(headlines))[:10]}
                text = cleaned
            manifest.append(build_record(
                category="global",
                item_id=item_id,
                title=title,
                source_url=url,
                raw=raw,
                text=text,
                extra=extra,
            ))
            print(f"  {item_id} 字符 {len(text)}")
        except Exception as exc:
            errors.append({"stage": "global", "url": url, "error": f"{type(exc).__name__}: {exc}"})
            print(f"  {item_id} 失败 {type(exc).__name__}")
        time.sleep(REQUEST_INTERVAL_SECONDS)


def main() -> None:
    """执行全部抓取并写出清单。"""
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    manifest = []
    errors = []

    for handler in (fetch_policy, fetch_econ, fetch_yearbook, fetch_global):
        try:
            handler(manifest, errors)
        except Exception as exc:
            errors.append({"stage": handler.__name__, "error": f"{type(exc).__name__}: {exc}"})

    summary = {
        "generated_at": now_iso(),
        "total_items": len(manifest),
        "by_category": {},
        "items": manifest,
        "errors": errors,
    }
    for item in manifest:
        category = item["category"]
        summary["by_category"][category] = summary["by_category"].get(category, 0) + 1

    manifest_path = BASE_DIR / "manifest.json"
    manifest_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== 抓取完成 ===")
    print(f"条目 {len(manifest)}，分类 {summary['by_category']}")
    print(f"错误 {len(errors)}")
    print(f"清单 {manifest_path}")


if __name__ == "__main__":
    main()