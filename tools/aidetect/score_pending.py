#!/usr/bin/env python3
"""Merge exported datasets and settle their pending rows with Slopscan (Windows, GPU).

  python score_pending.py D:\\aidetect\\data best.pt

<root> holds one folder per build_dataset.py export (data.csv + img/). Writes <root>/data.csv:
  pending_human -> human (0) if Slopscan < 0.1, else dropped (late-2022 work that may be early AI)
  text_human    -> human (0) if Slopscan < 0.42, else dropped and listed in <root>/conflicts.csv for review
  pending_ai    -> dropped (older exports labeled untagged gallery works so; a high score there is no AI evidence)
A work in several exports keeps the row of the last folder in name order (gallery/ overrides data/).
Scores are cached in <root>/pending_scores.csv, so a rerun only scores new rows.
"""
import csv
import pathlib
import sys

import common

HUMAN_MAX, AI_MIN = 0.1, 0.42
PENDING = ("pending_human", "text_human")
FIELDS = ["path", "label", "source", "author", "work", "split", "game", "date", "core", "evidence", "score"]


def main(root, ckpt):
    root = pathlib.Path(root)
    by_work = {}
    for part in sorted(p for p in root.iterdir() if (p / "data.csv").exists()):
        by_work.update((r["work"], r) for r in common.read_rows(part / "data.csv"))
    rows = list(by_work.values())
    cache_path = root / "pending_scores.csv"
    cache = {r["path"]: float(r["score"]) for r in csv.DictReader(open(cache_path, encoding="utf-8"))} if cache_path.exists() else {}
    todo = [r["path"] for r in rows if r["label"] in PENDING and r["path"] not in cache]
    if todo:
        model = common.load_model(ckpt)
        for i in range(0, len(todo), 200):  # cache as we go
            chunk = todo[i:i + 200]
            cache.update(zip(chunk, common.score(model, chunk)))
            with open(cache_path, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["path", "score"])
                w.writerows(cache.items())
            print(f"scored {min(i + 200, len(todo))}/{len(todo)}", flush=True)

    kept, conflicts = [], []
    for r in rows:
        if r["label"] == "pending_human":
            if cache[r["path"]] < HUMAN_MAX:
                kept.append({**r, "label": "0", "evidence": r["evidence"] + "+slopscan_low", "score": cache[r["path"]]})
        elif r["label"] == "text_human":
            (kept if cache[r["path"]] < AI_MIN else conflicts).append({**r, "label": "0", "score": cache[r["path"]]})
        elif r["label"] in ("0", "1"):
            kept.append(r)
    common.write_rows(root / "data.csv", kept, FIELDS)
    common.write_rows(root / "conflicts.csv", sorted(conflicts, key=lambda r: -r["score"]), FIELDS)
    print(f"{len(kept)} rows -> {root / 'data.csv'}, {len(conflicts)} drawing-process works Slopscan doubts -> conflicts.csv")


if __name__ == "__main__":
    main(*sys.argv[1:3])
