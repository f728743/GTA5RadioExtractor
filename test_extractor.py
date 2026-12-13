import json
import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from audio import build, plan_paths
from awc import joaat, read_bank
from radio import describe, playlist, role_for
from rel import link_sounds, parse_rel, read_sounds, text_table
from storage import capture, identity, inside, load, save, sha


def rel(kind, items):
    data = bytearray(4)
    index = bytearray()
    for key, item in items:
        index.extend(struct.pack("<III", key, len(data), len(item)))
        data.extend(item)
    return (
        struct.pack("<II", kind, len(data)) + data + struct.pack("<III", 4, 0, len(items)) + index
    )


class Formats(unittest.TestCase):
    def test_hash_and_marker_rate(self):
        self.assertEqual(joaat("TRACKID"), 0xA6D93246)
        record = {
            "channels": [[1, 96000, 32000, 4]],
            "markers": [
                [1, 0, "trackid", 7],
                [1, 32000, "dj", "intro_start"],
                [1, 48000, "dj", "intro_end"],
                [1, 64000, "trackid", 7],
                [2, 64000, "trackid", 7],
            ],
        }
        track = describe(
            record, {"titles": {"7": {"title": "fallback"}}}, {str(joaat("7s")): "Game"}
        )
        self.assertEqual(track["intro"], [1, 1.5])
        self.assertEqual(track["title"], "Game")
        self.assertEqual([c["start"] for c in track["chapters"]], [0, 2])

    def test_game_to_bank(self):
        station = bytearray(60)
        station[0] = 25
        station[18:23] = b"RADIO"
        struct.pack_into("<II", station, 52, 1, 100)
        group = bytearray(80)
        group[0] = 26
        group[8] = 2
        struct.pack_into("<III", group, 68, 1, 0, 200)
        stations, lists = parse_rel(rel(151, [(1, station), (100, group)]))
        self.assertEqual(stations[1]["lists"], [100])
        meta = {"lists": lists, "streams": {}, "waves": {}}
        stream = struct.pack("<BIIIBI", 8, 0xAAAAAA01, 0, 1000, 1, 300)
        wave = struct.pack("<BIIIB", 12, 0xAAAAAAAA, joaat("radio/song"), 0x20000005, 0)
        read_sounds(rel(54, [(200, stream), (300, wave)]), meta["streams"], meta["waves"])
        link_sounds(
            meta,
            [
                {
                    "bank": "radio.rpf/song.awc",
                    "channels": [[5, 48000, 48000, 4]],
                    "archive": "a",
                    "offset": 512,
                    "subsong": 1,
                }
            ],
        )
        self.assertEqual(meta["sound_links"], {200: "a/200/1"})

    def test_gxt(self):
        data = struct.pack("<4sIII4sI", b"2TXG", 1, 12, 24, b"2TXG", 28) + b"abc\0"
        self.assertEqual(text_table(data), {"12": "abc"})

    def test_truncation(self):
        with self.assertRaises(ValueError):
            read_bank(b"ADAT" + struct.pack("<HHII", 1, 0xFF04, 3, 60), 0)

    def test_shared_bank_and_safe_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            file = root / "source"
            file.write_bytes(b"prefixADAT")
            records = [{"offset": 6, "size": 4} for _ in range(2)]
            capture(file, records, root)
            self.assertEqual(len(list((root / "banks").iterdir())), 1)
            bank = root / "banks" / (records[0]["sha256"] + ".awc")
            self.assertEqual(sha(bank), records[1]["sha256"])
            with self.assertRaises(ValueError):
                inside(root, "../outside")

    def test_programme_targets(self):
        p = playlist({"music": ["a"], "ident": ["b"]}, {}, True)
        self.assertEqual(p["rules"]["sequential"], ["music"])
        for row in p["rules"]["table"].values():
            self.assertTrue(all(t["to"] in p["pools"] for t in row))

    def test_music_advert_block_uses_distinct_available_spots(self):
        for size in (2, 3, 5):
            pools = {"music": ["song"], "advert": list(range(size)), "ident": ["id"]}
            row = playlist(pools, {}, False)["rules"]["table"]["advert"]
            repeat, exit_block = row
            self.assertEqual(repeat["to"], "advert")
            self.assertEqual(exit_block["to"], "ident")
            self.assertEqual(repeat["weights"][0][2], [1] * (min(3, size) - 1) + [0])
            self.assertEqual(exit_block["weights"][0][2], [0] * (min(3, size) - 1) + [1])

    def test_takeover_has_its_own_music_and_station_ids(self):
        from modes import selections
        groups = {
            "dlc_heist3_heist3_radio_music_ord": ("music", ["a"]),
            "dlc_heist3_heist3_radio_idents": ("ident", ["id"]),
            "dlc_heist3_heist3_radio_takeover_musi_ord": ("music", ["b"]),
            "dlc_heist3_heist3_radio_takeover_idents": ("ident", ["uk_id"]),
        }
        ordered, modes = selections("radio_23_dlc_xm19_radio", groups, "music")
        self.assertTrue(ordered)
        self.assertEqual(list(dict(modes).values()), [list(groups)[:2], list(groups)[2:]])

    def test_speech_and_service_lists(self):
        self.assertEqual(role_for("dlc_security_music_motomami_general", None), "dj_banter")
        self.assertEqual(role_for("radio_news_01", {"category": 3}), "news")
        self.assertIsNone(role_for("tuner_ap_silence_music", {"category": 2}))
        p = playlist({"talk": ["a"], "advert": ["b"]}, {}, True, primary="talk")
        self.assertEqual(p["rules"]["fallback"], "talk")
        self.assertEqual(p["rules"]["sequential"], ["talk"])
        self.assertEqual(p["rules"]["table"]["first"], [{"to": "talk", "weights": [1]}])


