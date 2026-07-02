from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from typing import Any
from urllib.parse import parse_qs, urlparse


HOST = os.getenv("KIRO_BALANCE_HOST", "127.0.0.1")
PORT = int(os.getenv("KIRO_BALANCE_PORT", "9020"))
KIRO_RS_BASE_URL = os.getenv("KIRO_RS_BASE_URL", "http://127.0.0.1:8990")
KIRO_RS_ADMIN_KEY = os.getenv("KIRO_RS_ADMIN_KEY", "change-me-admin-key")
CACHE_FILE = Path(os.getenv("KIRO_BALANCE_CACHE_FILE", "balance-cache.json"))
CACHE_TTL_SECONDS = int(os.getenv("KIRO_BALANCE_CACHE_TTL_SECONDS", "1800"))
CACHE_LOCK = Lock()


HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Kiro Balance</title>
  <style>
    :root {
      color-scheme: dark;
      --bg: #0f1217;
      --panel: #171b22;
      --panel-2: #1e242d;
      --line: #303845;
      --text: #e7ecf3;
      --muted: #9aa7b6;
      --ok: #2ed47a;
      --bad: #ff6b6b;
      --accent: #5aa7ff;
      --warn: #f5c542;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: "Segoe UI", Arial, sans-serif;
      background: var(--bg);
      color: var(--text);
      font-size: 14px;
    }
    header {
      position: sticky;
      top: 0;
      z-index: 2;
      background: rgba(15, 18, 23, 0.96);
      border-bottom: 1px solid var(--line);
      padding: 14px 18px;
    }
    .top {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      max-width: 1180px;
      margin: 0 auto;
    }
    h1 {
      margin: 0;
      font-size: 20px;
      font-weight: 650;
    }
    button {
      border: 1px solid #2d79c7;
      background: #1769c2;
      color: white;
      border-radius: 6px;
      padding: 9px 14px;
      font-weight: 650;
      cursor: pointer;
      min-width: 108px;
    }
    button:disabled {
      opacity: 0.65;
      cursor: wait;
    }
    main {
      max-width: 1180px;
      margin: 0 auto;
      padding: 18px;
    }
    .summary {
      display: grid;
      grid-template-columns: repeat(5, minmax(120px, 1fr));
      gap: 10px;
      margin-bottom: 14px;
    }
    .metric {
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 12px;
      min-height: 72px;
    }
    .label {
      color: var(--muted);
      font-size: 12px;
      margin-bottom: 8px;
    }
    .value {
      font-size: 24px;
      font-weight: 750;
      white-space: nowrap;
    }
    .sub {
      color: var(--muted);
      font-size: 12px;
      margin-top: 8px;
      min-height: 16px;
    }
    .bar {
      width: 100%;
      height: 10px;
      background: #0d1117;
      border: 1px solid var(--line);
      border-radius: 999px;
      overflow: hidden;
      margin: 10px 0 14px;
    }
    .bar > div {
      height: 100%;
      width: 0%;
      background: linear-gradient(90deg, var(--ok), var(--accent));
      transition: width 160ms ease;
    }
    .status {
      color: var(--muted);
      margin: 8px 0 14px;
    }
    table {
      width: 100%;
      border-collapse: collapse;
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      overflow: hidden;
    }
    th, td {
      padding: 9px 10px;
      border-bottom: 1px solid var(--line);
      text-align: left;
      white-space: nowrap;
    }
    th {
      color: var(--muted);
      background: var(--panel-2);
      font-size: 12px;
      font-weight: 650;
    }
    tr:last-child td { border-bottom: 0; }
    .num { text-align: right; font-variant-numeric: tabular-nums; }
    .ok { color: var(--ok); font-weight: 650; }
    .bad { color: var(--bad); font-weight: 650; }
    .warn { color: var(--warn); font-weight: 650; }
    .email {
      max-width: 320px;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .muted { color: var(--muted); }
    @media (max-width: 860px) {
      .summary { grid-template-columns: repeat(2, minmax(120px, 1fr)); }
      main { padding: 12px; }
      th, td { padding: 8px 6px; }
      .hide-sm { display: none; }
    }
  </style>
</head>
<body>
  <header>
    <div class="top">
      <h1>Kiro 余额总览</h1>
      <button id="refreshBtn" onclick="refreshBalances(true)">刷新余额</button>
    </div>
  </header>
  <main>
    <section class="summary">
      <div class="metric"><div class="label">总账号</div><div class="value" id="totalAccounts">-</div><div class="sub" id="okAccounts">-</div></div>
      <div class="metric"><div class="label">总剩余</div><div class="value" id="totalRemaining">-</div><div class="sub">remaining</div></div>
      <div class="metric"><div class="label">总额度</div><div class="value" id="totalLimit">-</div><div class="sub">limit</div></div>
      <div class="metric"><div class="label">已使用</div><div class="value" id="totalUsed">-</div><div class="sub">used</div></div>
      <div class="metric"><div class="label">剩余比例</div><div class="value" id="remainingPct">-</div><div class="sub" id="updatedAt">-</div></div>
    </section>
    <div class="bar"><div id="remainingBar"></div></div>
    <div class="status" id="status">点击“刷新余额”查看最新汇总。</div>
    <table>
      <thead>
        <tr>
          <th>ID</th>
          <th>账号</th>
          <th>状态</th>
          <th class="hide-sm">订阅</th>
          <th class="num">已用</th>
          <th class="num">剩余</th>
          <th class="num">总额</th>
          <th class="num hide-sm">剩余%</th>
        </tr>
      </thead>
      <tbody id="rows"></tbody>
    </table>
  </main>
  <script>
    const fmt = (n) => Number.isFinite(n) ? n.toFixed(2).replace(/\.00$/, '') : '-';
    const pct = (n) => Number.isFinite(n) ? `${n.toFixed(1)}%` : '-';

    async function refreshBalances(force = false) {
      const btn = document.getElementById('refreshBtn');
      const status = document.getElementById('status');
      btn.disabled = true;
      btn.textContent = '刷新中...';
      status.textContent = '正在查询所有账号余额...';
      try {
        const response = await fetch(force ? '/api/balances?force=1' : '/api/balances', { cache: 'no-store' });
        const data = await response.json();
        if (!response.ok) {
          throw new Error(data.error || `HTTP ${response.status}`);
        }
        render(data);
        status.textContent = `完成：${data.okCount}/${data.totalCount} 个账号查询成功。`;
      } catch (err) {
        status.textContent = `刷新失败：${err.message}`;
      } finally {
        btn.disabled = false;
        btn.textContent = '刷新余额';
      }
    }

    function render(data) {
      const remainingPct = data.totalLimit > 0 ? data.totalRemaining / data.totalLimit * 100 : 0;
      document.getElementById('totalAccounts').textContent = data.totalCount;
      document.getElementById('okAccounts').textContent = `${data.okCount} ok / ${data.failCount} fail`;
      document.getElementById('totalRemaining').textContent = fmt(data.totalRemaining);
      document.getElementById('totalLimit').textContent = fmt(data.totalLimit);
      document.getElementById('totalUsed').textContent = fmt(data.totalUsed);
      document.getElementById('remainingPct').textContent = pct(remainingPct);
      document.getElementById('remainingBar').style.width = `${Math.max(0, Math.min(100, remainingPct))}%`;
      document.getElementById('updatedAt').textContent = `${new Date(data.updatedAt).toLocaleTimeString()}${data.cacheHit ? ' cache' : ' live'}`;

      const rows = document.getElementById('rows');
      rows.innerHTML = '';
      for (const item of data.accounts) {
        const tr = document.createElement('tr');
        const ok = item.ok;
        const remPct = item.usageLimit > 0 ? item.remaining / item.usageLimit * 100 : NaN;
        tr.innerHTML = `
          <td>${item.id}</td>
          <td class="email" title="${item.email || ''}">${item.email || '<span class="muted">unknown</span>'}</td>
          <td class="${ok ? 'ok' : 'bad'}">${ok ? 'OK' : 'FAIL'}</td>
          <td class="hide-sm">${item.subscriptionTitle || '<span class="muted">-</span>'}</td>
          <td class="num">${ok ? fmt(item.currentUsage) : '-'}</td>
          <td class="num ${ok && item.remaining <= 5 ? 'warn' : ''}">${ok ? fmt(item.remaining) : '-'}</td>
          <td class="num">${ok ? fmt(item.usageLimit) : '-'}</td>
          <td class="num hide-sm">${ok ? pct(remPct) : '<span class="muted">-</span>'}</td>
        `;
        if (!ok) {
          tr.title = item.error || 'balance query failed';
        }
        rows.appendChild(tr);
      }
    }

    refreshBalances(false);
  </script>
</body>
</html>
"""


def read_cache() -> dict[str, Any] | None:
    try:
        if not CACHE_FILE.exists():
            return None
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            payload = json.load(f)
        return payload if isinstance(payload, dict) else None
    except Exception:
        return None


def is_cache_fresh(payload: dict[str, Any] | None) -> bool:
    if not payload:
        return False
    updated_at_epoch = float(payload.get("updatedAtEpoch") or 0)
    return updated_at_epoch > 0 and (time.time() - updated_at_epoch) < CACHE_TTL_SECONDS


def write_cache(payload: dict[str, Any]) -> None:
    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = CACHE_FILE.with_suffix(".json.tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    tmp_path.replace(CACHE_FILE)


def kiro_get(path: str) -> Any:
    req = urllib.request.Request(
        f"{KIRO_RS_BASE_URL}{path}",
        headers={"x-api-key": KIRO_RS_ADMIN_KEY},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        return json.loads(resp.read().decode("utf-8"))


def kiro_post(path: str) -> Any:
    req = urllib.request.Request(
        f"{KIRO_RS_BASE_URL}{path}",
        headers={"x-api-key": KIRO_RS_ADMIN_KEY},
        data=b"",
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_balance(account_id: Any) -> dict[str, Any]:
    return kiro_get(f"/api/admin/credentials/{account_id}/balance")


def get_balance(account: dict[str, Any]) -> dict[str, Any]:
    account_id = account.get("id")
    email = account.get("email")
    try:
        try:
            balance = fetch_balance(account_id)
        except Exception:
            kiro_post(f"/api/admin/credentials/{account_id}/refresh")
            balance = fetch_balance(account_id)
        return {
            "id": account_id,
            "email": email,
            "ok": True,
            "subscriptionTitle": balance.get("subscriptionTitle"),
            "currentUsage": float(balance.get("currentUsage") or 0),
            "usageLimit": float(balance.get("usageLimit") or 0),
            "remaining": float(balance.get("remaining") or 0),
            "usagePercentage": float(balance.get("usagePercentage") or 0),
            "nextResetAt": balance.get("nextResetAt"),
        }
    except Exception as exc:
        return {
            "id": account_id,
            "email": email,
            "ok": False,
            "subscriptionTitle": None,
            "currentUsage": 0.0,
            "usageLimit": 0.0,
            "remaining": 0.0,
            "usagePercentage": 0.0,
            "nextResetAt": None,
            "error": str(exc),
        }


def fetch_live_balances_payload() -> dict[str, Any]:
    status = kiro_get("/api/admin/credentials")
    accounts = status.get("credentials") or []
    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=8) as executor:
        futures = [executor.submit(get_balance, account) for account in accounts]
        for future in as_completed(futures):
            results.append(future.result())

    results.sort(key=lambda item: int(item.get("id") or 0))
    ok_items = [item for item in results if item.get("ok")]
    total_used = sum(float(item.get("currentUsage") or 0) for item in ok_items)
    total_limit = sum(float(item.get("usageLimit") or 0) for item in ok_items)
    total_remaining = sum(float(item.get("remaining") or 0) for item in ok_items)
    updated_at_epoch = time.time()
    return {
        "updatedAt": __import__("datetime").datetime.now().isoformat(),
        "updatedAtEpoch": updated_at_epoch,
        "cacheTtlSeconds": CACHE_TTL_SECONDS,
        "cacheExpiresAtEpoch": updated_at_epoch + CACHE_TTL_SECONDS,
        "cacheHit": False,
        "totalCount": len(results),
        "okCount": len(ok_items),
        "failCount": len(results) - len(ok_items),
        "totalUsed": total_used,
        "totalLimit": total_limit,
        "totalRemaining": total_remaining,
        "accounts": results,
    }


def balances_payload(force_refresh: bool = False) -> dict[str, Any]:
    with CACHE_LOCK:
        cached = read_cache()
        if not force_refresh and is_cache_fresh(cached):
            cached["cacheHit"] = True
            cached["cacheTtlSeconds"] = CACHE_TTL_SECONDS
            return cached

        fresh = fetch_live_balances_payload()
        write_cache(fresh)
        return fresh


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        try:
            if self.path == "/" or self.path.startswith("/index.html"):
                self._send(200, HTML.encode("utf-8"), "text/html; charset=utf-8")
                return
            if self.path.startswith("/api/balances"):
                query = parse_qs(urlparse(self.path).query)
                force_refresh = query.get("force", ["0"])[0].lower() in ("1", "true", "yes")
                payload = balances_payload(force_refresh=force_refresh)
                self._send(
                    200,
                    json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8",
                )
                return
            self._send(404, b"not found", "text/plain; charset=utf-8")
        except urllib.error.HTTPError as exc:
            self._send(
                exc.code,
                json.dumps({"error": exc.read().decode("utf-8", "replace")}, ensure_ascii=False).encode("utf-8"),
                "application/json; charset=utf-8",
            )
        except Exception as exc:
            self._send(
                500,
                json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8"),
                "application/json; charset=utf-8",
            )


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Kiro balance dashboard: http://{HOST}:{PORT}")
    print(f"Reading Kiro Admin API: {KIRO_RS_BASE_URL}")
    server.serve_forever()


if __name__ == "__main__":
    main()
