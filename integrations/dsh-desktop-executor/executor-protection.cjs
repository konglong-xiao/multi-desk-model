'use strict';

const { isDeepStrictEqual } = require('node:util');

// The desktop's tool registry is shared. Dispatch through the same workbench
// guard only for the Agent associated with this desktop task.
function createDesktopTaskProtection(ctx, { createGuard, mountRelay, mountWorkBuddy, mountTrae, probe }) {
  const tools = ctx.get('tools');
  if (typeof tools?.guard !== 'function' || typeof createGuard !== 'function' ||
      typeof mountRelay !== 'function') {
    throw new Error('DSH 桌面任务保护或模型中继不可用');
  }
  const admitted = new Map();
  const readTools = new Set(['read', 'glob', 'grep', 'ls', 'find', 'list', 'think', 'skill']);
  const disposeGuard = tools.guard(call => {
    const entry = admitted.get(call.agent?.id);
    if (!entry) return undefined;
    let denial = entry.check(call.name, call.arguments);
    if (!denial && /(^|[-_])subagent($|[-_])/.test(call.name)) {
      denial = '工作台桌面任务尚未挂载受控子代理';
    }
    if (!denial && entry.readonly && !readTools.has(call.name)) {
      denial = '只读桌面任务只允许文件读取、查找和 Skill 工具';
    }
    if (denial && call.name !== probe?.name && !entry.firstDenial) {
      entry.firstDenial = { tool: call.name, reason: denial };
    }
    return denial;
  });
  if (typeof disposeGuard !== 'function') throw new Error('DSH 未注册桌面工具保护');

  async function bind({ sessionId, cwd, execution, resume = false }) {
    const previous = admitted.get(sessionId);
    if (!execution || !execution.policy || Boolean(execution.relay) === Boolean(execution.nativeModel)
        || (resume ? !previous || previous.relay || previous.firstDenial
            || previous.cwd !== cwd || previous.mode !== execution.sandboxMode
            || !isDeepStrictEqual(previous.policy, execution.policy) : Boolean(previous))) {
      throw new Error('桌面任务缺少执行约束，或会话已绑定');
    }
    const entry = previous ?? {
      check: createGuard({ ...execution.policy, root: cwd }),
      readonly: execution.sandboxMode === 'read-only', relay: null, firstDenial: null,
      cwd, mode: execution.sandboxMode, policy: execution.policy,
    };
    admitted.set(sessionId, entry);
    try {
      const native = execution.nativeModel;
      let relay;
      if (native) {
        if (!/^[a-zA-Z0-9_-]+$/.test(native.provider) || typeof native.model !== 'string' || !native.model.trim()) {
          throw new Error('DSH 原生模型标识无效');
        }
        if (/^workbuddy\d*$/.test(native.provider)) {
          if (!/^[a-f0-9]{16}$/.test(native.account) || typeof mountWorkBuddy !== 'function') {
            throw new Error('缺少 WorkBuddy 账号绑定，桌面任务未启动');
          }
          relay = await mountWorkBuddy(sessionId, native);
        } else if (native.provider === 'trae') {
          if (typeof native.account !== 'string' || !/^[a-f0-9]{16}$/.test(native.account) || typeof mountTrae !== 'function') {
            throw new Error('缺少 TRAE 账号绑定，桌面任务未启动');
          }
          relay = await mountTrae(sessionId, native);
        } else {
          await ctx.get('llm').resolveCallConfig(native);
          relay = { sessionId, provider: native.provider, model: native.model, dispose() {} };
        }
      } else {
        relay = await mountRelay(sessionId, execution.relay);
      }
      entry.relay = relay;
      if (relay?.sessionId !== sessionId || (!native && !relay.provider?.startsWith('desk-worker-'))
          || typeof relay.dispose !== 'function' || !relay.model) {
        throw new Error('桌面会话未绑定工作台模型中继');
      }
      return {
        sessionId, provider: relay.provider, model: relay.model, native: Boolean(native),
        verify(agent) {
          if (!probe) return;
          const result = tools.checkGuards({ agent, name: probe.name, arguments: {} });
          if ((result?.reason ?? result) !== probe.reason) {
            throw new Error('DSH 桌面会话没有通过任务工具保护探针');
          }
          return {
            source: 'model-desk-dsh-desktop', scope: 'session', probe: 'ok',
            session_id: sessionId, root: cwd, revision: execution.policy.revision,
            access_mode: execution.policy.access_mode, task_policy: execution.policy.task_policy,
            record_project: execution.policy.record_project, context_root: execution.policy.context_root,
          };
        },
      };
    } catch (error) {
      releaseRelay(sessionId);
      if (!resume) admitted.delete(sessionId);
      throw error;
    }
  }

  function denial(sessionId) {
    return admitted.get(sessionId)?.firstDenial ?? null;
  }

  function releaseRelay(sessionId) {
    const entry = admitted.get(sessionId);
    if (!entry?.relay) return;
    entry.relay.dispose();
    entry.relay = null;
  }

  function dispose() {
    for (const sessionId of admitted.keys()) releaseRelay(sessionId);
    admitted.clear();
    disposeGuard();
  }

  return { bind, denial, releaseRelay, dispose };
}

module.exports = { createDesktopTaskProtection };
