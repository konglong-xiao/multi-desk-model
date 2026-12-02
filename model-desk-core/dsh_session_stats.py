"""Read-only step metrics for one recorded DSH task attempt.

This module is the single calculation entry shared by the command line and the
main-brain broker: the CLI prints the same structure the broker returns, so the
MCP path never re-implements metrics or paging.

Scope honesty:

* Only the task's own native session events are read, and only numeric/timing
  fields plus tool *names* are projected.  Prompts, message text, reasoning
  text, tool arguments/results, host fetch payloads and any other session are
  never read into the result.
* A missing metric stays ``None`` (unknown) instead of being estimated.
* The binding is the *current* attempt (``dsh_session_id`` plus
  ``desktop_attempt_id``); earlier quota attempts keep their own session ids in
  ``quota_fallback_attempts`` and are addressed explicitly.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
from uuid import UUID

import model_registry as registry

SESSION_FILE = 'session.v4.jsonl.zstd'
MAX_LIMIT = 100
KNOWN_DIAGNOSTICS = frozenset({
    'session_identity_mismatch', 'missing_session_identity', 'ambiguous_task_turn',
    'recorded_task_turn_unavailable', 'session_events_unreadable',
    'session_not_written_yet',
})


class StatsUnavailable(ValueError):
    """A safe, user-facing refusal; never carries session content."""


def _readable_session_ids(task):
    """Current-attempt identity only; historical attempts are opt-in."""
    session_id = task.get('dsh_session_id')
    attempt_id = task.get('desktop_attempt_id') or task.get('id')
    return (str(session_id).strip() if session_id else None,
            str(attempt_id).strip() if attempt_id else None)


def resolve_task(task_id, project):
    """Load one task record and prove it belongs to ``project``."""
    project = Path(project).resolve(strict=True)
    run = registry.task_dir(task_id, project=str(project))
    task = registry.read_task(run)
    if task.get('id') != task_id:
        raise StatsUnavailable('任务记录与请求的任务 ID 不一致')
    if Path(task.get('project') or '').resolve() != project:
        raise StatsUnavailable('任务不在请求的项目内')
    return run, task


def _session_file(session_id):
    """Locate the one native session log for this id.

    DSH writes the directory either as the bare session id or as
    ``session-<id>``; the inner ``session`` event id always matches the
    directory basename, so both layouts are accepted and ambiguity refuses.
    """
    dsh_home = os.environ.get('DSH_HOME')
    if not dsh_home:
        raise StatsUnavailable('DSH_HOME 未配置，无法定位原生会话日志')
    root = (Path(dsh_home) / 'sessions').resolve(strict=True)
    names = {session_id, 'session-' + session_id}
    matches = []
    for entry in root.glob('*/' + '*' + '/' + SESSION_FILE):
        if not entry.is_file() or not entry.resolve().is_relative_to(root):
            continue
        if entry.parent.name in names:
            matches.append(entry)
    if not matches:
        raise StatsUnavailable('session_not_written_yet')
    if len(matches) != 1:
        raise StatsUnavailable('the task native session is missing or ambiguous')
    return matches[0]


def _run_reader(path, session_id, request_id, after_step, limit):
    result = subprocess.run(
        ['node', str(Path(__file__).with_name('dsh_session_stats.cjs')), str(path),
         session_id, request_id, str(after_step), str(limit)],
        capture_output=True, text=True, encoding='utf-8', timeout=30,
    )
    if result.returncode:
        diagnostic = (result.stderr or '').strip()
        if diagnostic not in KNOWN_DIAGNOSTICS:
            diagnostic = 'session_events_unreadable'
        raise StatsUnavailable(diagnostic)
    try:
        return json.loads(result.stdout)
    except ValueError:
        raise StatsUnavailable('session_events_unreadable') from None


def _attempt_view(task):
    """Describe which attempt the numbers belong to, without leaking ids."""
    attempts = task.get('quota_fallback_attempts') or []
    return {
        'desktop_attempt_id': task.get('desktop_attempt_id') or task.get('id'),
        'fallback_attempts': len(attempts),
        'status': task.get('quota_fallback_status'),
        'binding': 'current_attempt',
    }


def statistics(task_id, project, *, after_step=0, limit=30):
    """Return the read-only step metrics for one task's current attempt."""
    if not isinstance(after_step, int) or isinstance(after_step, bool) or after_step < 0:
        raise StatsUnavailable('after_step 必须是非负整数')
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_LIMIT:
        raise StatsUnavailable('limit 必须是 1–%d 的整数' % MAX_LIMIT)

    run, task = resolve_task(task_id, project)
    if task.get('engine') != 'dsh':
        raise StatsUnavailable('该任务不是 DSH 执行任务，没有原生会话指标')
    session_id, request_id = _readable_session_ids(task)
    if not session_id:
        raise StatsUnavailable('session_not_written_yet')
    try:
        UUID(session_id)
    except (TypeError, ValueError):
        raise StatsUnavailable('任务记录的原生会话编号格式不正确') from None
    if not request_id:
        raise StatsUnavailable('任务缺少本次尝试的编号，无法绑定回合')

    payload = _run_reader(_session_file(session_id), session_id, request_id,
                          after_step, limit)
    if payload.get('session_id') != session_id:
        raise StatsUnavailable('session_identity_mismatch')
    payload.update(task_id=task_id, attempt=_attempt_view(task),
                   paging={'after_step': after_step, 'limit': limit,
                           'next_after_step': payload.get('next_after_step'),
                           'has_more': payload.get('next_after_step') is not None})
    payload.setdefault('note', (
        '只读取本任务当前尝试的原生会话事件；指标缺失时保持 unknown，'
        '不读取提示词、输出正文、工具参数/结果或其他会话。'))
    return payload


def main(argv=None):
    parser = argparse.ArgumentParser(description='Read inspector-source metrics for a recorded DSH task.')
    parser.add_argument('--project', required=True, type=Path)
    parser.add_argument('task_id')
    parser.add_argument('--after-step', type=int, default=0)
    parser.add_argument('--limit', type=int, default=30)
    args = parser.parse_args(argv)
    try:
        payload = statistics(args.task_id, args.project, after_step=args.after_step,
                             limit=args.limit)
    except (StatsUnavailable, KeyError, OSError) as error:
        parser.exit(1, 'DSH statistics unavailable: %s\n' % error)
    print(json.dumps(payload, ensure_ascii=True))


if __name__ == '__main__':
    main()
