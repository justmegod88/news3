"""Offline regression checks. No credentials, network requests or mail needed."""
import datetime as dt
import os
import unittest
from unittest.mock import MagicMock, call, patch
from zoneinfo import ZoneInfo

import feedparser

import mailer
import newsletter
import publication_dates as dates
import scrapers

KST = ZoneInfo("Asia/Seoul")
DAY = dt.date(2026, 12, 24)
STAMP = dt.datetime(2026, 12, 24, 11, tzinfo=KST)


def article(path="news", stamp=STAMP):
    return scrapers.Article("아큐브 콘택트렌즈 소식", "https://press.example/" + path,
                            stamp, "신문", "2020년부터 진행해 온 콘택트렌즈 연구 결과를 공개했다.")


class PublicationDates(unittest.TestCase):
    def test_source_dates(self):
        for html, expected in [
            ('<meta property="article:published_time" content="2026-12-23T15:00:00Z">', DAY),
            ('<meta itemprop="datePublished" content="2026-12-24T15:00:00Z">', DAY + dt.timedelta(days=1)),
            ('<meta property="article:modified_time" content="2026-12-24">2021년 연구', None),
            ('<article>기사입력 2020. 1. 2 수정 2026.12.24</article>', dt.date(2020, 1, 2)),
            ('<span class="media_end_head_info_datestamp_time" data-date-time="2026-12-24 01:00"></span>', DAY),
            ('<script type="application/ld+json">{"@graph":[{"@type":"NewsArticle",'
             '"datePublished":"2023-05-01","dateModified":"2026-12-24"}]}</script>', dt.date(2023, 5, 1)),
            ('<script type="application/ld+json">{bad}</script>입력 2025.13.23', None),
            ('<meta name="pubDate" content="2026-12-24">2020-01-02 과거 연구 자료', DAY),
        ]:
            with self.subTest(html=html):
                self.assertEqual(dates._page_day(html.encode(), KST), expected)

    def test_google_updated_only_not_published(self):
        feed = feedparser.parse('<feed><entry><link href="https://press.example/news" /><title>아큐브</title><updated>2026-12-24</updated>'
                                '</entry><entry><link href="https://press.example/news" /><title>아큐브</title><published>2026-12-24</published>'
                                '<source><title>신문</title></source></entry></feed>')
        with patch("scrapers.requests.get"), patch("scrapers.feedparser.parse", return_value=feed):
            rows = scrapers.fetch_from_google_news("아큐브", "신문", KST)
        self.assertEqual(len(rows), 1)

    @patch("publication_dates._original_day", return_value=dt.date(2020, 1, 1))
    def test_google_and_naver_checked_once(self, check):
        google = article()
        google.link = "https://news.google.com/rss/articles/opaque"
        google.publisher_url = "https://www.press.example"
        naver = article()
        naver.source = "네이버뉴스"
        rows = [google, naver, naver]
        self.assertEqual(dates.verify_publication_dates(rows, DAY, KST), [])
        check.assert_called_once_with(naver.link, KST)

    @patch("publication_dates._original_day", return_value=None)
    def test_unknown_dates_and_conflicting_feed_entries(self, check):
        current = article("new?year=2019")
        old = article("2022/03/04/old")
        earlier = article("same", STAMP.replace(year=2022))
        rows = [old, current, earlier, article("same"), article("today", STAMP.replace(day=25))]
        self.assertEqual(dates.verify_publication_dates(rows, DAY, KST), [current])
        self.assertEqual(check.call_count, 2)

    @patch("publication_dates.socket.getaddrinfo", return_value=[(0, 0, 0, "", ("8.8.8.8", 0))])
    @patch("publication_dates.requests.get")
    def test_redirect_and_timeout(self, get, resolve):
        first, second = MagicMock(), MagicMock()
        first.__enter__.return_value = first
        second.__enter__.return_value = second
        first.is_redirect = True
        first.headers = {"Location": "/original"}
        second.is_redirect = False
        second.status_code = 200
        second.headers = {"Content-Type": "text/html"}
        second.iter_content.return_value = [b'<meta name="pubdate" content="2026-12-24">']
        get.side_effect = [first, second, TimeoutError()]
        self.assertEqual(dates._original_day(article().link, KST), DAY)
        self.assertIsNone(dates._original_day(article().link, KST))

    def test_render_without_old_article(self):
        cfg = {"timezone": "Asia/Seoul", "email": {"from": "bot@example.org", "to": ["to@example.org"]}}
        old, new = article("old"), article("new")
        old.title = "아큐브 과거 기사"
        with (patch("newsletter.load_config", return_value=cfg),
              patch("newsletter.fetch_all_articles", return_value=[old, new]),
              patch("scrapers._safe_now", return_value=STAMP.replace(day=25)),
              patch("publication_dates._original_day", side_effect=lambda url, tz:
                    DAY if url == new.link else dt.date(2021, 1, 1)),
              patch("newsletter.refine_article_summaries") as refine,
              patch("newsletter.summarize_overall", return_value="요약"),
              patch("newsletter.send_email_html") as send):
            newsletter.main()
        refine.assert_called_once_with([new])
        body = send.call_args.kwargs["html_body"]
        self.assertIn(new.title, body)
        self.assertNotIn(old.title, body)


@patch.dict(os.environ, {"BREVO_SMTP_USER": "dummy", "BREVO_SMTP_PASSWORD": "dummy"}, clear=True)
@patch("mailer._attach_inline_logo")
@patch("mailer.time.sleep")
@patch("mailer.smtplib.SMTP")
class Mailer(unittest.TestCase):
    def send(self):
        mailer.send_email_html("test", "test", "from@example.org", ["to@example.org"])

    def test_transient_connection_error(self, smtp, sleep, logo):
        connection = MagicMock()
        smtp.side_effect = [TimeoutError(), ConnectionResetError(), connection]
        self.send()
        self.assertEqual(sleep.call_args_list, [call(10), call(20)])
        self.assertEqual(smtp.call_args_list, [call("smtp-relay.brevo.com", 587, timeout=60)] * 3)
        connection.__enter__.return_value.sendmail.assert_called_once()

    def test_stop_after_three_failures(self, smtp, sleep, logo):
        smtp.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.send()
        self.assertEqual(smtp.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

    def test_no_retry_after_send(self, smtp, sleep, logo):
        server = smtp.return_value.__enter__.return_value
        server.sendmail.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.send()
        server.sendmail.assert_called_once()
        smtp.assert_called_once()
        sleep.assert_not_called()
