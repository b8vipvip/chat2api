# Changelog

## v0.22.404 — 2026-12-21

- 修复管理员 Session 在多个 API worker 进程间的陈旧缓存与并发覆盖：所有读取、创建和撤销操作在共享存储锁内刷新最新状态；Linux 使用 flock，Windows 使用 msvcrt。
- 增加四个独立 Python 进程并发创建 Session 的回归测试，验证所有 Session 均可被后续进程识别。
- 不改变 Cookie、Token 摘要存储格式，不引入数据库迁移；多进程部署必须确保所有 worker 共享同一持久化数据目录。
- 请求正文断网/服务重启恢复、tx-03a Linux Worker 自动授权及删除清理仍需真实设备验收，本版本不将这些验收标记为完成。

## v0.22.403 — 2026-12-21

- 限制同一 Worker 的 WebSocket 重连频率，减少重复心跳和状态写盘。连接日志隐藏查询令牌。
- 管理后台提前绑定登录按钮，去除重复会话查询，登录后确认 Cookie 对应当前账号。
- 后台更新和终端更新共用主机锁和目标提交。旧版本健康检查不通过时，受保护的镜像构建需要额外验证。拒绝错误运行提交、无效健康响应和过期任务结果。
- 包含中断正文检查点恢复、Linux Worker 授权恢复及 Worker 登录与退出控制。服务端和 Chrome 扩展同步升级到 0.22.403。

## v0.22.390 — 2026-12-19

- 修复 Mode 1 原生快照在装饰图标被略过时丢失只有图标的公开 HTTPS 链接；保留可见且明确标记的链接名称，保持原有 URL 安全策略。
- Server Runtime、Chrome Bridge 和 Worker Bundle 同步升级至 `0.22.390`，Python package 仍为 `0.7.4`。不改变断流终态校验；实机验收仍待完成。

## v0.22.389 — 2026-12-19

- 保留 Mode 1 代码块的末尾空行；只有围栏内的字面源码与已验证原生编辑器一致，才认可该代码块。
- 将结束标记到原始 Fetch AbortSignal 的观测间隔按区间记录，只入同一条已接纳流的诊断，不记录正文或改变完成条件。
- Server Runtime、Chrome Bridge 和 Worker Bundle 同步升级至 `0.22.389`；Python package 仍为 `0.7.4`。断流原因和在线原生 1:1 仍需实机验证。

## v0.22.388 — 2026-12-19

- 保留 Mode 1 代码的缩进、空行和行尾空白；修复内层反引号导致代码块提前结束。
- 将断流诊断绑定到同一条流，并报告仅用于定位失败的尾段校验状态。不改变完成条件，不自动重发。
- 修复续租回归测试的时间竞争；Server Runtime、Chrome Bridge 和 Worker Bundle 同步升级至 `0.22.388`，Python package 保持 `0.7.4`。生产断流和原生 1:1 仍待实机验收。

## v0.22.387 — 2026-12-18

- 修复 Mode 1 原生代码编辑器读取误拒带连字符的 Web Chat 请求 ID；保留 HTTPS、主机、顶层 frame 和探针校验。
- 完善富内容表格、代码及引用渲染，并保留中断预览和只读回放，不将其误标为最终回复。
- 隔离新旧流的正文证据，在请求日志中添加有界的断流观察状态；不放宽终态判定，不自动重发。
- Server Runtime、Chrome Bridge 和 Worker Bundle 统一为 `0.22.387`；Python package 仍为 `0.7.4`。生产长回复及原生富内容 1:1 仍须实机验收。

## v0.22.386 — 2026-12-18

- Mode 1 保留已授权的中断回复预览，明确标注不完整且只读；不将失败回复带入后续提示词。
- 修复窄屏代码工具栏溢出、Markdown 表格列和对齐，以及原生表格标题呈现。
- 改善 Worker 输入框锁在暂时性持久化错误后的释放；细分输入框等待耗时与流终止证据，不改变请求完成判定或自动重发。
- Server Runtime、Chrome Bridge 和 Worker Bundle 升级至 `0.22.386`；Python package 保持 `0.7.4`。实时环境中的断流原因和完整富内容对照仍待验证。

## v0.22.384 — 2026-12-16

- 新增 DOT 工作台：采用独立工作区界面，用户级 Dot 配置由服务端统一管理；增加任务工作区文件索引与受限下载，并保持 owner/task 隔离、路径校验和文件大小限制。
- 修复 Ubuntu 24.04 视频渲染镜像在 Docker Hub 解析失败时无法更新的问题：使用 Canonical ECR Public 备用镜像，并同步修正更新启动器的镜像回退校验与回归测试。
- Server Runtime、Chrome Bridge 和 Worker Bundle / manifest 统一升级至 `0.22.384`；Python package 保持 `0.7.4`。
- D-07 完整 rootfs 加密快照与恢复仍单独开发，不属于本版本已完成的功能。

