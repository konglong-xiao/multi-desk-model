"""Human-readable task brief: what a task is for, how far it got, what needs you.

This module is a read-only projection over one existing task record.  It adds no
storage and no second state machine: the panel first screen, the main brain and
the Antigravity control plugin all read the same structure.

What it deliberately does *not* do
----------------------------------

* It never invents an objective, a plan step or a title.  A field that was not
  given when the task was dispatched stays ``missing`` and the view says so.
* It never treats the whole prompt as the title.  Older records stored the
  prompt's first line as ``title``; that line is only reused when it looks like
  a title (short, single clause).  Otherwise the title is explicitly unrecorded.
* It never derives progress from tool names.  Progress exists only when the
  executor wrote a marker line (see ``task_progress``).
* It never merges "the executor finished" with "the result was accepted".  Those
  are two separate fields.

The output keeps a stable schema so a later host adapter does not need its own
copy of these rules.
"""

from __future__ import annotations

from datetime import datetime, timezone

import task_progress

SCHEMA = 1
TITLE_MAX = 60
OBJECTIVE_MAX = 2000
PLAN_MAX_STEPS = 20
PLAN_STEP_MAX = 240
PROGRESS_MAX = task_progress.MAX_ITEMS

# A running task that has never reported a stage is called out after this long,
# and a reported stage stops being "current" after this long.  Both are display
# thresholds only; the record keeps whatever the executor wrote.
SILENT_AFTER_SECONDS = 600
STALE_AFTER_SECONDS = 900

_TITLE_REJECT = ('\n', '```')


def _text(value, limit=0):
    if not isinstance(value, str):
        return ''
    text = ' '.join(value.split())
    if not text:
        return ''
    return text[:limit] if limit else text


def _seconds_since(stamp, now):
    if not isinstance(stamp, str) or not stamp:
        return None
    try:
        then = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    base = now if isinstance(now, datetime) else datetime.now(timezone.utc)
    if base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    return max(0.0, (base - then).total_seconds())


def looks_like_title(value):
    """A stored title is only trusted when it reads like a title.

    The previous dispatcher used ``prompt.splitlines()[0]`` as the title, so a
    one-line prompt became the title verbatim.  Such a line is long, ends a
    sentence, or carries instructions; it is a prompt, not a title.

    Being short is the only hard requirement.  A controller may deliberately
    name a task "完成登录页" or "实现缓存层"; those are titles, so verb-shaped
    openers are not rejected here — only prompt-shaped lines are.
    """
    text = _text(value)
    if not text or len(text) > TITLE_MAX:
        return False
    if any(marker in value for marker in _TITLE_REJECT):
        return False
    if text.endswith(('。', '.', '；', ';', '！', '!', '？', '?')):
        return False
    # A title is a phrase, not a clause: sentence punctuation or a comma-led
    # continuation means the line came from a prompt body.
    if any(mark in text for mark in ('，', ',', '：', ':')):
        return False
    return True


def looks_like_prompt_first_line(value, prompt):
    """True when the stored title is literally the prompt's first line.

    That is the legacy automatic title.  It is only reused when that line also
    happens to be title-shaped, and the view marks where it came from so the
    operator is never told it was an explicitly given title.
    """
    first = _text((prompt or '').splitlines()[0]) if prompt else ''
    return bool(first) and _text(value) == first


def title_view(task, prompt=''):
    """Short title plus an honest state: recorded, legacy, or missing."""
    stated = _text(task.get('title'))
    if stated and not looks_like_prompt_first_line(stated, prompt) and looks_like_title(stated):
        return {'text': stated, 'state': 'recorded'}
    if stated and looks_like_prompt_first_line(stated, prompt) and looks_like_title(stated):
        # The old dispatcher copied the prompt's first line.  It is trustworthy
        # only because it is title-shaped; the source stays visible.
        return {'text': stated, 'state': 'legacy_prompt_line'}
    objective = _text(task.get('objective'))
    if objective:
        short = objective[:TITLE_MAX]
        return {'text': short + ('…' if len(objective) > TITLE_MAX else ''), 'state': 'from_objective'}
    if stated and looks_like_title(stated):
        return {'text': stated, 'state': 'recorded'}
    return {'text': '', 'state': 'missing'}


