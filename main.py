import argparse
import os
import subprocess
import sys
from datetime import datetime, timezone, timedelta

from config import (
    ANTHROPIC_API_KEY,
    ARTICLE_COUNT,
    GITHUB_REPO,
    OUTPUT_DIR,
    RSS_MAX_AGE_DAYS,
    RSS_URL,
)
from rss_parser import fetch_articles_content, load_covered_articles, parse_feed
from ai_generator import (
    assign_article_timestamps,
    generate_episode_highlights,
    process_articles,
    select_top_articles,
)
from tts_engine import run_tts
from audio_merger import merge_audio, cleanup_temp
import feed_generator
from feed_generator import update_feed


def publish(today, output_path, articles, highlights="", script_path=None, overwrite=False):
    """Upload MP3 (and optional script) to GitHub Releases, update feed.xml, commit and push."""
    tag = f"v{today}"
    title = f"科研播客 {today}"
    assets = [output_path]
    if script_path and os.path.exists(script_path):
        assets.append(script_path)

    # Upload to GitHub Releases
    print(f"\n📦 上传音频到 GitHub Releases ({tag})")
    result = subprocess.run(
        ["gh", "release", "create", tag, *assets,
         "--title", title, "--notes", f"科研播客 {today} 期"],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        if "already exists" in result.stderr:
            print(f"Release {tag} 已存在，上传并覆盖音频资产")
            upload_result = subprocess.run(
                ["gh", "release", "upload", tag, *assets, "--clobber"],
                capture_output=True, text=True,
            )
            if upload_result.returncode != 0:
                print(f"Release 音频上传失败: {upload_result.stderr}")
                return False
        else:
            print(f"Release 创建失败: {result.stderr}")
            return False
    else:
        print(f"Release 创建成功: https://github.com/{GITHUB_REPO}/releases/tag/{tag}")

    # Update RSS feed
    print("\n📝 更新 RSS feed")
    if overwrite:
        update_feed(today, output_path, articles, highlights, overwrite=True)
    else:
        update_feed(today, output_path, articles, highlights)

    # Commit and push feed.xml
    print("\n📤 提交并推送 feed.xml")
    project_dir = os.path.dirname(os.path.abspath(__file__))
    if not _run_required(["git", "add", "feed.xml"], cwd=project_dir):
        return False
    if not _run_required(
        ["git", "commit", "-m", f"Update feed.xml for {today}"],
        cwd=project_dir,
        allow_no_changes=True,
    ):
        return False
    if not _run_required(["git", "pull", "--rebase"], cwd=project_dir):
        return False
    if not _run_required(["git", "push"], cwd=project_dir):
        return False
    print("推送完成")
    return True


def _run_required(cmd, cwd, allow_no_changes=False):
    result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    output = f"{getattr(result, 'stdout', '')}\n{getattr(result, 'stderr', '')}"
    if allow_no_changes and "nothing to commit" in output:
        print("没有新的 feed.xml 变更需要提交")
        return True
    if result.returncode == 0:
        return True
    print(f"命令失败 ({' '.join(cmd)}): {output.strip()}")
    return False


def publish_audio_update(episode_date, output_path, script=None, line_offsets=None):
    """Overwrite MP3 asset in an existing Release and update feed.xml audio metadata."""
    tag = f"v{episode_date}"
    print(f"\n📦 上传音频到 GitHub Releases ({tag})")
    upload_result = subprocess.run(
        ["gh", "release", "upload", tag, output_path, "--clobber"],
        capture_output=True, text=True,
    )
    if upload_result.returncode != 0:
        print(f"Release 音频上传失败: {upload_result.stderr}")
        return False

    print("\n📝 原地更新 RSS feed 音频元信息")
    feed_generator.update_episode_audio(
        episode_date, output_path, script=script, line_offsets=line_offsets
    )

    print("\n📤 提交并推送 feed.xml")
    project_dir = os.path.dirname(os.path.abspath(__file__))
    if not _run_required(["git", "add", "feed.xml"], cwd=project_dir):
        return False
    if not _run_required(
        ["git", "commit", "-m", f"Update audio for {episode_date}"],
        cwd=project_dir,
        allow_no_changes=True,
    ):
        return False
    if not _run_required(["git", "pull", "--rebase"], cwd=project_dir):
        return False
    if not _run_required(["git", "push"], cwd=project_dir):
        return False
    print("推送完成")
    return True


def resynthesize_episode(episode_date, output_dir, do_publish):
    """Resynthesize audio from an existing script-{date}.txt without regenerating script or papers."""
    try:
        datetime.strptime(episode_date, "%Y-%m-%d")
    except ValueError:
        print(f"错误: 日期格式无效 ({episode_date})，应为 YYYY-MM-DD")
        sys.exit(1)

    output_path = os.path.join(output_dir, f"podcast-{episode_date}.mp3")
    script_name = f"script-{episode_date}.txt"
    script_path = os.path.join(output_dir, script_name)
    temp_dir = os.path.join(output_dir, "temp_audio")

    os.makedirs(output_dir, exist_ok=True)
    if not os.path.exists(script_path):
        tag = f"v{episode_date}"
        print(f"\n📥 从 Release {tag} 下载脚本 {script_name}")
        dl = subprocess.run(
            ["gh", "release", "download", tag, "--pattern", script_name, "--dir", output_dir, "--clobber"],
            capture_output=True, text=True,
        )
        if dl.returncode != 0 or not os.path.exists(script_path):
            print(f"下载脚本失败 ({tag}/{script_name}): {dl.stderr}")
            sys.exit(1)

    with open(script_path, "r", encoding="utf-8") as f:
        script = f.read()

    print(f"\n🔊 重跑 TTS 语音合成 ({episode_date})")
    audio_files = run_tts(script, temp_dir)
    if not audio_files:
        print(f"错误: 未能从脚本 {script_path} 解析出有效对话")
        sys.exit(1)

    print("\n🎵 音频拼接")
    line_offsets = merge_audio(audio_files, output_path)
    cleanup_temp(temp_dir)
    print(f"\n✅ 完成! 播客文件: {output_path}")

    if do_publish:
        if not publish_audio_update(
            episode_date, output_path, script=script, line_offsets=line_offsets
        ):
            sys.exit(1)


def main():
    parser = argparse.ArgumentParser(description="Paper Podcast - RSS 科研播客生成工具")
    parser.add_argument("--rss", type=str, default=RSS_URL, help="RSS 订阅地址")
    parser.add_argument("--count", type=int, default=ARTICLE_COUNT, help="处理文章数量（0=全部）")
    parser.add_argument("--output", type=str, default=OUTPUT_DIR, help="输出目录")
    parser.add_argument("--publish", action="store_true", help="上传到 GitHub Releases 并更新 RSS feed")
    parser.add_argument(
        "--overwrite-today",
        action="store_true",
        help="覆盖重建当天已发布的播客与脚本",
    )
    parser.add_argument(
        "--resynthesize-date",
        type=str,
        default="",
        help="仅基于指定日期 (YYYY-MM-DD) 已有脚本重跑 TTS 并替换音频",
    )
    args = parser.parse_args()

    resynth_date = args.resynthesize_date.strip()
    if resynth_date:
        resynthesize_episode(resynth_date, args.output, args.publish)
        return

    if not ANTHROPIC_API_KEY:
        print("错误: 请通过 .env 或环境变量 ANTHROPIC_API_KEY 指定模型 API 密钥")
        sys.exit(1)
    if not args.rss:
        print("错误: 请通过 --rss 参数或 .env 中的 RSS_URL 指定 RSS 地址")
        sys.exit(1)

    today = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    if args.publish and not args.overwrite_today and feed_generator.has_episode(today):
        print(f"今天 ({today}) 播客已发布，跳过重复生成（如需覆盖请使用 --overwrite-today）")
        sys.exit(0)
    output_path = os.path.join(args.output, f"podcast-{today}.mp3")
    script_path = os.path.join(args.output, f"script-{today}.txt")
    temp_dir = os.path.join(args.output, "temp_audio")

    # Step 1: 获取文章（全周未播初筛后再抓正文）
    print(f"\n📡 获取 RSS 文章 ({args.rss})")
    exclude_guid = f"podcast-{today}" if args.overwrite_today else None
    seen_dois, seen_titles = load_covered_articles(
        feed_generator.FEED_PATH, exclude_guid=exclude_guid
    )
    candidates = parse_feed(
        args.rss,
        0,
        max_age_days=RSS_MAX_AGE_DAYS,
        seen_dois=seen_dois,
        seen_titles=seen_titles,
    )
    print(f"从 RSS 筛选出 {len(candidates)} 篇过去 {RSS_MAX_AGE_DAYS} 天未播候选文章")
    if not candidates:
        print("没有新的未播文章，跳过本期播客生成")
        sys.exit(0)

    if args.count > 0 and len(candidates) > args.count:
        print(f"\n🎯 AI 初筛 Top {args.count} 篇文章（共 {len(candidates)} 篇候选）")
        articles = select_top_articles(candidates, args.count)
    else:
        articles = candidates

    print(f"\n📄 抓取入选文章正文 ({len(articles)} 篇)")
    fetch_articles_content(articles)

    # Step 2: AI 生成播客脚本
    print("\n🤖 AI 生成播客脚本")
    script = process_articles(articles)
    print(f"\n--- 播客脚本预览 ---\n{script[:500]}...\n")

    # 生成本期亮点简介
    print("\n✨ 生成本期亮点简介")
    highlights = generate_episode_highlights(articles)

    # 保存脚本到文件
    os.makedirs(args.output, exist_ok=True)
    with open(script_path, "w", encoding="utf-8") as f:
        f.write(script)
    print(f"脚本已保存: {script_path}")

    # Step 3: TTS 语音合成
    print("\n🔊 TTS 语音合成")
    audio_files = run_tts(script, temp_dir)

    # Step 4: 音频拼接
    print("\n🎵 音频拼接")
    line_offsets = merge_audio(audio_files, output_path)
    matched = assign_article_timestamps(script, articles, line_offsets)
    print(f"  [章节] 已对齐 {matched}/{len(articles)} 篇论文时间戳")

    # Step 5: 清理
    cleanup_temp(temp_dir)

    print(f"\n✅ 完成! 播客文件: {output_path}")

    # Step 6: 发布（可选）
    if args.publish:
        if not publish(
            today,
            output_path,
            articles,
            highlights,
            script_path=script_path,
            overwrite=args.overwrite_today,
        ):
            sys.exit(1)


if __name__ == "__main__":
    main()
