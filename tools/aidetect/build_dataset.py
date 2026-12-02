#!/usr/bin/env python3
"""Label, split and export training images for the Slopscan fine-tune.

Label rules (decided 2026-10-30):
  AI      = the picture's main body was generated, even if retouched afterwards by hand or in PS.
  human   = Pixiv aiType=1; anything posted before 2022-07-25 (no anime AI existed yet);
            authors whose bio refuses AI or whose linked Pixiv account declares only non-AI works.
  pending = 2022-07-25..2022-12-31 without a declaration (kept as human only if Slopscan < 0.1).
Gallery works (--gallery-works, captions and bios from collect_gallery_text.py --gallery-text):
  AI      = AI生成 tag, Pixiv aiType=2, or title / caption / tags / author bio that say AI;
  human   = Pixiv aiType=1, or a title / caption / tag / bio that refuses AI;
  text_human = drawing-process words (板绘, procreate, 线稿, ...), kept as human only if Slopscan < 0.42;
  the rest = pending_human (human only if Slopscan < 0.1). Other works of an author with AI works are dropped.
Authors whose bio forbids machine learning in general only go to the test split.

Splits are derived from hashes of author and work keys, so runs on different machines agree:
  test_regression  works from the 475-image benchmark (--regression manifest.json)
  test_noml        authors whose bio forbids any machine learning
  test_newauthor   15% of authors, never trained on
  test_core        20% of the works of core authors (followed / in the gallery)
  test_civitai     15% of Civitai authors (AI only: recall on generators outside Pixiv / X)
  val              10% of the remaining works
  train            the rest

  python3 build_dataset.py --pixiv /data/aidetect/pixiv --core-pixiv core_users.txt \
      --regression manifest.json --out /data/aidetect/out_pixiv
  python3 build_dataset.py --x ~/aidetect-data/x --pixiv-meta pixiv_meta/ \
      --gallery-works gallery_works.json --gallery-text gallery_text/ \
      --regression manifest.json --out ~/aidetect-data/out_x
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import pathlib
import re
import sys
import urllib.parse
import urllib.request
from collections import Counter, defaultdict

OLD = "2022-07-25"   # SD (2022-08) and NovelAI (2022-10) came after this
DECL = "2023-01-01"  # end of the window filtered with Slopscan
SIDE = 1056
MIN_SIDE = 512
CAP_CORE, CAP_OTHER = 30, 15
GALLERY = "https://gallery.fontaine.blue/media/"

_AI = r"(?<![A-Za-z])AI(?![A-Za-z])"  # \b fails next to CJK text, and "SAI"/"PAINT" must not match
_ML = r"(機械学習|machine[\s-]?learning|データセット|dataset)"
NO_ML = re.compile(rf"{_ML}.{{0,15}}(禁止|不可|NG)|(禁止|\bno\b|don'?t|do\s+not|prohibit\w*|forbid\w*|not\s+allowed).{{0,30}}{_ML}", re.I)
NO_AI = re.compile(
    rf"{_AI}\s*学習|学習\s*禁止|無断\s*{_AI}|{_AI}.{{0,8}}?(禁止|不可|NG|お断り)|禁止\s*{_AI}|拒绝\s*{_AI}|不接受\s*{_AI}|"
    rf"\bno[\s_-]*{_AI}|\bnot\s+(an?\s+)?{_AI}|{_AI}[\s-]*free|human[\s-]*(made|artist)|"
    rf"(don'?t|do\s+not|never|prohibit\w*|forbid\w*)\b.{{0,30}}{_AI}|手描き|纯手绘|非\s*{_AI}|{_AI}\s*(不使用|未使用)",
    re.I)
AI = re.compile(
    rf"{_AI}\s*(art|artist|illust\w*|イラスト|絵|生成|作品|画像|generated|グラビア|绘画|繪|creator)|"
    r"(?<![A-Za-z])AI_?art|NovelAI|(?<![A-Za-z])NAI\d?(?![A-Za-z])|Stable\s*Diffusion|(?<![A-Za-z])SDXL|PixAI|niji\s*journey|Midjourney|AIGC",
    re.I)
# drawing-process words: weaker than a refusal (AI accounts borrow them), so Slopscan still has to agree
HUMAN = re.compile(
    r"板[绘繪]|手[绘繪]|手書き|手描き|procreate|clip\s*studio|(?<![A-Za-z])CSP(?![A-Za-z])|[绘繪作画畫]+过程|メイキング|"
    r"time[\s-]*lapse|speed\s*paint|线稿|線画|草稿|落書き|ラクガキ|[涂塗][鸦鴉]|厚[涂塗]|摸鱼|(?<![A-Za-z])WIP(?![A-Za-z])", re.I)
PIXIV_LINK = re.compile(r"pixiv(?:\.net/(?:en/)?(?:users/|member\.php\?id=)|\s*(?:id)?\s*[:：]?\s*)(\d{3,10})", re.I)
GAMES = {
    "原神": ("原神", "genshin"), "星铁": ("スターレイル", "星穹铁道", "starrail", "星穹鐵道"),
    "绝区零": ("ゼンレスゾーンゼロ", "绝区零", "絕區零", "zenless"), "鸣潮": ("鳴潮", "鸣潮", "wutheringwaves", "wuthering"),
}


def bio_class(text: str | None) -> str | None:
    """no_ml > no_ai > ai: refusals mention "AI" too, so they must win."""
    text = text or ""
    if NO_ML.search(text):
        return "no_ml"
    if NO_AI.search(text):
        return "no_ai"
    if AI.search(text):
        return "ai"
    return None


def game_of(tags) -> str:
    joined = " ".join(tags).lower()
    return next((g for g, keys in GAMES.items() if any(k.lower() in joined for k in keys)), "其他")


def bucket(key: str) -> int:
    return int(hashlib.sha1(key.encode()).hexdigest()[:8], 16) % 100


def split_of(row, regression: set[str], no_ml: bool) -> str:
    if row.get("bench") or row["work"] in regression:
        return "test_regression"
    if no_ml:
        return "test_noml"
    if bucket("a:" + row["author"]) < 15:
        return "test_civitai" if row.get("source") == "civitai" else "test_newauthor"
    w = bucket("w:" + row["work"])
    if row.get("source") == "civitai":  # extra AI from other generators: train on it, never let it shape val
        return "train"
    if row["core"] and w < 20:
        return "test_core"
    return "val" if w < 30 else "train"


def by_date(date: str) -> str | None:
    """Label for a work with no declaration, from its date alone."""
    if date < OLD:
        return "0"
    if date < DECL:
        return "pending_human"
    return None


def read_jsonl(path: pathlib.Path):
    """Split on \\n only: Pixiv bios can hold U+2028 and friends, which str.splitlines() treats as line breaks."""
    return [json.loads(line) for line in path.read_text(encoding="utf-8").split("\n") if line]


def pixiv_rows(root: pathlib.Path, core: set[str]):
    users = {u["user_id"]: u for u in read_jsonl(root / "users.jsonl")}
    extra = root / "descriptions.jsonl"  # captions backfilled for works collected before they were stored
    captions = {d["id"]: d["description"] for d in read_jsonl(extra)} if extra.exists() else {}
    for w in read_jsonl(root / "works.jsonl"):
        bio = bio_class(users.get(w["user_id"], {}).get("comment"))
        caption = re.sub(r"<[^>]+>", " ", w.get("description") or captions.get(w["id"]) or "")
        text = bio_class(" ".join(w["tags"]) + " " + caption)  # work tags and caption
        date = w["date"][:10]
        if w["ai_type"] == 2:
            label, ev = "1", "pixiv_decl_ai"
        elif w["ai_type"] == 1:
            # declared non-AI yet tagged / captioned as AI: the declaration is suspect, use neither way
            label, ev = (None, "") if text == "ai" else ("0", "pixiv_decl_human")
        elif text == "ai":
            label, ev = "1", "pixiv_text_ai"  # undeclared (pre-2022-11 or unset) but tagged / captioned AI
        else:
            label, ev = by_date(date), "date"
            if bio == "ai" and label != "0":
                label = None
        if label is None:
            continue
        yield {"file": str(root / w["file"]), "label": label, "source": "pixiv", "author": f"pixiv:{w['user_id']}",
               "work": f"pixiv:{w['id']}", "game": game_of(w["tags"]), "date": date,
               "core": w["user_id"] in core, "evidence": ev, "bio": bio}


def civitai_rows(root: pathlib.Path):
    """collect_civitai.py output: every image is AI; the author is the Civitai user."""
    for w in read_jsonl(root / "works.jsonl"):
        yield {"file": str(root / w["file"]), "label": "1", "source": "civitai", "author": f"civitai:{w['user_id']}",
               "work": f"civitai:{w['id']}", "game": "其他", "date": w["date"][:10], "core": False,
               "evidence": f"civitai:{w['base_model']}", "bio": None}


def pixiv_human_authors(meta: pathlib.Path | None) -> set[str]:
    """Pixiv users with at least 3 declared works, all declared non-AI."""
    if not meta:
        return set()
    decl = defaultdict(Counter)
    for w in read_jsonl(meta / "works.jsonl"):
        decl[w["user_id"]][w["ai_type"]] += 1
    return {u for u, c in decl.items() if c[1] >= 3 and not c[2]}


def x_rows(root: pathlib.Path, pixiv_human: set[str]):
    tweets = []
    for meta in root.rglob("*.json"):
        m = json.loads(meta.read_text(encoding="utf-8"))
        if m.get("num", 1) != 1 or m.get("category") != "twitter":
            continue
        image = meta.with_suffix("")  # gallery-dl writes <image>.json next to <image>
        if image.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"} and image.exists():  # not videos
            tweets.append((m, image))
    ai_authors = set()
    rows = []
    for m, image in tweets:
        a = m.get("author") or m.get("user") or {}
        text = " ".join([m.get("content") or "", " ".join(m.get("hashtags") or [])])
        tweet, bio = bio_class(text), bio_class(a.get("description"))
        link = PIXIV_LINK.search(a.get("description") or "")
        date = str(m.get("date", ""))[:10]
        author = f"x:{a.get('id')}"
        if tweet == "ai" or bio == "ai":
            label, ev = "1", "x_tag" if tweet == "ai" else "x_bio_ai"
            ai_authors.add(author)
        elif tweet in ("no_ai", "no_ml") or bio in ("no_ai", "no_ml"):
            label, ev = "0", "x_refuses_ai"
        elif link and link.group(1) in pixiv_human:
            label, ev = "0", "x_pixiv_human"
        else:
            label, ev = by_date(date), "date"
        if label is None:
            continue
        rows.append({"file": str(image), "label": label, "source": "x", "author": author,
                     "work": f"x:{m['tweet_id']}", "game": game_of([text]), "date": date, "core": True,
                     "evidence": ev, "bio": bio})
    # an account that posts AI may post more of it untagged: keep only its tagged or pre-AI tweets
    return [r for r in rows if r["author"] not in ai_authors or r["label"] == "1" or r["date"] < OLD]


def benchmark_rows(path: pathlib.Path):
    """The 475-image benchmark, gallery copies with its own labels, so the regression test stays identical."""
    for i in json.loads(path.read_text(encoding="utf-8")):
        yield {"file": "gallery:" + i["key"], "label": str(i["label"]), "source": i["source"],
               "author": f"{i['source']}:name:{i['author']}", "work": i["work_id"] + f"#{i['key']}", "bench": i["work_id"],
               "game": "其他", "date": "", "core": True, "evidence": "benchmark:" + i["group"], "bio": None}


def gallery_text(root: pathlib.Path | None):
    """collect_gallery_text.py output -> (pixiv works by id, pixiv bios by user id, x users by lowercased handle)."""
    if not root:
        return {}, {}, {}
    read = lambda name: read_jsonl(root / name) if (root / name).exists() else []
    return ({w["id"]: w for w in read("pixiv_works.jsonl")}, {u["user_id"]: u["comment"] for u in read("users.jsonl")},
            {u["handle"].lower(): u for u in read("x_users.jsonl")})


def gallery_evidence(path: pathlib.Path, text_root: pathlib.Path | None = None):
    """Page 0 of each live gallery work, labeled from its tags, title, caption and author bio (see module doc).
    Also yields the text cues, for fuse.py."""
    pixiv, pixiv_bios, x_users = gallery_text(text_root)
    rows = []
    for w in json.loads(path.read_text(encoding="utf-8")):
        if not w.get("key"):
            continue
        p = pixiv.get(w["source_id"], {}) if w["source"] == "pixiv" else {}
        handle = w["author_url"].rstrip("/").rsplit("/", 1)[-1].lower()
        xu = x_users.get(handle, {}) if w["source"] == "x" else {}
        if p:
            author, bio_text = f"pixiv:{p['user_id']}", pixiv_bios.get(p["user_id"])
        elif xu.get("id"):
            author, bio_text = f"x:{xu['id']}", xu["description"]
        else:
            author, bio_text = f"{w['source']}:name:{w['author']}", None
        words = " ".join([w["title"], " ".join(w["tags"]), " ".join(p.get("tags", [])),
                          re.sub(r"<[^>]+>", " ", p.get("description", ""))])
        text, bio, ai_type = bio_class(words), bio_class(bio_text), p.get("ai_type")
        if "AI生成" in w["tags"]:
            label, ev = "1", "gallery_tag"
        elif ai_type == 2 or text == "ai":
            label, ev = "1", "pixiv_decl_ai" if ai_type == 2 else "gallery_text_ai"
        elif ai_type == 1:
            label, ev = "0", "pixiv_decl_human"
        elif p.get("date", "")[:10] and p["date"][:10] < OLD:
            label, ev = "0", "date"
        elif text in ("no_ai", "no_ml") or bio in ("no_ai", "no_ml"):
            label, ev = "0", "gallery_refuses_ai"
        elif bio == "ai":
            label, ev = "1", "gallery_bio_ai"
        elif HUMAN.search(words):
            label, ev = "text_human", "gallery_text_human"
        else:
            label, ev = "pending_human", "gallery_untagged"
        rows.append({"file": "gallery:" + w["key"], "label": label, "source": w["source"], "author": author,
                     "work": w["work_id"], "game": game_of([words]), "date": p.get("date", "")[:10], "core": True,
                     "evidence": ev, "bio": "no_ml" if text == "no_ml" else bio,
                     "text": text, "human_words": bool(HUMAN.search(words)), "url": w.get("source_url", "")})
    return rows


def gallery_rows(path: pathlib.Path, seen: set[str], text_root: pathlib.Path | None = None):
    """Training rows from gallery_evidence: works scraped elsewhere are skipped, and so are the
    unlabeled works of authors who post AI (they may post more of it untagged)."""
    rows = [r for r in gallery_evidence(path, text_root) if r["work"] not in seen]
    ai_authors = {r["author"] for r in rows if r["label"] == "1"}
    return [r for r in rows if r["author"] not in ai_authors or r["label"] == "1"]


def cap(rows):
    """At most CAP_CORE (core) / CAP_OTHER works per author, chosen by work hash so reruns agree.
    Benchmark rows are never dropped."""
    kept, count = [], Counter()
    for r in sorted(rows, key=lambda r: bucket("c:" + r["work"])):
        if r.get("bench"):
            kept.append(r)
        elif count[r["author"]] < (CAP_CORE if r["core"] else CAP_OTHER):
            count[r["author"]] += 1
            kept.append(r)
    return kept


def fetch_gallery(key: str, cache: pathlib.Path) -> pathlib.Path:
    """Original from the gallery's public /media/ route, kept in `cache` so exports can be rerun offline."""
    target = cache / key.replace("/", "_")
    if not target.exists():
        cache.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(GALLERY + urllib.parse.quote(key), headers={"User-Agent": "vitrine-aidetect/1"})
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = resp.read()
        tmp = target.with_name(target.name + ".part")
        tmp.write_bytes(data)
        tmp.replace(target)
    return target


