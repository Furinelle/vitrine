#!/usr/bin/env python3
"""Fine-tune Slopscan on a data.csv from score_pending.py (Windows, RTX 5070 8 GB).

  python train.py D:\\aidetect\\data\\data.csv --init best.pt --out finetuned.pt               # full, 1024px
  python train.py D:\\aidetect\\data\\data.csv --init best.pt --out quick.pt --freeze-stages 3 --lr 1e-4
  python train.py D:\\aidetect\\data\\data.csv --init best.pt --out smoke.pt --limit 64 --epochs 1

Batch 4 with gradient checkpointing and bf16 measured 4.9 GB peak at 1024px; without checkpointing the
driver silently spills into system RAM and runs ~40x slower, so checkpointing stays on.
Each epoch ends with val AUROC and recall at 1% FPR; the EMA weights with the best recall are saved.
Mixup 0.2 with soft targets matches Slopscan's own recipe, which keeps its score scale (and threshold) stable.
Every --save-every steps the full state goes to <out>.state; an empty STOP file next to --out makes the run save
and exit with code 3, and rerunning the same command resumes from the last save.
"""
import argparse
import io
import math
import pathlib
import random
import sys
from collections import defaultdict

import torch
from PIL import Image
from torch.utils.data import DataLoader, Dataset, Subset
from torchvision import transforms as T

import common


def degrade(img):
    """Mimic X / douyin delivery: 30% downscale-then-upscale, 50% JPEG recompression at q60-95."""
    if random.random() < 0.3:
        w, h = img.size
        s = random.uniform(0.5, 0.85)
        img = img.resize((max(1, int(w * s)), max(1, int(h * s))), Image.BILINEAR).resize((w, h), Image.BILINEAR)
    if random.random() < 0.5:
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=random.randint(60, 95))
        buf.seek(0)
        img = Image.open(buf).convert("RGB")
    return img


PAUSED = 3  # exit code after a pause request (a STOP file next to --out); rerun the same command to resume
TRAIN = T.Compose([T.Lambda(degrade), T.Resize(1056), T.RandomCrop(1024), T.RandomHorizontalFlip(),
                   T.ToTensor(), T.Normalize(common.MEAN, common.STD)])


class Images(Dataset):
    def __init__(self, rows, tf):
        self.rows, self.tf = rows, tf

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, i):
        return self.tf(common.open_rgb(self.rows[i]["path"])), int(self.rows[i]["label"])


def sample_weights(rows, shares):
    """Per-row draw weight: core authors count double; human and AI each get half of the draws, and within AI the
    sources named in `shares` (e.g. {"civitai": 0.25}) get those fractions, the Pixiv / X target domain the rest."""
    group = [r["source"] if r["label"] == "1" and r["source"] in shares else r["label"] for r in rows]
    base = [2.0 if r["core"] == "True" else 1.0 for r in rows]
    frac = {g: f for g, f in shares.items() if g in group}
    target = {"0": 0.5, "1": 0.5 * (1 - sum(frac.values())), **{g: 0.5 * f for g, f in frac.items()}}
    total = defaultdict(float)
    for g, b in zip(group, base):
        total[g] += b
    return [b * target[g] / total[g] for g, b in zip(group, base)]


