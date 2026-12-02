'use strict';

const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const path = require('node:path');
const test = require('node:test');
const { createHash } = require('node:crypto');
const { startDesktopExecutor } = require('../../integrations/dsh-desktop-executor/executor-host.cjs');
const { mountPinnedWorkBuddy } = require('../../integrations/dsh-desktop-executor/workbuddy-account.cjs');

test('Python dispatch crosses loopback, uses its native session, and observes its own turn', async () => {
  const sessions = new Map();
  sessions.flush = async () => {};
  const agents = new Map();
  const routes = new Map();
  const cancelled = [];
  const feedback = [];
  let toolGuard;
  let streamListener;
  const llm = {
    registerAdapter([provider], adapter) {
      routes.set(provider, adapter);
      return () => routes.delete(provider);
    },
    async resolveCallConfig({ provider, model }) {
      assert.ok(routes.has(provider) || (provider === 'workbuddy4' && model === 'hy4flash-free'));
    },
  };
  const services = {
    sessions, agents, llm,
    permissionPresets: { names: ['workspace-write'], set: (session, mode) => { session.mode = mode; } },
    sandboxPolicy: { resolve: ({ session }) => ({ mode: session.mode, workspaceRoot: process.cwd() }) },
    tools: { guard(fn) { toolGuard = fn; return () => { toolGuard = null; }; } },
    workspaceRegistry: { create: async () => ({ id: 'workspace' }) },
    sessionController: {
      async rename({ sessionId }) { assert.ok(sessions.has(sessionId)); },
      async create({ sessionId, workspaceId, agentPreset }) {
        assert.equal(workspaceId, 'workspace');
        assert.ok(toolGuard);
        const events = [];
        const session = { id: sessionId, events, snapshotEvents: () => events };
        let selected;
        const agent = {
          id: sessionId, session, status: 'running',
          model: { select: value => { selected = value; }, current: () => selected },
          cancel: async () => { cancelled.push(sessionId); },
          inject(message) {
            feedback.push(message);
            events.push({ type: 'user/message', data: message });
          },
        };
        sessions.set(sessionId, session);
        agents.set(sessionId, agent);
        return { sessionId, agentPreset };
      },
      async prompt({ sessionId, requestId }, signal) {
        assert.ok(signal instanceof AbortSignal);
        const source = { kind: 'user', rpcId: requestId };
        const agent = agents.get(sessionId);
        assert.equal(toolGuard({ agent, name: 'write', arguments: {} }), 'blocked');
        assert.equal(toolGuard({ agent: { id: 'ordinary-desktop-chat' }, name: 'write' }), undefined);
        const { events } = agent.session;
        events.push({ type: 'turn/start', data: { turn: 1 } },
          { type: 'user/message', data: { source } });
        streamListener({ agent, frame: { type: 'start', turn: 1, step: 1, attemptId: 'fixture' } });
        streamListener({ agent, frame: { type: 'chunk', attemptId: 'fixture',
          chunk: { type: 'text-delta', text: 'visible before completion' } } });
        streamListener({ agent, frame: { type: 'chunk', turn: 1,
          chunk: { type: 'reasoning-delta', text: 'not an assistant reply' } } });
        events.push({ type: 'tool/call', data: { name: 'read', arguments: { path: 'fixture.txt' } } },
          { type: 'tool/result', data: { output: 'x'.repeat(70000) } });
        if (requestId === 'workbench-1') {
          events.push({ type: 'assistant/message', data: { message: { content: [{ type: 'text', text: 'fixture' }] } } },
            { type: 'turn/end', data: { turn: 1, reason: { kind: 'completed' } } });
        }
        return { accepted: true };
      },
    },
  };
  const token = 'a'.repeat(64);
  const ctx = { get: name => services[name], on(event, listener) {
    assert.equal(event, 'agent/assistant-stream');
    streamListener = listener;
    return () => { streamListener = null; };
  } };
  const host = await startDesktopExecutor(ctx, { token, port: 0 }, {
    PiAiAdapter: class { constructor(config) { assert.equal(config.profiles().size, 1); } },
    openAICompletionsApi: () => ({}),
    createGuard: () => name => name === 'write' ? 'blocked' : undefined,
    createUserMessage: message => message,
    async mountWorkBuddy(sessionId, selection) {
      assert.deepEqual(selection, { provider: 'workbuddy4', model: 'hy4flash-free', account: 'a'.repeat(16) });
      return { sessionId, provider: selection.provider, model: selection.model, dispose() {} };
    },
  });
  try {
    const script = [
      'from desktop_executor_client import DesktopExecutorClient, DesktopExecutorError',
      'import base64, json, sys',
      'client = DesktopExecutorClient(int(sys.argv[1]), "a" * 64)',
      'base = {"cwd": sys.argv[2], "agentPreset": "standard", "prompt": "offline",',
      '        "execution": {"sandboxMode": "workspace-write", "policy": {}, "relay": {"url": "http://127.0.0.1:8765/v1",',
      '          "token": "b" * 45, "model": "test", "contextWindow": 8192, "maxTokens": 1024}}}',
      'def submit(n): return client.submit(dict(base, taskId=f"workbench-{n}", sessionId=f"native-{n}"))',
      'assert submit(1)["accepted"]',
      'final = client.status("workbench-1")',
      'assert final["phase"] == "ended" and final["text"] == "fixture"',
      'assert final["guardDenial"]["tool"] == "write"',
      'assert submit(2)["accepted"] and client.status("workbench-2")["phase"] == "running"',
      'live = client.events("workbench-2")',
      'assert live["phase"] == "running" and live["turn"] == 1',
      'assert [x["text"] for x in live["chunks"]] == ["visible before completion"]',
      'assert [x["type"] for x in live["events"]] == ["tool/call", "tool/result"]',
      'tool_result = live["events"][1]',
      'assert tool_result["detailAvailable"]',
      'page = client.event_detail("workbench-2", tool_result["cursor"], 0)',
      'last = client.event_detail("workbench-2", tool_result["cursor"], page["nextOffset"])',
      'assert last["nextOffset"] is None',
      'assert json.loads(base64.b64decode(page["chunk"])+base64.b64decode(last["chunk"]))["output"] == "x" * 70000',
      'assert client.feedback("workbench-2", 1, "desk-feedback-test", "Read only")["accepted"]',
      'assert client.feedback("workbench-2", 1, "desk-feedback-test", "Read only")["accepted"]',
      'seen = client.events("workbench-2", live["eventCursor"], live["textCursor"])',
      'assert not seen["chunks"] and [x["type"] for x in seen["events"]] == ["feedback/consumed"]',
      'try: client.feedback("workbench-1", 1, "desk-feedback-late", "Too late")',
      'except DesktopExecutorError: pass',
      'else: raise AssertionError("late feedback reached a completed turn")',
      'assert client.cancel("workbench-2")["cancellationRequested"]',
      'native = dict(base["execution"])',
      'del native["relay"]',
      'native["nativeModel"] = {"provider":"workbuddy4","model":"hy4flash-free","account":"a"*16}',
      'assert client.submit(dict(base,taskId="native-task",sessionId="native-3",execution=native))["accepted"]',
      'assert client.cancel("native-task")["cancellationRequested"]',
      'try: DesktopExecutorClient(int(sys.argv[1]), "c" * 64).status("workbench-1")',
      'except DesktopExecutorError: pass',
      'else: raise AssertionError("request with wrong token was accepted")',
    ].join('\n');
    await new Promise((resolve, reject) => {
      const child = spawn(process.env.MODEL_DESK_TEST_PYTHON || 'python',
        ['-c', script, String(host.port), process.cwd()], {
          cwd: path.resolve(__dirname, '..'), stdio: ['ignore', 'inherit', 'inherit'],
        });
      child.on('error', reject);
      child.on('exit', code => code === 0 ? resolve() : reject(new Error(`Python exited ${code}`)));
    });
    assert.deepEqual(cancelled, ['native-2', 'native-3']);
    assert.equal(feedback.length, 1);
    assert.equal(routes.size, 1);
  } finally {
    await host.close();
  }
  assert.equal(routes.size, 0);
  assert.equal(toolGuard, null);
  assert.equal(streamListener, null);
});

