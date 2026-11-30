# Dot D 轨道（#974）
注册账户从 Web Chat 左侧“我的 Dot”进入，选择已授权文本模型、配置职责、保存任务并提交后台执行或一次性定时执行（最多延迟30天）。关闭浏览器不影响服务端执行。每用户最多100条记录；同一 SQLite 数据库全局并发1，SQLite 原子领取（含多执行器争抢）；未领取的任务重启继续。待调度任务可暂停/恢复，执行中的停止仅请求 Worker 取消，最终状态以真实终态为准。服务端不保存 Cookie/API Key，执行前重新检查账户启用状态、共享 Key 和模型授权，沿用 Mode 1 配额。已发起模型请求不会自动重放；重启后根据原请求 ID 及归属对账，超过租约仍无确定结果才标记中断。尚不支持执行中暂停、多步骤检查点、循环调度、长期记忆、插件、云电脑、沙箱。生产真实 Worker 与恢复联动仍需验收。

## D-03 多步骤只读 Agent
创建任务时显式选择 GitHub 或 Gmail，最多4次只读工具。创建时锁定 OAuth 绑定，每步重新检查。模型严格 JSON 规划，服务端 allowlist 执行，结果作为不可信资料持久化后续跑。模型和工具结束为事务检查点，运行中暂停在下一检查点生效；结果不明不自动重放。未选插件仍为单轮。禁止写操作及跨插件组合。循环调度、长期记忆、云电脑尚未实现。

插件检查点含私有数据，沿用私有 SQLite 文件权限保护及 secure_delete；每个工具记录关联规划请求 ID，前端只展示工具步骤摘要，不返回原始工具记录。授权变更时拒绝将已缓存结果送入下一轮模型。

## D-03/D-04/D-05 增量
允许单任务显式选 GitHub + Gmail；两者 OAuth 绑定均固定，任一改变即拒绝后续执行。工具仍只读，模型不得把私有内容复制到另一供应商查询；选择联合模式意味着允许模型综合两方资料，不能把提示词约束视为数据防泄漏保证。单工具最多3次持久化领取（临时 429/502/503/504、超时或过期只读租约）；新领取 ID 防旧结果覆盖，模型请求不自动重放。每日/每周分别为固定24小时/7天间隔，不处理时区夏令时；成功且未停止才事务创建下一轮，错过的周期跳过，错误/100条上限停止续建。停止下一轮即可停止系列；不支持日历时区调度。用户可手动保存/清空独立记忆，每次任务显式勾选才读取最新笔记，不自动提炼；清除笔记不会删除既有模型历史。云电脑、执行中即时暂停及管理员审批仍未实现。

联合模式更新：按供应商分开规划（各最多2次读取），规划上下文仅含当前供应商证据，不含另一供应商证据或记忆；最终无工具合成阶段才综合两者。此隔离依赖 Worker 独立请求上下文；不等于完整 DLP。运行中的本地只读工具可请求取消其协程，保留待执行计划，恢复时受同一持久化重试预算约束；模型请求仍只在步骤边界暂停，跨执行器的远程协程不会被直接冻结。

## D-06/D-08 独立计算运行器（首批）
默认关闭。仅部署在专用计算主机或经安全验收的隔离环境：安装 Docker + gVisor runsc，预先构建 dot_compute/Dockerfile.browser（构建上下文 dot_compute）并推送到可信镜像仓库，预拉取浏览器镜像及 Python 镜像，使用固定 registry/image@sha256:... 引用。禁止把 Web Chat 的 Docker socket 或 data 目录挂载给任务容器。运行 scripts/dot_compute_runner.py 的可信操作员服务（DOT_RUNNER_SOCKET、DOT_CODE_IMAGE、DOT_BROWSER_IMAGE、DOT_BROWSER_ALLOWED_HOSTS）；Socket 所在目录仅操作员与 Web Chat 服务账户可访问，专用 Unix group、0660 socket，非共享目录。若 Web Chat 在容器内，挂载该私有 socket 目录，不挂载 Docker socket。设置 CHAT2API_DOT_COMPUTE_SOCKET、CHAT2API_DOT_COMPUTE_REVISION（管理员更新配置时轮换）、CHAT2API_DOT_COMPUTE_PROVIDERS=browser,code。先在测试环境执行真实 runsc smoke；不支持远程网络 socket。
每次调用新建独立无网络容器，gVisor 强制、固定镜像、无宿主机挂载、非 root、只读根文件系统、512MiB、1 CPU、128 PID、35秒及输出上限；进程结束后清理容器。浏览器仅取明确允许的 HTTPS 主机，拒绝非公开 DNS 地址、重定向、非 HTML 和超大内容，固定解析 IP 验证 TLS，再在网络隔离 Chromium 中渲染静态快照；没有登录、Cookie、外部子资源或持久化浏览器会话。Python 仅标准库/镜像已有依赖，不允许联网或用户宿主机文件。真实环境还须检查 DNS 及网络出口策略、gVisor兼容性、容器清理和资源压力；不应将首批代码视为生产隔离验收。当前仅允许单独 browser 或 code 任务，禁止与 OAuth 插件混合；无实时画面/远程操作/交互浏览器，未实现 per-user 长期桌面。部署仍须遵守 GPTAuto 手动门禁。

