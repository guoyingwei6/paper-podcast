import unittest
import tempfile
import xml.etree.ElementTree as ET
from types import SimpleNamespace
from unittest.mock import patch

from feed_generator import (
    _add_item,
    _get_episode_description,
    _get_mp3_duration,
    parse_episode_description_articles,
    update_episode_audio,
)
from rss_parser import load_covered_articles


class EpisodeDescriptionTests(unittest.TestCase):
    def test_includes_doi_link_and_chinese_title(self):
        articles = [
            {
                "title": "Heat stress adaptation in Ethiopian zebu cattle",
                "title_zh": "埃塞俄比亚瘤牛热应激适应研究",
                "journal": "PLOS One",
                "published": "2026-09-03",
                "doi": "10.1371/journal.pone.1234567",
            }
        ]

        description = _get_episode_description(articles)

        self.assertIn("PLOS One, 2026-09-03", description)
        self.assertIn("Heat stress adaptation in Ethiopian zebu cattle", description)
        self.assertIn("埃塞俄比亚瘤牛热应激适应研究", description)
        self.assertIn("https://doi.org/10.1371/journal.pone.1234567", description)

    def test_omits_doi_line_when_missing(self):
        articles = [
            {
                "title": "Some paper",
                "title_zh": "某论文",
                "journal": "Nature",
                "published": "2026-09-02",
            }
        ]

        description = _get_episode_description(articles)

        self.assertNotIn("doi.org", description)

    def test_duration_uses_hours_for_long_episodes(self):
        try:
            import mutagen.mp3  # noqa: F401
        except ImportError:
            self.skipTest("mutagen is not installed in this test environment")

        fake_mp3 = type("MP3", (), {"info": SimpleNamespace(length=4504.2)})

        with patch("mutagen.mp3.MP3", fake_mp3):
            duration = _get_mp3_duration("episode.mp3")

        self.assertEqual("1:15:04", duration)

    def test_pub_date_is_explicit_beijing_time(self):
        with tempfile.NamedTemporaryFile(suffix=".mp3") as audio, patch(
            "feed_generator._get_mp3_duration", return_value="1:00:00"
        ):
            rss = ET.Element("rss")
            channel = ET.SubElement(rss, "channel")
            _add_item(channel, "2026-09-09", audio.name, [])

        pub_date = channel.find("item/pubDate").text

        self.assertIn("09 Sep 2026 00:00:00 +0800", pub_date)

    def test_chapter_timestamp_prefix_zh_en_and_idempotent(self):
        articles = [
            {
                "title": "Heat stress adaptation in zebu cattle",
                "title_zh": "[01:02] 瘤牛热应激适应研究",
                "journal": "PLOS One",
                "published": "2026-09-03",
                "doi": "10.1371/journal.pone.1234567",
                "chapter_start": "03:12",
            },
            {
                "title": "00:45 16:9 imaging ratio study",
                "title_zh": "",
                "journal": "Nature",
                "published": "2026-09-04",
                "chapter_start": "1:01:05",
            },
        ]

        description = _get_episode_description(articles)

        self.assertIn(
            "PLOS One, 2026-09-03\n"
            "Heat stress adaptation in zebu cattle\n"
            "03:12 瘤牛热应激适应研究\n"
            "https://doi.org/10.1371/journal.pone.1234567",
            description,
        )
        self.assertIn("1:01:05 16:9 imaging ratio study", description)
        self.assertNotIn("01:02", description)
        self.assertNotIn("00:45", description)

    def test_update_episode_audio_refreshes_chapters_and_preserves_legacy_list(self):
        structured_desc = (
            "本期亮点。\n\n"
            "本期讨论文章：\n\n"
            "Nucleic Acids Research\n"
            "PigBiobank 2.0 knowledgebase\n"
            "PigBiobank 2.0 知识库\n"
            "https://doi.org/10.1093/nar/gkag1196\n\n"
            "Nature, 2026-12-20\n"
            "16:9 cattle phenotyping\n"
            "https://doi.org/10.1038/s41586-026-00001-1"
        )
        legacy_desc = "本期讨论文章：\n- Legacy item one\n- Legacy item two"

        rss_xml = f"""<?xml version='1.0' encoding='utf-8'?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
  <channel>
    <item>
      <title>科研播客 - 2026-12-21</title>
      <description>{structured_desc}</description>
      <guid isPermaLink="false">podcast-2026-12-21</guid>
      <enclosure url="https://example.com/a.mp3" length="1" type="audio/mpeg" />
      <itunes:duration>0:01</itunes:duration>
    </item>
    <item>
      <title>科研播客 - 2026-02-14</title>
      <description>{legacy_desc}</description>
      <guid isPermaLink="false">podcast-2026-02-14</guid>
      <enclosure url="https://example.com/b.mp3" length="1" type="audio/mpeg" />
      <itunes:duration>0:01</itunes:duration>
    </item>
  </channel>
</rss>
"""
        script = "女: 文章 1 聊 PigBiobank。\n男: 文章 2 聊 16:9 cattle phenotyping。"
        with tempfile.NamedTemporaryFile(mode="w", suffix=".xml", encoding="utf-8") as feed_file, \
                tempfile.NamedTemporaryFile(suffix=".mp3") as audio, \
                patch("feed_generator._get_mp3_duration", return_value="2:05"):
            feed_file.write(rss_xml)
            feed_file.flush()
            audio.write(b"mp3")
            audio.flush()

            update_episode_audio(
                "2026-12-21", audio.name, feed_path=feed_file.name,
                script=script, line_offsets=[38.4, 125.9],
            )
            update_episode_audio(
                "2026-02-14", audio.name, feed_path=feed_file.name,
                script=script, line_offsets=[38.4, 125.9],
            )

            tree = ET.parse(feed_file.name)
            items = {i.findtext("guid"): i.findtext("description") for i in tree.findall("./channel/item")}

        self.assertIn("00:38 PigBiobank 2.0 知识库", items["podcast-2026-12-21"])
        self.assertIn("02:05 16:9 cattle phenotyping", items["podcast-2026-12-21"])
        self.assertTrue(items["podcast-2026-12-21"].startswith("本期亮点。\n\n本期讨论文章：\n\n"))
        self.assertEqual(items["podcast-2026-02-14"], legacy_desc)
        self.assertEqual(parse_episode_description_articles(legacy_desc)[1], [])

    def test_load_covered_articles_strips_chapter_prefix_from_english_titles(self):
        rss_xml = """<?xml version='1.0' encoding='utf-8'?>
<rss version="2.0">
  <channel>
    <item>
      <guid>podcast-2026-12-21</guid>
      <description>本期讨论文章：

Nature, 2026-12-20
03:12 English Only Paper Title
https://doi.org/10.1038/s41586-026-00001-1

Science, 2026-12-19
[1:01:05] Bracketed Timestamp Paper

Cell, 2026-12-18
16:9 ratio study in livestock

PLOS One, 2026-12-17
Normal Untimestamped Title
00:45 正常中文标题</description>
    </item>
  </channel>
</rss>
"""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".xml", encoding="utf-8") as feed_file:
            feed_file.write(rss_xml)
            feed_file.flush()
            dois, titles = load_covered_articles(feed_file.name)

        self.assertIn("10.1038/s41586-026-00001-1", dois)
        self.assertIn("english only paper title", titles)
        self.assertIn("bracketed timestamp paper", titles)
        self.assertIn("16:9 ratio study in livestock", titles)
        self.assertIn("normal untimestamped title", titles)

    def test_journal_timestamp_pair_extra_urls_and_unparseable_warning(self):
        from contextlib import redirect_stdout
        from io import StringIO

        desc = (
            "本期摘要。\n\n"
            "本期讨论文章：\n\n"
            "Nature\n"
            "03:12 English Only Study\n"
            "https://example.org/preprint-123"
        )
        highlights, articles = parse_episode_description_articles(desc)
        self.assertEqual(len(articles), 1)
        self.assertEqual(articles[0]["journal"], "Nature")
        self.assertEqual(articles[0]["title"], "English Only Study")
        self.assertEqual(articles[0]["chapter_start"], "03:12")
        self.assertEqual(articles[0]["extra_urls"], ["https://example.org/preprint-123"])
        self.assertEqual(_get_episode_description(articles, highlights), desc)

        rss_xml = """<?xml version='1.0' encoding='utf-8'?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
  <channel>
    <item>
      <guid>podcast-2026-12-22</guid>
      <description>本期讨论文章：

Nature
03:12 English Only Study</description>
      <enclosure url="https://example.com/c.mp3" length="1" type="audio/mpeg" />
      <itunes:duration>0:01</itunes:duration>
    </item>
    <item>
      <guid>podcast-2026-12-23</guid>
      <description>本期讨论文章：

Line one
Line two
Line three
Unexpected fourth line</description>
      <enclosure url="https://example.com/d.mp3" length="1" type="audio/mpeg" />
      <itunes:duration>0:01</itunes:duration>
    </item>
  </channel>
</rss>
"""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".xml", encoding="utf-8") as feed_file, \
                tempfile.NamedTemporaryFile(suffix=".mp3") as audio, \
                patch("feed_generator._get_mp3_duration", return_value="1:00"):
            feed_file.write(rss_xml)
            feed_file.flush()
            audio.write(b"mp3")
            audio.flush()

            dois, titles = load_covered_articles(feed_file.name)
            self.assertEqual(dois, set())
            self.assertIn("english only study", titles)
            self.assertNotIn("nature", titles)

            out = StringIO()
            with redirect_stdout(out):
                update_episode_audio(
                    "2026-12-23", audio.name, feed_path=feed_file.name,
                    script="女: 文章 1 测试。", line_offsets=[10.0],
                )
            self.assertIn("[警告]", out.getvalue())
            tree = ET.parse(feed_file.name)
            desc_23 = next(
                i.findtext("description")
                for i in tree.findall("./channel/item")
                if i.findtext("guid") == "podcast-2026-12-23"
            )
            self.assertIn("Unexpected fourth line", desc_23)


if __name__ == "__main__":
    unittest.main()
