import subprocess
import unittest
from unittest.mock import Mock, patch

import run_remoting as app


class WatchTest(unittest.TestCase):
    def simulate(self, response, end, failure=None):
        clock = [0]
        adapter = Mock()
        adapter.poll.return_value = None
        bridge = Mock()
        bridge.poll.side_effect = lambda: None if clock[0] < end else 1
        starts = []

        def launch():
            starts.append(clock[0])
            if failure and len(starts) <= failure:
                raise subprocess.CalledProcessError(1, ["route"])
            return adapter

        with patch.object(app.time, "monotonic", lambda: clock[0]), patch.object(
            app.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
        ), patch.object(app, "http_code", lambda *_: response(clock[0])), patch.object(app, "status") as status:
            self.assertEqual(app.supervise(bridge, launch), 1)
            self.assertFalse(bridge.terminate.called)
            self.assertEqual(adapter.terminate.call_count, max(0, len(starts) - (failure or 0)))
            return starts, [c.args[0].split(":")[0] for c in status.call_args_list]

    def test_listener_alone_never_counts(self):
        starts, states = self.simulate(lambda t: 401, 90)
        self.assertEqual(starts, [0, 80])
        self.assertNotIn("Ready", states)

    def test_routes_recover_with_bounded_backoff(self):
        starts, states = self.simulate(lambda t: 204, 230, 6)
        self.assertEqual(starts, [0, 5, 15, 35, 75, 135, 195])
        self.assertEqual(states[-1], "Ready")

    def test_transient_failure_recovers_without_restarting(self):
        starts, states = self.simulate(lambda t: 503 if 9 < t < 38 else 204, 90)
        self.assertEqual(starts, [0])
        self.assertEqual(states, ["Connecting", "Ready", "Degraded", "Ready"])

    def test_stalled_adapter_is_replaced(self):
        starts, states = self.simulate(lambda t: 0 if 9 < t < 85 else 204, 120)
        self.assertEqual(len(starts), 2)
        self.assertEqual(states[-1], "Ready")


if __name__ == "__main__":
    unittest.main()
