# 服务端网页自动更新

chat2api 的服务端运行在 Docker 容器内。控制台的“版本更新”功能采用宿主机 `systemd.path` 监听持久化 `data/` 目录中的固定请求文件，而不是把 `/var/run/docker.sock` 或宿主机 root 权限直接挂进 Web 容器。

## 一次性启用

服务器已经更新到包含本功能的版本后，在宿主机执行一次：

```bash
cd /opt/chat2api
sudo bash scripts/install_chat2api_server_updater.sh
```

安装器会：

- 校验 `/opt/chat2api`、Git origin 和 Docker Compose；
- 保留 HTTPS fallback 的 `git http.version=HTTP/1.1` 设置；
- 安装并启用 `chat2api-admin-update.path`；
- 安装 `chat2api-admin-update.service`；
- 将当前 Git 提交写入 `data/deployment.json`；
- 将更新助手状态写入 `data/admin-updater-installed.json`。

完成后，进入 chat2api 控制台 → **版本更新** 即可检查 GitHub main 并执行更新。

更新入口由稳定的 `scripts/chat2api_server_update_bootstrap.sh` 接管：它先把目标提交的更新脚本提取到 `data/` 临时文件，再用全新的 Bash 进程执行，避免当前旧版 Bash 在 `git reset --hard` 后继续运行旧脚本。systemd 安装单元必须指向该 bootstrap，而不是直接指向 `chat2api_server_update.sh`。

**从 v0.22.408 首次接管：** 该版本仓库已经包含稳定 bootstrap 脚本，但原 systemd unit 仍直接执行旧更新脚本。无需重新下载文件；在确认没有正在运行的更新服务、且不存在待处理更新请求后，在宿主机执行一次：

```bash
sudo bash /opt/chat2api/scripts/chat2api_server_update_bootstrap.sh --bootstrap
```

bootstrap 会暂停 path watcher，使用有界 SSH-443、SSH-22、HTTPS 顺序获取 main，从目标提交提取更新脚本并在全新的 Bash 进程中执行。目标更新器会先固定旧 API / video-renderer 镜像，再构建、切换并进行健康检查；完成后自动重装 systemd unit，使后续网页更新都经过稳定 bootstrap。若主机报告已有更新请求或更新服务正在运行，先检查 `data/admin-update-status.json` 和 systemd 状态，不要删除请求文件强行重试。

## GitHub 拉取链路

从 Server Runtime `v0.22.30` 起，宿主机更新助手不再把一次 HTTPS 连接长时间阻塞当作唯一拉取路径，而是按下面顺序自动容灾：

1. `SSH-443`：使用 `git@github.com` 的现有 SSH 身份，但把实际目标强制到 GitHub 官方 `ssh.github.com:443`；
2. `SSH-22`：标准 `git@github.com:...` SSH；
3. `HTTPS`：`https://github.com/...`，强制 HTTP/1.1，并启用低速超时；
4. 三条链路都失败时再进行第二轮，随后才判定 GitHub 拉取失败。

SSH 与 HTTPS 的单次拉取都有外层 `timeout`，SSH 还使用 `BatchMode=yes`、连接超时和 keepalive，因此 systemd 更新任务不会因为密码提示、失联 socket 或单个 TLS 连接无限等待。更新日志会记录每次尝试的 `transport`、耗时和返回码；成功后 32% 状态会显示最终通道、耗时和累计尝试次数。

更新助手使用 GitHub 官方发布的 Ed25519 host key 固定验证 `github.com` / `ssh.github.com`，不会使用 `StrictHostKeyChecking=no` 或静默接受未知 host key。SSH 私钥仍由宿主机 root 的正常 OpenSSH 配置/默认 identity 提供；不会把 SSH 私钥复制或挂载进 chat2api Web 容器。若主机没有可用 SSH key，SSH 两条链路会快速失败并自动退回 HTTPS。

可选环境变量：

