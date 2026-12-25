import datetime as dt
import os
from pathlib import Path
import tempfile
import unittest
from contextlib import chdir
from unittest.mock import patch, MagicMock

import delivery
import newsletter
import scrapers
from categorizer import categorize_articles
from delivery import History, SEOUL

NOW = dt.datetime(2026, 12, 25, 9, 20, tzinfo=SEOUL)
TODAY = NOW.date()


def row(n, title="콘택트렌즈 안전 착용을 위한 안내 자료", summary=""):
    return scrapers.Article(title, f"https://press.example/articleView.html?idxno={n}",
                            NOW - dt.timedelta(days=1), "신문", summary)


class Collection(unittest.TestCase):
    def test_url_and_campaign(self):
        first = row(10, "난시렌즈 신제품 발표")
        other = row(11, "안경원 세미나 개최")
        tracked = row(10, "다시 공유한 보도자료")
        tracked.link += "&utm_source=example#x"
        self.assertEqual(scrapers.deduplicate_articles([first, tracked, other]), [first, other])

    def test_followup_stays(self):
        stories = [row(10, "아큐브 콘택트렌즈 캠페인 전국 30개 지점 참여"),
                   row(11, "아큐브 콘택트렌즈 캠페인 전국 90개 지점 참여")]
        self.assertEqual(newsletter.dedupe_and_group_articles(stories), stories)

    def test_industry_context(self):
        for title in ["아큐브 콘택트렌즈 착용 문화 캠페인", "콘택트렌즈 구매 고객 선물 증정",
                      "렌즈 제조사 신규 생산시설 투자", "안경원 고객관리 스타트업 출시"]:
            self.assertFalse(scrapers.should_exclude_article(title), title)
        for title in ["콘택트렌즈 관련주 주가 급등", "무신사 패션 브랜드", "다비치 신곡 발표",
                      "반도체 시설 투자", "선물시장 전망", "아큐브 주식 투자자 관심"]:
            self.assertTrue(scrapers.should_exclude_article(title), title)

    def test_categories_and_ad(self):
        stories = [row(1, "존슨앤드존슨 비전 신제품 공개", "광고"), row(2)]
        groups = categorize_articles(stories)
        self.assertEqual(groups.acuvue, stories[:1])
        self.assertEqual(groups.other, stories[1:])
        self.assertFalse(newsletter._has_summary(stories[0]))

    @patch("scrapers._safe_now", return_value=NOW)
    @patch("scrapers.requests.get")
    def test_naver_paging(self, get, clock):
        def page(days):
            response = MagicMock()
            response.json.return_value = {"items": [
                {"pubDate": NOW.replace(day=day).strftime("%a, %d %b %Y %H:%M:%S %z"),
                 "title": "콘택트렌즈 착용", "link": f"https://press.example/{day}"} for day in days]}
            return response
        cfg = {"naver_client_id": "dummy", "naver_client_secret": "dummy", "naver_api_display": 2}
        get.side_effect = [page([25, 24]), page([24, 23])]
        rows = scrapers.fetch_from_naver_openapi("렌즈", "신문", SEOUL, cfg=cfg)
        self.assertEqual(sum(a.published.day == 24 for a in rows), 2)
        self.assertEqual([c.kwargs["params"]["start"] for c in get.call_args_list], [1, 3])
        get.reset_mock()
        get.side_effect = [page([25, 24])] * 8
        scrapers.fetch_from_naver_openapi("렌즈", "신문", SEOUL, pages=10, cfg=cfg)
        self.assertEqual(get.call_count, 8)

    @patch("scrapers._safe_now", return_value=NOW)
    @patch("scrapers.requests.get")
    def test_naver_web_without_credentials(self, get, clock):
        get.return_value.text = '''<div class="news_wrap"><a class="news_tit"
            href="https://press.example/a">콘택트렌즈 사용 안내</a><span class="info">1일 전</span></div>'''
        rows = scrapers.fetch_from_naver_news("렌즈", "신문", SEOUL, pages=1)
        self.assertEqual(rows[0].published.day, 24)

    @patch("scrapers.fetch_from_google_news", return_value=[])
    def test_repeat_sources(self, fetch):
        cfg = {"keywords": ["아큐브", "아큐브"], "news_sources": [
            {"name": "신문", "host": "press.example"}, {"name": "신문", "host": "www.press.example"}]}
        scrapers.fetch_all_articles(cfg)
        fetch.assert_called_once()


