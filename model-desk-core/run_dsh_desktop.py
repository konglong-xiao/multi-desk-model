"""Translate the DSH desktop session lifecycle into workbench worker events."""

import json
import os
from pathlib import Path
import sys
import time

from desktop_executor_client import DesktopExecutorError, configured
from task_lessons import LiveCandidate
from task_progress import ProgressCollector


DESKTOP_ERROR_TEXT = {
    'QUOTA': 'DSH 当前模型额度已用尽（QUOTA）',
}

# A transport fault is retried on the same route: switching candidates cannot
# fix a dead connection and would burn the remaining models on the same outage.
# Everything else (quota, upstream 5xx from the model service, unknown codes)
# is treated as a model or account failure worth switching away from.
TRANSPORT_CODES = frozenset({'NETWORK', 'NETWORK_ERROR', 'TIMEOUT', 'ECONNRESET', 'ECONNREFUSED',
                             'ENOTFOUND', 'EAI_AGAIN', 'EPIPE', 'ETIMEDOUT', 'FETCH_FAILED',
                             'TRANSPORT_ERROR', 'CONNECT_TIMEOUT', 'SOCKET_HANG_UP'})

# Substrings that identify a transport fault in the provider's own message.  The
# list covers the shapes Node's undici/fetch and Python's socket layer emit, so a
# bare "connection timed out" is not mistaken for a model failure.
TRANSPORT_TEXT = (
    'transport error', 'fetch failed', 'socket hang up', 'connection timed out',
    'connect etimedout', 'connect timeout', 'connection timeout', 'timed out',
    'econnreset', 'econnrefused', 'enotfound', 'eai_again', 'epipe', 'etimedout',
    'network error', 'network is unreachable', 'getaddrinfo', 'dns lookup failed',
    'tls handshake', 'ssl error', 'connection reset', 'connection refused',
)


def failure_class(code, message):
    """Classify a desktop failure as 'transport' (retry) or 'switch'.

    A structured code wins over the message text.  When the code is missing or
    unrecognised the provider's own wording is checked, because the 502
    ``fetch failed`` shape arrives with no usable code at all.  Anything that
    matches neither is switchable, which keeps the previous permissive default.
    """
    if isinstance(code, str) and code.upper() in TRANSPORT_CODES:
        return 'transport'
    text = (message or '').lower()
    if any(marker in text for marker in TRANSPORT_TEXT):
        return 'transport'
    return 'switch'


def emit(kind, **fields):
    print(json.dumps(dict(type=kind, **fields), ensure_ascii=False), flush=True)


def report_live_events(client, task_id, session_id, event_cursor, text_cursor, lessons,
                       progress=None):
    try:
        batch = client.events(task_id, event_cursor, text_cursor)
    except DesktopExecutorError:
        # Event reading can be unavailable on older desktop bridges. The
        # authoritative status, cancellation path and final proof still apply.
        return event_cursor, text_cursor
    if batch.get('sessionId') != session_id:
        return event_cursor, text_cursor
    for event in batch['events']:
        request_id = event.get('requestId')
        if event.get('type') == 'feedback/consumed' and isinstance(request_id, str) and request_id:
            emit('desktop_live', feedback_consumed=request_id[:128])
        # An approval request is a real event the operator must answer, and the
        # brief reads it from ``desktop_live.approval_asked``/``approval_decided``.
        # Only the known event types and their own requestId are forwarded; no raw
        # event payload, log line or tool argument is read here.
        elif event.get('type') in ('approval/asked', 'approval/decided'):
            if event.get('type') == 'approval/asked':
                emit('desktop_live',
                     approval_asked={key: value for key, value in (
                         ('request_id', event.get('requestId')),
                         ('reason', event.get('reason')),
                         ('tool', event.get('tool')),
                         ('at', event.get('at')),
                     ) if value})
            else:
                emit('desktop_live',
                     approval_decided={key: value for key, value in (
                         ('request_id', event.get('requestId')),
                         ('decision', event.get('decision')),
                         ('at', event.get('at')),
                     ) if value})
    candidate = lessons.consume(batch)
    if candidate is not None:
        emit('task_lesson', candidate=candidate)
    # Stage reports come only from the executor's own marker line; tool names
    # are never read as progress.  Each record carries its own source frame and
    # the text cursor of the page that delivered it, so a batch spanning several
    # turns/steps cannot mis-attribute an earlier report to the last frame.
    if progress is not None:
        # ``text_cursor`` is the cursor BEFORE this page, which is exactly the
        # page these frames came from; the bridge's post-page cursor would let a
        # resumed attempt look as if it had produced the earlier lines.
        for entry in progress.consume({**batch, 'textCursorBefore': text_cursor}):
            emit('task_progress', **entry)
    return batch['eventCursor'], batch['textCursor']