运行器必须独占专用 Docker daemon；启动清理带产品 ephemeral 标签的遗留任务，清理不可验证时拒绝新任务。内部30秒 timeout 与外部35秒 watchdog（仍需隔离验收），网页抓取子进程整体25秒上限。需管理员配置独立网络出口及资源预算。崩溃残留 socket 时，管理员确认旧服务退出后才能清除再启动。单步暂停仅断开 Web Chat 请求，已进入 runner 的容器可能继续至 watchdog 清理，尚无即时远程取消协议。

## D-06/D-07 交互浏览器会话首批
独立启用 CHAT2API_DOT_COMPUTE_PROVIDERS=browser_session、DOT_BROWSER_SESSION_ENABLED=1、DOT_BROWSER_SESSION_IMAGE=固定 digest（dot_compute/Dockerfile.session）。每账户一个活跃任务会话、全局最多2个，闲置600秒/总寿命1800秒清理。真实 Chromium 进程跨 Agent 步骤保留，支持 navigate/click/type_text/scroll/observe；只执行批准 HTTPS 页面抓取后本地 inline JS，所有浏览器网络请求被拒绝，禁止外部表单提交、登录、外部子资源和文件下载。不是完整在线浏览器。最近 JPEG 画面由任务检查点私有存储，账户认证 GET 帧接口，Web Chat 轮询更新；不是连续视频流。运行器取消通道通过原 Socket 可读/断开检测，停止沙箱/不确定会话并验证清理；浏览器动作不自动重放，暂停正在操作的会话可能标记中断，待执行步骤仍可恢复。会话不会跨运行器重启保存 Cookie 或页面进程；待补真实 gVisor/Chromium smoke、安全压力、远程接管、跨主机持久化和出口代理。

交互工具结果包含最多16个可见控件的实际视口坐标、标签及类型，供文本 Worker 规划点击，不读取表单当前值；画面和文本均限长。新导航在容量不足时不发起网站请求；取消导航时关闭原会话以避免不确定状态。


## D-06 在线 Chromium 网络出口（首批）
交互 Chromium 仍运行在 gVisor + Docker --network=none 容器内，不授予容器网络。Playwright route 将 HTTPS GET/HEAD 请求通过 stdin/stdout RPC 交给宿主可信 runner；runner 对每一个资源 URL 重新执行精确主机 allowlist、DNS 全量公网地址校验、选定 IP 固定连接及 TLS 主机名校验，不跟随重定向，而是把 3xx 返回浏览器再重新验证。请求只转发有限头部，Cookie/Authorization 仅发送给当前精确允许主机；响应仅传回白名单头部，Set-Cookie 由浏览器进程在内存上下文中管理。每个动作最多48个资源、每资源1.5MiB、每动作总计8MiB，响应/时间均有上限；只允许 GET/HEAD，禁止 POST/PUT/DELETE、WebSocket、下载。页面 JS、CSS、图片和 GET XHR/fetch 可运行，仍不支持常见 POST 登录/外部写入。DNS 私网/混合解析、重定向到未授权主机及超预算响应被阻断。该改动不改变容器网络隔离。账户 allowlist 由操作员配置 DOT_BROWSER_ALLOWED_HOSTS，不能由用户请求扩展。




D-06/D-07 浏览器配置加密持久化：runner 使用 AES-256-GCM、账户 SHA-256 作为 AAD，将 Cookie/localStorage/可用的 IndexedDB storage_state 加密原子写入 0700 目录及 0600 文件；每次成功动作后检查点，runner 重启后新 Chromium 会话恢复上次成功状态。运行器专用账户执行 `bash scripts/init-dot-browser-state.sh`，并配置 DOT_BROWSER_STATE_DIR、DOT_BROWSER_STATE_KEY_FILE；启用 browser_session 时配置错误 fail closed。登录状态清除 API 仅作用于当前账户，拒绝清除运行中浏览器任务。POST 登录提交仍待后续人工一次性授权功能。


