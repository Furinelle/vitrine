#!/usr/bin/env python3
"""Make VAE-reconstructed copies of hand-drawn training images as extra AI positives (Windows, GPU).

  python make_recon.py D:\\aidetect\\data\\data.csv D:\\aidetect\\recon --count 3000 ^
      --vae sdxl=D:\\aidetect\\vae\\sdxl --vae sd15=D:\\aidetect\\vae\\sd15 --vae flux=D:\\aidetect\\vae\\flux

Encoding and decoding a drawing through a latent-diffusion VAE keeps its content and style but adds the decoder's
pixel fingerprint, which every SD / SDXL / Flux output carries (DRCT, ICML 2024; B-Free, CVPR 2025). Training on
these next to their originals stops the detector from separating AI and human by style or era alone.
Only train rows are used, so val and test stay untouched. Writes <out>/data.csv (merged by score_pending.py)
and <out>/img/, saved as JPEG q95 like build_dataset.py exports so the format gives nothing away.
"""
import argparse
import hashlib
import pathlib

import torch
from PIL import Image
from torchvision.transforms import functional as F

import common

FIELDS = ["path", "label", "source", "author", "work", "split", "game", "date", "core", "evidence"]


def pick(rows, count, vaes):
    """`count` human train rows in a stable hash order, each assigned one VAE round-robin."""
    human = sorted((r for r in rows if r["split"] == "train" and r["label"] == "0"),
                   key=lambda r: hashlib.sha1(r["work"].encode()).hexdigest())[:count]
    return [(r, vaes[i % len(vaes)]) for i, r in enumerate(human)]


@torch.no_grad()
def roundtrip(vae, img):
    w, h = img.width // 8 * 8, img.height // 8 * 8  # the VAE downsamples by 8
    x = F.to_tensor(img.crop((0, 0, w, h))).unsqueeze(0).to("cuda", vae.dtype) * 2 - 1
    y = vae.decode(vae.encode(x).latent_dist.mode()).sample
    return F.to_pil_image(((y[0].float() + 1) / 2).clamp(0, 1).cpu())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("data", help="build_dataset.py export (data.csv)")
    ap.add_argument("out", type=pathlib.Path)
    ap.add_argument("--count", type=int, default=3000)
    ap.add_argument("--vae", action="append", required=True, help="name=local diffusers AutoencoderKL folder")
    args = ap.parse_args()
    from diffusers import AutoencoderKL

    vaes = dict(v.split("=", 1) for v in args.vae)
    jobs = pick(common.read_rows(args.data), args.count, sorted(vaes))
    (args.out / "img").mkdir(parents=True, exist_ok=True)
    out = []
    for name in sorted(vaes):
        vae = AutoencoderKL.from_pretrained(vaes[name], torch_dtype=torch.bfloat16).to("cuda").eval()
        vae.enable_tiling()  # full 1056px images would not fit in 8 GB otherwise
        mine = [r for r, v in jobs if v == name]
        for n, r in enumerate(mine, 1):
            target = args.out / "img" / f"{name}_{pathlib.Path(r['path']).name}"
            if not target.exists():
                roundtrip(vae, common.open_rgb(r["path"])).save(target, "JPEG", quality=95)
            out.append({**r, "path": str(target), "label": "1", "source": "vae_recon", "work": f"recon:{r['work']}",
                        "evidence": f"vae_recon:{name}"})
            if n % 200 == 0:
                print(f"{name}: {n}/{len(mine)}", flush=True)
        del vae
        torch.cuda.empty_cache()
    common.write_rows(args.out / "data.csv", out, FIELDS)
    print(f"{len(out)} rows -> {args.out / 'data.csv'}")


if __name__ == "__main__":
    main()
