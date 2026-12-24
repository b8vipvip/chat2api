# Worker 自动登录与会话恢复（v0.22.108，实机试运行）

本功能按 **Worker ID** 管理 ChatGPT 账号；适用于已经绑定 Chrome Bridge 的 Windows Worker 与 Linux Worker。Linux 首次创建独立 Chrome Profile、安装并完成 Bridge 绑定仍需人工操作。

## 控制台

在 **Worker管理** 中选择 **Windows Worker** 或 **Linux Worker**，找到对应 Worker ID 的 **自动登录设置**，输入登录邮箱、密码和可选的 Base32 TOTP 验证器密钥，启用自动检测并保存。

对话框标题右侧的绿色 **已登录** 状态只在 Worker 最近一次登录探测返回新鲜的 `ready + composer_ready` 证据时显示；探测过期时显示“状态待确认”，不会仅凭已保存凭据推断登录成功。未登录时主按钮为 **登录账户**，会先保存当前表单，再触发该 Worker 的自动登录；已登录时主按钮切换为 **退出登录**，命令只发送到该 Worker 当前绑定的 Chrome Bridge。登录与退出阶段会在状态行显示进度。自动流程遇到 CAPTCHA、额外身份挑战或页面结构无法识别时，可点击 **人工接管** 停止自动填写并聚焦登录窗口。

服务器将密码及 TOTP 种子以 Fernet 加密存入数据目录，分别使用文件权限 `0600` 的数据文件和密钥文件；更推荐通过 `CHAT2API_WORKER_LOGIN_KEY` 在独立密钥管理服务中注入密钥。**同时泄露数据文件和本地密钥文件仍会暴露账号凭据。** 请妥善保护备份、数据卷及管理员会话。

配置 API（仅管理员 Session 可用）：

- `GET /api/admin/worker-login/{worker_id}`：查询非敏感配置标识和恢复状态；
- `PUT /api/admin/worker-login/{worker_id}`：保存或更新账号配置；
- `DELETE /api/admin/worker-login/{worker_id}`：删除账号配置；
- `POST /api/admin/worker-login/{worker_id}/trigger`：手动触发自动登录；
- `POST /api/admin/worker-login/{worker_id}/logout`：请求指定 Worker 退出 ChatGPT 账户；
- `POST /api/admin/worker-login/{worker_id}/manual`：停止当前自动填写并打开人工登录窗口；
- `GET /api/admin/worker-login/{worker_id}/totp`：管理员手动获取当前验证码（响应不缓存）。

## 自动恢复流程

1. 扩展 `login-v27` 回报登录状态。连续两个**不同检测时间戳**的新鲜、高/中置信度 `login_required` 状态触发恢复；重复上报不算新检测。
2. 服务器确认 Worker ID 对应已绑定、在线且未禁用的 Chrome Bridge。对于加密的 WebSocket（`wss`）或服务器本机回环连接（`127.0.0.1` / `::1`），通过已认证的 Bridge 连接下发该 Worker 的邮箱和密码。**禁止通过远端明文 `ws` 传输凭据**；此时仅打开人工登录窗口。
3. 扩展在窗口池专属后台登录界面中尝试填写账号、密码。扩展只在 `chatgpt.com`、`www.chatgpt.com`、`chat.openai.com`、`auth.openai.com`、`login.openai.com` 的 HTTPS 页面中运行登录填写。
4. 遇到 TOTP 验证时，扩展通过认证 WebSocket 为此次恢复任务请求当前六位码；服务器本地生成一次性验证码，**不会将 TOTP 种子下发给扩展**。如果未配置密钥，则立即转为人工登录。
5. 服务器只有收到此次任务发起时间**之后**的新鲜 `ready + composer_ready` 证据，才把恢复标记为 `logged_in`。窗口已打开、字段已填写、收到扩展“成功”通知都不能单独认定登录成功。
6. 发生 CAPTCHA、额外身份挑战、异常登录方式或页面无法识别时，停止自动操作并保留人工接管入口。