## D-04 日历周期
额外提供 IANA 时区和首个当地日期时间（未来30天）的每日/每周调度，保留当地时刻和星期，夏令时重复小时仅运行一次（较早瞬间），不存在的当地时刻跳过；首次若不存在则拒绝。服务端以 UTC 时间戳领取，后续根据原始当地时间重新计算，跳过离线错过的次数。原固定24小时/7天模式继续兼容。时区数据库由 tzdata 提供；用户指定时区，不依赖服务端时区。失败/取消仍终止循环。


### 人工接管与一次性登录提交
Agent 任务必须先暂停；账户本人可接管私有画面、鼠标点击、键盘和滚动。手工操作使用独立 SQLite 租约，与 Agent 领取互斥；操作结束仍暂停，旧 Agent 计划被清除并在恢复时重新规划。用户可显式批准当前页面精确主机的一次 POST（60秒内），仅支持 application/x-www-form-urlencoded、multipart/form-data、application/json，单请求体最大64KiB；批准只在 manual=true 的用户接管调用中有效，Agent 调用永远不能消费授权，POST 消费一次即清除，PUT/DELETE/WebSocket/跨主机 POST 仍拒绝。密码由用户直接输入浏览器，绝不写入 Agent 工具历史或持久化日志；浏览器 Cookie/localStorage 在成功动作后加密保存。该设计用于受信任网站登录，不应授权非登录写操作。


登录授权安全边界：每次用户手动确认只授予当前精确页面主机一次 POST，60 秒有效；仅表单编码、multipart 或 JSON，最大64KiB。Agent 请求会清除尚未消费的授权；跳转新网页也会撤销。其他写方法及 WebSocket 永远拒绝。用户输入只通过受控 runner 传入浏览器，不加入模型计划或工具日志。


## D-09 服务端 Dot 管理、用户配额与审批
管理员在 /admin/dot 使用主管理员 API Key 登录（仅保存在当前页面内存，不写入 localStorage）。管理 API 只接受主管理员密钥，托管用户 API Key 被明确拒绝；策略修改和审批动作要求 same-origin。界面仅显示账户 SHA-256 哈希，不展示原始账户 ID；任务列表仅提供有限目标预览，不返回任务结果、长期记忆或浏览器画面。
每个账户可配置启停、并发任务数、滚动24小时任务数、UTC自然日工具调用数、每任务人工浏览器操作数，以及浏览器/代码计算任务是否必须管理员审批。配额在 SQLite 事务中检查和扣减；工具调用在领取工具步骤时扣减，人工操作同样计数。禁用账户会请求停止其活动任务；启用审批策略会将尚未执行的计算任务移入待审批状态。审批记录持久化；批准后任务进入队列，拒绝后终止。默认不要求审批，保留现有使用体验。

### 服务重启恢复边界
API/runner 重启时，仍处于 manual 状态或处于 browser_session 工具步骤的任务被持久化标记为 interrupted，清除旧画面并禁止自动重放；用户可以创建新任务，runner 从最近一次成功动作写入的 AES-GCM 加密 profile checkpoint 恢复 Cookie/localStorage/可用 IndexedDB。模型阶段通过持久化 Worker telemetry 和事件日志对账；无法证明终态的请求最终标记 interrupted，不会盲目重复提交。该恢复保证登录状态与已完成浏览器步骤可恢复，不承诺恢复崩溃瞬间正在执行的动作或旧 Chromium 进程。


## D-11 多 Agent 协作
用户可在任务提交时选择多 Agent 协作。主 Agent 并行调度三个独立分析角色：调查员、批判审查员和执行规划员；每个子 Agent 只接收用户任务目标及可选用户记忆，不拥有浏览器、插件或代码执行工具，最多输出4,000字符。主 Agent 汇总三个结果，识别共识、冲突和证据缺口，再按原任务授权继续执行工具步骤。至少两个子 Agent 成功才进入综合阶段。
子 Agent 结果与阶段状态写入同一 Dot SQLite 数据库；重启时，已持久化的结果可继续综合，执行中但未持久化的子 Agent 批次标记 interrupted，不自动重放。子 Agent 使用独立 request_id，仍通过用户当前模型和权限执行；额外产生最多三次并行分析调用及一次综合调用。该版本是并行分析协作，不是多个拥有独立外部工具权限的自主执行 Agent。

多 Agent 恢复修订：综合请求发送前原子进入 synthesizing；重启保留原请求 ID 对账，已发送的综合或后续模型步骤不自动重放。子 Agent 使用从父租约派生的独立请求 ID 和独立 ASGI Request，停止意图向全部子请求传播；周期后继保留多 Agent 选项。生产 Worker 的真实并行取消仍需端到端验收。


