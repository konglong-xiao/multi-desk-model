// Collaboration-area brain entry, checked in the real panel bundle.
//
// Offline only: the real index.html / style.css / app.js are served from disk,
// and every /api/ call is answered by synthetic fixtures.  No workbench service,
// account or model is contacted, and no task is created.
//
// What this proves:
//   * the brain entry is discoverable inside the collaboration area;
//   * Codex, DSH and Gemini CLI are each described with a real launcher;
//   * the misleading fixed "GPT 定目标与独立验收" wording is gone;
//   * the page states which host opened it, without pretending to switch;
//   * opening the entry causes no task/plan/config mutation.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {launch} = require('./browser_helpers.cjs');
const root = path.resolve(__dirname, '../..');
const panel = path.join(root, 'model-desk-core/panel');
const project = 'E:\\brain-entry-fixture';
const now = '2026-11-29T00:00:00Z';

const task = {
  id: 'entry-1', title: '入口演示任务', kind: 'edit', engine: 'dsh', status: 'completed',
  project, model_name: '演示模型', model: 'fixture', created_at: now, ended_at: now,
  files: [], changed_files: [], source: 'dsh',
  review: {state: 'executor_completed', label: '尚未独立验收', acceptance_valid: false}
};

const fixture = {
  models: [], tasks: [task], default_model: null, workspace: project,
  workflow: {enabled: true, readable: true, model_scope: 'all', daily: {},
    task_budget_cny: 5, daily_budget_cny: 20, max_model_calls: 10, max_parallel_tasks: 1},
  delegation: {delegated: 0, executor_completed: 0, accepted: 0, returned: 0},
  agent: {ready: false}, codex_usage: {status: 'unknown', buckets: []},
  execution_endpoints: [], stages: {stats: {goals: 0}}
};

function response(apiPath) {
  const pathname = apiPath.split('?')[0];
  if (pathname === '/api/session') return {token: 'synthetic-only'};
  if (pathname === '/api/state') return {...fixture, view: {mode: 'project', project}};
  if (pathname === '/api/tree') return {goals: []};
  if (pathname === '/api/observability') return {tasks: [], stats: {}};
  if (pathname.endsWith('/observability')) return {};
  return {};
}

