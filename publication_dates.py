"""Cross-check search feed dates before summarizing yesterday's articles."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from ipaddress import ip_address
import json
import re
import socket
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup, ParserRejectedMarkup
from dateutil.parser import isoparse


def _day(value, tz):
    """Require a full date. Convert explicit UTC/offset times before comparing days."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    try:
        if re.match(r"^\d{4}-\d{2}-\d{2}(?:[Tt ]|$)", value):
            stamp = isoparse(value)
            return (stamp.astimezone(tz) if stamp.tzinfo else stamp).date()
        match = re.match(r"^(\d{4})[./-]\s*(\d{1,2})[./-]\s*(\d{1,2})(?!\d)", value)
        if match:
            return date(*map(int, match.groups()))
    except (ValueError, OverflowError):
        pass
    return None


def _article_nodes(data):
    # Only article nodes at the top level, in @graph or as mainEntity.
    # Never use the dates of references, comments or related stories.
    if isinstance(data, list):
        for item in data:
            yield from _article_nodes(item)
    elif isinstance(data, dict):
        kinds = data.get("@type", [])
        if isinstance(kinds, str):
            kinds = [kinds]
        if isinstance(kinds, list) and any(str(k).endswith("Article") for k in kinds):
            yield data
        for key in ("@graph", "mainEntity"):
            if key in data:
                yield from _article_nodes(data[key])


def _page_day(raw, tz):
    soup = BeautifulSoup(raw, "html.parser")
    days = set()
    for meta in soup.find_all("meta"):
        keys = {str(meta.get(k, "")).lower() for k in ("property", "name", "itemprop")}
        if keys & {"article:published_time", "datepublished", "pubdate", "publishdate",
                   "datepublishedtime", "parsely-pub-date", "og:article:published_time"}:
            days.add(_day(meta.get("content"), tz))
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            nodes = list(_article_nodes(json.loads(tag.string or "")))
        except (ValueError, RecursionError):
            continue
        if len(nodes) == 1:
            days.add(_day(nodes[0].get("datePublished"), tz))
    for selector, attr in ((".media_end_head_info_datestamp_time[data-date-time]", "data-date-time"),
                           ('[itemprop="datePublished"][datetime]', "datetime"),
                           ("time[pubdate][datetime]", "datetime")):
        node = soup.select_one(selector)
        if node:
            days.add(_day(node[attr], tz))
    # Korean press headers often have separate 입력 and 수정 labels.
    header = soup.select_one(".article-header, #article-view") or soup.select_one("article, main") or soup
    text = header.get_text(" ", strip=True)[:1200]
    match = re.search(r"(?:^|\s)(?:최초\s*입력|기사\s*입력|입력|기사등록|등록일시|게재일|승인|등록)"
                      r"\s*[:：]?\s*(\d{4}[./-]\s*\d{1,2}[./-]\s*\d{1,2})(?!\d)", text)
    if match:
        days.add(_day(match.group(1), tz))
    days.discard(None)
    return min(days, default=None)


def _path_day(link):
    # Only explicit date directories, never a year in a headline, query or article ID.
    match = re.search(r"/((?:19|20)\d{2})[/-](\d{2})[/-](\d{2})/", urlsplit(link).path)
    if match:
        try:
            return date(*map(int, match.groups()))
        except ValueError:
            pass
    return None


def _original_day(link, tz):
    # Limit network work and recheck the destination on each redirect.
    try:
        for _ in range(3):
            url = urlsplit(link)
            if (url.scheme not in ("http", "https") or not url.hostname or url.username
                    or url.port not in (None, 80, 443)):
                return None
            addresses = socket.getaddrinfo(url.hostname, None, type=socket.SOCK_STREAM)
            if not addresses or not all(ip_address(a[4][0]).is_global for a in addresses):
                return None
            with requests.get(link, headers={"User-Agent": "Mozilla/5.0 (compatible; NewsBot/1.0)"},
                              timeout=(3, 5), stream=True, allow_redirects=False) as resp:
                if resp.is_redirect:
                    link = urljoin(link, resp.headers["Location"])
                    continue
                if resp.status_code != 200 or "html" not in resp.headers.get("Content-Type", "text/html").lower():
                    return None
                raw = bytearray()
                for chunk in resp.iter_content(16384):
                    raw.extend(chunk)
                    if len(raw) >= 512 * 1024:
                        break
                return _page_day(bytes(raw), tz) if raw else None
    except (OSError, ValueError, ParserRejectedMarkup, RecursionError, LookupError):
        return None


def verify_publication_dates(articles, target, tz, debug=False):
    candidates = []
    original_links = defaultdict(set)
    earlier = set()
    for article in articles:
        day = article.published.astimezone(tz).date() if article.published.tzinfo else article.published.date()
        if day == target:
            candidates.append(article)
        if day < target:
            earlier.add(article.link)
        if urlsplit(article.link).hostname != "news.google.com":
            for key in _keys(article):
                original_links[key].add(article.link)

    # Match opaque Google links only when the same publisher and exact title
    # identify one unambiguous direct link in this collection.
    def lookup_link(article):
        if urlsplit(article.link).hostname != "news.google.com":
            return article.link
        for key in _keys(article):
            matches = original_links.get(key, set())
            if len(matches) == 1:
                return next(iter(matches))
        return None

    links = [lookup_link(a) for a in candidates]
    unique = list(dict.fromkeys(link for link in links if link and link not in earlier))
    with ThreadPoolExecutor(max_workers=4) as pool:
        checked = dict(zip(unique, pool.map(lambda url: _original_day(url, tz), unique)))

    kept = []
    unverified = 0
    for article, link in zip(candidates, links):
        if article.link in earlier or link in earlier:
            continue
        published = checked.get(link)
        if published is not None:
            if published != target:
                continue
        else:
            # Keep feed dates if a publisher blocks access. A clearly older
            # date directory is a fallback clue, allowing one day for UTC.
            path_day = _path_day(link) if link else None
            if path_day and (target - path_day).days > 1:
                continue
            unverified += 1
        kept.append(article)
    if debug:
        print(f"[발행일] {target} 후보 {len(candidates)}건, 날짜 불일치 {len(candidates)-len(kept)}건, "
              f"원문 확인 {len(kept)-unverified}건, 검색 발행일만 확인 {unverified}건 (중복 제거 전)")
    return kept


def _keys(article):
    title = " ".join(article.title.casefold().split())
    if not title:
        return
    try:
        host = urlsplit(article.publisher_url or article.link).hostname
    except ValueError:
        host = None
    if host and host != "news.google.com":
        yield "host", host.removeprefix("www."), title
    if article.source:
        yield "press", article.source.strip().casefold(), title
