'use strict';

const { createHash } = require('node:crypto');

async function mountPinnedWorkBuddy(ctx, runtime, sessionId, selection, factories) {
  const { account, model } = selection;
  const checkAccount = credential => {
    if (!credential?.uid) throw new Error('请在 DSH 登录所选 WorkBuddy 账号');
    const identity = `${credential.uid}:${credential.enterpriseId ?? ''}`;
    const hash = createHash('sha256').update(identity).digest('hex').slice(0, 16);
    if (hash !== account) throw new Error('DSH 当前登录账号和任务所选 WorkBuddy 账号不同');
    return credential;
  };
  if (!runtime?.registered) throw new Error('所选 WorkBuddy 渠道尚未就绪');
  checkAccount(await runtime.store.current());
  const llm = ctx.get('llm');
  await llm.resolveCallConfig({ provider: selection.provider, model });
  const selected = runtime.catalog.current().find(entry => entry.id === model);
  if (!selected) throw new Error('所选 WorkBuddy 账号的当前目录没有此模型');
  const catalog = { current: () => [selected] };
  const store = {
    async resolve() {
      checkAccount(await runtime.store.current());
      return checkAccount(await runtime.store.resolve());
    },
  };
  const client = {
    chatStream(credential, body, signal) {
      checkAccount(credential);
      if (JSON.parse(body).model !== model) throw new Error('WorkBuddy 请求模型与任务不符');
      return runtime.client.chatStream(credential, body, signal);
    },
  };
  const provider = 'desk-workbuddy-' + createHash('sha256').update(sessionId).digest('hex').slice(0, 24);
  const shim = factories.createWorkBuddyShim({ store, client, catalog });
  try {
    await shim.ready;
    const { adapter } = factories.createWorkBuddyAdapter({
      providerId: provider, shim, store, catalog,
      displayName: runtime.variant.displayName,
      resolveAttachments: () => ctx.get('attachments'),
    });
    const unregister = llm.registerAdapter([provider], adapter);
    if (typeof unregister !== 'function') throw new Error('DSH 无法注册任务专用 WorkBuddy 路由');
    return { sessionId, provider, model, dispose() {
      try { unregister(); } finally { shim.close(); }
    } };
  } catch (error) {
    shim.close();
    throw error;
  }
}

module.exports = { mountPinnedWorkBuddy };
