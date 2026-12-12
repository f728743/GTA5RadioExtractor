"""Read selected RPF entries in-place, including embedded archives, from the PC installation."""

import mmap
import os
import struct

from rpf.keys import GtaKeys
from rpf.rpf import Archive, BinaryFileEntry


def game_keys(exe, output):
    keys = GtaKeys.from_enhanced_exe(exe)
    output.parent.mkdir(exist_ok=True, parents=True)
    words = struct.unpack("<4I", keys.awc)
    with os.fdopen(os.open(output, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as file:
        file.write(struct.pack(">4I", *(w ^ 0x7B3A207F for w in words)))
    return keys


def walk(data, keys, name, size, base=0, prefix="", descend=lambda p: True):
    archive = Archive("", keys, data=data, name=name, start=base, file_size=size)
    for entry in archive.list_files():
        if not isinstance(entry, BinaryFileEntry):
            continue
        path = prefix + entry.path
        offset = base + entry.file_offset * 512
        if entry.name.lower().endswith(".rpf") and data[offset : offset + 4] == b"7FPR":
            if descend(path):
                yield from walk(
                    data,
                    keys,
                    entry.name,
                    entry.file_uncompressed_size,
                    offset,
                    path.rsplit("/", 1)[0] + "/",
                    descend,
                )
        else:
            yield path, offset, entry, archive


def entries(file, keys, descend=lambda p: True):
    with file.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
        yield from walk(data, keys, file.name, len(data), descend=descend)


def collect(file, keys, metadata, *, audio=True):
    from rel import parse_rel, read_sounds, text_table

    # Audio packs and the English text pack are the relevant nested archives.
    def relevant(path):
        return (
            "/audio/" in path
            or ("english" in path or "american" in path)
            or path.endswith("/audio_rel.rpf")
        )

    banks = {}
    for path, offset, entry, archive in entries(file, keys, relevant):
        if path.endswith(".awc") and audio:
            banks[offset] = (path, entry.file_uncompressed_size)
        elif path.endswith("sounds.dat54.rel"):
            read_sounds(archive.extract(entry), metadata["streams"], metadata["waves"])
            metadata["sources"].append(file.parent.name + "/" + path)
        elif path.endswith("game.dat151.rel"):
            stations, groups = parse_rel(archive.extract(entry))
            if stations or groups:
                metadata["sources"].append(file.parent.name + "/" + path)
                for key, station in stations.items():
                    previous = metadata["stations"].get(key)
                    if previous and previous["id"] == station["id"]:
                        station["lists"] = list(dict.fromkeys(previous["lists"] + station["lists"]))
                    metadata["stations"][key] = station
                metadata["lists"].update(groups)
        elif path.endswith("/trackid.gxt2"):
            metadata["texts"].update(text_table(archive.extract(entry)))
            metadata["sources"].append(file.parent.name + "/" + path)
    return banks
