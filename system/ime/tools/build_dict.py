# -*- coding: utf-8 -*-
"""把 rime 拼音词库转换为输入法使用的紧凑二进制词典 dict.bin。

源格式（pinyin_simp.dict.yaml）在分隔行 "..." 之后为:
    词<TAB>拼音音节(空格分隔)<TAB>权重

输出 dict.bin 结构（小端）:
    Header (24 bytes):
        magic  4s   b"PYD1"
        version u32 1
        count   u32
        indexOff u32
        keyOff   u32
        textOff  u32
    Index[count] (16 bytes):
        keyOff  u32   键在 key blob 中的字节偏移
        keyLen  u16   键长度（纯 a-z 字母）
        textLen u16   词条 UTF-16 码元数
        weight  u32   词频权重
        textOff u32   词条在 text blob 中的字节偏移
    key blob:  ASCII 键连续存放
    text blob: UTF-16LE 词条连续存放
"""
import os
import sys
import struct

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "dict", "pinyin_simp.dict.yaml")
OUT = os.path.join(HERE, "..", "dict", "dict.bin")


def load_entries(path):
    entries = []
    started = False
    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.rstrip("\r\n")
            if not started:
                if line.strip() == "...":
                    started = True
                continue
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            text = parts[0].strip()
            pinyin = parts[1].strip()
            if not text or not pinyin:
                continue
            key = "".join(pinyin.split()).lower()
            if not key or any(c < "a" or c > "z" for c in key):
                continue
            try:
                weight = int(parts[2]) if len(parts) > 2 and parts[2].strip() else 0
            except ValueError:
                weight = 0
            entries.append((key, text, weight))
    return entries


def main():
    entries = load_entries(SRC)
    # 同一键、同一词只保留最高权重
    dedup = {}
    for key, text, weight in entries:
        k = (key, text)
        if k not in dedup or weight > dedup[k]:
            dedup[k] = weight
    entries = [(k, t, w) for (k, t), w in dedup.items()]
    entries.sort(key=lambda e: (e[0], -e[2], e[1]))

    index_size = 16 * len(entries)
    header_size = 24
    index_off = header_size
    key_off = index_off + index_size

    key_blob = bytearray()
    text_blob = bytearray()
    index = bytearray()
    for key, text, weight in entries:
        kb = key.encode("ascii")
        tb = text.encode("utf-16-le")
        if len(kb) > 0xFFFF or len(tb) // 2 > 0xFFFF:
            continue
        index += struct.pack("<IHHII", len(key_blob), len(kb), len(tb) // 2, weight, len(text_blob))
        key_blob += kb
        text_blob += tb

    text_off = key_off + len(key_blob)
    header = struct.pack("<4sIIIII", b"PYD1", 1, len(entries), index_off, key_off, text_off)

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    tmp = OUT + ".tmp"
    with open(tmp, "wb") as f:
        f.write(header)
        f.write(index)
        f.write(key_blob)
        f.write(text_blob)
    os.replace(tmp, OUT)

    print("entries : %d" % len(entries))
    print("size    : %.2f MB" % (os.path.getsize(OUT) / 1024.0 / 1024.0))
    print("output  : %s" % os.path.abspath(OUT))


if __name__ == "__main__":
    sys.exit(main())
