#!/usr/bin/env python3
"""Builds the Morris News Desk website into the `site/` folder.

GitHub Actions runs this at 7 AM, 7 PM and 9 PM Philippine time
(see .github/workflows/update.yml). You can also run it yourself:
    python3 build.py
"""
import json
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import newsdesk

HERE = Path(__file__).resolve().parent
OUT = HERE / "site"
PH_TIME = timezone(timedelta(hours=8))  # Philippines, no daylight saving
UPDATE_HOURS = [7, 19, 21]


def next_update():
    now = datetime.now(PH_TIME)
    for day in (0, 1):
        for h in UPDATE_HOURS:
            run = (now + timedelta(days=day)).replace(hour=h, minute=0, second=0, microsecond=0)
            if run > now:
                return run.timestamp()


def main():
    data = newsdesk.collect(force=True)
    data["nextUpdate"] = next_update()
    OUT.mkdir(exist_ok=True)
    (OUT / "news.json").write_text(json.dumps(data, separators=(",", ":")))
    for name in ("index.html", "manifest.json", "icon.svg", "icon-180.png"):
        shutil.copy(HERE / name, OUT / name)
    print(f"Built site/ with {data['count']} stories from "
          f"{data['sources'] - len(data['errors'])}/{data['sources']} sources")
    for e in data["errors"]:
        print("  feed error ->", e)


if __name__ == "__main__":
    main()
