'use strict';

// Read-only step metrics from one DSH session event log.
//
// Only numeric timing/usage fields and tool *names* leave this process.  Message
// text, reasoning text, tool arguments and tool results stay unread: the loop
// never copies `content`, `texts`, `arguments` or result bodies into the result.
//
// Binding rule: the task's request id must name exactly one user/message; the
// first turn/start that precedes it is the task turn.  Later turns (a follow-up
// appended to the same session) are never merged into that turn's steps.

const fs = require('node:fs');
const readline = require('node:readline');
const { pipeline } = require('node:stream/promises');
const { createZstdDecompress } = require('node:zlib');

function elapsed(start, end) {
  return Number.isFinite(start) && Number.isFinite(end) ? Math.max(0, end - start) : null;
}

function finite(value) {
  return Number.isFinite(value) ? value : null;
}

async function main(file, sessionId, requestId, afterStep, limit) {
  const input = createZstdDecompress();
  const lines = readline.createInterface({ input, crlfDelay: Infinity });
  const read = pipeline(fs.createReadStream(file), input);
  // Observe stream failures immediately, then propagate after iteration.
  read.catch(() => {});
  let identity = false;
  let turn = null;
  let currentTurn = null;
  let terminal = null;
  let bindingSeen = 0;
  // Events of the turn that is open but not yet bound to the task request id.
  // Real DSH order is turn/start -> step/start -> user/message(rpcId), so the
  // opening step must be kept until the binding proves which turn owns it.
  let pending = new Map();
  const steps = new Map();

  const rowFor = (store, step) => {
    if (!store.has(step)) store.set(step, { calls: new Map() });
    return store.get(step);
  };

  function apply(store, event, data) {
    if (!Number.isSafeInteger(data.step) || data.step <= afterStep) return;
    const row = rowFor(store, data.step);
    if (event.type === 'step/start') row.start = event.time;
    if (event.type === 'step/end') row.end = event.time;
    if (event.type === 'assistant/message') {
      row.message ??= event.time;
      row.usage = data.usage ?? row.usage;
    }
    if (event.type === 'assistant/message' || event.type === 'assistant/attempt') {
      const chunk = data.stream?.find(item =>
        (item.type === 'text-chunks' && item.texts?.some(Boolean)) ||
        ['text-delta', 'reasoning-delta'].includes(item.chunk?.type ?? item.type));
      row.first ??= chunk?.time ?? chunk?.time0;
    }
    if (event.type === 'tool/call') row.calls.set(data.callId, { name: data.name, start: event.time });
    if (event.type === 'tool/result') {
      const call = row.calls.get(data.message?.toolCallId);
      if (call && call.end === undefined) call.end = event.time;
    }
  }

  for await (const line of lines) {
    const event = JSON.parse(line);
    const data = event.data ?? {};
    if (event.type === 'session') {
      if (event.id !== sessionId) throw new Error('session_identity_mismatch');
      identity = true;
    }
    if (!identity) throw new Error('missing_session_identity');
    if (event.type === 'turn/start') {
      currentTurn = data.turn;
      if (turn === null) {
        // A new unbound turn supersedes any earlier unbound candidate.
        pending = new Map();
      }
      // Once the task turn is known, later turns are follow-ups, not our steps.
      if (turn !== null && currentTurn !== turn) continue;
    }
    if (event.type === 'user/message' && data.source?.rpcId === requestId) {
      bindingSeen += 1;
      if (!Number.isSafeInteger(currentTurn)) throw new Error('ambiguous_task_turn');
      if (turn === null) {
        turn = currentTurn;
        // Adopt only the events recorded before the binding for this same turn.
        steps.clear();
        for (const [step, row] of pending) steps.set(step, row);
        pending = new Map();
      } else if (turn !== currentTurn) throw new Error('ambiguous_task_turn');
      continue;
    }
    if (turn === null) {
      // Not yet bound: keep this turn's opening events, never another turn's.
      if (data.turn === currentTurn) apply(pending, event, data);
      continue;
    }
    if (data.turn !== turn) continue;
    if (event.type === 'turn/end' && data.turn === turn) {
      terminal = data.reason?.kind ?? 'unknown';
      continue;
    }
    if (terminal !== null) continue;
    apply(steps, event, data);
  }
  await read;
  if (!identity) throw new Error('missing_session_identity');
  if (bindingSeen === 0) throw new Error('recorded_task_turn_unavailable');
  if (bindingSeen > 1) throw new Error('ambiguous_task_turn');

  const ordered = [...steps].sort(([left], [right]) => left - right);
  const rows = ordered.slice(0, limit).map(([step, row]) => {
    const usage = row.usage ?? {};
    // The recorded context is the summed prompt side: fresh input plus the
    // cache read (the current DSH build records no cache-write counter, so that
    // metric stays unknown instead of being derived).
    const parts = [usage.inputTokens, usage.cacheReadTokens, usage.cacheWriteTokens];
    const context = parts.some(Number.isFinite)
      ? parts.filter(Number.isFinite).reduce((total, value) => total + value, 0) : null;
    const output = finite(usage.outputTokens);
    const cacheRead = finite(usage.cacheReadTokens);
    const cacheWrite = finite(usage.cacheWriteTokens);
    const decode = elapsed(row.first, row.message);
    const calls = [...row.calls.values()];
    const durations = calls.map(call => elapsed(call.start, call.end)).filter(Number.isFinite);
    return {
      step, started_at_ms: row.start ?? null, context_tokens: context, output_tokens: output,
      cache_read_tokens: cacheRead,
      cache_hit_rate: context > 0 && cacheRead !== null ? cacheRead / context : null,
      cache_write_tokens: cacheWrite,
      first_token_ms: elapsed(row.start, row.first), model_ms: elapsed(row.start, row.message),
      tool_ms: durations.length ? durations.reduce((total, value) => total + value, 0) : null,
      wall_ms: elapsed(row.start, row.end), output_tokens_per_second: decode > 0 && output > 0
        ? output * 1000 / decode : null,
      tools: [...new Set(calls.map(call => call.name).filter(name => typeof name === 'string'))],
    };
  });
  const next = ordered.length > limit ? rows.at(-1).step : null;
  process.stdout.write(JSON.stringify({
    source: 'dsh_session_events', session_id: sessionId, turn, terminal,
    steps: rows, next_after_step: next,
  }));
}

const [file, sessionId, requestId, afterStep, limit] = process.argv.slice(2);
main(file, sessionId, requestId, Number(afterStep), Number(limit)).catch(error => {
  const known = ['session_identity_mismatch', 'missing_session_identity',
    'ambiguous_task_turn', 'recorded_task_turn_unavailable'];
  process.stderr.write(known.includes(error.message) ? error.message : 'session_events_unreadable');
  process.exitCode = 1;
});
