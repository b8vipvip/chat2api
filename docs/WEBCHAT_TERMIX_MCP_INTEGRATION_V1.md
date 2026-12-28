# WebChat Termix MCP 工具调用集成开发需求

- 状态：需求与架构基线（待实现）
- 目标：让 chat2api WebChat 获得类似 ChatGPT Web → Termix MCP 的受控服务器工具调用能力。
- 需求主 Issue：创建后回填
- 需求编写时 main：`5b1e2a41042d3918ac22e952ffa7c90e52338804`

## 1. 产品目标

用户在 chat2api WebChat 中用自然语言提出服务器运维、诊断和经授权的修复任务。模型能够发现并调用 Termix Operations Center 提供的 MCP 工具，读取工具结果，继续规划下一步调用，并把执行、审批、失败和最终验证结果持续呈现在原对话中。

首期只实现 Termix Provider；底层采用可扩展 MCP Provider 抽象，为后续标准 MCP 服务预留能力，不在首期接入其他 Provider。

## 2. 已知现状与边界

- WebChat 入口为 `GET /chat`，使用用户 HttpOnly Session；服务端使用既有 Mode 1 shared API Key 执行模型策略，并使用 per-user internal identity Key 归属请求、会话、文件和计费。
- WebChat 现有请求复用内部 Chat Completions 处理链路、RequestBroker、ChatRequestService、Worker 路由及终态/计费 owner。
- 本功能是服务端工具执行能力，不是 Chrome Worker 工具，也不是把任意 shell 加入 Worker Agent。
- Termix MCP 连接由 chat2api 服务端主动发起；浏览器不得获得 MCP URL 凭据、Bearer/API Key 或内部执行凭据。
- Termix 工具清单、Schema、风险注解、审批返回形态及 transport 必须以实际 Termix 版本的协议探测为准；不得臆造工具名、端点或审批协议。
- Termix 是最终主机访问权限和操作审批的权威系统。chat2api 本地策略只能增加限制，不能绕过或削弱 Termix 规则。

## 3. 总体架构

```text
WebChat (HttpOnly user session)
  -> Mode 1 ingress / same-origin + CSRF checks
  -> existing model policy, quota and request ownership
  -> unified tool-call orchestrator
       -> model adapter (Chat Completions tool calls)
       -> MCP registry / provider adapter
       -> Termix MCP client (server-side only)
       -> approval-aware execution state machine
  -> tool result appended to the same model turn
  -> bounded subsequent model/tool rounds
  -> WebChat event stream + persisted conversation
  -> terminal response / audit / billing
```

模型供应商协议与 MCP 协议解耦。首期适配当前实际启用的 Chat Completions 工具调用路径；Responses API 必须先审计现有实现，再接入同一 Runtime，禁止破坏既有协议语义。不能假定所有模型供应商支持相同工具调用格式。

## 4. 功能需求

### 4.1 管理端 MCP 连接管理
- 新增管理端「AI 工具 / MCP 服务器」入口，支持新增、编辑、启用/禁用、删除 Termix Provider。
- 配置名称、服务端地址、transport、认证类型、凭据引用、连接/请求超时和状态；支持测试连接、刷新工具。
- 展示最近连接状态、最后成功时间、工具数量、协议/服务端版本（可获取时）及脱敏错误摘要。
- 实施 SSRF 防护：拒绝 loopback、link-local、云元数据地址、未批准私网地址和非允许协议；显式配置的内部地址通过 allowlist 放行。每次连接/重定向后重新校验解析 IP，防 DNS rebinding。
- 首期仅管理员可配置 Provider；普通用户不能新增任意 MCP URL。

### 4.2 凭据与秘密管理
- MCP Key/Token 只由服务端安全输入并保存；数据库只保存独立服务端密钥加密的密文和必要元数据。
- 凭据不得进入前端、WebSocket/SSE、模型 Prompt、工具 Schema、异常堆栈、日志、诊断导出或 Git 仓库。
- 明文只在创建/轮换时显示一次；之后仅显示脱敏指纹和状态。支持轮换、撤销、重新验证。
- 使用专用最小权限 Termix 身份/Key；不得复用 OpenAI Runtime API Key、chat2api 管理员密码、业务 API Key 或 Worker 凭据。
- 解密只发生在服务端调用边界，尽可能缩短内存生命周期。

