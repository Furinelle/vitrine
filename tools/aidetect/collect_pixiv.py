#!/usr/bin/env python3
"""Collect Pixiv works for the AI-detector fine-tune through Pixiv's public ajax API (no login).

Each kept work appends one line to <out>/works.jsonl after its first-page original is saved under
<out>/raw/; every author seen gets one line in <out>/users.jsonl (profile comment included, for the
bio rules in build_dataset.py). Reruns skip works and authors already recorded.

  python3 collect_pixiv.py --out /data/aidetect/pixiv users ids.txt --per-user 30
  python3 collect_pixiv.py --out /data/aidetect/pixiv search 原神 --pages 5 --human-only
  python3 collect_pixiv.py --out /data/aidetect/pixiv search 原神 --pages 5 --ai-only
  python3 collect_pixiv.py --out /data/aidetect/pixiv search 原神 --pages 5 --before 2022-07-24
  python3 collect_pixiv.py --out /data/aidetect/pixiv describe

Requests run on --workers threads but share one pacing clock per host (--delay for www.pixiv.net,
IMAGE_GAP for i.pximg.net). A 403/429/5xx pauses every thread on that host, doubling per strike.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import argparse
import json
import pathlib
import sys
import threading
import time
from collections import Counter
import urllib.error
import urllib.parse
import urllib.request

API = "https://www.pixiv.net/ajax"
HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://www.pixiv.net/"}
MAX_IMAGE_BYTES = 50 * 1024 * 1024
IMAGE_GAP = 0.1  # i.pximg.net is a CDN with looser limits than the ajax API
PRE_2023_ID = 103_000_000  # ~2022-11; Pixiv ids are monotonic in time


class Collector:
    BACKOFF, MAX_PAUSE, TRIES = 30.0, 1800.0, 5

    def __init__(self, out: pathlib.Path, delay: float, workers: int = 1):
        self.out, self.workers = out, workers
        self.gap = {"www.pixiv.net": delay}
        self.lock = threading.Lock()
        self.next: dict[str, float] = {}  # host -> earliest start of its next request
        self.pause: dict[str, float] = {}  # host -> paused until (monotonic)
        self.strikes: dict[str, int] = {}
        (out / "raw").mkdir(parents=True, exist_ok=True)
        rows = [json.loads(line) for line in self._lines("works.jsonl")]
        self.works = {w["id"] for w in rows}
        self.per_author = Counter(w["user_id"] for w in rows)
        self.users = {json.loads(line)["user_id"] for line in self._lines("users.jsonl")}
        self.skipped: set[str] = set()

    def _lines(self, name):
        path = self.out / name
        # split on \n only: bios can hold U+2028 etc., which json.dumps(ensure_ascii=False) keeps raw
        return [line for line in path.read_text(encoding="utf-8").split("\n") if line] if path.exists() else []

    def _append(self, name, row):
        with self.lock, open(self.out / name, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def _wait(self, host: str):
        with self.lock:
            now = time.monotonic()
            start = max(now, self.next.get(host, 0.0), self.pause.get(host, 0.0))
            self.next[host] = start + self.gap.get(host, IMAGE_GAP)
        time.sleep(start - now)

    def _strike(self, host: str, why):
        # guests are throttled with 403 (Cloudflare) as often as 429, so both pause the host instead of skipping;
        # threads already waiting out a pause don't escalate it again
        with self.lock:
            now = time.monotonic()
            if self.pause.get(host, 0.0) > now:
                return
            n = self.strikes.get(host, 0)
            self.strikes[host] = n + 1
            wait = min(self.BACKOFF * 2 ** n, self.MAX_PAUSE)
            self.pause[host] = now + wait
        print(f"{host}: {why}, pausing {wait:.0f}s", file=sys.stderr, flush=True)

    def _get(self, url: str, limit: int = 8 * 1024 * 1024) -> bytes:
        host = urllib.parse.urlsplit(url).hostname
        for attempt in range(self.TRIES):
            self._wait(host)
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=60) as r:
                    data = r.read(limit + 1)
                if len(data) > limit:
                    raise ValueError(f"response over {limit} bytes: {url}")
                with self.lock:
                    self.strikes[host] = 0
                return data
            except urllib.error.HTTPError as e:
                if e.code == 404 or attempt == self.TRIES - 1:
                    raise
                self._strike(host, f"HTTP {e.code}")
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt == self.TRIES - 1:
                    raise
                self._strike(host, e)
        raise AssertionError("unreachable")

    def _each(self, fn, items) -> int:
        """Run fn over items on the worker threads; returns how many returned truthy."""
        if self.workers == 1:
            return sum(1 for r in map(fn, items) if r)
        with ThreadPoolExecutor(self.workers) as pool:
            return sum(1 for r in pool.map(fn, items) if r)

    def _json(self, path: str):
        body = json.loads(self._get(API + path))
        if body.get("error"):
            raise RuntimeError(f"{path}: {body.get('message')}")
        return body["body"]

    def user(self, user_id: str):
        with self.lock:  # claim first so two threads never fetch the same author
            if user_id in self.users:
                return
            self.users.add(user_id)
        try:
            b = self._json(f"/user/{user_id}?full=1")
        except BaseException:
            with self.lock:
                self.users.discard(user_id)
            raise
        self._append("users.jsonl", {"user_id": user_id, "name": b.get("name", ""), "comment": b.get("comment") or ""})

    def work(self, illust_id: str) -> bool:
        if illust_id in self.works or illust_id in self.skipped:
            return False
        try:
            b = self._json(f"/illust/{illust_id}")
        except (urllib.error.HTTPError, RuntimeError) as e:  # deleted, private, or still blocked after every retry
            print(f"skip {illust_id}: {e}", file=sys.stderr, flush=True)
            self.skipped.add(illust_id)
            return False
        original = (b.get("urls") or {}).get("original")
        if b.get("xRestrict") or b.get("illustType") != 0 or not original:
            self.skipped.add(illust_id)  # R-18, manga, ugoira, or no original exposed
            return False
        user_id = str(b["userId"])
        self.user(user_id)
        target = self.out / "raw" / original.rsplit("/", 1)[1]
        if not target.exists():
            data = self._get(original, MAX_IMAGE_BYTES)
            tmp = target.with_suffix(target.suffix + ".part")
            tmp.write_bytes(data)
            tmp.replace(target)
        self._append("works.jsonl", {
            "id": illust_id, "user_id": user_id, "user_name": b.get("userName", ""),
            "ai_type": b.get("aiType"), "date": b.get("createDate", ""),
            "tags": [t["tag"] for t in (b.get("tags") or {}).get("tags", [])],
            "description": b.get("description") or "",
            "pages": b.get("pageCount", 1), "file": f"raw/{target.name}",
        })
        self.works.add(illust_id)
        with self.lock:
            self.per_author[user_id] += 1
        return True

    def describe(self):
        """Backfill captions (to descriptions.jsonl) for works collected before captions were stored."""
        have = {json.loads(line)["id"] for line in self._lines("descriptions.jsonl")}
        todo = [w["id"] for w in map(json.loads, self._lines("works.jsonl")) if "description" not in w and w["id"] not in have]
        done = 0

        def one(illust_id):
            nonlocal done
            try:
                b = self._json(f"/illust/{illust_id}")
            except (urllib.error.HTTPError, RuntimeError):
                return  # deleted since
            self._append("descriptions.jsonl", {"id": illust_id, "description": b.get("description") or ""})
            with self.lock:
                done += 1
                if done % 200 == 0:
                    print(f"described {done}/{len(todo)}", flush=True)

        self._each(one, todo)

    def from_user(self, user_id: str, per_user: int):
        self.user(user_id)
        ids = sorted((self._json(f"/user/{user_id}/profile/all").get("illusts") or {}), key=int, reverse=True)
        # half newest, half from before AI declarations existed, so authors who later switch keep old samples
        old = [i for i in ids if int(i) < PRE_2023_ID]
        picked = list(dict.fromkeys(ids[: per_user // 2] + old[: per_user - per_user // 2]))
        got = self._each(self.work, picked)
        print(f"user {user_id}: {len(ids)} works, kept {got} new", flush=True)

    def from_search(self, word: str, pages: int, human_only: bool, ai_only: bool, after: str | None, before: str | None,
                    max_per_author: int = 0):
        params = {"word": word, "order": "date_d", "mode": "safe", "s_mode": "s_tag", "type": "illust"}
        if human_only:
            params["ai_type"] = "1"
        if after:
            params["scd"] = after
        if before:
            params["ecd"] = before
        for page in range(1, pages + 1):
            query = urllib.parse.urlencode({**params, "p": page})
            found = (self._json(f"/search/artworks/{urllib.parse.quote(word)}?{query}").get("illustManga") or {}).get("data") or []
            items = [x for x in found if x.get("id") and (not ai_only or x.get("aiType") == 2)]
            if max_per_author:  # build_dataset.py caps authors anyway; don't download what it would drop
                planned = Counter()
                kept = []
                for x in items:
                    uid = str(x.get("userId"))
                    if str(x["id"]) not in self.works and self.per_author[uid] + planned[uid] < max_per_author:
                        planned[uid] += 1
                        kept.append(x)
                items = kept
            got = self._each(self.work, [str(x["id"]) for x in items])
            print(f"search {word} p{page}: {len(items)} items, kept {got} new", flush=True)
            if not found:  # a page with no AI (or only capped authors) is not the end of the results
                break


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=pathlib.Path)
    ap.add_argument("--delay", type=float, default=0.4, help="seconds between ajax requests, across all workers")
    ap.add_argument("--workers", type=int, default=4)
    sub = ap.add_subparsers(dest="mode", required=True)
    u = sub.add_parser("users")
    u.add_argument("ids_file", type=pathlib.Path, help="one Pixiv user id per line")
    u.add_argument("--per-user", type=int, default=30)
    s = sub.add_parser("search")
    s.add_argument("word")
    s.add_argument("--pages", type=int, default=5, help="60 works per page")
    s.add_argument("--human-only", action="store_true", help="Pixiv's own non-AI filter (ai_type=1)")
    s.add_argument("--ai-only", action="store_true", help="keep only works declared AI (aiType=2)")
    s.add_argument("--after", help="YYYY-MM-DD")
    s.add_argument("--before", help="YYYY-MM-DD")
    s.add_argument("--max-per-author", type=int, default=0, help="skip authors who already have this many works")
    sub.add_parser("describe", help="backfill captions of works collected before captions were stored")
    args = ap.parse_args(argv)
    c = Collector(args.out, args.delay, args.workers)
    if args.mode == "describe":
        c.describe()
    elif args.mode == "users":
        for line in args.ids_file.read_text(encoding="utf-8").split():
            try:
                c.from_user(line.strip(), args.per_user)
            except (urllib.error.HTTPError, RuntimeError) as e:
                print(f"user {line}: {e}", file=sys.stderr, flush=True)
    else:
        c.from_search(args.word, args.pages, args.human_only, args.ai_only, args.after, args.before, args.max_per_author)


if __name__ == "__main__":
    main()
