"""Stage three. Assemble RPFRadio v1 from the snapshot and checked M4A manifest."""

from collections import defaultdict
from pathlib import Path

from awc import joaat
from storage import identity, inside, load, progress, save, sha


def describe(record, ref, texts=None):
    texts = texts or {}
    rate = record["channels"][0][2]
    duration = max(s[1] / s[2] for s in record["channels"])
    track = {"duration": duration}
    chapters, dj = {}, {}
    for _, sample, kind, value in record["markers"]:
        if sample / rate >= duration:
            continue
        if kind == "trackid" and isinstance(value, int):
            chapters[sample] = dict(
                start=sample / rate,
                sample=sample,
                trackId=value,
                **ref["titles"].get(str(value), {}),
            )
            for suffix, key in [("s", "title"), ("a", "artist")]:
                text = texts.get(str(joaat(f"{value}{suffix}")))
                if text:
                    chapters[sample][key] = text
        if kind == "dj":
            dj.setdefault(value, sample / rate)
    for which in ("intro", "outro"):
        a, b = dj.get(which + "_start"), dj.get(which + "_end")
        if a is not None and b is not None and a < b:
            track[which] = [a, b]
    if chapters:
        ordered = [chapters[k] for k in sorted(chapters)]
        if len(ordered) > 1:
            track["chapters"] = ordered
        for key in ("title", "artist"):
            if ordered[0].get(key):
                track[key] = ordered[0][key]
    return track


# These weights are an RPFRadio scheduling approximation. DAT151 supplies pool membership.
WEIGHTS = {"music": 6, "ident": 2, "dj_banter": 1, "advert": 1, "news": 1}


def playlist(pools, voices, ordered, primary="music", separate_spots=True):
    result = {"pools": pools, "voices": voices}
    if len(pools) == 1 and not ordered:
        result["shuffle"] = primary
        return result
    first = [{"to": primary, "weights": [1]}]
    table = {role: first for role in pools}
    table["first"] = first
    table[primary] = [
        {"to": role, "weights": [WEIGHTS["music" if role == primary else role]]}
        for role in pools
    ]
    if separate_spots and primary == "music" and len(set(pools.get("advert", ()))) >= 2:
        # Editorial fallback modeled on GTA VI music stations with separate spots.
        length = min(3, len(set(pools["advert"])))
        exit_to = "ident" if "ident" in pools else primary
        table["advert"] = [
            {"to": "advert", "weights": [["runLength", "advert", [1] * (length - 1) + [0]]]},
            {"to": exit_to, "weights": [["runLength", "advert", [0] * (length - 1) + [1]]]},
        ]
    result["rules"] = {
        "fallback": primary,
        "table": table,
        "history": {primary: 1},
        "sequential": [primary] if ordered else [],
    }
    return result


def role_for(name, group):
    if name == "tuner_ap_silence_music" or name.endswith("_intro") or "user_outro" in name:
        return None
    if name == "radio_news":
        return "news"
    if "ident" in name:
        return "ident"
    if "solo" in name:
        return "dj_banter"
    if "advert" in name or name.endswith("_ads"):
        return "advert"
    if group:
        return {0: "advert", 1: "ident", 2: "music", 3: "news", 5: "dj_banter", 12: "music"}.get(
            group["category"]
        )
    if name.endswith("_general"):
        return "dj_banter"
    if any(token in name for token in ("music", "mix", "radio_ap_", "mirrorpark_locked")):
        return "music"
    return None


