# Balance Dashboard / 额度后台

> Deprecated / 已过时：the quota dashboard is now integrated into the main gateway at `/dashboard` on the gateway port, for example `http://127.0.0.1:9011/dashboard`. This folder is kept only as a legacy reference.
>
> 已过时：额度后台现在已经集成到主网关的 `/dashboard`，例如 `http://127.0.0.1:9011/dashboard`。本目录仅作为旧版参考保留。

This is a small local web dashboard for account quota visibility.

这是一个本地网页额度后台，用于查看账号额度。

## Requirements / 依赖

The dashboard expects a Kiro Account Manager / kiro.rs style admin API that provides:

后台需要一个 Kiro Account Manager / kiro.rs 风格的 admin API，提供：

- `GET /api/admin/credentials`
- `GET /api/admin/credentials/{id}/balance`
- `POST /api/admin/credentials/{id}/refresh`

Configure it with environment variables:

通过环境变量配置：

```powershell
$env:KIRO_RS_BASE_URL = "http://127.0.0.1:8990"
$env:KIRO_RS_ADMIN_KEY = "your-admin-key"
$env:KIRO_BALANCE_PORT = "9020"
$env:KIRO_BALANCE_CACHE_FILE = "$PWD\balance-cache.json"
$env:KIRO_BALANCE_CACHE_TTL_SECONDS = "1800"
python .\server.py
```

## Cache Behavior / 缓存行为

- Opening the page reads the local cache when it is still fresh.
- Clicking refresh forces a live quota query and updates `balance-cache.json`.
- Default TTL is 1800 seconds, i.e. 30 minutes.
- The gateway can read this same cache file for quota-aware account routing.

- 打开页面时，如果缓存未过期，会直接读本地缓存。
- 点击刷新会实时查询所有账号额度，并更新 `balance-cache.json`。
- 默认缓存时间是 1800 秒，即 30 分钟。
- 网关也可以读取同一个缓存文件，用于按剩余额度优先调度账号。

Do not commit `balance-cache.json`; it may contain account emails and usage information.

不要提交 `balance-cache.json`，它可能包含账号邮箱和使用量信息。
