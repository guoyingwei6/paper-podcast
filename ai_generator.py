import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import config
from config import ANTHROPIC_API_KEY, ANTHROPIC_BASE_URL, ANTHROPIC_MODEL
from paper_analysis import PaperAnalysis, _load_json_object, parse_paper_analysis_json
from prompts import (
    ANALYZE_ARTICLE_BATCH_PROMPT,
    ANALYZE_ARTICLE_PROMPT,
    GENERATE_PODCAST_BATCH_PROMPT,
    SELECT_TOP_ARTICLES_PROMPT,
)

# api.anthropic.com 只接受 Messages API；其他地址按 OpenAI 兼容网关处理。
_ANTHROPIC_NATIVE = "api.anthropic.com" in ANTHROPIC_BASE_URL
API_URL = ANTHROPIC_BASE_URL.rstrip("/") + (
    "/v1/messages" if _ANTHROPIC_NATIVE else "/chat/completions"
)
HEADERS = (
    {
        "x-api-key": ANTHROPIC_API_KEY,
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
    }
    if _ANTHROPIC_NATIVE
    else {
        "Authorization": f"Bearer {ANTHROPIC_API_KEY}",
        "Content-Type": "application/json",
    }
)

# 单篇分析返回非 JSON 时再重试一次，避免偶发的模型格式问题直接丢弃文章。
ANALYSIS_MAX_ATTEMPTS = 2
BATCH_CONTENT_MAX_CHARS = 8000

# 免费标题翻译接口（主用 B 站 Index-Translate，失败兜底 Google Translate gtx）
BILIBILI_TRANSLATE_URL = "https://index-translate.bilibili.com/v1/chat/completions"
BILIBILI_TRANSLATE_MODEL = "Index-Translate-35B-A3B"
GOOGLE_GTX_TRANSLATE_URL = "https://translate.googleapis.com/translate_a/single"
_TRANSLATE_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)

# 为模型推理和最终正文共同预留输出额度。
MODEL_MAX_TOKENS = 16384


class ModelOutputTruncatedError(ValueError):
    """模型耗尽输出额度，返回内容不可用于发布。"""


# 批量脚本不宜一次塞入太多文章；较小批次能降低输出被截断或漏项的概率。
SCRIPT_BATCH_SIZE = 3
# 脚本批次缺文章时自动重写，最终仍保留硬性校验，避免发布不完整节目。
SCRIPT_BATCH_MAX_ATTEMPTS = 3
# 网络和上游限流/服务端错误重试，避免单次抖动让整期生成失败。
CHAT_MAX_ATTEMPTS = 5
CHAT_RETRY_STATUS = {429, 500, 502, 503, 504}

_CHAT_RATE_LOCK = threading.Lock()
_last_chat_request_at: float | None = None
_FALLBACK_LOCK = threading.Lock()
_USE_FALLBACK = False


def _fallback_configured() -> bool:
    return bool(
        config.FALLBACK_API_KEY
        and config.FALLBACK_BASE_URL
        and config.FALLBACK_MODEL
    )


