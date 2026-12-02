#!/usr/bin/env python3
"""Compare checkpoints on the held-out splits of a data.csv (Windows, GPU).

  python evaluate.py D:\\aidetect\\data\\data.csv best.pt finetuned.pt

Per checkpoint and split: AUROC, recall at 1% FPR, and recall / FPR at the threshold that gives 1% FPR
on val; then human FPR per game and AI recall per author on test splits. Scores are cached next to the
csv as scores_<checkpoint>.csv.
"""
import csv
import pathlib
import sys
from collections import defaultdict

import common

SPLITS = ["val", "test_core", "test_newauthor", "test_regression", "test_noml", "test_civitai"]


def scores_for(ckpt, rows, cache_dir):
    cache_path = cache_dir / f"scores_{pathlib.Path(ckpt).stem}.csv"
    cache = {r["path"]: float(r["score"]) for r in csv.DictReader(open(cache_path, encoding="utf-8"))} if cache_path.exists() else {}
    todo = [r["path"] for r in rows if r["path"] not in cache]
    if todo:
        cache.update(zip(todo, common.score(common.load_model(ckpt), todo)))
        with open(cache_path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["path", "score"])
            w.writerows(cache.items())
    return cache


def main(data, *ckpts):
    # rows whose label came from the base model's own score would flatter it, so they never count here
    rows = [r for r in common.read_rows(data)
            if r["label"] in ("0", "1") and r["split"] in SPLITS and "slopscan" not in r["evidence"]]
    for ckpt in ckpts:
        s = scores_for(ckpt, rows, pathlib.Path(data).parent)
        val = [r for r in rows if r["split"] == "val"]
        _, t = common.recall_at_fpr([s[r["path"]] for r in val], [int(r["label"]) for r in val])
        print(f"\n===== {ckpt}  (threshold {t:.3f} = 1% FPR on val)")
        for split in SPLITS:
            part = [r for r in rows if r["split"] == split]
            if not part:
                continue
            sc, y = [s[r["path"]] for r in part], [int(r["label"]) for r in part]
            pos, neg = [v for v, l in zip(sc, y) if l], [v for v, l in zip(sc, y) if not l]
            rec = sum(v > t for v in pos) / len(pos) if pos else float("nan")
            fpr = sum(v > t for v in neg) / len(neg) if neg else float("nan")
            print(f"  {split:16s} n={len(part):5d} AI={len(pos):4d}  AUROC {common.auroc(sc, y):.4f}  "
                  f"recall@1%FPR {common.recall_at_fpr(sc, y)[0]:.3f}  at val threshold: recall {rec:.3f} FPR {fpr:.3%}")
        tests = [r for r in rows if r["split"].startswith("test")]
        games, evidence, authors = defaultdict(list), defaultdict(list), defaultdict(list)
        for r in tests:
            hit = s[r["path"]] > t
            if r["label"] == "1":
                authors[r["author"]].append(hit)
            else:
                games[r["game"]].append(hit)
                evidence[r["evidence"]].append(hit)
        print("  human FPR by game: " + "  ".join(f"{g} {sum(v) / len(v):.1%} ({len(v)})" for g, v in sorted(games.items())))
        # old works ("date") vs recently declared human ones: a gap means the model learned era, not AI traces
        print("  human FPR by evidence: " + "  ".join(f"{e} {sum(v) / len(v):.1%} ({len(v)})" for e, v in sorted(evidence.items())))
        worst = sorted(((sum(v) / len(v), a, len(v)) for a, v in authors.items() if len(v) >= 3))[:10]
        print("  AI authors with lowest recall: " + "  ".join(f"{a} {rec:.0%}/{n}" for rec, a, n in worst))


if __name__ == "__main__":
    main(*sys.argv[1:])
