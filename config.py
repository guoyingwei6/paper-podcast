import os
from dotenv import load_dotenv

load_dotenv()


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name, "")
    if not value:
        return default
    try:
        return int(value)
    except ValueError as e:
        raise ValueError(f"环境变量 {name} 必须是整数，当前值: {value!r}") from e


# Anthropic API
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
ANTHROPIC_BASE_URL = os.getenv("ANTHROPIC_BASE_URL", "https://api.anthropic.com")
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-5-20250929")

# RSS
RSS_URL = os.getenv("RSS_URL", "")
ARTICLE_COUNT = _env_int("ARTICLE_COUNT", 5)
RSS_MAX_AGE_DAYS = _env_int("RSS_MAX_AGE_DAYS", 7)

# AI 并发与限流
AI_CONCURRENCY = _env_int("AI_CONCURRENCY", 1)
AI_REQUEST_INTERVAL = float(os.getenv("AI_REQUEST_INTERVAL", "4.5") or "4.5")
ANALYSIS_BATCH_SIZE = _env_int("ANALYSIS_BATCH_SIZE", 3)
AI_REASONING_EFFORT = os.getenv("AI_REASONING_EFFORT", "").strip()

# 备用模型（主模型额度耗尽或不可用时显式切换）
FALLBACK_API_KEY = os.getenv("FALLBACK_API_KEY", "").strip()
FALLBACK_BASE_URL = os.getenv("FALLBACK_BASE_URL", "").strip()
FALLBACK_MODEL = os.getenv("FALLBACK_MODEL", "").strip()
FALLBACK_REQUEST_INTERVAL = float(os.getenv("FALLBACK_REQUEST_INTERVAL", "13") or "13")
FALLBACK_ANALYSIS_BATCH_SIZE = _env_int("FALLBACK_ANALYSIS_BATCH_SIZE", 3)

# TTS
AUDIO_SPEED = os.getenv("AUDIO_SPEED", "+10%")
VOICE_FEMALE = "zh-CN-XiaoxiaoNeural"
VOICE_MALE = "zh-CN-YunyangNeural"

# Azure AI Speech（配置 AZURE_SPEECH_KEY 与 AZURE_SPEECH_REGION 时作为主 TTS，失败自动回退 edge-tts）
AZURE_SPEECH_KEY = os.getenv("AZURE_SPEECH_KEY", "").strip()
AZURE_SPEECH_REGION = os.getenv("AZURE_SPEECH_REGION", "").strip()
AZURE_VOICE_FEMALE = os.getenv("AZURE_VOICE_FEMALE", "zh-CN-Xiaochen:DragonHDLatestNeural").strip()
AZURE_VOICE_MALE = os.getenv("AZURE_VOICE_MALE", "zh-CN-Yunfan:DragonHDLatestNeural").strip()
AZURE_OUTPUT_FORMAT = os.getenv("AZURE_OUTPUT_FORMAT", "audio-24khz-96kbitrate-mono-mp3").strip()

# 输出目录
OUTPUT_DIR = os.getenv("OUTPUT_DIR", "output")

# 播客元数据
PODCAST_TITLE = "Paper Podcast - 科研播客"
PODCAST_DESCRIPTION = "AI 生成的科研论文解读播客，由两位动物基因组学博士主持"
PODCAST_AUTHOR = "Paper Podcast"
PODCAST_EMAIL = os.getenv("PODCAST_EMAIL", "guoyingwei6@outlook.com")
GITHUB_REPO = "guoyingwei6/paper-podcast"
