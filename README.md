# Kiro Gateway Plus

Kiro Gateway Plus is a local, OpenAI-compatible gateway for Kiro accounts. It adds a built-in web console, multi-account routing, quota visibility, token usage records, model checks, and compatibility fixes for Builder ID / AWS SSO style credentials.

Kiro Gateway Plus 是一个面向 Kiro 账号的本地 OpenAI 兼容网关。当前版本增加了内置网页操作台、多账号调度、额度查看、Token 用量台账、模型检测，以及 Builder ID / AWS SSO 类凭据的兼容修复。

This fork is based on the upstream AGPL-3.0 Kiro Gateway project. The maintainer also uses this build personally. If you run into issues, model compatibility changes, or adaptation needs, feel free to open an issue or leave a message.

本项目基于上游 AGPL-3.0 Kiro Gateway 项目整理。作者自己也在使用这个版本；如果遇到问题、模型兼容变化或需要适配，欢迎随时留言沟通。

## Current Version / 当前版本功能

### 1. Integrated Console / 内置操作台

Open:

```text
http://127.0.0.1:9011/dashboard
```

The console is built into the 9011 gateway. No separate dashboard process is required.

操作台已经集成在 9011 网关内，不需要再单独启动一个 dashboard 服务。

The console includes:

- Quota overview: total accounts, total remaining quota, total used quota, remaining percentage.
- Settings panel: local keys, service URLs, proxy URL, quota refresh interval, model check timeout, token ledger size.
- Token usage panel: today totals, all-time totals, input/output tokens, failed request count.
- Recent token records: model, account, time, input tokens, output tokens, total tokens.
- Model check: test which models currently respond.
- Usage guide and disclaimer.
- Collapsible account section.
- Account list with balance, status, success/failure counts, disable/reset/refresh actions.
- Account grouping and quick group switching.
- Batch account import and multi-select deletion.

操作台包含：

- 额度总览：总账号、总剩余额度、已用额度、剩余比例。
- 设置面板：本地 Key、服务地址、代理地址、额度刷新时间、模型检测超时、Token 台账容量。
- Token 用量面板：今日总量、累计总量、输入/输出 Token、失败请求数。
- 最近 Token 记录：模型、账号、时间、输入 Token、输出 Token、总 Token。
- 模型检测：测试当前哪些模型可以正常返回。
- 使用说明和免责说明。
- 可折叠账号区域。
- 账号列表：余额、状态、成功/失败次数、禁用、重置、刷新。
- 账号分组及快速切换。
- 批量导入账号和多选删除账号。

### 2. Multi-Account Routing / 多账号调度

Supported routing modes:

- `round_robin`: rotate accounts in order.
- `high_balance`: prefer accounts with higher cached remaining quota.
- `random_round_robin`: randomize account order for each selection.
- `fixed`: always use one selected account.

支持以下调用方式：

- `round_robin`：按顺序轮询账号。
- `high_balance`：优先使用本地缓存里剩余额度更高的账号。
- `random_round_robin`：每次随机打散账号顺序。
- `fixed`：固定使用指定账号。

High-balance mode reads the local quota cache. It does not query quota before every model request, so it should not noticeably slow normal API calls.

高额度优先模式读取本地额度缓存，不会每次模型请求前实时查额度，因此通常不会明显影响调用速度。

### 3. Quota Cache And Refresh Time / 额度缓存和刷新时间

The gateway refreshes cached quota data in the background by default. The interval is controlled by `KIRO_BALANCE_CACHE_TTL_SECONDS`; clicking **Refresh Balance** queries live quota data immediately.

网关默认会在后台自动刷新额度缓存，周期由 `KIRO_BALANCE_CACHE_TTL_SECONDS` 控制；点击 **刷新余额** 会立即实时查询一次。

Relevant settings:

```env
KIRO_BALANCE_CACHE_FILE="balance-cache.local.json"
KIRO_BALANCE_CACHE_TTL_SECONDS="1800"
KIRO_BALANCE_AUTO_REFRESH="true"
```

相关设置：

```env
KIRO_BALANCE_CACHE_FILE="balance-cache.local.json"
KIRO_BALANCE_CACHE_TTL_SECONDS="1800"
KIRO_BALANCE_AUTO_REFRESH="true"
```

The default refresh cache time is 1800 seconds, or 30 minutes.

默认缓存时间是 1800 秒，也就是 30 分钟。

Accounts whose cached monthly usage reaches the configured threshold are paused
until the first day of the next month. The default threshold is 98%; set it to
`0` to disable this behavior.

当缓存中的月度用量达到设定阈值时，账号会自动暂停到下个月 1 日。默认阈值为
98%；设置为 `0` 可以关闭此行为。

```env
ACCOUNT_QUOTA_PAUSE_USAGE_PERCENT="98"
```

### 4. Token Usage Ledger / Token 用量台账

