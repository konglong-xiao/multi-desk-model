"""One proactive monitor for Model Desk tasks.

This is the installed workbench's single monitoring entry point. It reads task
state and settlement from the panel, and (for DSH tasks) pulls live state and
events from the desktop bridge. It never changes a task, never re-dispatches and
never calls a model: when an outcome is unknown it re-reads the *same* task.

Two independent failure domains, each with its own state and backoff:

* the **panel** read (task record + controller settlement),
* the **bridge** read (phase, events, approval and guard evidence).

A panel outage does not stop the bridge: once a monitor has a trusted snapshot
of *this* project's task, it keeps pulling the same desktop attempt so events
are not lost. A bridge outage does not stop panel progress. Neither domain ever
finishes a task on its own -- only a controller terminal state with a known
settlement ends the watch.

Anomaly checks are low-frequency and deduplicated, and driven by recorded
evidence (phase, timestamps, settlement state), never by task narration:

* ``dsh_stalled``: the bridge still says running but no state/event advanced
  for longer than the stall window. This is missing evidence, not a failure.
* ``dsh_unreachable``: repeated bridge faults for the same attempt.
* ``settlement_pending``: the session ended while settlement is still pending.

By default, report phase changes, the first recognized successful edit,
actionable events and the settled result. --detail also shows individual calls.

Usage:

    python model-desk-core/watch_tasks.py --project PROJECT TASK_ID [TASK_ID...]
    python model-desk-core/watch_tasks.py --project PROJECT --once TASK_ID
    python model-desk-core/watch_tasks.py --project PROJECT --interval 5 TASK_ID
"""

import argparse
import json
from pathlib import Path
import re
import sys
import time

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from desktop_executor_client import DesktopExecutorError, configured
from dispatch_task import connect_panel, read_task_state
import task_finalization
import task_lessons

# Polling is intentionally unhurried: task progress is not a chat stream, and a
# slower cadence keeps the panel and the desktop bridge free for real work.
DEFAULT_INTERVAL = 5.0
# Each failure domain backs off on its own, up to this cap, then keeps retrying
# forever: a monitor that gave up on a transient outage is worse than none.
RECONNECT_CAP = 30.0
# Anomaly sweeps run far less often than progress polls; they answer "is this
# still alive", which does not change second to second.
ANOMALY_INTERVAL = 45.0
# No status/event progress for this long while the bridge says running means we
# lack fresh evidence. Chosen well above the bridge's own event cadence.
STALL_SECONDS = 180.0
# Consecutive bridge faults before the task is reported as unreachable.
UNREACHABLE_FAULTS = 5
# Bounded drain of the remaining log when a task reaches a terminal state, so a
# fast task's receipts are still consumed without reading an endless tail.
TERMINAL_DRAIN_PAGES = 8

TERMINAL = {"completed", "failed", "cancelled"}


def _project_matches(task, project):
    stored = task.get("project")
    if not stored:
        return False
    try:
        import project_scope
        return project_scope.project_key(stored) == project_scope.project_key(str(project))
    except (TypeError, ValueError, OSError):
        # Never guess: an unprovable identity is a mismatch, not a pass.
        return Path(stored).resolve() == project


def snapshot(task, project, detail=False):
    """Compact progress projection; one line per real change."""
    if not _project_matches(task, project):
        raise ValueError(f"任务 {task['id']} 不属于指定项目")
    settlement = task_finalization.view(task)
    live = task.get("desktop_live") if isinstance(task.get("desktop_live"), dict) else {}
    result = {key: task.get(key) for key in (
        "status", "phase", "engine", "error", "changed_files", "started_at", "ended_at"
    )}
    result.update(
        task_id=task["id"],
        attempt=task.get("desktop_attempt_id") or task["id"],
        model=task.get("model_name") or task.get("model"),
        finalization=settlement["state"],
        approval=live.get("approval_asked") if isinstance(live.get("approval_asked"), dict) else None,
    )
    if detail or task.get("engine") != "dsh":
        calls = task.get("tool_calls") or []
        result["recent_tools"] = [
            {key: call[key] for key in ("title", "name", "kind", "status", "tool") if key in call}
            for call in calls[-5:] if isinstance(call, dict)
        ]
    else:
        if isinstance(result["phase"], str) and result["phase"].startswith(("工具：", "工具:")):
            result["phase"] = "执行中"
        files = result["changed_files"]
        if isinstance(files, list):
            result["changed_file_count"] = len(files)
            result["changed_files"] = files[:10]
        test = task.get("test_result")
        if isinstance(test, dict) and type(test.get("exit_code")) is int:
            result["test_exit_code"] = test["exit_code"]
        if task.get("quota_fallback_status"):
            result["fallback"] = str(task["quota_fallback_status"])[:160]
        attempts = task.get("quota_fallback_attempts") or []
        if attempts and isinstance(attempts[-1], dict):
            result["previous_failure"] = {
                key: attempts[-1][key] for key in ("model_name", "code") if key in attempts[-1]
            }
    terminal = task.get("status") not in {"queued", "running", "recovery_pending"} \
        and settlement["state"] != "pending"
    return result, terminal


