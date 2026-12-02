'use strict';

const { createDesktopExecutor } = require('./executor-session.cjs');
const { createDesktopTaskProtection } = require('./executor-protection.cjs');
const { createRelayMount } = require('./executor-relay.cjs');
const { startDesktopExecutorTransport } = require('./executor-transport.cjs');
const { createRequire } = require('node:module');
const { pathToFileURL } = require('node:url');
const path = require('node:path');

async function connectProviderModule(name) {
  const home = process.env.DSH_HOME;
  if (!home || !path.isAbsolute(home)) throw new Error('DSH Home 无法核对');
  const desktop = createRequire(path.join(home, 'profiles', 'desktop', 'package.json'));
  const manifest = desktop.resolve('dsh-connect-workbuddy/package.json');
  const provider = path.join(path.dirname(manifest), 'lib', 'providers', name, 'index.js');
  return import(pathToFileURL(require('node:fs').realpathSync(provider)).href);
}

async function startDesktopExecutor(ctx, config, dependencies) {
  const { createGuard, PiAiAdapter, openAICompletionsApi, probe, setSandboxMode, mountWorkBuddy,
    mountTrae, traeCatalog, createUserMessage } = dependencies;
  const protection = createDesktopTaskProtection(ctx, {
    createGuard,
    probe,
    mountWorkBuddy,
    mountTrae,
    mountRelay: createRelayMount(ctx.get('llm'), PiAiAdapter, openAICompletionsApi),
  });
  let executor;
  try {
    executor = createDesktopExecutor(ctx, protection.bind, setSandboxMode, createUserMessage);
    const transport = await startDesktopExecutorTransport({
      executor, protection, traeCatalog, port: config.port, token: config.token,
    });
    return {
      port: transport.port,
      async close() {
        try { await transport.close(); } finally { executor.dispose?.(); protection.dispose(); }
      },
    };
  } catch (error) {
    executor?.dispose?.();
    protection.dispose();
    throw error;
  }
}

async function nativeRelayModules(resources) {
  const base = path.join(resources, 'app.asar', 'dsh', 'node_modules');
  const resolve = createRequire(path.join(base, '@deepseek-ai', 'dsh-desktop-host', 'lib', 'cli.js')).resolve;
  // pi-ai exposes this entry only to ESM resolution. The packaged runtime's
  // export maps ./api/* to ./dist/api/*.js.
  const [pi, protocol, sandbox, llm] = await Promise.all([
    import(pathToFileURL(resolve('@deepseek-ai/dsh-llm-pi-ai')).href),
    import(pathToFileURL(path.join(base, '@earendil-works', 'pi-ai', 'dist', 'api', 'openai-completions.lazy.js')).href),
    import(pathToFileURL(resolve('@deepseek-ai/dsh-sandbox-policy')).href),
    import(pathToFileURL(resolve('@deepseek-ai/dsh-llm')).href),
  ]);
  return { PiAiAdapter: pi.PiAiAdapter, openAICompletionsApi: protocol.openAICompletionsApi,
    setSandboxMode: sandbox.setSandboxMode, createUserMessage: llm.createUserMessage };
}

async function loadDesktopExecutor(ctx, config, installation) {
  const runtime = path.join(installation, 'model-desk-core', 'agent-runtime');
  const guard = require(path.join(runtime, 'endpoint-access.cjs'));
  const record = require(path.join(runtime, 'record-protection.cjs'));
  const policy = require(path.join(runtime, 'record-policy.cjs'));
  return startDesktopExecutor(ctx, config, {
    ...await nativeRelayModules(process.resourcesPath ?? path.join(path.dirname(process.execPath), 'resources')),
    probe: { name: policy.PROBE_TOOL, reason: policy.PROBE_REASON },
    async mountWorkBuddy(sessionId, selection) {
      const { mountModelDeskWorkBuddy } = await connectProviderModule('workbuddy');
      if (typeof mountModelDeskWorkBuddy !== 'function') throw new Error('WorkBuddy 插件缺少工作台账号绑定接口');
      return mountModelDeskWorkBuddy(sessionId, selection);
    },
    async traeCatalog() {
      const { modelDeskTraeCatalog } = await connectProviderModule('trae');
      return typeof modelDeskTraeCatalog === 'function' ? modelDeskTraeCatalog() : { ready: false };
    },
    async mountTrae(sessionId, selection) {
      const { mountModelDeskTrae } = await connectProviderModule('trae');
      if (typeof mountModelDeskTrae !== 'function') throw new Error('TRAE 插件缺少工作台账号绑定接口');
      return mountModelDeskTrae(sessionId, selection);
    },
    createGuard(policy) {
      if (policy.revision !== record.selfRevision()) {
        throw new Error('工作台执行保护版本与桌面端不一致');
      }
      const taskPolicy = policy.task_policy;
      const dshHome = process.env.DSH_HOME;
      const configFile = process.env.MODEL_DESK_DSH_DESKTOP_EXECUTOR_CONFIG;
      if (taskPolicy?.schema >= 2 && dshHome && configFile) {
        return guard.createGuard({
          ...policy,
          task_policy: { ...taskPolicy, deny_paths: [...new Set([...taskPolicy.deny_paths, dshHome, configFile])] },
        });
      }
      return guard.createGuard(policy);
    },
  });
}

module.exports = { startDesktopExecutor, loadDesktopExecutor, nativeRelayModules };
