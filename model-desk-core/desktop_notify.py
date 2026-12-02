"""Codex completion adapter with in-chat delivery disabled."""
from __future__ import annotations

import os
import subprocess
import sys
import uuid


class NotificationError(ValueError):
    pass


def _push_disabled():
    return NotificationError(
        '工作台已关闭向 Codex 会话推送完成回执。请在工作台查看，或按原任务编号主动等待。'
    )


def hidden_options():
    if os.name != 'nt':
        return {}
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
    return {'creationflags': subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
            'startupinfo': startup}


def child_environment():
    allowed = {'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'CODEX_THREAD_ID', 'CODEX_APP_TOOLS_PIPE_PATH'}
    result = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    result['PYTHONIOENCODING'] = 'utf-8'
    return result


def calling_thread():
    identity = os.environ.get('CODEX_THREAD_ID', '')
    try:
        uuid.UUID(identity)
    except (ValueError, AttributeError):
        raise NotificationError('当前桌面聊天身份不可用，未启用后台通知') from None
    if not os.environ.get('CODEX_APP_TOOLS_PIPE_PATH'):
        raise NotificationError('当前宿主未提供通知入口，未启用后台通知')
    return identity


def read_current():
    # Completion preflight must fail before a subscription or dispatch is created.
    raise _push_disabled()


def send_current(identity, prompt, call_id):
    raise _push_disabled()


if __name__ == '__main__':
    # An older watcher can still launch this file using the former --child send
    # protocol. Refuse it before opening a host connection or consuming its input.
    print(str(_push_disabled()), file=sys.stderr)
    raise SystemExit(1)
