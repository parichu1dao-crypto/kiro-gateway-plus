# Publishing Checklist / 发布检查清单

Use this checklist before pushing a public release to GitHub.

公开发布到 GitHub 前，建议按这个清单检查一遍。

## Required / 必做

- Replace local secrets with placeholders in `.env.example`.
- Do not commit `.env`, account files, token files, cache files, logs, or local state.
- Confirm the default project entry is `README.md`.
- Confirm the integrated console is documented at `/dashboard`.
- Confirm `balance-dashboard/` is treated as deprecated legacy reference.
- Keep the upstream AGPL-3.0 license and attribution.
- Run a sensitive string scan before push.

- `.env.example` 中只能放占位符，不能放真实密钥。
- 不要提交 `.env`、账号文件、Token 文件、缓存文件、日志或本地状态。
- 确认 GitHub 默认入口是 `README.md`。
- 确认文档说明了 `/dashboard` 内置操作台。
- 确认 `balance-dashboard/` 只作为旧版参考。
- 保留上游 AGPL-3.0 许可证和归属说明。
- push 前执行敏感信息扫描。

## Recommended Commands / 推荐命令

```bash
git status --short
git grep -n "accessToken\|refreshToken\|clientSecret\|sk-\|outlook.com" -- .
python -m compileall -q main.py kiro
pytest tests/unit/test_dashboard.py -q
```

## Release Notes / 发布说明建议

- Mention that the web console is built into the 9011 gateway.
- Mention quota cache and refresh interval.
- Mention token usage ledger.
- Mention routing modes: round-robin, high-balance, random round-robin, fixed account.
- Mention model checks and China/open-model compatibility notes.
- Mention the `profileArn is required` compatibility fix.

- 说明网页操作台已经集成在 9011 网关内。
- 说明额度缓存和刷新间隔。
- 说明 Token 用量台账。
- 说明调用方式：轮询、高额度优先、随机轮询、固定账号。
- 说明模型检测和国产/开源模型兼容。
- 说明 `profileArn is required` 兼容修复。