def _endpoint_config(use_fallback: bool) -> tuple[str, dict, str, bool, float]:
    if not use_fallback:
        return (
            API_URL,
            HEADERS,
            ANTHROPIC_MODEL,
            _ANTHROPIC_NATIVE,
            float(config.AI_REQUEST_INTERVAL),
        )

    fb_base = config.FALLBACK_BASE_URL.rstrip("/")
    fb_native = "api.anthropic.com" in fb_base
    fb_url = fb_base + ("/v1/messages" if fb_native else "/chat/completions")
    fb_headers = (
        {
            "x-api-key": config.FALLBACK_API_KEY,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        if fb_native
        else {
            "Authorization": f"Bearer {config.FALLBACK_API_KEY}",
            "Content-Type": "application/json",
        }
    )
    return (
        fb_url,
        fb_headers,
        config.FALLBACK_MODEL,
        fb_native,
        float(config.FALLBACK_REQUEST_INTERVAL),
    )


def _wait_chat_interval(min_interval: float | None = None) -> None:
    """用线程锁保证两次大模型 API 请求之间至少间隔指定秒数。"""
    global _last_chat_request_at
    raw = config.AI_REQUEST_INTERVAL if min_interval is None else min_interval
    interval = max(0.0, float(raw))
    with _CHAT_RATE_LOCK:
        now = time.monotonic()
        if interval > 0 and _last_chat_request_at is not None:
            elapsed = now - _last_chat_request_at
            if elapsed < interval:
                time.sleep(interval - elapsed)
        _last_chat_request_at = time.monotonic()


def _call_endpoint(
    api_url: str,
    headers: dict,
    model: str,
    is_native: bool,
    interval: float,
    prompt: str,
    max_tokens: int = MODEL_MAX_TOKENS,
) -> str:
    """调用单个模型端点并过滤 think 标签；截断或空响应必须显式失败并按策略重试。"""
    payload = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": prompt}],
    }
    if not is_native and config.AI_REASONING_EFFORT:
        payload["reasoning_effort"] = config.AI_REASONING_EFFORT

    last_error: Exception | None = None
    for attempt in range(1, CHAT_MAX_ATTEMPTS + 1):
        try:
            _wait_chat_interval(interval)
            resp = httpx.post(api_url, json=payload, headers=headers, timeout=120)
            resp.raise_for_status()
            data = resp.json()

            if is_native:
                raw_text = "".join(
                    block.get("text", "")
                    for block in data.get("content", [])
                    if isinstance(block, dict) and block.get("type") == "text"
                )
                stop_reason = data.get("stop_reason")
            else:
                choices = data.get("choices") or []
                if not choices:
                    raise ValueError("模型响应缺少 choices")
                message = choices[0].get("message") or {}
                raw_text = message.get("content")
                stop_reason = choices[0].get("finish_reason")

            if stop_reason in ("length", "max_tokens"):
                raise ModelOutputTruncatedError(
                    f"模型响应被截断 (finish_reason={stop_reason}, max_tokens={max_tokens})"
                )

            if raw_text is None or not str(raw_text).strip():
                raise ValueError("模型响应 content 为空")

            # 过滤 DeepSeek-R1 的 <think>...</think> 思考过程
            text = re.sub(r"<think>.*?</think>", "", str(raw_text), flags=re.DOTALL).strip()
            if not text:
                raise ValueError("模型响应过滤思考过程后为空")
            return text
        except ModelOutputTruncatedError:
            raise
        except httpx.HTTPStatusError as e:
            if e.response.status_code not in CHAT_RETRY_STATUS:
                raise
            last_error = e
            wait = float(min(5 * (2 ** (attempt - 1)), 60))
            if e.response.status_code in (429, 503):
                retry_after = e.response.headers.get("Retry-After", "")
                try:
                    wait = max(1.0, min(float(retry_after), 65.0))
                except (TypeError, ValueError):
                    pass
        except (httpx.TimeoutException, httpx.TransportError, ValueError) as e:
            last_error = e
            wait = float(min(5 * (2 ** (attempt - 1)), 60))

        if attempt < CHAT_MAX_ATTEMPTS:
            print(
                f"  [重试] 模型 API 暂时失败 ({attempt}/{CHAT_MAX_ATTEMPTS})，"
                f"{wait:g}s 后重试: {last_error}"
            )
            time.sleep(wait)

    assert last_error is not None
    raise last_error


def _chat_raw(prompt: str, max_tokens: int = MODEL_MAX_TOKENS) -> str:
    """调用模型 API；主模型不可用或耗尽额度时自动切换至备用模型。"""
    global _USE_FALLBACK
    with _FALLBACK_LOCK:
        use_fallback = _USE_FALLBACK

    if not use_fallback:
        try:
            return _call_endpoint(*_endpoint_config(False), prompt, max_tokens)
        except (httpx.HTTPError, ValueError, ModelOutputTruncatedError) as e:
            if not _fallback_configured():
                raise
            with _FALLBACK_LOCK:
                if not _USE_FALLBACK:
                    print(
                        f"  [切换备用模型] 主模型 ({ANTHROPIC_MODEL}) 调用失败，"
                        f"自动切换至备用模型 ({config.FALLBACK_MODEL}): {e}"
                    )
                    _USE_FALLBACK = True
            return _call_endpoint(*_endpoint_config(True), prompt, max_tokens)

    return _call_endpoint(*_endpoint_config(True), prompt, max_tokens)


def _chat(prompt: str, max_tokens: int = MODEL_MAX_TOKENS) -> str:
    """调用 API 并过滤非对话内容（用于生成播客脚本）。"""
    text = _chat_raw(prompt, max_tokens)
    # 有些蒸馏模型不输出 <think> 标签但会先输出规划文字，
    # 找到第一行 女: 或 男: 开头的内容，去掉之前的非对话内容
    lines = text.split("\n")
    start_idx = 0
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if re.match(r"^[\*\s]*(?:女|男|小薇|老张)[：:\s]", stripped):
            start_idx = idx
            break
    if start_idx > 0:
        text = "\n".join(lines[start_idx:])
    return text