### 4.3 MCP 协议与工具发现
- 实现 MCP Client 生命周期：initialize、capability negotiation、tools/list、tools/call，以及实际 Termix 版本要求的 Streamable HTTP 或 SSE transport。
- 工具清单按 Provider/版本/授权范围缓存；支持刷新、Schema 变更检测和失效处理。
- 将 MCP JSON Schema 转为模型工具 Schema，保留类型、必填、枚举、描述和安全注解。
- 对工具名、参数、结果设置大小、深度、数组/字符串长度及执行时限上限。
- 仅暴露 Provider 实际返回且经管理员启用的工具；MCP 返回内容均视为不可信数据，不能提升为 system/developer 指令。

### 4.4 授权与主机范围
- Provider 配置关联允许的 Termix 主机/主机标签/工具范围；默认拒绝未显式允许的主机。
- 服务端每次调用检查用户角色、Provider 授权、主机范围、工具 allowlist 和风险级别。
- 只读与变更工具分级；破坏性、不可逆、凭据读取、权限变更默认拒绝或强制审批。
- 不得将 Termix 标记为只读/安全的工具升级为自动执行。
- 用户、会话、请求 owner 强绑定；不能由模型参数或用户输入的 host ID 绕过授权。
- 本地策略只能收紧 Termix 侧权限。

### 4.5 AI 工具调用循环
- 模型请求只携带当前用户有权使用的工具定义。
- 支持一个模型轮次多个工具调用，按策略串行或安全并行。
- 正确回填 tool result 到同一模型会话并继续推理；支持多轮模型→工具→模型。
- 设置最大轮数、工具调用数、总时长、并发数、结果字节数和 token 预算。
- 每个调用有稳定唯一 ID、幂等策略及 request/turn 关联；防止循环调用、重复执行和模型重放。
- 明确分类超时、断连、限流、协议错误、无效 Schema、部分执行和未知终态；不可安全重试的变更操作不得自动重试。
- 用户停止生成时取消模型请求；已发出的远端变更调用必须查询/记录真实终态，不能把本地取消误报为远端回滚。
- 工具结果不是 assistant 最终答复；模型应解释结果并执行必要复核。

### 4.6 审批与状态机
- 兼容 Termix Operations Center 审批机制；不能绕过审批 API 或用另一执行身份替代请求者。
- 内部状态至少覆盖 queued、running、approval_required、approved、rejected、completed、failed、cancelled、unknown；映射依据真实协议。
- 审批等待时 WebChat 展示主机、工具、风险摘要、时间、状态和跳转/刷新入口。
- 若审批只能在 Termix UI 完成，明确提示用户前往 Termix 批准；批准后有界轮询或接收事件，恢复同一对话，无需重新发送原任务。
- 不提供绕过审批的自动批准后门；只有 Termix 规则本身允许时才可自动执行。
- 审批超时、拒绝、撤销、重复提交及页面重连均有明确状态和恢复策略。

### 4.7 WebChat UI 与持久化
- 在同一消息流展示工具卡片：工具名、目标主机、状态、开始/耗时、脱敏参数摘要、输出摘要、错误和审批入口。
- 展示调用顺序与模型续推；长输出可折叠/分页/截断，完整内容需授权查看。
- 内部事件覆盖 tool_call_started/progress、approval_required、completed、failed、cancelled，并与现有 SSE 协议兼容、版本化。
- 事件绑定 conversation_id、message_id、request_id、turn_id、tool_call_id、user_id，严格 owner-scoped。
- 刷新、断线重连、历史加载后可恢复摘要和终态；禁止跨用户读取。
- 不回归现有富内容、附件、停止生成、重试、会话同步和归档。

### 4.8 审计、限额与可观测性
- 记录操作者、会话、Provider、授权主机、工具、审批人/结果、远端执行结果。
- 仅记录脱敏参数和输出摘要；不得记录 Key、密码、私钥、Cookie、完整环境变量或高敏感命令输出。
- 设置每用户/Provider/主机并发、频率、总时长和输出大小限制。
- 沿用 WebChat owner/admission/计费规则；工具成本单独统计，不重复扣模型费用。
- 提供连接健康、工具发现、调用成功率、审批等待时长、失败分类和审计查询。