def tool_exit_code(message):
    """A shell tool's exit code, read from the shape the bridge really sends.

    ``message.meta.opsShell.exitCode`` is where ``ops_bash`` puts it; the old
    client only looked at ``isError`` and silently missed non-zero exits. An
    integer is trusted, anything else stays unknown rather than reading as 0.
    """
    if not isinstance(message, dict):
        return None
    for holder in (message.get("meta"), message):
        if not isinstance(holder, dict):
            continue
        shell = holder.get("opsShell")
        if isinstance(shell, dict) and type(shell.get("exitCode")) is int:
            return shell["exitCode"]
    return None


class BridgeCursor:
    """Per-attempt bridge reader with durable cursors and its own backoff."""

    def __init__(self, bridge, detail=False):
        self.bridge = bridge
        self.detail = detail
        self.event_cursor = 0
        self.text_cursor = 0
        self.attempt = None
        self.calls = {}
        self.failures = {}
        self.reported_edit = False
        self.faults = 0
        self.stream_seen = False
        self.unavailable = False
        self.last_progress = time.monotonic()
        self.last_phase = None
        self.last_has_more = False

    def retarget(self, attempt):
        """A fallback attempt switch starts a fresh cursor for that attempt."""
        if attempt == self.attempt:
            return
        self.attempt = attempt
        self.event_cursor = self.text_cursor = 0
        self.calls.clear()
        self.failures.clear()
        self.reported_edit = False
        self.faults = 0
        self.stream_seen = False
        self.unavailable = False
        self.last_progress = time.monotonic()
        self.last_phase = None

    def read(self, task_id):
        """Return ``(batch, fault)``; ``batch`` is None when the read failed."""
        try:
            batch = self.bridge.events(self.attempt, self.event_cursor, self.text_cursor)
        except DesktopExecutorError as error:
            self.faults += 1
            if not self.unavailable:
                emit({"task_id": task_id, "attempt": self.attempt,
                      "live": "实时事件读取中断", "fault": str(error)[:160]})
            self.unavailable = True
            return None, error
        if self.faults:
            emit({"task_id": task_id, "attempt": self.attempt, "live": "实时事件已恢复",
                  "after_faults": self.faults})
        self.faults = 0
        self.unavailable = False
        self.stream_seen = True
        return batch, None

    def advance(self, batch, task_id):
        before = (self.event_cursor, self.text_cursor)
        for event in batch.get("events") or []:
            cursor = event.get("cursor")
            if type(cursor) is int and cursor <= before[0]:
                continue
            self._event(event, task_id)
        # Cursors only ever move forward: a bridge that reports a smaller value
        # must not make the monitor re-read (or double-report) old events.
        self.event_cursor = max(self.event_cursor, batch.get("eventCursor", self.event_cursor))
        self.text_cursor = max(self.text_cursor, batch.get("textCursor", self.text_cursor))
        self.last_has_more = batch.get("hasMore") is True
        # Only real new evidence counts as progress; an unchanged running poll
        # must not keep resetting the stall clock.
        if (self.event_cursor, self.text_cursor) != before or batch.get("phase") != self.last_phase:
            self.last_progress = time.monotonic()
        self.last_phase = batch.get("phase")

    def _event(self, event, task_id):
        """Compact, deduplicated reporting; tool text is never copied out."""
        data = event.get("data") or {}
        kind = event.get("type")
        cursor = event.get("cursor")
        base = {"task_id": task_id, "attempt": self.attempt, "cursor": cursor}
        if kind == "tool/call":
            self.calls[data.get("callId")] = data.get("name"), cursor
            if self.detail:
                emit({**base, "live": "正在调用工具", "tool": data.get("name")})
        elif kind == "tool/result":
            message = data.get("message") or {}
            tool, call_cursor = self.calls.pop(message.get("toolCallId"), (None, None))
            code = tool_exit_code(message)
            if message.get("isError") is True or (code is not None and code != 0):
                key = (tool, code)
                count = self.failures.get(key, 0) + 1
                self.failures[key] = count
                if self.detail or count in {1, 3}:
                    emit({**base, "live": "工具报错", "tool": tool,
                          **({"exit_code": code} if code is not None else {}),
                          **({"occurrences": count} if not self.detail else {})})
            elif (not self.detail and not self.reported_edit and tool in {"edit", "write", "apply_patch"}
                  and (message.get("isError") is False or code == 0)):
                self.reported_edit = True
                emit({**base, "live": "阶段检查点", "checkpoint": "first_edit_result", "tool": tool,
                      "call_cursor": call_cursor,
                      "detail": "首次收到编辑工具成功回执，可按游标核对范围和初步改动"})
        elif kind == "feedback/consumed":
            emit({**base, "live": "执行端已消费纠正", "request_id": event.get("requestId")})
        elif kind in {"approval/asked", "approval/decided"}:
            emit({**base, "live": "等待审批" if kind == "approval/asked" else "审批已处理"})