class Delivery(unittest.TestCase):
    def test_preparation_window(self):
        for hour, minute, expected in [(1, 43, False), (4, 47, True), (9, 59, True),
                                       (10, 0, True), (10, 16, False), (14, 0, False)]:
            self.assertIs(delivery.ready(NOW.replace(hour=hour, minute=minute)), expected)

    def test_backups_only_run_in_morning(self):
        with (tempfile.TemporaryDirectory() as folder, chdir(folder),
              patch.dict(os.environ, {"GITHUB_EVENT_NAME": "schedule", "GITHUB_OUTPUT": "result"}),
              patch("delivery.now", return_value=NOW.replace(hour=16)),
              patch("delivery.wait_until") as wait):
            delivery.prepare()
            self.assertIn("run=no", Path("result").read_text())
            wait.assert_not_called()
            History(TODAY - dt.timedelta(days=1)).save("previous.json", [])
            with self.assertRaises(RuntimeError):
                delivery.prepare()
            with patch("delivery.now", return_value=NOW.replace(hour=6)):
                delivery.prepare()
            wait.assert_called_once_with(NOW)
            History(TODAY).save("previous.json", [])
            with patch("delivery.now", return_value=NOW.replace(hour=10)):
                delivery.prepare()
            self.assertEqual(Path("result").read_text().count("run=yes"), 1)

    @patch("delivery.time.sleep")
    def test_no_early_send(self, sleep):
        ten = NOW.replace(hour=10, minute=0)
        with patch("delivery.now", side_effect=[NOW, ten - dt.timedelta(seconds=9), ten, ten]):
            delivery.wait_for_send(TODAY)
        sleep.assert_called_once_with(9)
        with patch("delivery.now", return_value=NOW.replace(hour=13)):
            with self.assertRaises(RuntimeError):
                delivery.wait_for_send(TODAY)

    def test_rolling_history(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sample.json"
            History(TODAY).save(path, [row(1)])
            self.assertNotIn("콘택트렌즈", path.read_text())
            self.assertNotIn("press.example", path.read_text())
            self.assertTrue(History(TODAY, path).sent())
            later = History(TODAY + dt.timedelta(days=30), path)
            self.assertFalse(later.fresh(row(1, "제목 변경")))
            self.assertFalse(later.fresh(row(2)))
            self.assertTrue(later.fresh(row(3, "콘택트렌즈 착용 가이드 후속 보도")))
            self.assertTrue(History(TODAY + dt.timedelta(days=31), path).fresh(row(1)))

    def test_scheduled_render_then_backup(self):
        day = dt.datetime.now(SEOUL).date()
        stories = [row(1, "아큐브 전면광고", "광고"), row(2)]
        cfg = {"email": {"from": "art@example.org", "to": ["test@example.org"]}}
        with (tempfile.TemporaryDirectory() as folder, chdir(folder),
              patch.dict(os.environ, {"NEWS3_DAY": day.isoformat(), "GITHUB_EVENT_NAME": "schedule"}),
              patch("newsletter.load_config", return_value=cfg),
              patch("newsletter.fetch_all_articles", return_value=stories),
              patch("newsletter.filter_yesterday_articles", side_effect=lambda a, cfg: a),
              patch("newsletter.refine_article_summaries"),
              patch("newsletter.summarize_overall", return_value="요약"),
              patch("newsletter.wait_for_send") as wait,
              patch("newsletter.send_email_html") as send):
            Path("template_newsletter.html").write_text(Path(__file__).with_name("template_newsletter.html").read_text())
            newsletter.main()
            wait.assert_called_once_with(day)
            html = send.call_args.kwargs["html_body"]
            self.assertIn("기타 콘택트렌즈 산업 뉴스", html)
            self.assertIn("아큐브 전면광고", html)
            self.assertNotIn("시각 경험을 주제로", html)
            Path("history.json").rename("previous.json")
            newsletter.main()
            send.assert_called_once()
