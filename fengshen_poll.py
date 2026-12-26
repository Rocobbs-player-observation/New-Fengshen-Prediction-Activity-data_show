"""Collect public guesses from the official Discuz thread and publish aggregate data."""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from itertools import product
import json
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlparse

from bs4 import BeautifulSoup
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

THREAD_ID = 166433
THREAD_URL = f"https://17roco.gamebbs.qq.com/forum.php?mod=viewthread&tid={THREAD_ID}"
START = datetime(2026, 12, 18)
END = datetime(2027, 1, 1)  # End is exclusive, forum timestamps use Beijing time.
ORIGINAL_PID = 3045617
MAX_PAGES = 2000
CHOICES = {
    "animal": {"A": "蝙蝠形", "B": "象形", "C": "鱼形", "D": "蛇形", "E": "虎形"},
    "artifact": {"A": "耒耜", "B": "司南", "C": "虎符", "D": "鼎", "E": "浑天仪"},
    "attribute": {"A": "萌+毒", "B": "毒+幽灵", "C": "幽灵+萌", "D": "机械+幽灵", "E": "萌+机械"},
}
TRIPLE = re.compile(r"(?<![A-Z])([A-E])\s*[-—·.,，、/｜|]?\s*([A-E])\s*[-—·.,，、/｜|]?\s*([A-E])(?![A-Z])", re.I)
PID = re.compile(r"^post_(\d+)$")
UID = re.compile(r"(?:[?&])uid=(\d+)")
PAGE = re.compile(r"[?&]page=(\d+)")
DATE = re.compile(r"\d{4}-\d{1,2}-\d{1,2} \d{1,2}:\d{2}(?::\d{2})?")


def make_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(total=3, connect=3, read=3, backoff_factor=1, status_forcelist=(429, 500, 502, 503, 504))
    session.mount("https://", HTTPAdapter(max_retries=retry, pool_maxsize=4))
    session.headers.update({
        "User-Agent": "FengshenPoll/1.0 (+public-aggregate; requests; contact via repository)",
        "Accept-Language": "zh-CN,zh;q=0.9",
    })
    return session


def fetch_page(page: int, timeout: int = 25) -> str:
    # A session is created per task; requests.Session is not shared between threads.
    with make_session() as session:
        response = session.get(THREAD_URL, params={"page": page}, timeout=timeout)
        response.raise_for_status()
        if urlparse(response.url).hostname != "17roco.gamebbs.qq.com":
            raise ValueError(f"Unexpected redirect on page {page}: {response.url}")
        response.encoding = "utf-8"  # The site serves UTF-8 but may omit charset in headers.
        return response.text


def parse_page_count(soup: BeautifulSoup) -> int:
    numbers = [1]
    for el in soup.select(".pg [title]"):
        match = re.search(r"共\s*(\d+)\s*页", el.get("title", ""))
        if match:
            numbers.append(int(match.group(1)))
    for link in soup.select(".pg a[href]"):
        match = PAGE.search(link.get("href", ""))
        if match:
            numbers.append(int(match.group(1)))
    count = max(numbers)
    if not 1 <= count <= MAX_PAGES:
        raise ValueError(f"Unreasonable page count: {count}")
    return count


def parse_vote(text: str) -> str | None:
    text = " ".join(text.upper().split())
    if len(text) > 400:
        return None  # Announcement / pasted option table, not a single guess.
    codes = {"".join(m.groups()) for m in TRIPLE.finditer(text)}
    if len(codes) > 1:
        return None  # Multiple guesses in one comment are ambiguous.
    if len(codes) == 1:
        return next(iter(codes))
    # Accept a labeled answer with separate category letters.
    labels = (r"(?:动物原型|动物)", r"(?:礼器原型|礼器)", r"(?:属性组合|属性|系别)")
    found = []
    for label in labels:
        matches = set(re.findall(label + r"\s*[:：=为选是]?\s*([A-E])(?![A-Z])", text))
        if len(matches) != 1:
            break
        found.append(next(iter(matches)))
    if len(found) == 3:
        return "".join(found)
    # Accept three exact Chinese choice names (including order-insensitive attributes).
    found = []
    normalized = text.replace("＋", "+").replace(" ", "")
    for category in ("animal", "artifact", "attribute"):
        matches = []
        for code, name in CHOICES[category].items():
            if category == "attribute":
                pieces = name.split("+")
                if name in normalized or "+".join(reversed(pieces)) in normalized:
                    matches.append(code)
            elif name in normalized:
                matches.append(code)
        if len(matches) != 1:
            break
        found.append(matches[0])
    return "".join(found) if len(found) == 3 else None


