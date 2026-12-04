"""Clip edits (plan -> new version -> undo), brand kit templates, and research parsing."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from clipper import director, edit
from clipper.brand import Brand
from clipper.media import probe
from tests.test_clipper import TRANSCRIPT


def make_project(d: Path):
    from clipper.__main__ import main
    (d / "campaign_sources").mkdir()
    src = d / "campaign_sources" / "v.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", "42", "-c:v", "libx264", "-preset",
                    "ultrafast", "-c:a", "aac", str(src)], check=True)
    (d / "campaigns.json").write_text(json.dumps({"campaigns": [{"id": "c", "min_seconds": 10, "max_seconds": 30}]}))
    tr = d / "t.json"
    tr.write_text(json.dumps(TRANSCRIPT))
    main(["--data", str(d), "make", "--campaign", "c", "--input", str(src), "--transcript", str(tr),
          "--clips", "1", "--director", "off", "--preset", "ultrafast"])
    mpath = next((d / "campaign_clips" / "c").glob("*/clips.json"))
    return src, mpath


class Edits(unittest.TestCase):
    def test_apply_plan_trims_and_places_face_text(self):
        state = {"start": 10.0, "end": 30.0, "hook": "H", "hook_seconds": None, "layout": "fit", "crop_x": 0.5,
                 "cam": None, "captions": True, "caption_position": "default", "template": None,
                 "overlays": [{"text": "OLD", "start": 1, "end": 3, "x": .5, "y": .4}]}
        plan = {"trim": {"start_offset": 2, "end_offset": 50}, "hook": "",
                "add_texts": [{"text": "RED FLAG", "start": 6, "end": 9, "position": "face", "who": "her"}]}
        fake_locate = mock.Mock(return_value=[{"x": 0.3, "y": 0.35}, {"x": 0.32, "y": 0.36}])
        with mock.patch.object(edit, "frames", return_value=[b"a", b"b"]):
            new, notes = edit.apply_plan(state, plan, can_recut=True, lo=0, hi=40, video=Path("x.mp4"), locate=fake_locate)
        self.assertEqual((new["start"], new["end"], new["hook"]), (12.0, 40, ""))
        self.assertIn("as far as", notes[0])
        face = new["overlays"][-1]
        self.assertEqual((face["start"], face["end"], face["x"], face["x2"]), (4.0, 7.0, 0.3, 0.32))
        self.assertEqual(fake_locate.call_args[0][1], "her")

    def test_no_footage_means_overlays_only(self):
        state = {"start": 0, "end": 20, "hook": "H", "layout": "fit", "captions": True, "overlays": [], "template": None}
        new, notes = edit.apply_plan(state, {"hook": "NEW", "add_texts": [{"text": "WAIT", "start": 1, "end": 2, "position": "top"}]},
                                     can_recut=False, lo=0, hi=20)
        self.assertEqual(new["hook"], "H")
        self.assertTrue(any("footage is gone" in n for n in notes))
        self.assertEqual(new["overlays"][0]["y"], 0.12)

    def test_edit_renders_new_version_and_undo(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            src, mpath = make_project(d)
            clip = json.loads(mpath.read_text())["clips"][0]
            self.assertTrue(clip["words"] and clip["src"]["path"].endswith("v.mp4"))
            plan = {"summary": "shorter, new title, text", "trim": {"start_offset": 1, "end_offset": -1}, "hook": "NEW TITLE",
                    "add_texts": [{"text": "LOOK", "start": 1, "end": 3, "position": "middle", "color": "yellow"}]}
            out = edit.run_edit(d, "c", mpath.parent.name, clip["id"], plan=plan, log=lambda *_: None)
            self.assertTrue(out["file"].endswith(".v2.mp4"))
            self.assertAlmostEqual(probe(mpath.parent / out["file"])["duration"], clip["duration"] - 2, delta=0.2)
            self.assertEqual(out["hook"], "NEW TITLE")
            # footage gone -> overlay-only edit on top of the first render
            src.rename(src.with_name("gone.mp4"))
            out = edit.run_edit(d, "c", mpath.parent.name, clip["id"], plan={"add_texts": [{"text": "TWO", "start": 0, "end": 1}],
                                                                             "hook": "IGNORED"}, log=lambda *_: None)
            self.assertTrue(out["file"].endswith(".v3.mp4"))
            self.assertEqual(out["hook"], "NEW TITLE")
            self.assertEqual(len(out["edit_state"]["overlays"]), 2)
            back = edit.undo(mpath, clip["id"])
            self.assertTrue(back["file"].endswith(".v2.mp4"))
            back = edit.undo(mpath, clip["id"])
            self.assertEqual(back["file"], clip["file"])
            with self.assertRaises(ValueError):
                edit.undo(mpath, clip["id"])


class BrandKit(unittest.TestCase):
    PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
           b"\x00\x00\x00\rIDATx\x9cc\xf8\xcf\xc0\xf0\x1f\x00\x05\x00\x01\xff\xa5\xf6E@\x00\x00\x00\x00IEND\xaeB`\x82")

    def test_assets_templates_and_resolve(self):
        with tempfile.TemporaryDirectory() as td:
            b = Brand(Path(td))
            with self.assertRaises(ValueError):
                b.add_asset(b"GIF89a....", "x.gif")
            a = b.add_asset(self.PNG, "logo.png")
            t = b.save_template({"name": "Colamdo", "watermark": {"type": "image", "asset_id": a["id"], "position": "top-right",
                                                                   "size_pct": 99, "opacity": 0.5},
                                 "end_text": {"enabled": True, "text": "Follow @colamdoclips"}, "highlight": "cyan"})
            self.assertEqual(t["watermark"]["size_pct"], 40)  # clamped
            self.assertEqual(b.load()["default"], t["id"])     # first template becomes the default
            r = b.resolve(None)
            self.assertTrue(r["watermark"]["image"].is_file())
            self.assertIsNone(b.resolve("none"))
            with self.assertRaisesRegex(ValueError, "Used by template"):
                b.delete_asset(a["id"])
            with self.assertRaises(ValueError):
                b.save_template({"name": "x", "watermark": {"type": "text", "text": ""}})


class Research(unittest.TestCase):
    def test_research_parses_and_counts_searches(self):
        reply = {"content": [{"type": "server_tool_use", "name": "web_search"}, {"type": "web_search_tool_result"},
                             {"type": "text", "text": 'Here: {"name": "Pop the Balloon", "creator": "showhost (YouTube)", "content_type": "dating", "language": "en", "niche": "Dating",'
                              ' "summary": "s", "guidance": "g", "keywords": ["Pop", "red flag"], "names": ["Host", "BM"],'
                              ' "hashtags": ["poptheballoon", "#dating", "two words"], "cautions": ""}'}],
                 "stop_reason": "end_turn"}
        with mock.patch.object(director, "provider", return_value=("anthropic", "claude-haiku-5-5")), \
             mock.patch.object(director, "_post", return_value=reply) as post, \
             mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": "k"}):
            out = director.research({"name": "Pop the Balloon"}, [{"title": "Ep 90"}], "", ["dating", "other"])
        body = post.call_args[0][2]
        self.assertEqual(body["tools"][0]["type"], "web_search_20250305")
        self.assertEqual((out["content_type"], out["niche"], out["searches"]), ("dating", "dating", 1))
        self.assertEqual(out["keywords"], ["pop", "red flag"])
        self.assertEqual(out["names"], "Host, BM")
        self.assertEqual(out["hashtags"], ["#poptheballoon", "#dating"])
        self.assertEqual((out["name"], out["creator"]), ("Pop the Balloon", "@showhost"))


class LiveDuplicates(unittest.TestCase):
    def test_same_stream_twice_is_refused(self):
        from clipper.live import LiveManager
        with tempfile.TemporaryDirectory() as td:
            lm = LiveManager(Path(td), lambda spec: "job", lambda jid: "done")
            with mock.patch("clipper.live.LiveWatch.start"):
                lm.start({"campaign": "c", "url": "https://www.twitch.tv/popout/KaiCenat/player?parent=x"})
                with self.assertRaisesRegex(ValueError, "Already watching"):
                    lm.start({"campaign": "c", "url": "https://www.twitch.tv/kaicenat"})
                lm.start({"campaign": "c", "url": "https://www.twitch.tv/other"})
            self.assertEqual(len(lm._load()), 2)


if __name__ == "__main__":
    unittest.main()


class LiveCheck(unittest.TestCase):
    def test_check_reports_picture_and_sound(self):
        from clipper.live import LiveWatch
        with tempfile.TemporaryDirectory() as td:
            w = LiveWatch(Path(td), {"id": "w1", "campaign": "c", "url": "https://www.twitch.tv/x"}, lambda s: "j", lambda j: "done")
            w.seg_dir.mkdir(parents=True, exist_ok=True)
            with self.assertRaisesRegex(ValueError, "Nothing recorded"):
                w.check()
            seg = w.seg_dir / "20261119T045707Z.ts"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30", "-f", "lavfi",
                            "-i", "sine=frequency=440", "-t", "15", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                            "-f", "mpegts", str(seg)], check=True)
            r = w.check()
            self.assertEqual((r["width"], r["height"], r["fps"], r["has_audio"], r["audio_ok"], r["frame"]), (640, 360, 30, True, True, True))
            self.assertTrue(r["growing"])
            silent = w.seg_dir / "20261119T050707Z.ts"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30", "-f", "lavfi",
                            "-i", "anullsrc=r=48000:cl=stereo", "-t", "15", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                            "-f", "mpegts", str(silent)], check=True)
            self.assertFalse(w.check()["audio_ok"])


class LiveUpdate(unittest.TestCase):
    def test_clip_settings_apply_in_place_and_link_restarts(self):
        from clipper.live import LiveManager
        with tempfile.TemporaryDirectory() as td:
            lm = LiveManager(Path(td), lambda spec: "job", lambda jid: "done")
            with mock.patch("clipper.live.LiveWatch.start"), mock.patch("clipper.live.LiveWatch.stop"):
                w = lm.start({"campaign": "c", "url": "https://www.twitch.tv/kaicenat", "name": "Kai"})
                wid = w["id"]
                watch = lm.watches[wid]
                out = lm.update(wid, {"layout": "split", "cam": " 0, 0.4,0.2,0.2", "clips_per_window": "8", "campaign": "kai"})
                self.assertIs(lm.watches[wid], watch)                 # same recorder, not restarted
                self.assertEqual((watch.cfg["layout"], watch.cfg["cam"], watch.cfg["clips_per_window"], watch.cfg["campaign"]),
                                 ("split", "0,0.4,0.2,0.2", 8, "kai"))
                self.assertEqual(lm._load()[0]["clips_per_window"], 8)
                with self.assertRaisesRegex(ValueError, "face cam"):
                    lm.update(wid, {"cam": ""})
                with self.assertRaisesRegex(ValueError, "1-20"):
                    lm.update(wid, {"clips_per_window": "50"})
                lm.update(wid, {"url": "https://www.twitch.tv/popout/xqc/player"})
                self.assertIsNot(lm.watches[wid], watch)              # new link -> recorder restarted
                self.assertEqual(lm.watches[wid].cfg["url"], "https://www.twitch.tv/xqc")
                self.assertEqual(lm.watches[wid].cfg["layout"], "split")
