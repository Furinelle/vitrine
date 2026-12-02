"""Shared by score_pending.py, train.py and evaluate.py: Slopscan loading, transforms, metrics."""
from __future__ import annotations

import csv
import pathlib

import numpy as np
import torch
from PIL import Image
from torchvision import transforms as T

BACKBONE = "convnextv2_base.fcmae_ft_in22k_in1k_384"
MEAN, STD = [0.485, 0.456, 0.406], [0.229, 0.224, 0.225]
EVAL = T.Compose([T.Resize(1056), T.CenterCrop(1024), T.ToTensor(), T.Normalize(MEAN, STD)])
Image.MAX_IMAGE_PIXELS = None


def load_model(path):
    import timm
    # weights_only blocks pickle code execution; Slopscan's checkpoint also stores numpy scalars (plain data)
    with torch.serialization.safe_globals([np._core.multiarray.scalar, np.dtype, *{type(np.dtype(t)) for t in "fdil?"}]):
        ckpt = torch.load(path, map_location="cpu", weights_only=True)
    model = timm.create_model(BACKBONE, pretrained=False, num_classes=2)
    model.load_state_dict(ckpt.get("state_dict") or ckpt.get("ema_state") or ckpt)
    return model


def read_rows(csv_path):
    """Rows of a data.csv with 'path' made absolute against the csv's folder."""
    root = pathlib.Path(csv_path).parent
    rows = list(csv.DictReader(open(csv_path, encoding="utf-8")))
    for r in rows:
        r["path"] = str(root / r["path"])
    return rows


def write_rows(csv_path, rows, fields):
    root = pathlib.Path(csv_path).parent
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({**r, "path": pathlib.Path(r["path"]).relative_to(root).as_posix()})


def open_rgb(path):
    with Image.open(path) as im:
        return im.convert("RGB")


@torch.no_grad()
def score(model, paths, batch=8, workers=6, tf=EVAL):
    """P(AI) for each path, decoding on worker threads so the GPU is not waiting on JPEG decoding."""
    from concurrent.futures import ThreadPoolExecutor
    model.cuda().eval()
    out = []
    with ThreadPoolExecutor(workers) as pool:
        for i in range(0, len(paths), batch):
            x = torch.stack(list(pool.map(lambda p: tf(open_rgb(p)), paths[i:i + batch]))).cuda()
            with torch.autocast("cuda", dtype=torch.bfloat16):
                out += torch.softmax(model(x).float(), 1)[:, 1].tolist()
    return out


def auroc(scores, labels):
    s, pos = np.asarray(scores, float), np.asarray(labels) == 1
    if pos.all() or not pos.any():
        return float("nan")
    ranks = s.argsort().argsort() + 1.0
    for v in np.unique(s):  # average ranks of ties
        tie = s == v
        ranks[tie] = ranks[tie].mean()
    return float((ranks[pos].sum() - pos.sum() * (pos.sum() + 1) / 2) / (pos.sum() * (~pos).sum()))


def recall_at_fpr(scores, labels, fpr=0.01):
    """Recall when the threshold lets through at most `fpr` of the negatives; returns (recall, threshold)."""
    s, pos = np.asarray(scores, float), np.asarray(labels) == 1
    neg = np.sort(s[~pos])[::-1]
    if not len(neg) or not pos.any():
        return float("nan"), float("nan")
    t = neg[int(fpr * len(neg))] if int(fpr * len(neg)) < len(neg) else -np.inf
    return float((s[pos] > t).mean()), float(t)


if __name__ == "__main__":  # self-check of the metrics
    assert auroc([0.1, 0.2, 0.8, 0.9], [0, 0, 1, 1]) == 1.0
    assert auroc([0.5, 0.5], [0, 1]) == 0.5
    # 100 negatives at 1% FPR: one (0.95) may pass, so the threshold is the next one down (0.1)
    r, t = recall_at_fpr([0.1] * 99 + [0.95] + [0.9, 0.96, 0.05], [0] * 100 + [1, 1, 1], fpr=0.01)
    assert t == 0.1 and abs(r - 2 / 3) < 1e-9, (r, t)
    print("ok")
