"""The switch-vs-retry rule for desktop failures.

A transport fault is retried on the same route because switching candidates
cannot fix a dead connection.  Every other desktop failure is switched, so a
quota, an upstream model error or an unrecognised code still moves on.
"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import run_dsh_desktop as desktop


class FailureClassTests(unittest.TestCase):
    def test_quota_switches(self):
        self.assertEqual(desktop.failure_class('QUOTA', ''), 'switch')

    def test_unknown_code_switches(self):
        # An unrecognised code keeps the old permissive behaviour.
        self.assertEqual(desktop.failure_class('UNKNOWN', ''), 'switch')
        self.assertEqual(desktop.failure_class('', ''), 'switch')
        self.assertEqual(desktop.failure_class(None, None), 'switch')

    def test_model_error_switches(self):
        self.assertEqual(desktop.failure_class('MODEL_ERROR', 'upstream 500'), 'switch')

    def test_the_reported_502_is_a_transport_fault(self):
        # The exact shape from the desktop log: an HTTP 502 wrapping a failed
        # fetch.  Switching here would burn every candidate on one outage.
        message = 'workbuddy upstream server (http 0): transport error: TypeError: fetch failed'
        self.assertEqual(desktop.failure_class('UNKNOWN', message), 'transport')
        self.assertEqual(desktop.failure_class('UNKNOWN', '502: ' + message), 'transport')

    def test_transport_codes_are_recognised(self):
        for code in ('NETWORK', 'TIMEOUT', 'ECONNRESET', 'ECONNREFUSED',
                     'ENOTFOUND', 'EAI_AGAIN', 'EPIPE', 'ETIMEDOUT',
                     'FETCH_FAILED', 'TRANSPORT_ERROR'):
            self.assertEqual(desktop.failure_class(code, ''), 'transport', code)

    def test_transport_codes_are_case_insensitive(self):
        self.assertEqual(desktop.failure_class('network', ''), 'transport')
        self.assertEqual(desktop.failure_class('econnreset', ''), 'transport')

    def test_transport_text_is_detected_without_a_code(self):
        for message in ('socket hang up', 'ECONNRESET while reading',
                        'TypeError: fetch failed', 'Transport Error'):
            self.assertEqual(desktop.failure_class('UNKNOWN', message), 'transport', message)

    def test_unrelated_text_stays_switchable(self):
        self.assertEqual(desktop.failure_class('UNKNOWN', '模型返回了空结果'), 'switch')


class SameSessionLauncherTests(unittest.TestCase):
    def test_old_bridge_is_refused_before_any_submit(self):
        client = Mock()
        client.check.side_effect = ValueError('bridge lacks same-session support')
        with tempfile.TemporaryDirectory() as folder:
            job = {'taskId': 'task-quota-1', 'resumeFromTaskId': 'task',
                   'sessionId': 'original-session', 'cancelFile': str(Path(folder) / 'cancel'),
                   'execution': {'nativeModel': {'provider': 'workbuddy5'}}}
            with self.assertRaisesRegex(ValueError, 'same-session'):
                desktop.run(job, client)
        client.check.assert_called_once_with(require_resume=True)
        client.submit.assert_not_called()


if __name__ == '__main__':
    unittest.main()
