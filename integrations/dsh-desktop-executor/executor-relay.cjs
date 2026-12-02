'use strict';

const { createHash } = require('node:crypto');

// Register a temporary route into the desktop's native LLM service. The
// Python budget relay remains the only upstream caller and meters every call.
function createRelayMount(llm, PiAiAdapter, openAICompletionsApi) {
  return (sessionId, { url, token, model, contextWindow, maxTokens }) => {
    const endpoint = new URL(url);
    if (endpoint.protocol !== 'http:' || endpoint.hostname !== '127.0.0.1' || !endpoint.port ||
        endpoint.pathname !== '/v1' || endpoint.username || endpoint.password || endpoint.search ||
        endpoint.hash || typeof token !== 'string' || !/^[A-Za-z0-9_-]{40,}$/.test(token) ||
        typeof model !== 'string' || !model.trim() ||
        !Number.isSafeInteger(contextWindow) || contextWindow <= 0 ||
        !Number.isSafeInteger(maxTokens) || maxTokens <= 0) {
      throw new Error('无效的工作台本地模型中继配置');
    }
    const provider = 'desk-worker-' + createHash('sha256').update(sessionId).digest('hex').slice(0, 24);
    const name = 'Model Desk';
    const baseUrl = endpoint.href;
    const protocol = openAICompletionsApi();
    const descriptor = {
      id: model, name: model, provider, api: 'openai-completions', baseUrl,
      reasoning: false, input: ['text'], contextWindow, maxTokens,
      cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
      compat: { maxTokensField: 'max_tokens', supportsDeveloperRole: false, thinkingFormat: 'deepseek' },
    };
    const profile = {
      provider, displayName: name, baseURL: baseUrl, streamIdleTimeoutMs: 300_000,
      retryPolicy: { mode: 'normal', maxRetries: 0 },
      configuredMaxTokens: new Map([[model, maxTokens]]), modelErrors: new Map(),
      piProvider: {
        id: provider, name, baseUrl,
        auth: { apiKey: {
          name,
          resolve: async ({ credential }) => ({ auth: { apiKey: credential?.key }, source: name }),
        } },
        getModels: () => [descriptor],
        stream: (...args) => protocol.stream(...args),
        streamSimple: (...args) => protocol.streamSimple(...args),
      },
    };
    const profiles = new Map([[provider, profile]]);
    const adapter = new PiAiAdapter({
      profiles: () => profiles,
      resolveApiKey: async () => token,
      prepareHeaders: (_request, headers) => headers,
      resolveAttachments: () => undefined,
    });
    const dispose = llm.registerAdapter([provider], adapter);
    if (typeof dispose !== 'function') throw new Error('DSH 未注册任务模型中继');
    return { sessionId, provider, model, dispose };
  };
}

module.exports = { createRelayMount };
