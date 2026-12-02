#!/usr/bin/env python3
"""Fetch full-size originals of the Civitai images that AnimeDL-2M's civitai_subset lists (public API, no login).

The dataset's own copies are 450 px previews, too small for 1024 px training, so only its image ids are used:
  python3 collect_civitai.py --out /data/aidetect/civitai ids_Illustrious.txt ids_Pony.txt --limit 8000

Keeps still images rated None / Soft whose short side is at least 768 px, at most --max-per-author per Civitai
user. Each kept image appends one line to <out>/works.jsonl (id, user, base model, date, file); reruns skip ids
already recorded. Pacing, retries and back-off come from collect_pixiv.Collector.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import random
import sys
import urllib.error

from collect_pixiv import MAX_IMAGE_BYTES, Collector

API = "https://civitai.com/api/v1/images?imageId="
EXT = {b"\x89PNG": ".png", b"\xff\xd8\xff": ".jpg", b"RIFF": ".webp"}


def fetch(c: Collector, image_id: str, cap: int) -> bool:
    if image_id in c.works or image_id in c.skipped:
        return False
    try:
        items = json.loads(c._get(API + image_id)).get("items") or []
    except urllib.error.HTTPError:
        items = []
    x = items[0] if items else {}
    user = x.get("username") or ""
    if (x.get("type", "image") != "image" or x.get("nsfwLevel") not in ("None", "Soft")
            or min(x.get("width") or 0, x.get("height") or 0) < 768 or not user):
        c.skipped.add(image_id)
        return False
    with c.lock:  # claim the author's slot before downloading so threads don't overshoot the cap
        if c.per_author[user] >= cap:
            c.skipped.add(image_id)
            return False
        c.per_author[user] += 1
    try:
        data = c._get(x["url"], MAX_IMAGE_BYTES)
    except (urllib.error.URLError, TimeoutError, ValueError) as e:  # still failing after Collector's retries
        print(f"skip {image_id}: {e}", file=sys.stderr, flush=True)
        with c.lock:
            c.per_author[user] -= 1
        c.skipped.add(image_id)
        return False
    ext = next((e for magic, e in EXT.items() if data.startswith(magic)), None)
    if not ext:
        c.skipped.add(image_id)
        return False
    target = c.out / "raw" / f"{image_id}{ext}"
    tmp = target.with_suffix(ext + ".part")
    tmp.write_bytes(data)
    tmp.replace(target)
    c._append("works.jsonl", {"id": image_id, "user_id": user, "base_model": x.get("baseModel") or "",
                              "date": x.get("createdAt") or "", "width": x.get("width"), "height": x.get("height"),
                              "file": f"raw/{target.name}"})
    c.works.add(image_id)
    return True


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=pathlib.Path)
    ap.add_argument("ids", nargs="+", type=pathlib.Path, help="files of Civitai image ids, one per line")
    ap.add_argument("--limit", type=int, default=0, help="random sample of at most this many ids per file")
    ap.add_argument("--max-per-author", type=int, default=15)
    ap.add_argument("--delay", type=float, default=0.3, help="seconds between API requests, across all workers")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args(argv)
    c = Collector(args.out, args.delay, args.workers)
    c.gap = {"civitai.com": args.delay}
    for f in args.ids:
        ids = [i for i in f.read_text().split() if i]
        if args.limit and len(ids) > args.limit:
            ids = random.Random(0).sample(ids, args.limit)
        for start in range(0, len(ids), 500):
            got = c._each(lambda i: fetch(c, i, args.max_per_author), ids[start:start + 500])
            print(f"{f.name} {min(start + 500, len(ids))}/{len(ids)}: kept {got} new", flush=True)
    print("ALL DONE", flush=True)


if __name__ == "__main__":
    sys.exit(main())
