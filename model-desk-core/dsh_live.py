"""Watch or send a next-step message to a running workbench-owned DSH task."""
import argparse
import base64
import json
from pathlib import Path
import sys
import time
from uuid import uuid4

from desktop_executor_client import DesktopExecutorError, configured

# Watching reconnects with a growing backoff; the cap keeps a long outage from
# sleeping for minutes between checks once the host comes back.
RECONNECT_BASE_SECONDS = 1.0
RECONNECT_CAP_SECONDS = 15.0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('task_id')
    parser.add_argument('--attempt', type=int, help='查看指定尝试（1 为主模型）；默认查看当前尝试')
    sub = parser.add_subparsers(dest='action', required=True)
    watch = sub.add_parser('watch')
    watch.add_argument('--event-cursor', type=int, default=0)
    watch.add_argument('--text-cursor', type=int, default=0)
    watch.add_argument('--once', action='store_true')
    watch.add_argument('--max-wait', type=float, default=0,
                       help='断线后最多重连等待的秒数；0 表示一直跟随任务，直到任务结束或被取消')
    detail = sub.add_parser('detail')
    detail.add_argument('event_cursor', type=int)
    feedback = sub.add_parser('feedback')
    feedback.add_argument('--turn', type=int, required=True)
    feedback.add_argument('--request-id', default='desk-feedback-' + uuid4().hex)
    feedback.add_argument('--text-file', type=Path, required=True)
    args = parser.parse_args()
    client = configured()
    if client is None:
        raise ValueError('工作台未配置 DSH 桌面通道')
    import model_registry as registry
    run = registry.task_dir(args.task_id)
    task = registry.read_task(run) if (run / 'task.json').is_file() else {}
    attempts = task.get('quota_fallback_attempts') or []
    desktop_id = task.get('desktop_attempt_id') or args.task_id
    if args.attempt is not None:
        if not 1 <= args.attempt <= len(attempts) + 1:
            raise ValueError('本任务还没有该次模型尝试')
        if args.attempt <= len(attempts):
            desktop_id = attempts[args.attempt - 1]['desktop_attempt_id']
    if args.action == 'feedback':
        text = args.text_file.read_text(encoding='utf-8')
        import feedback_receipt
        receipt = feedback_receipt.build(
            args.task_id, desktop_id, args.turn, args.request_id, text,
            state=feedback_receipt.DELIVERED_UNCONFIRMED)
        try:
            data = client.feedback(desktop_id, args.turn, args.request_id, text)
        except DesktopExecutorError as error:
            # A timeout cannot prove the message was refused, so the receipt is
            # stored as delivered-but-unconfirmed instead of dropped.
            feedback_receipt.record(run, receipt)
            raise
        # The bridge confirms acceptance explicitly; only then is delivery
        # certain.  A reply that lacks the flag stays unconfirmed.
        accepted = isinstance(data, dict) and data.get('accepted') is True
        if accepted and data.get('requestId') in (None, args.request_id) \
                and data.get('turn') in (None, args.turn):
            receipt['state'] = feedback_receipt.DELIVERED
        feedback_receipt.record(run, receipt)
        print(json.dumps(data, ensure_ascii=False), flush=True)
        return
    if args.action == 'detail':
        chunks = bytearray()
        offset = 0
        while offset is not None:
            data = client.event_detail(desktop_id, args.event_cursor, offset)
            chunks.extend(base64.b64decode(data['chunk'], validate=True))
            offset = data['nextOffset']
            if offset is not None and offset != len(chunks):
                raise ValueError('DSH 工具事件分页不连续')
        print(chunks.decode('utf-8'), flush=True)
        return
    previous = None
    # Watching is read-only, so a transport fault never loses work: the same
    # taskId is polled again with a growing backoff.  Only a cancelled task or
    # an exhausted --max-wait ends the watch.  This is what keeps the main brain
    # attached across a 502 instead of treating it as a task failure.
    failures = 0
    started = time.monotonic()
    while True:
        try:
            data = client.events(desktop_id, args.event_cursor, args.text_cursor)
        except DesktopExecutorError as error:
            # --once is a single probe: report the fault to the caller instead of
            # pretending a reconnect happened.
            if args.once:
                raise
            failures += 1
            if args.max_wait and time.monotonic() - started >= args.max_wait:
                raise
            delay = min(RECONNECT_BASE_SECONDS * (2 ** (failures - 1)), RECONNECT_CAP_SECONDS)
            print(json.dumps({'type': 'reconnect', 'phase': 'disconnected',
                              'attempt': failures, 'delay': round(delay, 2),
                              'reason': str(error)[:200]}, ensure_ascii=False), flush=True)
            time.sleep(delay)
            continue
        if failures:
            print(json.dumps({'type': 'reconnect', 'phase': 'recovered',
                              'attempt': failures}, ensure_ascii=False), flush=True)
            failures = 0
        if args.once or data['events'] or data['chunks'] or data['phase'] != previous:
            print(json.dumps(data, ensure_ascii=False), flush=True)
        if args.once or (data['phase'] in {'ended', 'rejected'} and not data['hasMore']):
            return
        args.event_cursor, args.text_cursor = data['eventCursor'], data['textCursor']
        previous = data['phase']
        if not data['hasMore']:
            time.sleep(.25)


if __name__ == '__main__':
    try:
        main()
    except (DesktopExecutorError, ValueError, OSError) as error:
        sys.exit(str(error))
