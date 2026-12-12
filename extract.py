"""Stage one. Read the PC installation and materialize an offline bank snapshot."""

import gzip
import json
import mmap
import shutil
from collections import defaultdict
from pathlib import Path

from awc import read_bank
from game_source import collect, game_keys
from rel import link_sounds
from storage import capture, progress, save

CONFIG = ("x64/audio/audio_rel.rpf", "x64b.rpf", "update/update.rpf", "update/update2.rpf")
SECOND_VOLUMES = ("mpbattle", "mpheist4", "mpsecurity")

# Wave names verified against JOAAT and scoped to their original speech banks.
RECOVERED_WAVE_NAMES = {
    ("radio_01_class_rock/intro", 0x0809989A): "carry_on_my_wayward_son_01",
    ("radio_01_class_rock/intro", 0x19C83C17): "carry_on_my_wayward_son_02",
    ("radio_02_pop/intro", 0x00934929): "something_got_me_started_01",
    ("radio_02_pop/intro", 0x12C8ED94): "something_got_me_started_02",
    ("radio_16_silverlake/general", 0x13C9B64B): "general_30",
    ("radio_17_funk/intro", 0x147284AB): "cant_hold_back_your_lovin_01",
    ("radio_17_funk/intro", 0x02556070): "cant_hold_back_your_lovin_02",
}


def sources(local, game):
    files = {}
    for root in (game, local):
        for file in (root / "x64/audio/sfx").glob("*.rpf"):
            if file.stem.lower().startswith("radio_"):
                files[file.relative_to(root).as_posix()] = file
        for file in (root / "update/x64/dlcpacks").glob("*/*.rpf"):
            files[file.relative_to(root).as_posix()] = file
    return files


def bank_records(bank, rel, bank_path, pack, names, reference):
    parts = bank_path.replace(".rpf/", "/").removesuffix(".awc").split("/")
    logical = "/".join(parts[parts.index("sfx") + 1 :]) if "sfx" in parts else "/".join(parts)
    base_radio = rel.lower().startswith("x64/audio/sfx/radio_")
    streams = bank["streams"]
    groups = [streams] if bank["flags"] & 4 else [[s] for s in streams]
    for subsong, channels in enumerate(groups, 1):
        candidates = set.intersection(*(names[pack, s[0]] for s in channels))
        filtered = {p for p in candidates if p == logical or p.rpartition("/")[0] == logical}
        if filtered or not base_radio:
            candidates = filtered
        if bank["flags"] & 4:
            if logical in reference["tracks"]:
                candidates = {logical}
            elif logical == "radio_01_class_rock/circle_in_the_sand":
                candidates = {"radio_02_pop/circle_in_the_sand"}
        ids = {s[0] for s in channels}
        markers = [m for m in bank["markers"] if m[0] in ids or m[0] == 0]
        if not base_radio and not candidates and not any(m[2] == "trackid" for m in markers):
            continue
        record = {
            "archive": rel,
            "bank": bank_path,
            "offset": bank["offset"],
            "size": bank["size"],
            "encrypted": bool(bank["flags"] & 8),
            "subsong": subsong,
            "channels": channels,
            "markers": markers,
            "candidates": sorted(candidates),
        }
        if len(candidates) != 1:
            name = RECOVERED_WAVE_NAMES.get((logical, channels[0][0]))
            if not name and len(groups) == 1:
                name = Path(logical).name
            if name:
                record["recovered_name"] = name
        yield record


def extract(args):
    game, base = args.game.resolve(), args.base.resolve()
    dictionary = Path(__file__).with_name("names.json.gz")
    reference = json.loads(gzip.decompress(dictionary.read_bytes()))
    names = defaultdict(set)
    for path, track in reference["tracks"].items():
        for h in track["names"]:
            names[track["pack"], int(h)].add(path)
    print("Reading game keys...", flush=True)
    keys = game_keys(game / "GTA5.exe", base / ".awckey")
    meta = {"stations": {}, "lists": {}, "texts": {}, "sources": [], "streams": {}, "waves": {}}
    missing = []
    with progress("Reading metadata", len(CONFIG)) as show:
        for count, rel in enumerate(CONFIG, 1):
            file = game / rel
            if file.is_file():
                collect(file, keys, meta, audio=False)
            else:
                missing.append(rel)
            show(count)
    files = sources((args.source or game).resolve(), game)
    packs = {t["pack"] for t in reference["tracks"].values()} | {"mpsum", "mpbattle", "mp2023_01"}
    expected = []
    for pack in sorted(packs):
        if pack.startswith("radio_"):
            expected.append(f"x64/audio/sfx/{pack.upper()}.rpf")
        else:
            expected.append(f"update/x64/dlcpacks/{pack}/dlc.rpf")
    expected.extend(f"update/x64/dlcpacks/{pack}/dlc1.rpf" for pack in SECOND_VOLUMES)
    missing.extend(path for path in expected if path not in files)
    if missing:
        print("Missing archives:", *missing, sep="\n")
    archives_to_read = []
    for rel, file in sorted(files.items()):
        pack = file.stem.lower() if file.parent.name.lower() == "sfx" else file.parent.name.lower()
        if "dlcpacks/" not in rel or pack in packs:
            archives_to_read.append((rel, file, pack))
    records, archives = [], {}
    with progress("Extracting AWC", len(archives_to_read)) as show:
        for count, (rel, file, pack) in enumerate(archives_to_read, 1):
            banks = collect(file, keys, meta)
            selected = []
            with (
                file.open("rb") as handle,
                mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data,
            ):
                for offset, (path, size) in sorted(banks.items()):
                    if data[offset : offset + 4] != b"ADAT":
                        continue
                    try:
                        bank = read_bank(data, offset)
                    except ValueError as error:
                        if rel.startswith("x64/audio/sfx/"):
                            raise
                        print(f"\nSkipped {rel}/{path}: {error}", flush=True)
                        continue
                    if bank["size"] > size:
                        raise ValueError(f"AWC exceeds RPF entry: {rel}/{path}")
                    bank["size"] = size
                    selected.extend(bank_records(bank, rel, path, pack, names, reference))
            if selected:
                capture(file, selected, base)
                records.extend(selected)
                archives[rel] = {"size": file.stat().st_size}
            show(count)
    if not records or not meta["lists"] or not meta["texts"]:
        raise ValueError(
            "Incomplete installation. Check the game root, audio REL and English GXT2 archives."
        )
    print("Linking sounds and saving the index...", flush=True)
    link_sounds(meta, records)
    shutil.copyfile(dictionary, base / "names.json.gz")
    save(
        base / "index.json",
        {"archives": archives, "records": records, "metadata": meta, "missing": missing},
    )
    print(f"{len(records)} audio records → {base}")
