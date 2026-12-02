"""Offline checks for the unified proactive monitor.

Everything is mocked: no panel, no desktop bridge, no DSH home, no model.  The
fixtures reproduce the failure modes the monitor exists for -- a broken bridge,
a broken panel, a resumed cursor, and a controller that settles late.
"""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import watch_tasks
from desktop_executor_client import DesktopExecutorError

PROJECT = str(Path(tempfile.gettempdir()))


def task(task_id="t1", **overrides):
    base = {
        "id": task_id, "project": PROJECT, "status": "running",
        "phase": "执行中", "engine": "dsh", "desktop_attempt_id": task_id,
        "controller_finalization": {"schema": 1, "state": "pending"},
        "tool_calls": [], "desktop_live": {},
    }
    base.update(overrides)
    return base


def settled(task_id="t1", **overrides):
    row = task(task_id, status="completed", **overrides)
    row["controller_finalization"] = {"schema": 1, "state": "settled"}
    return row


def batch(phase="running", events=None, event_cursor=0, text_cursor=0, has_more=False):
    return {"phase": phase, "events": events or [], "hasMore": has_more,
            "eventCursor": event_cursor, "textCursor": text_cursor}


class FakeBridge:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def events(self, attempt, event_cursor, text_cursor):
        self.calls.append((attempt, event_cursor, text_cursor))
        item = self.script.pop(0) if self.script else batch(phase="ended")
        if isinstance(item, Exception):
            raise item
        return item


class FakePanel:
    """Serves a scripted sequence per task id; the last row repeats."""

    def __init__(self, sequences):
        self.sequences = {key: list(value) for key, value in sequences.items()}
        self.calls = []

    def __call__(self, path):
        task_id = path.rsplit("/", 1)[-1]
        self.calls.append(task_id)
        rows = self.sequences.get(task_id) or []
        if not rows:
            return {"task": None}
        return {"task": rows.pop(0) if len(rows) > 1 else rows[0]}


def run(sequences, bridge_script=(), task_ids=None, once=False, max_sleeps=40, detail=False):
    panel = FakePanel(sequences)
    bridge = FakeBridge(bridge_script)
    out = io.StringIO()
    sleeps = []

    def fake_sleep(_seconds):
        sleeps.append(_seconds)
        if len(sleeps) > max_sleeps:
            raise KeyboardInterrupt

    with redirect_stdout(out), patch.object(watch_tasks.time, "sleep", fake_sleep):
        try:
            code = watch_tasks.watch(panel, Path(PROJECT), task_ids or list(sequences),
                                     once=once, interval=0.01, bridge=bridge, detail=detail)
        except KeyboardInterrupt:
            code = None
    lines = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
    return lines, bridge, panel, code