## D-10 自动学习与相关记忆检索
Dot 的自动学习默认关闭，用户可在 Dot 长期记忆设置中显式开启。只从用户自己提交的任务目标中识别明确的“记住/以后/默认/偏好/remember/I prefer”等表达；不从网页、邮件、插件结果或 Agent 推断内容学习。凭据、联系方式、账号标识、医疗及其他敏感关键词会被过滤；每账户最多保存100条，支持逐条删除和随时关闭。
任务勾选“允许使用长期记忆”后，手动笔记始终可用，自动学习条目按任务目标进行词项相关性排序，最多检索8条；不同账户严格隔离。自动学习内容作为用户上下文而非权限指令，不能扩大插件、网络或计算工具权限。此版本使用轻量词项匹配，不依赖外部向量服务。


### 连续浏览器画面预览（有界 JPEG 轮询）
暂停的人工接管会话可通过认证的 refresh-frame 接口持续获取最新 JPEG 画面，前端约每1.8秒刷新一次（约0.5 FPS），服务端 SQLite 租约与用户操作互斥，单任务至少1.5秒刷新间隔；观察动作不修改页面、不增加人工点击次数。该功能是有界低帧率预览，不是 WebRTC 视频流，也不是完整远程桌面；浏览器会话中断或服务重启时不会重放动作。

连续预览由用户主动开启，仅一个暂停任务；后台 observe 使用非人工授权通道，禁止 POST，并撤销此前尚未消费的登录授权。先关闭预览才能操作或重新授权登录。刷新无有效新帧时清除旧画面，不将旧坐标标记为新版本；租约覆盖 runner RPC 上限。

配额修订：任务创建使用独立滚动24小时入账表（历史删除不会退还配额）；周期后继也计入额度。要求计算审批时每个后继独立审批，批准恢复原计划状态与执行时间；策略收紧时请求停止未获批准的活动计算步骤。禁用账户取消所有非活动任务（包括待审批任务）。


### Higher-rate browser preview

Paused interactive Chromium tasks can expose a same-origin MJPEG stream. The stream uses a dedicated frame-only capture action (no DOM enumeration or profile serialization), renews a fenced lease on every frame, and rechecks account policy and the connected provider binding. The current target is a bounded 10 FPS preview (actual throughput remains capture- and transport-limited); each stream is capped at five minutes and consumes one administrator daily tool-call quota unit per five seconds. It remains read-only and does not grant manual login/write permission. It is still not a 30/60 FPS WebRTC desktop stream.


## 长期记忆与后台通知

自动学习仍默认关闭，只从用户本人提交的任务目标抽取明确、非敏感的偏好。可识别的回答语言和回答风格使用稳定记忆键；同一键的新偏好会原子更新当前值，并保留可查看的冲突更新记录。删除记忆时同时删除其更新历史。

检索采用中英文词项、中文二元词组、受控同义词扩展、BM25 风格 IDF/长度归一化和轻量时效加权的混合排序。它是本地轻量语义近似，不宣称使用神经向量嵌入。任务完成、失败、中断或取消会在同一数据库事务中写入持久通知，支持未读列表、单条已读和全部已读；通知按账户隔离。


## Slack 只读插件接入

管理员在「插件管理」配置 Slack OAuth Client ID/Client Secret 并启用 Slack；用户从插件目录连接自己的 Slack 账户。OAuth 使用用户令牌，不申请 Bot Token 或写入权限。只请求 `search:read`、`channels:history`、`groups:history`、`im:history`、`mpim:history`。

Dot 仅开放 `slack.search_messages` 与 `slack.get_thread`，支持分页和线程读取；不开放发送消息、修改频道、邀请成员或其他写操作。读取线程前按会话类型检查对应只读 scope；Slack 自身返回 missing_scope 时仍会拒绝请求。


## 主动任务发现与自主触发

用户可创建最多 20 条周期监测规则，检查间隔为 1 小时、6 小时、1 天或 1 周。规则只支持 GitHub、Gmail、Slack 等只读插件组合；默认只创建待执行建议，只有用户显式勾选「自动执行」才会创建可调度任务。调度器复用任务入账、账户配额、插件账户绑定与模型权限校验；账户配额耗尽、插件授权变化或上轮任务仍未处理时会延后检查并记录原因。暂停或删除规则不会删除已生成的历史任务。


### 手动恢复浏览器检查点（D-06/D-07）
Runner 将最近一次成功浏览器动作的可恢复 HTTPS 页面 URL 与当前 task ID 一起放入原有每用户 AES-GCM 加密 profile；不保存可恢复 URL 中的查询参数、片段或 URL 凭据（这些页面不会提供自动恢复）。重启/中断后，暂停或中断的同一任务可由用户明确触发「恢复上次浏览器检查点」，重新检查运营者允许的主机，并在独立沙箱内以 GET 打开保存的页面。禁止 Agent 调用恢复、禁止跨任务恢复、禁止恢复已请求停止的任务。重新打开不重放点击、输入、登录 POST 或未确认工具步骤；旧画面清空，成功后保持暂停且丢弃旧计划，用户检查后再恢复 Agent。清除登录状态同时撤销检查点。旧版 profile 没有任务绑定检查点时不提供此功能。此恢复不保证保存浏览器进程、内存、标签页、查询参数或未提交表单；真实容器与浏览器登录验收仍需独立完成。


