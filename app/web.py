"""Lightweight built-in Chinese web dashboard for sub2api-guard (stdlib only)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from app.guard import AccountGuard

HTML_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Sub2API 账号测智商面板</title>
<style>
  :root { color-scheme: dark; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", sans-serif; }
  body { margin: 0; padding: 20px; background: #0f172a; color: #e2e8f0; }
  .wrap { max-width: 1280px; margin: 0 auto; }
  h1 { font-size: 20px; margin: 0 0 6px; }
  .sub { font-size: 13px; color: #94a3b8; margin-bottom: 14px; display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  .pill { padding: 3px 10px; border-radius: 999px; font-size: 12px; font-weight: 600; background: #1e293b; border: 1px solid #334155; }
  .pill.dry { background: #422006; border-color: #a16207; color: #fde047; }
  .pill.live { background: #052e16; border-color: #15803d; color: #86efac; }
  .bar { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 14px; align-items: center; }
  .selector-box { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 12px; color: #cbd5e1; background: #111827; border: 1px solid #334155; padding: 5px 10px; border-radius: 8px; }
  select, input[type="number"], input[type="text"] { background: #0f172a; color: #e2e8f0; border: 1px solid #334155; border-radius: 6px; padding: 4px 6px; font-size: 12px; }
  input.model-input { width: 138px; }
  button { cursor: pointer; border: 1px solid #334155; background: #1e293b; color: #e2e8f0; padding: 6px 12px; border-radius: 8px; font-size: 13px; white-space: nowrap; }
  button:hover:not(:disabled) { background: #334155; }
  button.primary { background: #2563eb; border-color: #3b82f6; color: #fff; }
  button.primary:hover:not(:disabled) { background: #1d4ed8; }
  button.warn { background: #7f1d1d; border-color: #b91c1c; color: #fecaca; }
  button.ok { background: #14532d; border-color: #16a34a; color: #bbf7d0; }
  button:disabled { opacity: .5; cursor: not-allowed; }
  .settings-card { background: #111827; border: 1px solid #334155; border-radius: 12px; padding: 14px 16px; margin-bottom: 16px; display: none; }
  .settings-card.open { display: block; }
  .settings-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 12px; font-size: 13px; margin-bottom: 12px; }
  .group-settings { background: #0b1220; border: 1px solid #1e293b; border-radius: 10px; padding: 12px; margin-bottom: 12px; }
  .group-settings-row { display: flex; flex-wrap: wrap; gap: 12px; align-items: flex-end; }
  .group-settings-row .field { justify-content: flex-start; }
  .group-settings-row input, .group-settings-row select, .group-settings-row button { height: 32px; box-sizing: border-box; }
  .group-cycle-hint { margin-top: 8px; color: #94a3b8; font-size: 12px; }
  .field { display: flex; flex-direction: column; gap: 5px; }
  .field label { color: #cbd5e1; font-size: 12px; }
  .field .hint { color: #94a3b8; font-size: 11px; line-height: 1.4; }
  .check-line { display: flex; align-items: center; gap: 6px; font-size: 13px; color: #e2e8f0; }
  .card { background: #111827; border: 1px solid #1f2937; border-radius: 12px; padding: 14px 16px; margin-bottom: 18px; }
  .card-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 10px; flex-wrap: wrap; }
  .card h2 { font-size: 15px; margin: 0; color: #f1f5f9; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .head-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  table { width: 100%; table-layout: fixed; border-collapse: collapse; font-size: 13px; }
  th, td { text-align: left; padding: 9px 10px; border-bottom: 1px solid #1f2937; vertical-align: middle; overflow-wrap: anywhere; }
  th { color: #94a3b8; font-weight: 500; white-space: nowrap; }
  td.nowrap { white-space: nowrap; overflow-wrap: normal; }
  th.col-account, td.col-account { width: 22%; }
  th.col-sched, td.col-sched { width: 7%; }
  th.col-conc, td.col-conc { width: 7%; }
  th.col-score, td.col-score { width: 11%; }
  th.col-latency, td.col-latency { width: 7%; }
  th.col-time, td.col-time { width: 12%; }
  th.col-result, td.col-result { width: 19%; }
  th.col-action, td.col-action { width: 15%; text-align: right; }
  .account-cell { display: flex; align-items: center; gap: 6px; min-width: 0; max-width: 100%; cursor: pointer; }
  .account-id { flex-shrink: 0; font-weight: 700; color: #f8fafc; }
  .account-name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: #e2e8f0; }
  .account-cell:hover .account-name { color: #93c5fd; text-decoration: underline dotted; }
  .recover-hint { margin-top: 3px; font-size: 11px; color: #93c5fd; }
  .status-line { display: inline-flex; align-items: center; gap: 6px; flex-wrap: nowrap; }
  .sched-dot { display: inline-flex; align-items: center; gap: 5px; font-size: 12px; color: #cbd5e1; white-space: nowrap; }
  .dot { width: 7px; height: 7px; border-radius: 50%; display: inline-block; flex-shrink: 0; }
  .dot.ok { background: #22c55e; box-shadow: 0 0 6px rgba(34,197,94,.6); }
  .dot.bad { background: #ef4444; }
  .dot.wait { background: #60a5fa; animation: pulse 1.2s ease-in-out infinite; }
  @keyframes pulse { 0%, 100% { opacity: 1; } 50% { opacity: .35; } }
  .live-timer { color: #60a5fa; font-weight: 700; font-variant-numeric: tabular-nums; white-space: nowrap; }
  .tag { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; white-space: nowrap; border: 1px solid transparent; }
  .tag.ok { background: rgba(20,83,45,.55); border-color: rgba(34,197,94,.35); color: #86efac; }
  .tag.warn { background: rgba(66,32,6,.6); border-color: rgba(250,204,21,.35); color: #fde047; }
  .tag.bad { background: rgba(69,10,10,.6); border-color: rgba(248,113,113,.35); color: #fca5a5; }
  .tag.wait { background: rgba(30,58,138,.6); border-color: rgba(96,165,250,.4); color: #93c5fd; }
  .tag.muted-tag { background: rgba(30,41,59,.7); border-color: rgba(71,85,105,.5); color: #cbd5e1; }
  .score-hi { color: #4ade80; font-weight: 700; white-space: nowrap; }
  .score-mid { color: #facc15; font-weight: 700; white-space: nowrap; }
  .score-low { color: #f87171; font-weight: 700; white-space: nowrap; }
  .muted { color: #94a3b8; font-size: 12px; }
  .actions { display: flex; gap: 6px; flex-wrap: nowrap; justify-content: flex-end; }
  .msg { font-size: 12px; color: #93c5fd; margin-left: 6px; }
  @media (max-width: 900px) { table { display: block; overflow-x: auto; } }
</style>
</head>
<body>
<div class="wrap">
  <h1>Sub2API 账号测智商与巡检面板</h1>
  <div class="sub" id="meta">加载中…</div>
  <div class="bar">
    <button onclick="loadData(true)">刷新列表</button>
    <div class="selector-box">
      <span>测试模型</span>
      <input type="text" id="modelInput" class="model-input" list="modelOptions" placeholder="如 gpt-6.3-astra" />
      <datalist id="modelOptions"></datalist>
      <span>推理强度</span>
      <select id="effortSelect">
        <option value="low">低</option>
        <option value="medium">中</option>
        <option value="high">高</option>
        <option value="xhigh">超高</option>
      </select>
      <span style="color:#475569;">|</span>
      <span>题库与难度</span>
      <select id="levelSelect">
        <option value="quick">轻量（12题）</option>
        <option value="standard">标准（23题）</option>
        <option value="full">完整（46题）</option>
      </select>
    </div>
    <button onclick="toggleSettings()">全局设置</button>
    <button onclick="updateRepo()">更新上游题库</button>
    <span class="msg" id="toast"></span>
  </div>

  <div class="settings-card" id="settingsCard">
    <div class="settings-grid">
      <div class="field">
        <label class="check-line"><input type="checkbox" id="cfgDryRun" /> 试跑模式（只测不真暂停调度）</label>
        <span class="hint">确认打分准确后取消勾选，才会真正自动暂停异常账号</span>
      </div>
      <div class="field">
        <label class="check-line"><input type="checkbox" id="cfgAutoRecover" /> 暂停后冷却到期自动复测并加回调度</label>
        <span class="hint">开启后满冷却时间会在本组定时轮巡中优先复测，单次通过立刻恢复调度（不换组）；关闭则保持暂停等你手动恢复</span>
      </div>
      <div class="field">
        <label for="cfgRecoverHours">暂停后多久自动复测（小时）</label>
        <input type="number" id="cfgRecoverHours" min="0.5" max="168" step="0.5" />
        <span class="hint">从上次测试/暂停起算，满时间后自动复测；若仍不通过则再等下一轮冷却（默认 6 小时）</span>
      </div>
      <div class="field">
        <label for="cfgDowngradeAction">测出降智时的处理方式</label>
        <select id="cfgDowngradeAction">
          <option value="pause">直接暂停调度（推荐，发现立刻止损）</option>
          <option value="recheck_then_pause">先立刻插队复测 1 次，仍降智再暂停</option>
        </select>
        <span class="hint">限流与 401 认证失效始终直接暂停；全程只开关调度，绝不改动所属分组与代理 IP</span>
      </div>
      <div class="field">
        <label for="cfgIntervalMin">默认每测 1 个号的间隔（分钟）</label>
        <input type="number" id="cfgIntervalMin" min="5" max="1440" step="5" />
        <span class="hint">定时轮巡是按间隔逐个轮流跑：例如 7 个号、30 分钟测 1 个，约 3.5 小时轮完一圈；各分组可在“本组设置”单独覆盖</span>
      </div>
      <div class="field">
        <label for="cfgPassScore">智商及格线（0–100 分）</label>
        <input type="number" id="cfgPassScore" min="1" max="100" step="1" />
        <span class="hint">低于此分数标为“降智”，默认 75 分</span>
      </div>
      <div class="field">
        <label for="cfgFailStreak">超时/普通报错连续几次才暂停</label>
        <input type="number" id="cfgFailStreak" min="1" max="10" step="1" />
        <span class="hint">仅针对超时、响应偏慢等偶发异常，防网络波动误杀，默认 2 次</span>
      </div>
      <div class="field">
        <label for="cfgMinActive">主力号池最少保留几个号</label>
        <input type="number" id="cfgMinActive" min="0" max="50" step="1" />
        <span class="hint">安全阀，防止整体波动时清空号池，默认 2 个</span>
      </div>
    </div>
    <button class="primary" onclick="saveSettings()">保存全局设置</button>
    <button onclick="toggleSettings()">收起</button>
  </div>

  <div id="sections"></div>
</div>

<script>
const toast = (t) => { document.getElementById('toast').textContent = t || ''; };
const scoreClass = (s) => s === null || s === undefined ? '' : (s >= 75 ? 'score-hi' : (s >= 50 ? 'score-mid' : 'score-low'));
const LEVEL_ZH = { quick: '轻量（12题）', standard: '标准（23题）', full: '完整（46题）' };
const EFFORT_ZH = { low: '低', medium: '中', high: '高', xhigh: '超高' };
const fmtLevel = (v) => LEVEL_ZH[v] || v;
const fmtEffort = (v) => EFFORT_ZH[v] || v;
let settingsLoaded = false;
let openGroupSettings = new Set();
let groupDrafts = {};
let lastModelOptionsKey = '';
let pendingStarts = {}; // accountId -> { timer, countdownTimer, seconds, params }
let activeTimers = {}; // accountId -> started unix seconds
let accountBusyMap = {}; // accountId -> boolean

function fmtElapsed(sec) {
  const s = Math.max(0, Math.floor(sec));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${m}:${String(r).padStart(2, '0')}`;
}

function tickLiveTimers() {
  const nowSec = Date.now() / 1000;
  document.querySelectorAll('[data-timer-id]').forEach(el => {
    const id = el.getAttribute('data-timer-id');
    const started = activeTimers[id];
    if (started) {
      el.textContent = fmtElapsed(nowSec - started);
    }
  });
}

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

function shortAccountName(name) {
  const s = String(name ?? '').trim();
  const at = s.indexOf('@');
  return at > 0 ? s.slice(0, at) : s;
}

async function copyAccountName(text) {
  if (!text) return;
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
    } else {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.focus();
      ta.select();
      document.execCommand('copy');
      document.body.removeChild(ta);
    }
    toast(`已复制完整账号：${text}`);
  } catch (e) {
    toast('复制失败，请手动选中复制');
  }
}

function fmtRelative(ts) {
  if (!ts || ts <= 0) return '';
  const diff = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (diff < 60) return `${diff} 秒前`;
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
  return `${Math.floor(diff / 86400)} 天前`;
}

function fmtCycle(min, count) {
  if (!count || count <= 0) return '本组暂无账号';
  const totalMin = min * count;
  if (totalMin < 60) return `每 ${min} 分钟测 1 个，约 ${totalMin} 分钟轮完一整圈`;
  const hrs = (totalMin / 60).toFixed(1).replace(/\.0$/, '');
  return `每 ${min} 分钟测 1 个，约 ${hrs} 小时轮完一整圈`;
}

function statusBadge(secStatus) {
  if (secStatus === 'active') return '<span class="tag ok">启用中</span>';
  if (secStatus === 'inactive') return '<span class="tag bad">已停用</span>';
  return '<span class="tag muted-tag">未分组</span>';
}

function healthTag(label, kind) {
  const cls = kind === 'ok' ? 'ok' : (kind === 'warn' ? 'warn' : (kind === 'bad' ? 'bad' : 'muted-tag'));
  return `<span class="tag ${cls}">${esc(label || '未测')}</span>`;
}

function toggleSettings() {
  document.getElementById('settingsCard').classList.toggle('open');
}

function toggleGroupSettings(gkey) {
  if (openGroupSettings.has(gkey)) {
    openGroupSettings.delete(gkey);
  } else {
    openGroupSettings.add(gkey);
  }
  loadData(true);
}

function captureDraft(gkey) {
  const card = document.getElementById(`gs-${gkey}`);
  if (!card) return;
  groupDrafts[gkey] = {
    interval_minutes: parseInt(card.querySelector('.gs-interval').value, 10) || 30,
    model: card.querySelector('.gs-model').value.trim(),
    level: card.querySelector('.gs-level').value,
    reasoning_effort: card.querySelector('.gs-effort').value,
  };
}

function renderSection(sec) {
  const rows = sec.accounts || [];
  const gkey = sec.key;
  const gs = groupDrafts[gkey] || sec.group_settings || {};
  const autoTag = sec.auto_enabled ? '<span class="tag wait">定时轮巡：开</span>' : '<span class="tag muted-tag">定时轮巡：关</span>';
  const cycleHint = fmtCycle(gs.interval_minutes || 30, rows.length);
  const customMode = (sec.group_settings && sec.group_settings.customized) ? '独立' : '默认';
  const customTag = `
    <span class="tag muted-tag">${customMode}配置</span>
    <span class="tag muted-tag">模型：${esc(gs.model)}（推理：${esc(fmtEffort(gs.reasoning_effort))}）</span>
    <span class="tag muted-tag">题库：${esc(fmtLevel(gs.level))}</span>
    <span class="tag muted-tag">间隔：每 ${gs.interval_minutes} 分钟</span>`;
  const autoBtn = sec.auto_enabled
    ? `<button class="warn" title="关闭后停止按间隔自动轮流测试本组账号" onclick="setGroupAuto('${gkey}', false)">关闭定时轮巡</button>`
    : `<button class="ok" title="开启后按本组间隔逐个轮流测试，不会立刻全测" onclick="setGroupAuto('${gkey}', true)">开启定时轮巡</button>`;
  const runOnceBtn = `<button class="primary" title="立刻将本组全部账号依次加入测试队列各测一次" onclick="probeGroupOnce('${gkey}')">整组测一轮</button>`;
  const setBtn = `<button onclick="toggleGroupSettings('${gkey}')">${openGroupSettings.has(gkey) ? '收起本组设置' : '本组设置'}</button>`;

  const gsHtml = openGroupSettings.has(gkey) ? `
    <div class="group-settings" id="gs-${gkey}">
      <div class="group-settings-row">
        <div class="field">
          <label>每测 1 个号的间隔（分钟）</label>
          <input type="number" class="gs-interval" min="5" max="1440" step="5" value="${gs.interval_minutes || 30}" oninput="captureDraft('${gkey}')" />
        </div>
        <div class="field">
          <label>本组测试模型</label>
          <input type="text" class="gs-model model-input" list="modelOptions" value="${esc(gs.model || '')}" oninput="captureDraft('${gkey}')" />
        </div>
        <div class="field">
          <label>本组推理强度</label>
          <select class="gs-effort" onchange="captureDraft('${gkey}')">
            <option value="low" ${gs.reasoning_effort === 'low' ? 'selected' : ''}>低</option>
            <option value="medium" ${gs.reasoning_effort === 'medium' ? 'selected' : ''}>中</option>
            <option value="high" ${gs.reasoning_effort === 'high' ? 'selected' : ''}>高</option>
            <option value="xhigh" ${gs.reasoning_effort === 'xhigh' ? 'selected' : ''}>超高</option>
          </select>
        </div>
        <div class="field">
          <label>本组题库与难度</label>
          <select class="gs-level" onchange="captureDraft('${gkey}')">
            <option value="quick" ${gs.level === 'quick' ? 'selected' : ''}>轻量（12题）</option>
            <option value="standard" ${gs.level === 'standard' ? 'selected' : ''}>标准（23题）</option>
            <option value="full" ${gs.level === 'full' ? 'selected' : ''}>完整（46题）</option>
          </select>
        </div>
        <button class="primary" onclick="saveGroupSettings('${gkey}')">保存本组设置</button>
      </div>
      <div class="group-cycle-hint">${cycleHint}</div>
    </div>` : '';

  const bodyHtml = rows.length ? rows.map(r => {
    let dotCls = r.schedulable ? 'ok' : 'bad';
    let schedText = r.schedulable ? '调度中' : '已暂停';
    if (r.testing) {
      dotCls = 'wait';
      schedText = '检测中';
    } else if (r.queued) {
      dotCls = 'wait';
      schedText = '排队中';
    }
    const schedHtml = `<span class="sched-dot"><span class="dot ${dotCls}"></span>${schedText}</span>`;
    const concLimit = r.concurrency > 0 ? String(r.concurrency) : '不限';
    const concCur = Number(r.current_concurrency || 0);
    let concCls = 'muted-tag';
    let concTitle = '当前空闲';
    if (r.busy) {
      concCls = 'warn';
      concTitle = '并发已满，该账号正在使用中';
    } else if (concCur > 0) {
      concCls = 'wait';
      concTitle = '当前有活跃请求';
    }
    const concHtml = `<span class="tag ${concCls}" title="${concTitle}">${concCur}/${concLimit}</span>`;
    const scorePart = r.last_score !== null && r.last_score !== undefined
      ? `<span class="${scoreClass(r.last_score)}">${r.last_score} 分</span>`
      : '';
    const hTag = r.testing
      ? `<span class="tag wait">运行 <span data-timer-id="${r.id}">${fmtElapsed(Date.now() / 1000 - (r.testing_started_ts || Date.now() / 1000))}</span></span>`
      : healthTag(r.health_label, r.health_kind);
    const stateScoreHtml = `<div class="status-line">${hTag}${scorePart}</div>`;
    const lat = r.testing
      ? `<span class="live-timer" data-timer-id="${r.id}">${fmtElapsed(Date.now() / 1000 - (r.testing_started_ts || Date.now() / 1000))}</span>`
      : (r.last_latency ? `${r.last_latency}s` : '-');
    const lastTimeHtml = r.last_tested_at
      ? `<div>${esc(r.last_tested_at)}</div><div class="muted">${fmtRelative(r.last_test_ts)}</div>`
      : '<span class="muted">从未检测</span>';
    const res = esc(r.last_result || '尚未检测');
    const recHintHtml = r.recover_hint ? `<div class="recover-hint">${esc(r.recover_hint)}</div>` : '';
    const toggleBtn = r.schedulable
      ? `<button class="warn" title="暂停该账号在主程序中的调度（不影响测智商）" onclick="toggleSched(${r.id}, false)">暂停调度</button>`
      : `<button class="ok" title="恢复该账号在主程序中的调度" onclick="toggleSched(${r.id}, true)">恢复调度</button>`;
    const pending = pendingStarts[r.id];
    const actionProbeBtn = pending
      ? `<button class="warn" onclick="cancelPendingStart(${r.id})">取消 (${pending.seconds}s)</button>`
      : (r.testing
        ? `<button class="warn" onclick="cancelProbe(${r.id})">终止测试</button>`
        : (r.queued
          ? `<button class="warn" onclick="cancelProbe(${r.id})">取消排队</button>`
          : `<button class="primary" onclick="probeOne(${r.id})">开始测试</button>`));
    return `<tr>
      <td class="col-account"><div class="account-cell" title="${esc(r.name)}（点击复制完整账号）" data-copy="${esc(r.name)}" onclick="copyAccountName(this.dataset.copy)"><span class="account-id">#${r.id}</span><span class="account-name">${esc(shortAccountName(r.name))}</span></div></td>
      <td class="col-sched nowrap">${schedHtml}</td>
      <td class="col-conc nowrap">${concHtml}</td>
      <td class="col-score nowrap">${stateScoreHtml}</td>
      <td class="col-latency nowrap">${lat}</td>
      <td class="col-time nowrap">${lastTimeHtml}</td>
      <td class="col-result"><div>${res}</div>${recHintHtml}</td>
      <td class="col-action nowrap"><div class="actions">
        ${actionProbeBtn}
        ${toggleBtn}
      </div></td>
    </tr>`;
  }).join('') : '<tr><td colspan="8" class="muted">暂无账号</td></tr>';

  return `<div class="card">
    <div class="card-head">
      <h2>${esc(sec.name)}（${rows.length} 个） ${statusBadge(sec.status)} ${autoTag} ${customTag}</h2>
      <div class="head-actions">
        ${setBtn}
        ${runOnceBtn}
        ${autoBtn}
      </div>
    </div>
    ${gsHtml}
    <table>
      <thead>
        <tr>
          <th class="col-account">账号</th><th class="col-sched">调度</th><th class="col-conc">并发</th><th class="col-score">状态 / 得分</th><th class="col-latency">耗时</th><th class="col-time">上次检测时间</th><th class="col-result">最近结果</th><th class="col-action">操作</th>
        </tr>
      </thead>
      <tbody>${bodyHtml}</tbody>
    </table>
  </div>`;
}

function applySettingsToForm(s) {
  document.getElementById('cfgDryRun').checked = !!s.dry_run;
  document.getElementById('cfgAutoRecover').checked = !!s.auto_recover;
  document.getElementById('cfgRecoverHours').value = s.recover_cooldown_hours;
  document.getElementById('cfgIntervalMin').value = s.check_interval_minutes;
  document.getElementById('cfgPassScore').value = s.iq_pass_score;
  document.getElementById('cfgDowngradeAction').value = s.downgrade_action || 'pause';
  document.getElementById('cfgFailStreak').value = s.fail_streak_to_pause;
  document.getElementById('cfgMinActive').value = s.min_active_accounts;
  document.getElementById('modelInput').value = s.model || 'gpt-6.3-astra';
  document.getElementById('levelSelect').value = s.ccfp_level || 'quick';
  document.getElementById('effortSelect').value = s.ccfp_reasoning_effort || 'high';
}

async function loadData(force = false) {
  try {
    // Do not clobber inputs while user is editing a group settings box on background poll
    if (!force && openGroupSettings.size > 0 && document.activeElement && document.activeElement.closest('.group-settings')) {
      return;
    }
    const res = await fetch('/api/status');
    const d = await res.json();
    const s = d.settings || {};
    const models = d.available_models || [];
    const mKey = models.join(',');
    if (mKey !== lastModelOptionsKey) {
      document.getElementById('modelOptions').innerHTML = models.map(m => `<option value="${esc(m)}"></option>`).join('');
      lastModelOptionsKey = mKey;
    }
    if (!settingsLoaded) {
      applySettingsToForm(s);
      settingsLoaded = true;
    }
    const modePill = s.dry_run
      ? '<span class="pill dry">试跑模式（只测不暂停）</span>'
      : '<span class="pill live">正式模式（异常自动暂停）</span>';
    const dgPill = s.downgrade_action === 'recheck_then_pause'
      ? '<span class="pill">降智策略：先即时复测 1 次</span>'
      : '<span class="pill">降智/限流/401：直接暂停</span>';
    const recPill = s.auto_recover
      ? `<span class="pill">冷却复测恢复：开（满 ${s.recover_cooldown_hours} 小时复测）</span>`
      : '<span class="pill">冷却复测恢复：关（需手动恢复）</span>';
    document.getElementById('meta').innerHTML =
      `${modePill}
       <span class="pill">默认模型：${esc(s.model)}</span>
       <span class="pill">上游题库：v${esc(d.ccfp_version)}</span>
       <span class="pill">默认间隔：每 ${s.check_interval_minutes} 分钟测 1 个号</span>
       <span class="pill">及格线：${s.iq_pass_score} 分</span>
       <span class="pill">保底留号：${s.min_active_accounts} 个</span>
       ${dgPill}
       ${recPill}`;
    const nextTimers = {};
    const nextBusy = {};
    (d.group_sections || []).forEach(sec => {
      (sec.accounts || []).forEach(r => {
        nextBusy[String(r.id)] = !!r.busy;
        if (r.testing && r.testing_started_ts > 0) {
          nextTimers[String(r.id)] = r.testing_started_ts;
        }
      });
    });
    activeTimers = nextTimers;
    accountBusyMap = nextBusy;
    document.getElementById('sections').innerHTML = (d.group_sections || []).map(renderSection).join('');
    tickLiveTimers();
  } catch (e) {
    toast('刷新失败：' + e.message);
  }
}

function chosenProbeParams() {
  return {
    model: document.getElementById('modelInput').value.trim(),
    level: document.getElementById('levelSelect').value,
    reasoning_effort: document.getElementById('effortSelect').value,
  };
}

function probeOne(id) {
  if (pendingStarts[id]) return;
  if (accountBusyMap[String(id)]) {
    toast(`账号 #${id}：该账号正在使用中，等释放后再测`);
    return;
  }
  const p = chosenProbeParams();
  const entry = { seconds: 3, params: p, timer: null, countdownTimer: null };
  pendingStarts[id] = entry;
  toast(`账号 #${id} 将在 3 秒后开始测试，再点“取消”可撤回…`);
  entry.countdownTimer = setInterval(() => {
    entry.seconds -= 1;
    if (entry.seconds > 0) {
      toast(`账号 #${id} 将在 ${entry.seconds} 秒后开始测试，再点“取消”可撤回…`);
      loadData(true);
    }
  }, 1000);
  entry.timer = setTimeout(async () => {
    clearInterval(entry.countdownTimer);
    delete pendingStarts[id];
    const res = await fetch(`/api/accounts/${id}/probe`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(p),
    });
    const d = await res.json();
    if (d.busy) {
      toast(`账号 #${id}：${d.error || '该账号正在使用中'}`);
    } else if (d.enqueued) {
      toast(`已提交账号 #${id} 测试（${p.model} · ${fmtLevel(p.level)} · ${fmtEffort(p.reasoning_effort)}）…`);
    } else {
      toast(`账号 #${id} 已在测试或排队中`);
    }
    await loadData(true);
  }, 3000);
  loadData(true);
}

function cancelPendingStart(id) {
  const entry = pendingStarts[id];
  if (!entry) return;
  clearTimeout(entry.timer);
  clearInterval(entry.countdownTimer);
  delete pendingStarts[id];
  toast(`已取消账号 #${id} 的测试（未发送任何请求）`);
  loadData(true);
}

async function cancelProbe(id) {
  const res = await fetch(`/api/accounts/${id}/cancel`, { method: 'POST' });
  const d = await res.json();
  if (d.status === 'cancelling') {
    toast(`正在终止账号 #${id} 的测试…`);
  } else if (d.status === 'dequeued') {
    toast(`已取消账号 #${id} 的排队`);
  } else {
    toast(`账号 #${id} 当前没有运行中或排队中的测试`);
  }
  await loadData(true);
}

async function probeGroupOnce(gkey) {
  const res = await fetch(`/api/groups/${gkey}/probe-once`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({}),
  });
  const d = await res.json();
  if (d.skipped_busy > 0) {
    toast(`已将 ${d.queued} 个空闲账号加入测试队列（跳过 ${d.skipped_busy} 个正在使用中的账号）`);
  } else {
    toast(`已按本组配置把 ${d.queued} 个账号加入测试队列`);
  }
  await loadData(true);
}

async function setGroupAuto(gkey, enabled) {
  await fetch(`/api/groups/${gkey}/auto`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ enabled }),
  });
  toast(enabled ? '已开启该分组定时轮巡（按间隔逐个轮流测）' : '已关闭该分组定时轮巡');
  await loadData(true);
}

async function saveGroupSettings(gkey) {
  captureDraft(gkey);
  const payload = groupDrafts[gkey] || {};
  const res = await fetch(`/api/groups/${gkey}/settings`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  const d = await res.json();
  if (d.ok) {
    delete groupDrafts[gkey];
    toast('本组设置已保存并立即生效');
    await loadData(true);
  } else {
    toast('保存失败：' + (d.error || '未知错误'));
  }
}

async function saveSettings() {
  const payload = {
    dry_run: document.getElementById('cfgDryRun').checked,
    auto_recover: document.getElementById('cfgAutoRecover').checked,
    recover_cooldown_hours: parseFloat(document.getElementById('cfgRecoverHours').value),
    check_interval_minutes: parseInt(document.getElementById('cfgIntervalMin').value, 10),
    iq_pass_score: parseInt(document.getElementById('cfgPassScore').value, 10),
    downgrade_action: document.getElementById('cfgDowngradeAction').value,
    fail_streak_to_pause: parseInt(document.getElementById('cfgFailStreak').value, 10),
    min_active_accounts: parseInt(document.getElementById('cfgMinActive').value, 10),
    model: document.getElementById('modelInput').value.trim(),
    ccfp_level: document.getElementById('levelSelect').value,
    ccfp_reasoning_effort: document.getElementById('effortSelect').value,
  };
  const res = await fetch('/api/settings', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  const d = await res.json();
  if (d.ok) {
    applySettingsToForm(d.settings);
    toast('全局设置已保存并立即生效');
    await loadData(true);
  } else {
    toast('保存失败：' + (d.error || '未知错误'));
  }
}

async function toggleSched(id, sched) {
  await fetch(`/api/accounts/${id}/schedulable`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ schedulable: sched }),
  });
  toast(sched ? `已恢复账号 #${id} 调度` : `已暂停账号 #${id} 调度`);
  await loadData(true);
}

async function updateRepo() {
  toast('正在从 GitHub 拉取最新题库…');
  const res = await fetch('/api/update-probes', { method: 'POST' });
  const d = await res.json();
  toast(d.message || (d.ok ? '更新成功' : '更新失败'));
  await loadData(true);
}

loadData(true);
setInterval(() => loadData(false), 4000);
setInterval(tickLiveTimers, 1000);
</script>
</body>
</html>
"""