def select_top_articles(articles: list[dict], limit: int) -> list[dict]:
    """使用 1 次大模型调用从全部候选论文中初筛出 Top limit 篇。"""
    if limit <= 0 or len(articles) <= limit:
        return list(articles)

    lines = []
    for idx, article in enumerate(articles, 1):
        published = (article.get("published") or article.get("rss_published") or "").strip() or "未知日期"
        journal = (article.get("journal") or "").strip() or "未知期刊"
        title = (article.get("title") or "").strip()
        title_zh = (article.get("title_zh") or "").strip()
        summary = (article.get("summary") or "").strip()[:280]
        title_part = f"{title_zh} | {title}" if title_zh else title
        entry_lines = [f"[{idx}] {published} | {journal} | {title_part}"]
        if summary:
            entry_lines.append(f"摘要: {summary}")
        lines.append("\n".join(entry_lines))

    prompt = SELECT_TOP_ARTICLES_PROMPT.format(
        total=len(articles),
        limit=limit,
        candidates_text="\n\n".join(lines),
    )

    payload = _load_json_object(_chat_raw(prompt))
    raw_selected = payload.get("selected")
    if not isinstance(raw_selected, list):
        raise ValueError("article selection response missing 'selected' list")

    selected_indices: list[int] = []
    seen: set[int] = set()
    for raw_idx in raw_selected:
        if isinstance(raw_idx, (bool, float)):
            continue
        try:
            idx = int(raw_idx)
        except (TypeError, ValueError):
            continue
        if 1 <= idx <= len(articles) and idx not in seen:
            seen.add(idx)
            selected_indices.append(idx)

    selected_indices = selected_indices[:limit]
    if not selected_indices:
        raise ValueError("article selection response contains no valid indices")

    selected = [articles[idx - 1] for idx in selected_indices]
    print(f"  初筛完成: 从 {len(articles)} 篇候选中选出 {len(selected)} 篇")
    return selected


def analyze_article(article: dict) -> PaperAnalysis:
    prompt = ANALYZE_ARTICLE_PROMPT.format(
        title=article["title"],
        content=article["content"],
    )
    return parse_paper_analysis_json(_chat_raw(prompt))


def _analyze_single(article: dict, label: str = "") -> PaperAnalysis | None:
    """单篇分析（带格式异常重试）；持续失败返回 None 以跳过该篇。"""
    prefix = f"{label} " if label else ""
    last_error = None
    for attempt in range(1, ANALYSIS_MAX_ATTEMPTS + 1):
        try:
            return analyze_article(article)
        except Exception as e:
            last_error = e
            if attempt < ANALYSIS_MAX_ATTEMPTS:
                print(
                    f"  [重试] {prefix}分析返回异常，"
                    f"准备第 {attempt + 1}/{ANALYSIS_MAX_ATTEMPTS} 次: {e}"
                )
    print(f"  [警告] {prefix}分析失败，已跳过 ({article.get('title', '')}): {last_error}")
    return None


def analyze_article_batch(batch: list[dict]) -> list[PaperAnalysis | None]:
    """优先批量分析 1-3 篇论文；整批失败或漏篇时仅对漏掉篇目回退单篇 analyze_article 补齐。"""
    results: list[PaperAnalysis | None] = [None] * len(batch)
    valid_items = [(i, a) for i, a in enumerate(batch) if (a.get("content") or "").strip()]
    for _, article in enumerate(batch):
        if not (article.get("content") or "").strip():
            print(f"  [警告] 跳过无可用正文的文章: {article.get('title', '')}")

    if not valid_items:
        return results

    chunks = []
    for prompt_idx, (_, article) in enumerate(valid_items, 1):
        content = (article.get("content") or "").strip()[:BATCH_CONTENT_MAX_CHARS]
        chunks.append(
            f"### 文章 index={prompt_idx}\n"
            f"文章标题：{article.get('title', '')}\n"
            f"文章内容：\n{content}"
        )

    prompt = ANALYZE_ARTICLE_BATCH_PROMPT.format(
        count=len(valid_items),
        articles_text="\n\n".join(chunks),
    )

    parsed_indices: set[int] = set()
    try:
        payload = _load_json_object(_chat_raw(prompt))
        items = payload.get("articles")
        if not isinstance(items, list):
            raise ValueError("batch analysis response missing 'articles' list")

        for item in items:
            if not isinstance(item, dict):
                continue
            raw_idx = item.get("index")
            if isinstance(raw_idx, bool):
                continue
            try:
                idx = int(raw_idx)
            except (TypeError, ValueError):
                continue
            if not (1 <= idx <= len(valid_items)) or idx in parsed_indices:
                continue
            try:
                analysis = parse_paper_analysis_json(json.dumps(item, ensure_ascii=False))
            except Exception as e:
                print(f"  [警告] 批量分析第 {idx} 篇解析失败，将回退单篇补齐: {e}")
                continue
            orig_pos = valid_items[idx - 1][0]
            results[orig_pos] = analysis
            parsed_indices.add(idx)
    except Exception as e:
        print(f"  [警告] 批量分析失败，将回退单篇补齐: {e}")

    for _, (orig_pos, article) in enumerate(valid_items, 1):
        if results[orig_pos] is None:
            print(f"  [补齐] 回退单篇分析: {article.get('title', '')}")
            results[orig_pos] = _analyze_single(article)

    return results