class TaskMonitor:
    """One task's combined panel + bridge state, with deduplicated anomalies."""

    def __init__(self, task_id, detail=False):
        self.task_id = task_id
        self.detail = detail
        self.cursor = None
        self.trusted = False
        self.last_snapshot = None
        self.reported = set()
        self.last_anomaly_sweep = 0.0
        self.settlement_pending_since = None
        self.panel_faults = 0
        self.done = False
        self.reported_lesson = False

    def note(self, kind, detail):
        """Emit an anomaly once per distinct condition."""
        if kind in self.reported:
            return
        self.reported.add(kind)
        emit({"task_id": self.task_id, "attempt": self.cursor and self.cursor.attempt,
              "anomaly": kind, "detail": detail})

    def clear(self, kind):
        self.reported.discard(kind)

    def retarget(self, attempt):
        """A new desktop attempt resets attempt-scoped anomalies and cursors."""
        if self.cursor is None:
            self.cursor = BridgeCursor(None, detail=self.detail)
        if self.cursor.attempt == attempt:
            return
        self.cursor.retarget(attempt)
        for kind in ("dsh_stalled", "dsh_unreachable", "settlement_pending"):
            self.clear(kind)
        self.settlement_pending_since = None

    def observe_panel(self, task, project, now):
        """Apply one panel read; returns False when the task left this project."""
        update, terminal = snapshot(task, project, detail=self.detail)
        self.trusted = True
        if update != self.last_snapshot:
            print(json.dumps(update, ensure_ascii=False), flush=True)
            self.last_snapshot = update
        if not self.reported_lesson and task.get("engine") == "dsh":
            candidate = task.get("lesson_candidate") or task_lessons.extract(task.get("answer"))
            lesson = task_lessons.projection(candidate)
            if lesson:
                self.reported_lesson = True
                emit({"task_id": self.task_id, "attempt": update["attempt"],
                      "checkpoint": "lesson_pending_review", "lesson": lesson})
        if terminal:
            self.settlement_pending_since = None
            self.done = True
            return True
        if now - self.last_anomaly_sweep >= ANOMALY_INTERVAL:
            self.last_anomaly_sweep = now
            self.sweep(task, update)
        return True

    def observe_bridge(self, task_id, bridge, now, final=False):
        """Pull the same attempt's events; never concludes the task by itself."""
        if bridge is None:
            return
        self.cursor.bridge = bridge
        batch, fault = self.cursor.read(task_id)
        if fault is not None:
            if self.cursor.faults >= UNREACHABLE_FAULTS:
                self.note("dsh_unreachable",
                          f"桌面桥接连续 {self.cursor.faults} 次读取失败；任务未取消、未重派，"
                          f"继续用原任务号重连")
            return
        self.clear("dsh_unreachable")
        # Stall is judged against the progress clock *before* this read could
        # reset it, so a poll returning the same running phase cannot hide a
        # genuinely silent session.
        silent_for = now - self.cursor.last_progress
        self.cursor.advance(batch, task_id)
        phase = batch.get("phase")
        if phase == "running" and silent_for >= STALL_SECONDS:
            self.note("dsh_stalled",
                      f"桌面会话仍报告运行，但已 {int(silent_for)} 秒没有新的状态或事件；"
                      f"这只是缺少新证据，不能据此判断任务失败，继续按原任务号观察")
        else:
            self.clear("dsh_stalled")
        if phase in {"ended", "rejected"} and self.last_snapshot \
                and self.last_snapshot.get("finalization") == "pending":
            if self.settlement_pending_since is None:
                self.settlement_pending_since = now
            self.note("settlement_pending",
                      f"桌面会话已 {phase}，但控制器收尾仍是 pending；执行结果以任务记录为准，不重发模型请求")
        elif phase not in {"ended", "rejected"}:
            self.settlement_pending_since = None
            self.clear("settlement_pending")
        if final:
            self.drain(task_id, bridge)

    def drain(self, task_id, bridge):
        """Bounded final drain so a fast task's last receipts are consumed.

        The terminal read has already happened and set ``last_has_more``; this
        follows only the remaining pages, so a cleanly ended task costs no extra
        bridge call and a task with a long tail cannot read forever.
        """
        for _ in range(TERMINAL_DRAIN_PAGES - 1):
            if not self.cursor.last_has_more:
                return
            batch, fault = self.cursor.read(task_id)
            if fault is not None:
                return
            self.cursor.advance(batch, task_id)
        if self.cursor.last_has_more:
            self.note("event_tail_remaining", "任务已收尾，仍有未读实时事件；可在工作台查看")

    def sweep(self, task, update):
        """Low-frequency independent checks; cheap and evidence-only."""
        status = task.get("status")
        if status == "running" and update["finalization"] == "attention":
            self.note("settlement_attention",
                      "控制器收尾记录为 attention，需要人工核对成果；监视不会自动重发")
        elif status not in {"running", "queued", "recovery_pending"}:
            self.clear("settlement_attention")