def objective_view(task):
    objective = _text(task.get('objective'))
    if objective:
        clipped = objective[:OBJECTIVE_MAX]
        return {'text': clipped, 'state': 'recorded',
                'truncated': len(objective) > OBJECTIVE_MAX}
    return {'text': '', 'state': 'missing'}


def plan_view(task):
    """The overall plan exactly as the controller gave it; never re-derived."""
    raw = task.get('plan')
    steps = []
    if isinstance(raw, list):
        for item in raw[:PLAN_MAX_STEPS]:
            if isinstance(item, str):
                text = _text(item, PLAN_STEP_MAX)
            elif isinstance(item, dict):
                text = _text(item.get('text') or item.get('title'), PLAN_STEP_MAX)
            else:
                continue
            if text:
                steps.append(text)
    return {'steps': steps, 'state': 'recorded' if steps else 'missing'}


def progress_view(task, now=None, bound_at=None):
    """Reported stages, or an explicit "nothing yet" state.

    ``bound_at`` is when the executor session was actually established.  A task
    that is still connecting must not be told it is silent.
    """
    raw = task.get('progress')
    items = []
    if isinstance(raw, list):
        for entry in raw[-PROGRESS_MAX:]:
            if not isinstance(entry, dict):
                continue
            text = _text(entry.get('text'), task_progress.MAX_CHARS)
            if not text:
                continue
            items.append({'text': text, 'at': entry.get('at') if isinstance(entry.get('at'), str) else ''})
    status = task.get('status')
    live = status in ('queued', 'running', 'dispatching')
    recovering = status == 'recovery_pending'
    anchor = items[-1]['at'] if items else (bound_at or task.get('started_at') or task.get('created_at'))
    age = _seconds_since(anchor, now)
    if items:
        stale = age is not None and age >= STALE_AFTER_SECONDS and live
        return {'items': items, 'state': 'stale' if stale else 'reported',
                'seconds_since_last': None if age is None else int(age),
                'note': ('执行端已很久没有新的阶段成果；下面是最后一条。' if stale
                         else '执行端自己发出的阶段成果，按时间顺序。')}
    if recovering:
        # A pending recovery is a queue state, never "still producing".
        return {'items': [], 'state': 'paused',
                'seconds_since_last': None if age is None else int(age),
                'note': '这次执行中断后没有自动重发，等待你核对后恢复；目前没有阶段成果。'}
    if not live:
        return {'items': [], 'state': 'none', 'seconds_since_last': None,
                'note': '这次任务没有收到阶段成果；执行是否完成请看下面的结果与验收。'}
    if age is not None and age >= SILENT_AFTER_SECONDS:
        return {'items': [], 'state': 'silent', 'seconds_since_last': int(age),
                'note': '暂未收到阶段成果；执行端仍在运行，阶段消息可能稍后才到。'}
    return {'items': [], 'state': 'waiting', 'seconds_since_last': None if age is None else int(age),
            'note': '等待执行端发出第一条阶段成果。'}


def _review(task):
    review = task.get('review')
    return review if isinstance(review, dict) else {}


def outcome_view(task):
    """Execution end and independent acceptance stay two separate answers."""
    status = task.get('status')
    review = _review(task)
    state = review.get('state')
    if status in ('queued', 'running', 'dispatching'):
        execution = 'running'
    elif status == 'recovery_pending':
        execution = 'interrupted'
    elif status == 'cancelled':
        execution = 'cancelled'
    elif status == 'failed':
        execution = 'failed'
    elif status == 'completed':
        execution = 'ended'
    else:
        execution = 'unknown'
    if state in ('accepted', 'final_accepted'):
        acceptance = 'accepted'
    elif state == 'returned':
        acceptance = 'returned'
    elif state == 'blocked':
        acceptance = 'blocked'
    elif execution == 'running':
        acceptance = 'not_due'
    elif execution in ('failed', 'cancelled', 'interrupted'):
        acceptance = 'not_applicable'
    else:
        acceptance = 'pending'
    return {'execution': execution, 'acceptance': acceptance,
            'execution_label': {
                'running': '执行中', 'ended': '执行已结束', 'failed': '执行失败',
                'cancelled': '已停止', 'interrupted': '执行中断，未自动重发',
                'unknown': '执行状态未知'}[execution],
            'acceptance_label': {
                'accepted': '独立验收通过', 'returned': '已退回整改',
                'blocked': '验收记录受阻', 'pending': '等待独立验收',
                'not_due': '执行尚未结束', 'not_applicable': '本次不适用'}[acceptance]}


