import asyncio
import calendar
from datetime import datetime, timezone
import html
import os
import re
import xml.etree.ElementTree as ET

import feedparser
import httpx
from bs4 import BeautifulSoup

from article_sources import (
    DOI_RE,
    MAX_CONTENT_CHARS,
    SECTION_HEADINGS,
    STOP_HEADINGS,
    clean_lines,
    extract_doi,
    fetch_crossref_pub_date,
    fetch_open_article_content,
    normalize_heading,
)

FETCH_CONCURRENCY = 8

# 许多出版商（MDPI、OUP、bioRxiv 等）会对默认 httpx UA 返回 403，
# 使用浏览器 UA 头可显著提升正文抓取成功率。
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

# DOI 域名 → 期刊名映射
JOURNAL_MAP = {
    "nature.com": {
        "s41588": "Nature Genetics",
        "s41586": "Nature",
        "s41467": "Nature Communications",
    },
    "genome.org": "Genome Research",
    "mdpi.com": "Animals",
    "biomedcentral.com": "BMC Genomics",
}


_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_CHAPTER_PREFIX_RE = re.compile(r"^(?:\[)?((?:\d{1,2}:[0-5]\d|\d{2}):[0-5]\d)(?:\])?\s+")
_META_LINE_RE = re.compile(r"(?:^|,\s*)\d{4}-\d{2}(?:-\d{2})?$")
_ZW_JOURNAL_RE = re.compile(
    r'<p[^>]*class=["\'][^"\']*\bzw-journal\b[^"\']*["\'][^>]*>(?:Journal:\s*)?(.*?)</p>',
    re.IGNORECASE | re.DOTALL,
)
_BLOCKED_HTML_MARKERS = (
    "javascript is disabled",
    "enable javascript",
    "please turn javascript on",
    "verify you are human",
    "checking your browser",
)


def _is_blocked_html_text(text: str) -> bool:
    if not text or len(text) >= 1200:
        return False
    lowered = text.lower()
    return any(marker in lowered for marker in _BLOCKED_HTML_MARKERS)


