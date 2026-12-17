"""RSS feed generator for Paper Podcast (iTunes/Apple Podcasts compatible)."""

import os
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

from config import (
    PODCAST_TITLE,
    PODCAST_DESCRIPTION,
    PODCAST_AUTHOR,
    PODCAST_EMAIL,
    GITHUB_REPO,
)

ITUNES_NS = "http://www.itunes.com/dtds/podcast-1.0.dtd"
FEED_PATH = os.path.join(os.path.dirname(__file__), "feed.xml")
SITE_URL = "https://podcast.guoyingwei.top"


def _release_url(filename):
    tag = filename.replace("podcast-", "v").replace(".mp3", "")
    return f"https://github.com/{GITHUB_REPO}/releases/download/{tag}/{filename}"


def _get_mp3_duration(filepath):
    """Read MP3 duration via mutagen (reads header, no full decode)."""
    try:
        from mutagen.mp3 import MP3
        duration_sec = int(MP3(filepath).info.length)
        hours, remainder = divmod(duration_sec, 3600)
        mins, secs = divmod(remainder, 60)
        if hours:
            return f"{hours}:{mins:02d}:{secs:02d}"
        return f"{mins}:{secs:02d}"
    except Exception as e:
        print(f"  [警告] 无法读取音频时长 ({filepath}): {e}")
        return "0:00"


def _get_episode_description(articles, highlights=""):
    """Generate episode description from article list (bilingual)."""
    if not articles:
        return "科研论文解读播客"
    lines = []
    for a in articles:
        title = a.get("title", "")
        title_zh = a.get("title_zh", "")
        journal = a.get("journal", "")
        published = a.get("published", "")

        if not title:
            continue

        # 构建元信息行（期刊、日期）
        meta_parts = []
        if journal:
            meta_parts.append(journal)
        if published:
            meta_parts.append(published)

        meta_line = ", ".join(meta_parts) if meta_parts else ""

        # 组装格式：元信息 + 英文标题 + 中文翻译
        article_lines = []
        if meta_line:
            article_lines.append(meta_line)
        article_lines.append(title)
        if title_zh:
            article_lines.append(title_zh)
        doi = a.get("doi", "")
        if doi:
            article_lines.append(f"https://doi.org/{doi}")

        # 添加到总列表，每篇文章之间空一行
        lines.append("\n".join(article_lines))

    if lines:
        article_list = "本期讨论文章：\n\n" + "\n\n".join(lines)
        if highlights:
            return f"{highlights}\n\n{article_list}"
        return article_list
    return "科研论文解读播客"


def _ensure_channel_metadata(channel):
    """Ensure channel link, cover image, and iTunes owner metadata stay up to date."""
    link_el = channel.find("link")
    if link_el is None:
        link_el = ET.SubElement(channel, "link")
    link_el.text = SITE_URL

    image_el = channel.find(f"{{{ITUNES_NS}}}image")
    if image_el is None:
        image_el = ET.SubElement(channel, f"{{{ITUNES_NS}}}image")
    image_el.set("href", f"{SITE_URL}/cover.jpg")

    owner_el = channel.find(f"{{{ITUNES_NS}}}owner")
    if owner_el is None:
        owner_el = ET.SubElement(channel, f"{{{ITUNES_NS}}}owner")
    name_el = owner_el.find(f"{{{ITUNES_NS}}}name")
    if name_el is None:
        name_el = ET.SubElement(owner_el, f"{{{ITUNES_NS}}}name")
    name_el.text = PODCAST_AUTHOR
    email_el = owner_el.find(f"{{{ITUNES_NS}}}email")
    if email_el is None:
        email_el = ET.SubElement(owner_el, f"{{{ITUNES_NS}}}email")
    email_el.text = PODCAST_EMAIL


def _create_channel():
    """Create a new RSS channel element."""
    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = PODCAST_TITLE
    ET.SubElement(channel, "description").text = PODCAST_DESCRIPTION
    ET.SubElement(channel, "language").text = "zh-cn"
    ET.SubElement(channel, "link").text = SITE_URL

    ET.SubElement(channel, f"{{{ITUNES_NS}}}author").text = PODCAST_AUTHOR
    owner = ET.SubElement(channel, f"{{{ITUNES_NS}}}owner")
    ET.SubElement(owner, f"{{{ITUNES_NS}}}name").text = PODCAST_AUTHOR
    ET.SubElement(owner, f"{{{ITUNES_NS}}}email").text = PODCAST_EMAIL
    ET.SubElement(channel, f"{{{ITUNES_NS}}}summary").text = PODCAST_DESCRIPTION
    ET.SubElement(channel, f"{{{ITUNES_NS}}}explicit").text = "false"
    cat = ET.SubElement(channel, f"{{{ITUNES_NS}}}category")
    cat.set("text", "Science")
    ET.SubElement(channel, f"{{{ITUNES_NS}}}image", {"href": f"{SITE_URL}/cover.jpg"})

    return rss, channel