### D-07 独立离线 Linux 云桌面首批实现
独立 Docker 镜像 dot_compute/Dockerfile.desktop 运行 Xvfb + Openbox，包含文本编辑器、文件管理器、终端、计算器；非 root、无网络、无宿主挂载、固定 digest、gVisor、固定资源限制，进程生命周期最长 30 分钟/空闲 10 分钟。运行器配置 DOT_DESKTOP_SESSION_ENABLED=1、DOT_DESKTOP_SESSION_IMAGE=<固定 digest>，服务端 CHAT2API_DOT_COMPUTE_PROVIDERS 增加 desktop_session；默认关闭。账户任务绑定、计算审批、工具预算、人工租约及已有 MJPEG 预览复用现有 Dot 控制面。Agent 仅能启动/打开预设应用/读取窗口元数据/关闭；人工接管可使用指针、文字和有限按键，不访问宿主剪贴板、Worker 登录态或浏览器 profile。桌面重启仅创建新环境，不恢复文件和进程；持久卷、完整联网桌面、实时视频编码和模型视觉闭环仍未完成。先在独立 runner 构建镜像并通过真实 gVisor/Xvfb 验证，再启用。


### 独立桌面文件检查点
管理员可额外开启 DOT_DESKTOP_PERSISTENCE_ENABLED=1，并配置 DOT_DESKTOP_STATE_DIR（专用 0700 目录）与 DOT_DESKTOP_STATE_KEY_FILE（32 字节、0600 AES-GCM 密钥文件）。用户在暂停任务中显式保存 /tmp/dot-desktop-home/workspace 内的最多 16 个普通文件、合计 128 KiB。仅允许简单文件名，不接受目录、符号链接、硬链接、特殊文件、压缩包解包或宿主机路径；恢复时仅写入全新沙箱的空工作区，文件权限 0600。每账户仅保留一个检查点（最多 256 个账户检查点），再次保存将替换旧检查点，恢复和清除必须匹配同一任务 ID。文件字节不返回 API 或模型，只有保存文件数；持久存储采用 AES-GCM、独立 AAD、原子替换和 fsync。旧镜像不支持新操作，需重新构建固定 digest。未保存文件、整个 HOME、进程、窗口和系统安装状态仍不持久化。


### 自主视觉操作（显式授权）
服务端 CHAT2API_DOT_DESKTOP_VISION_ENABLED=1、Runner DOT_DESKTOP_AGENT_INPUT_ENABLED=1 双重开启后，用户创建 desktop_session 任务可单独授权模型读取该任务桌面截图与操作。默认关闭；截图只在同一任务主规划器中以现有 Mode 1 图片输入协议发送，最多 12 次工具步骤，仍受管理员审批/每日工具预算限制。每次 click/type_text/scroll/press_key 必须绑定上一张已观察 JPEG 的 SHA-256，子进程操作前立即重新截屏，变化则只返回新画面和 action_applied=false，不执行旧坐标。人工接管仍可中断并清除旧计划。工作区存档、清除、恢复不进入自主工具列表；模型不得读取存档原始字节。授权撤销后中断任务，不重放。屏幕内容为非可信信息；用户不应在已授权视觉的任务中输入不希望模型看到的秘密。新镜像需要支持 expected_frame 字段。实际视觉模型兼容性与动态界面操作成功率仍须真实 Worker 验证。


### 多 Agent 独立只读取证
新建 multi_agent 任务若选择 GitHub/Gmail/Slack（含组合），每个已选 provider 分配一个独立只读 Agent，其余角色仅文字分析，最多 3 个并行角色；每个 provider Agent 最多 2 次工具调用。工具计划和每日配额扣减在父任务 lease 下事务持久化，结果仅进入同 provider 后续规划；最终综合不再拥有任何外部工具，避免跨 provider 证据泄露或重复串行执行。失败和中断保留证据状态，未知结果不重放。取消使用确定性的子请求 ID 集合。旧任务维持原先分析模式；交互式浏览器、桌面和代码执行不交给并行子 Agent，避免并发状态冲突。


### 桌面连续预览提速
独立桌面 MJPEG 目标采样周期 50ms（20fps 上限），Chromium 保持 100ms；优先 Pillow XCB 内存截屏，失败回退安全临时目录中的 scrot；相同 RGB 像素复用上一次 JPEG，重复帧仅每秒保活。逐帧仍验证 owner、模型、runner binding、任务租约和配额；无无限帧队列。目标采样频率不代表实际 gVisor/网络达到 20fps，尚不具备 WebRTC 高帧率编码、拥塞控制和音视频轨道。


