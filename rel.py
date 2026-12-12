"""Station settings and track list records in GTA V PC DAT151."""

import struct


def records(data, expected):
    typ, size = struct.unpack_from("<II", data)
    if typ != expected:
        raise ValueError(f"Expected DAT{expected}, got {typ}")
    (names,) = struct.unpack_from("<I", data, 8 + size)
    pos = 12 + size + names
    (count,) = struct.unpack_from("<I", data, pos)
    for i in range(count):
        name, off, length = struct.unpack_from("<III", data, pos + 4 + i * 12)
        if off + length > size:
            raise ValueError("REL record exceeds data block")
        item = data[8 + off : 8 + off + length]
        if item:
            yield name, item


def parse_rel(data):
    stations, groups = {}, {}
    for name, item in records(data, 151):
        if item[0] == 25:
            (n,) = struct.unpack_from("<I", item, 52)
            stations[name] = {
                "id": item[18:50].split(b"\0")[0].decode("ascii"),
                "flags": struct.unpack_from("<I", item, 4)[0],
                "lists": list(struct.unpack_from(f"<{n}I", item, 56)),
            }
        elif item[0] == 26:
            (n,) = struct.unpack_from("<I", item, 68)
            if 72 + 8 * n > len(item):
                raise ValueError("Invalid REL track count")
            pairs = list(struct.iter_unpack("<II", item[72 : 72 + 8 * n]))
            groups[name] = {
                "category": item[8],
                "sounds": [s for _, s in pairs],
                "contexts": [c for c, _ in pairs],
            }
    return stations, groups


def text_table(data):
    magic, count = struct.unpack_from("<4sI", data)
    if magic != b"2TXG":
        raise ValueError("Invalid GXT2")
    return {
        str(key): data[offset : data.index(b"\0", offset)].decode("utf8")
        for key, offset in struct.iter_unpack("<II", data[8 : 8 + 8 * count])
    }


def read_sounds(data, streams, waves):
    """DAT54 variable sound header. A flag byte of AA omits its whole field group."""
    widths = (
        4,
        2,
        2,
        2,
        2,
        2,
        2,
        2,
        2,
        2,
        4,
        4,
        2,
        2,
        2,
        4,
        2,
        2,
        2,
        2,
        4,
        2,
        1,
        1,
        1,
        4,
        4,
        2,
        2,
        2,
        2,
        2,
    )
    for name, item in records(data, 54):
        if item[0] not in (8, 12):
            continue
        pos = 5
        for group, flags in enumerate(item[1:5]):
            if flags != 0xAA:
                pos += sum(widths[group * 8 + i] for i in range(8) if flags & (1 << i))
        if item[0] == 8:
            count = item[pos + 4]
            streams[name] = struct.unpack_from(f"<{count}I", item, pos + 5)
        else:
            waves[name] = struct.unpack_from("<II", item, pos)


def link_sounds(metadata, records):
    """Resolve SoundRef → StreamingSound → SimpleSound → physical AWC and wave."""
    from collections import defaultdict

    from awc import joaat
    from storage import identity

    lookup = defaultdict(set)
    for record in records:
        bank = record["bank"].replace(".rpf/", "/").removesuffix(".awc")
        bank = bank.split("/sfx/")[-1]
        for wave, *_ in record["channels"]:
            lookup[joaat(bank), wave].add(identity(record))
    streams = metadata.pop("streams")
    waves = metadata.pop("waves")
    links = {}
    for group in metadata["lists"].values():
        for sound in group["sounds"]:
            matches = []
            for child in streams.get(sound, ()):
                if child not in waves:
                    continue
                container, wave = waves[child]
                matches.append(lookup[container, wave & 0x1FFFFFFF])
            if matches:
                candidates = set.intersection(*matches)
                if len(candidates) == 1:
                    links[sound] = next(iter(candidates))
    metadata["sound_links"] = links
