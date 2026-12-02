#!/usr/bin/env node
// Launcher for the Model Desk main brain inside Antigravity.
//
// Antigravity starts this file from a ``mcpServers.<name>`` entry.  This wrapper
// turns that entry into the *same* host-neutral brain MCP the Codex/DSH/Gemini
// hosts use, so every host shares one brain core instead of a fork.
//
// Two launch situations are supported, and they need different configuration:
//
//  1. Installed as an Antigravity plugin (``agy plugin install``): the plugin may
//     live outside the workbench, and Antigravity expands ${PLUGIN_ROOT} /
//     ${PLUGIN_DATA} only inside the plugin's own mcp_config.json.  The workbench
//     therefore has to be named explicitly with MODEL_DESK_WORKBENCH_ROOT.
//  2. A project-level ``.agents/mcp_config.json``: that file is plain JSON with no
//     plugin variables, so the entry must carry absolute paths and explicit
//     project/conversation values (install.mjs writes exactly that).
//
// Identity honesty: Antigravity gives an MCP server no verifiable native session
// id.  A conversation label must be supplied by the launch configuration; this
// launcher refuses to invent one, because one host process can serve several
// chats and a guessed label would merge two责任会话 into one owner.  The binding
// is a declared ``user_bound`` identity, never ``host_verified``.
//
// No secret is read, written or logged here; the workbench issues its own
// connection capability.
import { spawn } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import path from 'node:path';
import process from 'node:process';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const DEFAULT_PANEL_URL = 'http://127.0.0.1:8765';
const SERVER_RELATIVE = path.join('model-desk-core', 'brain_mcp_server.py');

function fail(message) {
  // A launcher refusal is user-facing and never echoes a credential.
  process.stderr.write('模型工作台主脑启动失败：' + message + '\n');
  process.exit(2);
}

function firstSet(...values) {
  for (const value of values) {
    if (typeof value === 'string' && value.trim()) return value.trim();
  }
  return '';
}

function looksLikeWorkbench(root) {
  return Boolean(root) && existsSync(path.join(root, SERVER_RELATIVE));
}

// The workbench installation.  An explicit root always wins, because an
// installed plugin may sit outside the repository.  The only fallback is this
// file's own repository, and it is validated rather than assumed.
function workbenchRoot() {
  const declared = firstSet(process.env.MODEL_DESK_WORKBENCH_ROOT);
  if (declared) {
    if (!path.isAbsolute(declared)) fail('MODEL_DESK_WORKBENCH_ROOT 必须是绝对路径。');
    const resolved = path.resolve(declared);
    if (!looksLikeWorkbench(resolved)) {
      fail('MODEL_DESK_WORKBENCH_ROOT 指向的目录里没有 ' + SERVER_RELATIVE + '。');
    }
    return resolved;
  }
  let current = path.resolve(HERE);
  for (let depth = 0; depth < 8; depth += 1) {
    if (looksLikeWorkbench(current)) return current;
    const parent = path.dirname(current);
    if (parent === current) break;
    current = parent;
  }
  fail('找不到工作台安装。请设置 MODEL_DESK_WORKBENCH_ROOT 指向工作台目录'
    + '（插件安装后可能与工作台仓库不同目录）。');
}

// One Python that can import the mcp package.  Explicit override first, then the
// workbench's own environment, then PATH — never a hard-coded machine path.
function pythonFor(root) {
  const override = firstSet(process.env.MODEL_DESK_PYTHON);
  if (override) {
    if (!path.isAbsolute(override)) return override; // resolved through PATH
    if (existsSync(override)) return override;
    fail('MODEL_DESK_PYTHON 指向的文件不存在。');
  }
  const candidates = process.platform === 'win32'
    ? [path.join(root, 'model-desk-core', 'venv', 'Scripts', 'python.exe'),
       path.join(root, 'model-desk-core', 'venv', 'bin', 'python')]
    : [path.join(root, 'model-desk-core', 'venv', 'bin', 'python')];
  for (const candidate of candidates) {
    if (existsSync(candidate)) return candidate;
  }
  return process.platform === 'win32' ? 'python' : 'python3';
}