### 工作区目录树及按任务隔离（后续版本）
初始树状检查点支持最多128个文件/目录、合计2MiB、5层目录、320字符路径。仅普通文件和目录，拒绝符号/硬链接、设备、隐含父目录及路径穿越。目录句柄逐层 O_NOFOLLOW，检查读取期间的元数据变更；恢复只进入新沙箱空工作区，失败不覆盖现有文件。每账户最多8个独立任务检查点，部署总上限128MiB/256个存档；AES-GCM AAD 绑定账户和任务。旧单账户存档仍可由所属任务恢复/删除，下一次同任务保存迁移为独立存档。仍非完整 HOME、系统安装或进程内存恢复，镜像与 runner 需要同步升级。


### 只读取证 Agent 跨重启接续
同一父任务保留各 provider 已提交的证据、消耗过的步骤序号和独立子 Agent 最终结果。服务重启时，仅允许已选只读插件的多 Agent 任务重新规划（最多3次恢复），已完成角色直接复用，未确认工具意图记为 uncertain 并占用原步骤预算，不自动重发相同计划；旧 lease 不能更新新结果。暂停/取消意图优先。综合阶段已发送的模型请求仍按原请求 ID 对账，不盲目重发。交互桌面、浏览器和纯文字分析原有中断边界不变。


### 独立桌面部署检查
运行器启动时验证启用的 desktop 镜像必须为固定 digest，启用持久化时检查专用密钥与目录。使用 `bash scripts/init-dot-desktop-state.sh` 初始化；重复运行不会替换已有密钥。桌面容器单文件 ulimit 提升至2MiB，其他 provider 不变。Production image smoke 新增独立桌面镜像构建和实际 Xvfb、JPEG、嵌套工作区 IPC 检查（GitHub hosted runner 使用 runc，仅验证包装，不代表生产安全隔离验收）。在专用 gVisor 主机可运行 `python3 scripts/smoke_dot_desktop.py --image registry/image@sha256:... --runtime runsc`，生产 runner 始终强制 runsc。


### 独立桌面运行环境检查点
同一加密任务存档现在额外保存最多6个仍运行的预设应用名称和最多128KiB的受控应用配置（mousepad/mousepadrc、pcmanfm/default/pcmanfm.conf）。恢复新桌面时只按固定命令打开预设应用，不重放终端命令或任意程序，不恢复未保存编辑、进程内存、窗口几何、完整 HOME 或系统安装状态。配置采用逐层目录句柄和 O_NOFOLLOW、禁止硬链接及覆盖，排除 autostart、shell 启动脚本、任意可执行文件。旧检查点无环境元数据时兼容恢复。用户可显式保存并关闭，先提交加密存档，再关闭容器；失败保留桌面。此功能需要新 runner 与桌面镜像同步更新。


### 可选 WebRTC 桌面只读预览
服务端安装 aiortc，管理员设置 CHAT2API_DOT_RTC_ENABLED=1 和 CHAT2API_DOT_RTC_CLIENT_CIDRS（最多16个精确 /24 或更窄 IPv4、/64 或更窄 IPv6 网段；默认禁用）。Web Chat 暂停的独立桌面任务可主动开启单路接收视频。同源认证、owner/task/preview lease、审批、配额、300秒生命周期、连接超时及断线清理复用现有 Dot 边界；每次捕获重新授权，JPEG 转换成实时视频帧，目标20fps，不积压帧。拒绝音频、数据通道、发送轨道、未批准 IP、mDNS、relay、低端口和任意 ICE 服务器；不开放 trickle。仅用于管理员明确配置的直连可信网络，需要浏览器提供允许的字面 UDP candidate 和可达的服务端 UDP host candidate。浏览器 mDNS、NAT、反代或防火墙可能导致无法直连；此时使用 MJPEG。未实现 TURN/公网穿透、实测高帧率和双向控制。默认不开放任何 WebRTC 会话。


### 动态多 Agent 子任务分配
新任务可显式开启 dynamic_agents（必须多 Agent 且选定 GitHub/Gmail/Slack 只读 provider）。额外一次无工具协调模型调用为固定三个槽位分配具体子目标和交付要求；provider/agent 序号由服务端锁定、不能由模型重新授权，实际工具预算和读隔离不变。计划在父任务租约下持久化后才允许工具 dispatch，已保存计划跨重启复用；分配失败或请求结果不确定时使用确定性的本地默认分工，不重放未知模型请求。独立只读 Agent 仅得到自己分配的子目标，工具免费分析角色不获得插件；最终综合看到分工和证据。此版本尚非任意动态创建/迁移 Agent、跨可变桌面协作或无限任务图。

