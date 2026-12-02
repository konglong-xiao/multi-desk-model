'use strict';

// Native desktop session operations. The caller owns the authenticated local
// transport and must supply the per-task relay and tool protection binding.
const path = require('node:path');
const LIVE_EVENT_TYPES = new Set(['tool/call', 'tool/result', 'approval/asked', 'approval/decided', 'step/start', 'step/end']);

function createDesktopExecutor(ctx, bindTaskProtection, setSandboxMode, createUserMessage) {
  const controller = ctx.get('sessionController');
  const agents = ctx.get('agents');
  const workspaces = ctx.get('workspaceRegistry');
  const sessions = ctx.get('sessions');
  const llm = ctx.get('llm');
  const permissions = ctx.get('permissionPresets');
  const sandbox = ctx.get('sandboxPolicy');
  if (!controller || !agents || !workspaces || !sessions || !llm || !permissions || !sandbox
      || typeof bindTaskProtection !== 'function') {
    throw new Error('DSH 桌面会话服务或任务保护不可用');
  }

  const tasks = new Map();
  const bySession = new Map();
  const disposeStream = ctx.on?.('agent/assistant-stream', ({ agent, frame }) => {
    const task = bySession.get(agent.session.id);
    if (!task) return;
    if (frame.type === 'start') {
      const current = turnSnapshot(task.taskId);
      if (!current.events || current.end >= 0 || current.turn !== frame.turn) return;
      task.attempt = { id: frame.attemptId, turn: frame.turn, step: frame.step };
      return;
    }
    const attempt = task.attempt;
    if (!attempt || attempt.id !== frame.attemptId) return;
    if (frame.type === 'end') {
      task.attempt = undefined;
      return;
    }
    if (frame.type !== 'chunk' || frame.chunk?.type !== 'text-delta') return;
    const { text } = frame.chunk;
    if (typeof text !== 'string' || !text) return;
    for (let offset = 0; offset < text.length; offset += 4096) {
      task.stream.push({ cursor: ++task.streamCursor, turn: attempt.turn, step: attempt.step,
        attemptId: attempt.id, text: text.slice(offset, offset + 4096) });
      if (task.stream.length > 2048) task.stream.shift();
    }
  }, { global: true });

  function assertPreviousTurn(previous) {
    const { events, end } = turnSnapshot(previous.taskId);
    if (!events || end < 0 || events[end].data?.reason?.kind !== 'error'
        || events.slice(end + 1).some(event => event.type === 'turn/start' || event.type === 'user/message'
          || (event.type === 'agent/inbox/spliced' && event.data?.inserted?.length))) {
      throw new Error('原执行会话未确认处于失败后空闲状态');
    }
  }

  async function submit({ taskId, sessionId, cwd, agentPreset, prompt, signal, execution, resumeFromTaskId }) {
    if (![taskId, sessionId, agentPreset, prompt].every(value => typeof value === 'string' && value.trim())
        || typeof cwd !== 'string' || !path.isAbsolute(cwd)) {
      throw new TypeError('DSH 桌面派发缺少任务、会话、Agent 预设、绝对项目路径或提示词');
    }
    const resume = resumeFromTaskId !== undefined;
    const previous = bySession.get(sessionId);
    if (tasks.has(taskId) || (!resume && (sessions.get(sessionId) || previous))) {
      throw new Error('任务或桌面会话已存在，请查询原任务状态');
    }
    if (resume) {
      if (!previous || previous.taskId !== resumeFromTaskId || previous.cwd !== cwd
          || previous.agentPreset !== agentPreset || !execution?.nativeModel || !previous.native
          || taskId !== `${previous.rootTaskId}-quota-${previous.attemptNumber + 1}`) {
        throw new Error('原执行会话、任务或候选尝试身份不符');
      }
      assertPreviousTurn(previous);
    }
    const mode = execution?.sandboxMode;
    if (!['read-only', 'workspace-write', 'danger-full-access'].includes(mode)) {
      throw new Error('工作台未声明桌面任务的沙箱模式');
    }
    const permission = permissions.names.includes(mode) ? mode : null;
    if (!permission && (mode !== 'read-only' || typeof setSandboxMode !== 'function')) {
      throw new Error('DSH 桌面端缺少与任务匹配的权限预设');
    }

    signal?.throwIfAborted();
    const task = { taskId, sessionId, cwd, agentPreset, native: Boolean(execution?.nativeModel),
      rootTaskId: resume ? previous.rootTaskId : taskId,
      attemptNumber: resume ? previous.attemptNumber + 1 : 0,
      phase: 'preparing', stream: [], streamCursor: 0, feedback: new Map() };
    tasks.set(taskId, task);
    bySession.set(sessionId, task);
    try {
      const admission = await bindTaskProtection({ taskId, sessionId, cwd, agentPreset, execution, resume });
      if (admission?.sessionId !== sessionId ||
          (!admission.native && !admission.provider?.startsWith('desk-worker-'))
          || typeof admission.model !== 'string' || !admission.model) {
        throw new Error('桌面会话未绑定工作台的模型中继和任务保护');
      }
      signal?.throwIfAborted();
      if (!resume) {
        const workspace = await workspaces.create(cwd);
        const created = await controller.create({ sessionId, workspaceId: workspace.id, agentPreset });
        if (created.sessionId !== sessionId || created.agentPreset !== agentPreset) {
          throw new Error('DSH 创建的桌面会话或预设与任务不一致');
        }
        // Prevent an independent title-generation model request.
        await controller.rename({ sessionId, title: '模型工作台 · ' + taskId.slice(0, 64) });
      }
      // Select through the session's agent so a task does not persist the
      // workbench relay model as the user's desktop default.
      const agent = agents.get(sessionId);
      if (!agent?.model) throw new Error('DSH 未创建可用的桌面 Agent');
      if (!resume) {
        if (permission) permissions.set(agent.session, permission);
        else setSandboxMode(agent.session, mode);
      }
      const effective = sandbox.resolve({ session: agent.session });
      if (effective.mode !== mode || path.relative(cwd, effective.workspaceRoot) !== '' ||
          (mode !== 'danger-full-access' && effective.additionalWritableRoots?.length)) {
        throw new Error('DSH 桌面会话的有效沙箱与工作台任务不一致');
      }
      await llm.resolveCallConfig({ provider: admission.provider, model: admission.model });
      if (resume) assertPreviousTurn(previous);
      agent.model.select({ provider: admission.provider, model: admission.model });
      const selection = agent.model.current();
      if (selection?.provider !== admission.provider || selection?.model !== admission.model) {
        throw new Error('DSH 未选中任务的模型中继');
      }
      signal?.throwIfAborted();
      task.proof = await admission.verify?.(agent);
      signal?.throwIfAborted();
      if (resume) assertPreviousTurn(previous);
      task.phase = 'submitting';
      const result = await controller.prompt({
        sessionId,
        requestId: taskId,
        mode: 'queue',
        content: [{ type: 'text', text: prompt }],
      }, signal ?? new AbortController().signal);
      if (result?.accepted !== true) throw new Error('DSH 未确认接收任务');
      task.phase = 'accepted';
      await sessions.flush(agent.session);
      return { sessionId, accepted: true, agentPreset, sandboxMode: effective.mode,
        protection: task.proof, ...(resume ? { resumed: true } : {}) };
    } catch (error) {
      if (task.phase === 'preparing') task.phase = 'rejected';
      else if (task.phase === 'submitting') task.phase = 'unknown';
      throw error;
    }
  }

  async function cancel(taskId) {
    const task = tasks.get(taskId);
    if (!task || !['accepted', 'unknown'].includes(task.phase) || status(taskId).phase === 'ended') {
      throw new Error('没有可取消的工作台桌面任务');
    }
    const agent = agents.get(task.sessionId);
    if (!agent) throw new Error('任务的桌面会话当前不可用');
    await agent.cancel({ kind: 'user' });
  }

  function turnSnapshot(taskId) {
    const task = tasks.get(taskId);
    if (!task) throw new Error('没有对应的工作台桌面任务');
    const session = sessions.get(task.sessionId);
    const response = { sessionId: task.sessionId, protection: task.proof };
    if (!session || !['accepted', 'submitting', 'unknown'].includes(task.phase)) {
      return { response: { ...response, phase: task.phase }, task };
    }
    const events = session.snapshotEvents();
    // This is a dedicated session. Anchor results to the admitted workbench
    // request so a later message typed in Desktop cannot replace its outcome.
    const input = events.findIndex(event =>
      event.type === 'user/message' && event.data?.source?.rpcId === taskId);
    if (input < 0) {
      const queued = events.some(event => event.type === 'agent/inbox/spliced' &&
        event.data?.inserted?.some(message => message.source?.rpcId === taskId));
      return { response: { ...response, phase: queued ? 'queued' : task.phase }, task };
    }
    const start = events.findLastIndex((event, index) => index < input && event.type === 'turn/start');
    if (start < 0) throw new Error('DSH 桌面任务消息缺少对应的开始事件');
    const turn = events[start].data.turn;
    const end = events.findIndex((event, index) =>
      index > input && event.type === 'turn/end' && event.data?.turn === turn);
    return { response, task, events, start, end, turn };
  }

  function status(taskId) {
    const { response, events, start, end, turn } = turnSnapshot(taskId);
    if (!events) return response;
    if (end < 0) return { ...response, phase: 'running', turn };
    const outcome = events[end].data?.reason;
    const reason = outcome?.kind;
    if (!reason) throw new Error('DSH 桌面任务结束事件缺少结果类型');
    const text = events.slice(start + 1, end)
      .filter(event => event.type === 'assistant/message')
      .flatMap(event => event.data.message.content)
      .filter(block => block.type === 'text')
      .map(block => block.text)
      .join('\n');
    // Pass the desktop's own error code through instead of collapsing every
    // failure to undefined.  The workbench needs it to tell a transport fault
    // (retry the same route) from a model or account failure (switch candidate).
    // An upstream that reports no code stays 'UNKNOWN', which is switchable.
    const failureCode = reason === 'error'
      ? (typeof outcome.error?.code === 'string' && outcome.error.code.trim()
          ? outcome.error.code.trim().slice(0, 40)
          : 'UNKNOWN')
      : undefined;
    const failureMessage = reason === 'error' && typeof outcome.error?.message === 'string'
      ? outcome.error.message.slice(0, 400) : undefined;
    return { ...response, phase: 'ended', turn, reason, failureCode, failureMessage, text };
  }

  function readEvents(taskId, { eventCursor = 0, textCursor = 0, wantText = true }) {
    if (![eventCursor, textCursor].every(cursor => Number.isSafeInteger(cursor) && cursor >= 0)) {
      throw new Error('无效的 DSH 事件游标');
    }
    const { response, task, events, start, end, turn } = turnSnapshot(taskId);
    const durable = [];
    let nextEventCursor = eventCursor;
    if (events) {
      const limit = end < 0 ? events.length : end + 1;
      for (let index = Math.max(start, eventCursor); index < limit; index++) {
        const event = events[index];
        nextEventCursor = index + 1;
        if (event.type === 'user/message' && task.feedback.has(event.data?.source?.rpcId)) {
          durable.push({ cursor: index + 1, type: 'feedback/consumed', requestId: event.data.source.rpcId });
        } else if (LIVE_EVENT_TYPES.has(event.type)) {
          const data = JSON.stringify(event.data);
          durable.push(data && Buffer.byteLength(data) > 65536
            ? { cursor: index + 1, type: event.type, detailAvailable: true }
            : { cursor: index + 1, type: event.type, data: event.data });
        }
        if (durable.length >= 24) break;
      }
    }
    // A background receipt watcher only needs the durable event list.  Skipping
    // the stream filter keeps its poll cheap on long turns and, more importantly,
    // stops the reply text from advancing a cursor it does not consume.  The
    // text cursor is echoed unchanged and hasMore then reflects event paging
    // alone, so a watcher can never stall on a page it did not ask for.
    if (wantText !== true) {
      return { sessionId: task.sessionId, turn, phase: events ? (end < 0 ? 'running' : 'ended') : response.phase,
        eventCursor: nextEventCursor, textCursor, textGap: false,
        hasMore: durable.length >= 24, events: durable, chunks: [] };
    }
    const selected = events ? task.stream.filter(frame => frame.turn === turn) : [];
    const chunks = selected.filter(frame => frame.cursor > textCursor).slice(0, 64);
    return { sessionId: task.sessionId, turn, phase: events ? (end < 0 ? 'running' : 'ended') : response.phase,
      eventCursor: nextEventCursor, textCursor: chunks.at(-1)?.cursor ?? textCursor,
      textGap: Boolean(selected.length && textCursor + 1 < selected[0].cursor),
      hasMore: durable.length >= 24 || selected.some(frame => frame.cursor > (chunks.at(-1)?.cursor ?? textCursor)),
      events: durable, chunks };
  }

  function eventDetail(taskId, { eventCursor, offset = 0 }) {
    const index = eventCursor - 1;
    const { events, start, end } = turnSnapshot(taskId);
    if (!Number.isSafeInteger(eventCursor) || !Number.isSafeInteger(offset) || offset < 0 ||
        !events || index < start || index >= (end < 0 ? events.length : end + 1) ||
        !LIVE_EVENT_TYPES.has(events[index].type)) {
      throw new Error('该事件不属于工作台任务，或无法读取详情');
    }
    const bytes = Buffer.from(JSON.stringify(events[index].data ?? null), 'utf8');
    if (offset > bytes.length) throw new Error('无效的事件详情偏移');
    const chunk = bytes.subarray(offset, offset + 65536);
    const next = offset + chunk.length;
    return { chunk: chunk.toString('base64'), nextOffset: next < bytes.length ? next : null };
  }

  function feedback(taskId, { requestId, turn, text }) {
    const task = tasks.get(taskId);
    if (!task || !/^desk-feedback-[a-zA-Z0-9_-]{1,80}$/.test(requestId ?? '') ||
        !Number.isSafeInteger(turn) || typeof text !== 'string' || !text.trim() || text.length > 8192) {
      throw new Error('无效的 DSH 执行中反馈');
    }
    const prior = task.feedback.get(requestId);
    if (prior) {
      if (prior.turn !== turn || prior.text !== text) throw new Error('反馈标识已绑定到其他内容');
      return { accepted: true, requestId, turn };
    }
    const current = turnSnapshot(taskId);
    const agent = agents.get(task.sessionId);
    if (!current.events || current.end >= 0 || current.turn !== turn ||
        agent?.status !== 'running' || typeof agent.inject !== 'function' || typeof createUserMessage !== 'function') {
      throw new Error('该 DSH 回合已结束或当前无法接收反馈');
    }
    if (task.feedback.size >= 128) throw new Error('该任务已达到反馈条目上限');
    // inject targets the next step without waking a stopped or completed turn.
    agent.inject(createUserMessage({ content: [{ type: 'text', text }],
      source: { kind: 'user', rpcId: requestId } }));
    task.feedback.set(requestId, { turn, text });
    return { accepted: true, requestId, turn };
  }

  function ownsRoute(taskId) {
    const task = tasks.get(taskId);
    return Boolean(task && bySession.get(task.sessionId) === task);
  }

  return { submit, cancel, status, readEvents, eventDetail, feedback, ownsRoute, dispose: disposeStream };
}

module.exports = { createDesktopExecutor };
