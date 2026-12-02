#!/usr/bin/env python3
"""Score every gallery work from its image, its author's other works and its text, and list what to review (Windows, GPU).

  python fuse.py D:\\aidetect\\gallery_works.json D:\\aidetect\\gallery_text D:\\aidetect\\finetuned.pt --out D:\\aidetect\\gallery

1. Page 0 of every live work is exported to <out>/img (originals cached in <out>/raw) and scored with the
   checkpoint; scores are cached in <out>/scores_<checkpoint>.csv.
2. Features: image logit; leave-one-out mean image logit of the author's other works, shrunk toward the gallery
   mean by K works; leave-one-out share of the author's other works labeled AI; source.
   Text and bios act through the labels (build_dataset.gallery_evidence): text that decides a label never
   doubles as a feature, so the report is not inflated by it.
3. Logistic regression on labeled works (AI vs declared / refusing / drawing-process human), scored
   out-of-fold by author so the printed comparison with the image score alone is honest.
4. <out>/review_<checkpoint>.csv: unlabeled works by fused P(AI);
   <out>/conflicts_<checkpoint>.csv: labeled works the fused score disagrees with.
"""
from __future__ import annotations

import argparse
import csv
import math
import pathlib
from collections import defaultdict

import numpy as np

import build_dataset as bd

K = 3  # pseudo-works pulling a small author's mean toward the gallery mean
SOURCES = ("x", "douyin")  # pixiv is the baseline


def logit(p: float) -> float:
    p = min(max(p, 1e-4), 1 - 1e-4)
    return math.log(p / (1 - p))


def target(r) -> int | None:
    if r["label"] == "1":
        return 1
    if r["label"] in ("0", "text_human"):
        return 0
    return None


def features(rows, scores: dict[str, float]):
    """One feature row per work that has an image score: [z, author prior z, author AI share, source one-hot]."""
    z = {r["work"]: logit(scores[r["work"]]) for r in rows if r["work"] in scores}
    mu = float(np.mean(list(z.values())))
    by_author = defaultdict(list)
    for r in rows:
        by_author[r["author"]].append(r)
    kept, X = [], []
    for r in rows:
        if r["work"] not in z:
            continue
        others = [o for o in by_author[r["author"]] if o is not r]
        oz = [z[o["work"]] for o in others if o["work"] in z]
        prior = (sum(oz) + K * mu) / (len(oz) + K)
        ai_share = sum(o["label"] == "1" for o in others) / (len(others) + K)
        kept.append(r)
        X.append([z[r["work"]], prior, ai_share] + [r["source"] == s for s in SOURCES])
    return kept, np.array(X, dtype=float)


def image_scores(rows, out: pathlib.Path, ckpt: str, workers: int) -> dict[str, float]:
    import common
    path = out / f"scores_{pathlib.Path(ckpt).stem}.csv"
    cache = {r["work"]: float(r["score"]) for r in csv.DictReader(open(path, encoding="utf-8"))} if path.exists() else {}
    todo = [r for r in rows if r["work"] not in cache]
    if todo:
        done = bd.export(todo, out, out / "raw", workers)  # works whose image is too small or broken drop out here
        model = common.load_model(ckpt)
        for i in range(0, len(done), 200):  # cache as we go
            chunk = done[i:i + 200]
            cache.update(zip([r["work"] for r in chunk], common.score(model, [str(out / r["path"]) for r in chunk])))
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["work", "score"])
                w.writerows(cache.items())
            print(f"scored {min(i + 200, len(done))}/{len(done)}", flush=True)
    return cache


def report(name, p, y):
    import common
    print(f"  {name:12s} AUROC {common.auroc(p, y):.4f}  recall@1%FPR {common.recall_at_fpr(p, y, 0.01)[0]:.3f}"
          f"  recall@5%FPR {common.recall_at_fpr(p, y, 0.05)[0]:.3f}")


def main(argv=None):
    from sklearn.linear_model import LogisticRegression
    from sklearn.model_selection import GroupKFold

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("works", type=pathlib.Path, help="gallery_works.json (D1 export)")
    ap.add_argument("text", type=pathlib.Path, help="collect_gallery_text.py output dir")
    ap.add_argument("ckpt")
    ap.add_argument("--out", type=pathlib.Path, required=True)
    ap.add_argument("--workers", type=int, default=12)
    args = ap.parse_args(argv)

    rows = bd.gallery_evidence(args.works, args.text)
    scores = image_scores(rows, args.out, args.ckpt, args.workers)
    rows, X = features(rows, scores)
    y = np.array([target(r) if target(r) is not None else -1 for r in rows])
    lab = y >= 0
    groups = np.array([r["author"] for r in rows])
    print(f"works {len(rows)}, labeled {lab.sum()} (AI {(y == 1).sum()}, human {(y == 0).sum()})")

    oof = np.zeros(len(rows))
    idx = np.flatnonzero(lab)
    for tr, te in GroupKFold(5).split(X[idx], y[idx], groups[idx]):
        m = LogisticRegression(C=1.0, max_iter=1000).fit(X[idx[tr]], y[idx[tr]])
        oof[idx[te]] = m.predict_proba(X[idx[te]])[:, 1]
    print("labeled works, out-of-fold by author:")
    report("image only", [scores[rows[i]["work"]] for i in idx], y[idx])
    report("fused", oof[idx], y[idx])

    final = LogisticRegression(C=1.0, max_iter=1000).fit(X[lab], y[lab])
    print("weights [z, author prior, author AI share, x, douyin]:", np.round(final.coef_[0], 3), round(final.intercept_[0], 3))
    prob = final.predict_proba(X)[:, 1]
    prob[lab] = oof[lab]  # labeled works keep their honest out-of-fold score

    fields = ["prob", "image", "work", "url", "author", "evidence", "label", "human_words"]
    def row(i):
        r = rows[i]
        return {"prob": round(prob[i], 4), "image": round(scores[r["work"]], 4), **{k: r[k] for k in fields[2:]}}
    stem = pathlib.Path(args.ckpt).stem
    with open(args.out / f"review_{stem}.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fields)
        w.writeheader()
        w.writerows(row(i) for i in sorted(np.flatnonzero(~lab), key=lambda i: -prob[i]))
    with open(args.out / f"conflicts_{stem}.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fields)
        w.writeheader()
        w.writerows(row(i) for i in sorted(idx, key=lambda i: -abs(y[i] - prob[i])) if abs(y[i] - prob[i]) > 0.5)
    print(f"-> {args.out}\\review_{stem}.csv, conflicts_{stem}.csv")


if __name__ == "__main__":
    main()