### 扩展工作区文件持久化

工作区检查点扩展至512个文件/目录、合计8MiB、12层目录、1024 UTF-8 字节路径（单个名称最多255字节）。支持中文等 Unicode 文件名及工作区内隐藏文件，拒绝控制字符、反斜线、空路径和 `.`/`..`。仍拒绝符号链接、硬链接、特殊文件、越界父目录与覆盖现有文件。仅工作区文件可恢复；不恢复 HOME 启动脚本、任意可执行权限或进程内存。IPC 16MiB，桌面容器单文件8MiB，部署总存储配额仍为128MiB。旧检查点可继续读取；升级 runner 与桌面镜像必须同步。

### 管理员控制的 TURN 中继（第一阶段）

默认关闭。已有 CHAT2API_DOT_RTC_ENABLED=1 和明确的 CHAT2API_DOT_RTC_CLIENT_CIDRS 白名单之外，管理员可设置 CHAT2API_DOT_RTC_TURN_ENABLED=1、CHAT2API_DOT_RTC_TURN_IP（固定公网字面 IP）、CHAT2API_DOT_RTC_TURN_PORT（默认3478）、CHAT2API_DOT_RTC_TURN_SECRET（32–256字节 coturn REST 共享密钥）、CHAT2API_DOT_RTC_TURN_RELAY_CIDRS（实际公开中继地址的精确 CIDR，最多16个）。必须由管理员部署专用 coturn，启用 REST 临时认证、TLS/UDP 对应网络防火墙策略、客户端/总分配配额及严格的对端 IP ACL；禁止私网、环回、链路本地及非批准客户端地址。浏览器仅获得 STUN URL，不获得 TURN 共享密钥或凭证；服务端每个 peer 使用360秒有效的临时凭证。TURN 模式仅接受白名单内公网 UDP host/srflx candidate；响应 SDP 仅包含批准的公网 relay candidate，去除相关本地地址。配置非法时禁用 WebRTC，用户可用 MJPEG。此阶段不提供浏览器 TURN 分配、通用对称 NAT 穿透或无白名单公网连接；真实 coturn 网络与 ACL 需部署验收。

### 有界多 Agent 依赖图

动态分工允许无工具 Agent 声明 `depends_on`（最多两个槽位）。服务端验证固定 provider、索引、重复依赖、自依赖和循环；有插件权限的槽位禁止依赖其他 Agent。按拓扑层并行执行，只有上游结果在同一账户任务中持久化后才运行依赖分析；上游失败则跳过依赖节点，保留既有最少两个成功结果的综合门槛。恢复时复用已保存结果与分工，旧计划无依赖字段仍并行。跨 provider 证据只能进入无工具分析和最终综合，不进入插件调用上下文。此版本仍为固定三槽位，不提供任意规模动态 Agent 创建。

### 桌面标准数据目录

新桌面在首次启动或恢复检查点后创建 Desktop、Documents、Downloads、Pictures、Music、Videos、Templates、Public 对应的工作区子目录及 HOME 别名，并生成 XDG user-dirs 配置；应用默认工作目录为 workspace。旧检查点恢复优先，遇到同名普通文件时保留它并让对应别名指向工作区根目录。用户通过常规数据目录保存的文件纳入原有手动加密保存；不保存 HOME 启动脚本、缓存、任意程序或系统镜像。仍需显式保存，未提交的文件不会自动恢复。

### 自动桌面检查点（显式授权）

管理员在已有桌面及持久化配置之外开启 `DOT_DESKTOP_AUTOSAVE_ENABLED=1`，用户在暂停的桌面任务中手动开启后，runner 每60秒尝试为当前账户/任务保存工作区与受控应用环境。与正常 IPC 串行，每轮最多处理一个会话；不延长桌面空闲/最长寿命。关闭桌面、重启 runner、主动停止或清除检查点均终止授权；清除不会被后台保存重新创建。非法树/容量不足保持旧检查点；IPC 不确定时关闭失效会话。自动保存不代表完整 HOME/系统镜像恢复，也不保存未写入文件的编辑；重启后用户须显式恢复并重新开启授权。默认关闭。

### 浏览器侧 TURN 分配

额外显式启用 `CHAT2API_DOT_RTC_BROWSER_TURN_ENABLED=1` 后，已登录的账户在有画面的暂停桌面可申请一次短期凭证与一次性 SDP ticket。票据哈希绑定账户、任务、版本，事务内单次消费；每账户一个未过期授予、全局最多两个，计入工具配额。浏览器使用 relay-only ICE，服务端只接受批准公网 relay CIDR 的 UDP 候选，不能混入 host/srflx 或用户指定中继。必须在专用 coturn 实际配置对端 ACL（只允许指定服务器/中继地址）、限制分配数量/带宽、禁用私网及保留地址，注意短期客户端凭证在有效期内可被浏览器外部使用，应用层票据不替代 TURN 服务端 ACL。真实对称 NAT、双中继 hairpin 与网络配置仍需部署验证；默认关闭，原直连/MJPEG 保留。

