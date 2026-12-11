#!/usr/bin/env python3
"""Builds the Morris News Desk website into the `site/` folder.

GitHub Actions runs this at 7 AM, 7 PM and 9 PM Philippine time
(see .github/workflows/update.yml). You can also run it yourself:
    python3 build.py
"""
import json
import os
import shutil
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import newsdesk

HERE = Path(__file__).resolve().parent
OUT = HERE / "site"
PH_TIME = timezone(timedelta(hours=8))  # Philippines, no daylight saving
UPDATE_HOURS = [7, 19, 21]
KEEP_DAYS = 3  # stories stay on the site this long, so older unread news is still there


def live_news_url():
    repo = os.environ.get("GITHUB_REPOSITORY", "officialmorristeodosio-max/morris-news-desk")
    owner, name = repo.split("/")
    return f"https://{owner.lower()}.github.io/{name}/news.json"


def previous_items():
    """The stories the live site has now, so they can be kept for KEEP_DAYS."""
    try:
        req = urllib.request.Request(live_news_url() + f"?t={int(time.time())}", headers={"User-Agent": newsdesk.UA})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r).get("items", [])
    except Exception as e:
        print("  could not read previous stories (starting fresh):", e)
        return []


def merge(new, old):
    now = time.time()
    by_key = {}
    for i in old:
        i.setdefault("firstSeen", i.get("published") or now)
        by_key[i.get("link") or i.get("title")] = i
    for i in new:  # fresh copies win, but remember when we first saw the story
        k = i.get("link") or i.get("title")
        i["firstSeen"] = by_key.get(k, {}).get("firstSeen", now)
        by_key[k] = i
    cutoff = now - KEEP_DAYS * 86400
    kept = [i for i in by_key.values() if (i.get("published") or i["firstSeen"]) >= cutoff]
    return sorted(kept, key=lambda i: i.get("published") or i["firstSeen"], reverse=True)


def next_update():
    now = datetime.now(PH_TIME)
    for day in (0, 1):
        for h in UPDATE_HOURS:
            run = (now + timedelta(days=day)).replace(hour=h, minute=0, second=0, microsecond=0)
            if run > now:
                return run.timestamp()


def main():
    data = newsdesk.collect(force=True)
    fresh = data["count"]
    data["items"] = merge(data["items"], previous_items())
    data["count"] = len(data["items"])
    data["keepDays"] = KEEP_DAYS
    data["nextUpdate"] = next_update()
    OUT.mkdir(exist_ok=True)
    (OUT / "news.json").write_text(json.dumps(data, separators=(",", ":")))
    for name in ("index.html", "manifest.json", "icon.svg", "icon-180.png"):
        shutil.copy(HERE / name, OUT / name)
    print(f"Built site/ with {data['count']} stories ({fresh} from this update) from "
          f"{data['sources'] - len(data['errors'])}/{data['sources']} sources, keeping {KEEP_DAYS} days")
    for e in data["errors"]:
        print("  feed error ->", e)


if __name__ == "__main__":
    main()
