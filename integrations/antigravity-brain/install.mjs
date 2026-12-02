#!/usr/bin/env node
// Installer for the Antigravity brain plugin.
//
// It writes exactly one thing: the ``model-desk-brain`` MCP entry for this
// project, at the official project-level location ``.agents/mcp_config.json``.
// That file is plain JSON with no plugin variables, so the entry carries
// *absolute* launcher argv and explicit project/conversation env values.
//
// It never writes credentials, never edits another server's entry, never starts
// a service and never installs software.
//
// Usage:
//   node install.mjs --project <absolute project dir> --conversation <label>
//                    [--workbench-root <absolute dir>] [--panel-url URL]
//                    [--print] [--output <absolute file>]
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import process from 'node:process';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const DEFAULT_PANEL_URL = 'http://127.0.0.1:8765';
const SERVER_RELATIVE = path.join('model-desk-core', 'brain_mcp_server.py');

function fail(message) {
  process.stderr.write('安装失败：' + message + '\n');
  process.exit(2);
}

function parseArgs(argv) {
  const result = { print: false };
  for (let index = 0; index < argv.length; index += 1) {
    const token = argv[index];
    if (token === '--print') { result.print = true; continue; }
    if (!token.startsWith('--')) fail('未知参数：' + token);
    const value = argv[index + 1];
    if (typeof value !== 'string' || !value.trim()) fail(token + ' 需要一个值');
    result[token.slice(2).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = value.trim();
    index += 1;
  }
  return result;
}

function workbenchRoot(explicit) {
  const declared = explicit || process.env.MODEL_DESK_WORKBENCH_ROOT || HERE;
  if (!path.isAbsolute(declared)) fail('工作台目录必须是绝对路径');
  let current = path.resolve(declared);
  for (let depth = 0; depth < 8; depth += 1) {
    if (existsSync(path.join(current, SERVER_RELATIVE))) return current;
    if (explicit) break; // An explicit root is not searched upwards.
    const parent = path.dirname(current);
    if (parent === current) break;
    current = parent;
  }
  return fail('找不到工作台安装（缺少 ' + SERVER_RELATIVE + '）；请用 --workbench-root 指定。');
}

function panelUrl(value) {
  const raw = value || process.env.MODEL_DESK_PANEL_URL || DEFAULT_PANEL_URL;
  let parsed;
  try { parsed = new URL(raw); } catch { return fail('工作台地址格式不正确'); }
  if (parsed.protocol !== 'http:') return fail('工作台地址只允许本机 http:// 回环地址');
  if (!['127.0.0.1', 'localhost', '[::1]'].includes(parsed.hostname)) return fail('工作台地址只允许本机回环地址');
  if (parsed.pathname !== '/' || parsed.search || parsed.hash) return fail('工作台地址只能是不带路径、查询或片段的回环源');
  return parsed.origin;
}

// The project-level entry: absolute paths, explicit identity, no plugin
// variables.  ``launch.mjs`` is still used because it builds and starts the real
// brain MCP argv; only its configuration source differs.
function entry(root, project, conversation, url) {
  return {
    command: 'node',
    args: [path.join(HERE, 'launch.mjs')],
    env: {
      MODEL_DESK_WORKBENCH_ROOT: root,
      MODEL_DESK_PROJECT: project,
      MODEL_DESK_ANTIGRAVITY_CONVERSATION: conversation,
      MODEL_DESK_PANEL_URL: url,
    },
    cwd: project,
  };
}

function config(root, project, conversation, url) {
  return { mcpServers: { 'model-desk-brain': entry(root, project, conversation, url) } };
}

function merge(existing, payload, name) {
  if (!existing || typeof existing !== 'object' || Array.isArray(existing)) {
    fail('已有配置不是 JSON 对象，拒绝覆盖');
  }
  const servers = (existing.mcpServers && typeof existing.mcpServers === 'object'
    && !Array.isArray(existing.mcpServers)) ? { ...existing.mcpServers } : {};
  servers[name] = payload.mcpServers[name];
  return { ...existing, mcpServers: servers };
}

function main() {
  const args = parseArgs(process.argv.slice(2));
  if (!args.project) fail('需要 --project 指定当前项目绝对目录');
  if (!path.isAbsolute(args.project)) fail('--project 必须是绝对路径');
  if (!existsSync(args.project)) fail('--project 指向的目录不存在');
  if (!args.conversation) {
    fail('需要 --conversation 指定本对话的稳定标识；'
      + '不会用进程号或目录猜测，否则两个对话会共用一个责任人。');
  }
  const root = workbenchRoot(args.workbenchRoot);
  const url = panelUrl(args.panelUrl);
  const project = path.resolve(args.project);
  const payload = config(root, project, args.conversation, url);
  const text = JSON.stringify(payload, null, 2) + '\n';
  if (args.print) {
    process.stdout.write(text);
    return;
  }
  const target = args.output
    ? path.resolve(args.output)
    : path.join(project, '.agents', 'mcp_config.json');
  if (!path.isAbsolute(target)) fail('输出必须是绝对路径');
  const directory = path.dirname(target);
  if (!existsSync(directory)) {
    if (args.output) fail('输出目录不存在');
    mkdirSync(directory, { recursive: true });
  }
  if (existsSync(target)) {
    let existing;
    try {
      existing = JSON.parse(readFileSync(target, 'utf8'));
    } catch {
      return fail('已有配置不是有效 JSON，拒绝覆盖：' + target);
    }
    const merged = merge(existing, payload, 'model-desk-brain');
    writeFileSync(target, JSON.stringify(merged, null, 2) + '\n', 'utf8');
    process.stdout.write('已更新现有 MCP 配置中的 model-desk-brain 条目：' + target + '\n');
    return;
  }
  writeFileSync(target, text, 'utf8');
  process.stdout.write('已写入 ' + target + '\n');
}

main();