The gateway records usage locally when a response contains usage data or when usage can be estimated by the gateway. Recent request details can be capped by `KIRO_USAGE_LEDGER_MAX_RECORDS`, while all-time totals continue accumulating.

当响应包含 usage 信息，或网关可以估算 usage 时，会在本地记录 Token 用量。

Default file:

```env
KIRO_USAGE_LEDGER_FILE="token-usage.local.json"
KIRO_USAGE_LEDGER_MAX_RECORDS="100000"
```

默认文件：

```env
KIRO_USAGE_LEDGER_FILE="token-usage.local.json"
KIRO_USAGE_LEDGER_MAX_RECORDS="100000"
```

Recorded fields include:

- timestamp
- model
- account id / account email
- stream or non-stream request
- prompt/input tokens
- completion/output tokens
- total tokens
- status

记录字段包括：

- 时间
- 模型
- 账号 ID / 账号邮箱
- 流式或非流式请求
- 输入 Token
- 输出 Token
- 总 Token
- 状态

Exactness depends on upstream usage data. If upstream does not return precise usage, the gateway uses local estimation.

准确度取决于上游是否返回 usage；如果上游没有返回精确 usage，网关会使用本地估算。

### 5. Model Support / 模型支持

The gateway exposes models that your own Kiro account can access. Common names may include:

网关会暴露你自己的 Kiro 账号可访问的模型。常见模型名可能包括：

- `auto-kiro`
- `claude-sonnet-4.5`
- `claude-haiku-4.5`
- `claude-sonnet-4`
- `claude-3.7-sonnet`
- `deepseek-3.2`
- `glm-5`
- `minimax-m2.5`
- `minimax-m2.1`
- `qwen3-coder-next`

The model list only means the model is exposed by the gateway. Use **Model Check** in the dashboard to verify whether each model can currently complete a request.

模型列表只能说明网关暴露了这个模型。请使用操作台里的 **模型检测** 来确认每个模型当前是否真的可以完成请求。

### 6. `profileArn is required` Compatibility / `profileArn is required` 兼容修复

For AWS SSO OIDC / Builder ID style accounts, the gateway avoids forcing unnecessary `profileArn` fields that may cause compatibility problems.

对于 AWS SSO OIDC / Builder ID 类型账号，网关不会强制发送不必要的 `profileArn` 字段，从而避免部分环境下出现 `profileArn is required` 或 profile 相关报错。

## Services / 依赖服务

This local setup uses two services:

当前本地版本使用两个服务：

| Service | Default URL | Purpose |
| --- | --- | --- |
| Kiro account service | `http://127.0.0.1:8990` | Account management, token refresh, quota query, admin API |
| Gateway and console | `http://127.0.0.1:9011` | OpenAI-compatible API, dashboard, routing, token ledger |

| 服务 | 默认地址 | 用途 |
| --- | --- | --- |
| Kiro 账号服务 | `http://127.0.0.1:8990` | 账号管理、Token 刷新、额度查询、Admin API |
| 网关和操作台 | `http://127.0.0.1:9011` | OpenAI 兼容 API、操作台、路由、Token 台账 |

The dashboard settings panel can update paths, keys, proxy URL, refresh time, and model-check timeout. Most settings require restarting `9011`; changes to the account service config require restarting `8990`.

操作台的设置面板可以修改路径、Key、代理、刷新时间和模型检测超时。大多数设置需要重启 `9011` 后完全生效；账号服务相关配置需要重启 `8990`。

When `VPN_PROXY_URL` is set, upstream keep-alive is disabled by default (`KIRO_UPSTREAM_KEEPALIVE=auto`) and non-streaming upstream collection has a hard timeout (`KIRO_UPSTREAM_REQUEST_TIMEOUT_SECONDS=180`) to avoid stale or stuck proxy streams that can make requests slower over time.

当配置了 `VPN_PROXY_URL` 时，默认会关闭上游 keep-alive（`KIRO_UPSTREAM_KEEPALIVE=auto`），并给非流式请求的上游收集过程设置硬超时（`KIRO_UPSTREAM_REQUEST_TIMEOUT_SECONDS=180`），避免代理旧连接或卡住的上游流逐渐堆积，导致越用越慢。

## Quick Start / 快速开始

Install dependencies:

```bash
pip install -r requirements.txt
```

Copy and edit the example environment file:

```bash
cp .env.example .env
```

Minimal `.env` example:

```env
PROXY_API_KEY="change-me"
SERVER_HOST="127.0.0.1"
SERVER_PORT="9011"
ACCOUNT_SYSTEM=true
ACCOUNTS_CONFIG_FILE="credentials.json"
ACCOUNTS_STATE_FILE="state.json"
KIRO_RS_BASE_URL="http://127.0.0.1:8990"
KIRO_RS_ADMIN_KEY="change-me-admin-key"
KIRO_BALANCE_CACHE_FILE="balance-cache.local.json"
KIRO_BALANCE_CACHE_TTL_SECONDS="1800"
KIRO_BALANCE_AUTO_REFRESH="true"
KIRO_USAGE_LEDGER_FILE="token-usage.local.json"
KIRO_USAGE_LEDGER_MAX_RECORDS="100000"
KIRO_MODEL_TEST_TIMEOUT_SECONDS="45"
KIRO_UPSTREAM_KEEPALIVE="auto"
KIRO_UPSTREAM_REQUEST_TIMEOUT_SECONDS="180"
```

Start the gateway:

```bash
python main.py --host 127.0.0.1 --port 9011
```

Open the dashboard:

```text
http://127.0.0.1:9011/dashboard
```

### Windows PowerShell

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
notepad .env
python .\main.py --host 127.0.0.1 --port 9011
```

### Linux / macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
nano .env
python main.py --host 127.0.0.1 --port 9011
```

### Docker Compose

Docker Compose runs the gateway and integrated console on port `9011`.
If the account service runs on the host at `8990`, the default Compose setting uses `http://host.docker.internal:8990`.

```bash
cp .env.example .env
docker compose up -d --build
```

Open:

```text
http://127.0.0.1:9011/dashboard
```

Docker stores dashboard cache and usage ledger files under `./data`, which is ignored by git.

### Account Service / 账号服务

The gateway expects an account management service compatible with the kiro.rs / Kiro Account Manager admin API. Start it before using account import, quota refresh, or balance-aware routing.

网关需要一个兼容 kiro.rs / Kiro Account Manager admin API 的账号管理服务。使用账号导入、额度刷新或高额度优先调度前，请先启动该服务。

Required admin API endpoints:

- `GET /api/admin/credentials`
- `POST /api/admin/credentials`
- `DELETE /api/admin/credentials/{id}`
- `GET /api/admin/credentials/{id}/balance`
- `POST /api/admin/credentials/{id}/refresh`
- `POST /api/admin/credentials/{id}/reset`
- `POST /api/admin/credentials/{id}/disabled`

## API Usage / API 调用

List models:

```bash
curl http://127.0.0.1:9011/v1/models \
  -H "Authorization: Bearer change-me"
```

Chat completion:

```bash
curl http://127.0.0.1:9011/v1/chat/completions \
  -H "Authorization: Bearer change-me" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "deepseek-3.2",
    "messages": [{"role": "user", "content": "Reply OK only."}],
    "max_tokens": 16,
    "stream": false
  }'
```

## Security / 安全说明

The dashboard is intended for local use. It is restricted to localhost by default. Do not expose it directly to the public internet.

操作台用于本地使用，默认限制本机访问。不要直接暴露到公网。

If you need remote access, add your own protections:

- firewall rules
- reverse proxy authentication
- HTTPS
- strong dashboard key
- network-level access control

如果需要远程访问，请自行增加：

- 防火墙规则
- 反向代理认证
- HTTPS
- 强操作台 Key
- 网络层访问控制

Never commit real credentials, account files, tokens, caches, logs, or local state.

不要提交真实凭据、账号文件、Token、缓存、日志或本地状态文件。

The included `.gitignore` blocks common sensitive files:

```text
.env
credentials*.json
*.local.json
gateway-accounts/
balance-cache*.json
token-usage*.json
*.log
*.db
*.sqlite
```

Before pushing to GitHub, run:

```bash
git status --short
git grep -n "accessToken\|refreshToken\|clientSecret\|sk-" -- .
```

## Disclaimer / 免责声明

This project is for personal learning, research, and management of accounts you own or are authorized to use. It is not affiliated with AWS, Kiro, Anthropic, Claude, or any official provider.

本项目仅用于个人学习、研究，以及管理你本人拥有或明确授权使用的账号。本项目与 AWS、Kiro、Anthropic、Claude 或任何官方服务无关。

Users are responsible for following relevant terms of service, laws, regulations, and local compliance requirements. Any consequences caused by account status, quota changes, network issues, API changes, or third-party service limits are the user's responsibility.

使用者应自行遵守相关服务条款、法律法规和所在地合规要求。因账号状态、额度变化、网络问题、接口变更或第三方服务限制造成的后果，由使用者自行承担。

## License / 许可证

This project keeps the upstream AGPL-3.0 license. If you publish modified versions or run it as a network service, make sure you comply with AGPL-3.0 obligations.

本项目保留上游 AGPL-3.0 许可证。如果公开修改版，或将其作为网络服务运行，请确保遵守 AGPL-3.0 的相关义务。

## Feedback / 沟通

The maintainer uses this build personally. If you run into issues, have model compatibility notes, or need help adapting the dashboard, please open an issue or leave a message anytime.

作者自己也在使用这个版本。如果遇到问题、有模型兼容反馈，或者需要适配操作台页面，欢迎随时在 GitHub Issue 留言沟通。