def _add_item(channel, episode_date, mp3_path, articles, highlights=""):
    """Add an episode item to the channel."""
    filename = os.path.basename(mp3_path)
    file_size = str(os.path.getsize(mp3_path))
    audio_url = _release_url(filename)
    duration = _get_mp3_duration(mp3_path)
    description = _get_episode_description(articles, highlights)
    guid = f"podcast-{episode_date}"

    # Episode dates are Beijing dates; make the RSS instant explicit and stable.
    dt = datetime.strptime(episode_date, "%Y-%m-%d")
    dt = dt.replace(tzinfo=timezone(timedelta(hours=8)))
    pub_date = format_datetime(dt)

    item = ET.SubElement(channel, "item")
    ET.SubElement(item, "title").text = f"科研播客 - {episode_date}"
    ET.SubElement(item, "description").text = description
    ET.SubElement(item, "enclosure", {
        "url": audio_url,
        "length": file_size,
        "type": "audio/mpeg",
    })
    ET.SubElement(item, "guid", {"isPermaLink": "false"}).text = guid
    ET.SubElement(item, "pubDate").text = pub_date
    ET.SubElement(item, f"{{{ITUNES_NS}}}duration").text = duration
    ET.SubElement(item, f"{{{ITUNES_NS}}}author").text = PODCAST_AUTHOR
    ET.SubElement(item, f"{{{ITUNES_NS}}}explicit").text = "false"


def has_episode(episode_date, feed_path=None):
    """Return True if the RSS feed already contains podcast-{episode_date}."""
    path = feed_path or FEED_PATH
    if not os.path.exists(path):
        return False
    tree = ET.parse(path)
    guid_text = f"podcast-{episode_date}"
    return any(guid.text == guid_text for guid in tree.findall("./channel/item/guid"))


def update_episode_audio(episode_date, mp3_path, feed_path=None):
    """Update enclosure length and itunes:duration in-place for an existing episode."""
    ET.register_namespace("itunes", ITUNES_NS)
    ET.register_namespace("content", "http://purl.org/rss/1.0/modules/content/")

    path = feed_path or FEED_PATH
    if not os.path.exists(path):
        raise FileNotFoundError(path)

    tree = ET.parse(path)
    rss = tree.getroot()
    channel = rss.find("channel")
    if channel is None:
        raise ValueError(f"Invalid RSS feed (missing channel): {path}")

    guid_text = f"podcast-{episode_date}"
    target_item = None
    for item in channel.findall("item"):
        guid = item.find("guid")
        if guid is not None and guid.text == guid_text:
            target_item = item
            break
    if target_item is None:
        raise ValueError(f"Episode {episode_date} not found in {path}")

    filename = os.path.basename(mp3_path)
    file_size = str(os.path.getsize(mp3_path))
    audio_url = _release_url(filename)
    duration = _get_mp3_duration(mp3_path)

    enclosure_el = target_item.find("enclosure")
    if enclosure_el is None:
        enclosure_el = ET.SubElement(target_item, "enclosure")
    enclosure_el.set("url", audio_url)
    enclosure_el.set("length", file_size)
    enclosure_el.set("type", "audio/mpeg")

    duration_tag = f"{{{ITUNES_NS}}}duration"
    duration_el = target_item.find(duration_tag)
    if duration_el is None:
        duration_el = ET.SubElement(target_item, duration_tag)
    duration_el.text = duration

    ET.indent(tree, space="  ")
    tree.write(path, encoding="unicode", xml_declaration=True)
    print(f"Feed audio metadata updated: {path}")
    return path


def update_feed(episode_date, mp3_path, articles, highlights="", overwrite=False):
    """Update or create the RSS feed with a new episode.

    Args:
        episode_date: Date string in YYYY-MM-DD format.
        mp3_path: Path to the MP3 file.
        articles: List of article dicts with 'title' key.
        highlights: Optional episode highlights text to prepend to description.
        overwrite: When True, replace an existing episode item with the same date.
    """
    ET.register_namespace("itunes", ITUNES_NS)
    ET.register_namespace("content", "http://purl.org/rss/1.0/modules/content/")

    if os.path.exists(FEED_PATH):
        tree = ET.parse(FEED_PATH)
        rss = tree.getroot()
        channel = rss.find("channel")
        # Check if episode already exists
        guid_text = f"podcast-{episode_date}"
        for item in list(channel.findall("item")):
            guid = item.find("guid")
            if guid is not None and guid.text == guid_text:
                if overwrite:
                    print(f"Episode {episode_date} already exists in feed, overwriting")
                    channel.remove(item)
                    break
                print(f"Episode {episode_date} already exists in feed, skipping")
                return
    else:
        rss, channel = _create_channel()

    _ensure_channel_metadata(channel)
    _add_item(channel, episode_date, mp3_path, articles, highlights)

    # Write with XML declaration
    tree = ET.ElementTree(rss)
    ET.indent(tree, space="  ")
    tree.write(FEED_PATH, encoding="unicode", xml_declaration=True)

    print(f"Feed updated: {FEED_PATH}")
    return FEED_PATH
