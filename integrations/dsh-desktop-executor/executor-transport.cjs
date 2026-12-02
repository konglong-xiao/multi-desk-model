'use strict';

const http = require('node:http');
const { timingSafeEqual } = require('node:crypto');

const MAX_BODY = 1024 * 1024;

function writeJson(response, code, data) {
  response.writeHead(code, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
  response.end(JSON.stringify(data));
}

function authenticate(request, authorization) {
  const provided = Buffer.from(request.headers.authorization ?? '');
  return provided.length === authorization.length && timingSafeEqual(provided, authorization);
}

async function readObject(request) {
  const chunks = [];
  let bytes = 0;
  for await (const chunk of request) {
    bytes += chunk.length;
    if (bytes > MAX_BODY) throw new Error('桌面任务请求过大');
    chunks.push(chunk);
  }
  const data = JSON.parse(Buffer.concat(chunks).toString('utf8'));
  if (!data || typeof data !== 'object' || Array.isArray(data)) throw new Error('需要 JSON 对象');
  return data;
}

async function startDesktopExecutorTransport({ executor, protection, traeCatalog, token, port = 0 }) {
  if (typeof token !== 'string' || !/^[0-9a-f]{64}$/i.test(token)) {
    throw new Error('DSH 桌面派发需要专用本地认证令牌');
  }
  const authorization = Buffer.from('Bearer ' + token);
  const settledDenials = new Map();
  const server = http.createServer({ requestTimeout: 15_000 }, async (request, response) => {
    if (!authenticate(request, authorization)) return writeJson(response, 403, { code: 'forbidden' });
    if (request.method !== 'POST') return writeJson(response, 405, { code: 'method_not_allowed' });
    if (request.url === '/health') {
      request.resume();
      return writeJson(response, 200, { protocol: 1, ready: true, quotaCode: true, sameSessionFallback: true });
    }
    if (request.url === '/trae-catalog') {
      request.resume();
      try {
        const state = typeof traeCatalog === 'function' ? await traeCatalog() : { ready: false };
        return writeJson(response, 200, state);
      } catch {
        return writeJson(response, 200, { ready: false });
      }
    }
    if (!['/submit', '/status', '/cancel', '/events', '/event-detail', '/feedback'].includes(request.url)) {
      return writeJson(response, 404, { code: 'unknown_operation' });
    }
    let data;
    try {
      data = await readObject(request);
      if (typeof data.taskId !== 'string' || !data.taskId.trim()) throw new Error('缺少任务标识');
    } catch {
      if (!response.destroyed) writeJson(response, 400, { code: 'invalid_request' });
      return;
    }
    try {
      if (request.url === '/submit') {
        const result = await executor.submit(data);
        return writeJson(response, 202, result);
      }
      if (request.url === '/cancel') {
        await executor.cancel(data.taskId);
        return writeJson(response, 200, { cancellationRequested: true });
      }
      if (request.url === '/events') return writeJson(response, 200, executor.readEvents(data.taskId, data));
      if (request.url === '/event-detail') return writeJson(response, 200, executor.eventDetail(data.taskId, data));
      if (request.url === '/feedback') return writeJson(response, 200, executor.feedback(data.taskId, data));
      const status = executor.status(data.taskId);
      let guardDenial = settledDenials.get(data.taskId) ?? null;
      if (executor.ownsRoute(data.taskId)) {
        guardDenial = protection.denial(status.sessionId);
        if (status.phase === 'ended' || status.phase === 'rejected') {
          settledDenials.set(data.taskId, guardDenial);
          protection.releaseRelay(status.sessionId);
        }
      }
      return writeJson(response, 200, { ...status, guardDenial });
    } catch {
      // Native errors can contain provider configuration. The task state is
      // authoritative for ambiguous submissions and can be queried by ID.
      let status = null;
      try { status = executor.status(data.taskId); } catch {}
      if (status?.phase === 'rejected' && executor.ownsRoute(data.taskId)) {
        protection.releaseRelay(status.sessionId);
      }
      return writeJson(response, 409, { code: 'operation_rejected', phase: status?.phase ?? null });
    }
  });
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(port, '127.0.0.1', () => {
      server.off('error', reject);
      resolve();
    });
  });
  return {
    port: server.address().port,
    close: () => new Promise((resolve, reject) => server.close(error => error ? reject(error) : resolve())),
  };
}

module.exports = { startDesktopExecutorTransport };
