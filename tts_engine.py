import asyncio
import os
import re
from xml.sax.saxutils import escape as xml_escape

import edge_tts
import httpx

from config import (
    AUDIO_SPEED,
    AZURE_OUTPUT_FORMAT,
    AZURE_SPEECH_KEY,
    AZURE_SPEECH_REGION,
    AZURE_VOICE_FEMALE,
    AZURE_VOICE_MALE,
    VOICE_FEMALE,
    VOICE_MALE,
)

# TTS 并发合成数
TTS_CONCURRENCY = 6
_RETRYABLE_AZURE_STATUS = frozenset({429, 500, 502, 503, 504})
_FATAL_AZURE_STATUS = frozenset({401, 402, 403})

# 匹配各种格式：女: / 女：/ **女:** / **小薇**: / 小薇: 等
FEMALE_PATTERN = re.compile(r"^[\*\s]*(?:女|小薇)[\*\s]*[：:][\*\s]*")
MALE_PATTERN = re.compile(r"^[\*\s]*(?:男|老张)[\*\s]*[：:][\*\s]*")


class AzureSpeechFatalError(RuntimeError):
    """Azure Speech 认证或计费不可恢复错误（触发后整期切换回备份引擎）。"""


def parse_script(script: str) -> list[dict]:
    """解析播客脚本，返回对话片段列表。"""
    lines = []
    for line in script.strip().splitlines():
        line = line.strip()
        if not line:
            continue
        if FEMALE_PATTERN.match(line):
            text = FEMALE_PATTERN.sub("", line).strip()
            if text:
                lines.append({"gender": "female", "text": text})
        elif MALE_PATTERN.match(line):
            text = MALE_PATTERN.sub("", line).strip()
            if text:
                lines.append({"gender": "male", "text": text})
    return lines


def _build_ssml(text: str, voice: str, rate: str) -> str:
    """构建带 XML 转义的 Azure Speech SSML 请求体。"""
    attr_entities = {"'": "&apos;", '"': "&quot;"}
    safe_voice = xml_escape(voice, attr_entities)
    safe_rate = xml_escape(rate, attr_entities)
    safe_text = xml_escape(text)
    return (
        "<speak version='1.0' xml:lang='zh-CN'>"
        f"<voice name='{safe_voice}'>"
        f"<prosody rate='{safe_rate}'>{safe_text}</prosody>"
        "</voice>"
        "</speak>"
    )


def _retry_delay(attempt: int, retry_after_header: str = "") -> float:
    raw = retry_after_header.strip()
    if raw:
        try:
            return min(30.0, max(1.0, float(raw)))
        except ValueError:
            pass
    return float(2 ** attempt)


async def synthesize_line_azure(
    client: httpx.AsyncClient,
    text: str,
    voice: str,
    rate: str,
    output_path: str,
    max_retries: int = 3,
):
    """调用 Azure AI Speech REST API 合成单段语音，带瞬时错误重试。"""
    url = f"https://{AZURE_SPEECH_REGION}.tts.speech.microsoft.com/cognitiveservices/v1"
    headers = {
        "Ocp-Apim-Subscription-Key": AZURE_SPEECH_KEY,
        "Content-Type": "application/ssml+xml",
        "X-Microsoft-OutputFormat": AZURE_OUTPUT_FORMAT,
        "User-Agent": "paper-podcast/1.0",
    }
    ssml = _build_ssml(text, voice, rate).encode("utf-8")

    for attempt in range(max_retries):
        try:
            resp = await client.post(url, headers=headers, content=ssml)
        except httpx.HTTPError as e:
            if attempt < max_retries - 1:
                wait = _retry_delay(attempt)
                print(f"  Azure TTS 网络异常 (尝试 {attempt+1}/{max_retries}): {e}, {wait:.0f}s 后重试...")
                await asyncio.sleep(wait)
                continue
            raise

        if resp.status_code == 200 and resp.content:
            with open(output_path, "wb") as f:
                f.write(resp.content)
            return

        if resp.status_code in _FATAL_AZURE_STATUS:
            raise AzureSpeechFatalError(f"HTTP {resp.status_code}: {resp.text[:200]}")

        if resp.status_code in _RETRYABLE_AZURE_STATUS or resp.status_code == 200:
            detail = "空音频响应" if resp.status_code == 200 else f"HTTP {resp.status_code}: {resp.text[:200]}"
            if attempt < max_retries - 1:
                wait = _retry_delay(attempt, resp.headers.get("Retry-After", ""))
                print(f"  Azure TTS 暂不可用 (尝试 {attempt+1}/{max_retries}): {detail}, {wait:.0f}s 后重试...")
                await asyncio.sleep(wait)
                continue
            raise RuntimeError(f"Azure Speech {detail}")

        raise RuntimeError(f"Azure Speech HTTP {resp.status_code}: {resp.text[:200]}")


