#!/usr/bin/env python3
"""Score the held-out splits with the Community Forensics frontier detector, as a second opinion (Windows, GPU).

  python score_commfor.py D:\\aidetect\\data.csv D:\\aidetect\\commfor\\model.safetensors
  python evaluate.py D:\\aidetect\\data.csv best.pt finetuned.pt commfor

Thermostatic/community-forensics-frontier-detector-2026-08 (MIT): timm vit_small_patch16_384, one raw logit,
trained on photos and WikiArt from many generators, not on anime. Writes scores_commfor.csv next to the csv in
evaluate.py's cache format, so evaluate.py lists it like a checkpoint without loading anything.
"""
import csv
import pathlib
import sys

import timm
import torch
from safetensors.torch import load_file
from torchvision import transforms as T

import common
import evaluate

PREP = T.Compose([T.Resize(440, interpolation=T.InterpolationMode.BICUBIC), T.CenterCrop(384), T.ToTensor(),
                  T.Normalize(common.MEAN, common.STD)])


class Commfor(torch.nn.Module):
    """Two-logit wrapper so common.score's softmax over [real, AI] gives sigmoid(logit)."""

    def __init__(self, weights):
        super().__init__()
        self.vit = timm.create_model("vit_small_patch16_384", num_classes=1, pretrained=False)
        self.vit.load_state_dict(load_file(weights))

    def forward(self, x):
        z = self.vit(x)
        return torch.cat([torch.zeros_like(z), z], 1)


def main(data, weights):
    rows = [r for r in common.read_rows(data) if r["split"] in evaluate.SPLITS]
    paths = [r["path"] for r in rows]
    scores = common.score(Commfor(weights).cuda().eval(), paths, tf=PREP)
    out = pathlib.Path(data).parent / "scores_commfor.csv"
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["path", "score"])
        w.writerows(zip(paths, scores))
    print(f"{len(paths)} scores -> {out}")


if __name__ == "__main__":
    main(*sys.argv[1:])
