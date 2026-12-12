"""Rebuild the portable name index from the user's trusted convert_gta5_audio checkout."""

import gzip
import json
import runpy
import sys
from pathlib import Path

from awc import joaat


def build(root):
    converter = runpy.run_path(str(root / "convert_gta5_audio.py"))
    sim = json.loads((root / "new_sim_radio_stations.json").read_text())
    merged = json.loads((root / "info_merged.json").read_text())
    packs = {"dlc_hei4": "mpheist4"}
    for group in merged["TrackLists"].values():
        for track in group.get("Tracks", []):
            dlc = track.get("DlcPath", group.get("DlcPath", ""))
            if "dlcpacks/" in dlc and track.get("Path"):
                packs[track["Path"].split("/")[0]] = dlc.split("dlcpacks/")[1].split("/")[0]
    tracks, lists, titles, sounds = {}, {}, {}, {}
    paths = {
        t["id"]: t["path"] for group in sim["trackLists"] for t in group["tracks"] if t.get("path")
    }
    intros = {}
    for group in sim["trackLists"]:
        lists[group["id"]] = []
        for track in group["tracks"]:
            path = track.get("path")
            if not path or "/" not in path:
                continue
            folder, name = path.rsplit("/", 1)
            candidates = converter["possible_src_audio_names"](folder, name)
            archive = candidates[0].get("dir_path", folder).split("/")[0]
            hashes = {}
            for c in candidates:
                word = c["original_name"].removesuffix(".wav").lower()
                code = c.get("hashed_name")
                h = int(code.removesuffix(".wav"), 16) if code else joaat(word) & 0x1FFFFFFF
                hashes[h] = word
            tracks[path] = {"pack": packs.get(archive, archive), "names": hashes}
            lists[group["id"]].append(path)
            sounds[joaat(track["id"])] = path
            if track.get("intro"):
                intros[path] = [paths[i] for i in track["intro"] if i in paths]
            for marker in track.get("markers", {}).get("track", []):
                if "id" in marker:
                    titles[marker["id"]] = {
                        k: marker[k] for k in ("title", "artist") if marker.get(k)
                    }
    stations = {s["meta"]["title"]: s["trackLists"] for s in sim["stations"]}
    return {
        "intros": intros,
        "tracks": tracks,
        "lists": lists,
        "titles": titles,
        "stations": stations,
        "sounds": sounds,
        "station_names": {s["id"]: s["meta"]["title"] for s in sim["stations"]},
    }


if __name__ == "__main__":
    dest = Path(__file__).with_name("names.json.gz")
    dest.write_bytes(
        gzip.compress(json.dumps(build(Path(sys.argv[1])), ensure_ascii=False).encode(), mtime=0)
    )
