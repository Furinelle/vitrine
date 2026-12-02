#!/usr/bin/env python3
"""Collect captions and author bios for the gallery's own works, as text evidence for AI detection (no login).

Input is a D1 export of live works (see build_dataset.py --gallery-works). Writes to --out:
  pixiv_works.jsonl  caption, Pixiv tags and aiType of each Pixiv work
  users.jsonl        Pixiv author bios (same format as collect_pixiv.py)
  x_users.jsonl      X author bios, from api.fxtwitter.com
X and Douyin captions are already the gallery titles; Douyin bios need signed API calls and are not collected.
Reruns skip what is already recorded.

  python3 collect_gallery_text.py gallery_works.json --out /data/aidetect/gallery_text
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
import urllib.error

from collect_pixiv import Collector

FXTWITTER = "https://api.fxtwitter.com/"


class TextCollector(Collector):
    def __init__(self, out: pathlib.Path, delay: float, workers: int):
        super().__init__(out, delay, workers)
        self.gap["api.fxtwitter.com"] = 1.0
        self.pixiv_done = {json.loads(line)["id"] for line in self._lines("pixiv_works.jsonl")}
        self.x_done = {json.loads(line)["handle"].lower() for line in self._lines("x_users.jsonl")}

    def pixiv_work(self, illust_id: str):
        if illust_id in self.pixiv_done:
            return
        try:
            b = self._json(f"/illust/{illust_id}")
        except (urllib.error.HTTPError, RuntimeError) as e:  # deleted or private since it was ingested
            print(f"skip pixiv {illust_id}: {e}", file=sys.stderr, flush=True)
            return
        user_id = str(b["userId"])
        self.user(user_id)
        self._append("pixiv_works.jsonl", {
            "id": illust_id, "user_id": user_id, "ai_type": b.get("aiType"), "date": b.get("createDate", ""),
            "tags": [t["tag"] for t in (b.get("tags") or {}).get("tags", [])], "description": b.get("description") or "",
        })

    def x_user(self, handle: str):
        if handle.lower() in self.x_done:
            return
        try:
            u = json.loads(self._get(FXTWITTER + handle)).get("user") or {}
        except (urllib.error.HTTPError, ValueError) as e:  # suspended / renamed accounts 404
            print(f"skip x {handle}: {e}", file=sys.stderr, flush=True)
            return
        self._append("x_users.jsonl", {"handle": handle, "id": u.get("id"), "description": u.get("description") or ""})


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("works", type=pathlib.Path, help="gallery_works.json")
    ap.add_argument("--out", required=True, type=pathlib.Path)
    ap.add_argument("--delay", type=float, default=0.4, help="seconds between Pixiv ajax requests")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args(argv)
    works = json.loads(args.works.read_text(encoding="utf-8"))
    c = TextCollector(args.out, args.delay, args.workers)
    pixiv = sorted({w["source_id"] for w in works if w["source"] == "pixiv"})
    handles = sorted({w["author_url"].rstrip("/").rsplit("/", 1)[1] for w in works if w["source"] == "x" and w["author_url"]})
    print(f"pixiv works {len(pixiv)}, x authors {len(handles)}", flush=True)
    c._each(c.pixiv_work, pixiv)
    c._each(c.x_user, handles)
    print("done", flush=True)


if __name__ == "__main__":
    main()
