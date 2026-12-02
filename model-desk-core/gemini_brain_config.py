"""Generate one project-scoped Gemini CLI MCP entry for the Model Desk main brain.

This helper is the documented, repeatable launcher for the third brain host.  It
does exactly two things and nothing else:

1. ``build_settings`` validates explicitly supplied absolute paths and returns a
   JSON-ready Gemini CLI ``settings.json`` payload whose single ``mcpServers``
   entry starts the *existing* host-neutral brain MCP over stdio.
2. ``generate`` exclusively creates the one output file the caller names.

It never writes ``~/.gemini``, never edits an existing ``.gemini/settings.json``,
never starts the workbench, never calls a model and never dispatches a task.
Importing the module performs no I/O at all.

Identity contract (matches ``brain_context``): the generated entry pins an
explicit ``--project`` and an explicit ``--session-binding user_bound`` with a
``--session-id``.  That keeps two different Gemini chats in the same project
from silently sharing one responsibility binding.  It is a declared user
binding, never ``host_verified``: Gemini CLI has no proven native session
handshake here, so the launcher must not claim one.

Official basis:
  * https://github.com/google-gemini/gemini-cli/blob/main/docs/tools/mcp-server.md
  * https://github.com/google-gemini/gemini-cli/blob/main/docs/reference/configuration.md

Both documents agree on the shape used below: ``mcpServers.<name>`` accepts
``command``, ``args``, ``cwd``, ``timeout``, ``trust``, ``includeTools`` and
``excludeTools``; ``trust`` defaults to ``false``, which keeps Gemini CLI's
normal per-tool confirmation prompt.  This generator deliberately leaves
``trust`` false and never emits ``--yolo`` or ``--approval-mode``.

Placement: the default output is the trusted project's own
``.gemini/settings.json``.  A real ``gemini mcp list`` on a temporary trusted
project reported the entry as Connected, while the same project before folder
trust reported it as Disabled, so project scope is the documented default here.
``--merge`` updates only ``mcpServers.<name>`` in an existing file and preserves
every other key.  The system-level override
(``GEMINI_CLI_SYSTEM_SETTINGS_PATH``) is still described as an option, but it is
not the default: in one isolated Windows environment Gemini CLI skipped that file
after a directory ACL check timed out.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

SCHEMA = 1

# A hyphen-only alias: Gemini CLI's policy engine splits the fully qualified tool
# name (``mcp_<alias>_<tool>``) on the first underscore, so an underscore in the
# alias can make policy matching fail silently.
DEFAULT_SERVER_NAME = "model-desk-brain"
SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,30}[A-Za-z0-9]$")
OWNER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,63}$")
SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,127}$")

DEFAULT_PANEL_URL = "http://127.0.0.1:8765"
DEFAULT_OWNER_PREFIX = "gemini"
DEFAULT_TIMEOUT_MS = 600_000
MIN_TIMEOUT_MS = 1_000
MAX_TIMEOUT_MS = 3_600_000

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
FORBIDDEN_COMPONENTS = {".model-desk"}

# The brain MCP tool surface is fixed.  Listing it as an include allowlist means
# a future server-side addition cannot silently become model-visible here.
BRAIN_TOOLS = (
    "brain_connect",
    "brain_preflight",
    "brain_describe",
    "brain_candidates",
    "brain_route_preview",
    "brain_dispatch",
    "brain_status",
    "brain_request_status",
    "brain_project_map",
    "brain_delivery",
    "brain_review",
    "brain_rework",
    "brain_integrate",
    "brain_accept_integration",
    "brain_finalize",
    "brain_reconcile_integration",
    "brain_plan",
)


class ConfigError(ValueError):
    """A user-facing configuration error; no secret or account data is involved."""


def _absolute_file(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{label} 需要是显式绝对路径")
    text = value.strip()
    if "\x00" in text or not os.path.isabs(text):
        raise ConfigError(f"{label} 需要是显式绝对路径")
    path = Path(text)
    if not path.is_file():
        raise ConfigError(f"{label} 指向的文件不存在")
    return str(path)


def _absolute_dir(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{label} 需要是显式绝对路径")
    text = value.strip()
    if "\x00" in text or not os.path.isabs(text):
        raise ConfigError(f"{label} 需要是显式绝对路径")
    path = Path(text)
    if not path.is_dir():
        raise ConfigError(f"{label} 指向的目录不存在")
    if any(part.lower() in FORBIDDEN_COMPONENTS for part in path.parts):
        raise ConfigError(f"{label} 不能是工作台记录目录 .model-desk 或其子目录")
    return str(path.resolve())


def _panel_url(value):
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("panelUrl 需要是本机回环 HTTP 地址")
    text = value.strip()
    parsed = urlsplit(text)
    if parsed.scheme != "http":
        raise ConfigError("panelUrl 只允许 http:// 回环地址")
    if parsed.username or parsed.password:
        raise ConfigError("panelUrl 不能包含账号或密码")
    try:
        host = (parsed.hostname or "").strip("[]").lower()
        port = parsed.port
    except ValueError:
        raise ConfigError("panelUrl 格式不正确") from None
    if host not in LOOPBACK_HOSTS:
        raise ConfigError("panelUrl 只允许 127.0.0.1 / localhost / ::1")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ConfigError("panelUrl 只能是不带路径、查询或片段的回环源")
    if port is not None and not 1 <= port <= 65535:
        raise ConfigError("panelUrl 端口不正确")
    origin_host = f"[{host}]" if ":" in host else host
    return f"http://{origin_host}" + (f":{port}" if port is not None else "")


def _bounded_int(value, fallback, minimum, maximum, label):
    if value is None:
        return fallback
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ConfigError(f"{label} 需要是 {minimum} 到 {maximum} 之间的整数")
    return value


def derive_session_id(native_session_id):
    """Stable, project-independent responsibility label for one Gemini chat.

    The value is derived, not verified: Gemini CLI supplies no proven native
    session identifier to an MCP stdio server, so the user names the chat
    explicitly and this only normalises that name into a stable id.  Two
    different names never collapse into one binding.
    """
    if not isinstance(native_session_id, str) or not native_session_id.strip():
        raise ConfigError("session 需要一个显式的聊天标识，避免不同聊天共用同一责任身份")
    text = native_session_id.strip()
    if len(text) > 128 or any(ch in text for ch in "\x00\r\n"):
        raise ConfigError("session 标识格式不正确")
    if SESSION_RE.fullmatch(text) and text.lower() == text:
        # Already a clean lowercase id; keep it readable and reproducible.
        return text
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]
    return f"gemini-{digest}"


def build_launch_args(*, project, python, brain_mcp_server, owner, session_id,
                      panel_url=DEFAULT_PANEL_URL, launcher="gemini-cli"):
    """Return the exact stdio argv the Gemini CLI MCP entry will run.

    Every identity-bearing value is a flag.  No tool argument can override them,
    because ``brain_mcp_server`` freezes them at launch time.
    """
    if not isinstance(owner, str) or not OWNER_RE.fullmatch(owner):
        raise ConfigError("owner 需要是 1 到 64 位字母、数字、下划线、点、冒号、@、+ 或短横线")
    if not isinstance(session_id, str) or not SESSION_RE.fullmatch(session_id):
        raise ConfigError("sessionId 格式不正确")
    if not isinstance(launcher, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,63}", launcher):
        raise ConfigError("launcher 标识格式不正确")
    return [
        _absolute_file(python, "python"),
        _absolute_file(brain_mcp_server, "brainMcpServer"),
        "--project", _absolute_dir(project, "project"),
        "--host", "gemini-cli",
        "--owner", owner,
        "--role", "brain",
        # Declared user binding, not host_verified: no native handshake exists.
        "--session-binding", "user_bound",
        "--session-id", session_id,
        "--launcher", launcher,
        "--panel-url", _panel_url(panel_url),
    ]


def build_settings(*, project, python, brain_mcp_server, owner, session,
                   panel_url=DEFAULT_PANEL_URL, server_name=DEFAULT_SERVER_NAME,
                   timeout_ms=None, include_tools=BRAIN_TOOLS):
    """Return a JSON-ready Gemini CLI ``settings.json`` payload.

    Only ``mcpServers`` is emitted.  The caller decides where the file lives; this
    function never reads or merges an existing settings file.
    """
    if not isinstance(server_name, str) or not SERVER_NAME_RE.fullmatch(server_name):
        raise ConfigError("serverName 需要是 2 到 32 位字母、数字或短横线，且不能用下划线")
    session_id = derive_session_id(session)
    args = build_launch_args(project=project, python=python, brain_mcp_server=brain_mcp_server,
                             owner=owner, session_id=session_id, panel_url=panel_url)
    tools = list(include_tools or BRAIN_TOOLS)
    for name in tools:
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name):
            raise ConfigError("includeTools 只能包含 brain_* 工具名")
    entry = {
        "command": args[0],
        "args": args[1:],
        # Gemini CLI uses this as the MCP child's working directory.  It is the
        # explicit project, never the CLI's own cwd or a "recent project".
        "cwd": _absolute_dir(project, "project"),
        "timeout": _bounded_int(timeout_ms, DEFAULT_TIMEOUT_MS, MIN_TIMEOUT_MS,
                                MAX_TIMEOUT_MS, "timeout"),
        # Deliberately false: the normal per-tool confirmation prompt is kept.
        "trust": False,
        "includeTools": tools,
    }
    return {
        "mcpServers": {server_name: entry},
    }


def _output_path(value, *, merge=False, create_parent=False, project=None):
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("output 需要是显式绝对路径")
    text = value.strip()
    if "\x00" in text or not os.path.isabs(text):
        raise ConfigError("output 需要是显式绝对路径")
    path = Path(text)
    if any(part.lower() in FORBIDDEN_COMPONENTS for part in path.parts):
        raise ConfigError("output 不能位于工作台记录目录 .model-desk 中")
    parent = path.parent
    if create_parent and project is not None:
        # Only the documented default location (``<project>/.gemini``) is created
        # implicitly.  It must be the project's own direct child, so a symlinked
        # or redirected ``.gemini`` cannot move the write outside the project.
        resolved_project = Path(_absolute_dir(project, "project"))
        if parent.name != ".gemini":
            raise ConfigError("output 的父目录必须已经存在")
        if parent.exists() and not parent.is_dir():
            raise ConfigError("输出父路径存在但不是目录：" + str(parent))
        if parent.resolve().parent != resolved_project:
            raise ConfigError("默认输出目录必须直接位于项目根目录下")
        if not parent.is_dir():
            os.makedirs(parent, mode=0o700)
    if not parent.is_dir():
        raise ConfigError("output 的父目录必须已经存在")
    if any(part.lower() in FORBIDDEN_COMPONENTS for part in parent.resolve(strict=True).parts):
        raise ConfigError("output 不能通过链接写入工作台记录目录 .model-desk")
    if not merge and path.exists():
        raise FileExistsError(f"输出已存在，拒绝覆盖：{path}")
    return path


def merge_settings(existing, payload, *, server_name):
    """Return ``existing`` with only ``mcpServers.<server_name>`` replaced.

    Every other key, and every other server entry, is preserved byte-for-byte at
    the value level.  A file whose ``mcpServers`` is not an object is refused
    rather than guessed at, so a malformed user configuration is never rewritten.
    """
    if not isinstance(existing, dict):
        raise ConfigError("已有 settings 文件不是 JSON 对象，拒绝合并")
    current = existing.get("mcpServers")
    if current is not None and not isinstance(current, dict):
        raise ConfigError("已有 settings 的 mcpServers 不是对象，拒绝合并")
    merged = dict(existing)
    servers = dict(current or {})
    previous = servers.get(server_name)
    if previous is not None and not isinstance(previous, dict):
        raise ConfigError(f"已有 mcpServers.{server_name} 不是对象，拒绝覆盖")
    servers[server_name] = payload["mcpServers"][server_name]
    merged["mcpServers"] = servers
    return merged


def _write_atomic(path, data):
    """Write ``data`` next to ``path`` then replace it in one rename."""
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def generate(*, output, project, python, brain_mcp_server, owner, session,
             panel_url=DEFAULT_PANEL_URL, server_name=DEFAULT_SERVER_NAME,
             timeout_ms=None, merge=False, create_parent=False):
    """Validate inputs and create or merge ``output``; nothing else is written."""
    payload = build_settings(project=project, python=python, brain_mcp_server=brain_mcp_server,
                             owner=owner, session=session, panel_url=panel_url,
                             server_name=server_name, timeout_ms=timeout_ms)
    path = _output_path(output, merge=merge, create_parent=create_parent, project=project)
    if merge and path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ConfigError("已有 settings 文件无法解析，拒绝合并：" + type(error).__name__) from None
        # Validate and merge first: only a confirmed JSON object may be counted.
        payload = merge_settings(existing, payload, server_name=server_name)
        preserved = sorted(set(existing) - {"mcpServers"})
        _write_atomic(path, (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        size = path.stat().st_size
        return {
            "ok": True,
            "output": str(path),
            "bytes": size,
            "schema": SCHEMA,
            "serverName": server_name,
            "sessionId": derive_session_id(session),
            "sessionBinding": "user_bound",
            "hostVerified": False,
            "merged": True,
            "preservedKeys": preserved,
            "next": ("已只更新该文件的 mcpServers 条目，其他设置保持原样；"
                     "在 Gemini CLI 中打开这个可信项目即可发现主脑工具，默认保留逐工具确认。"),
        }
    data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    descriptor = None
    created = False
    try:
        descriptor = os.open(path, flags, 0o600)
        created = True
        with os.fdopen(descriptor, "wb") as stream:
            descriptor = None
            stream.write(data)
    except FileExistsError:
        raise
    except Exception:
        # Never leave a half-written output; only unlink the path this call made.
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass
        if created:
            try:
                path.unlink()
            except OSError:
                pass
        raise
    return {
        "ok": True,
        "output": str(path),
        "bytes": len(data),
        "schema": SCHEMA,
        "serverName": server_name,
        "sessionId": derive_session_id(session),
        "sessionBinding": "user_bound",
        "hostVerified": False,
        "merged": False,
        "next": ("默认输出应放在可信项目的 .gemini/settings.json；在 Gemini CLI 中打开该项目后，"
                 "用 /mcp 或 gemini mcp list 确认 model-desk-brain 已连接。"
                 "默认保留逐工具确认；本工具没有修改任何已有 Gemini 配置。"),
    }


def default_output(project):
    """The trusted project's own ``.gemini/settings.json``.

    This is the documented default placement: a real ``gemini mcp list`` reported
    the entry Connected there once the folder was trusted.
    """
    return str(Path(_absolute_dir(project, "project")) / ".gemini" / "settings.json")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="生成 Gemini CLI 项目主脑 MCP 入口；默认写可信项目的 .gemini/settings.json，"
                    "不改其他已有 Gemini 配置。")
    parser.add_argument("--project", required=True, help="显式项目绝对目录（同时是可信项目范围）")
    parser.add_argument("--python", required=True, help="显式 Python 解释器绝对路径")
    parser.add_argument("--brain-mcp-server", required=True, help="显式 brain_mcp_server.py 绝对路径")
    parser.add_argument("--owner", required=True, help="不可变主脑拥有者标识，例如 gemini-main")
    parser.add_argument("--session", required=True, help="显式聊天标签；不同聊天必须使用不同值")
    parser.add_argument("--output", default=None,
                        help="输出路径；默认 <project>/.gemini/settings.json")
    parser.add_argument("--merge", action="store_true",
                        help="只更新已有文件中的 mcpServers 条目并保留其他设置")
    parser.add_argument("--panel-url", default=DEFAULT_PANEL_URL, help="已运行工作台的回环 HTTP origin")
    parser.add_argument("--server-name", default=DEFAULT_SERVER_NAME, help="Gemini CLI mcpServers 别名")
    parser.add_argument("--timeout-ms", type=int, default=DEFAULT_TIMEOUT_MS, help="MCP 单次请求超时（毫秒）")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    try:
        explicit = args.output is not None
        output = args.output or default_output(args.project)
        result = generate(output=output, project=args.project, python=args.python,
                          brain_mcp_server=args.brain_mcp_server, owner=args.owner,
                          session=args.session, panel_url=args.panel_url,
                          server_name=args.server_name, timeout_ms=args.timeout_ms,
                          merge=args.merge,
                          # Only the documented default location may be created;
                          # an explicit --output keeps the caller responsible.
                          create_parent=not explicit)
    except FileExistsError as error:
        print(str(error), file=sys.stderr)
        print("已有该文件时请显式加 --merge：只更新 mcpServers 条目并保留其他设置。", file=sys.stderr)
        return 3
    except (ConfigError, OSError) as error:
        print("Gemini 主脑入口配置无效：" + str(error), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