def source_file(r, cache: pathlib.Path) -> pathlib.Path:
    return fetch_gallery(r["file"][8:], cache) if r["file"].startswith("gallery:") else pathlib.Path(r["file"])


def export_one(job):
    """Resize one row's image to the export folder; returns the row with its path, or None if skipped."""
    r, out, cache = job
    from PIL import Image  # only the export step needs Pillow
    Image.MAX_IMAGE_PIXELS = None
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", r["work"]) + ".jpg"
    target = out / "img" / name
    if not target.exists():
        try:
            with Image.open(source_file(r, cache)) as src:
                im = src.convert("RGB")
        except Exception as e:  # truncated download, unsupported format: skip, keep going
            print(f"skip {r['work']}: {e}", file=sys.stderr)
            return None
        if min(im.size) < MIN_SIDE:
            return None
        s = SIDE / min(im.size)
        im.resize((round(im.width * s), round(im.height * s)), Image.LANCZOS).save(target, quality=95)
    return {**r, "path": f"img/{name}"}


def export(rows, out: pathlib.Path, cache: pathlib.Path, workers: int):
    from concurrent.futures import ProcessPoolExecutor
    (out / "img").mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor(workers) as pool:
        done = pool.map(export_one, [(r, out, cache) for r in rows], chunksize=16)
        return [r for r in done if r]