def evaluate(model, rows):
    s = common.score(model, [r["path"] for r in rows])
    y = [int(r["label"]) for r in rows]
    return common.auroc(s, y), common.recall_at_fpr(s, y)[0]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("data")
    ap.add_argument("--init", default="best.pt")
    ap.add_argument("--out", default="finetuned.pt")
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--lr", type=float, default=1e-5)
    ap.add_argument("--batch", type=int, default=4)
    ap.add_argument("--accum", type=int, default=4, help="gradient accumulation steps (effective batch = batch x accum)")
    ap.add_argument("--freeze-stages", type=int, default=0, help="freeze stem + the first N of 4 stages")
    ap.add_argument("--ema", type=float, default=0.999)
    ap.add_argument("--workers", type=int, default=10)
    ap.add_argument("--limit", type=int, help="use only this many train/val rows (smoke test)")
    ap.add_argument("--mixup", type=float, default=0.2, help="mixup alpha; 0 turns it off")
    ap.add_argument("--share", default="", help="AI-draw fractions per source, e.g. civitai=0.25,vae_recon=0.15")
    ap.add_argument("--save-every", type=int, default=100, help="optimizer steps between resumable saves to <out>.state")
    args = ap.parse_args()

    rows = common.read_rows(args.data)
    train = [r for r in rows if r["split"] == "train" and r["label"] in ("0", "1")]
    # val picks the checkpoint, so leave out labels the base model chose itself (see score_pending.py)
    val = [r for r in rows if r["split"] == "val" and r["label"] in ("0", "1") and "slopscan" not in r["evidence"]]
    if args.limit:
        random.Random(0).shuffle(train)
        train, val = train[: args.limit], val[: max(8, args.limit // 4)]
    print(f"train {len(train)} (AI {sum(r['label'] == '1' for r in train)}), val {len(val)}", flush=True)

    shares = {k: float(v) for k, v in (kv.split("=") for kv in args.share.split(",") if kv)}
    weights = torch.tensor(sample_weights(train, shares), dtype=torch.double)
    data, per_epoch = Images(train, TRAIN), len(train) // args.batch

    model = common.load_model(args.init)
    model.set_grad_checkpointing(True)
    for name, p in model.named_parameters():
        p.requires_grad = not (name.startswith("stem") or any(name.startswith(f"stages.{i}.") for i in range(args.freeze_stages)))
    model.cuda().train()
    from timm.utils import ModelEmaV3
    ema = ModelEmaV3(model, decay=args.ema)

    opt = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=args.lr, weight_decay=0.05)
    total = args.epochs * per_epoch // args.accum
    warm = max(1, total // 20)
    sched = torch.optim.lr_scheduler.LambdaLR(
        opt, lambda s: (s + 1) / warm if s < warm else 0.5 * (1 + math.cos(math.pi * (s - warm) / max(1, total - warm))))
    if args.mixup:
        from timm.data import Mixup
        from timm.loss import SoftTargetCrossEntropy
        mix = Mixup(mixup_alpha=args.mixup, cutmix_alpha=0.0, label_smoothing=0.1, num_classes=2)
        loss_fn = SoftTargetCrossEntropy()
    else:
        mix, loss_fn = None, torch.nn.CrossEntropyLoss(label_smoothing=0.1)

    state_path, stop = pathlib.Path(args.out + ".state"), pathlib.Path(args.out).parent / "STOP"
    stop.unlink(missing_ok=True)  # a leftover pause request must not stop this run at once
    epoch0, batch0, step, best = 0, 0, 0, -1.0
    if state_path.exists():  # resume where a paused or killed run last saved
        s = torch.load(state_path, map_location="cpu", weights_only=False)
        model.load_state_dict(s["model"])
        ema.module.load_state_dict(s["ema"])
        opt.load_state_dict(s["opt"])
        sched.load_state_dict(s["sched"])
        epoch0, batch0, step, best = s["epoch"], s["batch"], s["step"], s["best"]
        print(f"resumed at epoch {epoch0} batch {batch0} step {step}", flush=True)
    else:
        base = evaluate(ema.module, val)
        print(f"before: val AUROC {base[0]:.4f} recall@1%FPR {base[1]:.3f}", flush=True)

    def save_state(epoch, batch):
        tmp = state_path.with_suffix(".tmp")
        torch.save({"model": model.state_dict(), "ema": ema.module.state_dict(), "opt": opt.state_dict(),
                    "sched": sched.state_dict(), "epoch": epoch, "batch": batch, "step": step, "best": best}, tmp)
        tmp.replace(state_path)

    for epoch in range(epoch0, args.epochs):
        model.train()
        # each epoch's draw order comes from its own seed, so a resumed run skips exactly the batches already trained
        order = torch.multinomial(weights, len(train), replacement=True, generator=torch.Generator().manual_seed(epoch))
        start = batch0 if epoch == epoch0 else 0
        loader = DataLoader(Subset(data, order[start * args.batch:].tolist()), batch_size=args.batch, drop_last=True,
                            num_workers=args.workers)
        for i, (x, y) in enumerate(loader, start):
            x, y = x.cuda(non_blocking=True), y.cuda(non_blocking=True)
            if mix:
                x, y = mix(x, y)
            with torch.autocast("cuda", dtype=torch.bfloat16):
                loss = loss_fn(model(x), y) / args.accum
            loss.backward()
            if (i + 1) % args.accum == 0:
                opt.step()
                opt.zero_grad(set_to_none=True)
                sched.step()
                step += 1
                ema.update(model, step=step)
                if step % 25 == 0:
                    print(f"epoch {epoch} step {step}/{total} loss {loss.item() * args.accum:.4f} lr {sched.get_last_lr()[0]:.2e}", flush=True)
                if stop.exists():
                    save_state(epoch, i + 1)
                    stop.unlink()
                    print(f"paused at step {step}", flush=True)
                    return PAUSED
                if step % args.save_every == 0:
                    save_state(epoch, i + 1)
        auc, rec = evaluate(ema.module, val)
        print(f"epoch {epoch}: val AUROC {auc:.4f} recall@1%FPR {rec:.3f}", flush=True)
        if rec > best:
            best = rec
            torch.save({"state_dict": ema.module.state_dict()}, args.out)
            print(f"saved {args.out}", flush=True)
        save_state(epoch + 1, 0)
    state_path.unlink(missing_ok=True)


if __name__ == "__main__":  # required on Windows: DataLoader workers re-import this module
    sys.exit(main())
