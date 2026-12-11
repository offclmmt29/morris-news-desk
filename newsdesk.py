#!/usr/bin/env python3
"""Morris News Desk: collects news articles and videos from RSS/YouTube feeds into one page.

Run:  python3 newsdesk.py      then open http://localhost:8765
No extra packages needed (Python 3.8+ standard library only).
"""
import html
import json
import re
import sys
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
FEEDS_FILE = HERE / "feeds.json"
PAGE_FILE = HERE / "index.html"
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
UPDATE_TIMES = ["07:00", "19:00", "21:00"]  # daily update times (this Mac's local time)
_next_update = {"at": 0}
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) NewsDesk/1.0"

NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "media": "http://search.yahoo.com/mrss/",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "content": "http://purl.org/rss/1.0/modules/content/",
    "dc": "http://purl.org/dc/elements/1.1/",
}

_cache = {"time": 0, "data": None}
_lock = threading.Lock()


def strip_html(text, limit=280):
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = html.unescape(re.sub(r"\s+", " ", text)).strip()
    return text[:limit] + ("…" if len(text) > limit else "")


VIDEO_JUNK = re.compile(r"subscribe|follow us|like us|facebook|twitter|instagram|tiktok|youtube|viber|http|www\.|"
                        r"#\w|watch (more|the full|full|live|our)|news programs|mondays to fridays|visit |download|"
                        r"for more|join (this|our)|\bapp\b|iwant|healthy debate|abusive language|"
                        r"breaking news and stories|livestream|stream |episodes|channel|notifications|"
                        r"\d{1,2}:\d{2}\s*([ap]m)?\s*-\s*\d{1,2}:\d{2}|saturday & sunday|[►▶☛👉📲]", re.I)
ABBREV = ("Atty Fr Dr Mr Mrs Ms Sen Rep Gen Col Gov Pres Sec Usec Asec Engr Sr Jr St No Brgy Hon Lt Sgt Maj Capt "
          "Supt Prof Vs vs Inc Co Corp Jan Feb Mar Apr Jun Jul Aug Sep Sept Oct Nov Dec Mt Ave Blvd").split()
SENT_END = re.compile(r"(?<=[.!?”\"])\s+(?=[A-Z“\"'(])")


def split_sentences(text):
    parts, buf = [], ""
    for piece in SENT_END.split(text):
        buf = (buf + " " + piece).strip()
        last = re.search(r"(\b[\w.]+)\.$", buf)
        if last and (last.group(1).split(".")[-1] in ABBREV or len(last.group(1)) == 1):
            continue  # "Atty." / "Fr." / "J." is not the end of a sentence
        parts.append(buf)
        buf = ""
    if buf:
        parts.append(buf)
    return parts