FIELDS = ["path", "label", "source", "author", "work", "split", "game", "date", "core", "evidence"]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pixiv", type=pathlib.Path, help="collect_pixiv.py output dir")
    ap.add_argument("--core-pixiv", type=pathlib.Path, help="followed + gallery Pixiv user ids, one per line")
    ap.add_argument("--x", type=pathlib.Path, help="gallery-dl output dir (with --write-metadata)")
    ap.add_argument("--pixiv-meta", type=pathlib.Path, help="dir with Pixiv works.jsonl, to trust X accounts linked to all-human Pixiv users")
    ap.add_argument("--civitai", type=pathlib.Path, help="collect_civitai.py output dir")
    ap.add_argument("--gallery-works", type=pathlib.Path, help="D1 export of live gallery works (page-0 key, title, tags)")
    ap.add_argument("--gallery-text", type=pathlib.Path, help="collect_gallery_text.py output dir")
    ap.add_argument("--keep-splits", type=pathlib.Path,
                    help="an earlier data.csv: works in it keep their split, so a model trained on it is never tested on them")
    ap.add_argument("--regression", type=pathlib.Path,
                    help="benchmark manifest.json: its images (gallery copies, own labels) become test_regression, "
                         "and scraped copies of the same works are dropped")
    ap.add_argument("--gallery-cache", type=pathlib.Path, help="where gallery originals are kept (default <out>/gallery_raw)")
    ap.add_argument("--out", type=pathlib.Path, required=True)
    ap.add_argument("--labels-only", action="store_true", help="write labels.csv and bios.csv without exporting images")
    ap.add_argument("--fetch-only", action="store_true", help="only download the gallery originals the rows need")
    ap.add_argument("--workers", type=int, default=os.cpu_count(), help="processes for resizing")
    args = ap.parse_args(argv)

    core = set(args.core_pixiv.read_text().split()) if args.core_pixiv else set()
    cache = args.gallery_cache or args.out / "gallery_raw"
    rows = []
    if args.pixiv:
        rows += pixiv_rows(args.pixiv, core)
    if args.x:
        rows += x_rows(args.x, pixiv_human_authors(args.pixiv_meta or args.pixiv))
    if args.civitai:
        rows += civitai_rows(args.civitai)
    if args.gallery_works:
        rows += gallery_rows(args.gallery_works, {r["work"] for r in rows}, args.gallery_text)
    regression = set()
    if args.regression:
        bench = list(benchmark_rows(args.regression))
        regression = {r["bench"] for r in bench}
        rows = [r for r in rows if r["work"] not in regression] + bench
    if args.fetch_only:
        keys = sorted({r["file"][8:] for r in rows if r["file"].startswith("gallery:")})
        for n, key in enumerate(keys, 1):
            try:
                fetch_gallery(key, cache)
            except Exception as e:
                print(f"skip {key}: {e}", file=sys.stderr)
            if n % 200 == 0:
                print(f"fetched {n}/{len(keys)}", flush=True)
        print(f"gallery originals in {cache}: {len(keys)}")
        return
    no_ml = {r["author"] for r in rows if r["bio"] == "no_ml"}
    old = {r["work"]: r["split"] for r in csv.DictReader(open(args.keep_splits, encoding="utf-8"))} if args.keep_splits else {}
    for r in rows:
        r["split"] = old.get(r["work"]) or split_of(r, regression, r["author"] in no_ml)
    rows = cap(rows)

    args.out.mkdir(parents=True, exist_ok=True)
    with open(args.out / "bios.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["author", "bio_class", "works"])
        per = Counter((r["author"], r["bio"]) for r in rows if r["bio"])
        for (author, cls), n in sorted(per.items()):
            w.writerow([author, cls, n])
    if not args.labels_only:
        rows = export(rows, args.out, cache, args.workers)
    name = "labels.csv" if args.labels_only else "data.csv"
    with open(args.out / name, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, FIELDS + (["file"] if args.labels_only else []), extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    print(f"{len(rows)} rows -> {args.out / name}")
    for key in ("split", "label", "evidence"):
        print(key, dict(Counter(r[key] for r in rows)))
    print("game x label", dict(Counter((r["game"], r["label"]) for r in rows)))


if __name__ == "__main__":
    main()
