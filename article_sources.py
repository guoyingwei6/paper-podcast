import re
from urllib.parse import quote

import httpx
from bs4 import BeautifulSoup

MAX_CONTENT_CHARS = 16000
EUROPE_PMC_SEARCH_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
BIORXIV_DETAILS_URL = "https://api.biorxiv.org/details/biorxiv"
CROSSREF_WORKS_URL = "https://api.crossref.org/works"
CROSSREF_HEADERS = {"User-Agent": "PaperPodcast/1.0 (mailto:guoyingwei6@outlook.com)"}
DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"'<>?#]+", re.IGNORECASE)

SECTION_HEADINGS = {
    "abstract": "Abstract",
    "summary": "Abstract",
    "introduction": "Introduction",
    "background": "Introduction",
    "methods": "Methods",
    "materials and methods": "Methods",
    "results": "Results",
    "discussion": "Discussion",
    "conclusion": "Conclusion",
    "conclusions": "Conclusion",
}

STOP_HEADINGS = {
    "references",
    "acknowledgements",
    "acknowledgments",
    "funding",
    "author information",
    "ethics declarations",
    "supplementary information",
    "additional information",
}


def extract_doi(*texts: str) -> str:
    for text in texts:
        match = DOI_RE.search(text or "")
        if match:
            return match.group(0).rstrip(").,;]")
    return ""


async def fetch_open_article_content(client: httpx.AsyncClient, doi: str) -> tuple[str, str]:
    content = await _fetch_europe_pmc_content(client, doi)
    if content:
        return content, "Europe PMC"

    content = await _fetch_biorxiv_content(client, doi)
    if content:
        return content, "bioRxiv API"

    content = await _fetch_crossref_content(client, doi)
    if content:
        return content, "Crossref"

    return "", ""


async def _fetch_europe_pmc_content(client: httpx.AsyncClient, doi: str) -> str:
    try:
        resp = await client.get(
            EUROPE_PMC_SEARCH_URL,
            params={"query": f"DOI:{doi}", "format": "json", "resultType": "core"},
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
    except (httpx.HTTPError, ValueError) as e:
        print(f"  [警告] Europe PMC 兜底失败: {e}")
        return ""

    result = _first_europe_pmc_result(data)
    if not result:
        return ""

    pmcid = result.get("pmcid", "")
    if pmcid and result.get("inEPMC") == "Y":
        full_text = await _fetch_europe_pmc_full_text(client, pmcid)
        if full_text:
            return full_text

    return _format_abstract_text(result.get("abstractText", ""))


async def _fetch_europe_pmc_full_text(client: httpx.AsyncClient, pmcid: str) -> str:
    try:
        resp = await client.get(
            f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/fullTextXML",
            timeout=30,
        )
        resp.raise_for_status()
    except httpx.HTTPError:
        return ""

    return extract_europe_pmc_xml_text(resp.text)


async def _fetch_biorxiv_content(client: httpx.AsyncClient, doi: str) -> str:
    encoded_doi = quote(doi, safe="/.")
    try:
        resp = await client.get(f"{BIORXIV_DETAILS_URL}/{encoded_doi}", timeout=30)
        resp.raise_for_status()
        data = resp.json()
    except (httpx.HTTPError, ValueError) as e:
        print(f"  [警告] bioRxiv API 兜底失败: {e}")
        return ""

    return _format_abstract_text(_extract_biorxiv_abstract(data))


def extract_crossref_pub_date(message: dict) -> str:
    """从 Crossref 元数据按发表/上网优先顺序提取真实发表日期，缺失则返回空字符串。"""
    for key in ("published-online", "posted", "published", "published-print"):
        field = message.get(key)
        if not isinstance(field, dict):
            continue
        date_parts = field.get("date-parts")
        if not isinstance(date_parts, list) or not date_parts or not isinstance(date_parts[0], list):
            continue
        try:
            nums = [int(p) for p in date_parts[0]]
        except (TypeError, ValueError):
            continue
        if len(nums) >= 3 and nums[0] > 0 and 1 <= nums[1] <= 12 and 1 <= nums[2] <= 31:
            return f"{nums[0]:04d}-{nums[1]:02d}-{nums[2]:02d}"
        if len(nums) >= 2 and nums[0] > 0 and 1 <= nums[1] <= 12:
            return f"{nums[0]:04d}-{nums[1]:02d}"
    return ""


async def fetch_crossref_pub_date(client: httpx.AsyncClient, doi: str) -> str:
    """查询 Crossref Works API 获取真实发表日期，失败或缺失返回空字符串。"""
    if not doi:
        return ""
    encoded_doi = quote(doi, safe="/")
    try:
        resp = await client.get(
            f"{CROSSREF_WORKS_URL}/{encoded_doi}",
            headers=CROSSREF_HEADERS,
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
    except (httpx.HTTPError, ValueError):
        return ""
    return extract_crossref_pub_date(data.get("message") or {})


async def _fetch_crossref_content(client: httpx.AsyncClient, doi: str) -> str:
    encoded_doi = quote(doi, safe="/")
    try:
        resp = await client.get(
            f"{CROSSREF_WORKS_URL}/{encoded_doi}",
            headers=CROSSREF_HEADERS,
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
    except (httpx.HTTPError, ValueError) as e:
        print(f"  [警告] Crossref 兜底失败: {e}")
        return ""

    raw_abstract = (data.get("message") or {}).get("abstract") or ""
    if not raw_abstract:
        return ""
    plain_abstract = BeautifulSoup(raw_abstract, "lxml").get_text(" ", strip=True)
    return _format_abstract_text(plain_abstract)


def extract_europe_pmc_xml_text(xml: str, max_chars: int = MAX_CONTENT_CHARS) -> str:
    soup = BeautifulSoup(xml, "xml")
    chunks = []

    abstract = soup.find("abstract")
    if abstract:
        chunks.append("## Abstract")
        chunks.append(abstract.get_text(" ", strip=True))

    body = soup.find("body")
    if body:
        chunks.extend(_extract_jats_sections(body))

    return clean_lines("\n".join(chunks))[:max_chars]


def _first_europe_pmc_result(data: dict) -> dict:
    result_list = data.get("resultList", {})
    results = result_list.get("result", [])
    if not results:
        return {}
    return results[0]


def _extract_biorxiv_abstract(data: dict) -> str:
    collection = data.get("collection", [])
    if not collection:
        return ""
    return collection[-1].get("abstract", "")


def _format_abstract_text(text: str) -> str:
    cleaned = clean_lines(text)
    if not cleaned:
        return ""
    return f"## Abstract\n{cleaned}"


def _extract_jats_sections(body) -> list[str]:
    chunks = []
    for section in body.find_all("sec", recursive=False):
        title_tag = section.find("title", recursive=False)
        title = title_tag.get_text(" ", strip=True) if title_tag else ""
        normalized = normalize_heading(title)
        if normalized in STOP_HEADINGS:
            continue

        heading = SECTION_HEADINGS.get(normalized, title)
        if heading:
            chunks.append(f"## {heading}")

        for paragraph in section.find_all("p", recursive=False):
            text = paragraph.get_text(" ", strip=True)
            if text:
                chunks.append(text)
    return chunks


def normalize_heading(text: str) -> str:
    return re.sub(r"[^a-z ]+", "", text.lower()).strip()


def clean_lines(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return "\n".join(lines)
