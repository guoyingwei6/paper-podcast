import math
import os
import shutil
import subprocess

try:
    import imageio_ffmpeg
    FFMPEG_BIN = imageio_ffmpeg.get_ffmpeg_exe()
except ImportError:
    FFMPEG_BIN = "ffmpeg"


def _resolve_ffprobe_bin() -> str:
    ffprobe_bin = shutil.which("ffprobe")
    if ffprobe_bin:
        return ffprobe_bin
    ffmpeg_dir = os.path.dirname(FFMPEG_BIN)
    if ffmpeg_dir:
        name = "ffprobe.exe" if FFMPEG_BIN.lower().endswith(".exe") else "ffprobe"
        candidate = os.path.join(ffmpeg_dir, name)
        if os.path.isfile(candidate):
            return candidate
    raise RuntimeError("未找到 ffprobe 可执行文件")


def probe_audio_duration(path: str) -> float:
    """使用 ffprobe 读取音频文件浮点时长（秒）。"""
    ffprobe_bin = _resolve_ffprobe_bin()
    result = subprocess.run(
        [
            ffprobe_bin, "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            path,
        ],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe 读取时长失败 ({path}): {result.stderr.strip()}")
    raw = result.stdout.strip()
    try:
        duration = float(raw)
    except ValueError as e:
        raise RuntimeError(f"ffprobe 返回无效时长 ({path}): {raw!r}") from e
    if not math.isfinite(duration) or duration < 0:
        raise RuntimeError(f"ffprobe 返回非法时长 ({path}): {duration!r}")
    return duration


def merge_audio(audio_files: list[str], output_path: str, silence_ms: int = 300) -> list[float]:
    """将多个 MP3 文件拼接为一个，对话间插入静音（使用 ffmpeg concat）。"""
    if not audio_files:
        raise ValueError("没有音频文件可拼接")

    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    try:
        os.remove(output_path)
    except FileNotFoundError:
        pass

    # 生成静音文件
    silence_path = os.path.join(os.path.dirname(audio_files[0]), "silence.mp3")
    silence_result = subprocess.run(
        [FFMPEG_BIN, "-y", "-f", "lavfi", "-i",
         "anullsrc=r=24000:cl=mono", "-t", str(silence_ms / 1000),
         "-c:a", "libmp3lame", "-q:a", "5", silence_path],
        capture_output=True, text=True,
    )
    if silence_result.returncode != 0:
        raise RuntimeError(f"ffmpeg 生成静音失败: {silence_result.stderr}")

    # 创建 concat 文件列表
    filelist_path = os.path.join(os.path.dirname(audio_files[0]), "filelist.txt")

    def _concat_line(path: str) -> str:
        # ffmpeg concat 语法：单引号内的单引号需转义为 '\''
        escaped = os.path.abspath(path).replace("'", "'\\''")
        return f"file '{escaped}'\n"

    with open(filelist_path, "w") as f:
        for i, filepath in enumerate(audio_files):
            if i > 0:
                f.write(_concat_line(silence_path))
            f.write(_concat_line(filepath))

    # 用 ffmpeg concat 拼接
    result = subprocess.run(
        [FFMPEG_BIN, "-y", "-f", "concat", "-safe", "0",
         "-i", filelist_path, "-c:a", "libmp3lame", "-q:a", "5", output_path],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg 错误: {result.stderr}")

    silence_us = (
        round(probe_audio_duration(silence_path) * 1_000_000)
        if len(audio_files) > 1
        else 0
    )
    line_offsets: list[float] = []
    cursor_us = 0
    for i, filepath in enumerate(audio_files):
        if i > 0:
            cursor_us += silence_us
        line_offsets.append(cursor_us / 1_000_000)
        cursor_us += round(probe_audio_duration(filepath) * 1_000_000)

    print(f"音频已保存: {output_path}")
    return line_offsets


def cleanup_temp(temp_dir: str):
    """清理临时音频文件。"""
    if os.path.exists(temp_dir):
        shutil.rmtree(temp_dir)
        print("临时文件已清理")