## 5. P0 安全要求
1. MCP 凭据只在服务端，浏览器、模型和 Worker 不可见。
2. Provider URL、DNS、重定向和出站目标实施 SSRF 防护。
3. 使用独立最小权限 Key、主机 allowlist、工具 allowlist 和用户授权。
4. Termix 审批不可绕过；破坏性工具默认需审批。
5. 工具描述、主机文件、命令输出、日志和 MCP 返回均视为不可信数据，防提示注入。
6. 每次调用重新鉴权，不能信任前端 user/host/provider 归属。
7. 参数/输出 Schema 校验、超时、速率及大小限制。
8. 审计脱敏，不记录秘密。
9. Termix 不可用、审批未知、超时或鉴权失败时 fail closed；不得回退本地 shell、Worker shell 或更宽权限通道。
10. 首期仅连接管理员显式配置的 Termix 实例/主机；不扫描网络或发现设备。

## 6. 分阶段交付

### P0 — 架构审计与协议 Spike
- 审计 WebChat Mode 1、模型 provider、Chat Completions tool calls、Responses、SSE、持久化和取消路径。
- 用测试 Termix 实例/无副作用只读工具确认 transport、initialize、tools/list、tools/call、认证头和审批返回形态。
- 输出协议兼容矩阵、数据模型、威胁模型、API 合同和失败恢复设计。
- 不执行生产破坏性工具，不要求用户在聊天中提供密钥。

### P1 — MCP Provider 与安全连接管理
- Provider 模型、加密 Secret Store、管理端 CRUD、连接健康、MCP Client、工具发现和 Schema 校验。
- 测试认证、TLS、SSRF、密钥轮换、工具变更和错误处理。

### P2 — 模型工具调用 Runtime
- 统一调用表示、模型适配器、有界循环执行器、MCP dispatch、结果回填、取消和超时。
- Chat Completions 首期端到端；Responses 按现有实现审计结果接入。

### P3 — WebChat UI 与审批恢复
- 工具卡片、SSE 事件、历史恢复、审批等待/恢复、停止生成和结果复核。
- 用户指定 VM-0-14-ubuntu 作为验收主机，但必须映射 Termix 已授权主机记录；主机名不是授权凭据。

### P4 — 安全验收与发布
- 多用户隔离、负向安全测试、并发/长耗时、审计完整性、CI、镜像 Smoke、回滚验证。
- 正式版发布后再做授权服务器只读实机验收；变更操作遵循 Termix 审批规则。
- 使用明确授权、无敏感数据的测试目录和样本。

## 7. 验收标准
- [ ] 管理员可配置并测试 Termix MCP，凭据不出现在浏览器/日志。
- [ ] 真实 Termix 版本的 initialize、tools/list、tools/call 协议测试通过。
- [ ] 仅暴露已授权工具，服务端强制执行主机范围和用户权限。
- [ ] WebChat Chat Completions 完成至少 3 轮模型/工具交替调用，结果回填正确。
- [ ] 多工具调用安全执行，调用 ID 与结果严格对应。
- [ ] 只读工具按策略执行；需审批的变更显示待审批，Termix 批准后恢复原对话。
- [ ] 拒绝、断连、超时、未知终态、取消、重复请求均 fail closed 且状态真实。
- [ ] 刷新/重连/历史加载后事件和终态可恢复，跨用户不可见。
- [ ] 停止生成不误报远端回滚；不可安全重试的操作不自动重放。
- [ ] Chat Completions、Responses、Worker 路由、Mode 1/2、计费、附件、富内容、正文恢复回归通过。
- [ ] CI、生产镜像 Smoke、发布构建和安全检查通过；生产验收独立记录，不能用模拟/CI代替。

## 8. 明确不做
- 不把任意 SSH/shell 暴露给浏览器，不给 Worker Agent 增加通用远程 shell。
- 不向模型暴露 Termix Key，不绕过审批、不模拟审批人、不自动批准高风险操作。
- 不把 MCP 输出当作可信系统指令，不默认开放所有主机/工具/用户。
- 不以 Responses 托管 MCP 替代服务端统一 Runtime。
- 首期不接入 GitHub、Google Drive 等其他 MCP Provider。

## 9. 实施约束
- 从最新 main 开始，先审计现有实现和开放分支，避免重复建设。
- 按 P0→P4 交付，每阶段拆成可审查提交和测试；先协议 Spike 再功能代码。
- 每批提交真实实现与自动化测试；修复 CI 后按保护规则合并。
- 分别记录 PR、CI、发布、生产验收；设计/模拟/CI/连接成功不得冒充端到端完成。
- 所有人类可读时间按仓库北京时间规范；Issue/文档不记录任何密钥、UUID、完整命令输出或个人数据。
