"""Seoul delivery window and rolling history. No addresses or article text in artifacts."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import time
from zoneinfo import ZoneInfo

from article_keys import normalized_url, headline

SEOUL = ZoneInfo("Asia/Seoul")


def now():
    return dt.datetime.now(SEOUL)


def window(current):
    target = current.replace(hour=10, minute=0, second=0, microsecond=0)
    return target, target + dt.timedelta(minutes=15)


def wait_until(target):
    while True:
        remaining = (target - now()).total_seconds()
        if remaining <= 0:
            break
        time.sleep(min(remaining, 300))


def ready(current):
    """A scheduled run may start early, but should fit in the hosted job limit."""
    target, end = window(current)
    return target - dt.timedelta(hours=5, minutes=30) <= current <= end


def wait_for_send(day):
    current = now()
    target, end = window(current)
    if current.date() != day or current > end:
        raise RuntimeError("오전 발송 시간 초과. 늦은 자동 발송을 중단합니다.")
    wait_until(target)
    if now() > end:
        raise RuntimeError("오전 발송 시간 초과")


def _fingerprints(link, title):
    url, text = normalized_url(link), headline(title)
    values = []
    if url:
        values.append("url:" + url)
    # A short recurring headline is not enough to identify the same story.
    if len(text) >= 16:
        values.append("title:" + text)
    return {hashlib.sha256(v.encode()).hexdigest() for v in values}


class History:
    def __init__(self, day, path=None):
        self.day = day
        self.rows = {}
        if path and Path(path).exists():
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            for key, hashes in data.items():
                if 0 <= (day - dt.date.fromisoformat(key)).days <= 30:
                    self.rows[key] = hashes
        self.seen = {h for values in self.rows.values() for h in values}

    def sent(self):
        return self.day.isoformat() in self.rows

    def fresh(self, article):
        return self.seen.isdisjoint(_fingerprints(article.link, article.title))

    def save(self, path, articles):
        hashes = set()
        for article in articles:
            hashes.update(_fingerprints(article.link, article.title))
            for other in getattr(article, "duplicates", []):
                hashes.update(_fingerprints(other["link"], other["title"]))
        self.rows[self.day.isoformat()] = sorted(hashes)
        Path(path).write_text(json.dumps(self.rows, sort_keys=True), encoding="utf-8")


def prepare():
    # Run before checkout of dependencies or exposure of mail/API credentials.
    current = now()
    day = current.date()
    scheduled = os.getenv("GITHUB_EVENT_NAME") == "schedule"
    send = not History(day, "previous.json").sent()
    if scheduled and not ready(current):
        if send and current > window(current)[1] and Path("previous.json").exists():
            raise RuntimeError("예약 실행이 늦어 도착했습니다. 발송 기록이 없습니다.")
        send = False
    if send and scheduled:
        print("09:20 KST부터 수집, 10:00 KST부터 발송", flush=True)
        wait_until(current.replace(hour=9, minute=20, second=0, microsecond=0))
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as outputs:
        print(f"run={'yes' if send else 'no'}", file=outputs)
        print(f"day={day.isoformat()}", file=outputs)
    if not send:
        print("오늘 발송 완료 또는 자동 실행 시간 외. 추가 발송 생략.")


if __name__ == "__main__":
    prepare()