def attention_view(task):
    """Only what genuinely needs the operator, split by why.

    ``question``: the executor is waiting for an answer or an authorization.
    ``blocking``: a failure that stops delivery.
    A finished-but-unreviewed task is neither; it belongs to the outcome row.
    """
    live = task.get('desktop_live') if isinstance(task.get('desktop_live'), dict) else {}
    items = []
    approval = live.get('approval_asked')
    decided = live.get('approval_decided')
    if isinstance(approval, dict) and not (
            isinstance(decided, dict) and decided.get('request_id') == approval.get('request_id')):
        if task.get('status') in ('running', 'queued', 'dispatching', 'recovery_pending'):
            detail = _text(approval.get('tool') or approval.get('reason'), 160) or '需要你的确认'
            items.append({'kind': 'question', 'label': '等待你的回答 / 授权', 'detail': detail})
    denial = live.get('guard_denial')
    if not isinstance(denial, dict):
        proof = task.get('desktop_execution_proof')
        denial = proof.get('denial') if isinstance(proof, dict) else None
    if isinstance(denial, dict) and (denial.get('tool') or denial.get('reason')):
        detail = ' · '.join(part for part in (_text(denial.get('tool'), 60),
                                              _text(denial.get('reason'), 160)) if part)
        items.append({'kind': 'blocking', 'label': '工具被保护规则拦截，需要你处理',
                      'detail': detail, 'tool': _text(denial.get('tool'), 60),
                      'reason': _text(denial.get('reason'), 160)})
    if task.get('status') == 'failed':
        error = _text(task.get('error') or task.get('desktop_failure_code'), 200)
        items.append({'kind': 'blocking', 'label': '执行失败，交付未完成',
                      'detail': error or '执行端报告失败，未给出原因'})
    result = task.get('execution_result')
    if isinstance(result, dict):
        stages = result.get('stages') if isinstance(result.get('stages'), dict) else {}
        unknown = [name for name, row in stages.items()
                   if isinstance(row, dict) and row.get('state') == 'unknown']
        if unknown and task.get('status') not in ('queued', 'running'):
            items.append({'kind': 'blocking', 'label': '执行结果无法核实',
                          'detail': '以下环节结果未知：' + '、'.join(sorted(unknown))})
    return items


def brief(task, prompt='', now=None, bound_at=None):
    """One stable, read-only brief for a task record."""
    if not isinstance(task, dict):
        raise ValueError('任务记录无效')
    progress = progress_view(task, now=now, bound_at=bound_at)
    return {
        'schema': SCHEMA,
        'source': 'task_record_projection',
        'task_id': task.get('id'),
        'status': task.get('status'),
        'engine': task.get('engine'),
        'project': task.get('project'),
        'title': title_view(task, prompt),
        'objective': objective_view(task),
        'plan': plan_view(task),
        'progress': progress,
        'outcome': outcome_view(task),
        'needs_you': attention_view(task),
        'plain': _plain(task, prompt, progress),
    }


def _plain(task, prompt, progress):
    """The three first-screen lines in plain language, built from the fields."""
    title = title_view(task, prompt)
    return {
        'title': title['text'] or '标题未记录',
        'objective': objective_view(task)['text'] or '派发时没有明确记录目标',
        'progress': progress['items'][-1]['text'] if progress['items'] else progress['note'],
        'progress_state': progress['state'],
        'plan': plan_view(task)['steps'] or ['派发时没有明确记录总体计划'],
    }
