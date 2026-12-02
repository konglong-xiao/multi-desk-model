"""Open Model Desk in a standalone Windows WebView2 window."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import sys
import threading
import time
from urllib.parse import urlencode

import webview

INSTALL = Path(__file__).resolve().parents[2]
WORKER = INSTALL / "model-desk-core"
TITLE = "多 Agent 协作工作台"
STATE = WORKER / "agent-runtime/state/desktop"
sys.path.insert(0, str(WORKER))

import panel_startup
from powershell_runtime import find_pwsh


def ensure_backend(base_url):
    return panel_startup.ensure(
        INSTALL,
        threading.Lock(),
        lambda timeout: panel_startup.workspace(base_url, timeout),
        lambda timeout: panel_startup.launch(
            INSTALL, find_pwsh(), INSTALL / "打开模型工作台.ps1", base_url, timeout
        ),
    )


class DesktopActions:
    def __init__(self, base_url):
        self._base_url = base_url
        self._window = None
        self._lock = threading.Lock()

    def _check_window(self):
        url = self._window.get_current_url()
        if not url or url.split("?", 1)[0] != self._base_url + "/":
            raise ValueError("仅允许工作台页面调用桌面操作")

    def choose_project(self, initial):
        self._check_window()
        with self._lock:
            selected = self._window.create_file_dialog(
                webview.FileDialog.FOLDER, directory=initial or "", allow_multiple=False
            )
        return selected[0] if selected else None

    def start_after_shutdown(self):
        self._check_window()
        with self._lock:
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                found = panel_startup.workspace(self._base_url)
                if found is None:
                    ensure_backend(self._base_url)
                    return True
                if not panel_startup.same_workspace(found, INSTALL):
                    raise ValueError("端口属于另一份工作台，未替换后台")
                time.sleep(0.15)
        raise ValueError("原后台尚未退出，请稍后重试")


class TrayIcon:
    """Notification-area icon on the window's own native WinForms form.

    Everything here runs on pywebview's STA UI thread: `attach()` is called from
    the `before_show` event, and the notify-icon and form callbacks are delivered
    by the same WinForms message loop that already drives the WebView2 window.
    No extra message pump, thread or Win32 bridge is involved.

    Closing the window hides it; only an explicit request (the tray menu's
    "退出界面") lets the form close for real. Logoff, shutdown and forced process
    termination come in as different `CloseReason` values and are never blocked.
    """

    def __init__(self, window, title=TITLE):
        self.window = window
        self.title = title
        self._form = None
        self._notify = None
        self._menu = None
        self._winforms = None
        self._quitting = False

    # -- lifecycle ------------------------------------------------------- #

    def attach(self):
        """Create the icon; called on the UI thread before the window is shown."""
        import clr

        clr.AddReference("System.Windows.Forms")
        clr.AddReference("System.Drawing")
        import System.Drawing as SystemDrawing
        import System.Windows.Forms as WinForms

        self._winforms = WinForms
        form = self.window.native
        if form is None:
            raise RuntimeError("原生窗口尚未就绪")
        icon = form.Icon
        if icon is None:
            icon = SystemDrawing.SystemIcons.Application

        menu = WinForms.ContextMenuStrip()
        open_item = WinForms.ToolStripMenuItem("打开工作台")
        quit_item = WinForms.ToolStripMenuItem("退出界面")
        open_item.Click += self._on_open_click
        quit_item.Click += self._on_quit_click
        menu.Items.Add(open_item)
        menu.Items.Add(WinForms.ToolStripSeparator())
        menu.Items.Add(quit_item)

        notify = WinForms.NotifyIcon()
        notify.Icon = icon
        notify.Text = self.title
        notify.ContextMenuStrip = menu
        notify.MouseUp += self._on_mouse_up

        form.FormClosing += self._on_form_closing
        form.FormClosed += self._on_form_closed

        self._form = form
        self._menu = menu
        self._notify = notify
        notify.Visible = True

    def dispose(self):
        """Remove the icon; safe to call more than once."""
        notify, self._notify = self._notify, None
        menu, self._menu = self._menu, None
        if notify is not None:
            notify.Visible = False
            notify.Dispose()
        if menu is not None:
            menu.Dispose()

    # -- commands -------------------------------------------------------- #

    def show(self):
        """Bring back the same form: page, WebView2 and process were kept alive."""
        form = self._form
        if form is None:
            return
        if form.WindowState == self._winforms.FormWindowState.Minimized:
            form.WindowState = self._winforms.FormWindowState.Normal
        form.Show()
        form.Activate()

    def quit(self):
        """Close the front-end for real; the backend controller is untouched."""
        if self._quitting:
            return
        self._quitting = True
        try:
            self._form.Close()
        finally:
            self._quitting = False

    # -- native callbacks ------------------------------------------------ #

    def _on_mouse_up(self, sender, args):
        if args.Button == self._winforms.MouseButtons.Left:
            self.show()

    def _on_open_click(self, sender, args):
        self.show()

    def _on_quit_click(self, sender, args):
        self.quit()

    def _on_form_closing(self, sender, args):
        if self._quitting:
            return  # explicit exit: let the form close
        if (args.CloseReason == self._winforms.CloseReason.UserClosing
                and self._notify is not None and self._notify.Visible):
            # X button / Alt+F4 only: keep the window and its page state.
            args.Cancel = True
            self._form.Hide()

    def _on_form_closed(self, sender, args):
        self.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=INSTALL, help="要打开的本地项目目录")
    parser.add_argument("--port", type=int, default=8765, metavar="PORT")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("端口必须介于 1 和 65535")
    project = args.project.resolve()
    if not project.is_dir():
        parser.error("项目目录不存在")
    base_url = f"http://127.0.0.1:{args.port}"
    ensure_backend(base_url)
    STATE.mkdir(parents=True, exist_ok=True)
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ModelDesk.Standalone")
    actions = DesktopActions(base_url)
    window = webview.create_window(
        TITLE,
        base_url + "/?" + urlencode({"project": str(project)}),
        width=1280,
        height=850,
        min_size=(900, 600),
        text_select=True,
        js_api=actions,
    )
    actions._window = window

    def loaded():
        details = window.evaluate_js(
            "({ready: document.readyState, buttons: document.querySelectorAll('button').length, "
            "origin: location.origin})"
        )
        (STATE / "loaded.json").write_text(
            json.dumps({"pid": os.getpid(), "window": TITLE, **details}, ensure_ascii=False),
            encoding="utf-8",
        )

    tray = TrayIcon(window, TITLE)
    window.events.before_show += tray.attach
    window.events.loaded += loaded
    try:
        webview.start(gui="edgechromium", private_mode=False, storage_path=str(STATE / "profile"))
    finally:
        tray.dispose()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        ctypes.windll.user32.MessageBoxW(None, str(error), TITLE, 0x10)
        raise