async def synthesize_line(text: str, voice: str, rate: str, output_path: str, max_retries: int = 3):
    """用 Edge TTS 合成单段语音，带重试逻辑。"""
    for attempt in range(max_retries):
        try:
            communicate = edge_tts.Communicate(text, voice, rate=rate)
            await communicate.save(output_path)
            return
        except Exception as e:
            if attempt < max_retries - 1:
                wait = 2 ** attempt
                print(f"  TTS 失败 (尝试 {attempt+1}/{max_retries}): {e}, {wait}s 后重试...")
                await asyncio.sleep(wait)
            else:
                raise


async def synthesize_all(script: str, temp_dir: str) -> list[str]:
    """将播客脚本转为语音文件列表（优先 Azure Speech DragonHD，失败自动回退 edge-tts）。"""
    os.makedirs(temp_dir, exist_ok=True)
    lines = parse_script(script)
    total = len(lines)
    if not total:
        return []

    use_azure = bool(AZURE_SPEECH_KEY and AZURE_SPEECH_REGION)
    azure_state = {"disabled": not use_azure, "azure_ok": 0, "edge_ok": 0}
    semaphore = asyncio.Semaphore(TTS_CONCURRENCY)

    if use_azure:
        print(
            f"  [TTS] 主引擎: Azure Speech ({AZURE_SPEECH_REGION}, "
            f"{AZURE_VOICE_FEMALE} / {AZURE_VOICE_MALE}); 备份: edge-tts"
        )
    else:
        print("  [TTS] 未配置 Azure Speech，使用免费 edge-tts")

    async def worker(i: int, line: dict, client: httpx.AsyncClient | None) -> str:
        is_female = line["gender"] == "female"
        azure_voice = AZURE_VOICE_FEMALE if is_female else AZURE_VOICE_MALE
        edge_voice = VOICE_FEMALE if is_female else VOICE_MALE
        output_path = os.path.join(temp_dir, f"line_{i:04d}.mp3")

        async with semaphore:
            print(f"  [{i+1}/{total}] TTS: {line['text'][:30]}...")
            if client is not None and not azure_state["disabled"]:
                try:
                    await synthesize_line_azure(client, line["text"], azure_voice, AUDIO_SPEED, output_path)
                    azure_state["azure_ok"] += 1
                    return output_path
                except AzureSpeechFatalError as e:
                    if not azure_state["disabled"]:
                        print(f"  [警告] Azure Speech 鉴权/配额异常，本期后续片段切换回 edge-tts 备份: {e}")
                        azure_state["disabled"] = True
                except Exception as e:
                    print(f"  [警告] 第 {i+1} 段 Azure Speech 失败，回退 edge-tts: {e}")

            await synthesize_line(line["text"], edge_voice, AUDIO_SPEED, output_path)
            azure_state["edge_ok"] += 1
        return output_path

    if use_azure:
        timeout = httpx.Timeout(60.0, connect=15.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            results = await asyncio.gather(*(worker(i, line, client) for i, line in enumerate(lines)))
    else:
        results = await asyncio.gather(*(worker(i, line, None) for i, line in enumerate(lines)))

    print(
        f"  [TTS] 合成完成: Azure Speech {azure_state['azure_ok']}/{total} 段, "
        f"edge-tts 备份 {azure_state['edge_ok']}/{total} 段"
    )
    return results


def run_tts(script: str, temp_dir: str) -> list[str]:
    """同步入口，调用异步 TTS。"""
    return asyncio.run(synthesize_all(script, temp_dir))
