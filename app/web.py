"""Lightweight built-in Chinese web dashboard for sub2api-guard (stdlib only)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from app.guard import AccountGuard

HTML_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Sub2API 账号测智商面板</title>
<style>
  :root { color-scheme: dark; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", sans-serif; }
  body { margin: 0; padding: 20px; background: #0f172a; color: #e2e8f0; }
  .wrap { max-width: 1220px; margin: 0 auto; }
  h1 { font-size: 20px; margin: 0 0 6px; }
  .sub { font-size: 13px; color: #94a3b8; margin-bottom: 16px; display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
  .pill { padding: 3px 10px; border-radius: 999px; font-size: 12px; font-weight: 600; background: #1e293b; border: 1px solid #334155; }
  .pill.dry { background: #422006; border-color: #a16207; color: #fde047; }
  .pill.live { background: #052e16; border-color: #15803d; color: #86efac; }
  .bar { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 18px; align-items: center; }
  button { cursor: pointer; border: 1px solid #334155; background: #1e293b; color: #e2e8f0; padding: 6px 12px; border-radius: 8px; font-size: 13px; white-space: nowrap; }
  button:hover:not(:disabled) { background: #334155; }
  button.primary { background: #2563eb; border-color: #3b82f6; color: #fff; }
  button.primary:hover:not(:disabled) { background: #1d4ed8; }
  button.warn { background: #7f1d1d; border-color: #b91c1c; color: #fecaca; }
  button.ok { background: #14532d; border-color: #16a34a; color: #bbf7d0; }
  button:disabled { opacity: .5; cursor: not-allowed; }
  .card { background: #111827; border: 1px solid #1f2937; border-radius: 12px; padding: 14px 16px; margin-bottom: 18px; }
  .card-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 10px; flex-wrap: wrap; }
  .card h2 { font-size: 15px; margin: 0; color: #f1f5f9; display: flex; align-items: center; gap: 8px; }
  table { width: 100%; table-layout: fixed; border-collapse: collapse; font-size: 13px; }
  th, td { text-align: left; padding: 9px 10px; border-bottom: 1px solid #1f2937; vertical-align: middle; overflow-wrap: anywhere; }
  th { color: #94a3b8; font-weight: 500; white-space: nowrap; }
  td.nowrap { white-space: nowrap; overflow-wrap: normal; }
  th.col-account, td.col-account { width: 22%; }
  th.col-status, td.col-status { width: 9%; }
  th.col-score, td.col-score { width: 8%; }
  th.col-latency, td.col-latency { width: 7%; }
  th.col-time, td.col-time { width: 14%; }
  th.col-result, td.col-result { width: 24%; }
  th.col-action, td.col-action { width: 16%; text-align: right; }
  .tag { display: inline-block; padding: 2px 8px; border-radius: 6px; font-size: 12px; white-space: nowrap; }
  .tag.ok { background: #052e16; color: #86efac; }
  .tag.bad { background: #450a0a; color: #fca5a5; }
  .tag.wait { background: #1e3a8a; color: #93c5fd; }
  .tag.muted-tag { background: #1e293b; color: #cbd5e1; }
  .score-hi { color: #4ade80; font-weight: 700; white-space: nowrap; }
  .score-mid { color: #facc15; font-weight: 700; white-space: nowrap; }
  .score-low { color: #f87171; font-weight: 700; white-space: nowrap; }
  .muted { color: #94a3b8; font-size: 12px; }
  .actions { display: flex; gap: 6px; flex-wrap: nowrap; justify-content: flex-end; }
  .msg { font-size: 12px; color: #93c5fd; margin-left: 8px; }
  @media (max-width: 900px) { table { display: block; overflow-x: auto; } }
</style>
</head>
<body>
<div class="wrap">
  <h1>Sub2API 账号测智商与巡检面板</h1>
  <div class="sub" id="meta">加载中…</div>
  <div class="bar">
    <button onclick="loadData()">刷新列表</button>
    <button class="primary" onclick="probeCooldown()">检测全部冷却 / 未分组号</button>
    <button onclick="updateRepo()">更新上游题库</button>
    <span class="msg" id="toast"></span>
  </div>
  <div id="sections"></div>
</div>

<script>
const toast = (t) => { document.getElementById('toast').textContent = t || ''; };
const scoreClass = (s) => s === null || s === undefined ? '' : (s >= 75 ? 'score-hi' : (s >= 50 ? 'score-mid' : 'score-low'));

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

function fmtRelative(ts) {
  if (!ts || ts <= 0) return '';
  const diff = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (diff < 60) return `${diff} 秒前`;
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
  return `${Math.floor(diff / 86400)} 天前`;
}

function statusBadge(secStatus) {
  if (secStatus === 'active') return '<span class="tag ok">启用中</span>';
  if (secStatus === 'inactive') return '<span class="tag bad">已停用</span>';
  return '<span class="tag muted-tag">未分组</span>';
}

function renderSection(sec) {
  const rows = sec.accounts || [];
  const bodyHtml = rows.length ? rows.map(r => {
    const schedTag = r.testing
      ? '<span class="tag wait">检测中…</span>'
      : (r.queued ? '<span class="tag wait">排队中</span>'
      : (r.rate_limited ? '<span class="tag bad">限流/冷却</span>'
      : (r.schedulable ? '<span class="tag ok">调度中</span>' : '<span class="tag bad">已暂停</span>')));
    const scoreHtml = r.last_score !== null && r.last_score !== undefined
      ? `<span class="${scoreClass(r.last_score)}">${r.last_score} 分</span>`
      : '<span class="muted">未测</span>';
    const lat = r.last_latency ? `${r.last_latency}s` : '-';
    const lastTimeHtml = r.last_tested_at
      ? `<div>${esc(r.last_tested_at)}</div><div class="muted">${fmtRelative(r.last_test_ts)}</div>`
      : '<span class="muted">从未检测</span>';
    const res = esc(r.last_result || '尚未检测');
    const toggleBtn = r.schedulable
      ? `<button class="warn" title="暂停该账号在主程序中的调度（不影响测智商）" onclick="toggleSched(${r.id}, false)">暂停调度</button>`
      : `<button class="ok" title="恢复该账号在主程序中的调度" onclick="toggleSched(${r.id}, true)">恢复调度</button>`;
    return `<tr>
      <td class="col-account"><b>#${r.id}</b> ${esc(r.name)}</td>
      <td class="col-status nowrap">${schedTag}</td>
      <td class="col-score nowrap">${scoreHtml}</td>
      <td class="col-latency nowrap">${lat}</td>
      <td class="col-time nowrap">${lastTimeHtml}</td>
      <td class="col-result">${res}</td>
      <td class="col-action nowrap"><div class="actions">
        <button class="primary" ${r.testing || r.queued ? 'disabled' : ''} onclick="probeOne(${r.id})">立即测智商</button>
        ${toggleBtn}
      </div></td>
    </tr>`;
  }).join('') : '<tr><td colspan="7" class="muted">暂无账号</td></tr>';

  return `<div class="card">
    <div class="card-head">
      <h2>${esc(sec.name)}（${rows.length} 个） ${statusBadge(sec.status)}</h2>
    </div>
    <table>
      <thead>
        <tr>
          <th class="col-account">账号</th><th class="col-status">调度状态</th><th class="col-score">最近得分</th><th class="col-latency">耗时</th><th class="col-time">上次检测时间</th><th class="col-result">最近结果</th><th class="col-action">操作</th>
        </tr>
      </thead>
      <tbody>${bodyHtml}</tbody>
    </table>
  </div>`;
}

async function loadData() {
  try {
    const res = await fetch('/api/status');
    const d = await res.json();
    const modePill = d.dry_run
      ? '<span class="pill dry">试跑模式（只测不暂停）</span>'
      : '<span class="pill live">正式模式（异常自动暂停）</span>';
    document.getElementById('meta').innerHTML =
      `${modePill}
       <span class="pill">模型：${esc(d.model)}</span>
       <span class="pill">上游题库：v${esc(d.ccfp_version)}（${esc(d.ccfp_level)}）</span>
       <span class="pill">及格线：${d.iq_pass_score} 分</span>
       <span class="pill">保底留号：${d.min_active_accounts} 个</span>`;
    const sections = d.group_sections || [];
    document.getElementById('sections').innerHTML = sections.map(renderSection).join('');
  } catch (e) {
    toast('刷新失败：' + e.message);
  }
}

async function probeOne(id) {
  toast(`已提交账号 #${id} 的测智商任务…`);
  await fetch(`/api/accounts/${id}/probe`, { method: 'POST' });
  await loadData();
}

async function probeCooldown() {
  const res = await fetch('/api/probe-cooldown', { method: 'POST' });
  const d = await res.json();
  toast(`已把 ${d.queued} 个冷却 / 未分组账号加入检测队列`);
  await loadData();
}

async function toggleSched(id, sched) {
  await fetch(`/api/accounts/${id}/schedulable`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ schedulable: sched }),
  });
  toast(sched ? `已恢复账号 #${id} 调度` : `已暂停账号 #${id} 调度`);
  await loadData();
}

async function updateRepo() {
  toast('正在从 GitHub 拉取最新题库…');
  const res = await fetch('/api/update-probes', { method: 'POST' });
  const d = await res.json();
  toast(d.message || (d.ok ? '更新成功' : '更新失败'));
  await loadData();
}

loadData();
setInterval(loadData, 4000);
</script>
</body>
</html>
"""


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
            if self.path == "/api/probe-cooldown":
                added = guard.enqueue_cooldown_accounts()
                self._send_json(200, {"ok": True, "queued": added})
                return
            if self.path == "/api/update-probes":
                ok, msg = guard.refresh_ccfp_repo()
                self._send_json(200 if ok else 500, {"ok": ok, "message": msg})
                return
            parts = self.path.strip("/").split("/")
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "accounts":
                try:
                    account_id = int(parts[2])
                except ValueError:
                    self._send_json(400, {"error": "invalid account id"})
                    return
                if parts[3] == "probe":
                    enqueued = guard.enqueue_probe(account_id)
                    self._send_json(200, {"ok": True, "enqueued": enqueued})
                    return
                if parts[3] == "schedulable":
                    length = int(self.headers.get("Content-Length") or "0")
                    body = self.rfile.read(length).decode("utf-8", errors="replace") if length > 0 else "{}"
                    try:
                        parsed = json.loads(body)
                        sched = bool(parsed.get("schedulable", False))
                    except Exception:  # noqa: BLE001
                        self._send_json(400, {"error": "invalid json"})
                        return
                    try:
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
