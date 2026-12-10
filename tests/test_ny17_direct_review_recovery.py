import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

from diagnostics.issue43_ny_runtime import empty_checkpoint, observation
from fx_system.acquisition import direct_h1_review_action, request_plan
from fx_system.ny17_storage.checkpoint import save
from fx_system.ny17_storage.partition_store import PartitionStore
from fx_system.ny_integration import NYIntegration


NOW = 1795795200


def block(*stamps):
    return {"reason": "incoming_h1_rejected_requires_review",
            "required_timestamps": list(stamps)}


def bar(stamp, close=1.1):
    return dict(timestamp=stamp, open=1.0, high=1.2, low=0.9, close=close)


class DirectReviewRecoveryTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory)
        self.ny = NYIntegration(mode="adopt", directory=self.path)
        self.clock = dt.datetime.fromtimestamp(NOW, dt.timezone.utc)
        self.enterContext(patch.dict("os.environ", {"FX_NY17_RESTORE_FAILED": "0"}))

    def seed(self, blocks, existing=None):
        store = PartitionStore(self.path / ".partition-store")
        self.addCleanup(store.db.close)
        with store.publish(None):
            indexes = {}
            for pair in ("EURGBP", "EURAUD", "AUDNZD", "USDJPY"):
                state = empty_checkpoint()
                if existing and pair == "EURGBP":
                    from fx_system.ny17_storage.sidecar import PairCapture

                    capture = PairCapture(self.path, state)
                    capture.update([observation(pair, existing, self.clock)])
                    state = capture.value
                if pair in blocks:
                    state["blocked_pairs"][pair] = blocks[pair]
                indexes[pair] = store.put(save(store, state))
            store.advance(0, store.put({"schema": 2, "pairs": indexes}))

    def direct(self, rows, pair="EURGBP"):
        wrapped = self.ny.wrap_fetch(lambda *_: (rows, "1"), lambda: self.clock)
        wrapped(None, "synthetic", pair, "1h", 240, NOW)

    def synchronize(self):
        self.ny.synchronize({"evaluated_at": NOW, "pairs": {}})
        self.assertIsNone(self.ny.failure)

    def test_normal_pairs_and_existing_request_slots(self):
        self.seed({})
        self.assertEqual(self.ny.incoming_h1_blocks(), {})
        with patch("fx_system.acquisition.h1_recovery_needed", return_value=False):
            self.assertEqual(request_plan({}, {}, NOW), [("m5", "5min", 288), ("h1", "1h", 240)])

    def test_three_restored_blocks_do_not_include_regular_pair(self):
        expected = {p: block() for p in ("EURGBP", "EURAUD", "AUDNZD")}
        self.seed(expected)
        self.assertEqual(self.ny.incoming_h1_blocks(), expected)
        for entry in expected.values():
            self.assertEqual(direct_h1_review_action(entry, NOW, 240), "recover")

    def test_outside_request_window_and_bad_timestamps_defer(self):
        for stamp in (NOW, NOW + 3600, NOW - 240 * 3600, NOW - 1):
            self.assertEqual(direct_h1_review_action(block(stamp), NOW, 240), "defer")
        self.assertEqual(direct_h1_review_action(block(NOW - 239 * 3600), NOW, 240), "recover")

    def test_failed_restore_does_not_offer_review_attempt(self):
        self.seed({"EURGBP": block()})
        with patch.dict("os.environ", {"FX_NY17_RESTORE_FAILED": "1"}):
            self.assertEqual(self.ny.incoming_h1_blocks(), {})

    def test_empty_required_set_needs_nonempty_direct_receipt(self):
        self.seed({"EURGBP": block()})
        self.direct([])
        self.synchronize()
        self.assertIn("EURGBP", self.ny.incoming_h1_blocks())
        self.direct([bar(NOW - 3600)])
        self.synchronize()
        self.assertEqual(self.ny.incoming_h1_blocks(), {})

    def test_aggregate_cannot_clear_and_required_stamp_must_be_received(self):
        stamp = NOW - 7200
        self.seed({"EURGBP": block(stamp)})
        self.ny.queue.append(observation("EURGBP", [bar(stamp)], self.clock,
                                         kind="verified_snapshot_h1_tail"))
        self.synchronize()
        self.direct([bar(NOW - 3600)])
        self.synchronize()
        self.assertEqual(self.ny.incoming_h1_blocks(), {"EURGBP": block(stamp)})
        self.direct([bar(stamp)])
        self.synchronize()
        self.assertEqual(self.ny.incoming_h1_blocks(), {})

    def test_direct_conflicting_overlap_keeps_rejection(self):
        stamp = NOW - 3600
        self.seed({"EURGBP": block()}, existing=[bar(stamp)])
        self.direct([bar(stamp, close=1.15)])
        self.synchronize()
        self.assertEqual(self.ny.incoming_h1_blocks(), {"EURGBP": block(stamp)})
        self.direct([bar(stamp)])
        self.synchronize()
        self.assertEqual(self.ny.incoming_h1_blocks(), {})

    def test_capture_and_transport_errors_preserve_required_stamp(self):
        stamp = NOW - 3600
        self.seed({"EURGBP": block(stamp)})
        for status in (500, 429, None):
            response = requests.Response()
            response.status_code = status
            error = (requests.HTTPError(response=response) if status
                     else requests.Timeout())
            with self.subTest(status=status), patch("requests.Session.get", side_effect=error) as fetch:
                wrapped = self.ny.wrap_fetch(fetch, lambda: self.clock)
                with self.assertRaises(type(error)):
                    wrapped(None, "synthetic", "EURGBP", "1h", 240, NOW)
                self.synchronize()
                self.assertEqual(self.ny.incoming_h1_blocks(), {"EURGBP": block(stamp)})
        self.direct([bar(stamp)])
        self.synchronize()
        self.assertEqual(self.ny.incoming_h1_blocks(), {})

    def test_refresh_reuses_h1_slot_and_respects_budget_and_deadline(self):
        import contextlib
        import io
        import json

        from fx_system import main

        class EndOfAcquisition(Exception):
            pass

        cache = self.path / "cache.json"
        cache.write_text(json.dumps({"_api_budget": {
            "utc_day": dt.datetime.fromtimestamp(NOW, dt.timezone.utc).strftime("%Y-%m-%d"),
            "usage_checked": True, "requests": 0, "credits": 0}}))
        rows = [bar(NOW - 3600)]
        for name, blocked, quota, deadline, expected in (
            ("normal", False, True, 360, ["5min"]),
            ("blocked", True, True, 360, ["5min", "1h"]),
            ("budget", True, False, 360, []),
            ("deadline", True, True, 0, []),
        ):
            with self.subTest(case=name), contextlib.ExitStack() as stack:
                stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                stack.enter_context(patch.dict("os.environ", {
                    "TWELVE_DATA_API_KEY": "synthetic", "FX_PAIR": "EURGBP",
                    "FX_CREDIT_RESERVATION": "null"}))
                stack.enter_context(patch.object(main, "CACHE", cache))
                stack.enter_context(patch.object(main.time, "time", return_value=NOW))
                stack.enter_context(patch.object(main, "REFRESH_DEADLINE_SECONDS", deadline))
                stack.enter_context(patch.object(main.requests, "Session")).return_value.get.side_effect = requests.Timeout()
                stack.enter_context(patch.object(main, "can_request", return_value=quota))
                stack.enter_context(patch.object(main, "h1_recovery_needed", return_value=False))
                stack.enter_context(patch("fx_system.acquisition.h1_recovery_needed", return_value=False))
                stack.enter_context(patch.object(main, "rebuild_verified_h1", return_value=(rows, {})))
                stack.enter_context(patch.object(main, "fetch_yahoo", return_value=[]))
                stack.enter_context(patch.object(main, "needs_m5_catchup", return_value=False))
                stack.enter_context(patch.object(main, "finalize_pairs", side_effect=EndOfAcquisition))
                stack.enter_context(patch.object(self.ny, "incoming_h1_blocks",
                                                return_value={"EURGBP": block()} if blocked else {}))
                fetch = stack.enter_context(patch.object(main, "fetch", return_value=([], "1")))
                with self.assertRaises(EndOfAcquisition):
                    main._refresh(self.ny)
                self.assertEqual([call.args[3] for call in fetch.call_args_list], expected)