def _read_json_body(handler: BaseHTTPRequestHandler) -> dict[str, Any]:
    length = int(handler.headers.get("Content-Length") or "0")
    if length <= 0:
        return {}
    raw = handler.rfile.read(length).decode("utf-8", errors="replace")
    parsed = json.loads(raw)
    return parsed if isinstance(parsed, dict) else {}


def _make_handler(guard: AccountGuard):
    class GuardHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/" or self.path.startswith("/?"):
                raw = HTML_PAGE.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if self.path.startswith("/api/status"):
                try:
                    self._send_json(200, guard.build_dashboard_snapshot())
                except Exception as exc:  # noqa: BLE001
                    self._send_json(500, {"error": str(exc)})
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path == "/api/settings":
                try:
                    body = _read_json_body(self)
                    updated = guard.update_settings(body)
                    self._send_json(200, {"ok": True, "settings": updated})
                except Exception as exc:  # noqa: BLE001
                    self._send_json(400, {"error": str(exc)})
                return
            if self.path == "/api/update-probes":
                ok, msg = guard.refresh_ccfp_repo()
                self._send_json(200 if ok else 500, {"ok": ok, "message": msg})
                return

            parts = self.path.strip("/").split("/")
            # /api/groups/<gkey>/(auto|probe-once|settings)
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "groups":
                gkey = parts[2]
                gid: int | None = None if gkey == "ungrouped" else int(gkey)
                if parts[3] == "auto":
                    body = _read_json_body(self)
                    guard.set_group_auto_enabled(gid, bool(body.get("enabled", False)))
                    self._send_json(200, {"ok": True, "enabled": guard.is_group_auto_enabled(gid)})
                    return
                if parts[3] == "settings":
                    try:
                        body = _read_json_body(self)
                        updated = guard.update_group_settings(gid, body)
                        self._send_json(200, {"ok": True, "group_settings": updated})
                    except Exception as exc:  # noqa: BLE001
                        self._send_json(400, {"error": str(exc)})
                    return
                if parts[3] == "probe-once":
                    body = _read_json_body(self)
                    res_info = guard.enqueue_group_once(
                        gid,
                        model=body.get("model"),
                        level=body.get("level"),
                        reasoning_effort=body.get("reasoning_effort"),
                    )
                    self._send_json(
                        200,
                        {"ok": True, "queued": res_info["queued"], "skipped_busy": res_info["skipped_busy"]},
                    )
                    return

            # /api/accounts/<id>/(probe|schedulable)
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "accounts":
                try:
                    account_id = int(parts[2])
                except ValueError:
                    self._send_json(400, {"error": "invalid account id"})
                    return
                if parts[3] == "probe":
                    body = _read_json_body(self)
                    enqueued, status = guard.enqueue_probe(
                        account_id,
                        model=body.get("model"),
                        level=body.get("level"),
                        reasoning_effort=body.get("reasoning_effort"),
                        check_busy=True,
                    )
                    if status == "busy":
                        self._send_json(200, {"ok": False, "enqueued": False, "busy": True, "error": "该账号正在使用中"})
                    else:
                        self._send_json(200, {"ok": True, "enqueued": enqueued, "busy": False})
                    return
                if parts[3] == "cancel":
                    status = guard.cancel_probe(account_id)
                    self._send_json(200, {"ok": True, "status": status})
                    return
                if parts[3] == "schedulable":
                    try:
                        body = _read_json_body(self)
                        sched = bool(body.get("schedulable", False))
                        guard.manual_set_schedulable(account_id, sched)
                        self._send_json(200, {"ok": True, "schedulable": sched})
                    except Exception as exc:  # noqa: BLE001
                        self._send_json(500, {"error": str(exc)})
                    return

            self._send_json(404, {"error": "not found"})

    return GuardHandler


def start_web_server(guard: AccountGuard, host: str, port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), _make_handler(guard))
    thread = threading.Thread(target=server.serve_forever, name="sub2api-guard-web", daemon=True)
    thread.start()
    return server