def parse_page(html: str, page: int) -> tuple[BeautifulSoup, list[dict]]:
    soup = BeautifulSoup(html, "html.parser")
    title = soup.select_one("#thread_subject")
    if not title or "奉神竞猜活动" not in title.get_text(" ", strip=True):
        raise ValueError(f"Page {page} is not the expected public thread (login/captcha/layout change?)")
    posts = []
    for div in soup.select("#postlist div[id^='post_']"):
        match = PID.fullmatch(div.get("id", ""))
        if not match:
            continue
        pid = int(match.group(1))
        if pid == ORIGINAL_PID:
            continue
        body = div.select_one(f"#postmessage_{pid}")
        author = div.select_one("td.pls .authi a[href*='uid=']")
        stamp = div.select_one(f"#authorposton{pid}")
        if not body or not author or not stamp:
            continue
        user_match = UID.search(author.get("href", ""))
        # Discuz has served the timestamp as a titled span, a title on the
        # authorposton node, and plain visible text. Accept each form while
        # still requiring a recognizable date before counting the post.
        date_sources = [stamp.get("title", "")]
        date_sources.extend(node.get("title", "") for node in stamp.select("[title]"))
        date_sources.append(stamp.get_text(" ", strip=True))
        date_match = next((match for source in date_sources if (match := DATE.search(source))), None)
        if not user_match or not date_match:
            continue
        # Don't interpret somebody else's words in a quote as this author's vote.
        for ignored in body.select(".quote, blockquote, .sign, .pstatus, script, style"):
            ignored.decompose()
        text = body.get_text(" ", strip=True)
        when = datetime.strptime(date_match.group(), "%Y-%m-%d %H:%M:%S" if len(date_match.group()) == 19 else "%Y-%m-%d %H:%M")
        posts.append({"pid": pid, "uid": user_match.group(1), "when": when, "vote": parse_vote(text)})
    if not posts and page != 1:
        raise ValueError(f"Page {page} yielded no replies; site layout may have changed")
    return soup, posts


def build_snapshot(pages: dict[int, str], fetched_at: datetime | None = None) -> dict:
    if 1 not in pages:
        raise ValueError("Missing first page")
    first, _ = parse_page(pages[1], 1)
    total_pages = parse_page_count(first)
    if set(pages) != set(range(1, total_pages + 1)):
        raise ValueError(f"Incomplete scan: expected {total_pages} pages, got {len(pages)}")
    reply_text = first.select_one("#postlist .hm")
    reply_match = re.search(r"回复\s*[:：]?\s*(\d+)", reply_text.get_text(" ", strip=True)) if reply_text else None
    all_posts: dict[int, dict] = {}
    for number in sorted(pages):
        _, posts = parse_page(pages[number], number)
        for post in posts:
            all_posts[post["pid"]] = post
    eligible = [p for p in all_posts.values() if START <= p["when"] < END]
    valid = [p for p in eligible if p["vote"]]
    latest: dict[str, dict] = {}
    for post in valid:
        old = latest.get(post["uid"])
        if old is None or (post["when"], post["pid"]) > (old["when"], old["pid"]):
            latest[post["uid"]] = post
    votes = Counter(p["vote"] for p in latest.values())
    combos = [{"code": "".join(bits), "count": votes["".join(bits)]} for bits in product("ABCDE", repeat=3)]
    marginals = {
        category: [{"code": code, "label": label, "count": sum(n for vote, n in votes.items() if vote[i] == code)}
                   for code, label in choices.items()]
        for i, (category, choices) in enumerate(CHOICES.items())
    }
    now = fetched_at or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("fetched_at must have a timezone")
    return {
        "schema_version": 1,
        "source_url": THREAD_URL,
        "generated_at": now.isoformat(timespec="seconds"),
        "forum_timezone": "Asia/Shanghai",
        "activity_period": "2026-12-18 至 2026-12-31（含）",
        "pages_scanned": total_pages,
        "forum_reply_count": int(reply_match.group(1)) if reply_match else None,
        "scanned_replies": len(all_posts),
        "eligible_replies": len(eligible),
        "recognized_replies": len(valid),
        "unrecognized_replies": len(eligible) - len(valid),
        "superseded_replies": len(valid) - len(latest),
        "unique_votes": len(latest),
        "marginals": marginals,
        "combinations": combos,
    }


