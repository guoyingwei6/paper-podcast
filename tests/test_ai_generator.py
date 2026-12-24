import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import MagicMock, patch

from ai_generator import (
    _translate_via_bilibili,
    assign_article_timestamps,
    format_chapter_timestamp,
    generate_podcast_script,
    locate_article_start_lines,
    translate_titles,
    validate_script_coverage,
)


class FakeAnalysis:
    def to_prompt_text(self):
        return "研究问题：测试问题。方法：测试方法。结果：测试结果。局限：测试局限。"

    def to_summary(self):
        return "测试摘要"


class ScriptCoverageTests(unittest.TestCase):
    def test_validate_script_coverage_accepts_required_article_markers(self):
        script = """
        女: 文章 1 研究问题是热应激如何影响奶牛基因组选择，方法是GWAS。
        男: 关键结果包括准确率从0.41提升到0.58，局限是只在一个群体验证。
        女: 文章 2 研究问题是泛基因组如何帮助结构变异解释表型，方法是图基因组分析。
        男: 关键结果保留了具体比较，局限是样本量仍需扩大。
        """

        validate_script_coverage(script, expected_count=2)

    def test_validate_script_coverage_rejects_missing_article(self):
        script = """
        女: 文章 1 研究问题是热应激如何影响奶牛基因组选择，方法是GWAS。
        男: 关键结果包括准确率从0.41提升到0.58，局限是只在一个群体验证。
        """

        with self.assertRaises(ValueError):
            validate_script_coverage(script, expected_count=2)

    def test_validate_script_coverage_warns_per_article_without_depth(self):
        summaries = [
            {"title": "Alpha genome study", "title_zh": "甲基因组研究"},
            {"title": "Beta genome study", "title_zh": "乙基因组研究"},
        ]
        script = (
            "女: 文章 1 的研究问题很清楚，使用了大样本数据分析，结果显示提升明显，"
            "不过也有局限。\n男: 文章 2。"
        )

        output = StringIO()
        with redirect_stdout(output):
            validate_script_coverage(script, summaries)

        self.assertIn("文章深度线索不足", output.getvalue())
        self.assertIn("2", output.getvalue())

    def test_generate_podcast_script_retries_a_batch_with_missing_article(self):
        summaries = [
            {"title": "Alpha genome study", "title_zh": "甲基因组研究", "analysis": FakeAnalysis()},
            {"title": "Beta genome study", "title_zh": "乙基因组研究", "analysis": FakeAnalysis()},
        ]
        incomplete = "女: 文章 1 讨论 Alpha genome study。"
        complete = (
            "女: 文章 1 讨论 Alpha genome study。\n"
            "男: 文章 2 讨论 Beta genome study。"
        )

        with patch("ai_generator._chat", side_effect=[incomplete, complete]) as chat:
            script = generate_podcast_script(summaries)

        self.assertEqual(script, complete)
        self.assertEqual(chat.call_count, 2)
        self.assertIn("遗漏了文章 2", chat.call_args_list[1].args[0])

    @patch("ai_generator.generate_podcast_script", return_value="女: 文章 1 测试。")
    @patch("ai_generator.translate_titles", return_value={})
    @patch("ai_generator.analyze_article")
    def test_process_articles_retries_invalid_analysis(self, analyze, _translate, _script):
        analyze.side_effect = [ValueError("invalid JSON"), FakeAnalysis()]
        articles = [{"title": "Alpha genome study", "content": "text"}]

        from ai_generator import process_articles

        self.assertEqual(process_articles(articles), "女: 文章 1 测试。")
        self.assertEqual(analyze.call_count, 2)

    @patch("ai_generator.generate_podcast_script", return_value="女: 文章 1 测试。")
    @patch("ai_generator.translate_titles", return_value={})
    @patch("ai_generator.analyze_article")
    def test_process_articles_skips_empty_content(self, analyze, _translate, _script):
        articles = [{"title": "Alpha genome study", "content": ""}]

        with self.assertRaises(ValueError):
            from ai_generator import process_articles

            process_articles(articles)

        analyze.assert_not_called()