## v0.22.383 — 2026-12-15

- 修复最终 Worker FIFO 覆盖 Free 账号并发限制的问题：Free 账号保留配置的物理预热窗口，但同时仅运行 1 个生成请求；付费账号保持配置的并发容量。
- 修复 Worker 自动升级期间队列请求被误报 409：请求跨越计划排空、服务重启和浏览器窗口预热继续排队，等待升级后新鲜的可接待窗口心跳。
- 为 Worker FIFO 增加有界等待、维护等待时间扣除和可重试 503 / Retry-After，避免请求长时间悬挂。
- 窗口管理显示物理窗口数与实际生成并发上限；增加代理实时探测诊断。
- Server runtime、Chrome Bridge 和 Worker Bundle / manifest 同步升级至 `0.22.383`；Python package 和 Realtime Voice 协议保持不变。

## v0.22.376 — 2026-12-14

- 发布 #1117 的 Linux Worker 版本一致性修复：Worker 上报版本与升级目标对齐，避免重复安排升级；保留既有 v0.22.375 标签。

## v0.22.375 — 2026-12-14

- 发布 #1047 的原生引用弹窗修复：重复关闭不会把弹窗重新打开；保留既有 v0.22.374 标签和资产。

## v0.22.374 — 2026-12-14

- 同步发布最新的 Web Chat / Responses 运行契约；保留既有 v0.22.373 标签和资产不变。

## v0.22.373 — 2026-12-14

- 修复 Web Chat 自动插件误调用：只有当前消息确实包含仓库/邮件相关任务意图时，才自动规划已启用的 GitHub/Gmail 插件；普通 JS 技术解释不再触发账户工具。
- 修复 Python、JavaScript 及原生快照代码卡片：语言标签统一放在代码卡片工具栏，按钮布局一致，长代码保持卡片内滚动。
- 修复 Responses 外部模型不匹配时未使用默认模型的问题：默认模型必须在服务端模型管理中启用，且不覆盖固定 Worker、内部请求或暂时不可用的兼容 Worker；请求记录保留原始模型并记录回退诊断。
- Server Runtime、Chrome Bridge、Chrome Worker Bundle / manifest 同步升级至 `0.22.373`；Python package 保持 `0.7.4`，Realtime Voice 协议不变。


## v0.22.326 — 2026-12-08

- GitHub 工程文件写入支持用户拥有的上传文件与生成资产引用，避免将图片、音频、视频等二进制内容放入 Mode 2 Prompt 或 SQLite 工具计划。
- GitHub 文件写入增加 20 MiB 单资产安全上限、文件归属校验、大小与 Git Blob SHA 回读验证。
- 生成文件归档支持 PNG、JPEG、WebP、GIF；分块暂存与归档统一支持每次最多 8 个文件，单次响应总量仍为 24 MiB。
- 保留 512 KiB 内联文本上限，作为模型文本工具参数限制，而非整个工程文件容量限制。


## v0.22.325 — 2026-12-08

### Web Chat GitHub durable file writes

- Preserve full UTF-8 file payloads up to 512 KiB in the durable planner checkpoint and execution journal, independently of metadata limits.
- Allocate the extended server-side write task budget and keep submitted source out of repeated model context while retaining commit evidence.
- Require verified mutation readback before marking a GitHub write task complete.

### Versions

- Server Runtime: `0.22.325`.
- Chrome Bridge / Bundle: `0.22.325`.

## v0.22.324 — 2026-12-07

### Web Chat GitHub plugin write and recovery

- Remove the contradictory global read-only plugin instruction; explicitly listed GitHub tools may perform read or write actions only when the user's request and server-side permission checks authorize them.
- Retry one terminal, owner-bound Mode 2 planner failure with a fresh request ID before yielding to durable recovery.
- Preserve completed GitHub read results across planner retry; do not replay provider writes or uncertain write outcomes.

### Versions

- Server Runtime: `0.22.324`.
- Chrome Bridge / Bundle: `0.22.324`.

## v0.22.316 — 2026-12-06

### Worker total window count and scheduling

- Redefine the Worker setting as the total number of physical ChatGPT windows to keep open, including windows currently handling requests.
- Remove the extra N+1 standby window and prevent request admission from creating windows outside the configured total.
- Ignore stale reservation IDs when calculating the physical pool target; count the union of route-owned and active physical windows.
- Align the Worker list and Window Manager labels to “窗口数量” and “当前窗口”, and stop marking ready idle windows as unavailable reserves.
- Make the server request-admission limit follow the configured window count, while retaining migration compatibility for existing `max_concurrency` settings.

### Versions

- Server Runtime: `0.22.316`.
- Chrome Bridge / Bundle: `0.22.316`.
