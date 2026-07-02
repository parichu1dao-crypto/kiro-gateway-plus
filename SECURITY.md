# Security Policy / 安全说明

## Sensitive Files / 敏感文件

Do not commit real account credentials, tokens, local state, quota cache, logs, or database files.

不要提交真实账号凭据、token、本地状态、额度缓存、日志或数据库文件。

Examples:

- `.env`
- `credentials.json`
- `credentials.local.json`
- `state.json`
- `state.local.json`
- `gateway-accounts/`
- `balance-cache.json`
- `*.log`
- `*.sqlite`
- `*.db`

## Reporting / 反馈

If you find a security issue, please open a GitHub issue with minimal reproduction details and avoid posting real credentials or tokens.

如果发现安全问题，请提交 GitHub Issue，并尽量提供最小复现信息；不要在 Issue 中贴真实凭据或 token。

