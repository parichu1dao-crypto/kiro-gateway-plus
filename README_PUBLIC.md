# Kiro Gateway Plus / Kiro Gateway 增强版

> English and Chinese documentation in one file.  
> 中英文双语说明文档。

This repository is a cleaned public-ready build based on the AGPL-3.0 Kiro Gateway project, with local improvements for account routing, quota visibility, and compatibility with Kiro Builder ID / AWS SSO style credentials.

本仓库是基于 AGPL-3.0 Kiro Gateway 项目整理出的公开版，增加了账号调度、额度查看、以及 Kiro Builder ID / AWS SSO 类凭据兼容方面的本地改进。

## Highlights / 主要特点

1. **Web quota dashboard / 网页版额度面板**  
   Includes a lightweight local web dashboard for checking account quota, usage, remaining balance, and total remaining quota. The dashboard reads from cache by default and can refresh live quota data on demand.

   内置轻量网页版后台，可查看账号额度、已用额度、剩余额度和总剩余额度。后台默认读取缓存，点击刷新时才实时查询，避免频繁慢查。

2. **Open-source China model support / 支持中国开源大模型调用**  
   Besides Claude models available through Kiro, the gateway can expose commonly available open models such as DeepSeek, GLM, MiniMax, and Qwen through OpenAI-compatible APIs, depending on what your Kiro account currently has access to.

   除了 Kiro 可用的 Claude 模型，也可以通过 OpenAI 兼容接口调用当前账号可用的 DeepSeek、GLM、MiniMax、Qwen 等国产开源大模型。实际可用模型以你的 Kiro 账号权限为准。

3. **Fix for `profileArn is required` / 解决 `profileArn is required` 问题**  
   The gateway avoids sending `profileArn` for AWS SSO OIDC / Builder ID style accounts where it is not required and may cause failures. This addresses the common `profileArn is required` / profile-related compatibility issue seen in some Kiro setups.

   对 AWS SSO OIDC / Builder ID 类型账号，网关不会强行发送不必要的 `profileArn`，避免由此造成的兼容问题，解决部分环境下常见的 `profileArn is required` 或 profile 相关报错。

4. **Quota-aware account routing / 按剩余额度优先调度账号**  
   Account selection can use the dashboard's local quota cache. Requests are routed to accounts with higher remaining quota first, while still retaining round-robin spreading and failure fallback.

   账号调度可以读取后台生成的本地额度缓存，优先使用剩余额度较高的账号，同时保留轮询分散和失败切换。

5. **Local-first, OpenAI-compatible / 本地优先，OpenAI 兼容**  
   Provides OpenAI-compatible `/v1/chat/completions` and `/v1/models` style endpoints for local tools and automation.

   提供 OpenAI 兼容的 `/v1/chat/completions`、`/v1/models` 等接口，方便接入本地工具和自动化脚本。

## Quick Start / 快速开始

Install dependencies:

```bash
pip install -r requirements.txt
```

Copy and edit the example environment file:

```bash
cp .env.example .env
```

Configure at least:

```env
PROXY_API_KEY=change-me
ACCOUNT_SYSTEM=true
ACCOUNTS_CONFIG_FILE=credentials.json
ACCOUNTS_STATE_FILE=state.json
BALANCE_PRIORITY_ENABLED=true
BALANCE_CACHE_FILE=balance-dashboard/balance-cache.json
```

Start the gateway:

```bash
python main.py --host 127.0.0.1 --port 9011
```

Start the dashboard in another terminal:

```bash
cd balance-dashboard
powershell -ExecutionPolicy Bypass -File .\start-dashboard.ps1
```

Open:

```text
http://127.0.0.1:9020/
```

## Example Request / 调用示例

```bash
curl http://127.0.0.1:9011/v1/chat/completions \
  -H "Authorization: Bearer change-me" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "deepseek-3.2",
    "messages": [{"role": "user", "content": "Reply OK only."}],
    "max_tokens": 16
  }'
```

## Model Notes / 模型说明

Model availability depends on your own Kiro account, tier, and region. The gateway only exposes models that your account can access. Commonly seen model names may include:

模型是否可用取决于你的 Kiro 账号、套餐和区域。网关只会暴露账号本身可访问的模型。常见模型名可能包括：

- `claude-sonnet-4.5`
- `claude-haiku-4.5`
- `claude-sonnet-4`
- `claude-3.7-sonnet`
- `deepseek-3.2`
- `glm-5`
- `minimax-m2.5`
- `minimax-m2.1`
- `qwen3-coder-next`

## Security Before Publishing / 发布前安全检查

Never commit real credentials, account files, tokens, caches, logs, or local state.

不要提交真实凭据、账号文件、token、缓存、日志或本地状态文件。

The included `.gitignore` blocks common sensitive files:

```text
.env
credentials*.json
*.local.json
gateway-accounts/
balance-cache.json
*.log
*.db
*.sqlite
```

Before pushing to GitHub, run:

```bash
git status --short
git grep -n "accessToken\|refreshToken\|clientSecret\|sk-" -- .
```

## License / 许可证

This project keeps the upstream AGPL-3.0 license. If you publish modified versions or run it as a network service, make sure you comply with AGPL-3.0 obligations.

本项目保留上游 AGPL-3.0 许可证。如果你公开修改版，或将其作为网络服务运行，请确保遵守 AGPL-3.0 的相关义务。

## Support / 沟通

The maintainer uses this project personally. If you run into issues, have model compatibility notes, or need help adapting the dashboard, please open an issue or leave a message anytime.

作者自己也在使用这个项目。如果你遇到问题、有模型兼容性反馈，或需要适配后台页面，欢迎随时在 GitHub Issue 留言沟通。

