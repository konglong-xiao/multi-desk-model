/*
 * Plain-language task brief for the workbench first screen.
 *
 * Renders one already-computed brief (server-side projection, schema 1):
 * short title, "current goal", "execution progress" and "overall plan", plus
 * only the items that genuinely need the operator (a question/authorization or
 * a failure that blocks delivery).  Execution end and independent acceptance
 * are shown as two separate rows.
 *
 * Contract, deliberately narrow:
 *   - Pure. No fetch, no storage, no timers, no DOM writes and no event wiring;
 *     it only returns an escaped HTML string.
 *   - No raw evidence. Tool names, commands, prompts, token counts and per-step
 *     statistics are never rendered, even if a caller passes them.
 *   - Never invents content. A brief that was not recorded says so.
 *
 * Exposes globalThis.ModelDeskTaskBrief (+ CommonJS export) with:
 *   valid(brief)  -> boolean
 *   render(brief) -> compact HTML block (empty string when invalid)
 */
(function (root) {
  'use strict';

  var MAX_TITLE = 80;
  var MAX_LINE = 400;
  var MAX_STEPS = 8;

  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function text(value, limit) {
    if (typeof value !== 'string') return '';
    var flat = value.replace(/\s+/g, ' ').trim();
    var max = limit || MAX_LINE;
    return flat.length > max ? flat.slice(0, max - 1) + '…' : flat;
  }

  function blocked(brief) {
    return !brief || typeof brief !== 'object' || brief.schema !== 1 ||
      brief.source !== 'task_record_projection';
  }

  function valid(brief) {
    if (blocked(brief)) return false;
    if (!brief.title || typeof brief.title.text !== 'string') return false;
    if (!brief.objective || typeof brief.objective.text !== 'string') return false;
    if (!brief.progress || !Array.isArray(brief.progress.items)) return false;
    if (!brief.plan || !Array.isArray(brief.plan.steps)) return false;
    if (!brief.outcome || typeof brief.outcome.execution !== 'string') return false;
    if (!Array.isArray(brief.needs_you)) return false;
    return true;
  }

  var PROGRESS_LABEL = {
    waiting: '等待首个阶段成果',
    silent: '暂未收到阶段成果',
    paused: '执行中断，等待你核对后恢复',
    reported: '最近阶段成果',
    stale: '阶段成果已有一段时间没更新',
    none: '没有阶段成果'
  };

  // Records store ISO UTC. Operators read local time, so an ISO stamp is shown
  // as local HH:MM (with the date when it is not today). Anything unparseable is
  // shown verbatim instead of being silently dropped.
  function stamp(value) {
    var raw = text(value, 40);
    if (!raw) return '';
    var when = new Date(raw);
    if (isNaN(when.getTime())) return raw;
    var now = new Date();
    var sameDay = when.toDateString() === now.toDateString();
    var hh = String(when.getHours()).padStart(2, '0');
    var mm = String(when.getMinutes()).padStart(2, '0');
    if (sameDay) return hh + ':' + mm;
    var month = when.getMonth() + 1;
    var day = when.getDate();
    return month + '月' + day + '日 ' + hh + ':' + mm;
  }

  function progressBody(brief) {
    var progress = brief.progress;
    var items = progress.items || [];
    if (!items.length) {
      var note = text(progress.note) || PROGRESS_LABEL[progress.state] || '暂无阶段成果';
      return '<p class="md-brief-line">' + esc(note) + '</p>';
    }
    var rows = items.slice(-3).map(function (item) {
      var at = stamp(item && item.at);
      return '<li><span>' + esc(text(item && item.text)) + '</span>' +
        (at ? '<small>' + esc(at) + '</small>' : '') + '</li>';
    }).join('');
    return '<ul class="md-brief-stages">' + rows + '</ul>';
  }

  function planBody(brief) {
    var steps = (brief.plan.steps || []).slice(0, MAX_STEPS).map(function (step) {
      return '<li>' + esc(text(step)) + '</li>';
    }).join('');
    if (!steps) {
      return '<p class="md-brief-line muted">' + esc(text(brief.plain && brief.plain.plan && brief.plain.plan.join(''), MAX_LINE) ||
        '派发时没有明确记录总体计划') + '</p>';
    }
    return '<ol class="md-brief-plan">' + steps + '</ol>';
  }

  function needsYou(brief) {
    var rows = (brief.needs_you || []).filter(function (item) {
      return item && (item.kind === 'question' || item.kind === 'blocking');
    });
    if (!rows.length) return '';
    var body = rows.map(function (item) {
      var tone = item.kind === 'question' ? 'question' : 'blocking';
      return '<li class="md-brief-need ' + tone + '"><strong>' +
        esc(text(item.label, 120)) + '</strong>' +
        (item.detail ? '<span>' + esc(text(item.detail, 240)) + '</span>' : '') + '</li>';
    }).join('');
    return '<section class="md-brief-needs" aria-label="需要你处理">' +
      '<h4>需要你处理</h4><ul>' + body + '</ul></section>';
  }

  function outcomeRow(brief) {
    var outcome = brief.outcome || {};
    var tone = outcome.acceptance === 'accepted' ? 'success'
      : outcome.execution === 'failed' ? 'danger'
      : outcome.execution === 'running' ? 'accent' : 'neutral';
    return '<div class="md-brief-outcome ' + esc(tone) + '">' +
      '<span><small>执行</small>' + esc(text(outcome.execution_label, 40)) + '</span>' +
      '<span><small>验收</small>' + esc(text(outcome.acceptance_label, 40)) + '</span>' +
      '</div>';
  }

  function titleText(brief) {
    var title = brief.title || {};
    var shown = text(title.text, MAX_TITLE);
    if (shown) return shown;
    return text(brief.plain && brief.plain.title, MAX_TITLE) || '标题未记录';
  }

  function render(brief) {
    if (!valid(brief)) return '';
    var title = titleText(brief);
    var titleNote = brief.title && brief.title.state === 'missing' ? '（未记录）' : '';
    var titleSource = brief.title && brief.title.state === 'legacy_prompt_line'
      ? '<span class="md-brief-note">旧任务按原提示首行显示</span>' : '';
    var objective = text(brief.objective && brief.objective.text) ||
      '派发时没有明确记录目标';
    var objectiveNote = brief.objective && brief.objective.state === 'missing'
      ? '（未记录）' : '';
    return '<section class="md-task-brief" aria-label="任务动态首屏" data-brief-task="' +
      esc(brief.task_id || '') + '">' +
      '<header class="md-brief-head"><h3 title="' + esc(title) + '">' + esc(title) +
      titleNote + '</h3>' + titleSource + '</header>' +
      '<div class="md-brief-grid">' +
      '<div class="md-brief-field"><span class="md-brief-label">当前目标</span>' +
      '<p>' + esc(objective) + objectiveNote + '</p></div>' +
      '<div class="md-brief-field"><span class="md-brief-label">执行进展</span>' +
      progressBody(brief) + '</div>' +
      '<div class="md-brief-field"><span class="md-brief-label">总体计划</span>' +
      planBody(brief) + '</div>' +
      '</div>' + outcomeRow(brief) + needsYou(brief) + '</section>';
  }

  var PROGRESS_SHORT = {
    waiting: '等待执行端发出第一条阶段成果',
    silent: '暂未收到阶段成果',
    paused: '执行中断，等待你核对后恢复',
    reported: '',
    stale: '阶段成果已有一段时间没更新',
    none: '这次任务没有收到阶段成果'
  };

  /**
   * One plain line for a task card: what it is for, and how far it got.
   *
   * This is the same projection as ``render``; it never shows tool names,
   * commands, prompts, tokens or per-step statistics, so a card stays readable
   * and the raw record only appears after the operator opens the details.
   */
  function summary(brief) {
    if (!valid(brief)) return null;
    var progress = brief.progress || {};
    var items = Array.isArray(progress.items) ? progress.items : [];
    var line = '';
    if (items.length) {
      line = text(items[items.length - 1].text);
    } else {
      line = PROGRESS_SHORT[progress.state] || text(progress.note) || '暂无阶段成果';
    }
    return {
      title: titleText(brief),
      title_legacy: !!(brief.title && brief.title.state === 'legacy_prompt_line'),
      title_missing: !!(brief.title && brief.title.state === 'missing'),
      goal: text(brief.objective && brief.objective.text) || '派发时没有明确记录目标',
      progress: line,
      progress_items: items.length,
      execution_label: text(brief.outcome && brief.outcome.execution_label, 40),
      acceptance_label: text(brief.outcome && brief.outcome.acceptance_label, 40),
      needs_you: (brief.needs_you || []).filter(function (item) {
        return item && (item.kind === 'question' || item.kind === 'blocking');
      }).length
    };
  }

  var api = { valid: valid, render: render, summary: summary, MAX_TITLE: MAX_TITLE };
  root.ModelDeskTaskBrief = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
