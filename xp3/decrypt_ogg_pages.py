"""逐页还原被单字节 XOR 加密的 Ogg 音频（KiriKiri 常见做法）。

思路
----
这类加密不是整文件一个 key，而是**每一页**用一个不同的单字节 key。
好处是解密不用知道算法细节：逐页尝试 256 个 key，能通过 Ogg 页结构校验的那个就是正解。

校验什么（这才是关键，不能只看开头像不像）：
  - 头部 "OggS"
  - version = 0
  - header_type 只用低 3 位
  - granule / serial / seqno / crc 位置
  - lacing table 加起来要正好等于页长
  - 页尾不能越界
  - 同一路数据流（serial）前后必须一致
  - 可选：整页 CRC32（Ogg 用多项式 0x04c11db7，无反射、初值 0）

加密强度不高但足够挡住直接播放——真正麻烦的是"key 只对某几页"这种不规则情况，
这个脚本每页都重新猜 key，所以页内 key 一致就能过。

用法
----
    python decrypt_ogg_pages.py -i raw/ -o decrypted/ -e .ogg
    python decrypt_ogg_pages.py -i raw/ -o decrypted/ --verify-crc --report report.json

对非 Ogg 的小文本（比如 .ogg.sli 字幕）用"可打印字符最多"的单字节 key 猜。
"""

from __future__ import annotations

import argparse
import json
import os
import sys

# Ogg CRC32：多项式 0x04C11DB7，无反射，初值 0，不做最终异或
_CRC_TABLE = []
for _i in range(256):
    _r = _i << 24
    for _ in range(8):
        _r = ((_r << 1) ^ 0x04C11DB7) if (_r & 0x80000000) else (_r << 1)
    _CRC_TABLE.append(_r & 0xFFFFFFFF)


def ogg_crc(data: bytes) -> int:
    crc = 0
    for b in data:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ _CRC_TABLE[((crc >> 24) & 0xFF) ^ b]
    return crc


def page_at(data: bytes, pos: int, key: int, verify_crc: bool = False):
    """如果 pos 处是 key 解出来的合法 Ogg 页，返回 (总长, serial, 是否CRC正确)，否则 None。"""
    n = len(data)
    if n - pos < 27:
        return None

    if key == 0:
        head = data[pos : pos + 27]
    else:
        head = bytes(b ^ key for b in data[pos : pos + 27])

    if head[0:4] != b"OggS" or head[4] != 0 or (head[5] & 0xF8):
        return None

    nsegs = head[26]
    if n - pos < 27 + nsegs:
        return None

    if key == 0:
        lace = data[pos + 27 : pos + 27 + nsegs]
    else:
        lace = bytes(b ^ key for b in data[pos + 27 : pos + 27 + nsegs])

    total = 27 + nsegs + sum(lace)
    if pos + total > n:
        return None

    serial = head[14:18]
    crc_ok = None
    if verify_crc:
        page = head + (lace if key == 0 else bytes(b ^ key for b in lace))
        if key != 0:
            page = bytes(b ^ key for b in data[pos : pos + total])
        body = bytearray(page)
        stored = int.from_bytes(body[22:26], "little")
        body[22:26] = b"\x00\x00\x00\x00"
        crc_ok = (ogg_crc(bytes(body)) == stored)
        if not crc_ok:
            return None

    return total, serial, crc_ok


def decode_ogg(data: bytes, verify_crc: bool = False) -> tuple[bytes, dict]:
    """逐页解密整个 Ogg 流。返回 (明文, 统计)。"""
    out = bytearray()
    pos = 0
    n = len(data)
    cur_key = None
    serial = None
    stats = {"pages": 0, "lost_bytes": 0, "keys": {}}

    while pos < n:
        # 先试上一页的 key（音频通常连续用同一个 key），不行再全试
        candidates = []
        if cur_key is not None:
            candidates.append(cur_key)
        candidates.extend(k for k in range(256) if k != cur_key)

        hit = None
        for key in candidates:
            r = page_at(data, pos, key, verify_crc)
            if r is None:
                continue
            total, ser, _ = r
            if serial is not None and ser != serial:
                continue  # 同一条流 serial 必须一致，排掉误判
            hit = (key, total, ser)
            break

        if hit is None:
            pos += 1
            stats["lost_bytes"] += 1
            continue

        key, total, ser = hit
        serial = ser
        cur_key = key
        stats["keys"][str(key)] = stats["keys"].get(str(key), 0) + 1

        if key == 0:
            out += data[pos : pos + total]
        else:
            out += bytes(b ^ key for b in data[pos : pos + total])
        pos += total
        stats["pages"] += 1

    return bytes(out), stats


def decode_text(data: bytes) -> tuple[bytes, int]:
    """小文本文件：挑让前 64 字节可打印字符最多的那个单字节 key。"""
    best = (-1, 0)
    for key in range(256):
        head = bytes(b ^ key for b in data[:64])
        score = sum(1 for c in head if 32 <= c < 127 or c in (9, 10, 13))
        if score > best[0]:
            best = (score, key)
    key = best[1]
    return bytes(b ^ key for b in data), key


def main() -> int:
    ap = argparse.ArgumentParser(description="逐页解密单字节 XOR 的 Ogg")
    ap.add_argument("-i", "--input", required=True, help="含加密文件的目录")
    ap.add_argument("-o", "--output", required=True, help="输出目录")
    ap.add_argument("-e", "--ext", default=".ogg", help="按 Ogg 处理的扩展名")
    ap.add_argument("--verify-crc", action="store_true", help="额外校验整页 CRC（更严格，但更慢）")
    ap.add_argument("--report", default="", help="把统计写到这个 JSON 文件")
    args = ap.parse_args()

    files = []
    for root, _dirs, names in os.walk(args.input):
        for name in names:
            files.append(os.path.join(root, name))
    files.sort()

    stats = {"total": len(files), "ogg_ok": 0, "ogg_bad": 0, "text": 0}
    bad = []

    for src in files:
        rel = os.path.relpath(src, args.input)
        dst = os.path.join(args.output, rel)
        os.makedirs(os.path.dirname(dst) or args.output, exist_ok=True)

        with open(src, "rb") as f:
            data = f.read()

        if rel.lower().endswith(args.ext):
            plain, st = decode_ogg(data, args.verify_crc)
            with open(dst, "wb") as f:
                f.write(plain)
            ok = st["pages"] > 0 and st["lost_bytes"] == 0 and len(plain) == len(data)
            stats["ogg_ok" if ok else "ogg_bad"] += 1
            if not ok:
                bad.append({
                    "file": rel, "in": len(data), "out": len(plain),
                    "pages": st["pages"], "lost": st["lost_bytes"],
                })
        else:
            plain, key = decode_text(data)
            with open(dst, "wb") as f:
                f.write(plain)
            stats["text"] += 1

    print(json.dumps(stats, ensure_ascii=False, indent=2))
    for b in bad[:10]:
        print("  失败:", b, file=sys.stderr)

    if args.report:
        with open(args.report, "w", encoding="utf-8") as f:
            json.dump({"stats": stats, "failed": bad}, f, ensure_ascii=False, indent=2)

    return 0 if stats["ogg_bad"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
