"""Deadline tests with a deterministic monotonic clock and no wall-clock sleeps."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import uuid

if "engine" not in sys.modules:
    os.environ["HDECK_INSTANCE"] = "test-" + uuid.uuid4().hex[:12]
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))
import engine as e
import pilot


class WaitDeadline(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.frames = {"early": (0, "done"), "late": (1.25, "done")}
        live = {k: dict(dead=False, paste=True, activity=0) for k in self.frames}
        for attr, value in (
            ("time", self), ("panes", lambda: live),
            ("load", lambda key: dict(target=key)), ("screen_pair", self.capture),
        ):
            mock = patch.object(e, attr, value)
            mock.start()
            self.addCleanup(mock.stop)

    def time(self):
        return self.now + 100

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.assertGreater(seconds, 0)
        self.now += seconds

    def capture(self, item, **kwargs):
        key = item["target"]
        at, text = self.frames[key]
        frame = text if self.now >= at else "working"
        return frame, frame

    def events(self, *keys, **opts):
        return {r["id"]: r["event"] for r in e.wait(keys, **opts)}

    def test_only_in_time_events_count(self):
        self.assertEqual(self.events("late", "early", until="done", timeout=1),
                         {"early": "match", "late": "timeout"})
        self.assertAlmostEqual(self.now, 1)

    def test_any_returns_the_first_matching_poll_and_keeps_ties(self):
        before={k:e.screen_revision(e.load(k),"working") for k in self.frames}
        self.assertEqual(self.events("early","late",after=before,changed=True,any_one=True,timeout=0),
                         {"early":"changed"})
        self.frames.update(early=(.2, "done"), late=(.55, "done"))
        self.assertEqual(self.events("late", "early", until="done", timeout=2, any_one=True),
                         {"early": "match"})
        self.now = 1
        matches = e.wait(["late", "early"], until="done", timeout=2, any_one=True)
        self.assertEqual([v["id"] for v in matches], ["late", "early"])

    def test_a_switch_during_capture_invalidates_the_match(self):
        original = dict(target="late", conversation="A")
        replacement = dict(target="late", conversation="B")
        with patch.object(e, "load", side_effect=[original, replacement]), \
             patch.object(e, "screen_pair", return_value=("done", "done")):
            event, = e.wait(["late"], until="done", timeout=0)
        self.assertEqual((event["event"],event["cause"]), ("ended","replaced"))
        with patch.object(e,"load",return_value=original), \
             patch.object(pilot,"capture",return_value=dict(_item=replacement)):
            event, = pilot.wait(["late"],timeout=0,stall=0)
        self.assertEqual(event,dict(id="late",event="replaced"))
        with patch.object(e,"load",side_effect=[e.MissingSession("closed"),original]), \
             patch.object(pilot,"capture",return_value=dict(_item=original)), \
             patch.object(pilot,"event",return_value=dict(id="live",event="final")):
            self.assertEqual(pilot.wait(["gone","live"],timeout=0,stall=0),
                             [dict(id="gone",event="removed"),dict(id="live",event="final")])

    def test_detaching_one_window_preserves_the_other_result_in_either_order(self):
        def load(key):
            if key=="early" and self.now>0: raise e.MissingSession(key)
            return dict(target=key)
        with patch.object(e,"load",load), patch.object(e,"locked"):
            self.frames["early"]=(10,"done")
            lost,peer=e.wait(["early","late"],timeout=4,until="done")
            self.assertEqual((lost["cause"],peer["event"]),("removed","match"))
            self.now=0
            self.frames["early"]=(0,"done")
            self.assertEqual(self.events("early","late",timeout=4,until="done"),
                             {"early":"match","late":"match"})

if __name__ == "__main__":
    unittest.main()
