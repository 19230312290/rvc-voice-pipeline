"""给 Applio（RVC 训练框架）打补丁，让它在 Windows / 无 tensorboard 环境能跑起来。

为什么需要
----------
Applio 默认假设你装了整套依赖（tensorboard、完整的包路径）。实际部署时常踩两个坑：

1. `ModuleNotFoundError: No module named 'data_utils'`
   —— 训练子进程的 sys.path 里没有 rvc/train，需要手动插两条路径
2. `ModuleNotFoundError: tensorboard`（或者装了但版本不对）
   —— 训练只在写日志时用到 SummaryWriter，用空实现替掉就行，
      比装一个完整的 tensorboard 轻得多

补丁是**幂等**的：重复运行不会重复插入。

用法
----
    python patch_applio.py --applio-root "C:/path/to/Applio"
    python patch_applio.py --applio-root . --check     # 只检查，不修改
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

SYS_PATH_BLOCK = (
    'sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n'
    'sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))\n'
)

STUB_BLOCK = '''try:
    from torch.utils.tensorboard import SummaryWriter
except Exception:  # tensorboard 不可用：用空实现顶替，训练不需要它
    class SummaryWriter:
        def __init__(self, *a, **k):
            pass

        def __getattr__(self, name):
            def _noop(*a, **k):
                return None

            return _noop
'''


def patch_sys_path(text: str) -> tuple[str, bool]:
    if 'sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))' in text:
        return text, False
    # 插在 "import os" 之后的第一处
    marker = re.search(r"^(import os\s*)$", text, re.MULTILINE)
    if not marker:
        return text, False
    idx = marker.end()
    return text[:idx] + "\n" + SYS_PATH_BLOCK + text[idx:], True


def patch_summary_writer(text: str) -> tuple[str, bool]:
    if "class SummaryWriter" in text:
        return text, False
    pattern = re.compile(
        r"^(\s*)from torch\.utils\.tensorboard import SummaryWriter\s*$", re.MULTILINE
    )
    m = pattern.search(text)
    if not m:
        return text, False
    return text[: m.start()] + STUB_BLOCK + text[m.end() + 1 :], True


def main() -> int:
    ap = argparse.ArgumentParser(description="给 Applio 打兼容补丁")
    ap.add_argument("--applio-root", required=True, help="Applio 仓库根目录")
    ap.add_argument("--check", action="store_true", help="只检查，不写文件")
    args = ap.parse_args()

    train_py = Path(args.applio_root) / "rvc" / "train" / "train.py"
    if not train_py.exists():
        print(f"找不到 {train_py}", file=sys.stderr)
        return 1

    text = train_py.read_text(encoding="utf-8")
    changed = []

    text, c1 = patch_sys_path(text)
    if c1:
        changed.append("sys.path")

    text, c2 = patch_summary_writer(text)
    if c2:
        changed.append("SummaryWriter stub")

    if args.check:
        print("已打过补丁" if not changed else f"需要补：{', '.join(changed)}")
        return 0

    if not changed:
        print("无需修改（补丁已存在）")
        return 0

    # 备份一次
    backup = train_py.with_suffix(".py.orig")
    if not backup.exists():
        backup.write_text(train_py.read_text(encoding="utf-8"), encoding="utf-8")

    train_py.write_text(text, encoding="utf-8")
    print(f"已修改 {train_py}：{', '.join(changed)}")
    print(f"原文件备份在 {backup}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