### 本地电脑授权客户端（第一阶段）

管理员设置 `CHAT2API_DOT_LOCAL_DEVICE_ENABLED=1` 后，注册账户在 Dot 页面生成五分钟有效的256位一次性配对码，通过本地 `python scripts/dot_local_client.py --server https://你的服务端域名 --name 我的电脑` 输入配对码。客户端仅建立 HTTPS 心跳，24小时授权有效，令牌仅保留在进程内存；每账户最多4台设备，全局最多256台，配对码单次使用，服务端仅存哈希。Web Chat 可查看在线状态、撤销设备。停止程序即停止心跳，重启须重新配对。代理需为公开配对/心跳端点配置速率限制并禁止记录敏感请求体或 Authorization。此阶段没有本地文件访问、截图、键鼠、命令执行或自主任务接管，不是完整本地电脑代理。

### 本地设备受控只读请求

已授权设备可接受账户明确发出的截图或本地选择 UTF-8 文本请求。前台客户端每次要求本地操作者输入 YES；文本路径只能由本机用户选择，且读取后再次确认共享。截图需要安装 Pillow，缩至800×450并重新编码为 JPEG；文本最多8KiB。请求入队、单次领取、120秒执行票据、结果提交、撤销和重启中断持久化；已领取的不自动重放。结果只在所属账户 Dot 页面查看，24小时保留，可主动删除。管理员要求计算审批时暂时禁止设备执行（尚未集成独立审批界面）。不支持无人值守截图、远程路径、键鼠、命令或任意文件访问；不将本地结果自动送入模型。

### 自动检查点授权租约

自动保存必须持有90秒运行器租约；服务端每25秒复查任务、账户、计算绑定及模型权限后续租。续租仅维持已明确启用且未过期的当前会话，不创建桌面、不延长空闲寿命。停止任务、取消账户权限、终态、审批不足或服务重启停止续租，最迟在最后一次租约到期后失效；已在途的保存还会在加密提交前复查租约。当前不保证跨服务即时撤销（网络/IPC 断开时按短租约失效）。本地设备删除结果保留24小时幂等墓碑；管理员禁用或要求计算审批时取消未执行/已领取设备请求。

### 本地设备结果加密

服务端对完成的文本与 JPEG 结果使用独立 AES-256-GCM 密钥（`dot_device_result.key`，32字节，私有文件），密文绑定账户、请求 ID、设备与动作。启动时在 SQLite 写事务内迁移既有未加密结果；已存在加密记录而密钥缺失或无效时拒绝启动，不能自动重建。旧备份及历史 SQLite 磁盘页不保证擦除；部署者须妥善管理密钥备份及旧数据副本。结果过期在运行循环中每60秒清理一次，不依赖用户打开页面。管理员接口不提供结果明文。

### 本地设备管理员审批

账户启用计算任务必须审批策略后，设备请求进入独立待审批队列（15分钟有效）；主管理员在 `/admin/dot` 审批后才可由设备领取，批准后5分钟内领取、本机仍须逐次确认。审批事务校验账户、设备有效期与状态，审计记录只保存决定及理由。管理员只能读取请求元数据，不读取设备名称、令牌、截图或文本。账户禁用取消所有未完成设备请求；新增审批要求取消原先未审批的已领取/排队请求，已批准的请求继续受原有效期约束。

### Dot 使用本地设备结果

用户可在新建任务中明确选定已完成的本地截图或文本请求，确认后交给 Worker 模型进行一次性分析。任务只保存结果 ID，不复制明文至任务目标、记忆或工具历史。执行时再次检查账户、设备有效期、结果保留期限、管理员审批、任务租约及删除/撤销状态。只允许单模型、无插件、无长期记忆、无周期/延迟执行；模型输出与 Worker 请求可能包含所选数据，已经发送的内容无法撤回。尚不允许模型自行发起本地操作或读取任意设备文件。

### WebRTC 预览断线恢复

已连接的只读预览在持续断线5秒或 ICE 失败后，先释放旧 peer，再核验当前账户、暂停状态、画面及任务版本。直连最多重新协商一次；TURN 模式不自动签发新凭证，允许切换至已有同源 MJPEG。页面隐藏、账户切换、任务停止、预览超时或用户主动关闭时不得自动恢复。新的尝试仍受服务器连接配额与租约约束；不恢复键鼠输入或旧操作。