def _extract_field_value(pattern: str, summary: str) -> str:
    match = re.search(pattern, summary, re.IGNORECASE)
    if not match:
        return ""
    value = re.split(
        r"(?:<br\s*/?>|</p>|\n|\s+Authors?:)",
        match.group(1),
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    cleaned = _strip_markup(value)
    if cleaned.lower() == "not provided":
        return ""
    return cleaned


def _extract_journal(entry: dict) -> str:
    """从 RSS 条目中提取期刊名。"""
    summary = entry.get("summary", "")

    zw_match = _ZW_JOURNAL_RE.search(summary)
    if zw_match:
        journal = _strip_markup(zw_match.group(1))
        if journal and journal.lower() != "not provided":
            return journal

    # 从 summary 的 Venue / Journal 字段提取
    for pattern in (r"Venue:\s*(.+)", r"Journal:\s*(.+)"):
        journal = _extract_field_value(pattern, summary)
        if journal:
            return journal

    # 从 DOI 链接推断
    link = entry.get("link", "")
    for domain, journals in JOURNAL_MAP.items():
        if domain in link:
            if isinstance(journals, dict):
                for code, name in journals.items():
                    if code in link:
                        return name
                return "Nature"  # fallback for nature.com
            return journals

    # 从 tags 提取
    tags = entry.get("tags", [])
    for tag in tags:
        term = tag.get("term", "")
        if term and term not in ("", "article"):
            return term

    return ""


def _strip_markup(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _format_date(entry: dict) -> str:
    """格式化发布日期为 YYYY-MM-DD。"""
    parsed = entry.get("published_parsed")
    if parsed:
        return f"{parsed.tm_year}-{parsed.tm_mon:02d}-{parsed.tm_mday:02d}"
    return entry.get("published", "")


_TITLE_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")
# 标签移除后留下的占位符，用来区分"原文空格"和"XML 换行缩进带来的空格"
_TAG_MARK = "\x00"


def clean_title(title: str) -> str:
    """清理 RSS 标题：去掉 <i>/<sub>/<scp> 等标签，并把换行缩进压成单行。

    部分出版商（Science、Wiley、Genome Research 等）的 RSS 标题带排版标签，
    且被 XML 缩进换行切断，直接写入 feed 会在播客客户端和网页上显示成字面
    标签文本。标签两侧的换行是排版产物而非真实空格，因此下标、基因编号和
    括号需要在移除标签后重新贴合，避免出现 "CO 2"、"RASAL 2"、"( DIS3L2 )"。
    """
    if not title:
        return ""
    text = _TITLE_TAG_RE.sub(_TAG_MARK, html.unescape(title))
    text = re.sub(r"\s+", " ", text).strip()

    m = re.escape(_TAG_MARK)
    text = re.sub(r"(?<=[A-Za-z]) (?=" + m + r"\d)", "", text)            # CO <sub>2</sub>
    text = re.sub(r"(?<=[A-Za-z0-9])" + m + r" (?=\d)", _TAG_MARK, text)  # <scp>RASAL</scp> 2
    text = re.sub(r"(?<=[(\[]) (?=" + m + r")", "", text)                 # ( <i>X</i>
    text = re.sub(r"(?<=" + m + r") (?=[)\]},.;:%])", "", text)           # <i>X</i> )

    text = text.replace(_TAG_MARK, "")
    return re.sub(r"\s+", " ", text).strip()


def _split_bilingual_title(raw_title: str) -> tuple[str, str]:
    cleaned = clean_title(raw_title)
    if " | " in cleaned:
        left, right = cleaned.rsplit(" | ", 1)
        if _CJK_RE.search(right):
            return left.strip(), right.strip()
    return cleaned, ""


def _extract_summary_text(summary: str) -> str:
    """提取纯文本摘要：优先抽取 ZotWatch2 的 zw-abs-en，其次剥离 HTML 标签。"""
    if not summary:
        return ""
    if not re.search(r"<[a-zA-Z/][^>]*>", summary):
        return re.sub(r"\s+", " ", html.unescape(summary)).strip()
    soup = BeautifulSoup(summary, "lxml")
    abs_en = soup.find("div", class_="zw-abs-en")
    target = abs_en if abs_en is not None else soup
    return re.sub(r"\s+", " ", target.get_text(" ", strip=True)).strip()


def _normalize_title(title: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(title or "")).strip().lower()


def load_covered_articles(
    feed_path: str, exclude_guid: str | None = None
) -> tuple[set[str], set[str]]:
    """从本仓 feed.xml 提取已播文章的 DOI（小写）和英文标题（小写归一化）。"""
    if not feed_path or not os.path.exists(feed_path):
        return set(), set()

    tree = ET.parse(feed_path)
    seen_dois: set[str] = set()
    seen_titles: set[str] = set()

    for item in tree.getroot().findall("./channel/item"):
        guid = (item.findtext("guid") or "").strip()
        if exclude_guid and guid == exclude_guid:
            continue
        desc = item.findtext("description") or ""
        for match in DOI_RE.findall(desc):
            seen_dois.add(match.rstrip(").,;]").lower())

        body = desc.split("本期讨论文章：", 1)[1].strip() if "本期讨论文章：" in desc else desc
        for block in re.split(r"\n\s*\n", body):
            raw_lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
            if not raw_lines:
                continue
            if all(ln.startswith("- ") for ln in raw_lines):
                for ln in raw_lines:
                    title = ln[2:].strip()
                    if title and not _CJK_RE.search(title):
                        seen_titles.add(_normalize_title(title))
                continue

            lines = [ln for ln in raw_lines if not ln.startswith(("http://", "https://"))]
            is_journal_ts_pair = (
                len(lines) == 2
                and bool(_CHAPTER_PREFIX_RE.match(lines[1]))
                and not _CHAPTER_PREFIX_RE.match(lines[0])
                and not _CJK_RE.search(lines[0])
                and lines[0].lower() != _CHAPTER_PREFIX_RE.sub("", lines[1], count=1).strip().lower()
            )
            if lines and (
                _META_LINE_RE.search(lines[0])
                or (len(lines) >= 3 and _CJK_RE.search(lines[2]) and not _CJK_RE.search(lines[1]))
                or is_journal_ts_pair
            ):
                lines = lines[1:]
            if lines:
                candidate = _CHAPTER_PREFIX_RE.sub("", lines[0], count=1).strip()
                if candidate and not _CJK_RE.search(candidate):
                    seen_titles.add(_normalize_title(candidate))

    return seen_dois, seen_titles


def parse_feed(
    rss_url: str,
    count: int,
    max_age_days: int = 7,
    seen_dois: set[str] | None = None,
    seen_titles: set[str] | None = None,
) -> list[dict]:
    """解析 RSS feed，先去重与时间窗筛选，再按 count 截断返回文章列表。"""
    feed = feedparser.parse(rss_url)
    doi_set = {d.lower() for d in seen_dois} if seen_dois else set()
    title_set = {_normalize_title(t) for t in seen_titles} if seen_titles else set()
    cutoff_ts = (
        datetime.now(timezone.utc).timestamp() - max_age_days * 86400
        if max_age_days > 0
        else None
    )

    articles = []
    for entry in feed.entries:
        title, title_zh = _split_bilingual_title(entry.get("title", ""))
        link = entry.get("link", "")
        raw_summary = entry.get("summary", "")
        doi = extract_doi(link, raw_summary)

        if doi and doi.lower() in doi_set:
            continue
        if title and _normalize_title(title) in title_set:
            continue

        published_parsed = entry.get("published_parsed")
        if cutoff_ts is not None and published_parsed is not None:
            if calendar.timegm(published_parsed) < cutoff_ts:
                continue

        articles.append({
            "title": title,
            "title_zh": title_zh,
            "link": link,
            "published": "",
            "rss_published": _format_date(entry),
            "journal": _extract_journal(entry),
            "summary": _extract_summary_text(raw_summary),
            "doi": doi,
            "content": "",
        })
        if count > 0 and len(articles) >= count:
            break

    return articles


async def _fetch_article_content(
    client: httpx.AsyncClient, article: dict
) -> tuple[str, str]:
    url = article["link"]
    html_fallback = ""
    try:
        resp = await client.get(url, follow_redirects=True, timeout=30)
        resp.raise_for_status()
    except httpx.HTTPError as e:
        print(f"  [警告] 无法抓取文章: {e}")
    else:
        content = extract_article_text(resp.text)
        if _is_blocked_html_text(content):
            print(
                f"  [信息] 检测到页面反爬/JS限制页 ({len(content)} 字符)，"
                f"跳过 HTML 并尝试开放接口兜底: {article.get('title', '')[:45]}"
            )
        elif len(content) >= 200:
            return content, "html"
        elif content:
            html_fallback = content
            print(
                f"  [信息] HTML 提取过短 ({len(content)} 字符)，尝试开放接口兜底: "
                f"{article.get('title', '')[:45]}"
            )

    doi = article.get("doi") or extract_doi(article.get("link", ""), article.get("summary", ""))
    if doi:
        content, source = await fetch_open_article_content(client, doi)
        if content:
            print(f"  [信息] {source} 兜底成功: {doi}")
            return content, source

    if html_fallback:
        return html_fallback, "html_short"

    return "", ""


def extract_article_text(html_text: str, max_chars: int = MAX_CONTENT_CHARS) -> str:
    soup = BeautifulSoup(html_text, "lxml")
    # 移除无关元素
    for tag in soup(["script", "style", "nav", "header", "footer", "aside", "form", "button"]):
        tag.decompose()

    article_tag = soup.find("article")
    root = article_tag or soup.find("main") or soup.find("body") or soup
    section_text = _extract_section_text(root)
    if section_text:
        return section_text[:max_chars]

    text = root.get_text(separator="\n", strip=True)
    return clean_lines(text)[:max_chars]


def _extract_section_text(root) -> str:
    chunks = []
    active_heading = ""
    for element in root.find_all(["h1", "h2", "h3", "h4", "p"], recursive=True):
        name = element.name.lower()
        text = element.get_text(" ", strip=True)
        if not text:
            continue
        if name.startswith("h"):
            normalized = normalize_heading(text)
            if normalized in STOP_HEADINGS:
                active_heading = ""
                continue
            active_heading = SECTION_HEADINGS.get(normalized, "")
            if active_heading:
                chunks.append(f"## {active_heading}")
            continue
        if active_heading:
            chunks.append(text)
    return clean_lines("\n".join(chunks))


async def _fetch_all_content(articles: list[dict]) -> None:
    """并发抓取所有文章正文，回填 content 字段。"""
    semaphore = asyncio.Semaphore(FETCH_CONCURRENCY)
    total = len(articles)

    async with httpx.AsyncClient(headers=BROWSER_HEADERS) as client:
        async def worker(index: int, article: dict) -> None:
            doi = article.get("doi") or extract_doi(article.get("link", ""), article.get("summary", ""))
            async with semaphore:
                print(f"  [{index + 1}/{total}] 抓取: {article['title']}")
                content, source = await _fetch_article_content(client, article)
                if doi and not (article.get("published") or "").strip():
                    pub_date = await fetch_crossref_pub_date(client, doi)
                    if pub_date:
                        article["published"] = pub_date
            rss_summary = _extract_summary_text(article.get("summary") or "")
            if content and len(content) < len(rss_summary) and not any(
                h in content for h in ("## Results", "## Methods")
            ):
                article["content"] = rss_summary
                final_source = f"rss_summary(>{source or 'html'})"
            elif content:
                article["content"] = content
                final_source = source or "fetched"
            elif rss_summary:
                article["content"] = rss_summary
                final_source = "rss_summary"
            else:
                article["content"] = ""
                final_source = "empty"

            final_len = len(article["content"])
            print(
                f"  [内容 {index + 1}/{total}] source={final_source} "
                f"len={final_len} (rss={len(rss_summary)}) pub={article.get('published') or '-'} | {article['title'][:45]}"
            )
            if 0 < final_len < 400:
                preview = article["content"][:120].replace("\n", " ")
                print(f"    [预览] {preview}")

        await asyncio.gather(*(worker(i, a) for i, a in enumerate(articles)))


def fetch_articles_content(articles: list[dict]) -> list[dict]:
    """并发抓取文章正文并回填 content 字段。"""
    if articles:
        asyncio.run(_fetch_all_content(articles))
    return articles


def get_articles(
    rss_url: str,
    count: int,
    max_age_days: int = 7,
    seen_dois: set[str] | None = None,
    seen_titles: set[str] | None = None,
) -> list[dict]:
    """获取文章列表并抓取正文。count<=0 表示全部。"""
    articles = parse_feed(
        rss_url,
        count,
        max_age_days=max_age_days,
        seen_dois=seen_dois,
        seen_titles=seen_titles,
    )
    print(f"从 RSS 获取到 {len(articles)} 篇文章")
    return fetch_articles_content(articles)