def collect(timeout: int = 25, workers: int = 3) -> dict:
    first = fetch_page(1, timeout)
    soup, _ = parse_page(first, 1)
    count = parse_page_count(soup)
    print(f"Found {count} pages; reading public replies...", file=sys.stderr)
    pages = {1: first}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(fetch_page, i, timeout): i for i in range(2, count + 1)}
        for future in as_completed(futures):
            number = futures[future]
            pages[number] = future.result()  # Failure aborts publication.
    # If new pages appeared during the scan, include them before publishing.
    refreshed = fetch_page(1, timeout)
    new_count = parse_page_count(parse_page(refreshed, 1)[0])
    if new_count > count:
        if new_count > MAX_PAGES:
            raise ValueError("Page count exceeded limit")
        for number in range(count + 1, new_count + 1):
            pages[number] = fetch_page(number, timeout)
        count = new_count
    pages[1] = refreshed
    return build_snapshot(pages)


def _history_entry(snapshot: dict) -> dict:
    # Keep the trend dataset aggregate-only: no UID, post ID, or comment text.
    return {
        "generated_at": snapshot["generated_at"],
        "unique_votes": snapshot["unique_votes"],
        "combinations": [
            {"code": item["code"], "count": item["count"]}
            for item in snapshot["combinations"]
        ],
    }


def _read_history(path: Path) -> list[dict]:
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("schema_version") != 1 or not isinstance(payload.get("snapshots"), list):
            return []
        valid = []
        for item in payload["snapshots"]:
            if not isinstance(item, dict) or not item.get("generated_at") or not isinstance(item.get("combinations"), list):
                continue
            valid.append(item)
        return valid[-500:]
    except (OSError, json.JSONDecodeError, AttributeError):
        return []


def _javascript_assignment(name: str, payload: dict) -> str:
    serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    # Only aggregates enter JavaScript; escaping also protects a future schema extension.
    safe = serialized.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return f"window.{name} = {safe};\n"


def save_snapshot(snapshot: dict, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    history = _read_history(destination / "history.json")
    history.append(_history_entry(snapshot))
    # A rerun can reuse the same generated timestamp; replace that point instead of duplicating it.
    deduped = {item["generated_at"]: item for item in history}
    history = [deduped[key] for key in sorted(deduped)][-500:]
    history_payload = {"schema_version": 1, "snapshots": history}
    files = {
        "poll.json": json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n",
        "poll.js": _javascript_assignment("FENGSHEN_POLL", snapshot),
        "history.json": json.dumps(history_payload, ensure_ascii=False, indent=2) + "\n",
        "history.js": _javascript_assignment("FENGSHEN_HISTORY", history_payload),
    }
    for filename, text in files.items():
        target = destination / filename
        temporary = target.with_suffix(target.suffix + ".tmp")
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(target)


def main() -> int:
    parser = argparse.ArgumentParser(description="Aggregate public guesses on the official Fengshen thread")
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parent / "data")
    parser.add_argument("--timeout", type=int, default=25)
    parser.add_argument("--workers", type=int, choices=range(1, 5), metavar="1-4", default=3)
    parser.add_argument("--from-html", type=Path, help="Use a complete folder of page1.html, page2.html... for offline verification")
    args = parser.parse_args()
    try:
        if args.from_html:
            raw = {}
            for file in args.from_html.glob("page*.html"):
                m = re.fullmatch(r"page(\d+)\.html", file.name)
                if m:
                    raw[int(m.group(1))] = file.read_text(encoding="utf-8")
            snapshot = build_snapshot(raw)
        else:
            snapshot = collect(args.timeout, args.workers)
        save_snapshot(snapshot, args.output)
        print(f"Updated {args.output}: {snapshot['unique_votes']} unique guesses across {snapshot['pages_scanned']} pages")
        return 0
    except (requests.RequestException, ValueError, OSError) as error:
        print(f"Update failed; previous data kept: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())


