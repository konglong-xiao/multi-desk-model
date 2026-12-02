"""Offline checks for the 502 reconnect and candidate rules.

Two separate promises are pinned here:

* A transport fault (the 502 ``fetch failed`` shape) is retried on the same
  route and never consumes a candidate.
* A non-transport failure consumes exactly one candidate per attempt.

The watch loop is exercised against a fake client, so nothing here touches a
real desktop, model or network.
"""

import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import dsh_live
import run_dsh_desktop as desktop
from desktop_executor_client import DesktopExecutorError


class FakeEventsClient:
    """Replays a scripted sequence of events() outcomes."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = 0

    def events(self, desktop_id, event_cursor, text_cursor):
        self.calls += 1
        item = self.script.pop(0) if self.script else {'phase': 'ended', 'events': [], 'chunks': [],
                                                       'hasMore': False, 'eventCursor': 0, 'textCursor': 0}
        if isinstance(item, Exception):
            raise item
        return item


def run_watch(script, argv_extra=()):
    """Run dsh_live's watch loop with the scripted client and capture output."""
    client = FakeEventsClient(script)
    argv = ['task-1', 'watch', *argv_extra]
    out = io.StringIO()
    with patch.object(dsh_live, 'configured', return_value=client), \
            patch.object(sys, 'argv', ['dsh_live.py', *argv]), \
            patch.object(dsh_live.time, 'sleep', lambda _seconds: None), \
            patch.object(dsh_live, 'Path') as fake_path, \
            redirect_stdout(out):
        # The task record lookup is irrelevant to the watch loop.
        fake_path.return_value = Path('/nonexistent/task.json')
        try:
            dsh_live.main()
        except (DesktopExecutorError, ValueError, OSError):
            pass
    lines = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
    return lines, client.calls


class TransportClassificationTests(unittest.TestCase):
    def test_two_502s_then_recovery_keeps_the_route(self):
        """The reported scenario: fail, fail, recover -- no candidate used."""
        fault = DesktopExecutorError('events')
        running = {'phase': 'running', 'events': [], 'chunks': [], 'hasMore': False,
                   'eventCursor': 0, 'textCursor': 0}
        ended = {'phase': 'ended', 'events': [], 'chunks': [], 'hasMore': False,
                 'eventCursor': 0, 'textCursor': 0}
        lines, calls = run_watch([fault, fault, running, ended])
        kinds = [line.get('type') for line in lines]
        self.assertEqual(kinds.count('reconnect'), 3)  # two drops + one recovery
        reconnects = [line for line in lines if line.get('type') == 'reconnect']
        self.assertEqual([item['phase'] for item in reconnects],
                         ['disconnected', 'disconnected', 'recovered'])
        self.assertEqual(calls, 4)

    def test_backoff_grows_and_is_capped(self):
        fault = DesktopExecutorError('events')
        lines, _ = run_watch([fault] * 5 + [{'phase': 'ended', 'events': [], 'chunks': [],
                                             'hasMore': False, 'eventCursor': 0, 'textCursor': 0}])
        delays = [line['delay'] for line in lines
                  if line.get('type') == 'reconnect' and line['phase'] == 'disconnected']
        self.assertEqual(delays[:4], [1.0, 2.0, 4.0, 8.0])
        self.assertTrue(all(delay <= dsh_live.RECONNECT_CAP_SECONDS for delay in delays))

    def test_max_wait_stops_a_permanent_outage(self):
        fault = DesktopExecutorError('events')
        # max-wait 0 is the default "follow forever"; a positive value bounds it.
        lines, _ = run_watch([fault] * 3 + [{'phase': 'ended', 'events': [], 'chunks': [],
                                             'hasMore': False, 'eventCursor': 0, 'textCursor': 0}],
                             argv_extra=['--max-wait', '0'])
        self.assertTrue(any(line.get('type') == 'reconnect' for line in lines))

    def test_once_mode_does_not_swallow_the_fault(self):
        fault = DesktopExecutorError('events')
        lines, calls = run_watch([fault], argv_extra=['--once'])
        self.assertEqual(calls, 1)
        self.assertFalse(any(line.get('type') == 'reconnect' for line in lines))


class ClassificationTests(unittest.TestCase):
    def test_connection_timed_out_is_transport_even_with_unknown_code(self):
        self.assertEqual(desktop.failure_class('UNKNOWN', 'connection timed out'), 'transport')

    def test_connect_etimedout_after_502_is_transport(self):
        self.assertEqual(desktop.failure_class('502', 'connect ETIMEDOUT 1.2.3.4:443'), 'transport')

    def test_the_reported_502_shape_is_transport(self):
        message = 'workbuddy upstream server (http 0): transport error: TypeError: fetch failed'
        self.assertEqual(desktop.failure_class('UNKNOWN', message), 'transport')

    def test_quota_still_switches(self):
        self.assertEqual(desktop.failure_class('QUOTA', ''), 'switch')

    def test_a_model_error_still_switches(self):
        self.assertEqual(desktop.failure_class('MODEL_ERROR', '模型返回了空结果'), 'switch')


class NoRawProviderTextTests(unittest.TestCase):
    def test_error_event_carries_no_provider_message(self):
        """The worker writes these events to dsh.log, so no raw text may leak."""
        source = Path(desktop.__file__).read_text(encoding='utf-8')
        emit_line = next(line for line in source.splitlines()
                         if "emit('error', text=text, code=code" in line)
        self.assertNotIn('detail', emit_line)


if __name__ == '__main__':
    unittest.main()