(async () => {
  const browser = await launch();
  let checks = 0;
  const results = [];
  try {
    for (const host of ['codex', 'dsh', 'standalone']) {
      for (const width of [360, 1100]) {
        for (const theme of ['dark', 'light']) {
          const page = await browser.newPage({viewport: {width, height: 900}, colorScheme: theme});
          const errors = [];
          const writes = [];
          const missing = [];
          page.on('pageerror', error => errors.push(error.message));
          await page.route('**/*', async route => {
            const request = route.request();
            const url = new URL(request.url());
            if (request.method() !== 'GET') writes.push(request.method() + ' ' + url.pathname);
            if (url.pathname.startsWith('/api/')) return route.fulfill({json: response(url.pathname)});
            const name = url.pathname === '/' ? 'index.html' : url.pathname.slice(1);
            if (/^[a-z-]+\.(html|js|css)$/.test(name) && fs.existsSync(path.join(panel, name))) {
              const type = name.endsWith('.js') ? 'text/javascript'
                : name.endsWith('.css') ? 'text/css' : 'text/html';
              return route.fulfill({contentType: type, body: fs.readFileSync(path.join(panel, name), 'utf8')});
            }
            missing.push(url.pathname);
            return route.fulfill({status: 404, body: ''});
          });
          // Codex is only signalled by its inline MCP Apps bridge, which sets
          // window.modelDeskHost before app.js runs.  A standalone workbench page
          // has neither that bridge nor host=dsh, so it must stay unlabelled.
          if (host === 'codex') {
            await page.addInitScript(() => { window.modelDeskHost = true; });
          }
          await page.goto('http://fixture.invalid/?project=' + encodeURIComponent(project)
            + (host === 'dsh' ? '&host=dsh' : ''));
          await page.locator('#workflow-toggle').waitFor();

          // 1. The entry is discoverable from the collaboration area itself.
          const details = page.locator('#brain-hosts');
          assert.equal(await details.count(), 1, 'brain entry missing from collaboration area');
          checks++;
          assert.equal(await details.evaluate(node => node.closest('.workflow-bar') !== null), true,
            'brain entry is outside the collaboration area');
          checks++;
          const summaryText = await page.locator('#brain-hosts-summary').innerText();
          for (const name of ['Codex', 'DSH', 'Gemini CLI']) {
            assert.match(summaryText, new RegExp(name.replace(/ /g, '\\s*')), name);
            checks++;
          }

          // 2. The misleading fixed GPT wording is replaced.
          const description = await page.locator('#workflow-description').innerText();
          assert.doesNotMatch(description, /GPT/);
          assert.match(description, /主脑/);
          checks += 2;

          // 3. Each host states how it is actually started; nothing is faked.
          await page.locator('#brain-hosts-summary').click();
          await page.locator('#brain-host-list .brain-host').first().waitFor();
          const rows = await page.locator('#brain-host-list .brain-host').evaluateAll(nodes =>
            nodes.map(node => ({
              id: node.dataset.brainHost,
              state: node.dataset.brainState,
              text: node.innerText
            })));
          assert.equal(rows.length, 4);
          checks++;
          const byId = Object.fromEntries(rows.map(row => [row.id, row]));
          assert.equal(byId.codex.state, 'supported');
          assert.equal(byId.dsh.state, 'supported');
          assert.equal(byId['gemini-cli'].state, 'supported');
          assert.equal(byId.other.state, 'unsupported');
          checks += 4;
          // Gemini CLI must name a real, repeatable launcher and the identity
          // binding, not a vague "coming soon".
          assert.match(byId['gemini-cli'].text, /gemini_brain_config\.py/);
          assert.match(byId['gemini-cli'].text, /\.gemini[\\/]settings\.json/);
          assert.match(byId['gemini-cli'].text, /--merge/);
          assert.match(byId['gemini-cli'].text, /user_bound/);
          checks += 4;
          // The unsupported host is labelled honestly instead of looking ready.
          assert.match(byId.other.text, /未适配/);
          checks++;

          // 4. The page marks a host only when it really has host context.
          const current = await page.locator('#brain-host-list .brain-host.is-current').evaluateAll(
            nodes => nodes.map(node => node.dataset.brainHost));
          const expected = host === 'dsh' ? ['dsh'] : host === 'codex' ? ['codex'] : [];
          assert.deepEqual(current, expected, host);
          checks++;
          const hostSummary = await page.locator('#brain-host-summary').innerText();
          if (host === 'standalone') {
            // A standalone workbench must not claim to be Codex.
            assert.doesNotMatch(hostSummary, /Codex/);
            assert.match(hostSummary, /独立/);
          } else {
            assert.match(hostSummary, host === 'dsh' ? /DSH/ : /Codex/);
          }
          assert.match(hostSummary, /执行模型/);
          checks += 2;

          // 5. The entry performs no mutation and adds no runtime errors.
          const nonRemember = writes.filter(entry => entry !== 'POST /api/projects/remember');
          assert.deepEqual(nonRemember, [], JSON.stringify(writes));
          assert.deepEqual(errors, []);
          assert.deepEqual(missing, []);
          checks += 3;

          // 6. It stays usable at a narrow width and in both themes.
          const box = await details.boundingBox();
          assert(box && box.width > 0 && box.width <= width);
          checks++;
          const overflow = await page.locator('#brain-host-list').evaluate(node =>
            node.scrollWidth <= node.clientWidth + 1);
          assert.equal(overflow, true, 'brain entry overflows its container');
          checks++;

          results.push({host, width, theme, ok: true});
          await page.close();
        }
      }
    }
    console.log(JSON.stringify({ok: true, checks, results}, null, 2));
  } catch (error) {
    console.error(JSON.stringify({ok: false, checks, results,
      error: error && error.message ? error.message : String(error)}, null, 2));
    process.exitCode = 1;
  } finally {
    await browser.close();
  }
})();