class TranslateTitlesTests(unittest.TestCase):
    def test_skips_articles_with_existing_title_zh_without_requests(self):
        articles = [
            {"title": "Alpha genome study", "title_zh": "甲基因组研究"},
            {"title": "Beta genome study", "title_zh": "乙基因组研究"},
        ]

        with patch("ai_generator._translate_via_bilibili") as bili, patch(
            "ai_generator._translate_via_google_gtx"
        ) as gtx:
            result = translate_titles(articles)

        self.assertEqual(
            result,
            {"Alpha genome study": "甲基因组研究", "Beta genome study": "乙基因组研究"},
        )
        bili.assert_not_called()
        gtx.assert_not_called()

    def test_bilibili_translation_success_and_strips_think_tags(self):
        articles = [{"title": "Alpha genome study"}]
        with patch(
            "ai_generator._translate_via_bilibili", return_value="甲基因组研究"
        ) as bili, patch("ai_generator._translate_via_google_gtx") as gtx:
            result = translate_titles(articles)

        self.assertEqual(result, {"Alpha genome study": "甲基因组研究"})
        bili.assert_called_once()
        gtx.assert_not_called()

        fake_resp = MagicMock()
        fake_resp.json.return_value = {
            "choices": [
                {"message": {"content": "<think>思考中</think>\n甲基因组研究"}}
            ]
        }
        fake_client = MagicMock()
        fake_client.post.return_value = fake_resp
        self.assertEqual(
            _translate_via_bilibili(fake_client, "Alpha genome study"),
            "甲基因组研究",
        )

    def test_falls_back_to_google_gtx_and_handles_both_failures(self):
        articles = [
            {"title": "Alpha genome study"},
            {"title": "Beta genome study"},
        ]

        with patch(
            "ai_generator._translate_via_bilibili",
            side_effect=[RuntimeError("bili down"), RuntimeError("bili down")],
        ), patch(
            "ai_generator._translate_via_google_gtx",
            side_effect=["甲基因组研究", RuntimeError("gtx down")],
        ):
            result = translate_titles(articles)

        self.assertEqual(result, {"Alpha genome study": "甲基因组研究"})


