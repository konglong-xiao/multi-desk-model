"""Report the installed TRAE CLI and its last checked login status."""
import os
from pathlib import Path
import subprocess
import threading

cli_setting = os.environ.get('MODEL_DESK_TRAE_CLI')
CLI = Path(cli_setting) if cli_setting else None
_lock = threading.Lock()
_last = None


def snapshot(refresh=False):
    global _last
    if CLI is None or not CLI.is_absolute() or not CLI.is_file():
        return {'installed': False}
    with _lock:
        if _last is None or refresh:
            try:
                result = subprocess.run([str(CLI), 'login', 'status'], stdin=subprocess.DEVNULL,
                                        capture_output=True, text=True, encoding='utf-8', errors='replace',
                                        cwd=str(CLI.parent), timeout=6,
                                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                response = (result.stdout + result.stderr).casefold()
                if result.returncode == 0:
                    _last = 'logged_in'
                elif 'not logged in' in response or 'not authenticated' in response or '未登录' in response:
                    _last = 'logged_out'
                else:
                    _last = 'unknown'
            except (OSError, subprocess.TimeoutExpired):
                _last = 'unknown'
        return {'installed': True, 'login': _last, 'dispatch_ready': False}
