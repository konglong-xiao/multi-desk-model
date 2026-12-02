"""Client for the authenticated Desktop-host session adapter."""

import http.client
import json
import os
from pathlib import Path
import re
import sys


class DesktopExecutorError(RuntimeError):
    """The desktop host refused a request or its result is unknown."""

    def __init__(self, operation, phase=None):
        self.phase = phase
        super().__init__(f'DSH 桌面派发 {operation} 未完成' + (f'（{phase}）' if phase else ''))


class DesktopExecutorClient:
    def __init__(self, port, token):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError('DSH 桌面通道端口无效')
        if not isinstance(token, str) or not re.fullmatch(r'[A-Fa-f0-9]{64}', token):
            raise ValueError('DSH 桌面通道认证令牌无效')
        self.port = port
        self._authorization = 'Bearer ' + token

    def _post(self, operation, data, *, timeout=15):
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=timeout)
        try:
            connection.request('POST', '/' + operation, json.dumps(data, ensure_ascii=False).encode('utf-8'),
                               {'Authorization': self._authorization, 'Content-Type': 'application/json'})
            response = connection.getresponse()
            payload = response.read(8 * 1024 * 1024 + 1)
            if len(payload) > 8 * 1024 * 1024:
                raise DesktopExecutorError(operation)
            result = json.loads(payload)
            if not isinstance(result, dict):
                raise DesktopExecutorError(operation)
            if response.status != (202 if operation == 'submit' else 200):
                raise DesktopExecutorError(operation, result.get('phase'))
            return result
        except (OSError, ValueError, http.client.HTTPException) as error:
            raise DesktopExecutorError(operation, 'unknown' if operation == 'submit' else None) from error
        finally:
            connection.close()

    def submit(self, request):
        result = self._post('submit', request)
        if (result.get('accepted') is not True or result.get('sessionId') != request['sessionId']
                or ('resumeFromTaskId' in request and result.get('resumed') is not True)):
            raise DesktopExecutorError('submit', 'unknown')
        return result

    def check(self, *, require_quota=False, require_resume=False):
        result = self._post('health', {})
        if result.get('protocol') != 1 or result.get('ready') is not True:
            raise DesktopExecutorError('health')
        if require_quota and result.get('quotaCode') is not True:
            raise ValueError('DSH 桌面桥接尚未加载额度候选支持；重开 DSH 后再派发')
        if require_resume and result.get('sameSessionFallback') is not True:
            raise ValueError('DSH 桌面桥接尚未加载原会话换模支持；旧会话不会另开重发')

    def trae_catalog(self):
        """Read the current account and model IDs from the authenticated bridge."""
        try:
            return self._post('trae-catalog', {}, timeout=1.5)
        except DesktopExecutorError:
            return {'ready': False}

    def status(self, task_id):
        return self._post('status', {'taskId': task_id})

    def events(self, task_id, event_cursor=0, text_cursor=0, want_text=True):
        """Read durable events (and reply text unless ``want_text`` is False).

        A background receipt watcher passes ``want_text=False`` so it only pages
        through the event list; the desktop bridge then echoes ``textCursor``
        unchanged and reports ``hasMore`` from event paging alone.
        """
        payload = {'taskId': task_id, 'eventCursor': event_cursor, 'textCursor': text_cursor}
        if want_text is not True:
            payload['wantText'] = False
        return self._post('events', payload)

    def event_detail(self, task_id, event_cursor, offset):
        return self._post('event-detail', {'taskId': task_id, 'eventCursor': event_cursor,
                                           'offset': offset})

    def feedback(self, task_id, turn, request_id, text):
        return self._post('feedback', {'taskId': task_id, 'turn': turn,
                                       'requestId': request_id, 'text': text})

    def cancel(self, task_id):
        result = self._post('cancel', {'taskId': task_id})
        if result.get('cancellationRequested') is not True:
            raise DesktopExecutorError('cancel')
        return result


def configured():
    """An explicitly configured desktop channel never falls back to ACP."""
    key = 'MODEL_DESK_DSH_DESKTOP_EXECUTOR_CONFIG'
    raw = os.environ.get(key)
    if not raw and sys.platform == 'win32':
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Environment') as env:
                raw = winreg.QueryValueEx(env, key)[0]
        except FileNotFoundError:
            pass
    if not raw:
        return None
    file = Path(raw)
    if not file.is_absolute():
        raise ValueError('DSH 桌面执行配置必须是本机绝对路径')
    value = json.loads(file.read_text(encoding='utf-8-sig'))
    if not isinstance(value, dict) or value.get('schema') != 1:
        raise ValueError('DSH 桌面执行配置无效')
    return DesktopExecutorClient(value.get('port'), value.get('token'))
