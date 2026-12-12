import json
import struct
import tempfile
import unittest
from pathlib import Path

from awc import joaat, read_bank
from radio import describe, playlist, role_for
from rel import link_sounds, parse_rel, read_sounds, text_table
from storage import capture, inside, sha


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

    def test_speech_and_service_lists(self):
        self.assertEqual(role_for("dlc_security_music_motomami_general", None), "dj_banter")
        self.assertEqual(role_for("radio_news_01", {"category": 3}), "news")
        self.assertIsNone(role_for("tuner_ap_silence_music", {"category": 2}))
        p = playlist({"talk": ["a"], "advert": ["b"]}, {}, True, primary="talk")
        self.assertEqual(p["rules"]["fallback"], "talk")
        self.assertEqual(p["rules"]["sequential"], ["talk"])
        self.assertEqual(p["rules"]["table"]["first"], [{"to": "talk", "weights": [1]}])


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
            p = station["playlist"]
            primary = p.get("shuffle") or p["rules"]["fallback"]
            self.assertIn(primary, ("music", "talk"))
            self.assertTrue(p["pools"][primary])
            for ids in [*p["pools"].values(), *p.get("voices", {}).values()]:
                self.assertTrue(set(ids) <= tracks.keys())
