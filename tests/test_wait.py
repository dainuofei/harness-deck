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


class WaitDeadline(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.frames = {"early": (0, "done"), "late": (1.25, "done")}
        self.read_cost = 0
        self.polls = []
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
        self.assertLess(len(self.polls), 100)
        key = item["target"]
        self.polls.append((key, self.now))
        self.now += self.read_cost
        at, text = self.frames[key]
        frame = text if self.now >= at else "working"
        return frame, frame

    def events(self, *keys, **opts):
        return {r["id"]: r["event"] for r in e.wait(keys, **opts)}

    def test_quiet_cannot_mature_after_timeout(self):
        self.assertEqual(self.events("early", idle=1.2, timeout=1), {"early": "timeout"})
        self.assertAlmostEqual(self.now, 1)

    def test_only_in_time_events_count(self):
        self.assertEqual(self.events("late", "early", until="done", timeout=1),
                         {"early": "match", "late": "timeout"})
        self.assertAlmostEqual(self.now, 1)

    def test_capture_crossing_deadline_cannot_win_any(self):
        self.read_cost = .65
        self.assertEqual(self.events("late", "early", until="done", timeout=1, any_one=True),
                         {"late": "timeout", "early": "timeout"})

    def test_any_returns_the_first_matching_poll_and_keeps_ties(self):
        self.frames.update(early=(.2, "done"), late=(.55, "done"))
        self.assertEqual(self.events("late", "early", until="done", timeout=2, any_one=True),
                         {"early": "match"})
        self.now = 1
        matches = e.wait(["late", "early"], until="done", timeout=2, any_one=True)
        self.assertEqual([v["id"] for v in matches], ["late", "early"])

    def test_wait_never_matches_the_replacement_pane_or_conversation(self):
        for change in (dict(target="early"),dict(target="late",conversation="new")):
            self.now=0
            with patch.object(e,"load",side_effect=[dict(target="late"),change]):
                event,=e.wait(["late"],until="done",timeout=4)
            self.assertEqual((event["event"],event["cause"]),("ended","replaced"))
            self.assertEqual(event["rev"],e.screen_revision(dict(target="late"),"working"))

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

    def test_short_positive_timeout_includes_another_sample(self):
        self.frames["late"] = (.1, "done")
        self.assertEqual(self.events("late", until="done", timeout=.4), {"late": "match"})
        self.assertLessEqual(self.now, .4)

    def test_zero_timeout_still_checks_each_target_once(self):
        self.read_cost = .01
        self.assertEqual(self.events("late", "early", until="done", timeout=0),
                         {"early": "match", "late": "timeout"})
        self.assertEqual(self.polls, [("late", 0), ("early", .01)])


if __name__ == "__main__":
    unittest.main()