def context(raw, is_video=False, max_sentences=3, limit=420):
    """The 2-3 most useful opening sentences of an article or video description."""
    cut_by_feed = bool(re.search(r"\[(…|\.\.\.|&#8230;)\]|(…|\.\.\.)\s*$", raw or ""))
    text = re.sub(r"<(br|/p|p|/li)\b[^>]*>", "\n", raw or "", flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if is_video:  # drop promo lines: links, hashtags, "subscribe", social handles, TV schedules
        lines = [l for l in lines if not VIDEO_JUNK.search(l)]
    text = " ".join(lines)
    text = re.sub(r"https?://\S+|www\.\S+|#\w+|[=_*~\-]{3,}|\|\s*(via|video by|photo by|reporting by)\b.*?(?=$|\.)", "", text, flags=re.I)
    text = re.sub(r"The post .*? appeared first on .*?\.|Continue reading.*|Read more.*|\[(…|\.\.\.)\]", "", text, flags=re.I)
    text = re.sub(r"\s+", " ", text).strip(" |-–—")
    if not re.search(r"[A-Za-z]{3}", text):
        return ""
    out, count = "", 0
    for sent in split_sentences(text):
        if is_video and (VIDEO_JUNK.search(sent) or sent.endswith(":")):
            continue
        if re.match(r"(ALSO )?READ( MORE)?:|RELATED:|WATCH:", sent, re.I):
            break  # the rest is a link to another story
        if out and len(out) + len(sent) > limit:
            break
        out = (out + " " + sent).strip()
        count += 1
        if count >= max_sentences:
            break
    if len(out) > limit + 40:
        out, cut_by_feed = out[:limit].rsplit(" ", 1)[0], True
    if out and (cut_by_feed or out != text or out[-1].isalnum()) and out[-1] not in ".!?”\"…)":
        out += "…"
    return out


def first_img(text):
    m = re.search(r'<img[^>]+src=["\']([^"\']+)', text or "")
    return m.group(1) if m else ""


def parse_date(s):
    if not s:
        return 0
    s = s.strip()
    try:
        return parsedate_to_datetime(s).timestamp()
    except Exception:
        pass
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0


def text_of(el, path):
    found = el.find(path, NS)
    return (found.text or "").strip() if found is not None and found.text else ""


def media_thumb(el):
    for path in ("media:thumbnail", "media:group/media:thumbnail", "media:content", "media:group/media:content"):
        for m in el.findall(path, NS):
            url = m.get("url", "")
            if url and (m.get("medium") in (None, "image") or "thumbnail" in path):
                return url
    enc = el.find("enclosure")
    if enc is not None and (enc.get("type", "").startswith("image")):
        return enc.get("url", "")
    return ""


def fetch(feed):
    req = urllib.request.Request(feed["url"], headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=12) as r:
        raw = r.read()
    root = ET.fromstring(raw)
    items = []
    base = {"source": feed["name"], "category": feed.get("category", "Other"), "type": feed.get("type", "article"), "region": feed.get("region", "World")}

    if root.tag.endswith("feed"):  # Atom (YouTube uses this)
        for e in root.findall("atom:entry", NS)[:25]:
            link_el = e.find("atom:link[@rel='alternate']", NS)
            if link_el is None:
                link_el = e.find("atom:link", NS)
            link = link_el.get("href", "") if link_el is not None else ""
            vid = text_of(e, "yt:videoId")
            summary = text_of(e, "media:group/media:description") or text_of(e, "atom:summary") or text_of(e, "atom:content")
            thumb = media_thumb(e) or (f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg" if vid else first_img(summary))
            items.append({**base,
                          "title": html.unescape(text_of(e, "atom:title")),
                          "link": link,
                          "summary": context(summary, is_video=bool(vid)),
                          "image": thumb,
                          "videoId": vid,
                          "published": parse_date(text_of(e, "atom:published") or text_of(e, "atom:updated"))})
    else:  # RSS 2.0
        for it in root.iter("item"):
            if len(items) >= 25:
                break
            desc = text_of(it, "description")
            content = text_of(it, "content:encoded")
            link = text_of(it, "link")
            vid = ""
            m = re.search(r"(?:youtube\.com/watch\?v=|youtu\.be/)([\w-]{11})", link)
            if m:
                vid = m.group(1)
            items.append({**base,
                          "title": html.unescape(text_of(it, "title")),
                          "link": link,
                          "summary": context(desc if len(strip_html(desc, 10**6)) >= 200 or not content else content),
                          "image": media_thumb(it) or first_img(content) or first_img(desc),
                          "videoId": vid,
                          "published": parse_date(text_of(it, "pubDate") or text_of(it, "dc:date"))})
    fix = feed.get("fix_utc_offset_hours")
    now = time.time()
    norm = lambda t: re.sub(r"\W+", "", t).lower()
    for i in items:
        if norm(i["summary"].rstrip("…")) and norm(i["title"]).startswith(norm(i["summary"].rstrip("…"))[:60]):
            i["summary"] = ""  # the "context" only repeated the headline
        if fix and i["published"] > now + 300:  # feed wrote local time but labeled it UTC
            i["published"] -= fix * 3600
        i["published"] = min(i["published"], now)  # never show a story as from the future
    return items


def collect(force=False):
    with _lock:
        if not force and _cache["data"]:
            return _cache["data"]
    config = json.loads(FEEDS_FILE.read_text())
    feeds = config["feeds"]
    items, errors = [], []

    def safe(f):
        try:
            return fetch(f), None
        except Exception as e:
            return [], f"{f['name']}: {e.__class__.__name__}: {e}"

    with ThreadPoolExecutor(max_workers=12) as pool:
        for got, err in pool.map(safe, feeds):
            items.extend(got)
            if err:
                errors.append(err)

    seen, unique = set(), []
    for i in sorted(items, key=lambda x: x["published"], reverse=True):
        key = i["link"] or i["title"]
        if key and key not in seen:
            seen.add(key)
            unique.append(i)

    data = {"fetchedAt": time.time(), "count": len(unique), "sources": len(feeds),
            "errors": errors, "items": unique, "nextUpdate": _next_update["at"],
            "facebook": config.get("facebook_pages", [])}
    with _lock:
        _cache.update(time=time.time(), data=data)
    for e in errors:
        print("  feed error ->", e)
    return data


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            self._send(200, PAGE_FILE.read_bytes(), "text/html; charset=utf-8")
        elif path in ("/api/news", "/news.json"):
            data = collect(force="refresh=1" in self.path)
            self._send(200, json.dumps(data).encode(), "application/json")
        elif path.lstrip("/") in ("manifest.json", "icon.svg", "icon-180.png"):
            f = HERE / path.lstrip("/")
            ctype = {"json": "application/json", "svg": "image/svg+xml", "png": "image/png"}[f.suffix[1:]]
            self._send(200, f.read_bytes(), ctype)
        else:
            self._send(404, b"Not found", "text/plain")

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    print(f"Morris News Desk running at http://localhost:{PORT}  (Ctrl+C to stop)")
    def next_run():
        now = datetime.now()
        runs = []
        for day in (0, 1):
            for t in UPDATE_TIMES:
                h, m = map(int, t.split(":"))
                run = (now + timedelta(days=day)).replace(hour=h, minute=m, second=0, microsecond=0)
                if run > now:
                    runs.append(run)
        return min(runs).timestamp()

    def scheduler():
        while True:  # fetch once at start, then at each scheduled time
            _next_update["at"] = next_run()
            collect(force=True)
            print(time.strftime("  news updated %H:%M", time.localtime()) +
                  time.strftime(", next update %a %H:%M", time.localtime(_next_update["at"])), flush=True)
            while time.time() < _next_update["at"]:  # short sleeps so a Mac sleep/wake doesn't skip a run
                time.sleep(min(60, max(1, _next_update["at"] - time.time())))
    threading.Thread(target=scheduler, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
