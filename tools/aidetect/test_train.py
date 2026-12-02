"""Offline check of train.py's sampling weights and mixup batch (CPU, no data, no checkpoint).
Run with the training venv: python tools/aidetect/test_train.py
"""
import pathlib
import sys

import torch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import train  # noqa: E402

rows = ([{"label": "0", "source": "pixiv", "core": "False"}] * 60 + [{"label": "0", "source": "x", "core": "True"}] * 20
        + [{"label": "1", "source": "pixiv", "core": "False"}] * 10 + [{"label": "1", "source": "civitai", "core": "False"}] * 50
        + [{"label": "1", "source": "vae_recon", "core": "False"}] * 40)
w = train.sample_weights(rows, {"civitai": 0.25, "vae_recon": 0.15, "absent": 0.3})


def share(pred):
    return sum(x for x, r in zip(w, rows) if pred(r)) / sum(w)


assert abs(share(lambda r: r["label"] == "0") - 0.5) < 1e-9
assert abs(share(lambda r: r["source"] == "civitai") - 0.125) < 1e-9  # 25% of the AI half
assert abs(share(lambda r: r["source"] == "vae_recon") - 0.075) < 1e-9
assert abs(share(lambda r: r["label"] == "1" and r["source"] == "pixiv") - 0.3) < 1e-9  # a missing source gives its share back
core, other = w[60], w[0]
assert abs(core / other - 2.0) < 1e-9  # core authors drawn twice as often within the human class
assert train.sample_weights(rows[:90], {}) == train.sample_weights(rows[:90], {"civitai": 0.25})  # no civitai rows

from timm.data import Mixup  # noqa: E402
from timm.loss import SoftTargetCrossEntropy  # noqa: E402

mix = Mixup(mixup_alpha=0.2, cutmix_alpha=0.0, label_smoothing=0.1, num_classes=2)
x, y = mix(torch.randn(4, 3, 8, 8), torch.tensor([0, 1, 1, 0]))
assert y.shape == (4, 2) and torch.allclose(y.sum(1), torch.ones(4))
assert SoftTargetCrossEntropy()(torch.randn(4, 2), y).ndim == 0
print("ok")
