"""冒烟测试：不依赖游戏资源，自己造数据验证 XP3 解析和 Ogg 逐页解密。

跑法：
    python tests/smoke.py
"""

from __future__ import annotations

import json
import os
import random
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable


def build_fake_xp3(entries: list[tuple[str, bytes]], out: str) -> None:
    """按 KiriKiri XP3 结构拼一个明文索引的归档。"""
    blobs = []
    offset = 19  # magic(11) + index_offset(8)
    for name, data in entries:
        blobs.append((name, data, offset))
        offset += len(data)

    index = bytearray()
    for name, data, off in blobs:
        nm = name.encode("utf-16-le")
        # info 段布局（与真实 XP3 一致）：flag(u32) + size(u64) + 名字长度(u16) + 名字
        info_body = struct.pack("<IQH", 0, len(data), len(nm)) + nm
        info_chunk = b"info" + struct.pack("<Q", len(info_body)) + info_body
        seg_body = struct.pack("<IQ", 0, 1) + struct.pack("<B", 0) + struct.pack("<QQQ", off, len(data), len(data))
        segm_chunk = b"segm" + struct.pack("<Q", len(seg_body)) + seg_body
        body = info_chunk + segm_chunk
        index += b"File" + struct.pack("<Q", len(body)) + body

    index_offset = 19 + sum(len(d) for _, d in entries)
    with open(out, "wb") as f:
        f.write(b"XP3\r\n \n\x1a\x8bg\x01")
        f.write(struct.pack("<q", index_offset))
        for _, data, _off in blobs:
            f.write(data)
        f.write(b"\x00")      # flag = 0（明文索引）
        f.write(index)


def make_ogg(path: str, seconds: float = 0.5) -> bytes:
    """用 ffmpeg 生成一个真实 Ogg（页结构完整，能过 CRC 校验）。"""
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
         "-c:a", "libvorbis", "-q:a", "4", path],
        check=True,
    )
    return Path(path).read_bytes()


def encrypt_pages(ogg: bytes, seed: int = 1) -> bytes:
    """把每个 Ogg 页用不同的单字节 key 加密（模拟 KiriKiri 的做法）。"""
    rng = random.Random(seed)
    out = bytearray()
    pos = 0
    while pos < len(ogg):
        nsegs = ogg[pos + 26]
        total = 27 + nsegs + sum(ogg[pos + 27 : pos + 27 + nsegs])
        key = rng.randrange(1, 256)
        out += bytes(b ^ key for b in ogg[pos : pos + total])
        pos += total
    return bytes(out)


def run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([PY, *args], capture_output=True, text=True, encoding="utf-8")


def main() -> int:
    fails = 0

    def check(name: str, ok: bool, detail: str = "") -> None:
        nonlocal fails
        print(("  PASS  " if ok else "  FAIL  ") + name + (("  " + detail) if not ok else ""))
        if not ok:
            fails += 1

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)

        print("[1] XP3 解析 / 导出")
        ogg_bytes = make_ogg(str(tmp / "a.ogg"))
        xp3 = str(tmp / "test.xp3")
        build_fake_xp3([("voice/a.ogg", ogg_bytes), ("script/b.ks", b"*start\r\nhello\r\n")], xp3)

        info = run(str(ROOT / "xp3" / "xp3_tool.py"), "info", xp3)
        check("info 能跑", info.returncode == 0, info.stderr[:200])
        if info.returncode == 0:
            data = json.loads(info.stdout)
            check("条目数 = 2", data["entries"] == 2, str(data))

        out_dir = str(tmp / "out")
        ext = run(str(ROOT / "xp3" / "xp3_tool.py"), "extract", xp3, "-o", out_dir, "-e", ".ogg")
        check("extract 能跑", ext.returncode == 0, ext.stderr[:200])
        got = Path(out_dir) / "voice" / "a.ogg"
        check("导出的 ogg 原始字节一致", got.exists() and got.read_bytes() == ogg_bytes)

        print("[2] Ogg 逐页解密")
        enc_dir = tmp / "enc"
        enc_dir.mkdir()
        (enc_dir / "a.ogg").write_bytes(encrypt_pages(ogg_bytes))
        dec_dir = tmp / "dec"
        dec = run(
            str(ROOT / "xp3" / "decrypt_ogg_pages.py"),
            "-i", str(enc_dir), "-o", str(dec_dir), "--verify-crc",
        )
        check("解密脚本能跑", dec.returncode == 0, dec.stderr[:300])
        plain = dec_dir / "a.ogg"
        check("解回来和原文件一致", plain.exists() and plain.read_bytes() == ogg_bytes,
              f"size {plain.stat().st_size if plain.exists() else '-'} vs {len(ogg_bytes)}")

    print()
    if fails == 0:
        print("全部通过 ✅")
        return 0
    print(f"{fails} 项失败 ❌")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())




