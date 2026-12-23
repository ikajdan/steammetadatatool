# SPDX-FileCopyrightText: 2026 Ignacy Kajdan <ignacy.kajdan@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import hashlib
import io
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from zlib import crc32

from .binary import BinaryReader
from .keyvalues import KV1StringTable, read_kv1_object

MAGIC = 0x0756442A
HEADER = struct.Struct("<11I")
# App ID, payload offset/length, state, change number, timestamp, token,
# token flag, source SHA-1, opaque metadata, then a NUL-terminated region.
ENTRY = struct.Struct("<6IQx20s26x")


def shard_paths(directory: Path) -> list[Path]:
    return sorted(
        p for p in directory.glob("appinfo_[0-9a-fA-F][0-9a-fA-F].vdf") if p.is_file()
    )


@dataclass
class Entry:
    index_offset: int
    appid: int
    state: int
    change: int
    timestamp: int
    token: int
    sha1: bytes
    payload: bytes

    def decode(self, table: KV1StringTable) -> dict[str, Any]:
        data = self.payload[20:]
        if hashlib.sha1(data).digest() != self.payload[:20]:
            raise ValueError(f"Invalid appinfo payload checksum for {self.appid}")
        reader = BinaryReader(io.BytesIO(data))
        result = read_kv1_object(reader, string_table=table)
        if reader.tell() != len(data):
            raise ValueError(f"Unexpected trailing appinfo data for {self.appid}")
        return result


@dataclass
class Shard:
    universe: int
    number: int
    total: int
    index: bytes
    table: KV1StringTable
    entries: list[Entry]

    @classmethod
    def parse(cls, raw: bytes) -> Shard:
        if len(raw) < HEADER.size:
            raise ValueError("Truncated appinfo shard header")
        (
            magic,
            universe,
            number,
            total,
            count,
            index_size,
            keys,
            pool_size,
            data_size,
            index_crc,
            header_crc,
        ) = HEADER.unpack_from(raw)
        if (
            magic != MAGIC
            or number >= total
            or crc32(raw[: HEADER.size - 4]) != header_crc
        ):
            raise ValueError("Invalid appinfo shard header")
        pool_start = HEADER.size + index_size
        data_start = pool_start + pool_size
        if (
            data_start + data_size != len(raw)
            or crc32(raw[HEADER.size : data_start]) != index_crc
        ):
            raise ValueError("Invalid appinfo shard index or size")
        index = raw[HEADER.size : pool_start]
        strings = raw[pool_start:data_start].split(b"\0")
        if strings.pop() or len(strings) != keys:
            raise ValueError("Invalid appinfo shard string table")
        table = KV1StringTable(
            tuple(s.decode("utf-8") for s in strings), inline_values=True
        )
        entries = []
        pos = offset = 0
        for _ in range(count):
            end = index.find(b"\0", pos + ENTRY.size)
            if end < 0:
                raise ValueError("Truncated appinfo shard index")
            appid, start, size, state, change, timestamp, token, sha1 = (
                ENTRY.unpack_from(index, pos)
            )
            if start != offset or size < 20 or start + size > data_size:
                raise ValueError(f"Invalid appinfo payload range for {appid}")
            offset += size
            entries.append(
                Entry(
                    pos,
                    appid,
                    state,
                    change,
                    timestamp,
                    token,
                    sha1,
                    raw[data_start + start : data_start + offset],
                )
            )
            pos = end + 1
        if pos != index_size or offset != data_size:
            raise ValueError("Inconsistent appinfo shard sizes")
        return cls(universe, number, total, index, table, entries)

    def encode(self, strings: list[str]) -> bytes:
        index = bytearray(self.index)
        data = bytearray()
        for entry in self.entries:
            struct.pack_into(
                "<II", index, entry.index_offset + 4, len(data), len(entry.payload)
            )
            data.extend(entry.payload)
        pool = b"".join(s.encode("utf-8") + b"\0" for s in strings)
        header = HEADER.pack(
            MAGIC,
            self.universe,
            self.number,
            self.total,
            len(self.entries),
            len(index),
            len(strings),
            len(pool),
            len(data),
            crc32(index + pool),
            0,
        )[:-4]
        return header + struct.pack("<I", crc32(header)) + index + pool + data
