"""
Local balance dashboard routes for Kiro Gateway.

This keeps the dashboard inside the gateway process while still reading account
and quota data from the existing Kiro Account Manager / kiro.rs admin API.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from loguru import logger

from kiro.config import PROXY_API_KEY
from kiro.usage_tracker import get_account_usage_counts, get_usage_summary


PROJECT_ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = Path(os.getenv("KIRO_GATEWAY_ENV_FILE", PROJECT_ROOT / ".env"))
KIRO_RS_CONFIG_FILE = Path(
    os.getenv("KIRO_RS_CONFIG_FILE", r"F:\CodexProjects\kiro-rs\config.local.json")
)
KIRO_RS_BASE_URL = os.getenv("KIRO_RS_BASE_URL", "http://127.0.0.1:8990")
KIRO_RS_ADMIN_KEY = os.getenv("KIRO_RS_ADMIN_KEY", "sk-kiro-rs-admin-local")
BALANCE_CACHE_FILE = Path(
    os.getenv(
        "KIRO_BALANCE_CACHE_FILE",
        "balance-cache.local.json",
    )
)
BALANCE_CACHE_TTL_SECONDS = int(os.getenv("KIRO_BALANCE_CACHE_TTL_SECONDS", "1800"))
BALANCE_AUTO_REFRESH = os.getenv("KIRO_BALANCE_AUTO_REFRESH", "true").lower() in ("true", "1", "yes", "on")
BALANCE_CACHE_LOCK = Lock()
DASHBOARD_ALLOWED_HOSTS = {"127.0.0.1", "::1", "localhost"}
DASHBOARD_API_KEY = os.getenv("KIRO_DASHBOARD_API_KEY", "")
MODEL_TEST_TIMEOUT_SECONDS = int(os.getenv("KIRO_MODEL_TEST_TIMEOUT_SECONDS", "45"))
ESTIMATED_TOKENS_PER_CREDIT = float(os.getenv("KIRO_ESTIMATED_TOKENS_PER_CREDIT", "36700"))
LOCAL_ACCOUNT_USAGE_LIMIT = float(os.getenv("KIRO_LOCAL_ACCOUNT_USAGE_LIMIT", "50"))

router = APIRouter(tags=["Dashboard"])


HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Kiro 额度后台</title>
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
      font-family: "Segoe UI", Arial, "Microsoft YaHei", sans-serif;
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
    .top-actions {
      display: flex;
      align-items: center;
      gap: 10px;
    }
    h1 { margin: 0; font-size: 20px; font-weight: 650; }
    select {
      border: 1px solid var(--line);
      background: #111722;
      color: var(--text);
      border-radius: 6px;
      padding: 8px 10px;
      font: inherit;
      min-width: 110px;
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
    button:disabled { opacity: 0.65; cursor: wait; }
    main { max-width: 1180px; margin: 0 auto; padding: 18px; }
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
    .label { color: var(--muted); font-size: 12px; margin-bottom: 8px; }
    .value { font-size: 24px; font-weight: 750; white-space: nowrap; }
    .sub { color: var(--muted); font-size: 12px; margin-top: 8px; min-height: 16px; }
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
    .status { color: var(--muted); margin: 8px 0 14px; }
    .group-switch {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      margin: 12px 0;
    }
    .group-switch button {
      min-width: 0;
      background: #172131;
      border-color: #33445b;
      color: var(--text);
    }
    .group-switch button.active {
      background: #1769c2;
      border-color: #2d79c7;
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
    th { color: var(--muted); background: var(--panel-2); font-size: 12px; font-weight: 650; }
    tr:last-child td { border-bottom: 0; }
    .num { text-align: right; font-variant-numeric: tabular-nums; }
    .ok { color: var(--ok); font-weight: 650; }
    .bad { color: var(--bad); font-weight: 650; }
    .warn { color: var(--warn); font-weight: 650; }
    .email { max-width: 320px; overflow: hidden; text-overflow: ellipsis; }
    .muted { color: var(--muted); }
    .section-title {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      margin: 22px 0 10px;
    }
    .section-title h2 { margin: 0; font-size: 16px; font-weight: 700; }
    .actions { display: flex; gap: 6px; justify-content: flex-end; }
    .mini {
      min-width: 0;
      padding: 6px 8px;
      border-color: #3a4657;
      background: #202734;
      font-size: 12px;
    }
    .mini.danger { border-color: #8b3a3a; background: #452128; }
    .tag {
      display: inline-flex;
      align-items: center;
      border: 1px solid var(--line);
      border-radius: 999px;
      padding: 2px 7px;
      font-size: 12px;
      color: var(--muted);
      background: #111722;
    }
    .manager {
      display: grid;
      grid-template-columns: minmax(240px, 1fr) 260px;
      gap: 12px;
      margin: 10px 0 14px;
      align-items: stretch;
    }
    textarea, input[type="file"] {
      width: 100%;
      border: 1px solid var(--line);
      background: #111722;
      color: var(--text);
      border-radius: 8px;
      padding: 10px;
      font: inherit;
    }
    textarea {
      min-height: 118px;
      resize: vertical;
      font-family: Consolas, "Courier New", monospace;
      font-size: 12px;
      line-height: 1.45;
    }
    .manager-side {
      display: flex;
      flex-direction: column;
      gap: 8px;
    }
    .routing {
      display: grid;
      grid-template-columns: minmax(180px, 240px) minmax(260px, 1fr) auto;
      gap: 10px;
      align-items: end;
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 12px;
      margin: 10px 0 14px;
    }
    .field {
      display: flex;
      flex-direction: column;
      gap: 6px;
    }
    .field label {
      color: var(--muted);
      font-size: 12px;
      font-weight: 650;
    }
    .settings-grid {
      display: grid;
      grid-template-columns: repeat(2, minmax(220px, 1fr));
      gap: 10px 12px;
      margin-top: 10px;
    }
    .settings-grid input, .settings-grid select {
      width: 100%;
    }
    .bulk-actions {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      justify-content: flex-end;
      margin: 8px 0 10px;
    }
    .help {
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 10px 12px;
      margin: 0 0 14px;
    }
    .help summary {
      cursor: pointer;
      font-weight: 700;
      margin: 2px 0;
    }
    .help ul {
      margin: 10px 0 2px;
      padding-left: 20px;
      color: var(--muted);
      line-height: 1.7;
    }
    .check { width: 34px; text-align: center; }
    @media (max-width: 860px) {
      .summary { grid-template-columns: repeat(2, minmax(120px, 1fr)); }
      .manager, .routing { grid-template-columns: 1fr; }
      .top { align-items: flex-start; flex-direction: column; }
      .top-actions { width: 100%; }
      .top-actions button { flex: 1; }
      main { padding: 12px; }
      th, td { padding: 8px 6px; }
      .hide-sm { display: none; }
    }
  </style>
</head>
<body>
  <header>
    <div class="top">
      <h1 data-i18n="title">操作台</h1>
      <div class="top-actions">
        <select id="languageSelect" onchange="setLanguage(this.value)" aria-label="Language">
          <option value="zh">中文</option>
          <option value="en">English</option>
        </select>
        <button id="refreshBtn" data-i18n="refreshBalance" onclick="refreshBalances(true)">刷新余额</button>
      </div>
    </div>
  </header>
  <main>
    <section class="summary">
      <div class="metric"><div class="label" data-i18n="totalAccounts">总账号</div><div class="value" id="totalAccounts">-</div><div class="sub" id="okAccounts">-</div></div>
      <div class="metric"><div class="label" data-i18n="totalRemaining">总剩余</div><div class="value" id="totalRemaining">-</div><div class="sub" data-i18n="remaining">remaining</div></div>
      <div class="metric"><div class="label" data-i18n="totalLimit">总额度</div><div class="value" id="totalLimit">-</div><div class="sub" data-i18n="limit">limit</div></div>
      <div class="metric"><div class="label" data-i18n="totalUsed">已使用</div><div class="value" id="totalUsed">-</div><div class="sub" data-i18n="used">used</div></div>
      <div class="metric"><div class="label" data-i18n="remainingPct">剩余比例</div><div class="value" id="remainingPct">-</div><div class="sub" id="updatedAt">-</div></div>
    </section>
    <div class="bar"><div id="remainingBar"></div></div>
    <div class="status" id="status">正在读取缓存...</div>
    <details class="help">
      <summary data-i18n="settingsTitle">Settings</summary>
      <div class="settings-grid">
        <div class="field"><label data-i18n="proxyApiKeyLabel">Gateway API Key</label><input id="settingProxyApiKey" type="password" autocomplete="off" /></div>
        <div class="field"><label data-i18n="dashboardApiKeyLabel">Dashboard Key</label><input id="settingDashboardApiKey" type="password" autocomplete="off" /></div>
        <div class="field"><label data-i18n="kiroRsBaseUrlLabel">Account Service URL</label><input id="settingKiroRsBaseUrl" /></div>
        <div class="field"><label data-i18n="kiroRsAdminKeyLabel">Account Service Admin Key</label><input id="settingKiroRsAdminKey" type="password" autocomplete="off" /></div>
        <div class="field"><label data-i18n="proxyUrlLabel">Proxy URL</label><input id="settingProxyUrl" /></div>
        <div class="field"><label data-i18n="balanceTtlLabel">Balance Refresh Cache Seconds</label><input id="settingBalanceTtl" type="number" min="30" step="30" /></div>
        <div class="field"><label data-i18n="modelTimeoutLabel">Model Check Timeout Seconds</label><input id="settingModelTimeout" type="number" min="5" step="5" /></div>
        <div class="field"><label data-i18n="usageMaxLabel">Token Ledger Max Records</label><input id="settingUsageMax" type="number" min="100" step="100" /></div>
        <div class="field"><label data-i18n="balanceFileLabel">Balance Cache File</label><input id="settingBalanceFile" /></div>
        <div class="field"><label data-i18n="usageFileLabel">Token Ledger File</label><input id="settingUsageFile" /></div>
      </div>
      <div class="bulk-actions">
        <button class="mini" data-i18n="loadSettings" onclick="loadSettings()">Load Settings</button>
        <button class="mini" data-i18n="saveSettings" onclick="saveSettings()">Save Settings</button>
      </div>
      <div class="status" id="settingsStatus"></div>
    </details>
    <div class="section-title">
      <h2 data-i18n="usageTitle">Token Usage</h2>
      <button class="mini" data-i18n="refreshUsage" onclick="refreshUsage()">Refresh Usage</button>
    </div>
    <section class="summary">
      <div class="metric"><div class="label" data-i18n="todayTokens">Today Tokens</div><div class="value" id="todayTokens">-</div><div class="sub" id="todayRequests">-</div></div>
      <div class="metric"><div class="label" data-i18n="totalTokens">Total Tokens</div><div class="value" id="ledgerTokens">-</div><div class="sub" id="ledgerRequests">-</div></div>
      <div class="metric"><div class="label" data-i18n="promptTokens">Input Tokens</div><div class="value" id="promptTokens">-</div><div class="sub">prompt</div></div>
      <div class="metric"><div class="label" data-i18n="completionTokens">Output Tokens</div><div class="value" id="completionTokens">-</div><div class="sub">completion</div></div>
      <div class="metric"><div class="label" data-i18n="failedRequests">Failed</div><div class="value" id="usageFailed">-</div><div class="sub" data-i18n="usageRecords">records</div></div>
    </section>
    <details class="help">
      <summary data-i18n="recentUsageTitle">Recent Token Records</summary>
      <table>
        <thead>
          <tr>
            <th data-i18n="timeCol">Time</th>
            <th data-i18n="modelCol">Model</th>
            <th data-i18n="account">Account</th>
            <th class="num" data-i18n="promptTokens">Input Tokens</th>
            <th class="num" data-i18n="completionTokens">Output Tokens</th>
            <th class="num" data-i18n="totalTokens">Total Tokens</th>
          </tr>
        </thead>
        <tbody id="usageRows"></tbody>
      </table>
    </details>
    <div class="section-title">
      <h2 data-i18n="modelTestTitle">Model Check</h2>
      <button class="mini" data-i18n="runModelTest" onclick="runModelTest()">Run Check</button>
    </div>
    <div class="status" id="modelTestStatus" data-i18n="modelTestIdle">Model check has not run yet.</div>
    <details class="help">
      <summary data-i18n="modelTestResults">Model Check Results</summary>
      <table>
        <thead>
          <tr>
            <th data-i18n="modelCol">Model</th>
            <th data-i18n="status">Status</th>
            <th class="num" data-i18n="latencyCol">Latency</th>
            <th data-i18n="messageCol">Message</th>
          </tr>
        </thead>
        <tbody id="modelTestRows"></tbody>
      </table>
    </details>
    <details class="help" open>
      <summary data-i18n="helpTitle">使用说明</summary>
      <ul>
        <li data-i18n="helpBalance">默认读取半小时缓存；点击“刷新余额”会实时查询所有账号并更新缓存。</li>
        <li data-i18n="helpAccounts">“账号状态”显示当前账号列表，可禁用、重置、刷新单个账号。</li>
        <li data-i18n="helpImport">批量导入支持粘贴 JSON 数组、每行一个 JSON 对象，也支持一次选择多个 .json/.txt 文件。</li>
        <li data-i18n="helpRouting">调用方式支持轮询、高额度优先、随机轮询和固定账号；高额度优先会使用半小时余额缓存。</li>
        <li data-i18n="helpDelete">删除账号前先勾选列表中的账号，再点击“删除选中”。删除后会同步刷新余额缓存视图。</li>
        <li data-i18n="helpService">此页面用于查看账号与余额，并在 9011 网关内保存和执行当前调用方式。</li>
      </ul>
    </details>
    <details class="help">
      <summary data-i18n="disclaimerTitle">免责说明</summary>
      <ul>
        <li data-i18n="disclaimerPersonal">本工具仅用于个人学习、研究和自有账号管理，不提供任何官方服务承诺。</li>
        <li data-i18n="disclaimerAccounts">请确保导入和使用的账号均为你本人拥有或已获得明确授权的账号。</li>
        <li data-i18n="disclaimerTerms">使用者应自行遵守相关平台服务条款、法律法规和所在地区的合规要求。</li>
        <li data-i18n="disclaimerRisk">因账号、额度、网络、接口变更或第三方服务限制导致的问题和损失，由使用者自行承担。</li>
      </ul>
    </details>
    <details class="help" id="accountDetails" open>
      <summary data-i18n="accountStatusTitle">Account Status</summary>
    <div class="section-title">
      <h2 data-i18n="accountStatusTitle">账号状态</h2>
      <button class="mini" data-i18n="refreshAccounts" onclick="refreshAccounts()">刷新账号</button>
    </div>
    <div class="routing">
      <div class="field">
        <label for="routingStrategy" data-i18n="routingStrategy">调用方式</label>
        <select id="routingStrategy" onchange="updateRoutingFixedState()">
          <option value="round_robin" data-i18n="routeRoundRobin">轮询</option>
          <option value="high_balance" data-i18n="routeHighBalance">高额度优先</option>
          <option value="random_round_robin" data-i18n="routeRandom">随机轮询</option>
          <option value="fixed" data-i18n="routeFixed">使用固定账号</option>
        </select>
      </div>
      <div class="field">
        <label for="fixedAccount" data-i18n="fixedAccount">固定账号</label>
        <select id="fixedAccount"></select>
      </div>
      <button data-i18n="saveRouting" onclick="saveRouting()">保存方式</button>
    </div>
    <div class="status" id="routingStatus">正在读取调用方式...</div>
    <div class="status" id="accountStatus">正在读取账号...</div>
    <div class="group-switch" id="accountGroupSwitch"></div>
    <div class="manager">
      <textarea id="importText" data-i18n-placeholder="importPlaceholder" placeholder="粘贴一个或多个账号 JSON。支持 JSON 数组，或每行一个 JSON 对象。"></textarea>
      <div class="manager-side">
        <input id="importFiles" type="file" accept=".json,.txt" multiple />
        <button data-i18n="bulkImport" onclick="importAccounts()">批量导入</button>
        <div class="muted" data-i18n="importHint">如需删除，请先勾选账号。</div>
      </div>
    </div>
    <div class="bulk-actions">
      <button class="mini" data-i18n="selectAll" onclick="toggleAllAccounts(true)">全选</button>
      <button class="mini" data-i18n="clearSelection" onclick="toggleAllAccounts(false)">取消</button>
      <button class="mini danger" data-i18n="deleteSelected" onclick="deleteSelectedAccounts()">删除选中</button>
    </div>
    <table>
      <thead>
        <tr>
          <th class="check"></th>
          <th>ID</th>
          <th data-i18n="account">账号</th>
          <th data-i18n="status">状态</th>
          <th class="num" data-i18n="usedCol">已用</th>
          <th class="num" data-i18n="remainingCol">剩余</th>
          <th class="num" data-i18n="limitCol">总额</th>
          <th class="num hide-sm" data-i18n="remainingPctCol">剩余%</th>
          <th class="num" data-i18n="success">成功</th>
          <th class="num" data-i18n="failure">失败</th>
          <th class="num" data-i18n="actions">操作</th>
        </tr>
      </thead>
      <tbody id="accountRows"></tbody>
    </table>
    </details>
  </main>
  <script>
    const translations = {
      zh: {
        pageTitle: 'Kiro 额度后台',
        title: '操作台',
        refreshBalance: '刷新余额',
        refreshing: '刷新中...',
        totalAccounts: '总账号',
        totalRemaining: '总剩余',
        totalLimit: '总额度',
        totalUsed: '已使用',
        remainingPct: '剩余比例',
        remaining: 'remaining',
        limit: 'limit',
        used: 'used',
        helpTitle: '使用说明',
        helpBalance: '默认读取半小时缓存；点击“刷新余额”会实时查询所有账号并更新缓存。',
        helpAccounts: '“账号状态”显示当前账号列表，可禁用、重置、刷新单个账号。',
        helpImport: '批量导入支持粘贴 JSON 数组、每行一个 JSON 对象，也支持一次选择多个 .json/.txt 文件。',
        helpRouting: '调用方式支持轮询、高额度优先、随机轮询和固定账号；高额度优先会使用半小时余额缓存。',
        helpDelete: '删除账号前先勾选列表中的账号，再点击“删除选中”。删除后会同步刷新余额缓存视图。',
        helpService: '此页面用于查看账号与余额，并在 9011 网关内保存和执行当前调用方式。',
        disclaimerTitle: '免责说明',
        disclaimerPersonal: '本工具仅用于个人学习、研究和自有账号管理，不提供任何官方服务承诺。',
        disclaimerAccounts: '请确保导入和使用的账号均为你本人拥有或已获得明确授权的账号。',
        disclaimerTerms: '使用者应自行遵守相关平台服务条款、法律法规和所在地区的合规要求。',
        disclaimerRisk: '因账号、额度、网络、接口变更或第三方服务限制导致的问题和损失，由使用者自行承担。',
        account: '账号',
        status: '状态',
        usedCol: '已用',
        remainingCol: '剩余',
        limitCol: '总额',
        remainingPctCol: '剩余%',
        accountStatusTitle: '账号状态',
        groupOld: '第一组：旧账号',
        groupNew: '第二组：2026-07-09',
        groupAll: '全部账号',
        groupActiveSuffix: '调用中',
        groupPausedSuffix: '暂停',
        localAccountHint: '本地账号',
        estimatedBalance: '估算',
        refreshAccounts: '刷新账号',
        routingStrategy: '调用方式',
        fixedAccount: '固定账号',
        routeRoundRobin: '轮询',
        routeHighBalance: '高额度优先',
        routeRandom: '随机轮询',
        routeFixed: '使用固定账号',
        saveRouting: '保存方式',
        routingLoading: '正在读取调用方式...',
        routingLoaded: '当前调用方式：{strategy}',
        routingSaved: '调用方式已保存：{strategy}',
        routingFailed: '调用方式保存失败：{message}',
        fixedAccountRequired: '使用固定账号时请先选择账号。',
        importPlaceholder: '粘贴一个或多个账号 JSON。支持 JSON 数组，或每行一个 JSON 对象。',
        bulkImport: '批量导入',
        importHint: '如需删除，请先勾选账号。',
        selectAll: '全选',
        clearSelection: '取消',
        deleteSelected: '删除选中',
        success: '成功',
        failure: '失败',
        actions: '操作',
        readingCache: '正在读取缓存...',
        liveBalance: '正在实时查询所有账号余额...',
        readingBalanceCache: '正在读取余额缓存...',
        cacheLoaded: '已从缓存读取：{ok}/{total} 个账号有效。',
        balanceDone: '完成：{ok}/{total} 个账号查询成功。',
        refreshFailed: '刷新失败：{message}',
        readingAccountStatus: '正在读取账号状态...',
        accountsLoaded: '账号：{available}/{total} 可用，当前 #{current}',
        accountsFailed: '读取账号失败：{message}',
        noImport: '没有可导入的账号 JSON',
        importing: '正在导入 {count} 个账号...',
        importDone: '导入完成：{success} 成功，{fail} 失败。',
        importFailed: '导入失败：{message}',
        selectBeforeDelete: '请先勾选要删除的账号。',
        confirmDelete: '确定删除 {count} 个账号吗？这个操作不可撤销。',
        deleting: '正在删除 {count} 个账号...',
        deleteDone: '删除完成：{success} 成功，{fail} 失败。',
        deleteFailed: '删除失败：{message}',
        disabled: '禁用',
        current: '当前使用',
        ok: 'OK',
        failed: '失败',
        enable: '启用',
        disable: '禁用',
        reset: '重置',
        refresh: '刷新',
      },
      en: {
        pageTitle: 'Kiro Balance Dashboard',
        title: 'Console',
        refreshBalance: 'Refresh Balance',
        refreshing: 'Refreshing...',
        totalAccounts: 'Accounts',
        totalRemaining: 'Remaining',
        totalLimit: 'Total Limit',
        totalUsed: 'Used',
        remainingPct: 'Remaining %',
        remaining: 'remaining',
        limit: 'limit',
        used: 'used',
        helpTitle: 'Usage Guide',
        helpBalance: 'The page reads the 30-minute cache by default. Click “Refresh Balance” to query all accounts live and update the cache.',
        helpAccounts: '“Account Status” shows the current account list. You can disable, reset, or refresh a single account.',
        helpImport: 'Bulk import accepts a JSON array, one JSON object per line, or multiple .json/.txt files at once.',
        helpRouting: 'Routing supports round-robin, high-balance first, random round-robin, and fixed account. High-balance first uses the 30-minute balance cache.',
        helpDelete: 'Select accounts in the list before deleting. The balance view refreshes after deletion.',
        helpService: 'This page shows accounts and balances, and the 9011 gateway saves and applies the current routing mode.',
        disclaimerTitle: 'Disclaimer',
        disclaimerPersonal: 'This tool is intended only for personal learning, research, and management of your own accounts. It does not provide any official service guarantee.',
        disclaimerAccounts: 'Make sure every imported and used account is owned by you or explicitly authorized for your use.',
        disclaimerTerms: 'Users are responsible for following relevant platform terms, laws, regulations, and local compliance requirements.',
        disclaimerRisk: 'Issues or losses caused by account status, quotas, network conditions, API changes, or third-party service limits are the user’s responsibility.',
        account: 'Account',
        status: 'Status',
        usedCol: 'Used',
        remainingCol: 'Remaining',
        limitCol: 'Limit',
        remainingPctCol: 'Remaining %',
        accountStatusTitle: 'Account Status',
        groupOld: 'Group 1: Legacy',
        groupNew: 'Group 2: 2026-07-09',
        groupAll: 'All Accounts',
        groupActiveSuffix: 'active',
        groupPausedSuffix: 'paused',
        localAccountHint: 'Local account',
        estimatedBalance: 'estimated',
        refreshAccounts: 'Refresh Accounts',
        routingStrategy: 'Routing Mode',
        fixedAccount: 'Fixed Account',
        routeRoundRobin: 'Round-robin',
        routeHighBalance: 'High Balance First',
        routeRandom: 'Random Round-robin',
        routeFixed: 'Fixed Account',
        saveRouting: 'Save Mode',
        routingLoading: 'Reading routing mode...',
        routingLoaded: 'Current routing mode: {strategy}',
        routingSaved: 'Routing mode saved: {strategy}',
        routingFailed: 'Failed to save routing mode: {message}',
        fixedAccountRequired: 'Select an account before using fixed account mode.',
        importPlaceholder: 'Paste one or more account JSON objects. Supports a JSON array, or one JSON object per line.',
        bulkImport: 'Bulk Import',
        importHint: 'To delete accounts, select them first.',
        selectAll: 'Select All',
        clearSelection: 'Clear',
        deleteSelected: 'Delete Selected',
        success: 'Success',
        failure: 'Failure',
        actions: 'Actions',
        readingCache: 'Reading cache...',
        liveBalance: 'Querying live balances for all accounts...',
        readingBalanceCache: 'Reading balance cache...',
        cacheLoaded: 'Loaded from cache: {ok}/{total} accounts available.',
        balanceDone: 'Done: {ok}/{total} accounts queried successfully.',
        refreshFailed: 'Refresh failed: {message}',
        readingAccountStatus: 'Reading account status...',
        accountsLoaded: 'Accounts: {available}/{total} available, current #{current}',
        accountsFailed: 'Failed to read accounts: {message}',
        noImport: 'No account JSON to import',
        importing: 'Importing {count} accounts...',
        importDone: 'Import complete: {success} succeeded, {fail} failed.',
        importFailed: 'Import failed: {message}',
        selectBeforeDelete: 'Select accounts before deleting.',
        confirmDelete: 'Delete {count} accounts? This cannot be undone.',
        deleting: 'Deleting {count} accounts...',
        deleteDone: 'Delete complete: {success} succeeded, {fail} failed.',
        deleteFailed: 'Delete failed: {message}',
        disabled: 'Disabled',
        current: 'In Use',
        ok: 'OK',
        failed: 'Failed',
        enable: 'Enable',
        disable: 'Disable',
        reset: 'Reset',
        refresh: 'Refresh',
      },
    };

    Object.assign(translations.zh, {
      settingsTitle: '设置',
      proxyApiKeyLabel: '9011 调用 Key',
      dashboardApiKeyLabel: '操作台 Key',
      kiroRsBaseUrlLabel: '账号服务地址',
      kiroRsAdminKeyLabel: '账号服务 Admin Key',
      proxyUrlLabel: '代理地址',
      balanceTtlLabel: '余额刷新缓存秒数',
      modelTimeoutLabel: '模型检测超时秒数',
      usageMaxLabel: 'Token 台账最大记录数',
      balanceFileLabel: '余额缓存文件',
      usageFileLabel: 'Token 台账文件',
      loadSettings: '读取设置',
      saveSettings: '保存设置',
      settingsLoaded: '设置已读取。敏感 Key 留空表示不修改，当前值：{keys}',
      settingsSaved: '设置已保存。多数设置需要重启 9011/8990 后完全生效。',
      settingsFailed: '设置操作失败：{message}',
      usageTitle: 'Token 用量',
      refreshUsage: '刷新用量',
      todayTokens: '今日 Token',
      totalTokens: '总 Token',
      promptTokens: '输入 Token',
      completionTokens: '输出 Token',
      failedRequests: '失败请求',
      usageRecords: '记录',
      recentUsageTitle: '最近 Token 记录',
      timeCol: '时间',
      modelCol: '模型',
      modelTestTitle: '模型检测',
      runModelTest: '开始检测',
      modelTestIdle: '模型检测尚未运行。',
      modelTestRunning: '正在检测模型，可能需要一些时间...',
      modelTestDone: '模型检测完成：{ok}/{total} 可用。',
      modelTestFailed: '模型检测失败：{message}',
      modelTestResults: '模型检测结果',
      latencyCol: '耗时',
      messageCol: '信息',
      requestsUnit: 'requests',
    });
    Object.assign(translations.en, {
      settingsTitle: 'Settings',
      proxyApiKeyLabel: '9011 API Key',
      dashboardApiKeyLabel: 'Dashboard Key',
      kiroRsBaseUrlLabel: 'Account Service URL',
      kiroRsAdminKeyLabel: 'Account Service Admin Key',
      proxyUrlLabel: 'Proxy URL',
      balanceTtlLabel: 'Balance Refresh Cache Seconds',
      modelTimeoutLabel: 'Model Check Timeout Seconds',
      usageMaxLabel: 'Token Ledger Max Records',
      balanceFileLabel: 'Balance Cache File',
      usageFileLabel: 'Token Ledger File',
      loadSettings: 'Load Settings',
      saveSettings: 'Save Settings',
      settingsLoaded: 'Settings loaded. Leave sensitive keys empty to keep current values. Current keys: {keys}',
      settingsSaved: 'Settings saved. Most changes fully apply after restarting 9011/8990.',
      settingsFailed: 'Settings failed: {message}',
      usageTitle: 'Token Usage',
      refreshUsage: 'Refresh Usage',
      todayTokens: 'Today Tokens',
      totalTokens: 'Total Tokens',
      promptTokens: 'Input Tokens',
      completionTokens: 'Output Tokens',
      failedRequests: 'Failed',
      usageRecords: 'records',
      recentUsageTitle: 'Recent Token Records',
      timeCol: 'Time',
      modelCol: 'Model',
      modelTestTitle: 'Model Check',
      runModelTest: 'Run Check',
      modelTestIdle: 'Model check has not run yet.',
      modelTestRunning: 'Checking models. This can take a while...',
      modelTestDone: 'Model check complete: {ok}/{total} available.',
      modelTestFailed: 'Model check failed: {message}',
      modelTestResults: 'Model Check Results',
      latencyCol: 'Latency',
      messageCol: 'Message',
      requestsUnit: 'requests',
    });

    let currentLang = localStorage.getItem('dashboardLang') || 'zh';
    let currentAccountGroup = localStorage.getItem('accountGroup') || 'new_uploaded';
    function tr(key, values = {}) {
      const text = (translations[currentLang] && translations[currentLang][key]) || translations.zh[key] || key;
      return Object.entries(values).reduce((acc, [name, value]) => acc.replaceAll(`{${name}}`, value), text);
    }
    function setLanguage(lang) {
      currentLang = translations[lang] ? lang : 'zh';
      localStorage.setItem('dashboardLang', currentLang);
      document.documentElement.lang = currentLang === 'zh' ? 'zh-CN' : 'en';
      document.title = tr('pageTitle');
      document.getElementById('languageSelect').value = currentLang;
      for (const node of document.querySelectorAll('[data-i18n]')) {
        node.textContent = tr(node.dataset.i18n);
      }
      for (const node of document.querySelectorAll('[data-i18n-placeholder]')) {
        node.placeholder = tr(node.dataset.i18nPlaceholder);
      }
      if (window.lastRouting) renderRouting(window.lastRouting);
      renderAccountGroupSwitch();
      renderCombinedTable();
    }

    const fmt = (n) => Number.isFinite(n) ? n.toFixed(2).replace(/\.00$/, '') : '-';
    const pct = (n) => Number.isFinite(n) ? `${n.toFixed(1)}%` : '-';

    async function refreshBalances(force = false) {
      const btn = document.getElementById('refreshBtn');
      const status = document.getElementById('status');
      btn.disabled = true;
      btn.textContent = tr('refreshing');
      status.textContent = force ? tr('liveBalance') : tr('readingBalanceCache');
      try {
        const response = await fetch(force ? '/dashboard/api/balances?force=1' : '/dashboard/api/balances', { cache: 'no-store' });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        render(data);
        status.textContent = data.cacheHit
          ? tr('cacheLoaded', { ok: data.okCount, total: data.totalCount })
          : tr('balanceDone', { ok: data.okCount, total: data.totalCount });
      } catch (err) {
        status.textContent = tr('refreshFailed', { message: err.message });
      } finally {
        btn.disabled = false;
        btn.textContent = tr('refreshBalance');
      }
    }

    async function apiPost(path, body = null) {
      const response = await fetch(path, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: body ? JSON.stringify(body) : null,
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.error || data.message || `HTTP ${response.status}`);
      return data;
    }

    function setInputValue(id, value) {
      const node = document.getElementById(id);
      if (node) node.value = value ?? '';
    }

    async function loadSettings() {
      const status = document.getElementById('settingsStatus');
      try {
        const response = await fetch('/dashboard/api/settings', { cache: 'no-store' });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        const gateway = data.gateway || {};
        const service = data.accountService || {};
        setInputValue('settingProxyApiKey', '');
        setInputValue('settingDashboardApiKey', '');
        setInputValue('settingKiroRsBaseUrl', service.baseUrl);
        setInputValue('settingKiroRsAdminKey', '');
        setInputValue('settingProxyUrl', service.proxyUrl || gateway.vpnProxyUrl);
        setInputValue('settingBalanceTtl', gateway.balanceCacheTtlSeconds);
        setInputValue('settingModelTimeout', gateway.modelTestTimeoutSeconds);
        setInputValue('settingUsageMax', gateway.usageLedgerMaxRecords);
        setInputValue('settingBalanceFile', gateway.balanceCacheFile);
        setInputValue('settingUsageFile', gateway.usageLedgerFile);
        const keys = [
          `9011=${gateway.proxyApiKey?.masked || '-'}`,
          `dashboard=${gateway.dashboardApiKey?.masked || '-'}`,
          `admin=${service.adminApiKey?.masked || '-'}`,
        ].join(', ');
        status.textContent = tr('settingsLoaded', { keys });
      } catch (err) {
        status.textContent = tr('settingsFailed', { message: err.message });
      }
    }

    async function saveSettings() {
      const status = document.getElementById('settingsStatus');
      const gateway = {
        proxyApiKey: document.getElementById('settingProxyApiKey').value.trim(),
        dashboardApiKey: document.getElementById('settingDashboardApiKey').value.trim(),
        balanceCacheFile: document.getElementById('settingBalanceFile').value.trim(),
        balanceCacheTtlSeconds: Number(document.getElementById('settingBalanceTtl').value || 1800),
        usageLedgerFile: document.getElementById('settingUsageFile').value.trim(),
        usageLedgerMaxRecords: Number(document.getElementById('settingUsageMax').value || 100000),
        modelTestTimeoutSeconds: Number(document.getElementById('settingModelTimeout').value || 45),
      };
      const accountService = {
        baseUrl: document.getElementById('settingKiroRsBaseUrl').value.trim(),
        adminApiKey: document.getElementById('settingKiroRsAdminKey').value.trim(),
        proxyUrl: document.getElementById('settingProxyUrl').value.trim(),
      };
      try {
        await apiPost('/dashboard/api/settings', { gateway, accountService });
        status.textContent = tr('settingsSaved');
        await loadSettings();
      } catch (err) {
        status.textContent = tr('settingsFailed', { message: err.message });
      }
    }

    const fmtInt = (n) => Number.isFinite(Number(n)) ? Number(n).toLocaleString() : '-';

    async function refreshUsage() {
      try {
        const response = await fetch('/dashboard/api/usage?limit=50', { cache: 'no-store' });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        const today = data.today || {};
        const totals = data.totals || {};
        document.getElementById('todayTokens').textContent = fmtInt(today.totalTokens);
        document.getElementById('todayRequests').textContent = `${fmtInt(today.requests)} ${tr('requestsUnit')}`;
        document.getElementById('ledgerTokens').textContent = fmtInt(totals.totalTokens);
        document.getElementById('ledgerRequests').textContent = `${fmtInt(totals.requests)} ${tr('requestsUnit')}`;
        document.getElementById('promptTokens').textContent = fmtInt(totals.promptTokens);
        document.getElementById('completionTokens').textContent = fmtInt(totals.completionTokens);
        document.getElementById('usageFailed').textContent = fmtInt(totals.failed);
        const rows = document.getElementById('usageRows');
        rows.innerHTML = '';
        for (const item of data.recent || []) {
          const row = document.createElement('tr');
          row.innerHTML = `
            <td>${item.timestamp ? new Date(item.timestamp).toLocaleString() : '-'}</td>
            <td>${item.model || '-'}</td>
            <td class="email" title="${item.accountId || ''}">${item.accountEmail || 'unknown'}</td>
            <td class="num">${fmtInt(item.promptTokens)}</td>
            <td class="num">${fmtInt(item.completionTokens)}</td>
            <td class="num">${fmtInt(item.totalTokens)}</td>
          `;
          rows.appendChild(row);
        }
      } catch (err) {
        document.getElementById('usageRows').innerHTML = `<tr><td colspan="6">${err.message}</td></tr>`;
      }
    }

    async function runModelTest() {
      const status = document.getElementById('modelTestStatus');
      const rows = document.getElementById('modelTestRows');
      status.textContent = tr('modelTestRunning');
      rows.innerHTML = '';
      try {
        const data = await apiPost('/dashboard/api/models/test', {});
        status.textContent = tr('modelTestDone', { ok: data.okCount, total: data.totalCount });
        for (const item of data.results || []) {
          const row = document.createElement('tr');
          row.innerHTML = `
            <td>${item.model}</td>
            <td class="${item.ok ? 'ok' : 'bad'}">${item.status}</td>
            <td class="num">${item.latencySeconds}s</td>
            <td>${item.ok ? 'OK' : (item.error || '-')}</td>
          `;
          rows.appendChild(row);
        }
      } catch (err) {
        status.textContent = tr('modelTestFailed', { message: err.message });
      }
    }

    async function refreshAccounts() {
      const status = document.getElementById('accountStatus');
      status.textContent = tr('readingAccountStatus');
      try {
        const response = await fetch('/dashboard/api/accounts', { cache: 'no-store' });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        window.lastAccounts = data;
        renderAccountGroupSwitch();
        renderCombinedTable();
        status.textContent = tr('accountsLoaded', { available: data.available, total: data.total, current: data.currentId || '-' });
      } catch (err) {
        status.textContent = tr('accountsFailed', { message: err.message });
      }
    }

    function routeLabel(strategy) {
      const key = {
        round_robin: 'routeRoundRobin',
        high_balance: 'routeHighBalance',
        random_round_robin: 'routeRandom',
        fixed: 'routeFixed',
      }[strategy] || 'routeRoundRobin';
      return tr(key);
    }

    function updateRoutingFixedState() {
      const strategy = document.getElementById('routingStrategy').value;
      document.getElementById('fixedAccount').disabled = strategy !== 'fixed';
    }

    function renderRouting(data) {
      window.lastRouting = data;
      const strategy = data.strategy || 'round_robin';
      document.getElementById('routingStrategy').value = strategy;
      const fixedSelect = document.getElementById('fixedAccount');
      fixedSelect.innerHTML = '';
      for (const account of data.accounts || []) {
        const option = document.createElement('option');
        option.value = account.id;
        option.textContent = account.email ? `${account.email} (${account.shortId})` : account.shortId;
        fixedSelect.appendChild(option);
      }
      fixedSelect.value = data.fixedAccountId || '';
      updateRoutingFixedState();
      document.getElementById('routingStatus').textContent = tr('routingLoaded', { strategy: routeLabel(strategy) });
    }

    async function refreshRouting() {
      const status = document.getElementById('routingStatus');
      status.textContent = tr('routingLoading');
      try {
        const response = await fetch('/dashboard/api/routing', { cache: 'no-store' });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        renderRouting(data);
      } catch (err) {
        status.textContent = tr('routingFailed', { message: err.message });
      }
    }

    async function saveRouting() {
      const strategy = document.getElementById('routingStrategy').value;
      const fixedAccountId = document.getElementById('fixedAccount').value;
      const status = document.getElementById('routingStatus');
      if (strategy === 'fixed' && !fixedAccountId) {
        status.textContent = tr('fixedAccountRequired');
        return;
      }
      try {
        const result = await apiPost('/dashboard/api/routing', { strategy, fixedAccountId });
        await refreshRouting();
        status.textContent = tr('routingSaved', { strategy: routeLabel(result.strategy) });
      } catch (err) {
        status.textContent = tr('routingFailed', { message: err.message });
      }
    }

    async function setDisabled(id, disabled) {
      if (String(id).startsWith('local:')) return;
      await apiPost(`/dashboard/api/accounts/${id}/disabled`, { disabled });
      await refreshAccounts();
    }

    async function resetAccount(id) {
      if (String(id).startsWith('local:')) return;
      await apiPost(`/dashboard/api/accounts/${id}/reset`);
      await refreshAccounts();
    }

    async function refreshToken(id) {
      if (String(id).startsWith('local:')) return;
      await apiPost(`/dashboard/api/accounts/${id}/refresh`);
      await refreshAccounts();
    }

    function parseCredentialText(text) {
      const trimmed = (text || '').trim();
      if (!trimmed) return [];
      try {
        const parsed = JSON.parse(trimmed);
        return Array.isArray(parsed) ? parsed : [parsed];
      } catch (_) {
        const lines = trimmed.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
        const items = [];
        for (const line of lines) {
          items.push(JSON.parse(line));
        }
        return items;
      }
    }

    async function readImportFiles() {
      const input = document.getElementById('importFiles');
      const files = Array.from(input.files || []);
      const items = [];
      for (const file of files) {
        const text = await file.text();
        items.push(...parseCredentialText(text));
      }
      return items;
    }

    function normalizeCredentialForImport(item) {
      return { ...item };
    }

    async function importAccounts() {
      const status = document.getElementById('accountStatus');
      try {
        const pasted = parseCredentialText(document.getElementById('importText').value);
        const files = await readImportFiles();
        const credentials = [...pasted, ...files].map(normalizeCredentialForImport);
        if (!credentials.length) throw new Error(tr('noImport'));
        status.textContent = tr('importing', { count: credentials.length });
        const result = await apiPost('/dashboard/api/accounts/bulk-import', { credentials });
        status.textContent = tr('importDone', { success: result.successCount, fail: result.failCount });
        document.getElementById('importText').value = '';
        document.getElementById('importFiles').value = '';
        await refreshAccounts();
      } catch (err) {
        status.textContent = tr('importFailed', { message: err.message });
      }
    }

    function selectedAccountIds() {
      return Array.from(document.querySelectorAll('.accountSelect:checked'))
        .map((node) => node.value)
        .filter((value) => value && !value.startsWith('local:'))
        .map((value) => Number(value))
        .filter((value) => Number.isFinite(value));
    }

    function toggleAllAccounts(checked) {
      for (const node of document.querySelectorAll('.accountSelect')) {
        node.checked = checked;
      }
    }

    async function deleteSelectedAccounts() {
      const ids = selectedAccountIds();
      if (!ids.length) {
        document.getElementById('accountStatus').textContent = tr('selectBeforeDelete');
        return;
      }
      if (!confirm(tr('confirmDelete', { count: ids.length }))) return;
      const status = document.getElementById('accountStatus');
      status.textContent = tr('deleting', { count: ids.length });
      try {
        const result = await apiPost('/dashboard/api/accounts/bulk-delete', { ids });
        status.textContent = tr('deleteDone', { success: result.successCount, fail: result.failCount });
        await refreshAccounts();
        await refreshBalances(false);
      } catch (err) {
        status.textContent = tr('deleteFailed', { message: err.message });
      }
    }

    function accountGroups() {
      const data = window.lastAccounts || {};
      const groups = data.groups || [];
      if (groups.length) return groups;
      return [{ id: 'legacy', title: tr('groupOld'), credentials: data.credentials || [] }];
    }

    function activeGroup() {
      const groups = accountGroups();
      if (!groups.find((group) => group.id === currentAccountGroup)) {
        currentAccountGroup = groups[0]?.id || 'legacy';
        localStorage.setItem('accountGroup', currentAccountGroup);
      }
      return groups.find((group) => group.id === currentAccountGroup) || groups[0] || { credentials: [] };
    }

    function renderAccountGroupSwitch() {
      const wrap = document.getElementById('accountGroupSwitch');
      if (!wrap) return;
      wrap.innerHTML = '';
      for (const group of accountGroups()) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = group.id === currentAccountGroup ? 'active' : '';
        const suffix = group.active ? tr('groupActiveSuffix') : tr('groupPausedSuffix');
        const title = currentLang === 'en' ? (group.titleEn || group.title) : group.title;
        button.textContent = `${title} (${group.count}) · ${suffix}`;
        button.onclick = () => {
          currentAccountGroup = group.id;
          localStorage.setItem('accountGroup', currentAccountGroup);
          renderAccountGroupSwitch();
          renderCombinedTable();
        };
        wrap.appendChild(button);
      }
    }

    function renderCombinedTable() {
      const group = activeGroup();
      const balanceData = window.lastBalances || { accounts: [] };
      const balancesById = new Map((balanceData.accounts || []).map((item) => [Number(item.id), item]));
      const balancesByEmail = new Map((balanceData.accounts || []).map((item) => [String(item.email || '').toLowerCase(), item]));
      const rows = document.getElementById('accountRows');
      rows.innerHTML = '';
      const groupBalances = [];
      for (const item of group.credentials || []) {
        const row = document.createElement('tr');
        const disabled = Boolean(item.disabled);
        const current = Boolean(item.isCurrent);
        const balance = (item.source === 'local'
          ? balancesByEmail.get(String(item.email || '').toLowerCase())
          : balancesById.get(Number(item.id))) || item.balance;
        const balanceOk = Boolean(balance && balance.ok);
        const state = current ? tr('current') : disabled ? tr('disabled') : balanceOk ? tr('ok') : (item.source === 'local' ? tr('localAccountHint') : tr('failed'));
        const stateClass = current || (!disabled && (balanceOk || item.source === 'local')) ? 'ok' : 'bad';
        const remPct = balance && balance.usageLimit > 0 ? balance.remaining / balance.usageLimit * 100 : NaN;
        if (balanceOk) groupBalances.push(balance);
        const actions = item.manageable ? `
            <button class="mini ${disabled ? '' : 'danger'}" onclick="setDisabled('${item.id}', ${!disabled})">${disabled ? tr('enable') : tr('disable')}</button>
            <button class="mini" onclick="resetAccount('${item.id}')">${tr('reset')}</button>
            <button class="mini" onclick="refreshToken('${item.id}')">${tr('refresh')}</button>
          ` : `<span class="muted">${tr('localAccountHint')}</span>`;
        row.innerHTML = `
          <td class="check"><input type="checkbox" class="accountSelect" value="${item.id}" /></td>
          <td>${item.displayId || item.id}</td>
          <td class="email" title="${item.accountId || item.email || ''}">${item.email || item.shortId || '<span class="muted">unknown</span>'}</td>
          <td class="${stateClass}">${state}</td>
          <td class="num">${balanceOk ? fmt(balance.currentUsage) : '-'}</td>
          <td class="num ${balanceOk && balance.remaining <= 5 ? 'warn' : ''}">${balanceOk ? fmt(balance.remaining) : '-'}</td>
          <td class="num">${balanceOk ? fmt(balance.usageLimit) : '-'}</td>
          <td class="num hide-sm">${balanceOk ? `${pct(remPct)}${balance.estimated ? ` <span class="muted">${tr('estimatedBalance')}</span>` : ''}` : '<span class="muted">-</span>'}</td>
          <td class="num">${item.successCount ?? 0}</td>
          <td class="num ${item.failureCount > 0 || item.refreshFailureCount > 0 ? 'warn' : ''}">${item.failureCount ?? 0}/${item.refreshFailureCount ?? 0}</td>
          <td class="actions">
            ${actions}
          </td>
        `;
        rows.appendChild(row);
      }
      renderGroupSummary(group, groupBalances);
    }

    function renderGroupSummary(group, balances) {
      if (!group || !balances.length) return;
      const totalUsed = balances.reduce((sum, item) => sum + Number(item.currentUsage || 0), 0);
      const totalLimit = balances.reduce((sum, item) => sum + Number(item.usageLimit || 0), 0);
      const totalRemaining = balances.reduce((sum, item) => sum + Number(item.remaining || 0), 0);
      const remainingPct = totalLimit > 0 ? totalRemaining / totalLimit * 100 : 0;
      const okCount = balances.filter((item) => item.ok).length;
      const estimated = balances.some((item) => item.estimated);
      document.getElementById('totalAccounts').textContent = group.count ?? (group.credentials || []).length;
      document.getElementById('okAccounts').textContent = `${okCount} ok / ${Math.max(0, (group.credentials || []).length - okCount)} fail`;
      document.getElementById('totalRemaining').textContent = fmt(totalRemaining);
      document.getElementById('totalLimit').textContent = fmt(totalLimit);
      document.getElementById('totalUsed').textContent = fmt(totalUsed);
      document.getElementById('remainingPct').textContent = pct(remainingPct);
      document.getElementById('remainingBar').style.width = `${Math.max(0, Math.min(100, remainingPct))}%`;
      if (estimated) {
        document.getElementById('updatedAt').textContent = tr('estimatedBalance');
      }
    }

    function render(data) {
      window.lastBalances = data;
      const remainingPct = data.totalLimit > 0 ? data.totalRemaining / data.totalLimit * 100 : 0;
      document.getElementById('totalAccounts').textContent = data.totalCount;
      document.getElementById('okAccounts').textContent = `${data.okCount} ok / ${data.failCount} fail`;
      document.getElementById('totalRemaining').textContent = fmt(data.totalRemaining);
      document.getElementById('totalLimit').textContent = fmt(data.totalLimit);
      document.getElementById('totalUsed').textContent = fmt(data.totalUsed);
      document.getElementById('remainingPct').textContent = pct(remainingPct);
      document.getElementById('remainingBar').style.width = `${Math.max(0, Math.min(100, remainingPct))}%`;
      document.getElementById('updatedAt').textContent = `${new Date(data.updatedAt).toLocaleTimeString()} ${data.cacheHit ? 'cache' : 'live'}`;
      renderCombinedTable();
    }

    setLanguage(currentLang);
    document.getElementById('status').textContent = tr('readingCache');
    document.getElementById('routingStatus').textContent = tr('routingLoading');
    document.getElementById('accountStatus').textContent = tr('readingAccountStatus');
    loadSettings();
    refreshRouting();
    refreshBalances(false);
    refreshAccounts();
    refreshUsage();
  </script>
</body>
</html>
"""


