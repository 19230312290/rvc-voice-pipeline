"""调 Applio 的 RVC 训练（避开 sys.argv 空参数坑 + 自动挑 checkpoint）。

为什么不用 Applio 的 WebUI
--------------------------
WebUI 适合摸索，不适合批量/无人值守：显存相关的参数、checkpoint 路径、
重启续训都要手点。这个脚本把最关键的几个参数暴露出来，一条命令跑完。

Applio 的 rvc/train/train.py 用的是**位置参数**（sys.argv[1..14]）：

    model_name save_every total_epoch pretrainG pretrainD gpu batch_size sr
    save_only_latest save_every_weights cache_data_in_gpu cleanup vocoder checkpointing

坑：PowerShell 会把空字符串参数吞掉，导致 sys.argv 少一项、下标错位报 IndexError。
所以这里用 Python 的 subprocess 传数组，不会丢：

    subprocess.run([sys.executable, "-m", "rvc.train.train", *args])

显存经验（RTX 5060 Laptop 8 GB，40k 模型）
------------------------------------------
    30 分钟素材 + batch 8 + cache_data_in_gpu=true   ≈ 7.6 GB，~2.5 步/秒
    40 分钟素材 + batch 8 + cache               会换页，掉到 3 秒/步以下
    所以 8 GB 卡上，带缓存的甜点大约就是 30 分钟；再长就关缓存跑

用法
----
    python run_train.py --applio-root . --exp myvoice --epochs 200 --batch 8 \
        --data ./dataset --asset ./assets

    # 从上一轮继续（会自动找最新的 yuna*e_*.pth 当预训练）
    python run_train.py --applio-root . --exp myvoice --epochs 100 --resume
"""

from __future__ import annotations

import argparse
import glob
import os
import shutil
import subprocess
import sys
from pathlib import Path


def newest_checkpoint(logs_dir: Path, exp: str) -> str:
    """找该实验目录下最大的 G_*.pth（Applio 每轮覆盖写的那份）。"""
    hits = sorted(glob.glob(str(logs_dir / exp / "G_*.pth")))
    if not hits:
        return ""
    return max(hits, key=os.path.getmtime)


def main() -> int:
    ap = argparse.ArgumentParser(description="调用 Applio 训练 RVC 模型")
    ap.add_argument("--applio-root", required=True)
    ap.add_argument("--exp", required=True, help="实验名（logs/<exp>）")
    ap.add_argument("--epochs", type=int, default=200)
    ap.add_argument("--save-every", type=int, default=25)
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--gpu", type=str, default="0")
    ap.add_argument("--sr", type=int, default=40000, choices=[32000, 40000, 48000])
    ap.add_argument("--f0", type=int, default=1, choices=[0, 1], help="1=带音高（唱歌/配音都要）")
    ap.add_argument("--cache-on-gpu", action="store_true", help="显存够就开，速度快很多")
    ap.add_argument("--vocoder", default="HiFi-GAN")
    ap.add_argument("--pretrain-g", default="", help="预训练 G（不给就用 --resume 自动找）")
    ap.add_argument("--pretrain-d", default="", help="预训练 D")
    ap.add_argument("--resume", action="store_true", help="从该实验最新的 G_*.pth 继续")
    ap.add_argument("--data", default="", help="数据集目录；给了就软链/复制到 logs/<exp>/")
    ap.add_argument("--asset", default="", help="底模目录（可省略，Applio 自带）")
    args = ap.parse_args()

    root = Path(args.applio_root).resolve()
    exp_dir = root / "logs" / args.exp
    exp_dir.mkdir(parents=True, exist_ok=True)

    if args.data:
        # Applio 约定训练数据在 logs/<exp>/<0_...>/*.wav，这里直接放到 sliced 目录
        src = Path(args.data).resolve()
        dst = exp_dir / "dataset"
        if not dst.exists():
            try:
                os.symlink(src, dst, target_is_directory=True)
            except (OSError, NotImplementedError):
                shutil.copytree(src, dst)
        print(f"数据集 -> {dst}")

    pretrain_g = args.pretrain_g
    pretrain_d = args.pretrain_d
    if args.resume and not pretrain_g:
        pretrain_g = newest_checkpoint(root / "logs", args.exp)
        if pretrain_g:
            print(f"续训起点：{pretrain_g}")
        else:
            print("没找到可续训的 checkpoint，将从底模开始", file=sys.stderr)

    argv = [
        args.exp,
        str(args.save_every),
        str(args.epochs),
        pretrain_g,
        pretrain_d,
        args.gpu,
        str(args.batch),
        str(args.sr),
        str(args.f0),          # save_only_latest  —— 保留最新一份即可
        "true",                # save_every_weights —— 每 save_every 存一个轻量 pth
        "true" if args.cache_on_gpu else "false",
        "false",               # cleanup
        args.vocoder,
        "false",               # checkpointing（8GB 卡上开了更省显存但更慢）
    ]

    print("运行：", " ".join([sys.executable, "-m", "rvc.train.train", *argv]))
    return subprocess.call([sys.executable, "-m", "rvc.train.train", *argv], cwd=str(root))


if __name__ == "__main__":
    raise SystemExit(main())