test('WorkBuddy request pins account, enterprise and model across credential changes', async () => {
  const selected = { uid: 'first', enterpriseId: 'team' };
  const alternate = { uid: 'first', enterpriseId: 'other-team' };
  let active = selected;
  let resolved = selected;
  let shimOptions;
  const calls = [];
  const llm = {
    async resolveCallConfig(route) {
      assert.deepEqual(route, { provider: 'workbuddy4', model: 'shared-model' });
    },
    registerAdapter() { return () => {}; },
  };
  const runtime = {
    registered: true, variant: { displayName: 'WorkBuddy' },
    store: { current: async () => active, resolve: async () => resolved },
    catalog: { current: () => [{ id: 'shared-model' }, { id: 'other-model' }] },
    client: { chatStream: (...args) => calls.push(args) },
  };
  const factories = {
    createWorkBuddyShim(options) { shimOptions = options; return { ready: Promise.resolve(), close() {} }; },
    createWorkBuddyAdapter: () => ({ adapter: {} }),
  };
  const selection = { provider: 'workbuddy4', model: 'shared-model',
    account: createHash('sha256').update('first:team').digest('hex').slice(0, 16) };
  const mount = () => mountPinnedWorkBuddy({ get: () => llm }, runtime, 'session', selection, factories);
  active = alternate;
  await assert.rejects(mount, /账号不同/);
  active = selected;
  const binding = await mount();
  try {
    const invoke = async (model = 'shared-model') =>
      shimOptions.client.chatStream(await shimOptions.store.resolve(), JSON.stringify({ model }));
    await invoke();
    resolved = alternate;
    await assert.rejects(invoke, /账号不同/);
    resolved = selected;
    active = alternate;
    await assert.rejects(invoke, /账号不同/);
    active = selected;
    await assert.rejects(() => invoke('other-model'), /模型与任务不符/);
    assert.equal(calls.length, 1);
    assert.equal(calls[0][0], selected);
  } finally {
    binding.dispose();
  }
});