def run(job, client):
    task_id = job['taskId']
    cancel_file = Path(job['cancelFile'])
    if cancel_file.exists():
        emit('result', result={'status': 'cancelled'})
        return 0
    # Tokens stay in the child environment and authenticated loopback request.
    request = {key: value for key, value in job.items() if key not in {'cancelFile', 'timeout'}}
    if 'relay' in request['execution']:
        request['execution']['relay']['token'] = os.environ['DSH_WORKER_API_KEY']
    resuming = 'resumeFromTaskId' in request
    resume_reported = False
    if resuming:
        client.check(require_resume=True)
    emit('session', session_id=job['sessionId'])
    try:
        client.submit(request)
        if resuming:
            emit('desktop_resumed', session_id=job['sessionId'])
            resume_reported = True
    except DesktopExecutorError as error:
        if error.phase not in {'accepted', 'unknown', 'submitting'}:
            raise
    emit('prompt_attempted')
    deadline = time.monotonic() + job['timeout'] if job.get('timeout', 0) > 0 else None
    receipt_deadline = time.monotonic() + 20
    cancelled = False
    timed_out = False
    event_cursor = text_cursor = 0
    next_event_poll = 0.0
    lessons = LiveCandidate()
    progress = ProgressCollector()
    guard_reported = False
    while True:
        status = client.status(task_id)
        if status.get('sessionId') != job['sessionId']:
            raise DesktopExecutorError('status')
        phase = status.get('phase')
        if resuming and not resume_reported and phase in {'accepted', 'queued', 'running', 'ended'}:
            emit('desktop_resumed', session_id=job['sessionId'])
            resume_reported = True
        if phase == 'rejected':
            raise DesktopExecutorError('submit', phase)
        guard = status.get('guardDenial')
        if (not guard_reported and isinstance(guard, dict)
                and isinstance(guard.get('tool'), str) and isinstance(guard.get('reason'), str)):
            emit('desktop_live', guard_denial={'tool': guard['tool'][:100], 'reason': guard['reason'][:400]})
            guard_reported = True
        now = time.monotonic()
        if phase == 'ended' or (phase == 'running' and now >= next_event_poll):
            event_cursor, text_cursor = report_live_events(client, task_id, job['sessionId'],
                                                           event_cursor, text_cursor, lessons,
                                                           progress)
            next_event_poll = now + 1
        if phase == 'ended':
            emit('desktop_protection', proof=status.get('protection'), denial=status.get('guardDenial'),
                 preset=job['agentPreset'], sandbox=job['execution']['sandboxMode'])
            if status.get('text'):
                emit('text_delta', text=status['text'])
            reason = status['reason']
            if timed_out:
                raise DesktopExecutorError('turn', 'timeout')
            if reason == 'completed':
                emit('result', result={'status': 'completed', 'stopReason': 'end_turn'})
                return 0
            if cancelled and reason in {'aborted', 'interrupted'}:
                emit('result', result={'status': 'cancelled'})
                return 0
            if (not cancelled and reason == 'error'
                    and not status.get('guardDenial') and not cancel_file.exists()):
                # Report the desktop's own failure code so the workbench can tell
                # a transport fault (retry the same route) from a real model or
                # account failure (switch to the next candidate).  An absent or
                # unknown code stays 'UNKNOWN' and is switchable.
                code = status.get('failureCode')
                code = code.strip()[:40] if isinstance(code, str) and code.strip() else 'UNKNOWN'
                # The provider's raw message can carry account identifiers or
                # endpoint configuration, and the worker writes these events
                # straight into dsh.log.  Classify on the message but emit only
                # the structured verdict plus a fixed label.
                detail = status.get('failureMessage')
                kind = failure_class(code, detail if isinstance(detail, str) else '')
                text = DESKTOP_ERROR_TEXT.get(code) or (
                    f'DSH 上游连接中断（{code}），同一路由重连' if kind == 'transport'
                    else f'DSH 桌面执行失败（{code}）')
                emit('error', text=text, code=code, failure_class=kind)
                return 1
            raise DesktopExecutorError('turn', reason)
        if phase in {'unknown', 'submitting'} and time.monotonic() > receipt_deadline:
            raise DesktopExecutorError('submit', 'unknown')
        if not cancelled and (cancel_file.exists() or (deadline is not None and time.monotonic() >= deadline)):
            timed_out = not cancel_file.exists()
            client.cancel(task_id)
            cancelled = True
        time.sleep(.25)


if __name__ == '__main__':
    try:
        client = configured()
        if client is None:
            raise ValueError('工作台未配置 DSH 桌面通道')
        sys.exit(run(json.loads(Path(sys.argv[1]).read_text(encoding='utf-8')), client))
    except (DesktopExecutorError, OSError, ValueError) as error:
        emit('error', text=str(error))
        sys.exit(1)
