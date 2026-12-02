'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { loadDesktopExecutor } = require('./executor-host.cjs');

const CONFIG_ENV = 'MODEL_DESK_DSH_DESKTOP_EXECUTOR_CONFIG';

async function apply(ctx) {
  const file = process.env[CONFIG_ENV];
  if (!file) return;
  if (!path.isAbsolute(file)) throw new Error('DSH 桌面执行配置必须是本机绝对路径');
  const config = JSON.parse(fs.readFileSync(file, 'utf8'));
  if (config.schema !== 1 || !path.isAbsolute(config.installation) ||
      !Number.isSafeInteger(config.port) || config.port < 1024 || config.port > 65535) {
    throw new Error('DSH 桌面执行配置无效');
  }
  const executor = await loadDesktopExecutor(ctx, config, config.installation);
  ctx.effect(() => () => executor.close());
}

module.exports = {
  name: 'model-desk-dsh-executor',
  inject: ['agents', 'sessions', 'sessionController', 'workspaceRegistry', 'tools', 'llm',
    'sandboxPolicy', 'permissionPresets'],
  apply,
};