def _read_cache() -> dict[str, Any] | None:
    try:
        if not BALANCE_CACHE_FILE.exists():
            return None
        with open(BALANCE_CACHE_FILE, "r", encoding="utf-8") as f:
            payload = json.load(f)
        return payload if isinstance(payload, dict) else None
    except Exception:
        return None


def _is_cache_fresh(payload: dict[str, Any] | None) -> bool:
    if not payload:
        return False
    updated_at_epoch = float(payload.get("updatedAtEpoch") or 0)
    return updated_at_epoch > 0 and (time.time() - updated_at_epoch) < BALANCE_CACHE_TTL_SECONDS


def _write_cache(payload: dict[str, Any]) -> None:
    BALANCE_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = BALANCE_CACHE_FILE.with_suffix(".json.tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    tmp_path.replace(BALANCE_CACHE_FILE)


def _kiro_get(path: str) -> Any:
    req = urllib.request.Request(
        f"{KIRO_RS_BASE_URL}{path}",
        headers={"x-api-key": KIRO_RS_ADMIN_KEY},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _kiro_post(path: str) -> Any:
    req = urllib.request.Request(
        f"{KIRO_RS_BASE_URL}{path}",
        headers={"x-api-key": KIRO_RS_ADMIN_KEY},
        data=b"",
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _kiro_post_json(path: str, payload: dict[str, Any]) -> Any:
    req = urllib.request.Request(
        f"{KIRO_RS_BASE_URL}{path}",
        headers={
            "x-api-key": KIRO_RS_ADMIN_KEY,
            "Content-Type": "application/json",
        },
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _kiro_delete(path: str) -> Any:
    req = urllib.request.Request(
        f"{KIRO_RS_BASE_URL}{path}",
        headers={"x-api-key": KIRO_RS_ADMIN_KEY},
        method="DELETE",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _fetch_balance(account_id: Any) -> dict[str, Any]:
    return _kiro_get(f"/api/admin/credentials/{account_id}/balance")


def _get_balance(account: dict[str, Any]) -> dict[str, Any]:
    account_id = account.get("id")
    email = account.get("email")
    try:
        try:
            balance = _fetch_balance(account_id)
        except Exception:
            _kiro_post(f"/api/admin/credentials/{account_id}/refresh")
            balance = _fetch_balance(account_id)
        return {
            "id": account_id,
            "email": email,
            "ok": True,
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
            "currentUsage": 0.0,
            "usageLimit": 0.0,
            "remaining": 0.0,
            "usagePercentage": 0.0,
            "nextResetAt": None,
            "error": str(exc),
        }


def _fetch_live_balances_payload() -> dict[str, Any]:
    status = _kiro_get("/api/admin/credentials")
    accounts = status.get("credentials") or []
    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=8) as executor:
        futures = [executor.submit(_get_balance, account) for account in accounts]
        for future in as_completed(futures):
            results.append(future.result())

    results.sort(key=lambda item: int(item.get("id") or 0))
    ok_items = [item for item in results if item.get("ok")]
    total_used = sum(float(item.get("currentUsage") or 0) for item in ok_items)
    total_limit = sum(float(item.get("usageLimit") or 0) for item in ok_items)
    total_remaining = sum(float(item.get("remaining") or 0) for item in ok_items)
    updated_at_epoch = time.time()
    return {
        "updatedAt": datetime.now().isoformat(),
        "updatedAtEpoch": updated_at_epoch,
        "cacheTtlSeconds": BALANCE_CACHE_TTL_SECONDS,
        "cacheExpiresAtEpoch": updated_at_epoch + BALANCE_CACHE_TTL_SECONDS,
        "cacheHit": False,
        "totalCount": len(results),
        "okCount": len(ok_items),
        "failCount": len(results) - len(ok_items),
        "totalUsed": total_used,
        "totalLimit": total_limit,
        "totalRemaining": total_remaining,
        "accounts": results,
    }


def _balances_payload(force_refresh: bool = False) -> dict[str, Any]:
    with BALANCE_CACHE_LOCK:
        cached = _read_cache()
        if not force_refresh and cached:
            cached["cacheHit"] = True
            cached["cacheTtlSeconds"] = BALANCE_CACHE_TTL_SECONDS
            cached["cacheStale"] = not _is_cache_fresh(cached)
            return cached

        fresh = _fetch_live_balances_payload()
        _write_cache(fresh)
        return fresh


async def refresh_balance_cache_periodically() -> None:
    if not BALANCE_AUTO_REFRESH:
        logger.info("Balance auto refresh disabled")
        return

    interval = max(60, BALANCE_CACHE_TTL_SECONDS)
    logger.info(f"Balance auto refresh started (interval={interval}s)")

    while True:
        try:
            cached = _read_cache()
            if not _is_cache_fresh(cached):
                logger.info("Balance cache is stale or missing; refreshing now")
                payload = await asyncio.to_thread(_balances_payload, True)
                logger.info(
                    "Balance cache refreshed: "
                    f"{payload.get('okCount')}/{payload.get('totalCount')} accounts ok, "
                    f"remaining={payload.get('totalRemaining')}"
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(f"Balance auto refresh failed: {exc}")

        await asyncio.sleep(interval)


def _mask_secret(value: Any) -> str:
    text = "" if value is None else str(value)
    if not text:
        return ""
    if len(text) <= 8:
        return "*" * len(text)
    return f"{text[:4]}...{text[-4:]}"


def _read_env_file() -> dict[str, str]:
    values: dict[str, str] = {}
    if not ENV_FILE.exists():
        return values
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, raw_value = stripped.split("=", 1)
        value = raw_value.strip()
        if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
            value = value[1:-1]
        values[key.strip()] = value
    return values


def _quote_env_value(value: Any) -> str:
    text = "" if value is None else str(value)
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _write_env_file(updates: dict[str, Any]) -> None:
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines() if ENV_FILE.exists() else []
    seen: set[str] = set()
    output: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            output.append(line)
            continue
        key = stripped.split("=", 1)[0].strip()
        if key in updates:
            output.append(f"{key}={_quote_env_value(updates[key])}")
            seen.add(key)
        else:
            output.append(line)
    for key, value in updates.items():
        if key not in seen:
            output.append(f"{key}={_quote_env_value(value)}")
    ENV_FILE.write_text("\n".join(output) + "\n", encoding="utf-8")


def _read_kiro_rs_config() -> dict[str, Any]:
    if not KIRO_RS_CONFIG_FILE.exists():
        return {}
    return json.loads(KIRO_RS_CONFIG_FILE.read_text(encoding="utf-8"))


def _write_kiro_rs_config(updates: dict[str, Any]) -> None:
    config = _read_kiro_rs_config()
    config.update(updates)
    KIRO_RS_CONFIG_FILE.write_text(
        json.dumps(config, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _settings_payload(reveal: bool = False) -> dict[str, Any]:
    env_values = _read_env_file()
    rs_config = _read_kiro_rs_config()

    def env_value(name: str, default: str = "") -> str:
        return str(env_values.get(name, os.getenv(name, default)) or "")

    def secret(value: Any) -> dict[str, Any]:
        text = "" if value is None else str(value)
        return {
            "value": text if reveal else "",
            "masked": _mask_secret(text),
            "isSet": bool(text),
        }

    return {
        "gateway": {
            "envFile": str(ENV_FILE),
            "proxyApiKey": secret(env_value("PROXY_API_KEY")),
            "dashboardApiKey": secret(env_value("KIRO_DASHBOARD_API_KEY")),
            "serverHost": env_value("SERVER_HOST", "127.0.0.1"),
            "serverPort": env_value("SERVER_PORT", "9011"),
            "vpnProxyUrl": env_value("VPN_PROXY_URL"),
            "balanceCacheFile": env_value("KIRO_BALANCE_CACHE_FILE", env_value("BALANCE_CACHE_FILE", "balance-cache.local.json")),
            "balanceCacheTtlSeconds": int(env_value("KIRO_BALANCE_CACHE_TTL_SECONDS", "1800") or "1800"),
            "usageLedgerFile": env_value("KIRO_USAGE_LEDGER_FILE", "token-usage.local.json"),
            "usageLedgerMaxRecords": int(env_value("KIRO_USAGE_LEDGER_MAX_RECORDS", "100000") or "100000"),
            "modelTestTimeoutSeconds": int(env_value("KIRO_MODEL_TEST_TIMEOUT_SECONDS", "45") or "45"),
        },
        "accountService": {
            "configFile": str(KIRO_RS_CONFIG_FILE),
            "baseUrl": env_value("KIRO_RS_BASE_URL", KIRO_RS_BASE_URL),
            "host": str(rs_config.get("host") or "127.0.0.1"),
            "port": int(rs_config.get("port") or 8990),
            "apiKey": secret(rs_config.get("apiKey")),
            "adminApiKey": secret(env_value("KIRO_RS_ADMIN_KEY", rs_config.get("adminApiKey") or "")),
            "proxyUrl": str(rs_config.get("proxyUrl") or ""),
            "region": str(rs_config.get("region") or "us-east-1"),
            "loadBalancingMode": str(rs_config.get("loadBalancingMode") or "balanced"),
            "tlsBackend": str(rs_config.get("tlsBackend") or "native-tls"),
        },
        "notes": {
            "restartRequired": [
                "PROXY_API_KEY",
                "KIRO_DASHBOARD_API_KEY",
                "KIRO_RS_BASE_URL",
                "KIRO_RS_ADMIN_KEY",
                "KIRO_BALANCE_CACHE_TTL_SECONDS",
                "KIRO_MODEL_TEST_TIMEOUT_SECONDS",
                "KIRO_USAGE_LEDGER_MAX_RECORDS",
                "kiro-rs config changes",
            ]
        },
    }


def _require_dashboard_access(request: Request) -> None:
    host = request.client.host if request.client else ""
    if host in DASHBOARD_ALLOWED_HOSTS:
        return
    provided = request.headers.get("x-dashboard-key") or request.query_params.get("dashboard_key")
    if DASHBOARD_API_KEY and provided == DASHBOARD_API_KEY:
        return
    raise HTTPException(status_code=403, detail="Dashboard is restricted to localhost by default.")


def _json(payload: dict[str, Any], status_code: int = 200) -> Response:
    return Response(
        content=json.dumps(payload, ensure_ascii=False),
        media_type="application/json; charset=utf-8",
        status_code=status_code,
    )


def _merge_usage_counts_into_accounts(payload: dict[str, Any]) -> dict[str, Any]:
    credentials = payload.get("credentials")
    if not isinstance(credentials, list):
        return payload

    usage_counts = get_account_usage_counts()
    if not usage_counts:
        return payload

    for account in credentials:
        if not isinstance(account, dict):
            continue
        keys = [
            str(account.get("email") or "").strip().lower(),
            str(account.get("id") or "").strip(),
        ]
        usage = next((usage_counts[key] for key in keys if key and key in usage_counts), None)
        if not usage:
            continue

        account["gatewaySuccessCount"] = int(usage.get("successCount") or 0)
        account["gatewayFailureCount"] = int(usage.get("failureCount") or 0)
        account["gatewayRequestCount"] = int(usage.get("requestCount") or 0)
        account["successCount"] = max(
            int(account.get("successCount") or 0),
            int(usage.get("successCount") or 0),
        )
        account["failureCount"] = max(
            int(account.get("failureCount") or 0),
            int(usage.get("failureCount") or 0),
        )
        if usage.get("lastUsedAt") and not account.get("lastUsedAt"):
            account["lastUsedAt"] = usage.get("lastUsedAt")
    return payload


def _merge_runtime_counts_into_accounts(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    credentials = payload.get("credentials")
    if not isinstance(credentials, list):
        return payload

    try:
        manager = request.app.state.account_manager
        accounts = getattr(manager, "_accounts", {})
    except Exception:
        return payload

    by_email: dict[str, Any] = {}
    for account_id, account in accounts.items():
        try:
            email = manager._account_email(account_id)
        except Exception:
            email = None
        if email:
            by_email[str(email).strip().lower()] = account

    for item in credentials:
        if not isinstance(item, dict):
            continue
        email = str(item.get("email") or "").strip().lower()
        account = by_email.get(email)
        if not account:
            continue
        stats = getattr(account, "stats", None)
        success_count = int(getattr(stats, "successful_requests", 0) or 0)
        failure_count = max(
            int(getattr(stats, "failed_requests", 0) or 0),
            int(getattr(account, "failures", 0) or 0),
        )
        item["successCount"] = max(int(item.get("successCount") or 0), success_count)
        item["failureCount"] = max(int(item.get("failureCount") or 0), failure_count)
    return payload


def _local_account_group_meta(manager: Any) -> dict[str, dict[str, str]]:
    groups: dict[str, dict[str, str]] = {}
    for entry in getattr(manager, "_credentials_config", []) or []:
        if not isinstance(entry, dict):
            continue
        path = str(entry.get("path") or "").strip()
        if not path:
            continue
        group_id = str(entry.get("group_id") or "uploaded_2026_07_09").strip() or "uploaded_2026_07_09"
        title = str(entry.get("group_title") or "第二组：2026-07-09").strip() or "第二组：2026-07-09"
        title_en = str(entry.get("group_title_en") or "Group 2: 2026-07-09").strip() or "Group 2: 2026-07-09"
        entry_path = Path(path).expanduser()
        try:
            resolved = entry_path.resolve()
        except Exception:
            resolved = entry_path
        keys = {str(resolved).lower(), str(entry_path).replace("\\", "/").lower()}
        if entry_path.is_dir():
            try:
                for file_path in entry_path.iterdir():
                    if file_path.is_file():
                        keys.add(str(file_path.resolve()).lower())
            except Exception:
                pass
        for key in keys:
            groups[key] = {"id": group_id, "title": title, "titleEn": title_en}
    return groups


def _runtime_account_rows(request: Request) -> list[dict[str, Any]]:
    manager = getattr(request.app.state, "account_manager", None)
    if not manager:
        return []

    usage_counts = get_account_usage_counts()
    monthly_usage_counts = get_account_usage_counts(period="current_month")
    account_ids = list(getattr(manager, "_accounts", {}).keys())
    current_index = int(getattr(manager, "_current_account_index", 0) or 0)
    group_meta = _local_account_group_meta(manager)
    rows: list[dict[str, Any]] = []

    for index, account_id in enumerate(account_ids, start=1):
        account = manager._accounts.get(account_id)
        filename = Path(account_id).name
        email = manager._account_email(account_id)
        meta = group_meta.get(str(account_id).lower()) or {
            "id": "new_uploaded",
            "title": "第二组：2026-07-09",
            "titleEn": "Group 2: 2026-07-09",
        }
        usage = (
            usage_counts.get(account_id)
            or usage_counts.get(filename)
            or usage_counts.get((email or "").lower())
            or {}
        )
        monthly_usage = (
            monthly_usage_counts.get(account_id)
            or monthly_usage_counts.get(filename)
            or monthly_usage_counts.get((email or "").lower())
            or {}
        )
        stats = getattr(account, "stats", None)
        monthly_tokens = int(monthly_usage.get("totalTokens") or 0)
        estimated_used = monthly_tokens / ESTIMATED_TOKENS_PER_CREDIT if ESTIMATED_TOKENS_PER_CREDIT > 0 else 0.0
        estimated_used = max(0.0, min(LOCAL_ACCOUNT_USAGE_LIMIT, estimated_used))
        estimated_remaining = max(0.0, LOCAL_ACCOUNT_USAGE_LIMIT - estimated_used)
        rows.append(
            {
                "id": f"local:{index}",
                "displayId": index,
                "source": "local",
                "groupId": meta["id"],
                "groupTitle": meta["title"],
                "groupTitleEn": meta["titleEn"],
                "manageable": False,
                "accountId": account_id,
                "shortId": filename,
                "email": email,
                "disabled": False,
                "isCurrent": index - 1 == current_index % max(1, len(account_ids)),
                "quotaPausedUntil": getattr(account, "quota_exhausted_until", 0.0) if account else 0.0,
                "successCount": int(usage.get("successCount") or getattr(stats, "successful_requests", 0) or 0),
                "failureCount": int(usage.get("failureCount") or getattr(stats, "failed_requests", 0) or 0),
                "refreshFailureCount": 0,
                "requestCount": int(usage.get("requestCount") or getattr(stats, "total_requests", 0) or 0),
                "balance": {
                    "ok": True,
                    "estimated": True,
                    "currentUsage": round(estimated_used, 2),
                    "usageLimit": LOCAL_ACCOUNT_USAGE_LIMIT,
                    "remaining": round(estimated_remaining, 2),
                    "usagePercentage": round((estimated_used / LOCAL_ACCOUNT_USAGE_LIMIT * 100.0) if LOCAL_ACCOUNT_USAGE_LIMIT > 0 else 0.0, 1),
                    "totalTokens": monthly_tokens,
                    "period": "current_month",
                },
            }
        )
    return rows


def _grouped_accounts_payload(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    legacy_rows = payload.get("credentials") or []
    for item in legacy_rows:
        if not isinstance(item, dict):
            continue
        item.setdefault("source", "kiro_rs")
        item.setdefault("groupId", "legacy")
        item.setdefault("manageable", True)
        item.setdefault("displayId", item.get("id"))

    new_rows = _runtime_account_rows(request)
    local_groups: dict[str, dict[str, Any]] = {}
    for row in new_rows:
        group_id = str(row.get("groupId") or "new_uploaded")
        group = local_groups.setdefault(
            group_id,
            {
                "id": group_id,
                "title": row.get("groupTitle") or "第二组：昨天上传",
                "titleEn": row.get("groupTitleEn") or "Group 2: Uploaded Yesterday",
                "active": True,
                "count": 0,
                "credentials": [],
            },
        )
        group["credentials"].append(row)
        group["count"] += 1

    preferred_order = {"uploaded_2026_07_09": 0, "new_uploaded": 0, "uploaded_2026_07_18": 1}
    grouped_local_rows = sorted(
        local_groups.values(),
        key=lambda item: (preferred_order.get(str(item.get("id")), 50), str(item.get("title") or "")),
    )
    payload["groups"] = grouped_local_rows + [
        {
            "id": "legacy",
            "title": "第一组：旧账号",
            "titleEn": "Group 1: Legacy",
            "active": False,
            "count": len(legacy_rows),
            "credentials": legacy_rows,
        },
    ]
    payload["credentials"] = new_rows
    payload["total"] = len(new_rows)
    payload["available"] = len([item for item in new_rows if not item.get("disabled")])
    current = next((item for item in new_rows if item.get("isCurrent")), None)
    payload["currentId"] = current.get("displayId") if current else None
    payload["legacyTotal"] = len(legacy_rows)
    return payload


def _test_model_once(base_url: str, model: str, timeout: int) -> dict[str, Any]:
    started = time.time()
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "Reply with OK only."}],
        "max_tokens": 16,
        "stream": False,
    }
    req = urllib.request.Request(
        f"{base_url}/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {PROXY_API_KEY}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return {
            "model": model,
            "ok": True,
            "status": "OK",
            "latencySeconds": round(time.time() - started, 2),
            "usage": body.get("usage") or {},
        }
    except Exception as exc:
        return {
            "model": model,
            "ok": False,
            "status": "failed",
            "latencySeconds": round(time.time() - started, 2),
            "error": str(exc)[:500],
        }


@router.get("/dashboard", include_in_schema=False)
def dashboard(request: Request) -> Response:
    _require_dashboard_access(request)
    return Response(content=HTML, media_type="text/html; charset=utf-8")


@router.get("/dashboar", include_in_schema=False)
def dashboard_typo_redirect(request: Request) -> RedirectResponse:
    _require_dashboard_access(request)
    return RedirectResponse(url="/dashboard", status_code=307)


@router.get("/dashboard/api/balances", include_in_schema=False)
def dashboard_balances(request: Request, force: bool = Query(False)) -> Response:
    _require_dashboard_access(request)
    try:
        payload = _balances_payload(force_refresh=force)
        return Response(
            content=json.dumps(payload, ensure_ascii=False),
            media_type="application/json; charset=utf-8",
        )
    except urllib.error.HTTPError as exc:
        body = {"error": exc.read().decode("utf-8", "replace")}
        return Response(
            content=json.dumps(body, ensure_ascii=False),
            status_code=exc.code,
            media_type="application/json; charset=utf-8",
        )
    except Exception as exc:
        return Response(
            content=json.dumps({"error": str(exc)}, ensure_ascii=False),
            status_code=500,
            media_type="application/json; charset=utf-8",
        )


@router.get("/dashboard/api/accounts", include_in_schema=False)
def dashboard_accounts(request: Request) -> Response:
    _require_dashboard_access(request)
    try:
        payload = _kiro_get("/api/admin/credentials")
        payload = _merge_usage_counts_into_accounts(payload)
        payload = _merge_runtime_counts_into_accounts(payload, request)
        payload = _grouped_accounts_payload(payload, request)
        return Response(
            content=json.dumps(payload, ensure_ascii=False),
            media_type="application/json; charset=utf-8",
        )
    except urllib.error.HTTPError as exc:
        body = {"error": exc.read().decode("utf-8", "replace")}
        return Response(
            content=json.dumps(body, ensure_ascii=False),
            status_code=exc.code,
            media_type="application/json; charset=utf-8",
        )
    except Exception as exc:
        return Response(
            content=json.dumps({"error": str(exc)}, ensure_ascii=False),
            status_code=500,
            media_type="application/json; charset=utf-8",
        )


@router.get("/dashboard/api/routing", include_in_schema=False)
def dashboard_get_routing(request: Request) -> Response:
    _require_dashboard_access(request)
    try:
        manager = request.app.state.account_manager
        config = manager.get_routing_config()
        accounts = [
            {
                "id": account_id,
                "email": manager._account_email(account_id),
                "shortId": Path(account_id).name,
            }
            for account_id in manager._accounts.keys()
        ]
        payload = {
            "strategy": config.get("strategy"),
            "fixedAccountId": config.get("fixedAccountId"),
            "accounts": accounts,
        }
        return Response(
            content=json.dumps(payload, ensure_ascii=False),
            media_type="application/json; charset=utf-8",
        )
    except Exception as exc:
        return Response(
            content=json.dumps({"error": str(exc)}, ensure_ascii=False),
            status_code=500,
            media_type="application/json; charset=utf-8",
        )


@router.post("/dashboard/api/routing", include_in_schema=False)
async def dashboard_set_routing(request: Request) -> Response:
    _require_dashboard_access(request)
    try:
        body = await request.json()
        manager = request.app.state.account_manager
        payload = await manager.set_routing_config(
            str(body.get("strategy") or "round_robin"),
            str(body.get("fixedAccountId") or ""),
        )
        return Response(
            content=json.dumps(payload, ensure_ascii=False),
            media_type="application/json; charset=utf-8",
        )
    except Exception as exc:
        return Response(
            content=json.dumps({"error": str(exc)}, ensure_ascii=False),
            status_code=500,
            media_type="application/json; charset=utf-8",
        )


@router.post("/dashboard/api/accounts/{account_id}/disabled", include_in_schema=False)
async def dashboard_set_account_disabled(account_id: int, request: Request) -> Response:
    _require_dashboard_access(request)
    try:
        body = await request.json()
        payload = _kiro_post_json(
            f"/api/admin/credentials/{account_id}/disabled",
            {"disabled": bool(body.get("disabled"))},
        )
        return Response(
            content=json.dumps(payload, ensure_ascii=False),
            media_type="application/json; charset=utf-8",
        )
    except urllib.error.HTTPError as exc:
        body = {"error": exc.read().decode("utf-8", "replace")}
        return Response(
            content=json.dumps(body, ensure_ascii=False),
            status_code=exc.code,
            media_type="application/json; charset=utf-8",
        )
    except Exception as exc:
        return Response(
            content=json.dumps({"error": str(exc)}, ensure_ascii=False),
            status_code=500,
            media_type="application/json; charset=utf-8",
        )


@router.post("/dashboard/api/accounts/{account_id}/reset", include_in_schema=False)
def dashboard_reset_account(account_id: int, request: Request) -> Response:
    _require_dashboard_access(request)
    try:
        payload = _kiro_post(f"/api/admin/credentials/{account_id}/reset")
        return Response(
            content=json.dumps(payload, ensure_ascii=False),
            media_type="application/json; charset=utf-8",
        )
    except urllib.error.HTTPError as exc:
        body = {"error": exc.read().decode("utf-8", "replace")}
        return Response(
            content=json.dumps(body, ensure_ascii=False),
            status_code=exc.code,
            media_type="application/json; charset=utf-8",
        )
    except Exception as exc:
        return Response(
            content=json.dumps({"error": str(exc)}, ensure_ascii=False),
            status_code=500,
            media_type="application/json; charset=utf-8",
        )


@router.post("/dashboard/api/accounts/{account_id}/refresh", include_in_schema=False)
def dashboard_refresh_account(account_id: int, request: Request) -> Response:
    _require_dashboard_access(request)
    try:
        payload = _kiro_post(f"/api/admin/credentials/{account_id}/refresh")
        return Response(
            content=json.dumps(payload, ensure_ascii=False),
            media_type="application/json; charset=utf-8",
        )
    except urllib.error.HTTPError as exc:
        body = {"error": exc.read().decode("utf-8", "replace")}
        return Response(
            content=json.dumps(body, ensure_ascii=False),
            status_code=exc.code,
            media_type="application/json; charset=utf-8",
        )
    except Exception as exc:
        return Response(
            content=json.dumps({"error": str(exc)}, ensure_ascii=False),
            status_code=500,
            media_type="application/json; charset=utf-8",
        )


@router.post("/dashboard/api/accounts/bulk-import", include_in_schema=False)
async def dashboard_bulk_import_accounts(request: Request) -> Response:
    _require_dashboard_access(request)
    try:
        body = await request.json()
        credentials = body.get("credentials") or []
        if not isinstance(credentials, list):
            raise ValueError("credentials must be a list")

        results = []
        for index, credential in enumerate(credentials):
            try:
                if not isinstance(credential, dict):
                    raise ValueError("credential must be an object")
                payload = dict(credential)
                result = _kiro_post_json("/api/admin/credentials", payload)
                results.append({"index": index, "ok": True, "result": result})
            except Exception as exc:
                results.append({"index": index, "ok": False, "error": str(exc)})

        success_count = len([item for item in results if item.get("ok")])
        response = {
            "successCount": success_count,
            "failCount": len(results) - success_count,
            "results": results,
        }
        return Response(
            content=json.dumps(response, ensure_ascii=False),
            media_type="application/json; charset=utf-8",
        )
    except Exception as exc:
        return Response(
            content=json.dumps({"error": str(exc)}, ensure_ascii=False),
            status_code=500,
            media_type="application/json; charset=utf-8",
        )


@router.post("/dashboard/api/accounts/bulk-delete", include_in_schema=False)
async def dashboard_bulk_delete_accounts(request: Request) -> Response:
    _require_dashboard_access(request)
    try:
        body = await request.json()
        ids = body.get("ids") or []
        if not isinstance(ids, list):
            raise ValueError("ids must be a list")

        results = []
        for account_id in ids:
            try:
                result = _kiro_delete(f"/api/admin/credentials/{int(account_id)}")
                results.append({"id": account_id, "ok": True, "result": result})
            except Exception as exc:
                results.append({"id": account_id, "ok": False, "error": str(exc)})

        success_count = len([item for item in results if item.get("ok")])
        response = {
            "successCount": success_count,
            "failCount": len(results) - success_count,
            "results": results,
        }
        return Response(
            content=json.dumps(response, ensure_ascii=False),
            media_type="application/json; charset=utf-8",
        )
    except Exception as exc:
        return Response(
            content=json.dumps({"error": str(exc)}, ensure_ascii=False),
            status_code=500,
            media_type="application/json; charset=utf-8",
        )


@router.get("/dashboard/api/usage", include_in_schema=False)
def dashboard_usage(request: Request, limit: int = Query(50)) -> Response:
    _require_dashboard_access(request)
    return _json(get_usage_summary(limit=max(1, min(limit, 200))))


@router.get("/dashboard/api/settings", include_in_schema=False)
def dashboard_get_settings(request: Request, reveal: bool = Query(False)) -> Response:
    _require_dashboard_access(request)
    return _json(_settings_payload(reveal=reveal))


@router.post("/dashboard/api/settings", include_in_schema=False)
async def dashboard_save_settings(request: Request) -> Response:
    _require_dashboard_access(request)
    body = await request.json()
    gateway = body.get("gateway") or {}
    account_service = body.get("accountService") or {}

    env_updates: dict[str, Any] = {}
    env_map = {
        "proxyApiKey": "PROXY_API_KEY",
        "dashboardApiKey": "KIRO_DASHBOARD_API_KEY",
        "serverHost": "SERVER_HOST",
        "serverPort": "SERVER_PORT",
        "vpnProxyUrl": "VPN_PROXY_URL",
        "balanceCacheFile": "KIRO_BALANCE_CACHE_FILE",
        "balanceCacheTtlSeconds": "KIRO_BALANCE_CACHE_TTL_SECONDS",
        "usageLedgerFile": "KIRO_USAGE_LEDGER_FILE",
        "usageLedgerMaxRecords": "KIRO_USAGE_LEDGER_MAX_RECORDS",
        "modelTestTimeoutSeconds": "KIRO_MODEL_TEST_TIMEOUT_SECONDS",
    }
    for source_key, env_key in env_map.items():
        if source_key in gateway:
            value = gateway[source_key]
            if source_key in {"proxyApiKey", "dashboardApiKey"} and not value:
                continue
            env_updates[env_key] = value
    if "balanceCacheFile" in gateway:
        env_updates["BALANCE_CACHE_FILE"] = gateway["balanceCacheFile"]

    if "baseUrl" in account_service:
        env_updates["KIRO_RS_BASE_URL"] = account_service["baseUrl"]
    if "adminApiKey" in account_service and account_service.get("adminApiKey"):
        env_updates["KIRO_RS_ADMIN_KEY"] = account_service["adminApiKey"]

    rs_updates: dict[str, Any] = {}
    rs_map = {
        "host": "host",
        "port": "port",
        "apiKey": "apiKey",
        "adminApiKey": "adminApiKey",
        "proxyUrl": "proxyUrl",
        "region": "region",
        "loadBalancingMode": "loadBalancingMode",
        "tlsBackend": "tlsBackend",
    }
    for source_key, config_key in rs_map.items():
        if source_key in account_service:
            value = account_service[source_key]
            if source_key in {"apiKey", "adminApiKey"} and not value:
                continue
            if source_key == "port":
                value = int(value)
            rs_updates[config_key] = value

    if env_updates:
        _write_env_file(env_updates)
    if rs_updates:
        _write_kiro_rs_config(rs_updates)

    return _json(
        {
            "ok": True,
            "restartRequired": True,
            "updatedEnvKeys": sorted(env_updates.keys()),
            "updatedKiroRsKeys": sorted(rs_updates.keys()),
            "settings": _settings_payload(reveal=False),
        }
    )


@router.post("/dashboard/api/models/test", include_in_schema=False)
async def dashboard_test_models(request: Request) -> Response:
    _require_dashboard_access(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    models = body.get("models") or []
    timeout = int(body.get("timeoutSeconds") or MODEL_TEST_TIMEOUT_SECONDS)
    timeout = max(5, min(timeout, 180))

    if not models:
        manager = request.app.state.account_manager
        models = manager.get_all_available_models()
    models = [str(model) for model in models if str(model).strip()]
    base_url = str(request.base_url).rstrip("/")

    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=3) as executor:
        futures = [executor.submit(_test_model_once, base_url, model, timeout) for model in models]
        for future in as_completed(futures):
            results.append(future.result())
    results.sort(key=lambda item: item.get("model", ""))

    ok_count = len([item for item in results if item.get("ok")])
    return _json(
        {
            "totalCount": len(results),
            "okCount": ok_count,
            "failCount": len(results) - ok_count,
            "timeoutSeconds": timeout,
            "results": results,
        }
    )