def emit(payload):
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def watch(request, project, task_ids, once=False, interval=DEFAULT_INTERVAL, bridge=None, detail=False):
    """Follow every task until each reached a settled terminal state."""
    monitors = {task_id: TaskMonitor(task_id, detail=detail) for task_id in task_ids}
    failed_once = False
    while True:
        pending = [monitor for monitor in monitors.values() if not monitor.done]
        if not pending:
            return 0
        for monitor in pending:
            now = time.monotonic()
            try:
                task = read_task_state(request, monitor.task_id)
            except (OSError, ValueError) as error:
                # Panel outage: the bridge keeps reading this same attempt, so
                # events are not lost while the panel is unreachable.
                monitor.panel_faults += 1
                failed_once = True
                if monitor.panel_faults == 1 or monitor.panel_faults % 5 == 0:
                    emit({"task_id": monitor.task_id,
                          "attempt": monitor.cursor and monitor.cursor.attempt,
                          "anomaly": "panel_unreachable",
                          "detail": f"读取任务状态失败（第 {monitor.panel_faults} 次）：{str(error)[:160]}"})
                if monitor.trusted and bridge is not None and monitor.cursor is not None:
                    try:
                        monitor.observe_bridge(monitor.task_id, bridge, now)
                    except (OSError, ValueError):
                        pass
                continue
            monitor.panel_faults = 0
            try:
                monitor.retarget(task.get("desktop_attempt_id") or monitor.task_id)
                if monitor.observe_panel(task, project, now) and task.get("engine") == "dsh":
                    monitor.observe_bridge(monitor.task_id, bridge, now, final=monitor.done)
            except ValueError as error:
                emit({"task_id": monitor.task_id, "fatal": str(error)[:200]})
                monitor.done = True
                failed_once = True
        if once:
            return 1 if failed_once else 0
        if all(monitor.done for monitor in monitors.values()):
            return 0
        time.sleep(interval)


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--once", action="store_true", help="只读取一次当前状态")
    parser.add_argument("--detail", action="store_true", help="显示逐条工具调用及最近工具摘要")
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL,
                        help=f"两次巡检的间隔秒数（默认 {DEFAULT_INTERVAL:g}）")
    parser.add_argument("task_ids", metavar="TASK_ID", nargs="+")
    args = parser.parse_args(argv)
    if not args.project.is_absolute() or not args.project.is_dir():
        parser.error("--project 需要已存在的项目绝对路径")
    if any(not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", task_id) for task_id in args.task_ids):
        parser.error("任务号格式无效")
    if not 0.5 <= args.interval <= 600:
        parser.error("--interval 需要在 0.5 到 600 秒之间")
    try:
        bridge = configured()
    except (OSError, ValueError):
        # A broken bridge configuration must not stop panel-only watching.
        bridge = None
    try:
        return watch(connect_panel(), args.project.resolve(), args.task_ids,
                     once=args.once, interval=args.interval, bridge=bridge, detail=args.detail)
    except (OSError, ValueError) as error:
        print(f"监视中断：{error}。可用原任务号重新连接。", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