```text
CHAT2API_UPDATE_GITHUB_SSH_CONNECT_SECONDS=8
CHAT2API_UPDATE_GITHUB_SSH_FETCH_SECONDS=25
CHAT2API_UPDATE_GITHUB_HTTPS_FETCH_SECONDS=35
CHAT2API_UPDATE_GITHUB_HTTPS_LOW_SPEED_SECONDS=12
```

这些值默认已经针对“快速失败、自动换路”设置，一般无需修改。

## Docker 构建下载源与超时保护

生产镜像的 Python 依赖下载默认按 **HTTPS 清华 PyPI 镜像 → HTTPS 阿里云 PyPI 镜像 → 官方 https://pypi.org/simple** 顺序尝试。每个来源的 `pip install` 最多持续 900 秒，内部 pip 网络请求超时 25 秒、重试 2 次；全失败才拒绝部署。更新后端采用带有 `chat2api-pip` 命名空间的 BuildKit pip 缓存，**不**执行 `docker builder prune`，不影响同机 MV3C 的 npm 缓存。国内镜像下载源走 TLS，但 PyPI wheel 目前尚未做 SHA256 锁定校验，后续可针对构建引入 hashes lockfile。

如服务器某个镜像不可达，可在 `/opt/chat2api/.env` 中配置（只允许 HTTPS `/simple` 根地址）：

```dotenv
CHAT2API_PIP_PRIMARY_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple
CHAT2API_PIP_SECONDARY_INDEX=https://mirrors.aliyun.com/pypi/simple
```

这个选项只影响 Chat2API 的镜像构建，不修改 Docker 守护进程的 registry mirrors、Docker Hub 或其他项目，也不保证修复服务器到各个镜像站的实际网络连接。修改构建参数可能使已有依赖层失效一次。GitHub Actions 的美国构建 Runner 使用官方 PyPI 验证生产镜像，其成功不代表境内镜像站在实际宿主机必然可达。

更新的 systemd `TimeoutStartSec` 从 30 分钟调整为 **75 分钟**，给三个有界安装源及故障回滚保留空间。**更新后的宿主机需要重新执行** `sudo bash /opt/chat2api/scripts/install_chat2api_server_updater.sh` 以刷新本机 systemd unit；只更新容器中的代码不会改变已安装的超时。systemd 在异常结束时通过 `ExecStopPost` 将遗留的 `running/queued` 状态变为 `failed`，但不声称回滚已经成功。

## 更新流程

网页只会写入 `data/admin-update-request.json`。宿主机 `systemd.path` 检测到文件后启动固定入口 `scripts/chat2api_server_update_bootstrap.sh`，由它提取并启动目标提交中的 `chat2api_server_update.sh`。

脚本固定执行以下步骤：

1. 获取主机更新锁，防止并发更新；
2. 校验 origin、Git、Docker Compose；
3. 如果 tracked 工作区有未提交修改则拒绝更新；
4. 备份 `.env`；
5. 使用 `SSH-443 → SSH-22 → HTTPS` 有界自动容灾拉取 GitHub main；
6. 切换到远端 main；
7. 优先读取目标版本 GitHub Release 的 `images.json`，按不可变 digest 拉取并校验 GHCR 镜像的仓库、平台、源码 SHA 与 OCI 标签；即使本机 `docker-compose.yml` 有端口、卷、环境变量或资源限制等本地覆盖，也保留这些配置并复用云端镜像。只有目标版本没有可验证的 Release 镜像，或 Dockerfile 与目标提交不一致时，才回退到宿主机 `docker compose build`；
   - 每个 GHCR 镜像拉取 240 秒无新进度即超时，单镜像绝对上限为 900 秒；超时或验证失败即停止云端镜像路径，转入已验证提交的本地 BuildKit 构建。
8. 有界停止并删除旧 service container（不使用 `-v`），再从已验证镜像执行 `docker compose up -d --no-deps --no-build --pull never chat2api`；
9. 轮询本机 `/version` 健康检查；
10. 成功后写入 `data/deployment.json`；
11. 如果切换后健康检查失败，先从 `chat2api-rollback-api:previous` 与 `chat2api-rollback-renderer:previous` 校验并恢复更新前镜像标签，再以 `--no-build --pull never` 恢复旧容器并执行健康检查；回滚不访问 Registry，也不重新构建。