class FailureDomainTests(unittest.TestCase):
    def test_panel_outage_keeps_the_bridge_reading_the_same_attempt(self):
        """The reported bug: a panel fault must not stop event consumption."""
        script = [batch(events=[{"type": "tool/call", "cursor": 1,
                                 "data": {"callId": "c1", "name": "read"}}], event_cursor=1),
                  batch(events=[{"type": "tool/result", "cursor": 2, "data": {
                      "message": {"toolCallId": "c1", "isError": False,
                                  "meta": {"opsShell": {"exitCode": 0}}}}}], event_cursor=2)]
        panel_calls = {"n": 0}

        def flaky(path):
            panel_calls["n"] += 1
            if panel_calls["n"] == 2:
                raise ValueError("panel down")
            return {"task": task() if panel_calls["n"] < 4 else settled()}

        bridge = FakeBridge(script)
        out = io.StringIO()
        with redirect_stdout(out), patch.object(watch_tasks.time, "sleep", lambda _s: None):
            watch_tasks.watch(flaky, Path(PROJECT), ["t1"], interval=0.01, bridge=bridge, detail=True)
        lines = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        # The bridge was read again during the panel outage, not skipped.
        self.assertGreaterEqual(len(bridge.calls), 2)
        self.assertTrue(any(line.get("anomaly") == "panel_unreachable" for line in lines))
        self.assertTrue(any(line.get("live") == "正在调用工具" for line in lines))

    def test_bridge_outage_keeps_panel_progress_flowing(self):
        lines, bridge, panel, _ = run(
            {"t1": [task(), task(), task(), settled()]},
            bridge_script=[DesktopExecutorError("events")] * 3)
        self.assertTrue(any(line.get("live") == "实时事件读取中断" for line in lines))
        self.assertTrue(any(line.get("status") == "completed" for line in lines))
        self.assertGreaterEqual(len(panel.calls), 4)
        # Recovery is reported exactly once, not per successful poll.
        self.assertEqual(sum(1 for line in lines if line.get("live") == "实时事件已恢复"), 1)
    def test_panel_failure_never_finishes_a_task(self):
        with redirect_stdout(io.StringIO()):
            calls = {"n": 0}

            def always_down(path):
                calls["n"] += 1
                if calls["n"] > 5:
                    raise KeyboardInterrupt
                raise ValueError("panel down")

            try:
                watch_tasks.watch(always_down, Path(PROJECT), ["t1"],
                                  interval=0.01, bridge=None)
            except KeyboardInterrupt:
                pass
        self.assertGreaterEqual(calls["n"], 6)

    def test_once_returns_nonzero_on_a_real_read_failure(self):
        def broken(path):
            raise ValueError("panel down")
        out = io.StringIO()
        with redirect_stdout(out):
            code = watch_tasks.watch(broken, Path(PROJECT), ["t1"], once=True, bridge=None)
        self.assertEqual(code, 1)

    def test_once_returns_zero_for_a_healthy_read(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = watch_tasks.watch(FakePanel({"t1": [task()]}), Path(PROJECT), ["t1"],
                                     once=True, bridge=None)
        self.assertEqual(code, 0)

    def test_cross_project_task_fails_once_and_never_watches(self):
        other = task(project=str(Path(tempfile.gettempdir()).parent))
        out = io.StringIO()
        with redirect_stdout(out):
            code = watch_tasks.watch(FakePanel({"t1": [other]}), Path(PROJECT), ["t1"],
                                     once=True, bridge=None)
        lines = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        self.assertEqual(code, 1)
        self.assertTrue(any("fatal" in line for line in lines))


class CursorTests(unittest.TestCase):
    def test_cursor_never_moves_backwards(self):
        cursor = watch_tasks.BridgeCursor(FakeBridge([]))
        cursor.attempt = "t1"
        cursor.advance(batch(event_cursor=10, text_cursor=4), "t1")
        cursor.advance(batch(event_cursor=3, text_cursor=1), "t1")
        self.assertEqual((cursor.event_cursor, cursor.text_cursor), (10, 4))

    def test_cursor_resumes_from_the_last_position(self):
        cursor = watch_tasks.BridgeCursor(FakeBridge([]))
        cursor.attempt = "t1"
        cursor.advance(batch(event_cursor=7, text_cursor=3), "t1")
        self.assertEqual(cursor.event_cursor, 7)
        self.assertEqual(cursor.text_cursor, 3)

    def test_new_attempt_restarts_the_cursor(self):
        lines, bridge, _, _ = run(
            {"t1": [task(), task(desktop_attempt_id="t1-quota-1"), settled()]},
            bridge_script=[batch(event_cursor=5, text_cursor=2)] * 3)
        self.assertEqual(bridge.calls[0][0], "t1")
        self.assertEqual(bridge.calls[1][0], "t1-quota-1")
        self.assertEqual(bridge.calls[1][1:], (0, 0))

    def test_anomaly_flags_reset_after_an_attempt_switch(self):
        monitor = watch_tasks.TaskMonitor("t1")
        monitor.retarget("t1")
        monitor.note("dsh_stalled", "old attempt")
        monitor.retarget("t1-quota-1")
        self.assertNotIn("dsh_stalled", monitor.reported)


class ToolFailureTests(unittest.TestCase):
    def test_nonzero_ops_shell_exit_is_reported_from_the_real_shape(self):
        self.assertEqual(watch_tasks.tool_exit_code(
            {"meta": {"opsShell": {"exitCode": 2}}}), 2)

    def test_tool_result_with_nonzero_exit_is_a_failure_even_without_is_error(self):
        events = [{"type": "tool/result", "cursor": 9, "data": {"message": {
            "toolCallId": "c", "isError": False,
            "meta": {"opsShell": {"exitCode": 1}}}}}]
        lines, _, _, _ = run({"t1": [task(), settled()]},
                             bridge_script=[batch(events=events, event_cursor=9)])
        failure = next(line for line in lines if line.get("live") == "工具报错")
        self.assertEqual(failure["exit_code"], 1)

    def test_zero_exit_is_not_a_failure(self):
        events = [{"type": "tool/result", "cursor": 9, "data": {"message": {
            "toolCallId": "c", "isError": False,
            "meta": {"opsShell": {"exitCode": 0}}}}}]
        lines, _, _, _ = run({"t1": [task(), settled()]},
                             bridge_script=[batch(events=events, event_cursor=9)])
        self.assertFalse(any(line.get("live") == "工具报错" for line in lines))

    def test_tool_body_is_never_copied_into_the_monitor_output(self):
        events = [{"type": "tool/result", "cursor": 9, "data": {"message": {
            "toolCallId": "c", "isError": True,
            "content": [{"type": "text", "text": "SECRET_TOKEN_VALUE"}]}}}]
        lines, _, _, _ = run({"t1": [task(), settled()]},
                             bridge_script=[batch(events=events, event_cursor=9)])
        self.assertFalse(any("SECRET_TOKEN_VALUE" in json.dumps(line, ensure_ascii=False)
                             for line in lines))
        failure = next(line for line in lines if line.get("live") == "工具报错")
        self.assertEqual(failure["cursor"], 9)


class CompactReportingTests(unittest.TestCase):
    def test_busy_task_stays_compact_and_preserves_checkpoints(self):
        noise = [
            {"type": "tool/call", "cursor": index,
             "data": {"callId": f"r{index}", "name": "read"}}
            for index in range(1, 41)
        ]
        milestones = [
            {"type": "tool/call", "cursor": 41, "data": {"callId": "edit", "name": "edit"}},
            {"type": "tool/result", "cursor": 42,
             "data": {"message": {"toolCallId": "edit", "isError": False}}},
            {"type": "approval/asked", "cursor": 43},
            {"type": "approval/decided", "cursor": 44},
            {"type": "feedback/consumed", "cursor": 45, "requestId": "feedback-1"},
            {"type": "tool/call", "cursor": 46, "data": {"callId": "write", "name": "write"}},
            {"type": "tool/result", "cursor": 47,
             "data": {"message": {"toolCallId": "write", "isError": False}}},
        ]
        states = {"t1": [
            task(phase="工具：搜索", tool_calls=[{"title": "一次搜索"}]),
            task(phase="工具：读取", tool_calls=[{"title": "另一次读取"}]),
            task(phase="运行验收测试", changed_files=["worker.py"]),
            settled(phase="执行完成", changed_files=["worker.py"],
                    test_result={"exit_code": 0, "output": "long test output"}),
        ]}
        pages = [
            batch(events=noise + milestones, event_cursor=47),
            batch(events=milestones, event_cursor=47),
        ]
        compact, bridge, _, _ = run(states, pages)
        detailed, _, _, _ = run(states, pages, detail=True)
        self.assertEqual(bridge.calls[1][1], 47)
        self.assertFalse(any("recent_tools" in row or row.get("live") == "正在调用工具"
                             for row in compact))
        self.assertEqual([row["phase"] for row in compact if "phase" in row],
                         ["执行中", "运行验收测试", "执行完成"])
        self.assertEqual([(row["call_cursor"], row["cursor"]) for row in compact if "checkpoint" in row],
                         [(41, 42)])
        self.assertEqual([row["cursor"] for row in compact if row.get("live") in
                          {"等待审批", "审批已处理", "执行端已消费纠正"}], [43, 44, 45])
        self.assertEqual(compact[-1]["changed_files"], ["worker.py"])
        self.assertEqual(compact[-1]["test_exit_code"], 0)
        self.assertLess(len(json.dumps(compact)), len(json.dumps(detailed)) // 2)

    def test_repeated_errors_and_model_switch_remain_visible(self):
        errors = [
            {"type": "tool/result", "cursor": index, "data": {
                "message": {"isError": True, "meta": {"opsShell": {"exitCode": 1}}}}}
            for index in range(1, 7)
        ]
        switched = task(desktop_attempt_id="t1-quota-1", model_name="Backup",
                        quota_fallback_status="已切换至 Backup",
                        quota_fallback_attempts=[{"model_name": "Primary", "code": "RATE_LIMIT"}])
        lines, _, _, _ = run({"t1": [task(model_name="Primary"), switched, settled()]},
                             [batch(events=errors, event_cursor=6)])
        failures = [row for row in lines if row.get("live") == "工具报错"]
        self.assertEqual([row["occurrences"] for row in failures], [1, 3])
        switch = next(row for row in lines if row.get("fallback"))
        self.assertEqual(switch["previous_failure"]["code"], "RATE_LIMIT")
        self.assertEqual(switch["model"], "Backup")


class AnomalyTests(unittest.TestCase):
    def test_stall_is_reported_once_and_says_evidence_is_missing(self):
        monitor = watch_tasks.TaskMonitor("t1")
        monitor.retarget("t1")
        monitor.trusted = True
        monitor.last_snapshot = {"finalization": "pending"}
        bridge = FakeBridge([batch()] * 3)
        out = io.StringIO()
        with redirect_stdout(out):
            monitor.cursor.last_progress = 0.0
            monitor.observe_bridge("t1", bridge, watch_tasks.STALL_SECONDS + 1)
            monitor.cursor.last_progress = 0.0
            monitor.observe_bridge("t1", bridge, watch_tasks.STALL_SECONDS + 2)
        lines = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        stalls = [line for line in lines if line.get("anomaly") == "dsh_stalled"]
        self.assertEqual(len(stalls), 1)
        self.assertIn("缺少新证据", stalls[0]["detail"])
        self.assertIn("不能据此判断任务失败", stalls[0]["detail"])

    def test_unreachable_needs_repeated_faults_and_reports_once(self):
        monitor = watch_tasks.TaskMonitor("t1")
        monitor.retarget("t1")
        monitor.trusted = True
        monitor.last_snapshot = {"finalization": "pending"}
        bridge = FakeBridge([DesktopExecutorError("events")] * 10)
        out = io.StringIO()
        with redirect_stdout(out):
            for index in range(watch_tasks.UNREACHABLE_FAULTS):
                monitor.observe_bridge("t1", bridge, index)
        lines = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        self.assertEqual(sum(1 for line in lines
                             if line.get("anomaly") == "dsh_unreachable"), 1)

    def test_settlement_pending_is_reported_and_does_not_finish(self):
        monitor = watch_tasks.TaskMonitor("t1")
        monitor.retarget("t1")
        monitor.trusted = True
        monitor.last_snapshot = {"finalization": "pending"}
        out = io.StringIO()
        with redirect_stdout(out):
            monitor.observe_bridge("t1", FakeBridge([batch(phase="ended")]), 1)
        lines = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        self.assertTrue(any(line.get("anomaly") == "settlement_pending" for line in lines))
        self.assertFalse(monitor.done)

    def test_anomaly_carries_task_id_and_attempt(self):
        monitor = watch_tasks.TaskMonitor("t1")
        monitor.retarget("t1-quota-2")
        monitor.trusted = True
        monitor.last_snapshot = {"finalization": "pending"}
        out = io.StringIO()
        with redirect_stdout(out):
            monitor.cursor.last_progress = 0.0
            monitor.observe_bridge("t1", FakeBridge([batch()]),
                                   watch_tasks.STALL_SECONDS + 1)
        line = next(json.loads(row) for row in out.getvalue().splitlines()
                    if "dsh_stalled" in row)
        self.assertEqual(line["task_id"], "t1")
        self.assertEqual(line["attempt"], "t1-quota-2")


class TerminalTests(unittest.TestCase):
    def test_terminal_state_drains_the_remaining_log(self):
        """A fast task's last receipts are consumed before exiting."""
        pages = [batch(events=[{"type": "feedback/consumed", "cursor": index,
                                "requestId": f"r{index}"}], event_cursor=index, has_more=True)
                 for index in range(1, 4)]
        pages.append(batch(phase="ended", event_cursor=4, has_more=False))
        lines, bridge, _, _ = run({"t1": [task(), settled()]}, bridge_script=pages)
        consumed = [line for line in lines if line.get("live") == "执行端已消费纠正"]
        self.assertEqual(len(consumed), 3)
        self.assertEqual(len(bridge.calls), 4)

    def test_drain_is_bounded(self):
        endless = [batch(event_cursor=index, has_more=True) for index in range(1, 50)]
        lines, bridge, _, _ = run({"t1": [task(), settled()]}, bridge_script=endless,
                                  max_sleeps=5)
        self.assertLessEqual(len(bridge.calls), 1 + watch_tasks.TERMINAL_DRAIN_PAGES)

    def test_multiple_tasks_finish_independently(self):
        lines, _, _, _ = run({"t1": [settled("t1")], "t2": [task("t2"), settled("t2")]})
        done = {line.get("task_id") for line in lines if line.get("status") == "completed"}
        self.assertEqual(done, {"t1", "t2"})

    def test_duplicate_progress_lines_are_collapsed(self):
        lines, _, _, _ = run({"t1": [task(), task(), task(), settled()]})
        snapshots = [line for line in lines if "status" in line]
        self.assertEqual(len(snapshots), 2)  # running once, completed once

    def test_non_dsh_task_is_watched_without_a_bridge(self):
        lines, bridge, _, _ = run({"t1": [task(engine="aider"), settled(engine="aider")]})
        self.assertEqual(bridge.calls, [])
        self.assertTrue(any(line.get("status") == "completed" for line in lines))


if __name__ == "__main__":
    unittest.main()