def stations(meta, ref, tracks, by_path, report):
    result = []
    settings = defaultdict(list)
    for station in meta["stations"].values():
        settings[station["id"].lower()].extend(station["lists"])
    labels = {v: k for k, v in ref["station_names"].items()}
    list_names = {str(joaat(name)): name for name in ref["lists"]}
    news_groups = {str(joaat(name)): name for name in ("radio_news_01", "radio_news_02")}
    list_names.update(news_groups)
    for title, known in ref["stations"].items():
        station_id = labels[title]
        if station_id == "radio_19_user":
            report["excluded_stations"][title] = "requires_user_music"
            continue
        is_talk = "_talk_" in station_id
        primary = "talk" if is_talk else "music"
        groups = {str(h): list_names.get(str(h), str(h)) for h in settings[station_id]}
        # A station can have multiple DLC overrides. Include their named groups once.
        for name in known:
            if name == "radio_news" and news_groups.keys() <= meta["lists"].keys():
                groups.update(news_groups)
                continue
            key = str(int(name[5:], 16) if name.lower().startswith("hash_") else joaat(name))
            groups[key] = name
        pools = defaultdict(list)
        voices = defaultdict(list)
        for key, name in groups.items():
            group = meta["lists"].get(key)
            role = role_for(name, group)
            if not role:
                continue
            if role == "music":
                role = primary
            if group:
                report["rel_lists"].append([title, name])
                for sound in group["sounds"]:
                    clip = meta["sound_links"].get(str(sound))
                    if clip:
                        pools[role].append(clip)
                        report["direct_links"] += 1
                        continue
                    path = ref["sounds"].get(str(sound))
                    if path in by_path:
                        pools[role].append(by_path[path])
                        report["dictionary_links"] += 1
                    else:
                        report["unresolved_sounds"].append([title, name, f"{sound:08x}"])
            else:
                report["reference_lists"].append([title, name])
                pools[role].extend(by_path[p] for p in ref["lists"].get(name, []) if p in by_path)
        pools = {k: list(dict.fromkeys(v)) for k, v in pools.items() if v}
        if not pools.get(primary):
            report["empty_stations"].append(title)
            continue
        music = pools.get("music", [])
        for song in music:
            alias = tracks[song].get("alias")
            if alias and "intro" in tracks[song]:
                clips = [by_path[p] for p in ref["intros"].get(alias, []) if p in by_path]
                if clips:
                    voices["intro:" + alias] = clips
        ordered = is_talk or any("_ord" in name for name in known)
        kind = "ordered" if ordered else "assembled"
        if len(music) == 1 and tracks[music[0]].get("chapters"):
            kind = "loopedMix"
        result.append(
            {
                "name": title,
                "kind": "radio",
                "programmeType": kind,
                "playlist": playlist(pools, voices, ordered, primary, separate_spots=kind == "assembled"),
            }
        )
    return result


def publish(args):
    import gzip
    import json

    print("Loading radio metadata...", flush=True)
    base, out = args.base, args.output
    idx = load(base / "index.json")
    ref = json.loads(gzip.decompress((base / "names.json.gz").read_bytes()))
    manifest = load(out / "export_manifest.json")["items"]
    if set(manifest) != {identity(r) for r in idx["records"]}:
        raise ValueError("Manifest and extraction differ. Run build.")
    tracks = {}
    matches = defaultdict(list)
    report = {
        k: []
        for k in (
            "rel_lists",
            "reference_lists",
            "unresolved_sounds",
            "empty_stations",
            "unnamed",
            "ambiguous",
        )
    }
    report.update(
        direct_links=0,
        dictionary_links=0,
        excluded_stations={},
        missing_archives=idx.get("missing", []),
    )
    with progress("Checking M4A", len(idx["records"])) as show:
        for count, record in enumerate(idx["records"], 1):
            key = identity(record)
            item = manifest[key]
            file = inside(out, item["relative_file"])
            if (
                item["bank_sha256"] != record["sha256"]
                or file.stat().st_size != item["bytes"]
                or sha(file) != item["sha256"]
            ):
                raise ValueError(f"Export differs from manifest: {file}")
            track = describe(record, ref, idx["metadata"]["texts"])
            track["path"] = item["relative_file"]
            candidates = record["candidates"]
            if len(candidates) == 1:
                track["alias"] = candidates[0]
                matches[candidates[0]].append(key)
            elif not record.get("recovered_name"):
                report["unnamed"].append(key)
            label = " — ".join(track[k] for k in ("artist", "title") if track.get(k))
            if len(track.get("chapters", [])) > 1:
                label = Path(record["bank"]).stem.replace("_", " ")
            if label:
                track["title"] = label
                track["guideName"] = label
            elif track.get("alias"):
                track["guideName"] = track["alias"].split("/")[-1]
            tracks[key] = track
            show(count)
    unique = {p: ids[0] for p, ids in matches.items() if len(ids) == 1}
    report["ambiguous"] = [p for p, ids in matches.items() if len(ids) > 1]
    report["missing_names"] = sorted(set(ref["tracks"]) - set(unique))
    programmes = stations(idx["metadata"], ref, tracks, unique, report)
    if not programmes:
        raise ValueError("No playable stations")
    report["counts"] = {
        "stations": len(programmes),
        "tracks": len(tracks),
        "named": len(unique),
        "recovered_names": sum("recovered_name" in r for r in idx["records"]),
        "intro": sum("intro" in t for t in tracks.values()),
        "outro": sum("outro" in t for t in tracks.values()),
        "chapters": sum(len(t.get("chapters", [])) for t in tracks.values()),
    }
    save(out / "library_report.json", report)
    save(
        out / "rpf_radio.json",
        {
            "version": 1,
            "title": "Grand Theft Auto V",
            "timeZone": "America/Los_Angeles",
            "stations": programmes,
            "tracks": tracks,
        },
    )
    print(report["counts"], out / "rpf_radio.json")