def summarize_article(article: dict) -> str:
    return analyze_article(article).to_summary()



def _strip_highlights_thinking(text: str) -> str:
    """过滤模型在亮点简介前输出的规划/思考段落（含孤立 </think> 标签）。
    策略：模型的实际简介始终是最后一段，直接取最后一段。
    """
    text = re.sub(r"</think>", "", text).strip()
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    if paragraphs:
        return paragraphs[-1]
    return text


_FAREWELL_RE = re.compile(
    r"(再见|下期|下次见|感谢收听|本期播客|就到这里|拜拜|今天就聊到|以上就是今天|好了今天|好，今天)"
)


def _strip_farewell(text: str) -> str:
    """删除非末尾批次里尾部出现的道别/结束语行。"""
    lines = text.split("\n")
    while lines:
        last = lines[-1].strip()
        if last and _FAREWELL_RE.search(last):
            lines.pop()
        else:
            break
    return "\n".join(lines)


def _build_summaries_text(summaries: list[dict], start_idx: int) -> str:
    """将 summaries 列表转换为提示词文本。"""
    text = ""
    for i, s in enumerate(summaries, start_idx + 1):
        title_zh = s.get("title_zh", "")
        if title_zh:
            meta = f"中文标题：{title_zh}\n英文标题：{s['title']}"
        else:
            meta = f"标题：{s['title']}"
        if s.get("published"):
            meta += f"\n发表时间：{s['published']}"
        if s.get("journal"):
            meta += f"\n期刊：{s['journal']}"
        analysis = s["analysis"]
        text += f"### 文章 {i}\n{meta}\n\n{analysis.to_prompt_text()}\n\n"
    return text


def validate_script_coverage(script: str, expected_count) -> None:
    """校验脚本是否覆盖了每篇文章。

    summaries 传入 summaries 列表时，用文章标题关键词判断是否被讨论到（对口语脚本鲁棒，
    不依赖模型逐字写"文章 N"）；传入 int 时退回旧的"文章 N"字面标记检测（供既有测试使用）。
    missing（整篇未被提及）视为致命，保证不漏文章；weak（深度线索不足）仅警告，不阻断发布。
    """
    if isinstance(expected_count, int):
        _validate_by_markers(script, expected_count)
        return

    summaries = expected_count
    missing = find_missing_article_numbers(script, summaries)
    weak = []
    for i, summary in enumerate(summaries, 1):
        segment = _script_segment_for_article(script, i, len(summaries))
        if segment and not _contains_depth_cues(segment):
            weak.append(str(i))

    if weak:
        print(f"  [警告] 以下文章深度线索不足（不阻断发布）: {', '.join(weak)}")
    if missing:
        raise ValueError(
            "script coverage validation failed: missing articles: "
            + ", ".join(str(i) for i in missing)
        )


def _validate_by_markers(script: str, expected_count: int) -> None:
    """旧版基于"文章 N"字面标记的覆盖校验（保留以兼容既有测试）。"""
    missing = []
    weak = []
    for article_number in range(1, expected_count + 1):
        segment = _script_segment_for_article(script, article_number, expected_count)
        if not segment:
            missing.append(str(article_number))
            continue
        if not _contains_depth_cues(segment):
            weak.append(str(article_number))

    if weak:
        print(f"  [警告] 以下文章深度线索不足（不阻断发布）: {', '.join(weak)}")
    if missing:
        raise ValueError(
            "script coverage validation failed: missing articles: "
            + ", ".join(missing)
        )


_EN_STOPWORDS = {
    "using", "these", "their", "based", "which", "with", "from", "into",
    "analysis", "analyses", "study", "studies", "reveals", "reveal", "across",
    "large", "scale", "identifies", "associated", "enables", "approach",
}


def _zh_ngrams(title_zh: str, n: int = 3) -> set[str]:
    """把中文标题的连续中文字符切成 n-gram 集合，用于口语脚本覆盖检测。"""
    ngrams: set[str] = set()
    for frag in re.findall(r"[\u4e00-\u9fff]+", title_zh):
        if len(frag) < n:
            if len(frag) >= 2:
                ngrams.add(frag)
            continue
        for i in range(len(frag) - n + 1):
            ngrams.add(frag[i:i + n])
    return ngrams