单次恢复上限 **180 秒**，相邻自动尝试冷却 **300 秒**。最近 **30 分钟**内累计 **3 次失败**后暂停自动恢复；管理员可以在控制台主动触发重试或重新保存配置重置计数。已有的服务端登录就绪路由门禁仍会在未确认 `ready` 时拒绝新请求，不会把登录中 Worker 误判为可调度 Worker。

当扩展报告 `manual_required`（CAPTCHA、额外身份验证或管理员点击人工接管）时，自动填写任务立即结束并保留人工接管状态，不计入失败次数；服务端将该状态保存在加密的 Worker 登录配置中，重启后仍会抑制被动自动重试。管理员显式点击“登录账户”可重新发起一次尝试；只有收到新鲜的 `ready + composer_ready` 证据，才清除人工接管标记并恢复后续自动恢复。

## 连接安全与部署

必须使用正确配置的 TLS / `wss` 连接，或仅用于可信本机回环环境的明文连接。通过 TLS 反向代理部署时，确保 ASGI 能识别 HTTPS/WSS；如果 ASGI 实际看到的是远端明文 `ws`，恢复自动降级为人工登录，**不会下发密码**。不要通过不可信的中间代理发送账号密码。 Docker 默认网络的 Nginx 网关需加入 Uvicorn `--forwarded-allow-ips` 可信列表；当前 Compose 网关为 `172.19.0.1`，Dockerfile 默认只信任 `127.0.0.1,::1,172.19.0.1`，并可通过 `.env` 中的 `CHAT2API_FORWARDED_ALLOW_IPS` 按实际网关地址覆盖。不要设置为 `*`。

扩展只在恢复期间的临时内存持有账号密码与六位 OTP；不写入 `chrome.storage.local` 或 `chrome.storage.session`，不包含在 Worker 元数据或常规日志中。网络上仍需依靠 TLS 和管理员授权来保护凭据。

## 登录/退出状态与边界

登录状态由 Worker 的登录探测元数据计算，要求检测时间在 45 秒内且同时满足 `state=ready` 与 `composer_ready=true`。退出操作通过该 Worker 的 Chrome Bridge 在 ChatGPT 页面中查找账户菜单及退出入口，并等待登录探测确认 `login_required`。如果 ChatGPT 页面结构变化、退出入口无法识别或登录探测没有确认退出，控制台会显示退出失败/待确认，不能把命令发送成功当成退出成功。退出操作不会清除其他 Worker 的浏览器数据，也不会删除已加密保存的登录凭据。

## 未完成验证

本次 PR 有 Python 单元/行为测试、Chrome JS 语法、现有登录探测 VM 测试与 Docker 冒烟测试，但**未对真实 Windows/Linux Chrome 及 ChatGPT 最新登录流程进行端到端操作验证**。实际邮箱/密码页面、TOTP UI、TOTP 时钟同步、扩展后台保活、反向代理 WSS 以及登录成功后恢复 API 请求均需实机确认。若认证页面变更或出现新挑战，只能转人工完成；不能保证所有登录方法都能无人值守。本功能随 v0.22.108 发布供实机验证，但未完成 Windows/Linux 全链路实测；在验证前请仅在可回滚环境中启用，优先使用测试账号，准备人工接管与回滚路径。

## 生产服务器升级与回滚

升级前备份服务端的 `.env` 与 `data`，并在 GitHub Release 确认 `v0.22.108` 发布后使用服务端内置更新功能，或在 Git 源码目录执行 `git fetch --tags && git checkout v0.22.108 && docker compose up -d --build`。不要在正在使用的目录直接运行会重置配置或删除持久化卷的安装/清理命令。升级后用 `GET /version` 检查运行时/Chrome Bundle 均为 `0.22.108`，并确认 Worker 重新连接。

如出现兼容问题，停止触发新请求，回滚代码到上一稳定 tag（通常为 `v0.22.107`，以实际部署前记录的版本为准），使用备份和 `docker compose up -d --build` 恢复。数据卷可能发生版本间持久状态变更，回滚前应检查备份及迁移兼容性。不可将 `docker compose down -v` 用于回滚；这会删除持久数据。
