#!/usr/bin/env python3
"""Read-only VPK v1 reader used by the auto-organizer to fingerprint files."""

from __future__ import annotations

import hashlib
import mmap
import re
import struct
import zlib
from pathlib import Path

SIGNATURE = 0x55AA1234
EMBEDDED = 0x7FFF


class VpkReadError(Exception):
    pass


def _cstr(mm: mmap.mmap, pos: int, end: int) -> tuple[str, int]:
    nul = mm.find(b"\0", pos, end)
    if nul < 0:
        raise VpkReadError("目录树字符串没有终止符")
    return bytes(mm[pos:nul]).decode("utf-8", "surrogateescape"), nul + 1


def read_vpk(path: Path) -> dict:
    """Return addon info, slots hint input, and hash of every non-metadata entry.

    Raises VpkReadError on unsupported or malformed containers. Does not extract.
    """
    size = path.stat().st_size
    result = {"entries": {}, "entry_count": 0, "crc_failures": 0, "addoninfo_raw": None}
    try:
        with path.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            if size < 12:
                raise VpkReadError("文件太小，不是有效 VPK")
            sig, version, tree_size = struct.unpack_from("<III", mm, 0)
            if sig != SIGNATURE:
                hint = "ZIP" if mm[:4] == b"PK\x03\x04" else f"{sig:#x}"
                raise VpkReadError(f"不是 Valve VPK（文件头={hint}）")
            if version == 1:
                header_size = 12
            elif version == 2 and size >= 28:
                header_size = 28
            else:
                raise VpkReadError(f"不支持的 VPK 版本：{version}")
            if header_size + tree_size > size or tree_size > 64 * 1024 * 1024:
                raise VpkReadError("VPK 目录树大小异常")
            data_start, pos, end = header_size + tree_size, header_size, header_size + tree_size
            while True:
                ext, pos = _cstr(mm, pos, end)
                if not ext:
                    break
                while True:
                    directory, pos = _cstr(mm, pos, end)
                    if not directory:
                        break
                    while True:
                        filename, pos = _cstr(mm, pos, end)
                        if not filename:
                            break
                        if pos + 18 > end:
                            raise VpkReadError("目录项被截断")
                        crc, preload_len, archive, offset, length, term = struct.unpack_from("<IHHIIH", mm, pos)
                        pos += 18
                        if term != 0xFFFF:
                            raise VpkReadError("目录项终止标记异常")
                        preload = bytes(mm[pos : pos + preload_len])
                        pos += preload_len
                        if archive != EMBEDDED:
                            raise VpkReadError("暂不支持引用了外部 pak 的分卷 VPK 自动导入")
                        start, stop = data_start + offset, data_start + offset + length
                        if stop > size:
                            raise VpkReadError("条目数据越过文件末尾")
                        payload = preload + bytes(mm[start:stop])
                        if zlib.crc32(payload) & 0xFFFFFFFF != crc:
                            result["crc_failures"] += 1
                        leaf = filename if ext == " " else f"{filename}.{ext}"
                        raw_path = f"{directory.strip().strip('/')}/{leaf}".strip("/").replace("\\", "/")
                        norm = raw_path.lower()
                        hasher = hashlib.sha256(payload).hexdigest()
                        result["entries"][norm] = {"sha256": hasher, "size": len(payload)}
                        if norm == "addoninfo.txt":
                            result["addoninfo_raw"] = payload
                        result["entry_count"] += 1
            if result["crc_failures"]:
                raise VpkReadError(f"VPK 内有 {result['crc_failures']} 个条目 CRC 校验失败")
            return result
    except VpkReadError:
        raise
    except Exception as exc:
        raise VpkReadError(f"读取 VPK 失败：{type(exc).__name__}: {exc}") from exc


def read_vpk_entry(path: Path, entry_name: str, max_size: int = 8 * 1024 * 1024) -> bytes | None:
    """Return one embedded entry's bytes, or ``None`` when it is absent.

    Only the directory tree and the requested payload are read.  The entry must
    be stored in the VPK itself (not an external pak); its CRC and size limit
    are checked before returning the data.
    """
    wanted = str(entry_name).replace("\\", "/").strip("/").lower()
    size = path.stat().st_size
    try:
        with path.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            if size < 12:
                raise VpkReadError("文件太小，不是有效 VPK")
            sig, version, tree_size = struct.unpack_from("<III", mm, 0)
            if sig != SIGNATURE:
                raise VpkReadError("不是 Valve VPK")
            if version == 1:
                header_size = 12
            elif version == 2 and size >= 28:
                header_size = 28
            else:
                raise VpkReadError(f"不支持的 VPK 版本：{version}")
            if header_size + tree_size > size or tree_size > 64 * 1024 * 1024:
                raise VpkReadError("VPK 目录树大小异常")
            data_start, pos, end = header_size + tree_size, header_size, header_size + tree_size
            while True:
                ext, pos = _cstr(mm, pos, end)
                if not ext:
                    return None
                while True:
                    directory, pos = _cstr(mm, pos, end)
                    if not directory:
                        break
                    while True:
                        filename, pos = _cstr(mm, pos, end)
                        if not filename:
                            break
                        if pos + 18 > end:
                            raise VpkReadError("目录项被截断")
                        crc, preload_len, archive, offset, length, term = struct.unpack_from("<IHHIIH", mm, pos)
                        pos += 18
                        if term != 0xFFFF:
                            raise VpkReadError("目录项终止标记异常")
                        leaf = filename if ext == " " else f"{filename}.{ext}"
                        raw_path = f"{directory.strip().strip('/')}/{leaf}".strip("/").replace("\\", "/").lower()
                        preload_end = pos + preload_len
                        if preload_end > end:
                            raise VpkReadError("目录项预载数据被截断")
                        if raw_path == wanted:
                            if archive != EMBEDDED:
                                return None
                            if preload_len + length > max_size:
                                raise VpkReadError("目标条目过大")
                            start, stop = data_start + offset, data_start + offset + length
                            if stop > size:
                                raise VpkReadError("条目数据越过文件末尾")
                            payload = bytes(mm[pos:preload_end]) + bytes(mm[start:stop])
                            if zlib.crc32(payload) & 0xFFFFFFFF != crc:
                                raise VpkReadError("条目 CRC 校验失败")
                            return payload
                        pos = preload_end
    except VpkReadError:
        raise
    except Exception as exc:
        raise VpkReadError(f"读取 VPK 条目失败：{type(exc).__name__}: {exc}") from exc


def addon_title(raw: bytes | None, fallback: str) -> str:
    if not raw:
        return fallback
    text = None
    for enc in ("utf-8-sig", "gb18030"):
        try:
            cand = raw.decode(enc)
            if "\ufffd" not in cand:
                text = cand
                break
        except UnicodeDecodeError:
            pass
    if text is None:
        text = raw.decode("utf-8", errors="replace")
    match = re.search(r'(?i)\baddontitle\b\s+"([^"]+)"', text)
    if not match:
        match = re.search(r"(?i)\baddontitle\b\s+([^\r\n}]+)", text)
    if match:
        title = re.sub(r"\s+", " ", match.group(1).strip().strip('"')).strip()
        if title:
            return title
    return fallback
