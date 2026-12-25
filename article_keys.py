"""Stable article identity shared by filtering, grouping and delivery history."""
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


def normalized_url(link):
    if not link:
        return ""
    p = urlsplit(link.strip())
    # Preserve idxno, no, articleId and any unfamiliar publisher identifiers.
    params = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
              if not k.lower().startswith("utm_") and k.lower() not in
              {"fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid"}]
    return urlunsplit((p.scheme or "https", p.netloc.lower(), p.path.rstrip("/"),
                       urlencode(sorted(params)), ""))


def headline(title):
    text = re.sub(r"^\s*\[(?:단독|속보|종합|보도자료|포토)\]\s*", "", title or "")
    return re.sub(r"\s+", " ", text.casefold()).strip()


def different_updates(a, b):
    # Similar headlines with different dates, amounts or follow-up labels are distinct.
    def details(title):
        return re.findall(r"\d+(?:\.\d+)?|후속|정정|추가|연장|취소|철회|발표|결과|마감", title)
    return details(a) != details(b)