// A conversation label is required.  It is never derived from a process id or
// the working directory: one Antigravity host can serve several chats, so such a
// guess would give two different chats the same owner.  Refusing is the honest
// outcome, and the message says how to fix it.
function conversationLabel() {
  const declared = firstSet(
    process.env.MODEL_DESK_ANTIGRAVITY_CONVERSATION,
    process.env.MODEL_DESK_CONVERSATION_ID,
  );
  if (!declared) {
    fail('缺少本对话标识，拒绝启动：请在启动配置里设置 '
      + 'MODEL_DESK_ANTIGRAVITY_CONVERSATION（每个聊天一个稳定标识）。'
      + '不会用进程号或当前目录猜测，否则同一宿主的两个对话会共用一个责任人。');
  }
  if (declared.length > 128 || /[\u0000\r\n]/.test(declared)) {
    fail('对话标识格式不正确（最长 128 个字符，不能含换行）。');
  }
  return declared;
}

function stableOwner(label) {
  if (/^[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,63}$/.test(label)) return label;
  return 'antigravity-' + createHash('sha256').update(label).digest('hex').slice(0, 24);
}

function projectFor() {
  // The project must be explicit.  It is never inferred from the plugin install
  // directory or the launcher's own cwd.
  const declared = firstSet(process.env.MODEL_DESK_PROJECT);
  if (!declared) fail('缺少当前项目目录；请设置 MODEL_DESK_PROJECT 为当前项目的绝对路径。');
  if (!path.isAbsolute(declared)) fail('MODEL_DESK_PROJECT 必须是绝对路径。');
  const resolved = path.resolve(declared);
  if (!existsSync(resolved)) fail('MODEL_DESK_PROJECT 指向的目录不存在。');
  return resolved;
}

function panelUrl() {
  const value = firstSet(process.env.MODEL_DESK_PANEL_URL, DEFAULT_PANEL_URL);
  let parsed;
  try {
    parsed = new URL(value);
  } catch {
    fail('工作台地址格式不正确。');
  }
  if (parsed.protocol !== 'http:') fail('工作台地址只允许本机 http:// 回环地址。');
  if (!['127.0.0.1', 'localhost', '[::1]'].includes(parsed.hostname)) {
    fail('工作台地址只允许本机回环地址。');
  }
  if (parsed.pathname !== '/' || parsed.search || parsed.hash) {
    fail('工作台地址只能是不带路径、查询或片段的回环源。');
  }
  return parsed.origin;
}

export function plan(env = process.env) {
  const saved = process.env;
  // ``plan`` is used by the offline self-check with a synthetic environment.
  if (env !== saved) process.env = env;
  try {
    const root = workbenchRoot();
    const project = projectFor();
    const label = conversationLabel();
    const argv = [
      path.join(root, SERVER_RELATIVE),
      '--project', project,
      '--host', 'antigravity',
      '--owner', stableOwner(label),
      '--role', 'brain',
      '--session-binding', 'user_bound',
      '--session-id', label,
      '--launcher', 'antigravity-plugin',
      '--panel-url', panelUrl(),
    ];
    return { root, project, label, argv, python: pythonFor(root) };
  } finally {
    process.env = saved;
  }
}

function main() {
  const launch = plan();
  // Offline self-check: print the resolved plan without starting the server.
  if (process.argv.includes('--print-argv')) {
    process.stdout.write(JSON.stringify({ argv: launch.argv, python: launch.python }) + '\n');
    return;
  }
  const child = spawn(launch.python, launch.argv, {
    cwd: launch.project,
    stdio: 'inherit',
    env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
  });
  for (const signal of ['SIGINT', 'SIGTERM']) {
    process.on(signal, () => { try { child.kill(signal); } catch { /* already gone */ } });
  }
  child.on('error', (error) => fail('无法启动主脑 MCP：' + error.message));
  child.on('exit', (code, signal) => {
    process.exit(code === null ? (signal ? 1 : 0) : code);
  });
}

// Run only when invoked directly, so tests can import ``plan``.
if (process.argv[1] && path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url))) {
  main();
}