正向部署前，更新器会将当前运行容器对应的镜像 ID 分别固定到 `chat2api-rollback-api:previous` 与 `chat2api-rollback-renderer:previous` 本地标签。回滚时必须先检查这些标签存在，并确认它们解析出的镜像 ID 与部署前记录完全一致，再将标签恢复到 Compose 原镜像引用。不得仅凭已捕获的 `sha256` ID 执行恢复，因为 BuildKit/Compose 构建可能替换服务标签；回滚路径禁止访问 Registry 或执行构建。

如果运行中容器引用的旧镜像对象已经不在本机，更新器不再依赖 Docker Hub 或 GHCR 拉回旧镜像，而是先核对运行容器的 image ID 与容器仍处于运行状态，再从部署前源码提交读取对应的 `Dockerfile` / `Dockerfile.video-renderer`，提取原镜像的工作目录、环境变量、标签、入口和命令等运行配置。随后导出仍在运行的容器 rootfs，并用原 Dockerfile 配置重建一个本地回滚镜像；导出不包含挂载卷，业务数据仍留在原持久化卷。重建镜像通过导入检查（API 镜像还执行 `import app.entry`）后，才固定到独立回滚标签。旧源码、容器身份、rootfs 导出或重建检查任一步失败时立即中止，不构建、不停止或替换生产容器。

更新状态保存到 `data/admin-update-status.json`，日志保存到 `data/admin-update.log`，所以服务重启期间页面重新连接后仍能恢复进度。

## 手工查看状态

```bash
systemctl status chat2api-admin-update.path --no-pager
systemctl status chat2api-admin-update.service --no-pager
journalctl -u chat2api-admin-update.service -n 200 --no-pager
cat /opt/chat2api/data/admin-update-status.json
```

## 禁用网页更新

```bash
sudo systemctl disable --now chat2api-admin-update.path
```

重新启用：

```bash
sudo systemctl enable --now chat2api-admin-update.path
```


## GHCR 大镜像层字节进度（实验性、默认关闭）

默认仍使用原 Docker CLI 不可变摘要拉取及 240 秒无新层完成进度、900 秒单镜像绝对上限。本机 GHCR 单个大层持续缓慢下载时，CLI 非交互模式可能只输出层完成事件。可在已认证管理员调用 `POST /api/admin/server-update/start` 时显式提交 `{"confirm": true, "use_build_cache": true, "use_engine_progress": true}`，仅对此次正常更新中实际进入的不可变 Release 镜像准备路径启用，改用同一个本机默认 Docker Unix socket 的 Engine API 单次摘要拉取，只有已公告层的严格递增下载字节或新完成事件才能刷新 240 秒空闲预算；900 秒绝对上限不变。此路径仅允许公开 chat2api / video-renderer 固定 GHCR 摘要，不使用 registry 私有凭据，不支持显式 Docker host、context、TLS 或 API 版本覆盖，不改全局网络/代理。错误、响应截断、进度停止或不匹配均进入原有本地构建回退，不重复另一路拉取；RepoDigests、平台、OCI 来源/提交、镜像 ID 仍须完整校验。字节进度不是冷拉取成功证明，需实际验证后再决定是否启用。

该请求字段必须为 JSON 布尔值，省略或 false 保持默认 CLI；true 与 use_build_cache=false 不兼容，不用于定版恢复/回滚。主机只在本次 manifest 助手子进程设置 Engine 环境变量（默认显式为 0），不会修改 systemd 或全局配置，也不会因继承的全局变量向其他正式请求扩散。状态接口的 use_engine_progress 仅表示请求选项；若智能更新模式跳过镜像准备或目标摘要已存在本地，并不代表实际进行了 Engine 拉取。直接调用 manifest 助手进行隔离测试仍可自行设置该环境变量。
