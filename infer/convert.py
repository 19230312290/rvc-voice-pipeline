"""用训练好的 RVC 模型做音色转换（配音 / 唱歌前处理都能用）。

前提：模型已经导出成「轻量 pth」（Applio 训练时 save_every_weights=true 产生的
`<exp>_<epoch>e_<step>s.pth`），并且有对应的 faiss 索引。

参数怎么选（女声→女声、以配音为主）
----------------------------------
    pitch       女→女 0；男→女 +12；女→男 -12
    index_rate  0.6~0.8：越高越像原素材，但咬字会跟素材走
    protect     0.33：保护清辅音/气声，低了容易"机器味"
    f0_method   rmvpe：最稳，显存占用小

用法
----
    python convert.py \
        --applio-root . \
        --model  logs/myvoice/myvoice_200e_13000s.pth \
        --index  logs/myvoice/myvoice.index \
        --input  in.wav --output out.wav --pitch 0

批量：--input 给一个目录，会输出到 --output 目录，保持文件名。
"""

from __future__ import annotations

import argparse
import glob
import os
import sys
from pathlib import Path


def load_core(applio_root: Path):
    root = str(applio_root.resolve())
    os.chdir(root)
    sys.path.insert(0, root)
    from core import run_infer_script  # noqa: WPS433  晚导入，必须先设好 sys.path
    return run_infer_script


def main() -> int:
    ap = argparse.ArgumentParser(description="RVC 音色转换")
    ap.add_argument("--applio-root", required=True)
    ap.add_argument("--model", required=True, help="轻量 pth")
    ap.add_argument("--index", default="", help="faiss 索引（可省，但音色会不稳）")
    ap.add_argument("--input", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--pitch", type=int, default=0)
    ap.add_argument("--index-rate", type=float, default=0.75)
    ap.add_argument("--protect", type=float, default=0.33)
    ap.add_argument("--f0-method", default="rmvpe", choices=["rmvpe", "crepe", "harvest", "pm"])
    ap.add_argument("--embedder", default="contentvec")
    ap.add_argument("--format", default="wav", choices=["wav", "mp3", "flac"])
    args = ap.parse_args()

    run_infer_script = load_core(Path(args.applio_root))

    inputs: list[str]
    if os.path.isdir(args.input):
        exts = ("*.wav", "*.mp3", "*.m4a", "*.flac", "*.ogg")
        inputs = []
        for e in exts:
            inputs.extend(glob.glob(os.path.join(args.input, e)))
        inputs.sort()
        os.makedirs(args.output, exist_ok=True)
    else:
        inputs = [args.input]

    if not inputs:
        print("没有输入文件", file=sys.stderr)
        return 1

    for src in inputs:
        if os.path.isdir(args.input):
            stem = os.path.splitext(os.path.basename(src))[0]
            dst = os.path.join(args.output, f"{stem}.{args.format}")
        else:
            dst = args.output

        run_infer_script(
            args.pitch,          # 变调
            args.index_rate,     # 索引混合比例
            0.25,                # volume_envelope（响度包络）
            args.protect,        # 保护清辅音
            args.f0_method,      # 音高提取
            src,
            dst,
            args.model,
            args.index,
            False,               # f0_autotune
            1.0,                 # f0_autotune_strength
            False,               # proposed_pitch
            155.0,               # proposed_pitch_threshold
            args.format.upper(),
            args.embedder,
        )
        print(f"{src} -> {dst}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