class BuildCache(unittest.TestCase):
    def test_partial_manifest_and_legacy_receipt_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source = root / "bank"
            source.write_bytes(b"AWC1AWC2AWC3")
            base, out = root / "base", root / "out"
            names = ("radio/song", "radio/Song", "radio/age_of_consent")
            records = [
                dict(archive="radio.rpf", bank="radio.awc", offset=offset, size=4,
                     subsong=1, candidates=[name], channels=[[1, 1000, 1000, 4]], encrypted=False)
                for offset, name in zip((0, 4, 8), names)
            ]
            capture(source, records, base)
            save(base / "index.json", {"records": records})
            paths = plan_paths(records)
            self.assertEqual(list(paths.values()), [
                "radio/song__0_1.m4a", "radio/Song__4_1.m4a", "radio/age_of_consent.m4a",
            ])
            first, second, third = (out / paths[identity(record)] for record in records)
            first.parent.mkdir(parents=True)
            first.write_bytes(b"Existing audio")
            second.write_bytes(b"Legacy audio")
            manifest = out / "export_manifest.json"
            save(manifest, {"items": {identity(records[0]): {
                "relative_file": paths[identity(records[0])],
                "bank_sha256": records[0]["sha256"], "sha256": sha(first),
            }}})
            receipt = second.with_suffix(".receipt.json")
            save(receipt, {"bank_sha256": records[1]["sha256"], "sha256": sha(second)})
            args = SimpleNamespace(base=base, output=out, jobs=2, verify=False)

            def encode(record, bank, target, key, executable):
                target.write_bytes(b"New audio")
                return {"encoder": "ffmpeg-aac", "bitrate": 96000}

            encoder = patch("audio.encode", side_effect=encode)
            with patch("audio.decoder"), patch("audio.shutil.which"), encoder as render:
                build(args)
                self.assertEqual([call.args[0] for call in render.call_args_list], [records[2]])
                self.assertEqual(list(load(manifest)["items"]), [identity(r) for r in records])
                self.assertFalse(list(out.rglob("*.receipt.json")))
                self.assertFalse((out / ".export-pending.json").exists())

                render.reset_mock()
                build(args)
                render.assert_not_called()
                second.write_bytes(b"Damaged audio")
                build(args)
                self.assertEqual([call.args[0] for call in render.call_args_list], [records[1]])
                self.assertFalse(list(out.rglob("*.receipt.json")))

                render.reset_mock()
                old_digest = sha(third)
                records[2]["candidates"] = ["radio/restored_name"]
                save(base / "index.json", {"records": records})
                args.verify = True
                with patch("audio.subprocess.run") as decode:
                    build(args)
                    self.assertEqual(decode.call_count, 3)
                    decode.reset_mock()
                    build(args)
                    decode.assert_not_called()
                renamed = third.with_name("restored_name.m4a")
                self.assertFalse(third.exists())
                self.assertEqual(sha(renamed), old_digest)
                render.assert_not_called()

                # The last M4A was published before its journal entry reached the manifest.
                data = load(manifest)
                clip_id = identity(records[2])
                item = data["items"].pop(clip_id)
                save(manifest, data)
                save(out / ".export-pending.json", {"items": {clip_id: item}})
                with patch("audio.subprocess.run") as decode:
                    build(args)
                    decode.assert_not_called()
                render.assert_not_called()
                self.assertEqual(load(manifest)["items"][clip_id], item)
                self.assertFalse((out / ".export-pending.json").exists())


class Library(unittest.TestCase):
    def test_current_export(self):
        folder = Path(__file__).parent / "data/Exports/M4A"
        file = folder / "rpf_radio.json"
        if not file.exists():
            self.skipTest("Run describe to check the full export")
        library = json.loads(file.read_text())
        self.assertEqual(library["version"], 1)
        tracks = library["tracks"]
        self.assertTrue(library["stations"])
        for track in tracks.values():
            self.assertTrue(inside(folder, track["path"]).is_file())
            self.assertGreater(track["duration"], 0)
        for station in library["stations"]:
            for p in [station["playlist"], *station.get("options", {}).values()]:
                primary = p.get("shuffle") or p["rules"]["fallback"]
                self.assertIn(primary, ("music", "talk"))
                self.assertTrue(p["pools"][primary])
                for ids in [*p["pools"].values(), *p.get("voices", {}).values()]:
                    self.assertTrue(set(ids) <= tracks.keys())
