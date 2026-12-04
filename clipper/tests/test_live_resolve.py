"""Live recorder: when YouTube offers no recordable format, try other player apps and no cookies."""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from clipper import live

NO_FORMAT = "ERROR: [youtube] Dxi1CRQMQZo: Requested format is not available. Use --list-formats"


def fake_run(works):
    calls = []

    def run(cmd, **kw):
        if cmd[:2] == ["yt-dlp", "--version"]:
            return subprocess.CompletedProcess(cmd, 0, "2026.11.23\n", "")
        xargs = cmd[cmd.index("--extractor-args") + 1] if "--extractor-args" in cmd else ""
        assert xargs.endswith("player_js_variant=tv"), xargs  # always the tv player script (yt-dlp#18123)
        client = next((a.split("=", 1)[1] for a in xargs.split(":", 1)[-1].split(";") if a.startswith("player_client=")), "")
        way = ("--cookies" in cmd, client)
        calls.append(way)
        if works(way):
            return subprocess.CompletedProcess(cmd, 0, "https://manifest.googlevideo.com/live.m3u8\n", "")
        return subprocess.CompletedProcess(cmd, 1, "", NO_FORMAT)
    return run, calls


class Resolve(unittest.TestCase):
    def watcher(self, cookies=True):
        d = Path(tempfile.mkdtemp())
        if cookies:
            (d / "youtube_cookies.txt").write_text("# Netscape HTTP Cookie File\n")
        w = live.LiveWatch(d, {"id": "w1", "url": "https://www.youtube.com/@alofokeradioshow/live"},
                         submit=lambda job: "j", job_status=lambda j: "done")
        w.log = lambda msg: None
        return w

    def test_falls_back_to_other_players_and_remembers(self):
        w = self.watcher()
        run, calls = fake_run(lambda way: way == (False, ""))
        with mock.patch.object(live.shutil, "which", return_value="/usr/bin/x"), mock.patch.object(live.subprocess, "run", run):
            opts, src = w.resolve()
            self.assertTrue(src.endswith(".m3u8"))
            self.assertEqual(calls, [(True, ""), (True, "web_safari"), (True, "tv,mweb"), (False, "")])
            calls.clear()
            w.resolve()
            self.assertEqual(calls, [(False, "")], "the way that worked goes first next time")

    def test_without_cookies_never_sends_them(self):
        w = self.watcher(cookies=False)
        run, calls = fake_run(lambda way: False)
        with mock.patch.object(live.shutil, "which", return_value="/usr/bin/x"), mock.patch.object(live.subprocess, "run", run):
            with self.assertRaises(LookupError) as e:
                w.resolve()
        self.assertTrue(all(not c for c, _ in calls))
        self.assertIn("no recordable format", str(e.exception))
        self.assertNotIn("fresh cookies", str(e.exception))

    def test_not_live_stops_at_first_try(self):
        w = self.watcher()
        def run(cmd, **kw):
            run.n += 1
            return subprocess.CompletedProcess(cmd, 1, "", "ERROR: [youtube] x: This live event will begin in 3 hours.")
        run.n = 0
        with mock.patch.object(live.shutil, "which", return_value="/usr/bin/x"), mock.patch.object(live.subprocess, "run", run):
            with self.assertRaises(LookupError):
                w.resolve()
        self.assertEqual(run.n, 1)


if __name__ == "__main__":
    unittest.main()
