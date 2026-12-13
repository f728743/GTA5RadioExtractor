"""Stage three. Assemble RPFRadio v1 from the snapshot and checked M4A manifest."""

from collections import defaultdict
from pathlib import Path

from station_metadata import add_station_metadata
from awc import joaat
from modes import selections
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
    history = {primary: 1}
    if "advert" in pools and separate_spots and primary == "music":
        history["advert"] = min(2, len(set(pools["advert"])) - 1)
    for edge in table[primary]:
        if edge["to"] == "news":
            # Editorial spacing between news bulletins; times are seconds from the previous end.
            edge["weights"].append(["secondsSince", "news", [[0, 0], [3599, 0], [3600, 1]]])
    result["rules"] = {
        "fallback": primary,
        "table": table,
        "history": history,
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
    for title in ref["stations"]:
        station_id = labels[title]
        if station_id == "radio_19_user":
            report["excluded_stations"][title] = "requires_user_music"
            continue
        is_talk = "_talk_" in station_id
        primary = "talk" if is_talk else "music"
        # Select list IDs from the station record. A name dictionary labels a
        # hash or resolves a sound; it cannot attach another station's pool.
        groups = {}
        linked = dict.fromkeys(settings[station_id])
        for h in linked:
            group = meta["lists"].get(str(h))
            if not group:
                continue
            name = list_names.get(str(h), f"hash_{h:08x}")
            role = role_for(name, group)
            if role:
                groups[name] = (primary if role == "music" else role, group)

        # Global news lists have no direct station reference. Require actual
        # station-specific TO_NEWS audio as evidence for opting into bulletins.
        cue = station_id + "_to_news"
        if any(path in by_path for path in ref["lists"].get(cue, [])):
            for key, name in news_groups.items():
                if key in meta["lists"]:
                    groups[name] = ("news", meta["lists"][key])

        resolved = {}
        for name, (role, group) in groups.items():
            report["rel_lists"].append([title, name])
            ids = []
            for sound in group["sounds"]:
                key = str(sound)
                clip = meta["sound_links"].get(key)
                if clip in tracks:
                    report["direct_links"] += 1
                else:
                    clip = by_path.get(ref["sounds"].get(key))
                    if clip is None:
                        report["unresolved_sounds"].append([title, name, f"{sound:08x}"])
                        continue
                    report["dictionary_links"] += 1
                ids.append(clip)
            if ids:
                resolved[name] = (role, ids)

        # Standalone GENERAL speech lives in station-specific AWC banks.
        # The dictionary supplies wave names; keep only locally resolved IDs.
        for name in ref["stations"][title]:
            if name.endswith("_general") and name not in resolved:
                ids = [by_path[path] for path in ref["lists"].get(name, []) if path in by_path]
                if ids:
                    resolved[name] = ("dj_banter", ids)
                    report["reference_lists"].append([title, name])

        ordered, modes = selections(station_id, resolved, primary)
        programmes = {}
        for label, names in modes:
            pools = defaultdict(list)
            for name in names:
                if name in resolved:
                    role, ids = resolved[name]
                    pools[role].extend(ids)
            pools = {role: list(dict.fromkeys(ids)) for role, ids in pools.items()}
            if primary not in pools:
                continue
            voices = {}
            for song in pools.get("music", []):
                alias = tracks[song].get("alias")
                if alias and "intro" in tracks[song]:
                    start, end = tracks[song]["intro"]
                    intros = [by_path[p] for p in ref["intros"].get(alias, [])
                              if p in by_path and tracks[by_path[p]]["duration"] <= end - start]
                    if intros:
                        voices["intro:" + alias] = intros
            for role, suffix in (("advert", "_to_ad"), ("news", "_to_news")):
                if role in pools and "music" in pools:
                    cues = [by_path[p] for p in ref["lists"].get(station_id + suffix, []) if p in by_path]
                    if cues:
                        voices["before:" + role] = cues
            programme = playlist(pools, voices, ordered, primary, separate_spots=not ordered)
            if programme not in programmes.values():
                programmes[label] = programme
        if not programmes:
            report["empty_stations"].append(title)
            continue
        label = next(iter(programmes))
        main = programmes.pop(label)
        kind = "ordered" if ordered else "assembled"
        music = main["pools"].get("music", [])
        if len(music) == 1 and tracks[music[0]].get("chapters"):
            kind = "loopedMix"
        station = dict(name=title, kind="radio", programmeType=kind, playlist=main)
        if programmes:
            station.update(defaultLabel=label, options=programmes)
        result.append(station)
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
    add_station_metadata(programmes, out)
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
