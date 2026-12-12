"""Read sector-aligned PC AWC headers and marker chunks inside retail RPF7 files."""

import math
import struct


def joaat(name):
    value = 0
    for byte in name.lower().encode():
        value = ((value + byte) * 1025) & 0xFFFFFFFF
        value ^= value >> 6
    value = value * 9 & 0xFFFFFFFF
    return ((value ^ (value >> 11)) * 32769) & 0xFFFFFFFF


TAGS = {joaat(s): s for s in ("trackid", "dj", "beat", "rockout", "bar")}
VALUES = {
    joaat(s): s for s in ("intro_start", "intro_end", "outro_start", "outro_end", "start", "end")
}


def read_bank(data, base):
    version, flags, count, end = struct.unpack_from("<HHII", data, base + 4)
    if version != 1 or flags >> 8 != 255 or not 1 <= count <= 8192:
        raise ValueError("unsupported header")
    pos = 16 + (2 * count if flags & 1 else 0)
    if not pos + 4 * count <= end <= pos + 60 * count or base + end > len(data):
        raise ValueError("invalid header length")
    entries = struct.unpack_from(f"<{count}I", data, base + pos)
    pos += 4 * count
    if pos + 8 * sum(entry >> 29 for entry in entries) != end:
        raise ValueError("invalid chunk count")
    extent = end
    streams = []
    markers = []
    has_data = False
    for entry in entries:
        sid = entry & 0x1FFFFFFF
        for _ in range(entry >> 29):
            (word,) = struct.unpack_from("<Q", data, base + pos)
            pos += 8
            tag, size, offset = word >> 56, word >> 28 & 0xFFFFFFF, word & 0xFFFFFFF
            if size and (offset < end or base + offset + size > len(data)):
                raise ValueError("invalid chunk extent")
            extent = max(extent, offset + size)
            at = base + offset
            if tag == 0x55 and size:
                has_data = True
            elif tag == 0x48 and sid == 0:
                if size < 12:
                    raise ValueError("short music format")
                (channels,) = struct.unpack_from("<I", data, at + 8)
                if channels == 0 or size != 12 + channels * 16:
                    raise ValueError("invalid channel table")
                for i in range(channels):
                    wave, samples, _, rate, codec = struct.unpack_from(
                        "<IIhHB", data, at + 12 + i * 16
                    )
                    streams.append((wave, samples, rate, codec))
            elif tag == 0xFA:
                if size < 20:
                    raise ValueError("short sound format")
                samples, rate, codec = struct.unpack_from("<I4xH9xB", data, at)
                streams.append((sid, samples, rate, codec))
            elif tag == 0xBD:
                if size % 16:
                    raise ValueError("invalid marker size")
                for i in range(0, size, 16):
                    typ, raw, sample, _ = struct.unpack_from("<4I", data, at + i)
                    (number,) = struct.unpack_from("<f", data, at + i + 4)
                    label = TAGS.get(typ, f"0x{typ:08x}")
                    value = VALUES.get(raw, f"0x{raw:08x}")
                    if label in ("trackid", "beat", "bar") and math.isfinite(number):
                        value = int(number) if number.is_integer() else number
                    markers.append([sid, sample, label, value])
    if not has_data or not streams or any(not r or not s for _, s, r, _ in streams):
        raise ValueError("missing audio format or data")
    return {"offset": base, "size": extent, "flags": flags, "streams": streams, "markers": markers}
