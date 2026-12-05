"""KiriKiri XP3 索引解析 / 文件导出（Python 侧，不需要额外依赖）。

XP3（KiriKiri 引擎的归档格式）结构：

    magic        "XP3\\r\\n \\n\\x1a\\x8bg\\x01"   (11 字节)
    index_offset int64
    ...         文件数据...
    index        flag(1) 之后：0 = 明文，1 = zlib 压缩（先 pack_size 再 raw_size）

index 里是一串 chunk：

    File  {  info { flag, size, name(utf-16le) }   segm { 段表 }  }

每个段：flag(1) + 归档偏移(8) + 原始大小(8) + 归档大小(8)。
flag=1 表示这一段是 zlib 压缩的。

本工具只处理**明文索引**。索引本身被加密的游戏，需要先还原索引
（可用 xp3-brute 之类的工具），再拿这里的 extract 走流程。

用法：
    python xp3_tool.py info  game.xp3
    python xp3_tool.py extract game.xp3 -o out/ -e .ogg
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import struct
import sys
import zlib

XP3_MAGIC = b"XP3\r\n \n\x1a\x8bg\x01"


def parse_index(path: str) -> dict:
    """读取 XP3 的索引，返回 {version, entries:[{name,size,segs}]}。"""
    with open(path, "rb") as f:
        head = f.read(11)
        if head != XP3_MAGIC:
            raise ValueError(f"不是 XP3 文件（magic 不匹配）：{path}")

        index_offset = struct.unpack("<q", f.read(8))[0]

        # 索引有两种写法：有的版本在 index_offset 处先放一个 flag 字节，
        # 有的是直接一串 chunk（以 "File" 开头）。两种都兼容。
        f.seek(index_offset)
        if f.read(4) == b"File":
            f.seek(index_offset)
            data = f.read()
        else:
            f.seek(index_offset)
            flag = f.read(1)[0]
            if flag == 1:
                pack_size, raw_size = struct.unpack("<qq", f.read(16))
                data = zlib.decompress(f.read(pack_size))
            elif flag == 0:
                data = f.read()
            else:
                raise ValueError(f"未知的索引标志位：{flag}（索引可能被加密）")

    entries: list[dict] = []
    pos = 0
    n = len(data)

    def u32(p: int) -> int:
        return struct.unpack_from("<I", data, p)[0]

    def u64(p: int) -> int:
        return struct.unpack_from("<Q", data, p)[0]

    while pos + 12 <= n:
        tag = data[pos : pos + 4]
        size = u64(pos + 4)
        body = pos + 12

        if tag != b"File":
            pos = body + size
            if size == 0:
                break
            continue

        end = body + size
        p = body
        name = None
        fsize = 0
        segs: list[tuple[int, int, int, int]] = []

        while p + 12 <= end:
            stag = data[p : p + 4]
            ssize = u64(p + 4)
            sb = p + 12

            if stag == b"info":
                fsize = u64(sb + 4)
                nlen = struct.unpack_from("<H", data, sb + 12)[0]
                # 不同打包器的名字长度含义不一样：有的是字节数，有的是字符数。
                # 用「紧接着就是 segm chunk」来判定哪个是对的。
                name = None
                for mult in (1, 2):
                    nbytes = nlen * mult
                    if sb + 14 + nbytes > end:
                        continue
                    if data[sb + 14 + nbytes : sb + 14 + nbytes + 4] == b"segm":
                        name = data[sb + 14 : sb + 14 + nbytes].decode("utf-16-le", "replace")
                        break
                if name is None:
                    name = data[sb + 14 : sb + 14 + nlen].decode("utf-16-le", "replace")
            elif stag == b"segm":
                count = u64(sb + 4)
                q = sb + 12
                for _ in range(count):
                    segs.append((data[q], u64(q + 1), u64(q + 9), u64(q + 17)))
                    q += 25

            p = sb + ssize

        if name is not None:
            entries.append({"name": name, "size": fsize, "segs": segs})

        pos = end

    return {"entries": entries}


def read_entry(archive_path: str, entry: dict) -> bytes:
    """按段表把一条 entry 的数据读出来（自动解压被压缩的段）。"""
    buf = bytearray()
    with open(archive_path, "rb") as f:
        for seg_flag, seg_off, orig_size, arc_size in entry["segs"]:
            f.seek(seg_off)
            chunk = f.read(arc_size)
            if seg_flag == 1:
                chunk = zlib.decompress(chunk)
            buf += chunk
    return bytes(buf)


def cmd_info(args) -> int:
    info = parse_index(args.archive)
    entries = info["entries"]
    exts = collections.Counter(os.path.splitext(e["name"])[1].lower() for e in entries)
    total = sum(e["size"] for e in entries)

    print(json.dumps({
        "archive": args.archive,
        "entries": len(entries),
        "total_mb": round(total / 1048576, 1),
        "extensions": exts.most_common(20),
    }, ensure_ascii=False, indent=2))

    if args.list:
        for e in entries[: args.list]:
            print(f"  {e['name']}  ({e['size']} bytes, {len(e['segs'])} segs)")
    return 0


def cmd_extract(args) -> int:
    info = parse_index(args.archive)
    want = tuple(x.lower() for x in args.ext)

    picked = [e for e in info["entries"] if e["name"].lower().endswith(want)]
    if not picked:
        print(f"没有任何文件匹配 {want}", file=sys.stderr)
        return 1

    os.makedirs(args.out, exist_ok=True)
    written = 0
    total = 0
    for e in picked:
        # 归档里的名字可能带路径，保留目录结构
        rel = e["name"].replace("\\", "/").lstrip("/")
        dst = os.path.join(args.out, rel)
        os.makedirs(os.path.dirname(dst) or args.out, exist_ok=True)
        data = read_entry(args.archive, e)
        with open(dst, "wb") as f:
            f.write(data)
        written += 1
        total += len(data)

    print(json.dumps({
        "extracted": written,
        "mb": round(total / 1048576, 1),
        "out": os.path.abspath(args.out),
    }, ensure_ascii=False))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="KiriKiri XP3 索引解析 / 导出")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_info = sub.add_parser("info", help="查看索引概览")
    p_info.add_argument("archive")
    p_info.add_argument("--list", type=int, default=0, help="额外列出前 N 条文件名")
    p_info.set_defaults(func=cmd_info)

    p_ext = sub.add_parser("extract", help="按后缀导出文件")
    p_ext.add_argument("archive")
    p_ext.add_argument("-o", "--out", required=True)
    p_ext.add_argument("-e", "--ext", nargs="+", default=[".ogg"], help="要导出的后缀，如 .ogg .ogg.sli")
    p_ext.set_defaults(func=cmd_extract)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())