def _en_keywords(title_en: str) -> list[str]:
    """英文标题里的实义长词（去停用词）。"""
    words = []
    for word in re.findall(r"[A-Za-z]{5,}", title_en):
        if word.lower() not in _EN_STOPWORDS:
            words.append(word)
    return words


def _script_covers_article(
    script: str, summary: dict, article_number: int | None = None
) -> bool:
    """判断脚本是否覆盖文章，优先使用全局文章编号，再用标题关键词兜底。"""
    if article_number is not None:
        marker = re.search(rf"(?<!\d)文章\s*{article_number}(?!\d)", script)
        if marker:
            return True

    zh_ngrams = _zh_ngrams(summary.get("title_zh", "") or "")
    if zh_ngrams:
        zh_hits = sum(1 for g in zh_ngrams if g in script)
        if zh_hits >= 2:
            return True

    en_keywords = _en_keywords(summary.get("title", "") or "")
    if en_keywords:
        script_lower = script.lower()
        en_hits = sum(1 for k in en_keywords if k.lower() in script_lower)
        if en_hits >= 2:
            return True

    # 完全没有可用标题信息时保守视为已覆盖，避免误杀
    if not zh_ngrams and not en_keywords:
        return True

    return False


def find_missing_article_numbers(
    script: str, summaries: list[dict], start_index: int = 0
) -> list[int]:
    """返回脚本中未覆盖的全局文章编号，用于批次内重试和最终校验。"""
    return [
        start_index + index + 1
        for index, summary in enumerate(summaries)
        if not _script_covers_article(
            script, summary, article_number=start_index + index + 1
        )
    ]