class ChapterTimestampTests(unittest.TestCase):
    def test_format_chapter_timestamp_boundaries(self):
        self.assertEqual(format_chapter_timestamp(-5), "00:00")
        self.assertEqual(format_chapter_timestamp(38.9), "00:38")
        self.assertEqual(format_chapter_timestamp(192.2), "03:12")
        self.assertEqual(format_chapter_timestamp(3533.9), "58:53")
        self.assertEqual(format_chapter_timestamp(3665.8), "1:01:05")

    def test_two_pass_bounded_alignment_and_tie_break(self):
        articles = [
            {"title": "First cattle paper", "title_zh": "第一篇牛研究"},
            {"title": "Sheep wool trait genetics", "title_zh": "绵羊羊毛性状调控机制"},
            {"title": "Third maize paper", "title_zh": "第三篇玉米研究"},
            {"title": "Unmentioned mystery paper", "title_zh": "完全未提及的论文", "chapter_start": "09:99"},
        ]
        script = "\n".join([
            "女: 大家好，欢迎收听。",
            "女: 文章 1 聊第一篇牛研究。",
            "男: 顺带提一句绵羊羊毛性状调控机制。",
            "女: 接下来深入看看绵羊羊毛性状调控机制。",
            "男: 文章 3 说第三篇玉米研究。",
            "女: 绵羊羊毛性状调控机制在窗口外也提到一次。",
        ])
        offsets = [0.0, 10.2, 25.0, 38.9, 62.5, 90.0]

        parsed = [
            {"gender": "female", "text": "大家好，欢迎收听。"},
            {"gender": "female", "text": "文章 1 聊第一篇牛研究。"},
            {"gender": "male", "text": "顺带提一句绵羊羊毛性状调控机制。"},
            {"gender": "female", "text": "接下来深入看看绵羊羊毛性状调控机制。"},
            {"gender": "male", "text": "文章 3 说第三篇玉米研究。"},
            {"gender": "female", "text": "绵羊羊毛性状调控机制在窗口外也提到一次。"},
        ]
        self.assertEqual(locate_article_start_lines(parsed, articles), {0: 1, 1: 3, 2: 4})

        matched = assign_article_timestamps(script, articles, offsets)
        self.assertEqual(matched, 3)
        self.assertEqual(articles[0]["chapter_start"], "00:10")
        self.assertEqual(articles[1]["chapter_start"], "00:38")
        self.assertEqual(articles[2]["chapter_start"], "01:02")
        self.assertNotIn("chapter_start", articles[3])

    def test_ngram_fallback_respects_window_and_unmatched_stays_empty(self):
        articles = [
            {"title": "Alpha paper", "title_zh": "甲研究"},
            {"title": "Siberian sturgeon aquaculture genomics", "title_zh": "西伯利亚鲟鱼水产基因组分析"},
            {"title": "Gamma paper", "title_zh": "丙研究"},
        ]
        script = "\n".join([
            "女: 文章 1 讲甲研究。",
            "男: 这里聊聊西伯利亚鲟鱼的水产育种进展。",
            "女: 文章 3 讲丙研究。",
        ])
        matched = assign_article_timestamps(script, articles, [5.0, 42.7, 100.0])
        self.assertEqual(matched, 3)
        self.assertEqual(articles[1]["chapter_start"], "00:42")

        # 窗口外命中不得跨界回退
        out_of_window = "\n".join([
            "女: 文章 1 讲甲研究。",
            "女: 文章 3 讲丙研究。",
            "男: 西伯利亚鲟鱼水产基因组分析其实出现在结尾。",
        ])
        matched = assign_article_timestamps(out_of_window, articles, [5.0, 42.7, 100.0])
        self.assertEqual(matched, 2)
        self.assertNotIn("chapter_start", articles[1])

    def test_assign_article_timestamps_raises_on_length_mismatch(self):
        script = "女: 文章 1 测试。\n男: 继续讨论。"
        with self.assertRaises(ValueError):
            assign_article_timestamps(script, [{"title": "A"}], [0.0])

    def test_anchor_ignores_classifier_suffix_and_retrospective_hijack(self):
        articles = [
            {"title": "Rice resistance genetics", "title_zh": "水稻抗性研究"},
            {"title": "Cattle population structure", "title_zh": "牛群结构研究"},
        ]
        # “文章 2 月”不得误命中，“再回到文章 1”不得抢占第 2 行吞掉文章 2
        parsed = [
            {"gender": "female", "text": "先讲水稻抗性研究。"},
            {"gender": "male", "text": "这篇文章 2 月发表，文章 2 介绍牛群结构。"},
            {"gender": "female", "text": "再回到文章 1。"},
        ]
        self.assertEqual(locate_article_start_lines(parsed, articles), {0: 0, 1: 1})

        # 仅含月份量词时不得作为文章 2 锚点
        month_only = [
            {"gender": "female", "text": "文章 1 讲水稻抗性研究。"},
            {"gender": "male", "text": "这篇文章 2 月发表。"},
        ]
        self.assertEqual(locate_article_start_lines(month_only, articles), {0: 0})

        # 无回顾词的倒序提及亦不得越过文章 2 锚点锁定
        reversed_order = [
            {"gender": "female", "text": "先讲水稻抗性研究。"},
            {"gender": "male", "text": "文章 2 介绍牛群结构。"},
            {"gender": "female", "text": "收尾再提文章 1。"},
        ]
        self.assertEqual(locate_article_start_lines(reversed_order, articles), {0: 0, 1: 1})

    def test_merge_audio_microsecond_accumulation_avoids_float_underflow(self):
        import tempfile
        from audio_merger import merge_audio

        durations = {
            "silence.mp3": 0.300,
            "a.mp3": 14.208,
            "b.mp3": 18.576,
            "c.mp3": 22.440,
            "d.mp3": 18.576,
            "e.mp3": 1.000,
        }

        def fake_run(cmd, **kwargs):
            return type("Result", (), {"returncode": 0, "stderr": ""})()

        def fake_probe(path):
            import os
            return durations[os.path.basename(path)]

        with tempfile.TemporaryDirectory() as td, patch(
            "audio_merger.subprocess.run", side_effect=fake_run
        ), patch("audio_merger.probe_audio_duration", side_effect=fake_probe):
            files = [f"{td}/{name}" for name in ("a.mp3", "b.mp3", "c.mp3", "d.mp3", "e.mp3")]
            offsets = merge_audio(files, f"{td}/out.mp3", silence_ms=300)

        self.assertEqual(offsets[4], 75.0)
        self.assertEqual(format_chapter_timestamp(offsets[4]), "01:15")


if __name__ == "__main__":
    unittest.main()