def format_chapter_timestamp(seconds: float) -> str:
    """将秒数向下取整为 MM:SS（<1小时）或 H:MM:SS（>=1小时）。"""
    total_sec = max(0, int(float(seconds)))
    hours, remainder = divmod(total_sec, 3600)
    mins, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def _norm_zh_text(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", text or "").lower()


def _norm_en_text(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().lower()


_RETRO_PREFIX_RE = re.compile(r"(?:回到|回顾|刚才|前面|之前).{0,6}$")


def _has_explicit_article_marker(text: str, article_num: int) -> bool:
    marker_re = re.compile(
        rf"(?<!\d)文章\s*{article_num}(?!\d|\s*(?:月|年|日|号|个|篇|项|条|次|倍|%|％))"
    )
    return any(
        not _RETRO_PREFIX_RE.search(text[: match.start()])
        for match in marker_re.finditer(text)
    )


def locate_article_start_lines(
    parsed_lines: list[dict], articles: list[dict]
) -> dict[int, int]:
    """两遍有界单调对齐：先匹配显式“文章 N”，再在相邻锚点间按标题回退。"""
    located: dict[int, int] = {}
    last_anchor = -1
    total_lines = len(parsed_lines)

    candidates = [
        [
            k
            for k in range(total_lines)
            if _has_explicit_article_marker(parsed_lines[k].get("text", ""), i + 1)
        ]
        for i in range(len(articles))
    ]
    for i, cands in enumerate(candidates):
        first_k = next((k for k in cands if k > last_anchor), None)
        if first_k is None:
            continue
        later_min = min(
            (m for j in range(i + 1, len(articles)) for m in candidates[j] if m > last_anchor),
            default=total_lines,
        )
        if first_k > later_min:
            continue
        located[i] = first_k
        last_anchor = first_k

    line_zh_norm = [_norm_zh_text(ln.get("text", "")) for ln in parsed_lines]
    line_en_norm = [_norm_en_text(ln.get("text", "")) for ln in parsed_lines]

    for i, article in enumerate(articles):
        if i in located:
            continue

        start = 0
        for prev_i in range(i - 1, -1, -1):
            if prev_i in located:
                start = located[prev_i] + 1
                break

        end = total_lines
        for next_i in range(i + 1, len(articles)):
            if next_i in located:
                end = located[next_i]
                break

        if start >= end:
            continue

        title_zh = (article.get("title_zh") or "").strip()
        title_en = (article.get("title") or "").strip()
        norm_zh = _norm_zh_text(title_zh)
        if len(norm_zh) < 4:
            norm_zh = ""
        norm_en = _norm_en_text(title_en)
        if len(norm_en) < 8:
            norm_en = ""

        zh_ngrams = _zh_ngrams(title_zh, 3) if title_zh else set()
        en_keywords = {kw.lower() for kw in _en_keywords(title_en)} if title_en else set()

        best_key = None
        best_line = None
        for k in range(start, end):
            raw_text = parsed_lines[k].get("text", "")
            zh_exact = bool(norm_zh and norm_zh in line_zh_norm[k])
            en_exact = bool(norm_en and norm_en in line_en_norm[k])
            is_female = 0 if parsed_lines[k].get("gender") == "female" else 1

            if zh_exact or en_exact:
                score = int(zh_exact) + int(en_exact)
                key = (-2, -score, is_female, k)
            else:
                zh_hits = sum(1 for g in zh_ngrams if g in raw_text) if zh_ngrams else 0
                en_hits = (
                    sum(1 for kw in en_keywords if kw in line_en_norm[k])
                    if en_keywords
                    else 0
                )
                if zh_hits < 2 and en_hits < 2:
                    continue
                key = (-1, -(zh_hits + en_hits), is_female, k)

            if best_key is None or key < best_key:
                best_key = key
                best_line = k

        if best_line is not None:
            located[i] = best_line

    return located


def assign_article_timestamps(
    script: str, articles: list[dict], line_offsets: list[float]
) -> int:
    """将 TTS 对话起始秒数对齐并写入各文章的 chapter_start，返回命中篇数。"""
    from tts_engine import parse_script

    parsed_lines = parse_script(script)
    if len(parsed_lines) != len(line_offsets):
        raise ValueError(
            f"脚本对话行数 ({len(parsed_lines)}) 与音频偏移量数量 ({len(line_offsets)}) 不一致"
        )

    located = locate_article_start_lines(parsed_lines, articles)
    for i, article in enumerate(articles):
        if i in located:
            article["chapter_start"] = format_chapter_timestamp(line_offsets[located[i]])
        else:
            article.pop("chapter_start", None)
    return len(located)


def _script_segment_for_article(script: str, article_number: int, expected_count: int) -> str:
    pattern = re.compile(rf"文章\s*{article_number}(?!\d)")
    match = pattern.search(script)
    if not match:
        return ""
    if article_number >= expected_count:
        return script[match.start():]
    next_match = re.search(rf"文章\s*{article_number + 1}(?!\d)", script[match.end():])
    if not next_match:
        return script[match.start():]
    return script[match.start(): match.end() + next_match.start()]


def _contains_depth_cues(segment: str) -> bool:
    cue_groups = (
        ("研究问题", "问题", "想回答", "关注"),
        ("方法", "数据", "样本", "使用", "分析"),
        ("结果", "发现", "显示", "提升", "降低", "揭示"),
        ("局限", "限制", "谨慎", "不能", "未明确说明"),
    )
    return all(any(cue in segment for cue in group) for group in cue_groups)


def _generate_validated_script_batch(
    prompt: str, batch: list[dict], batch_start: int
) -> str:
    """生成一个批次；发现漏文时自动重写，仍失败则安全终止发布。"""
    missing = []
    for attempt in range(1, SCRIPT_BATCH_MAX_ATTEMPTS + 1):
        attempt_prompt = prompt
        if attempt > 1:
            missing_text = ", ".join(str(i) for i in missing)
            attempt_prompt += (
                "\n\n【必须修复上一版的问题】\n"
                f"上一版遗漏了文章 {missing_text}。请完整重写本批脚本，必须逐篇讨论这些文章，"
                "并在每篇第一次出现时明确说出对应的‘文章 N’。不要省略、合并或新增文章。"
            )
            print(
                f"  [重试] 脚本批次第 {batch_start + 1}-{batch_start + len(batch)} "
                f"（第 {attempt}/{SCRIPT_BATCH_MAX_ATTEMPTS} 次，缺少文章 {missing_text}）..."
            )
        else:
            print(
                f"  生成脚本片段（第 {batch_start + 1}-{batch_start + len(batch)} 篇）..."
            )

        part = _chat(attempt_prompt)
        missing = find_missing_article_numbers(part, batch, batch_start)
        if not missing:
            return part

        if attempt < SCRIPT_BATCH_MAX_ATTEMPTS:
            print(
                "  [警告] 当前脚本批次缺少文章 "
                + ", ".join(str(i) for i in missing)
                + "，准备自动重试"
            )

    raise ValueError(
        "script batch validation failed after retries: missing articles: "
        + ", ".join(str(i) for i in missing)
    )


def generate_podcast_script(summaries: list[dict]) -> str:
    """分批生成播客对话脚本，并在批次级别校验和重试。"""
    batch_size = SCRIPT_BATCH_SIZE
    total = len(summaries)
    script_parts = []

    for batch_start in range(0, total, batch_size):
        batch = summaries[batch_start:batch_start + batch_size]
        is_first = batch_start == 0
        is_last = batch_start + len(batch) >= total

        if is_first and is_last:
            role = "这是本期播客的全部内容，需要有完整的开场白和结尾道别。"
        elif is_first:
            role = "这是本期播客的开始部分，需要有完整的开场白。结尾不要道别，因为后面还有更多文章。"
        elif is_last:
            role = "这是本期播客的最后部分，直接从文章讨论开始（不要重复开场白）。最后加一句简短的道别。"
        else:
            role = "这是本期播客的中间部分，直接从文章讨论开始（不要重复开场白）。结尾不要道别，后面还有更多文章。"

        batch_end = batch_start + len(batch)
        # 明确告知模型本批文章的全局编号范围，避免跨批独立调用时从"文章 1"重新编号
        if len(batch) == 1:
            number_note = f"本批只包含【文章 {batch_end}】（全期共 {total} 篇），必须使用编号 {batch_end}，不要从 1 重新编号。"
        else:
            number_note = (
                f"本批包含【文章 {batch_start + 1} 到 文章 {batch_end}】（全期共 {total} 篇），"
                f"必须严格使用这些全局编号，不要从 1 重新编号。"
            )
        role = f"{role} {number_note}"

        summaries_text = _build_summaries_text(batch, batch_start)
        prompt = GENERATE_PODCAST_BATCH_PROMPT.format(
            role=role,
            summaries=summaries_text,
        )
        part = _generate_validated_script_batch(prompt, batch, batch_start)
        if not is_last:
            part = _strip_farewell(part)
        script_parts.append(part)

    return "\n".join(script_parts)


def _translate_via_bilibili(client: httpx.Client, title: str) -> str:
    resp = client.post(
        BILIBILI_TRANSLATE_URL,
        headers={"User-Agent": _TRANSLATE_UA, "Content-Type": "application/json"},
        json={
            "model": BILIBILI_TRANSLATE_MODEL,
            "messages": [
                {
                    "role": "system",
                    "content": "Translate the English academic paper title into concise Simplified Chinese. Output only the translated title.",
                },
                {"role": "user", "content": title},
            ],
            "enable_thinking": False,
        },
        timeout=20,
    )
    resp.raise_for_status()
    data = resp.json()
    content = (data.get("choices") or [{}])[0].get("message", {}).get("content")
    if not content or not str(content).strip():
        raise ValueError("Bilibili 翻译返回空内容")
    cleaned = re.sub(r"<think>.*?</think>", "", str(content), flags=re.DOTALL).strip()
    if not cleaned:
        raise ValueError("Bilibili 翻译过滤思考过程后为空")
    return cleaned


def _translate_via_google_gtx(client: httpx.Client, title: str) -> str:
    resp = client.get(
        GOOGLE_GTX_TRANSLATE_URL,
        headers={"User-Agent": _TRANSLATE_UA},
        params={"client": "gtx", "sl": "en", "tl": "zh-CN", "dt": "t", "q": title},
        timeout=20,
    )
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, list) or not data or not isinstance(data[0], list):
        raise ValueError("Google Translate gtx 返回格式异常")
    translated = "".join(
        seg[0] for seg in data[0] if isinstance(seg, list) and seg and seg[0]
    ).strip()
    if not translated:
        raise ValueError("Google Translate gtx 返回空内容")
    return translated


def translate_titles(articles: list[dict]) -> dict[str, str]:
    """翻译缺失中文标题的文章（已有非空 title_zh 直接跳过，缺失项走免费接口）。"""
    translations: dict[str, str] = {}
    missing_titles: list[str] = []

    for article in articles:
        title = (article.get("title") or "").strip()
        if not title:
            continue
        existing_zh = (article.get("title_zh") or "").strip()
        if existing_zh:
            translations[title] = existing_zh
        elif title not in translations and title not in missing_titles:
            missing_titles.append(title)

    if not missing_titles:
        return translations

    with httpx.Client() as client:
        for title in missing_titles:
            try:
                translations[title] = _translate_via_bilibili(client, title)
                continue
            except Exception as e:
                print(f"  [回退] B站免费翻译失败，切换 Google gtx ({title[:40]}): {e}")

            try:
                translations[title] = _translate_via_google_gtx(client, title)
            except Exception as e:
                print(f"  [警告] Google gtx 翻译也失败，将保留英文标题 ({title[:40]}): {e}")

    return translations


def generate_episode_highlights(articles: list[dict]) -> str:
    """根据文章摘要生成本期节目亮点简介（2-3句，吸引听众）。"""
    overview = ""
    for a in articles:
        title = a.get("title_zh") or a.get("title", "")
        journal = a.get("journal", "")
        summary = a.get("summary_zh", "")
        if not title:
            continue
        line = f"- {title}"
        if journal:
            line += f"（{journal}）"
        if summary:
            line += f"：{summary[:120]}"
        overview += line + "\n"

    prompt = (
        "请根据以下科研文章列表，用2-3句话（约150-240字）概括本期播客涵盖的主要研究方向和核心内容。"
        "必须点出有代表性的物种、性状、基因或核心方法（例如具体的牛/羊/猪/作物研究、基因、工具或数据集），"
        "不要写「涵盖人类与动植物基因组学及生物信息学最新进展」这类空泛套话。"
        "语气平实，简洁客观，像播客节目的一句话介绍。"
        "不要夸张渲染，不要用「颠覆」「黑科技」等词，只输出最终段落文字，不要任何思考过程、列表或格式符号。\n\n"
        f"文章列表：\n{overview}"
    )
    return _strip_highlights_thinking(_chat_raw(prompt))


def process_articles(articles: list[dict]) -> str:
    """完整 pipeline：翻译缺失标题 → 批量/单篇总结 → 生成播客脚本。"""
    # 翻译缺失中文标题（保留 RSS 已自带的 title_zh）
    print("翻译文章标题...")
    title_map = translate_titles(articles)
    for article in articles:
        if not (article.get("title_zh") or "").strip():
            title = article.get("title", "")
            article["title_zh"] = title_map.get(title) or title_map.get(title.strip(), "")

    total = len(articles)
    analyses: dict[int, PaperAnalysis | None] = {}
    valid_entries: list[tuple[int, dict]] = []

    for index, article in enumerate(articles):
        if not (article.get("content") or "").strip():
            print(f"  [警告] 第 {index+1} 篇没有可用正文，已跳过，避免凭标题编造结果")
            analyses[index] = None
        else:
            valid_entries.append((index, article))

    batch_size = max(1, int(config.ANALYSIS_BATCH_SIZE))

    def _run_batch(batch_entries: list[tuple[int, dict]]) -> list[tuple[int, PaperAnalysis | None]]:
        if len(batch_entries) == 1:
            idx, article = batch_entries[0]
            print(f"  [{idx+1}/{total}] AI 总结: {article['title']}")
            return [(idx, _analyze_single(article, label=f"第 {idx+1} 篇"))]
        indices_desc = ", ".join(str(idx + 1) for idx, _ in batch_entries)
        print(f"  [第 {indices_desc} 篇/{total}] AI 批量总结 ({len(batch_entries)} 篇)...")
        batch_results = analyze_article_batch([article for _, article in batch_entries])
        return [(idx, analysis) for (idx, _), analysis in zip(batch_entries, batch_results)]

    if valid_entries:
        max_workers = max(1, min(int(config.AI_CONCURRENCY), len(valid_entries)))
        if max_workers == 1:
            pos = 0
            while pos < len(valid_entries):
                with _FALLBACK_LOCK:
                    use_fallback = _USE_FALLBACK
                step = (
                    max(1, int(config.FALLBACK_ANALYSIS_BATCH_SIZE))
                    if use_fallback
                    else batch_size
                )
                batch_entries = valid_entries[pos:pos + step]
                for index, analysis in _run_batch(batch_entries):
                    analyses[index] = analysis
                pos += len(batch_entries)
        else:
            batches = [
                valid_entries[start:start + batch_size]
                for start in range(0, len(valid_entries), batch_size)
            ]
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                for batch_pairs in executor.map(_run_batch, batches):
                    for index, analysis in batch_pairs:
                        analyses[index] = analysis

    summaries = []
    kept_articles = []
    for i, article in enumerate(articles):
        analysis = analyses[i]
        if analysis is None:
            continue
        article["summary_zh"] = analysis.to_summary()  # 存回 article 供亮点生成使用
        kept_articles.append(article)
        summaries.append({
            "title": article["title"],
            "title_zh": article.get("title_zh", ""),
            "published": article.get("published", ""),
            "journal": article.get("journal", ""),
            "analysis": analysis,
        })

    if not summaries:
        raise ValueError("所有文章分析均失败，无法生成播客脚本")

    skipped = total - len(summaries)
    if skipped:
        print(f"共 {total} 篇，{skipped} 篇分析失败已跳过，实际使用 {len(summaries)} 篇。")

    # 用实际保留的文章覆盖原列表，供后续亮点简介 / RSS 描述使用
    articles[:] = kept_articles

    print("生成播客对话脚本...")
    script = generate_podcast_script(summaries)
    validate_script_coverage(script, summaries)
    return script
