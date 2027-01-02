# chat2api 版本契约

- v0.22.552：自有 Web Chat 已提交同请求显式 SSE error 收尾后，同 owner 失败归档通过既有单次 GET 自动恢复已收到的未确认 Worker 原文及真实起止时间，系统notice独立；不重发，不改变权属、外部协议、终态/ACK。

- v0.22.551：自有 Web Chat 首次 SSE 失败 fallback 收尾，同 owner 同请求后续终态 GET 使用已存档合法起止时间（工具/插件开始时间保留），时间独立变化也保存/重绘；不改变请求状态、正文来源、权属、终态/ACK。

- v0.22.550：自有 Web Chat 失败恢复首次 lost-Broker GET/SSE、压缩 reset 及终态游标后的回放保留同 owner 已持久化的请求起止时间，确保恢复耗时与归档一致，不使用重连时间，不改正文/fallback、归属、游标及终态/ACK。

- v0.22.549：自有 Web Chat 同 owner 的现有未确认归档正文在 running Mode1 压缩 reset 与 recovering 普通/压缩 replay 中与 GET 一致保留有界候选，不拼接、不升格为正式正文，保持权限、游标、终态/ACK及非Mode1 running 规则。

- v0.22.548：自有 Web Chat 同owner/scope/conversation/request 的已存未确认失败正文，遇较晚返回的严格旧前缀时保留实际较长检查点，不改其TTL、不拼接分歧；独立原生预览、fallback、请求状态、权限、终态/ACK保持。

- v0.22.547：自有 Web Chat 已验证同URL的消息引用与工具事件引用使用不同ID时，来源卡不重复，依据同一规范URL对齐编号；冲突ID的不同URL不借编号，不改变来源安全、可见事件、请求归属、恢复协议及终态/ACK。

- v0.22.546：自有 Web Chat 已收到的同一安全URL多 citation ID（aliases）在历史同步、缓存、复制及Markdown/rich citation 渲染中保留，原同来源编号去重，冲突别名不猜测，不新增外部引用或访问链接；保持权属、请求、权限及终态/ACK。

- v0.22.545：自有 Web Chat active recovery GET、压缩回放 reset 及恢复控制器保留已存在的同 owner 有界 journal 引用，避免早期引用事件压缩后丢失。running Mode1仅原非终态journal，引用无正文也可恢复；不补造引用、不改变权属、游标、终态/ACK。

- v0.22.544：自有 Web Chat 同请求回放中已消费的正游标非空 canonical 正文不再被后来 recovery.delta/recovery.partial.snapshot 未确认预览覆盖，后续 canonical delivery.delta 正确接续正文；预览事件的合法游标及引用继续消费，既有仅未确认/零游标和终态规则不变。保持权属、权限、外部协议、终态/ACK。

- v0.22.543：自有 Web Chat 已消费正游标及非空 canonical 正文的待恢复请求，active GET 未确认快照不再替换此正文或提前推进消费游标；后续原请求 replay 补齐未消费文本，既有仅未确认检查点及合法终态规则不变。不改请求归属、权限、外部协议、终态/ACK。

- v0.22.542：自有 Web Chat 无正文 active 恢复 GET 报告 journal head 时不再提前推进已经消费的 SSE 游标，允许后续同请求回放未消费的 canonical delta；既有明确非空未确认检查点及终态规则保持。不改请求归属、权限、外部协议、终态/ACK。

- v0.22.541：Web Chat 本地缓存优先为可容纳的有效请求、正游标、非未确认待恢复正文预留完整空间，避免普通历史剪裁已经收到的正文后下一条 canonical delta 错误追加；保持原总量、每条限额、请求身份、游标、权限及终态门禁。超过总容量的场景不承诺全量本地保留。

- v0.22.540：Web Chat 本地历史缓存达到总量上限时，同一有效请求的明确未确认、待恢复正文只保留实际收到的完整字符前缀，不把本地截断说明混入回复证据；保持请求身份、游标、恢复状态及终态门禁，普通本地截断说明不变。

- v0.22.539：修复 Web Chat 已取得的可见进度摘要与步骤在历史同步时英文、数字、路径被误删的问题；保持原正文、身份、恢复游标及终态门禁。

- v0.22.538：Web Chat 同请求历史合并时保留已完成回复正文，不把较长非完成快照正文作为完成答案；保持现有身份、恢复游标和终态门禁。

- v0.22.537：自有 Web Chat 主助手正文保持256000 UTF-16上限；当实际截断位置跨有效代理对时，不再存储半个字符，省略该被切断字符并在原截断说明前使用额外分隔换行，固定总长度避免后续流式追加改变既有截断正文及说明。完整边界、正常短正文/ASCII及正常追加不变。精确 .536 定向基线红，候选120 Node、24 FastAPI/SQLite、语法、PR完整CI/Smoke/Observer及实际托管定向回归通过；真实长正文和单代码/表格/混合完整终态仍待验收。Server/Chrome Bridge/Worker Bundle 0.22.537，Agent 0.3.20/Python 0.7.4保持。

- v0.22.536：自有 Web Chat 原请求收到空字符串、null、空数组或无文本段的 delivery.delta/普通 SSE content 时不再清除已收到的未确认正文及 provenance；仅 appendDelta 实际可接收非空文本时替换。原 cursor、认证/归属、终态/ACK、正常空白/多段正文不变。精确 .535 两个回归失败（8空/元数据变体）；候选119 Node、24 FastAPI/SQLite、语法、PR CI/Smoke/Observer与实际托管定向回归通过。真实单代码/表格/混合完整终态仍未通过。Server/Chrome Bridge/Worker Bundle 0.22.536，Agent 0.3.20/Python 0.7.4 保持。

- v0.22.535：自有 Web Chat 原生归档读取在原请求仍 pending 时遇404，或原读取被并发较新快照替代时，不再把过期/未终态缺失写入有界会话负缓存；允许原请求后续正常、归属校验的原生快照加载。当前终态真正404仍按既有规则抑制重复自动GET，既有快照修订/认证/终态/ACK及第三方访问保护不变。精确 .534 两处独立基线红；118 Node、语法，PR完整CI/Smoke/Observer实际回归通过；真实单表/混合完整终态仍未通过。Server/Chrome Bridge/Worker Bundle 0.22.535，Agent 0.3.20/Python 0.7.4 保持。

- v0.22.534：自有 Web Chat completed 回执与正式正文可用性分开；owner GET 普通/压缩 SSE 采用现有同一 availability 判定，未提供正式正文时不序列化归档候选、不补写缺失 delivery.completed 证明；客户端无正文 recovery.terminal/replay.reset 仍等待原请求 GET，保留已收到的未确认正文。已有可用正式正文和已验证 journal 正常，原身份、授权、终态/ACK、游标与第三方访问门槛不变。精确 .533 服务端3失败2正例、客户端1失败；候选24定向FastAPI/SQLite和118 Node、语法、PR完整CI/Smoke/Observer通过；真实单表/混合完整终态仍未通过。Server/Chrome Bridge/Worker Bundle 0.22.534，Agent 0.3.20/Python 0.7.4 保持。

- v0.22.533：自有 Web Chat 原请求的明确未确认正文收到无正文的 delivery.completed 回放回执后，不再提前清除 provisionalRecoveryText；最终 GET 暂时不可用/无效时仍保留原 pending、收到的正文、游标、未确认展示和原请求恢复入口。合法 canonical delta 或最终正文仍正常清除；原根身份、终态/ACK、安全门不改变。精确 .532 新增回归失败，117 Node、语法、实际恢复控制器4场景及 PR CI/Smoke/Observer通过；真实混合完整终态仍未通过。Server/Chrome Bridge/Worker Bundle 0.22.533，Agent 0.3.20/Python 0.7.4 保持。

- v0.22.532：自有 Web Chat 同一明确 pending 未确认请求、相同显式非负整数游标（含0）且正文为严格已有前缀的会话历史合并，不再因工具元数据权重丢失已收到的较长正文；保留游标、pending、未确认 provenance、同请求及终态/ACK 门槛，不改变第三方访问。精确 .531 新回归失败；候选116 Node与语法，PR CI/Smoke/Observer通过，实际 CI 会话合并回归执行通过。真实混合完整终态仍未通过。Server/Chrome Bridge/Worker Bundle 0.22.532，Agent 0.3.20/Python 0.7.4 保持。

- v0.22.531：自有 Web Chat 原请求仍 pending、正文已明确标注 provisionalRecoveryText 且恢复读取失败时，仅以既有未确认只读预览呈现，保留正文、原 pending 和恢复按钮，不提供普通复制、未验证链接、独立引用或原生远程交互／播放。独立已 verified-final 的内容可正常呈现但不触发远程操作；正常生成、未标未确认与完成态不变。精确 .530 基线新增1项失败，114 Node、加强静态合约、语法检查、PR/main CI/Smoke/Observer 与真实三浏览器隔离 DOM 通过；真实混合完整终态仍未通过。Server/Chrome Bridge/Worker Bundle 0.22.531，Agent 0.3.20/Python 0.7.4 保持。

- v0.22.530：自有 Web Chat 客户端在收到合法 recovery.pending SSE 未确认检查点而随后同请求 GET 暂时不可用时保留已有明确未确认的严格前缀；只接受无终态游标、recovering、terminal=false、persistence_pending 及 partial flags 明确的有界文本，不前移游标、不附引用、不关闭原请求。正常完整正文替换和归属／ACK 不变。精确 .529 新增2项基线失败；113/113 Node、同 ID GET 无重派发合约、语法，PR/main CI/Smoke/Observer 全绿；真实混合完整终态仍未通过。Server/Chrome Bridge/Worker Bundle 0.22.530，Agent 0.3.20/Python 0.7.4 保持。

- v0.22.529：自有 Web Chat 失租约的 stalled journal 已持久化但原 telemetry 仍 running 时，普通/压缩 SSE 重连不得提前发终态及游标，压缩页读取后的并发写入也重新核对；接续原幂等落盘，失败保持非终态 pending，成功后正常回放。归属、正文、有界检查点、持久化条件与 ACK/完整终态保护不变。精确 .528 基线3失败16通过；19/19 FastAPI（含实际 SQLite）、111 Node、语法，PR/main CI/Smoke/Observer 全绿；真实混合终态仍未通过。Server/Chrome Bridge/Worker Bundle 0.22.529，Agent 0.3.20/Python 0.7.4 保持。

- v0.22.528：自有 Web Chat Broker 租约丢失后，GET/SSE stalled 协调结果及 pending SSE 保持已有有界检查点的明确未确认标记；GET rechecking_terminal 保留原检查点，空正文不可用。请求归属、持久化、状态、终态/ACK 门槛和重派发纪律不变。精确 .527 基线8失败8通过；16/16 FastAPI 路由、111 Node、语法、PR/main CI/Smoke/Observer 全绿；真实混合完整终态仍未通过。Server/Chrome Bridge/Worker Bundle 0.22.528，Agent 0.3.20/Python 0.7.4 保持。

- v0.22.527：自有 Web Chat Mode 1 活跃请求回放无法使用时，原 owner-scoped GET 轮询返回已经持久化的有界未确认正文检查点；仅非 journal 终态、状态保持 running/非终态，不增加请求、不改变授权、请求身份、游标、Worker、ACK 或完整终态门槛。精确 .526 基线2失败4通过；6定向Python、111Node、1客户端GET无重派发合约，PR/main完整CI、Smoke、Observer通过；真实混合终态仍待验收。Server/Chrome Bridge/Worker Bundle 0.22.527，Agent 0.3.20/Python 0.7.4 保持。

- v0.22.526：自有 Web Chat 空正文恢复不可用状态（not_found、request_mismatch、invalid_request）保留原有请求 ID、状态、游标及本地记录；未确认状态不视作完整终态，非法/缺失 ID、未知状态与空草稿仍不持久化。精确 .525 回归失败；111 Node、1 定向 Python、1 精确静态契约和语法检查，PR/main CI/Smoke/Observer 全绿。真实混合终态仍待独立验收。Server/Chrome Bridge/Worker Bundle 0.22.526，Agent 0.3.20/Python 0.7.4 不变。

## v0.22.525

- #1210/#1543：自有 Web Chat 恢复记录不可找到、身份不匹配或本地请求无效（not_found、request_mismatch、invalid_request）时，保留的未验证正文明确是未确认完整的只读预览，不暴露普通回复动作；不可确认原请求不发送原生交互/播放回调。已独立验证的本地原生内容正常显示及复制保持，原请求身份、状态、GET、404/403 判定及终态校验保持。
- 精确 .524 基线失败；111/111 Node、1/1 定向 Python、1/1 精确静态契约隔离、语法检查；PR/main CI/Smoke/Observer 全绿。实际 Chromium、Firefox、WebKit 隔离 DOM 在 PR/main 通过，不等同生产登录混合终态；未改第三方协议、访问限制、认证或 ACK。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.525；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.524

- #1210/#1541：自有 Web Chat 收到 completed_without_text（无可恢复正文）的终态回执时，若未实际渲染单独 verified-final 原生快照，保留的正文必须明确为未确认完整的只读预览，不暴露普通复制、分享、反馈、朗读和原生交互/播放。正文、状态、请求身份、恢复 GET、已有验证原生及正常完成保持。
- 精确 .523 旧渲染回归失败；111/111 Node、1/1 定向 Python、1/1 精确静态契约隔离、语法检查；PR/main CI/Smoke/Observer 全绿（PR 依赖下载超时正常重跑通过）。Chromium、Firefox、WebKit 隔离 DOM 已在 PR/main 真跑通过。未改变第三方访问、协议、认证、终态/ACK；真实混合完整终态仍待验收。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.524；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.523

- #1210/#1539：自有 Web Chat 超长公式 fallback 复用已有 Unicode 安全截断规则，保留 4096 UTF-16 上限、完整已接收字符前缀和诚实截断提示，不显示半个代理对。独立展示公式、内联公式和结构化 math 的完整边界/ASCII/正常 KaTeX 保持。
- 精确 .522 基线失败；候选 111/111 Node、1/1 定向 Python、语法检查，PR/main CI/Smoke/Observer 全绿（main OS 依赖下载超时，经正常失败项重跑通过）。#1538 已补 Chromium、Firefox、WebKit 的隔离 DOM 中断回复动作回归，PR/main 实跑通过。未改外部协议、网络、认证、终态/ACK；真实混合完整终态仍待验收。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.523；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.522

- #1210/#1536：自有 Web Chat 取消的未确认完整回复与 error/stalled 一致使用只读中断预览，不显示普通答复交互，provisional 本地渲染不提供交互回调；原状态、真实正文、已有恢复入口及正常完成显示不变。不扩大访问与终态门槛。
- 精确 .521 基线失败；110/110 Node、1/1 定向 Python、语法检查，PR/main CI/Smoke/Observer 全绿。旧静态来源契约已强化要求 cancelled，保留其它断言。真实混合完整终态仍待验收。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.522；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.521

- #1210/#1534：自有 Web Chat 已接收的独立只读中断文本预览保留真实开头缩进和行尾空白，仅省略投影自身生成的首尾分隔符。内部段落分隔、32,000 UTF-16 边界、空白-only 过滤、独立 Worker 预览保持。
- 精确 .520 基线失败；候选 109/109 Node、1/1 定向 Python、语法检查、PR/main CI/Smoke/Observer 通过。另有 #1533 独立 Chromium/Firefox/WebKit 组合 DOM 回归在 PR/main 实跑通过，不等同生产登录混合终态。未修改外部协议、认证或终态验证；真实混合完整终态仍待验收。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.521；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.520

- #1210/#1531：自有 Web Chat 本地会话缓存截断 assistant 正文时，保留已经收到的完整 UTF-16 前缀，不保存半个代理对。每条及全局预算、截断提示、完整字符与内存原文不变，覆盖大/极小剩余预算。
- 精确 .519 基线失败；候选 108/108 Node、1/1 定向 Python、语法检查、PR/main CI/Smoke/Observer 通过。未修改网络请求、权限、身份或终态验证；实际混合完整终态仍待验收。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.520；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.519

- #1210/#1529：自有 Web Chat Markdown 显示上限落在开头代码围栏当行时，保留已收到的字面围栏/语言标记，不生成空代码工具栏。覆盖反引号、波浪号、列表/续行、引用及语言标签；完整行边界与既有代码动作不变。
- 精确 .518 隔离回归基线失败；候选 107/107 Node、1/1 定向 Python、语法检查、PR/main CI/Smoke/Observer 通过。未修改网络请求、认证或终态验证；实际混合完整终态仍待验收。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.519；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.518

- #1210/#1527：自有 Web Chat Markdown 显示上限恰好切在裸 URL 中间时，保留已收到的字面前缀，不生成指向不同目的地的可点击链接；普通内容、完整行边界、同一行之前完整链接不变。段落、标题、列表和引用均覆盖。
- 精确 .517 隔离回归基线失败；候选 106/106 Node、1/1 定向 Python、语法检查、PR/main CI/Smoke/Observer 通过（main OS 依赖下载超时，经正常失败项重跑后通过）。不改变采集、网络请求、权限或终态验证；实际混合完整终态仍待验收。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.518；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.517

- #1210/#1525：自有 Web Chat 未完成正文两路独立只读预览的 32,000 UTF-16 显示上限不再切断成对字符；保留已接收合法前缀，完整边界和普通内容不变，不增加显示上限。
- 精确 .516 隔离回归基线失败；候选 105/105 Node、1/1 定向 Python UI regression、语法检查、PR/main CI/Smoke/Observer 通过。未改变网络请求、认证、采集或终态验证。真实混合完整终态仍未通过。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.517；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.516

- #1210/#1523：自有 Web Chat 已有的合法未完成正文预览，不再因可选清理过期或无效缓存记录的写入异常而消失；原 owner/scope/request/expiry 过滤、不同账号/请求及过期内容拒绝、正常清理均保持。
- 精确 .515 隔离回归基线失败；候选 104/104 Node、1/1 定向 Python UI regression、语法检查、PR/main CI/Smoke/Observer 通过。无新网络请求、认证或终态验证变化。真实混合完整终态仍未通过。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.516；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.515

- #1210/#1521：自有 Web Chat 未完成正文预览仅在当前标签页的缓存写入成功时确认已保存；写入拒绝时不误报成功或触发无效重绘，保留原 GET 重试入口和明确提示。原独立预览、消息身份与失败状态不变。
- 精确 .514 隔离回归基线失败；候选 103/103 Node、1/1 定向 Python UI regression、语法检查、PR/main CI/Smoke/Observer 通过。未改变网络请求、认证或终态/ACK。真实混合完整终态仍未通过。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.515；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.514

- #1210/#1519：自有 Web Chat 超长 Markdown 显示上限切在公式结束标记后的当行时，不将片段误呈现为完整公式；保留收到的字面片段和标记，正常单/多行 dollar/bracket 公式及真实行边界保留，原显示上限不变。
- 精确 .513 隔离回归基线失败，候选 102/102 Node、语法检查、PR/main CI/Smoke/Observer 通过。仅自有 UI 呈现，未改变采集、传输、权限或终态验证。真实混合完整终态仍未通过。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.514；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.513

- #1210/#1517：自有 Web Chat 超长 Markdown 显示上限处的截断分隔行不再建立表格，截断数据行保留实际字面片段而非补造空单元格；完整行和正常表格不变，原显示上限不变。
- 精确 .512 隔离回归基线失败，候选 101/101 Node、语法检查、PR/main CI/Smoke/Observer 通过。仅自有 UI 呈现，未改变采集、传输、权限或终态验证。真实混合完整终态仍未通过。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.513；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.512

- #1210/#1515：自有未完成正文只读表格预览要求实际未转义的行末分隔符；不把字面转义竖线当作闭合，歧义保持原始文本，明确表格及转义分隔行为保留。普通 Markdown 和已验证原生终态不变。
- 精确 .511 renderer 隔离回归基线失败，候选 100/100 Node、语法检查、PR/main CI/Smoke/Observer 通过。首轮非本次 diff 的语音 fixture 超时正常重跑通过，未改门禁。真实混合完整终态仍未通过。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.512；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.511

- #1210/#1513：自有 Web Chat 已有真实失败预览恢复后，未确认完整的回复不再显示普通答案赞同、不赞同、朗读；同一现有 interruptedUnverified 门下保留明确恢复、重试和本地预览控制，普通/已验证完成回答的操作保持不变。
- 精确 .510 专用测试会话实际显示故障，旧版隔离回归红，候选 99/99 Node、语法检查、PR/main CI/Smoke/Observer 通过。未改变认证、终态/ACK 或上游请求，真实混合完整终态仍未通过。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.511；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.510

- #1210/#1511：自有 Web Chat 手动读取已保存未完成正文，单次 owner-scoped GET 与响应体使用 10 秒截止；按钮及定时器正常释放，仅原会话/消息/请求身份且仍为失败状态可接受结果，已完成或恢复中的迟到内容不写入预览。原 GET 与归属、权限、终态/ACK 不变。
- 精确 .509 隔离回归基线失败，候选 98/98 Node、1/1 定向 Python、语法检查、PR/main CI/Smoke/Observer 通过；原有 fixture 补真实浏览器标准 abort/timer globals，不降低原断言。真实混合完整终态仍未通过。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.510；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.509

- #1210/#1509：自有 Web Chat 回答复制排除本地 delivery-state 状态徽标；当现有纯文本和清理后的可见内容为空时不写剪贴板、不误报成功，已有合法富内容和普通纯文本复制保留，原始 DOM/现有 URL 安全过滤不改。
- 精确 .508 隔离回归基线失败，候选 97/97 Node、语法检查、PR/main CI/Smoke/Observer 通过。真实浏览器 DOM 本地不可用，没有将合成回归冒充真实浏览器或真实模型验收，混合完整终态仍未通过。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.509；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.508

- #1210/#1507：自有 Web Chat 已存在的明确终态且合法请求身份的无正文回复，不再被整个会话的历史保留过滤器丢弃；原状态、身份、游标及空正文保持。未知状态、空草稿和无状态占位仍不进入历史，不推断终态或补正文。
- 精确 .507 隔离回归基线失败，候选 95/95 Node、语法检查、PR/main CI/Smoke/Observer 通过。未修改认证、终态/ACK、上游请求机制，真实混合完整终态仍未通过。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.508；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.507

- #1210/#1505：自有 Web Chat 刷新及会话合并仅在请求身份相符时融合两侧回复；两条 assistant 具有同一 message ID 但明确 request ID 冲突时，保留原服务器行，防止正文、状态或元数据混淆。相同请求及旧无 ID 记录保留现有行为。
- 精确 .506 隔离回归基线失败，候选 94/94 Node、语法检查、PR/main CI/Smoke/Observer 通过。未修改认证、终态/ACK、上游请求机制，真实混合完整终态仍未通过。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.507；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.506

- #1210/#1503：自有 Web Chat 回放 HTTP 成功但 reader 获取异常时，不再将原请求误判为 invalid_request。结束本次 GET，记为非终态 transport 问题，保留原有 owner-scoped snapshot GET；合法完成、无效响应保留 pending、不同请求身份拒绝。
- 精确 .505 真实 Node ReadableStream 隔离回归基线失败，候选 93/93 Node、语法检查、PR/main CI/Smoke/Observer 通过。未修改认证、终态/ACK、上游请求机制，真实混合完整终态仍未通过。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.506；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.505

- #1210/#1501：自有 Web Chat 空白失败、停滞、取消或无文本恢复回复不能误停止另一条正在朗读的消息；先确认可朗读正文，再切换语音，保留同消息停止及正常切换。
- 精确 .504 隔离回归基线失败；候选 92/92 Node、语法检查与 PR/main CI/Smoke/Observer 通过。未修改认证、终态、ACK 或上游请求机制，真实混合完整终态仍未通过。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.505；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.504

- #1210/#1499：自有 Web Chat 恢复回调只作用于仍属于原会话和消息集合的对象；已确认删除或已替换的目标不再写入、渲染或误报完成，正常活动会话导航不影响原回复，deferred sync gate 正常释放。不改身份、权限、终态或外部传输。
- 精确 .503 隔离回归基线失败；候选 91/91 Node、语法检查与 PR/main CI/Smoke/Observer 通过。没有真实会话删除或新外部模型请求，真实混合完整终态仍未通过。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.504；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.503

- #1210/#1497：自有 Web Chat 原有已验证 completed 终态且 response_text 为字符串时，直接恢复分支清理 live provisionalRecoveryText 标记，即使可选 UI observer 未执行；不改终态判据、身份、授权及安全门。
- 精确 .502 联合隔离回归基线失败；候选 90/90 Node、语法检查、PR/main CI/Smoke/Observer 通过，非终态原正文/标记/游标保留，准确引用隔离及去重。无新外部模型请求，真实混合完整终态仍未通过。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.503；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.502

- #1210/#1495：自有 Web Chat 晚到引用只允许原 assistant 对象或 message ID、request ID 双标识都精确一致的 assistant 替换对象，防止引用写入不同回复或非 assistant 行；原引用清洗、去重及身份、权限、终态门槛不变。
- .501 隔离基线回归失败；候选 89/89 Node、本地语法检查、PR/main CI/Smoke/Observer 通过。无新外部模型请求，真实混合完整终态仍未通过。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.502；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.501

- #1210/#1493：自有 Web Chat 原请求恢复读取非终态 invalid_response / recovery_failed 不再隐藏恢复入口，保留请求身份、已收到正文和游标，不重发用户消息。404、403、request_mismatch 保持现有行为，不修改身份、认证、终态或安全门。
- 精确 .500 控制器及实际 recoverPendingMessage 隔离回归基线红，候选 88/88 Node、PR CI/Smoke/Observer 通过。真实混合内容完整终态仍未通过。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.501；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.500

- #1210/#1491：自有 Web Chat 完成态 journal compaction reset 的终态返回保留已经合法提供的 references 数组，与其他恢复终态一致；UI 事件观察处理瞬态异常时仍可在最终回复恢复引用，非数组/缺失为空，不创造引用或改变身份、终态、安全门。
- 精确 .499 控制器与实际 recoverPendingMessage 隔离回归基线红，候选 87/87 Node、40/40 Python recovery（含原有 compaction/citation 服务端契约）、PR CI/Smoke/Observer 通过；真实混合完整终态仍未通过。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.500；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.499

- #1210/#1489：自有 Web Chat 恢复控制器拒绝 generic recovery.terminal / replay.reset 中不一致的终态与状态组合，不向 UI 交付该帧、不推进其游标；合法 running reset、明确失败终态及后续一致完成保留。原请求不重发，权限、终态与安全校验不变。
- 精确 .498 隔离回归基线失败，候选五组 Node 85/85、PR CI/Smoke/Observer 通过。生产真实混合内容完整终态仍未通过。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.499；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.498

- #1210/#1487：同一请求、同一有效 replay cursor、明确未确认的两个待恢复正文如果为严格前缀关系，保留较长已收到正文，而非由工具元数据权重选中较短正文；元数据仍合并，不改变终态、归属或安全门槛。
- 准确 .497 隔离回归失败，候选五组 Node 84/84、PR CI/Smoke/Observer 通过；实际混合内容完整终态仍未通过。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.498；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.497

- #1210/#1485：刷新及跨设备会话同步保留 exact pending/request-bound 未确认正文的显式 marker，服务端须已通过原 owner 检查；仅相同 requestId、正文、cursor 的 pending 快照可合并该标记，终态及不同身份、正文或游标不推断转移。
- 准确 .496 客户端恢复后正式 delta 错误拼接、merge 与服务端 normalize 三项新回归失败；候选五组 Node 82/82、Python 会话/恢复/journal 99/99、PR CI/Smoke/Observer 通过。正式流原替换/终态及鉴权规则不变，真实混合终态仍开放。
- .496 服务端和指定 Worker 实机更新成功，immutable renderer pull 有界超时后正常本地构建回退；新版本发布与实机验收待正常流程。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.497；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.496

- #1210/#1483：旧 journal 行无精确数字 UTF-16 offset 时，不再猜测追加未确认 delta。服务端每页一次有界 owner-scoped Worker 未确认快照，原事件 cursor 保留；客户端仅接受数字非负安全整数 offset，合法 offset、精确前缀、正式 delivery 与终态/归属校验不变。
- 准确 .495 客户端与 SSE endpoint 两个隔离回归红；候选五组 Node 80/80、Python 恢复/日志 57/57，PR CI、生产镜像 Smoke、Observer 成功。此为自有恢复修复，真实混合/代码完整终态仍未通过。
- .495 服务器及指定 Worker GHCR 实机更新已验；.496 正式发布及真实验收待正常流程。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.496；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.495

- #1210/#1481：自有 Web Chat 客户端未确认 SSE replay snapshot/reset 及 recovery polling 不能仅凭较长/等长正文覆盖已有前缀。只有与已经显示文本精确前缀一致的候选才增长；分歧证据仍留 owner-scoped journal，不推断补齐缺失文本。轮询接受的未确认增长明确标记 provisional，正式 delivery 替换而非拼接，completed 正式正文清除标记。
- 准确 .494 旧 consumeSseFrame 与 makeRecoveryController 两个合成回归红，候选 31/31 SSE及四组关联 Node 全过、PR CI/Smoke/Observer 成功。cursor、归属、权限、terminal 门与原生恢复协议不变。仅为自有客户端修复，不断言真实 U 前缀缺失必由此路径引起，也不宣称实际混合/代码原生完整终态通过。
- .494 真实 Server/指定 Worker .494、GHCR 镜像、既有 U 刷新后中断结构恢复与复制/分享隔离已核验；真实原生完整终态仍待验证。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.495；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.494

- #1210/#1479：.493 实机混合请求自然 error，刷新初期在 owner-scoped inert recovery projection 到达前普通 Markdown fallback 暂时呈现代码复制和引用链接。对非 pending、带 requestId、error/stalled 且没有成功渲染 verified-final 的 assistant，仅以明确未确认标签和逐字纯文本呈现部分正文，保留 tab checkpoint，不显示普通代码/消息复制、分享及独立引用链接；投影到达后仍按原结构显示。完成态、已验证原生终态、旧无 requestId 对话与普通重试保留。
- 准确 .493 旧 renderMessages + 真实 Markdown 回归红，候选五组本地 Node 测试通过，GitHub-hosted Chromium、Firefox、WebKit 延迟投影 fixture 3/3 成功，PR CI/Smoke/Observer 全绿；这是自有客户端的前后状态回归，不是模型服务完整终态，权限、归属、终态和恢复接口不变。
- .493 已验证 GHCR 不可变镜像真实部署和指定 Worker .493，真实混合 U 仅中断预览、表格/代码刷新后可恢复；当前仍未通过实际混合/代码完整终态。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.494；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.493

- #1210/#1477：自有原生渲染器的混合内容代码块复制，显式 BR 视觉换行此前没有进入剪贴板，导致代码行连接。现在准确保留每处 BR 为 LF，保留其他字面文本和空白，不推断块分隔、不改变权限、终态/归属/ACK 或中断预览禁用复制规则。
- 准确 .492 合成 mixed fixture 旧版复制丢失三处换行，候选 Node 全套通过，GitHub-hosted Chromium、Firefox、WebKit 三浏览器真实点击回调回归均通过；PR CI/Smoke/Observer 成功。此为自有客户端复制回归，不是外部模型代码/混合答复的真实终态验收，仍待实机。
- .492 已验证服务端与指定 Worker 更新、登录 Web Chat 纯文本终态和刷新；代码/混合原生完整终态仍未通过。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.493；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.492

- #1241/#1475：CI 的 APT OS 依赖安装仍默认两次 5m；仅第二次退出 124 且完成的 .deb 缓存净增至少 1 MiB，才允许最后一次同样有界的尝试。浏览器归档、其他退出/无进度、完整浏览器启动与 30m job 上限不变。不变更 APT 全局配置或锁。
- #1475 精确 PR 及主线完整 CI、8 个 Python 分片、Production Smoke 与 Observer 成功；候选本地 17/17。主线新 SHA 与不可变 .491 tag 不同，正常新增版本，不改写旧 tag/镜像。
- .491 实机 Server/指定 Worker 已更新；代码请求重复快照 153 个来源映射至 2 个有效快照，会话修订 162→6（与 .490 独立样本比较），中断预览刷新可恢复，但代码/混合原生终态仍未通过。此版本仅 CI 修复及版本契约，不宣称应用功能新修复。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.492；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.491

- #1210/#1220/#1473：.490 独立代码 R 实机重复产生212条 worker.snapshot（212个不同 source ID、仅两种 payload，各106次，交替且互非前缀），客户端多次无推进保存，测试主动停止后归档 stalled。仅对 owner、终态吸收门已通过的单个非推进 snapshot，在最近最多8个连续 snapshot 内完全相同 payload 再现时复用已有序号，记录新源事件别名，保持收件时间；新进展、新证据、非快照边界、真实终态与鉴权不变。
- 准确旧 journal 212次交替回归失败，候选仅保留两种不同快照并验证 source alias、真实新增进展、owner/终态负控；完整17项测试及 PR CI/Smoke/Observer通过。真实 .491 部署及验收待验证，不能将日志去重作为代码/混合终态已通过的证据。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.491；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.490

- #1210/#1220/#1471：同一会话对象、账户和存储范围、完整规范化保存 payload 未变化且原调度仍有效时，全局 autosave 不重复重置 timer/退避预算。真实编辑仍开启新预算，原显式重试逻辑保持；被替代或旧账户 timer 不再发起保存。服务端鉴权、CAS、终态与归属保护不变。
- .489 实机纯文本 O、真实更名与刷新、独立表格 P 原生终态及刷新均通过，PUT 409 分别3/4次，与此前不同样本相比有改善但仍未消除。原版十次无变化保存导致调度从1变11，新候选 45/45 会话、88/88 关联 Node、完整 PR CI/Smoke/Observer 成功；.490 实机待验，混合终态仍开放。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.490；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.489

- #1210/#1220/#1469：首次历史加载及增量拉取时，如果服务端 revision 有效，且除 updatedAt 外完整规范化可保存字段完全一致，采纳服务端活动时间，不因本地时钟偏新回写等值会话。真实编辑仍正常合并保存；所有身份、归属、CAS、受保护 turn 和终态门不变。
- .488 实机纯文本 M 终态及刷新通过（13 字），混合 N 终态未通过，原生中断结构保留。精确 PUT 409 分别 7/3 次；新窄回归旧版两项失败，候选会话测试 44/44、相关 Node 87/87，完整 PR CI、Smoke 与 Observer 通过，真实 .489 验收尚待验证。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.489；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.488

- #1210/#1220/#1467：.487 真实纯文本请求终态已确认，仍记录 11 次 409；回归证实首次活跃版本冲突后旧代码会不断重发同一个旧 revision。候选仅在同一活跃内存会话对象上暂缓 PUT，原流、语音或回放结束后继续原冲突及墓碑处理，选中另一会话不解除保护。未变更终态、鉴权、归属、CAS 或正文保存规则。
- 新增原版失败对照以及流/语音/回放、切换对话、墓碑终态回归；相关本地测试 85/85，PR 完整 CI 和生产镜像 Smoke 成功；真实 .488 部署验收仍待验证。混合终态保持开放。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.488；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.487

- #1210/#1465：真实 .486-I 首直接 v-message、UUID presence=true、eligible=false、rebound=false，未证明具体失败条件。仅允许准确 v-message 外层有界非负整型 c transport counter，所有原身份/单段 final assistant 内容/patch/归属及终态门禁不变。新的首 blocked_by 类别与 counter_present 布尔双层白名单，无 raw 记录；真实 c 是否存在仍待验证。
- #1210/#1465：Server 当前 expected_revision 严格匹配且 owner/file/受保护 turn/tombstone 等检查通过、非 plugin_start、规范化 persisted payload JSON 全等时，不写入、不增 revision/generation；真实编辑和 stale CAS/跨账号仍严格按旧规则。
- .486 I 28 秒 rejected-final、结构预览保留，真实 root 候选未命中；J 13 字终态及刷新通过，确切会话 PUT 409=12/200=6，故之前浏览器 no-op conflict 仍未完全消除。准确旧版等值 store 测试增 revision，窄修复 62 Python/Node、完整 CI/Smoke/Mode2/Observer 通过。Worker .486 自动恢复再次真实成功，完整 native 终态和新版真实验收未完成。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.487；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.486

- #1210/#1463：.485-G 真实第一内容 append 的 root_role=system、snapshot_before=1、fallback_before=0、无明确 seed/patch ID匹配，journal # 后续 snapshot 首空格。仅此前非 authoritative 的 system 文档遇到可明确识别的完整单段 assistant in_progress/final 明确 UUID、无歧义的 message/v.message envelope 才重建准确 patch root；匿名、错 ID、嵌套、reasoning/tool、多片段、其他根和既有 authoritative patch 不重建。原终态、流、归属、native coverage、ACK 门禁不变。
- #1210/#1463：首直接根类别、ID presence/eligible/rebound 布尔为可选有界诊断，bridge/Server 双层白名单，不记录原始 ID、内容或路径。准确旧版首字缺失回归红，窄候选通过；真实 upstream envelope 是否符合仍未验收。
- #1210/#1463：空闲会话准确同 owner/row 409，规范化合并后除服务器时间外所有 payload 字段完全一致时确认 server revision/time，不重复 PUT；实际不同编辑照常 PUT，异 row、脱离对象、活跃及身份切换不得误确认。
- .485 真机 H 13 字终态及刷新通过，精确会话日志多次 409 后成功；G 29 秒 rejected-final、结构预览保留。#1457 自动恢复实机触发成功，#1461 超 15 分钟逻辑等待真实通过。候选 51 Python/50 子测、42 同步、29 终态等 Node 及 CI/Smoke/Mode2/Observer 通过，新版实机仍待独立验证。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.486；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.485

- #1210/#1461：已有真实可见主正文时，通过原生 disclosure 区分标签页另存的未确认预览；空/较短主正文默认展开，完整保留原文、惰性展示，不判定内容等价或完成。
- #1210/#1461：当前流准确 terminal marker 的首个内容 patch 仅记录有界操作/路径类别、长度、seed 与准确 ID 是否匹配的布尔和 root role 类别；Server 再校验，拒绝旧流、非 marker、任意字段；不记录原始内容/指针/ID，不作为终态门禁。新已接受流清除旧证据。
- #1241/#1461：仅准确当前目标、v124/controller 归属、0 实际尝试且无任何调度记录的次级逻辑等待不触发物理升级超时。真实或不明确物理尝试、原 hold 与授权及同步终态门禁不变。读状态准确区分已报告物理完成、禁用主槽 Bridge 未核验、子槽最新绑定目标版，保留原未核验计数。
- .484 真登录 E 14 字原生终态/刷新成功；F 28 秒 AbortError、64 节点 rejected-final，保留 91 字但存在重复预览。实际 .484 Slot2 15:51:57 在持续在线、attempts=0 情况下被错误标记 stale-timeout 后立刻返回等待。准确旧版回归红；候选 50 Python、50 子测、Node、CI、Smoke、Mode2、Observer 通过。真实新版及完整富内容仍须验收。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.485；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.484

- #1210/#1458：仅显式关联同一消息身份的直接 assistant 文本增量保留首段前缀；匿名、身份不符、未知事件不得进入恢复。原有终态、流标识、ACK 与授权门禁不变。
- #1210/#1459：中断侧车结束后对准确 owner 归档执行一次有界恢复；实际 404 时保留已拥有惰性未完成预览，不启用原生操作，不覆盖新流或晋升最终性。
- #1241/#1457：现有排空升级期间，对准确次级 Slot 实例、扩展身份、Service Worker 缺失及启动失败证据执行一次可逆恢复；保留原状态，不重置凭据、浏览器配置或改变 Slot 授权。
- 集成候选全量 CI、Smoke、Observer 通过。生产 .483 实机纯文本终态成功，混合富内容 28 秒 AbortError、未完成预览仍存在，自动维护路径和完整富内容待真实复验。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.484；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.483

- #1220/#1241/#1455：同步状态版本契约使用当前服务端版本，保留实际 Worker 版本及历史调度回执。生产 .482 曾错误显示目标 .291。
- #1241/#1455：服务端维护排空去重标注未派发；同步器不再将其误作物理设备调度回执或消耗实际升级次数。仅在本次排队快照未被真实进度更新时恢复前态，保持未知回执 hold、真实 ACK、冷却与设备维护保护。旧未知回执不 retroactively 解除。
- 准确旧生产源回归失败，候选 23 项直接协调器/排空回归及 PR CI/Smoke 通过。指定 Worker .480 新版升级仍待验收；.482 真登录混合富内容请求 28 秒失败，刷新保留同一未完成正文，完整原生终态仍待修复。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.483；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.482

- #1210/#1452：Web Chat 普通 Markdown 字面转义修复，保留正常格式和代码负对照；本地 renderer 12/12、主线 CI/Smoke 通过，真实浏览器视觉验收待完成。
- #1241/#1453：Linux 安装依赖时对 apt/dpkg 锁使用原生 120 秒有界等待；保留失败退出，不杀进程或删除锁。实际旧升级退出 100；候选独立 shell 回归 3/3 与 PR CI/Smoke 通过，真实新版 Worker 安装尚待验收。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.482；Agent 0.3.20、Python package 0.7.4 保持。生产部署、实际升级、完整原生富内容终态与联合验收待独立验证。

## v0.22.481

- #1210/#1449：Web Chat owner replay GET 的本地 reader.cancel 清理不再阻塞已经解析的结果或后续 replay slot；仅终止本次 GET，释放 reader，捕获原取消拒绝。原始请求不重发、不新增重试、服务端或 Worker 操作，保持身份、认证、EOF、可信终态和 ACK 规则。
- #1210/#1450：.480 实机独立专用 owner 同一归档 stalled/id269，而正常事件重播 id269 为 generic delivery.error，partial28/fallback63 哈希不变。对已经 owner 核验的准确 archived stalled + generic journal error，仅普通 SSE 失败事件及 terminal replay.reset 投影 stalled，不重写 journal、不改 cursor、正文/预览或进行其他状态转换、完成晋升。
- 精确旧代码本地红（reader cleanup 2；归档 status 2），候选11项平台 Response/ReadableStream、嵌入原 recovery harness、16项 FastAPI/SQLite 目标含其它状态/非 owner 404 与原 journal 保持，并通过各自 CI/Smoke/Observer。真实生产同一 owner replay 及登录浏览器视觉仍须独立复验；完整原生可信终态仍未验收。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.481；Agent 0.3.20、Python package 0.7.4 保持。

## v0.22.480

- #1220/#1447：后台版本状态 GET 原3秒 deadline 覆盖正文读取完成，而非仅响应头；仅同源只读状态请求使用原有超时，读取 clone 后保持原 Response；显式 caller signal、非GET、其它 URL 和既有鉴权恢复不变，不改变更新器、Worker、重试或发布门禁。
- 准确 .479 原代码确定性 delayed-body 回归红、候选平台 Response/ReadableStream 中断与后续状态恢复、本地9项相关 pytest、完整候选 CI/Smoke/Observer 通过。真实 .479 管理连接恢复后正常登录、健康、状态读取及专用 Worker 就绪；未注入生产慢体，不宣称原生富内容最终性或登录浏览器验收通过。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.480；Agent 0.3.20、Python package 0.7.4 不变。

## v0.22.479

- #1210/#1445：Web Chat 在同一请求明确收到服务端生成 fallback 并以非成功流终态结束时，一次有界、同源、只读 owner 恢复查询；仅以同一已归档 error/stalled/cancelled 更新界面准确状态并恢复已有惰性未完成正文。用户、存储范围、消息成员、请求身份和非成功终态在读取前后核对；无集合、拒绝、断网、未知或 completed 保持已知失败，不重复发送、不重放、不新增远程操作。
- .478 实机确认 watchdog cancel 正常返回，物理窗口较服务端终态仅4.671秒关闭，上一版约753秒；真实 owner 归档 stalled，而 SSE fallback 不代表完整原生回复。准确旧客户端回归展示 error 与归档不一致；新原完整29项与准确候选CI/Smoke通过。真实登录浏览器、完整原生可信终态仍须独立验收。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.479；Agent 0.3.20、Python package 0.7.4、服务端鉴权、Worker、协议、不可变发布/回滚以及原生可信最终性/ACK门禁不变。

## v0.22.478

- #1210/#1443：现有正常 Worker exact cancel 在同一原请求活动租约仍有效时先行一次有界尝试，再重新检查请求身份与待终态状态并由原 Broker 发布错误。多个watchdog复用同一settled attempt，不在终态/释放后发送，不改变 Registry 的原Worker、原socket、活跃租约或终态拒绝规则、不新增远程动作。
- .477 实机 confirmed 初始timer pending/event-set/dispatch初始化及约159秒服务器idle终态、原生代码中断预览保持；但 cancel 在终态后被正确拒绝、物理窗口延迟。新增原 Registry 真实夹具验证活跃原socket取消、重连/终态仍拒绝及无后续替代状态取消。固定取消状态仅是发送结果，不是物理ACK；实际新请求仍须验收。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.478；Agent 0.3.20、Python package 0.7.4、认证、协议、不可变发布/回滚与可信正文终态/ACK规则不变。

## v0.22.477

- #1210/#1441：最终 v58 admission 直接构造请求状态，因此在实际匹配 request/client 的 chat.request 调度边界幂等补齐缺失的原四个 watchdog 与事件；正常历史 create 路径不重置已有进展、任务或身份。保留原 FIFO、活动/绝对时限和最终性保护。
- #1210/#1441：终态错误发布者在流式等待者释放服务端容量时不再被提前取消，保留既有精确 Worker/request cancel 的有界尝试；同 ID 已替换时不发送取消，原其它定时器释放和终态规则不变。发送返回并非物理回收 ACK，须实机确认。
- #1210/#1441：未验证原生中断预览保留局部阅读换行和键盘可访问性，不生成复制、Run 或独立引用外链；拒绝异常带动作、媒体或文件的中断快照，正常 live/verified-final 渲染与交互不变。
- .476 实机确认150秒idle guard及时收尾、旧中断原生预览跨版本一致，但实际物理窗口仍迟至原Worker绝对时限关闭。以上修复须新实际请求独立验证。Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.477；Agent 0.3.20、Python package 0.7.4、认证、协议、不可变发布/回滚、可信正文终态/ACK不变。

## v0.22.476

- #1210/#1439：已接受的非终态请求事件提供独立且有界的空闲 deadline 复核，复用既有150秒活动阈值和失败发布权威；与原 timer 共用一次故障认领，重新检查当前 request、终态和真实单调进展，保留新进展及已提交终态优先、原绝对租约、owner原生中断预览持久化。新增现有管理后台只读活动中的 timer/recheck 固定状态与启动 event-set 诊断，无任务异常原文。
- .475 真实独立代码块请求证明重复/交替活动去重生效，同时原 idle timer 未回收；真实绝对超时后 owner-only 原生中断预览首次恢复，正式正文和可信原生终态仍不完整。本版本补足独立 idle 守护故障，但实际新请求与跨版本中断恢复仍需复验。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.476；Agent 0.3.20、Python package 0.7.4、认证、协议、不可变发布/回滚和完整正文终态/ACK核验不变。

## v0.22.475

- #1210/#1437：请求 watchdog 以请求范围内最近128个固定长度摘要识别重复、交替或空正文快照；不因已观察过的候选重放续计活动，仍计入 Broker 实际接受的新正文增长。原活动时限、绝对时限、容量回收、身份及终态/ACK 验证保持不变。
- #1210/#1437：watchdog 中断时尽力保存已存在的同所有者原生快照；已归档、已终止且不在当前 Broker 的 Mode 1 stalled 请求可恢复独立的非最终、无媒体及无动作的安全预览。不会补造历史快照、将部分正文标为已完成或降低断言。
- #1436：为中断文字表格的惰性、字面及完整原文展示添加 Chromium、Firefox、WebKit Hosted 浏览器回归，覆盖桌面和移动宽度；不是实际登录的生产视觉验收。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.475；Agent 0.3.20、Python package 0.7.4、认证、协议、不可变发布及回滚门禁不变。实际部署、新请求中断恢复、原生终态和浏览器视觉验收仍须独立通过。

## v0.22.474

- #1210/#1434：仅对当前所有者、明确中断的未验证 Worker 正文提供独立安全文字表格预览；单一有界且明确列数的 Markdown 表格使用纯文字单元格，保留完整原文，非原生快照、不解析链接/媒体/动作、不补全缺失单元格、不宣称最终正文。其他内容仍为纯文本预览。
- #1210/#1220/#1433：Worker 同步只读状态区分当前准确目标和同一尝试的完成报告与经验证的同步完成；新状态仍记为未核实、不改变命令、调度、终态或旧结果保护。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.474；Agent、Python package、认证、协议和不可变发布/回滚门禁不变。真实 Web Chat 原生终态和浏览器视觉验收仍须独立通过。

## v0.22.473

- #1210/#1431：中断恢复使用独立、所有者范围内的非最终安全投影，避免与原生实时缓存同 revision 的净化树冲突或继承旧媒体/文件 envelope；保持正常 revision、终态、身份、交互及授权验证，不接受旧/已验证终态回退。
- #1430：CI Playwright 依赖阶段默认跳过不需要的本地化包描述索引，不改软件源、签名、安装校验、三引擎启动、八分片或正式发布门禁。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.473；Agent、Python package、认证、协议和不可变发布/回滚门禁不变。真实终态、视觉一致性与部署验收仍须独立验证。

## v0.22.472

- #1241/#1428：OCI 镜像版本元数据从准确运行时版本契约取得；本地构建与发布使用相同版本，缺失/无效版本拒绝构建，保留不可变 SHA、原 CI/Smoke、回滚及镜像安全验证。#1427 补充中断预览真实注册/owner 隔离、非最终及安全响应边界回归。
- #1210：承接已合并 #1426，失败请求原生富内容中断预览持久化及刷新恢复；预览保持请求所有者范围、只读、非最终、无媒体与交互动作，不降低完整正文/终态/授权验证条件。
- Server、Chrome Bridge、Worker Bundle/manifest 统一 0.22.472；Agent、Python package、认证、协议和正式发布/回滚门禁不变。实际生产发布、更新与真实请求验收待完成。

## v0.22.471

- #1210：修复 ChatGPT 在请求终止/中断后缺少可用原生消息 ID 时的正文恢复。仅接受当前请求新出现的用户/助手角色边界、准确助手响应容器、请求期间新出现的回复工具栏，以及同一 SSE 流文本交叉验证；支持严格白名单校验的 KaTeX/MathML 行内与块级公式、嵌套列表和短纯文本回复。结构异常、来源不匹配、缺少新回复工具栏或正文不完整时继续 fail-closed。
- Linux Worker：已认证的设备总控 Agent 通过 `/api/workers/connect` 重新建立总控 WebSocket 时，现有 `WorkerAuthorizations.schedule()` 会恢复持久化待授权任务；`provision()` 调用 `prepare()` 重新核对设备安装记录并同步状态。沿用设备锁、幂等任务合并、实时状态复核和 Agent 版本门禁。Python package `0.7.4`、Agent、认证协议和更新回滚流程不变。


## v0.22.470

- Server runtime, Chrome Bridge and Worker Bundle are aligned at `0.22.470`; the Python package remains `0.7.4`.
- Web Chat interrupted-stream recovery now supports bounded, visible ordered/unordered nested-list DOM. It compares nesting depth, marker kind/numbering, item order and exact item text against the same SSE response.
- Hidden nodes, links, orphan list items, unsupported wrappers/inline semantics and source/DOM mismatches remain fail-closed. Clean EOF, native ACK and final-capture requirements are unchanged.
- CI runs `tests/native_compact_structured_abort_v291.mjs` and enforces the runtime feature contract.

## v0.22.469

- #1210：本地 Markdown 回退视图修复有序列表零起始、右括号标记、空行间兼容同级列表被拆开重置编号、不同标记被错误合并。统一块识别与列表解析使用同一 marker，保持普通段落、嵌套及列表围栏字面内容的现有边界，不新增 HTML、URL、媒体、权限、原生捕获或请求终态能力。准确旧源4组红、候选4组及全部8个 Node DOM harness 通过，未冒充真实 Worker 原生混合验收。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.469；Agent、Python package、认证、协议、回滚、正式门禁不变。

## v0.22.467

- #1210：本地只读 Markdown 回退视图修复列表项首行标记后的代码围栏。实际旧渲染器把此常规 Markdown 当行内文本，错失代码框与字面缩进；复用原列表围栏边界、语言显示、字面内容、截断及复制提示规则，保留同级/外部块及嵌套有序列表，不改任何 URL、媒体、交互、授权、原生捕获和请求终态规则。直接原源码 3 组失败，候选 3 组及完整 8 个 Node DOM harness 全通过；此为本地 Markdown 回退代码验证，非真实新 Worker 原生富内容验收。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.467；Agent、Python package、认证、协议、回滚、正式门禁不变。

## v0.22.466

- #1220/#1241：已有 GitHub REST fallback 若缺少可选提交摘要会失败，而无效 SHA 可能被当成功，远端 html_url 直接用于结果。仅接受已有40位小写十六进制主线 commit，依据准确 SHA 构造同仓库固定链接；可选摘要缺失按默认提示、第一行限制240字符，无准确 SHA 必须如实 unavailable。保留 Smart HTTP/REST URL、超时、缓存/取消、权限和正式更新 gate，不改凭据和网络。直接实际函数 REST 4项旧红候选绿，原单飞/TTL/取消4项回归仍绿，无生产异常注入。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.466；Agent 0.3.20、Python package 0.7.4、认证、协议、回滚、正式门禁不变。

## v0.22.465

- #1210/#1220：Termix已核实旧物理完成文件仍为 .428，后续 .429 设备结果无法精确关联；原 Agent 仅有连接异常 journal，没有固定 upgrade command received/result-ready/result-send-returned 的关联诊断。新增仅限已有 upgrade_worker 请求的三条有界 journal 证据，严格 cmd_32hex 与现有 transient unit 格式、固定类别，不记录参数/任意错误文本/凭据/响应正文；明确只是物理Agent调度/发送返回证据，不是物理更新终态或服务端ACK。诊断输出失败不改变原命令/结果路径，不添加命令、授权、调度、重试或解除保护。直接准确源函数/调用顺序4项旧缺失红、候选4绿，未在实际Worker部署，不补造历史证据。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.465；Agent 0.3.20、Python package 0.7.4、认证、协议、回滚、正式门禁不变。

## v0.22.464

- #1220：实际 .462 切换期间曾出现短暂 HTTP502 后健康恢复。后台登录原源码在只读会话确认遇到单次代理 502/503/504 时立即显示失败，即使登录 POST 已经成功。仅对固定只读会话 GET 在同一代次内延迟300ms自动重查一次，仍逐次校对 authenticated/role/准确账号；不重放登录 POST、401/403、网络/超时或旧代次，不绕过身份授权，不新增接口。实际原始启动脚本5场景旧红、2个既有拒绝边界旧绿，候选7组全绿；真实浏览器会话恢复尚待验收，不故意制造生产中断。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.464；Agent 0.3.20、Python package 0.7.4、认证、协议、回滚、正式门禁不变。

## v0.22.463

- #1210：保留标准惰性删除/划线标记 del/s 的原生行内语义。旧捕获将两标签降级为 div、服务端/原生客户端拒绝；新增两标签至现有白名单及行内文本流规则，正文、嵌套强调与顺序保留、响应宽度不固定回放。不新增属性（cite/datetime未采集）、交互、URL、脚本、媒体、权限或终态能力。实际源码旧 capture/renderer/Python validator 三红，候选全 native DOM/renderer harness 与真实 Python validator 正/负通过；尚待实际新版 Worker 富内容验收。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.463；Agent 0.3.20、Python package 0.7.4、认证、协议、回滚、正式门禁不变。

## v0.22.462

- #1220：真实 .461 空闲生产登录53ms、首次版本概览9.097s、随后的同接口41ms；固定 GitHub 检查冷缓存路径存在并发重复读取且 TTL 从请求开始计算。每应用单飞锁在原60秒缓存过期时仅执行一个既有远端查验（成功和明确失败均复用、取消释放且不缓存未完成证据），TTL 从完成开始；保留既有 Smart HTTP/REST fallback、8秒超时、认证和更新门禁、无新增网络目标。后台打开“版本更新”同时读取本地任务状态，不再等远端概览完成才显示，既有 epoch 失效保护保留。准确旧 Python 4场景红、候选全绿（直接实际函数并发夹具），旧 UI 一项红、候选6组 Node 源码回归绿；实机冷并发压测不在生产执行。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.462；Agent 0.3.20、Python package 0.7.4、认证、协议、回滚、正式门禁不变。

## v0.22.461

- #1220/#1241：后台更新启动按钮在 POST 未返回及刷新未完成时可重复提交，旧 idle 状态还可提前解除控件禁用。新增仅限本次 UI 更新启动的 single-flight 锁，启动/缓存/Engine 选项同步禁用；旧状态不解除本次 pending，已接受但刷新缺失继续等待实际状态，拒绝后保留选择且可正常重试。没有新增 API、权限、全局默认、主机动作或绕过更新器保护。准确 .460 源4个场景旧红、候选全5组 Node 状态/回滚/epoch/路径/并发回归通过，生产点击验收待发布。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.461；Agent 0.3.20、Python package 0.7.4、认证、协议、回滚、正式门禁不变。

## v0.22.460

- #1241：真实 .458 单次 Engine 字节进度路径首次实现 GHCR 双正式不可变镜像实机直拉及部署；管理员网页原只传 use_build_cache，新增可选本次 Engine 字节进度复选（默认不选、成功提交后复位、无缓存/运行中/未安装时禁用）及分别展示请求方式、已准备与已实际部署镜像来源。沿用固定已支持后端接口及原有校验、权限、回退、超时/回滚，不改全局默认；仅由真实状态字段展示 ghcr-verified，不因勾选或准备就声称部署。准确旧版3组 Node失败、候选及原有状态/竞态回归通过。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.460；Agent 0.3.20、Python package 0.7.4、认证、协议、回滚、正式门禁不变。

## v0.22.459

- #1210：原生富内容保留 H5/H6 标题语义，先前捕获会降级 div、服务端和原生 renderer 不接受。只新增两个惰性 HTML 语义标签到现有边界的 allowlist，并加入本地文本流和字号规则；不引入新属性、执行、来源、媒体、交互、权限或终态能力。准确 .458 旧捕获/服务端/renderer 三项失败，候选全 native renderer、全本地 capture DOM harness 与实际 Python validator 通过，明确尚未在实际新版 Worker 验收。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.459；Agent 0.3.20、Python package 0.7.4、认证、协议、回滚、正式门禁不变。

## v0.22.458

- #1241：主线 .457 下载诊断新增后候选 CI 捕获 CLI 输出块尾部半行与诊断拼接（实际15/16）；按每个原始 fragment 先输出并保持换行边界，再写真正接受里程碑的独立诊断行，超时前半行补换行但不算进度。两项确定旧红候选绿、直接真实子进程含全部51项回归通过；原有240s idle/900s硬期限、限频、验证与回滚不变。
- #1210：真实生产原生 renderer 的 C 语言标签误归为 C++ 独立修复。明确 C 与 C++ 的语言规范及 C lexer；仅当 #include 导致模糊 C++ 推断且无明确 C++ 语法时保留实际捕获 C 标签，冲突的独立 C 标记仍留在正文，不吞掉；保持源文本、代码卡、控制与终态门禁。真实 .456 `/chat` 加载 native renderer 精确旧 blob，四项确切旧版红、候选完整 native DOM/UI 交互、SVG、Dialog 等 harness 实际通过。新 Worker 生成验收仍未完成。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.458；Agent 0.3.20、Python package 0.7.4、认证、协议、回滚、正式门禁不变。

## v0.22.457

- #1241：真实 .455 GHCR renderer pull 两个新层完成后在总用时456.0s触发240s idle deadline；追加已接受的 CLI 层里程碑/Engine进度时间、idle预算、绝对剩余预算及超时累计事件、最后进度时刻的有界脱敏诊断。CLI最多先记录16条、其后及Engine按30s限频，未接受/重复/回退/半行不记作进度、不续期；240s idle/900s绝对预算、身份验证、正式镜像/本地缓存回退与健康回滚保留。四项准确源旧失败及候选全部49项本地真实子进程/验证 fixture 通过，正式门禁仍需运行。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.457；Agent 0.3.20、Python package 0.7.4、认证、协议、回滚、正式门禁不变。

## v0.22.456

- #1210：Web Chat Markdown 补齐 Setext 标题（含多行）、最多三空格的 ATX 标题和尾部闭合井号、含空格分隔线；保持列表/引用/表格/字面围栏优先顺序，截断半行不得伪装成完整标题下划线或分隔线。准确 .455 源码五组 Node 旧版失败、候选全部通过，七组既有 DOM/XSS 与富内容全通过；安全 DOM、来源/媒体、权限和请求终态门禁不变。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.456；Agent 0.3.20、Python package 0.7.4、认证、协议、回滚、正式门禁不变。

## v0.22.455

- #1210：Web Chat 显式 Markdown 链接目标支持有界两层平衡圆括号，避免有效 URL 被提前截断、余字符误落正文；普通裸链接、URL 长度/协议/凭据校验、同源图片授权和 DOM 安全规则不变。准确 .454 Node 三组旧版失败、候选通过，长预览边界及全部既有六组富内容/DOM/XSS回归通过；不涉及 Worker 原生终态。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.455；Agent 0.3.20、Python package 0.7.4、认证、协议、回滚、正式门禁不变。

## v0.22.454

- #1210：Web Chat Markdown 列表内的围栏代码按真实列表内容缩进识别并保留代码相对缩进、字面链接/HTML/列表符号和不同围栏；从下一列表项或外层块安全退出，沿用原预览预算和部分复制提示，普通列表及嵌套引用不变。准确 .453 源码四项 Node 旧版失败、候选通过及全部既有 DOM/XSS/富内容 harness 通过；不扩大媒体、权限或请求终态门禁。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.454；Agent 0.3.20、Python package 0.7.4、认证、协议、回滚、正式门禁不变。

## v0.22.453

- #1210：Web Chat 安全 Markdown renderer 保留引用块内的标题、多个段落、表格、代码块及嵌套结构；每层只剥离一个引用标记，沿用同一安全 DOM 渲染规则及字面代码，引用深度仍上限8、预览总预算与代码截断/复制提示不变。准确 .452 源码三项 Node 旧版失败、候选四组通过，全部既有 DOM/XSS、行内代码、围栏及强调回归通过；不扩大来源、授权、终态或执行范围。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.453；Agent 0.3.20、Python package 0.7.4、认证、协议、回滚、正式门禁不变。

## v0.22.452

- #1210：Web Chat 安全 Markdown renderer 增加精确组合强调（三重星号）和具有 Unicode 词边界的单/双/三重下划线强调；用 DOM strong/em 表达，保留中英文词内下划线、反斜杠文字、代码和字面 HTML，不放宽 URL、媒体、请求终态或执行门禁。准确生产 .450 renderer 三项独立 Node 旧版失败、候选通过，四组候选测试及完整既有富块/XSS、行内代码、代码标签、混合围栏回归通过。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.452；Agent 0.3.20、Python package 0.7.4、认证、协议、回滚、正式门禁不变。

## v0.22.451

- #1220/#1241：后台更新总览完成远端等待后先采样真实更新状态，再读部署/运行标记，避免成功状态混入旧部署记录。主机实际先写部署再写成功，仍真实报告持久版本漂移，不代填目标 SHA、不改变授权、更新流程、请求队列或回滚。准确生产 .448 切换期间观察到短暂混代；本地 FastAPI 两项准确旧版竞争红、候选绿，真实持续漂移对照和既有授权、固定请求、重复更新拒绝测试通过。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.451；Agent 0.3.20、Python package 0.7.4、认证、协议、回滚、正式门禁不变。

## v0.22.450

- #1210：Web Chat 安全渲染支持波浪号代码围栏，与反引号围栏区分；闭合须同种 marker、宽度不少于开头且无语言后缀；内部链接、HTML、不同 marker 均为字面代码，正常标签、复制与长代码截断提示保留。准确生产 .448 renderer 三项独立旧版失败、候选通过，正常反引号及混合 marker 对照、完整既有 DOM/XSS/多反引号/C 标签回归与语法通过。仅展示层，不扩大来源、媒体授权、Worker 执行或请求终态判断；原生实机业务仍待验收。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.450；Agent 0.3.20、Python package 0.7.4、认证、协议、回滚、正式门禁不变。

## v0.22.449

- #1241：正式公开 Release manifest 直连超时后，在原30秒总预算内尝试固定 GitHub REST API release asset 路径；严格验证 tag、目标 SHA、非草稿/预发布、唯一 images.json、uploaded 状态、固定 asset URL、大小及 SHA256，HTTPS 跳转仅限实证 GitHub release-assets 域名，不使用认证凭据，并沿用现有 manifest/镜像摘要及 OCI 身份验证。证据错误 fail closed，API 传输不可用时仅按原剩余预算重试直连。真实生产宿主机已对 .447 公开 API 在约2秒取得同 SHA256/667字节，三项准确旧版测试失败、13个 shell 与14个 helper 有界回归通过。原生产健康/回滚/本地构建 fallback、安全约束不变，冷拉取仍需实际验收。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.449；Agent 0.3.20、Python package 0.7.4、认证与协议不变。正常 CI、Smoke、正式不可变发布和生产预检不变。

## v0.22.448

- #1210：Web Chat 安全渲染保留成对多反引号行内代码及内部字面反引号，匹配相同长度（最多32）、对称单个空格为正常 Markdown 语法，未匹配保留原文本；C 与 C++ 语言标签分开。准确生产旧 renderer 四项独立测试失败，候选通过、已有完整 DOM/XSS/引用/数学/列表回归及语法通过。不修改 URL 安全、媒体授权、请求终态、Worker 执行或原生数据来源，实际新 Worker 原生富内容验收仍待完成。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.448；Agent 0.3.20、Python package 0.7.4 和协议不变，正常 CI/真实 Smoke、正式不可变发布及生产预检不变。

## v0.22.447

- #1210/#1220：在已有管理员 Worker 与设备诊断 ZIP 中同时导出只读 server control-plane 调度证据 JSON；沿用已验证回执投影、目标/尝试绑定，严格投影状态/阶段/百分比/时间，不导出消息、历史正文、凭据或任意字段，明确证据仅服务端记录而非物理终态。对准确旧版3项测试失败，候选通过，包括真实 FastAPI 本地 ZIP 路由 fixture、管理员拒绝未认证、两路径原命令序列不变及既有脱敏回归。当前旧物理任务无新回执，保持原保护。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.447；Agent 0.3.20、Python package 0.7.4、协议、认证及正常正式发布/生产预检不变。

## v0.22.446

- #1210/#1220：固定范围 Linux Worker 诊断 helper 增加本地上一次升级回执的严格字段、日志/共享锁文件元数据及现有升级 unit 样本，明确样本并非历史终态、旧回执不与新尝试自动关联。拒绝符号链接/非普通文件/过大或无效记录，不导出配置、升级自由文本、日志正文或扩大命令/权限；既有管理员诊断 ZIP 增加独立 evidence 日志。准确 VM-0-14 现网旧 helper blob 与 .445 原源码一致且无 upgrade state marker，两个本地旧失败候选通过、实际受限输入及 bash 语法通过；Worker 安装新 helper 后才可真实导出验证。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.446；Agent 0.3.20、Python package 0.7.4 及协议保持。旧升级未知结果保护、正式门禁与生产预检不变。

## v0.22.445

- #1210/#1220：Worker 自动升级调度回执保留严格验证的命令 ID、瞬态 unit、准确目标提交、尝试次数及受理时间，并在已有管理员同步状态明确标记仅控制面受理，不能推断物理开始或退出；旧记录不可补造，已存在 unit 未知、格式错误及过期尝试不混淆；保留旧升级未知结果保护、授权、命令、重试与状态机不变。四项精确旧版失败及19项本地真实协调器/持久化 store 测试函数通过（传输 fixture）；真实 .429 历史终态仍未核实。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.445；Agent 0.3.20、Python package 0.7.4 和协议不变。正常完整 CI、正式发布及生产前置条件不变。

## v0.22.444

- #1220：更新状态只读轮询绑定页内现有读取代次，离开、重新进入或启动较新总览读取后，较旧轮询成功与失败不得改写当前进度或重连提示；新鲜轮询与终态刷新保留。四项准确 .443 旧版竞争复现、候选通过，当前错误及既有状态显示回归保持通过。只改后台显示读取，无生产故障注入或更新执行、授权、回滚及健康门禁变动。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.444；Agent 0.3.20、Python package 0.7.4 和协议不变。完整 CI、真实 Smoke、正式不可变发布及生产预检不变。

## v0.22.443

- #1220：管理后台版本总览读取加入请求代次，较旧成功/失败结果不得覆盖较新的刷新，离开版本页的未完成读取不得再绘制。保持最新一次实际失败可见，手动刷新、正常更新和所有授权、执行、回滚、健康校验不变。三项精确 .442 旧版顺序竞争复现失败、候选通过，既有状态真实性回归和当前错误对照通过；本轮未在生产人为制造网络故障。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.443；Agent 0.3.20、Python package 0.7.4 和功能协议不变。完整正常 CI/Smoke/Guard、正式不可变发布及生产预检不变。

## v0.22.442

- #1220 / #1241：管理后台版本更新页面保留真实运行代码与部署记录差异警告、显示两者 SHA，远端检查失败不覆盖该警告；没有触发回滚不再无证据地声称生产容器未变更。成功、运行及失败状态使用准确表述。准确生产 .441 的状态与静态资源已核实，本地五项独立旧版复现、候选通过，checks-only/一致及回滚真实成功失败对照通过；仅视图层，不修改更新器执行、认证、正式健康检查、回滚或 Worker 协议。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.442；Agent 0.3.20、Python package 0.7.4 和功能协议不变。正常 CI/Smoke/Guard、不可变发布与生产预检不变。

## v0.22.441

- #1210：同一富引用标记中缺失或无效来源显式提示部分来源不可用，保留成功验证的来源及其编号，重复同 ID 只显示一次，全部缺失沿用原提示。三个确定旧版缺陷独立复现、候选通过，两项正常对照和完整 DOM harness 通过。不改变 URL 安全校验、来源元数据、正式终态或请求传输，真实 Worker 原生生成仍待验收。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.441；Agent 0.3.20、Python package 0.7.4 和功能协议不变。正常 CI/Smoke/Guard 门禁、正式不可变发布、生产预检、回滚以及旧设备未知结果保护不变。

## v0.22.440

- #1210 / PR #1386：富引用块实际提供的 ID 与 URL 必须精确匹配同一已验证来源，冲突使用既有未验证呈现，不扩大 URL 校验或改变正式正文、认证及原生终态。五个精确旧版来源冲突复现、候选通过，三项正常对照及完整既有安全 DOM harness 通过；真实混合生成仍待验收。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.440；Agent 0.3.20、Python package 0.7.4 和功能协议不变。生产更新保留正常预检、回滚及旧设备未知结果保护。

## v0.22.439

- #1210 / PR #1384：裸链接的句末中/英文标点与不配对外层右括号留在正文，平衡的 URL 括号、内部查询标点及显式 Markdown 链接保持不变。三个确定的旧版 href 错误复现、候选通过，三个正常对照与原有安全 DOM harness 通过；不改变原 URL 安全校验、正式正文、认证、请求终态或业务协议。真实混合富内容仍待验收。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.439；Agent 0.3.20、Python package 0.7.4 和功能协议不变。正常生产更新继续保留既有预检、回滚及旧设备未知结果保护。

## v0.22.438

- #1210 / PR #1382：已识别的 Markdown 加粗、斜体、删除线容器内部保留既有支持的行内代码、链接、加粗及公式，以最多4层的同一安全 DOM 渲染处理内容、超深字面回退。四项精确生产旧版复现、候选通过；既有安全 harness、非安全 URL 拒绝和代码字面对照通过。不改变正式正文、媒体/URL 校验、原生终态或业务协议，真实混合生成仍待验收。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.438；Agent 0.3.20、Python package 0.7.4 和功能协议不变。正式发布后按既有生产预检及旧设备未知结果保护执行。

## v0.22.437

- #1210 / PR #1380：表格后的含竖线引用、无序/有序列表、两类展示公式及围栏代码保持独立 Markdown 块，不作为表格数据行吞掉正文。六个固定输入分别对准确生产旧版复现、候选通过，合法表格行对照与原有 DOM harness 通过；不改变正式正文、认证、Worker 或请求终态，真实混合生成仍待验收。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.437；Agent 0.3.20、Python package 0.7.4 和功能协议不变。正式发布后执行既有生产预检及旧设备未知结果保护。

## v0.22.436

- #1210 / PR #1378：独立 Markdown 视图的普通围栏与独立语言标签路径共享原有 120,000 UTF-16 预览预算和合法 Unicode 代理对安全边界，只有完整行的闭合 fence 才证明代码完整，截断只复制可见部分；单行展示式不吞掉尾部普通正文。4 组基线失败及完整闭合对照，候选 5 组和原有 DOM harness 通过；不改变正式正文、认证、原生最终性、传输及业务协议，真实混合内容仍待验收。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.436；Agent 0.3.20、Python package 0.7.4 和功能协议不变。正式发布后依照原生产检查与旧结果保护。

## v0.22.435

- #1210 / PR #1376：本地 rich code 预览保持 120,000 UTF-16 单元的上限，超限明确告知仅显示及复制部分，剪贴板精确等于可见代码，避免拆分合法 Unicode 代理对；恰好上限不警告。固定输入的既有安全 DOM harness 基线失败、候选通过，不更改正式请求正文、原生终态、认证或传输；真实长代码和混合富内容仍需独立验收。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.435；Agent 0.3.20、Python package 0.7.4 和功能协议不变。正式发布后按既有生产前置检查及旧结果保护执行。

## v0.22.434

- #1210 / PR #1374：Web Chat Markdown 本地视图补齐 H5/H6 标题、段落/紧邻表格边界及样式。固定输入的既有安全 DOM harness 基线失败、候选通过；不改变原生快照最终性、认证、传输或 Worker 功能。真实混合富内容仍需验收。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.434；Agent 0.3.20、Python package 0.7.4 和功能协议不变。生产升级前检查正式发布、回滚与旧 Worker 未知终态保护。

## v0.22.433

- #1210：HTTP 408 恢复查询超时纳入现有同 request_id GET 有界重试，只重试查询、不重发消息，保持截止时间、认证失败和取消 POST 行为。PR #1372 合并，标准 Response 控制样本新 3 项回归通过。
- #1210/#1220/#1241：先前设备升级未知终态与新 Server 目标隔离。服务端 stale-timeout 不是设备实际完成证据；有旧目标已派发但超时失败的确切记录时，将关联的同一主机槽位保留为待人工核实，保留旧回执、不自动派发新升级，其他主机不受影响。真实 .429 状态主 Worker 2% stale-timeout、两逻辑槽等待；隔离协调器控制样本旧逻辑发生新派发，候选不派发、不重写旧证据。此保护不声称物理终态恢复。
- Server runtime、Chrome Bridge、Worker Bundle/manifest 统一 0.22.433；Agent 0.3.20、Python package 0.7.4 和功能协议不变。正式版本与生产部署、设备及富内容验收均单独记录。

## v0.22.432

- #1210：Web Chat 请求恢复读取 HTTP 200 响应正文时遇到传输 TypeError，在既有恢复总时限内继续有界 GET 重试，不重复发送用户消息；保留 AbortError、非法 JSON、身份不匹配及认证失败原有终止语义。PR #1370 已合并且主线 CI、生产镜像 Smoke 通过；真实生产中断与混合富内容尚需验收。
- Server runtime、Chrome Bridge 与 Worker Bundle/manifest 对齐 0.22.432；Python package 0.7.4、Linux Worker Agent 0.3.20 与各功能协议版本不变。生产 Worker 旧升级终态未核实，不自动重新派发或部署。

## v0.22.431

- #1210 Worker updater 日志初始化/临时安装器创建失败的已知本地失败路径，在尚未下载或安装前沿用既有report机制报告真实 failed/starting并非零退出；保持原锁、正常进度、授权、网络/超时/回退及未知结果保护。实际 Bash function 合成红绿回归通过，未证明 .429 真实设备升级终态丢失的根因。
- #1220 同机逻辑等待新增只读分项计数及固定leader证据枚举；旧scheduled和原attention-required策略保持，区别真实进度、已验证leader完成待child证据、主机身份未证实、server stale-timeout但物理结果未知。不改变调度、状态栏原兼容计数、承诺或未知结果不重放。实际组合协调器合成回归：stale leader failed1、children waiting2/unknown2，existing scheduled2、no nonwaiter scheduled、零新派发，children记录不变。
- Server runtime、Chrome Bridge、Worker Bundle / manifest 同步升级至0.22.431；Linux Worker Agent 0.3.20、Python package 0.7.4、Realtime Voice 协议不变。生产.429当前实体旧Worker升级结果未知，不因正式版可用而强行重复派发或绕过预检。

## v0.22.430

- #1220 后台文本模型任务 v147 的两个只读接口仅在已有授权、活动且可见的页面读取；合并重复轮询，离开/会话变更取消旧读并隔离 epoch，显式写后刷新只排一个新读，避免旧数据覆盖新状态，失败时取消同批另一读。写操作、原API超时/授权及v146独立选择器轮询保持不变。实际源码合成验证，不声称已定位生产CPU根因。
- #1210/#1220 .429真实新目标 Worker 同步中观察计数延续到18，源码合成复现此前17次尝试错误带入新目标。仅在调度实际新目标时从该目标独立计数首次1，保持同目标3次上限/退避/在途保护及未知结果不重放。不迁移、改写现有已记录 .429尝试或强制真实Worker升级；实际设备更新完成需独立验收。
- Server runtime、Chrome Bridge、Worker Bundle / manifest 同步升级至0.22.430；Linux Worker Agent 0.3.20、Python package 0.7.4、Realtime Voice 协议不变。正式发布门禁与生产升级预检不放宽；混合富内容 .429修复待exact Worker实机验收。

## v0.22.429

- #1210 .428 真实混合富内容请求确证已识别原生代码头部中，仅有一个直接归属 widget 的零尺寸、不渲染、空 DIV（唯一属性 hidden=""，自身隐藏、父祖可见）。完整已知 widget/header 检查之后，只将该独立节点作为非渲染装饰排除：精确直接归属、已连接、零 childNodes/正文、仅该属性、双零矩形、display:none、父祖在 scope 内可见、唯一直接 hidden child。所有其他隐藏节点、属性、内容或归属形态仍拒绝。完整 widget/源码、代码内容与 Copy marker、网络同流、原生消息身份、回复范围、稳定、终态和 ACK 门禁不变；必须经全量独立与联合 CI 后正式发布并用新实机请求验收。
- .428 独立实机表格与未读 DONE 后同请求恢复成功；短代码裸围栏不是 typed-source 证明，继续保持拒绝；真实长正文、生成中途断网、设备物理删除及用户 Windows GUI 分别待验收。
- Server runtime、Chrome Bridge、Worker Bundle / manifest 同步升级至0.22.429；Linux Worker Agent 0.3.20、Python package 0.7.4、Realtime Voice 协议不变。

## v0.22.428

- #1210 对真实组合 ASGI 断开、长正文检查点与并发缓存淘汰后错误发送 stalled 的问题，恢复流仅使用原 owner/Key 精确归档索引（缓存 miss 时异步读取），在终态竞争处再次核对并以持久化写入结果为准；不改变原生富内容判定。
- #974 D11 本地已授权输入之前，在指针移动后再次检查同一授权、原截图哈希、屏幕几何与坐标。仅显式 true 的服务端授权确认；异常时不发送点击，明确记录指针已经移动，不自动重复。真实设备安装与 GUI 验收仍独立待完成。
- #1210 .427 实机混合富内容精确定位零矩形、不显示、无子节点、未知属性的代码组件直系节点；增加仅该既有拒绝门禁下的隐藏来源、固定属性组合和祖先可见性枚举，兼容旧八字段回执。不导出 DOM/原始属性/内容；所有不可见节点继续拒绝。短代码正式正文通过但原生归档仍拒绝，不把独立语言标签加裸围栏解释为 typed source。
- Server runtime、Chrome Bridge、Worker Bundle / manifest 同步升级至0.22.428；Linux Worker Agent 0.3.20、Python package 0.7.4、Realtime Voice 协议不变。所有精确 CI 与正式发布门禁后才部署。

## v0.22.427

- #1241 依据生产多次 renderer 不可变镜像连接缓慢超时证据，双镜像全有或全无准备阶段先验证/拉取 renderer；失败直接既有 fallback，双方成功仍分别严格校验，返回 API-first 顺序及切换/回滚不变。若未来只有 API 拉取失败可能先花 renderer 时间。不调整超时、网络或校验。
- #1220 Worker 连接 generation 在真实 socket 安装/持久化成功时绑定，不再提前重置旧 socket 心跳；失败 attach 无连接代次回执，日志在锁外记录精确代次；既有授权、退避、调度与 stale socket finally 保持。
- #1210 针对 .426 实机已验证代码头部后的不可见包装节点，仅记录有限形状分类（tag、零矩形、可见性、子节点和属性类别、局部归属），不记录原始DOM、类名或正文，不放宽原拒绝规则。对单次 Send 未确认路径补齐前后可见页面通知的固定类别观察，排除既有/历史通知，保留原等待预算和禁止不确定重复发送；观察不是平台拒绝或重试授权。
- Server runtime、Chrome Bridge、Worker Bundle / manifest 同步升级至0.22.427；Linux Worker Agent 0.3.20、Python package 0.7.4、Realtime Voice 协议不变。精确 CI 与正式发布门禁后才部署。

## v0.22.426

- #1193 对 Linux 已关闭新增请求保留设备作用域固定摘要与私有 write-ahead sidecar，防止延迟重试重新占用 Slot；失败删除保留原配对幂等性，旧二进制不能强制新保护，旧写入不能清除已落盘历史。严格 16MiB 上限拒绝新的历史写入，不淘汰旧记录。
- #974 Dot 任务只接受同请求、同账户、实际 Mode 1 Worker 的正式完成正文；拒绝 Web Chat HTTP 200 兜底、异身份、无 Worker 完成证明，保留取消优先与禁止不确定重放；不改普通 Web Chat。
- #1210 .425 真实长代码 Copy payload 与完整代码逐字一致，原生快照和独立表格验收通过。混合与短代码原生证明仍不通过，新增仅固定枚举的原生代码头部/包装节点细分拒绝原因，保留同请求流最具体阶段；拒绝延迟 Worker 通用诊断覆盖服务端权威快照 revision/commit/persist/terminal_complete 四字段，不改变终态与源一致性门禁。
- Server runtime、Chrome Bridge、Worker Bundle / manifest 同步升级至0.22.426；Linux Worker Agent 0.3.20、Python package 0.7.4、Realtime Voice 协议不变。精确 CI 与正式发布门禁通过之后才部署。

## v0.22.425

- #1210 .423真实标准ID长代码已经具有正向完整可信editor doc、native canonical integration和最终ACK，owner native200/verified-final，但实际快照漏掉现代CodeMirror的Copy控制（原serializer只找实时PRE，规范化PRE不能证明raw按钮）。新版仅在唯一实际已verified native scope和唯一同widget当前已解析完整可信editor source与copy marker逐字节一致时，从已验证完整文档生成inert local Copy；严格exact aria/type/属性、唯一同toolbar及固定四控件归属、静态同源SVG/use和可见/非虚拟化边界，拒绝歧义/外部/错误对象/未解析来源。旧legacy PRE路径保持。不改变editor state origin、正文证据、原生终态ACK或短代码状态解析。实际生产仍需独立Copy及正文/卡片验收。
- Server runtime、Chrome Bridge、Worker Bundle / manifest 同步升级至0.22.425；Linux Worker Agent 0.3.20、Python package 0.7.4、Realtime Voice协议不变。
- 仅在精确CI/Production image smoke及正式发布门禁通过后，使用官方安全更新入口、保留.424双旧镜像及配置，按实际生产版本验收。

## v0.22.424

- #1241 .422真实官方升级在正式不可变镜像清单的curl单次8秒连接超时后立即回退，未执行任一镜像pull。仅对同一正式清单URL的curl exit28最多3次，共用原30秒总运输预算及短延期、每次清空私有临时文件，HTTP/其它错误和内容完整性拒绝不重试；保持精确tag/source/digest/OCI/platform、准备与回滚保护和本地BuildKit缓存路径。
- #1193 中心端只有在当前controller已经证明精确slot的主机环境清理、且具备严格类型和匹配worker/slot的独立host_cleanup_verified正向回执时，才能退役或重新配发孤儿slot；旧身份或不完整回执、旧持久化cleanup_verified阶段重启，必须按原durable identity重新确认、缺证维持待清理和授权，不自动扩大操作或撤销。当前Agent三种成功路径已有proof，Agent版本不变。实际生产未执行物理删除。
- #974 .423精确真实源码复现退役任务返回成功后本地受控孤儿子进程仍然存在（Docker边界合成）。只按精确任务标签查询完整immutable容器ID，再核对owner/task/name/base/runtime、按ID清除及最终集合为空，保持不同任务容器。rootfs创建同一生命周期锁内先持久化私有startup-pending凭据，首次实际IPC及确定身份后方可清除；未知创建/管道失败或未证实清理跨重启均不确认删除，唯实际精确ID移除才解除，不TTL自动清除，不改变普通非rootfs工作流。专用hosted实际容器、首IPC回执及隔离门禁仍待精确候选验证。
- #1210 .423生产新诊断准确指向widget-control-label；独立表格实机仍通过、code-only正文成功但native finality尚未通过。另行授权真实ChatGPT临时合成消息确认raw code widget四控件中Run aria-label="Run code"而实际仅单SVG后单直接Text "Run"，精确同源固定play图标、原button属性和toolbar归属。仅此已证实的局部显示差异允许匹配，原full label及其它label不变，额外/嵌套/错误属性/图标/归属仍拒绝；完整同stream source、真实身份、稳定和最终ACK保持。新版实际mixed/table/code仍须验收；未宣称1:1完成。
- Server runtime、Chrome Bridge、Worker Bundle / manifest同步升级至0.22.424；Linux Worker Agent 0.3.20、Python package 0.7.4、Realtime Voice协议不变。
- 正式发布须准确独立与联合CI、生产镜像和适用真实hosted验收通过；使用官方安全更新入口和旧镜像回滚，真实新请求核验，不将模拟测试当实机。

## v0.22.423

- #974 D07 真实合成加密文件及跨进程复现退休任务的清理错误被吞掉、迟到 commit/load 在删除确认后重建 snapshot 或镜像标签。独立生命周期锁按精准任务身份派生最多256个私有固定stripe，保持现有任务tombstone、目录/锁文件身份和加密存储权限门禁，序列化共享 Docker commit/load 与清理；清理失败返回失败、仍尝试精确镜像清理和关闭当前owned session，不扩大删除范围。专用hosted gVisor独立证据通过，生产共享runsc及孤儿容器即时回收未验收。
- #1210 .422 真实独立表格请求已完成正式正文与原生表格结构归档；混合富内容仍在structured coverage处拒绝。新增固定、内容无关的覆盖失败子原因，仅在同请求、同流、既有unverified terminal error契约下持久化，用于区分widget、文本、语义结构和网络源精确匹配阶段。无正文/DOM/属性值泄露，不修改终态、checkpoint、源文本等价、ACK或授权判断；不将诊断当作已修复。
- #1220 .422真实未授权后台窗口出现明确stale状态；精确源代码复现直接hash在授权解析前GET轮询、退出登录残留旧epoch/缓存/截图、401/403后继续轮询。复用既有管理员会话已验证事件及无凭据的内存身份回放，root-only视图在登录授权前不发请求，退出/账号/角色变更时取消旧epoch并清缓存和截图，401/403暂停至新会话事件。无额外认证请求，不改变服务器RBAC、调度或请求时限；真实登录态浏览器仍待验收。
- Server runtime、Chrome Bridge、Worker Bundle / manifest 同步升级至0.22.423；Linux Worker Agent 0.3.20、Python package 0.7.4、Realtime Voice协议保持。
- 正式发布须精确联合CI、镜像及专用hosted验收通过；生产使用官方安全更新路径，独立复验富内容、表格、Worker同步及现有回滚。

## v0.22.422

- #1220 Window Manager 管理页每次进入/退出/隐藏恢复使用独立view epoch，失效旧刷新/旧截图回调，避免重新进入等待已取消的旧请求或缓存假冒实时核验。真实失败保留可用缓存但显式标记stale，清除依赖本次实时proof的截图按钮授权，历史查看仍可用；不改变服务端核验、调度、等待时间或权限。三项精确实际源基线红/候选绿，生产浏览器验收仍需独立验证。
- #1241 Reconcile 真实 .421 发布曾在两个早期Release仅Peer validation still pending、所有实际发布步骤跳过的成功结论上错误提前失败；实际正式tag/资产发布并重跑原attempt已成功。对准确canonical workflow/commit/branch/run/attempt，仅在信任的单job及完整固定成功/跳过步骤都证明peer pending时，继续既有900秒有界等待并重新核实真实发布祖先证明；不得将skip或无tag当成功、不得错标发布run ID。真正后继终态失败、错误/不完整/未知证据及原发布硬门禁保持。
- #1210 .421两次真实专用rich/独立table包装门禁均已通过，正式归档仍0，实际native fresh临时测试证明widget/table和外部toolbar结构。仅允许同一真实turn中exact prior user H4作为外部回复完成按钮归属的已知前置标题，保持其它内容、顺序/身份/额外结构拒绝。Checkpoint表格只增加实际TH/TD单P[data-d-component=text,data-d-text-flow='']→单SPAN[data-d-stream-run='',data-d-text-flow=run]→唯一纯文本且逐级等值的正向结构；原可见性、边界和其它cell保护保持。
- #1210 对实际完成后非PRE的CodeMirror仅在精确已拥有DIL回复唯一直接code_block widget，唯一outer copy marker与可见直接line原始代码逐字节一致、相同language、限定cm-content/role/属性、严格本地三按钮与空辅助节点及匹配静态SVG图标、仅指定隐藏scroll控件时，做只读结构化Markdown解析。不点击/执行/复制/加载图标；拒绝未知属性/handler/额外editor或隐藏/外部内容，保持同一身份、网络源完整等价、稳定和ACK证明，非通用editable允许。
- #1210/#1193 .421真实物理同机controller完成0.3.20且子slot新Agent及实际绑定Bridge心跳，但worker共享等待被基底覆写running，约15分钟后自然恢复，scope-v1只读实际已通过。新协调器在基底锁内保持并核对exact物理authority、领导同scheduled/target/terminal/实际版本及子Agent+绑定Bridge post-completion新心跳，禁止名义host标签误并；上一部署未派发的精确logical wait仅在attempts严格0、无attempt_started_at与scheduled_commit才supersede而不伪造成功。真实实体无需重复installer，旧不明/失证仍拒绝。待正式版实际及时同步与端到端rich/table归档验收。
- Server runtime、Chrome Bridge、Worker Bundle / manifest同步升级至0.22.422；Linux Worker Agent 0.3.20、Python package 0.7.4、Realtime Voice协议保持。
- 正式发布须准确独立/联合主线CI及镜像、真实安全升级/回滚核验。等待 .421 当前生产实机结果后再放行。

## v0.22.421

- #1193 设备清理预检明确版本化范围：APT缓存扫描仅部分估算、Worker临时文件分项、14天旧journal空间未知，明确非总量/删除上限；保留原固定维护策略，不支持任意命令/路径。严格类型和同当前控制器WebSocket一次性确认，旧Agent模糊预检不发确认，重连必须重新预检。
- #1193 Linux Worker Agent 升至0.3.20，确保在GitHub compare不可用、扩展单独升级显示新Bridge的情况下，旧0.3.19 Agent仍触发受控完整bundle同步，包含helper。必须通过真实scope-v1预检回执确认helper升级，不以名义版本或模拟验收替代。
- #1210 .420两次实际生产rich/表格同live身份与stream、AbortError后正文/结构已捕获但正式归档仍0，两处门禁精确指向单个未分类包装属性。授权新原生临时测试会话实际证明fresh H4紧邻单子DIV的唯一非class属性data-response-body等于准确selection及DIL/source/annotation消息ID而非conversation。只允许该外层直接父且唯一active UUID与独立live resolver严格相等，禁止内层、错/空/重复/未知额外属性或兄弟节点，身份贯穿复核、稳定与ACK且不输出；不扩大scope、source、stream、可见性或结构证明。需正式升级后的真实rich/table归档复验。
- #974 真实子进程OS管道复现已发送autosave取消时旧回复污染下一次桌面observe、旧任务tombstone上的延迟线程误关闭替换桌面。原20秒期限内同锁排空唯一回复，取消不提交workspace/rootfs；失败仅退役本owned流并保留准确rootfs供原恢复流程；旧任务身份前后复验，既有2秒close等待不假报成功。保留真实托管GUI/XID/根fs/stale frame门槛并增加实际取消排空/无提交/同目标下一帧验收与精确PR路径触发。
- 0.22.421 的正式发布须准确CI、镜像与实际生产安全更新后方可验收；保留0.22.420生产验收独立证据。禁止未经预检或确认执行设备清理。
- Server runtime、Chrome Bridge、Worker Bundle / manifest 同步升级至 0.22.421；Python package 0.7.4、Realtime Voice 协议保持。

## v0.22.420

- #974 Desktop私有tmpfs保持原0700、noexec/nosuid/nodev和资源限制，使用原unprivileged UID/GID65532，避免挂载覆盖目录属主造成真实启动拒绝；补充xfonts-base以提供实际8x13/X11字体，不把缺字体误称为窗口未映射唯一原因。
- #974 Xvfb/Openbox启动就绪增加实际EWMH WM self property与root direct child校验、进程活性、连续至少500ms一致的真实根画面指纹；独立子进程每次有界、总5s，失败只清理本任务拥有进程，不映射窗口、不绕过WM、不扩大权限。实际旧/新字体和同镜像无barrier对照、direct active XID map/title/frame、真实过期输入拒绝与清理必须通过。
- #974 保持package/direct runner的rootfs依赖身份一致，防止测试或包入口在scripts路径优先时误用裸模块，导致身份替代/cleanup验证的测试隔离失效；直接host入口仍用原sibling模块，runtime/owner/task/归档硬门禁不变。
- 实际GitHub托管同镜像无barrier Calculator未映射/无变帧，新生产barrier真实窗口map_state2、变帧、过期frame拒绝、任务清理与四image隔离/代际加密rootfs恢复通过；不是共享生产runsc验收。
- #1210 .419生产组合rich与独立表格两次AbortError均已证实同一live身份/stream且当前scope包含于latest，仍被包装投影门禁拒绝，未形成正式归档。将结构化与未验证检查点的包装拒绝细分为固定无内容枚举，涵盖根节点、标题、样式、身份/可见性属性、成员关系、额外控件/语义/文本及祖先深度；实际wire 60字符上限与broker白名单逐一一致，不暴露属性值/正文，不放宽任何接受门禁。需更新后再次真实取证。
- Server runtime、Chrome Bridge、Worker Bundle / manifest 同步升级至 0.22.420；Python package 0.7.4、Linux Worker Agent 0.3.19、Realtime Voice 协议保持。
- 正式发布仍须通过准确联合及主线CI/镜像、根fs与GUI专项、真实健康与回滚预检；生产云电脑与富内容真实验收独立。

## v0.22.419

- #1210 对经准确唯一live message ID验证的roleless compact富回复，只有fresh H4紧邻的纯DIV祖先链、严格可见的精确selection与无额外文本/元素/身份，才允许投影至该selection；不捕获外层，保持stream/source/外部回复级操作、稳定和最终ACK硬门禁，未验证检查点再次核实heading/geometry。实际 .418 单表格正式归档通过，组合rich AbortError作用域拒绝待本版真实复验。
- #1193/#1220 Worker控制器 WebSocket 换连接时，按准确socket绑定生命周期命令waiter及心跳/result；旧连接只失败自己的命令，不能撤销新连接会话或污染新状态。握手后复验凭据，有界关闭旧连接，发送不确定不自动重发。保留原权限/清理保护。
- #974 DOT桌面子进程保存拒绝既支持严格旧版422形状也支持准确有界诊断形状；真实IPC拒绝保留活跃桌面、手工保存与自动保存状态，不错误关闭/提交rootfs，不把异常当成功。
- #1241 保留专用托管实际Engine不可变拉取验收：正式 .418 的API/renderer两摘要真实匿名拉取及严格inspect均已在GitHub托管通过；实际生产链路仍需独立确认，默认CLI策略不变。
- #1241 已认证管理员正常更新可显式JSON布尔use_engine_progress，遗漏/false默认CLI，true仅配合缓存/Release优先，恢复/回滚不启用；严格私有队列与准确目标、仅不可变manifest助手子进程环境、原240/900与失败安全回退不变。部署本版后方可在后继正式升级选择该选项；当前.418不支持，状态是请求选项而非实际拉取成功证据。
- Server runtime、Chrome Bridge、Worker Bundle / manifest 同步升级至 0.22.419；Python package 0.7.4、Linux Worker Agent 0.3.19、Realtime Voice 协议保持。
- 正式发布需通过准确联合及主线CI/镜像、真实健康与回滚预检；真实富内容、正文归档、Worker生命周期、生产云电脑和更新器仍须逐项独立取证。

## v0.22.418

- #1210 对已证明exact live assistant唯一身份、同次stream与严格局部单PRE/CODE包装所拥有的明确代码UI控件，只忽略可信控件的惰性标签；未知/外部/隐藏/嵌套/额外语义仍拒绝，不点击或执行内容，保留完整正文覆盖、兼容前缀和未验证状态，不改变正式终态证明。
- #1210 将富内容AbortError失败门禁拆为固定无内容枚举，严格绑定同请求与当前stream，保留最深已观察到的拒绝阶段；后续浅层轮询不得覆盖。独立的未验证预览诊断区分实时身份/时间/作用域/回查失败，不改变任何终态、正文或身份授权判据。
- #1241 实验性显式opt-in本机默认Docker Unix Engine公开固定摘要拉取，严格已公告层同total的递增字节与完成里程碑才续240s idle，900s硬上限、默认CLI、失败缓存回退和实际镜像身份校验不变；未在生产启用，不宣称冷拉取通过。
- #1241 正式发布刚创建完整draft有短暂API可见性延迟时，仅本次成功创建、精确生成/本地/创建摘要与tag一致允许有限只读重查；完整已存在草稿仍复验，异常/缺资产/冲突/不确定立即fail closed，不重复构建、覆盖或改变既有正式版本。
- Server runtime、Chrome Bridge、Worker Bundle / manifest 同步升级至 0.22.418；Python package 0.7.4、Linux Worker Agent 0.3.19、Realtime Voice 协议保持。
- 按准确版本分别验收生产富内容、正式正文归档、Worker生命周期、云电脑与更新器；未证明项不得视为完成。

## v0.22.417

- #1210 富结构 AbortError 失败诊断只保存准确同stream/同request的固定无内容枚举；已获严格结构候选只获得一次不续期、最多20s且不越原hard timeout的稳定和最终ACK机会，不放宽来源、唯一身份、外部回复级操作及正式终态证明。
- #1210 持久化未决恢复不依赖最近展示缓存；最新未决归档索引按到期deadline和位置分页，有界读取兼顾早期保护任务与续期，真实WebSocket已验证既有认证终态、owner/worker/stream及用量证明，错误/未经证实不冒充成功。
- #1210 对 exact live native assistant 唯一MessageID、同次stream和独立scope核实的安全无控件/链接/媒体正文，允许终态错误事件携带有界、明示未验证plaintext；简单表格按准确可见单元格生成惰性文字分隔符，兼容原始管道符等已有前缀，只有同owner日志两前缀兼容才延长，冲突或身份/内容不确定保留旧记录，不直接公开已拒绝历史native快照，不改变正式正文或终态。
- #1220 CI Playwright OS依赖的sudo位于有界GNU timeout外层，控制本attempt apt进程组；等待真实POSIX apt/dpkg锁释放纳入原预算，不kill其它所有者、不删锁、不扩大时限，三浏览器加载/真实启动门禁保持。
- Server runtime、Chrome Bridge、Worker Bundle / manifest 同步升级至 0.22.417；Python package 0.7.4、Linux Worker Agent 0.3.19、Realtime Voice 协议保持。
- 生产完整富内容/长正文、Owner恢复、Worker与云电脑实机均按准确部署分别验收，未证明项不得视为成功。

## v0.22.416

- #1210 修复 Worker 等待模型预检期间的取消串行竞争：仅未尝试发给内容脚本的精确请求可前置取消；已尝试发送仍由 Broker 等待真实终态。真实 request-v6 accepted ACK 仅由对应内容控制器确认，未知/重路由仅诊断。
- #1210 修复生产计费包装层遗漏恢复 watchdog 保护参数而静默保留 recovering 的问题；保留终态回放保护，按同一 owner/恢复期限原子校验，失败重试日志有界。
- #1210/#1193 Worker Bridge 注册在持久化中断及完整提交后凭据响应丢失时，复用准确 server-owned 未连接身份并轮换凭据；只在真实授权身份证明后退休，历史已连接或未知/冲突记录不被认领。
- #1220 后台 Overview/Playground 导航选择显式精简视图，完整 API 保持；同会话刷新失败保留上次结果，退出/身份变化清空旧数据，三层兼容中间件重复序列化优化。
- #1241 CI 三种浏览器依赖、安装及真实启动有独立有界检查，无不准确缓存；更新器严格比对准备 tag 与实际双容器 immutable image ID，证据不符回滚，明确区分实际来源并保留可信部署回执。
- #974 默认 runsc 仍保留原隔离；启用 Rootfs 持久化必须显式选择经核对同一可信 runsc、准确参数的独立 runtime，以确切任务容器 ID/身份提交并按不可变恢复镜像 ID 启动；不增加现有 1GiB 快照配额，不默认启用生产。真实 hosted 联合验收为必要门禁。
- Server runtime、Chrome Bridge、Worker Bundle / manifest 同步升级至 0.22.416；Python package 0.7.4、Linux Worker Agent 0.3.19、Realtime Voice 协议保持。
- 生产 Mode 1 完整终态、长正文恢复、专用 Worker/Rootfs/更新器实际验收仍按准确版本分别核验。

## v0.22.415

- #1210 失败、中断、取消或超时归档仅保留准确 owner journal 的兼容前缀为未验证 provisional，恢复/回放与 fallback 字段区分，保留错误终态、最终正文空值与跨账户隔离。
- #1210 终态恢复的未验证正文仅作为独立纯文本预览、明确提示未确认完整；同源 GET 按原请求恢复，账户/存储范围/请求/会话一致才显示，安全缓存有界且在退出/删除时清理。
- #1210 富结构原生回复的 v291 AbortError 终态复核要求同一请求唯一 Message ID、完整顺序 Markdown 与两份同流网络证据匹配、真实外部回复级完成动作、稳定期及新最终快照 ACK；代码块按钮/未对应正文/旧 ACK 不构成回复完成。现有 terminal owner 保持，不降低门槛。
- #1241/#1220 精确 SHA CI 传输不完整（含 HTTP IncompleteRead）依原有有限预算重试；无/非法终态明示 unavailable，不接受部分响应或降低最新 CI 门槛。
- #1220/#1241 post-merge reconcile 复用已登记的同 canonical workflow、默认分支和精确 SHA 的在途/成功 CI，不再重复派发；无可复用或确认终态失败才核实分支 tip 与最新代次、避免与旧在途任务冲突。现有安全门槛保持。
- #1241 本地已有不可变 release digest 仅在完整 image identity/OCI revision/platform 校验通过才复用；缺失或不可信仍拉预期 digest 后完整验证，两镜像均通过方可切换。
- #1193 首次创建新 Worker Slot 必须独立证明本地注册表、主机 Profile/Unit/进程/CDP 等无残留，并在 helper 同一 slot 锁内重复检查；现有 exact-owned Worker 恢复不扩大，首次未确认 ACK/超时不认领未知运行时；Linux Worker Agent 升至 0.3.19，配套 controller/helper 同步部署。
- #974 GitHub Artifact 卡片本地时区过期日期回归校验加强，不改变产品订单、授权、展示逻辑。
- Server runtime、Chrome Bridge、Worker Bundle / manifest 统一为 0.22.415；Python package 0.7.4 与 Realtime Voice 协议保持。
- 真实生产完整终态、富内容渲染、长正文及 Worker 删除/新建、GHCR 冷拉取与 gVisor 均需独立验收。

## v0.22.414

- #1210 Web Chat 排队期间的 owner 取消可中断真实 Worker 容量等待；同时获得容量时仅释放本次未分发的精确租约，不回收未使用的物理窗口。保持预热、物理容量证据和授权门槛。
- #1210/#1220 Worker 池完成预检和在线完整性检查时，重新触发独立 Chrome 窗口观察器的真实库存核验；等待旧报告完结后重新采样，避免就绪池与管理器状态长期错位。保留服务端交叉验证、账号登录和窗口归属检查。
- #1193 设备控制器使用进程级命令所有权锁；断开的旧 WebSocket 命令不得跨代执行或回显，诊断取消仅限同一在途 job/Worker。Linux Worker Agent 升至 0.3.18。
- #1241 不可变 GHCR 拉取保留240秒无进展限制，仅实际层进展更新空闲计时，单镜像900秒绝对上限；仍校验 digest、OCI revision、架构，保留本地缓存备用。
- #974 修复 package/direct 模块身份错位；Rootfs Docker archive save/load 使用共享截止时间及有界管道，防止管道阻塞和双向死锁；失效恢复不发布不完整证据。
- Server runtime、Chrome Bridge、Worker Bundle / manifest 统一为 0.22.414；Python package 0.7.4 与 Realtime Voice 协议不变。
- 真实生产 Mode1、Worker 设备安全、GHCR 拉取及专用 gVisor 仍应独立验收。

## v0.22.413

- #1210 Web Chat 恢复 HTTP/SSE 和中断归档遵循 256,000 字符正文预算；服务重启及宽限期保留、延长同一兼容的 provisional 前缀，重新核对续期截止时间，明确 stalled/unverified，不冒充 completed。
- #1220 公开健康检查/根端点与运行时版本契约保持一致；运行时 SHA 仅来自独立小型普通文件、拒绝符号/硬链接和竞争替换，不能验证则返回空。
- #1193 删除子 Worker 前后分别要求目标 Slot 的 systemd/进程/Profile/CDP 正向证明，身份或状态不明时拒绝删除/释放；Linux Worker Agent 升至 0.3.17，需按设备升级流程安全更新。
- #1241 更新器容器发现和回滚身份预检 fail-closed；拒绝构建过程中身份改变。API 旧镜像额外要求精确有效运行 SHA 及证据来源与旧容器一致；若热更新导致缓存旧镜像不同，则使用运行中容器的离线 rootfs 重建并核实原有 stamp，再固定回滚标签。无法证明即禁止生产切换。
- #974 gVisor 验收探针有限超时、先核验所有摘要、仅清理本次探针容器；生产服务器现无 runsc，真实隔离验收仍待专用主机。
- Server runtime、Chrome Bridge、Worker Bundle / manifest 统一为 0.22.413；Python package 0.7.4 与 Realtime Voice 协议不变。
- 真实生产部署、Web Chat 登录态长正文、Worker 删除/回收、升级回滚和 gVisor 单独验收；CI 不替代实机。

## v0.22.412

- 修复旧容器引用的 Docker image ID 已从本机镜像存储丢失时，更新器无法创建回滚快照的问题：核对运行容器身份后，从更新前源码提交读取对应 Dockerfile，导出容器 rootfs 并重建本地回滚镜像。
- 重建镜像先写入临时标签，通过 API 导入检查或 Renderer 文件检查后，才替换持久回滚标签；失败时不构建、不停止或替换生产容器。导出不包含挂载卷，业务数据保留在原持久化卷。
- 回滚使用独立保存的回滚镜像 ID，不再假设重建镜像 ID 必须等于已丢失的原 image ID；回滚不访问 Registry、不重新构建。
- systemd 更新入口统一经稳定 bootstrap 在新 Bash 进程中执行目标提交更新脚本；GHCR 新镜像拉取仍有界等待，单镜像最多 240 秒。
- Server runtime、Chrome Bridge、Worker Bundle 与 manifest 同步升级至 `0.22.412`；Python package 保持 `0.7.4`，Linux Worker Agent 保持 `0.3.16`，Realtime Voice 协议不变。
- 真实生产主机更新、容器健康检查与自动回滚仍需实机验收。

## v0.22.411

- 修复生产更新器在 BuildKit 构建覆盖 Compose 镜像标签后才保存旧镜像 ID 的时序问题。现在在构建前固定 API 与 video-renderer 回滚镜像；快照失败时不构建、不停止生产容器。
- 保留旧镜像 ID 的独立回滚标签，部署阶段复用预先保存的镜像身份；新增回归测试覆盖构建前快照和快照失败早退。
- Server runtime、Chrome Bridge、Worker Bundle 与 manifest 同步升级至 `0.22.411`；Python package 保持 `0.7.4`，Linux Worker Agent 保持 `0.3.16`，Realtime Voice 协议不变。
- 真实生产主机更新与自动回滚仍需实机验收。

## v0.22.404

- 修复管理员 Session 在多 API worker 进程间的共享一致性：Linux 使用 flock，Windows 使用 msvcrt；每次 Session 读写均在跨进程锁内重新加载最新状态。
- 增加四个独立 Python 进程并发创建 Session 的回归测试；不改变 Cookie 与 SHA-256 Token 摘要格式，不引入数据库迁移。
- 多进程部署必须确认所有 API worker 共享同一 `CHAT2API_DATA_DIR` 持久化目录；不同容器/主机的本地文件不构成共享存储。
- 正文断网/重启恢复与 tx-03a Linux Worker 授权、删除清理仍待真实设备验收。

## v0.22.403

- Worker 连续短连接保留退避，重连间隔最长 30 秒。服务端按已认证身份独立限速，同一身份允许突发 6 次，此后每 5 秒恢复一次额度。正常心跳不消耗重连额度。
- Linux Bridge 对未改变的状态最多每 10 秒同步一次，客户端遥测在 5 秒窗口内合并落盘。授权变更和设备身份仍立即保存。非正常停机可能丢失最后一个窗口的遥测，连接恢复后重新上报。
- 管理后台可以在其他脚本加载时提交登录。页面通过同源会话回读确认账号，登录失败显示 HTTP 状态或会话确认错误。
- 后台与终端使用同一个主机更新入口。构建前检查工作区和数据目录至少有 256 MiB 可用空间，Docker 存储还需保留足够构建空间。热更新仅在旧版本预检失败且尚未写入时，补验目标提交的 CI 和生产镜像后切换到完整构建。部署与回滚均核对运行版本。

- 保留已发布的 v0.22.402 标签。服务端、Chrome Bridge 和 Worker Bundle 同步升级，Linux 总控 Agent 版本不变。
- 包含 #1211：中断后恢复较长正文检查点；短取证副本不覆盖已有正文，不把中断请求标为成功；设备对账时接续待授权 Worker。
- 完整终态、正文归档和设备重启后的自动授权仍须在实机验收。

## v0.22.402

- 服务端、Chrome Bridge 和 Worker Bundle 同步升级，Linux 总控 Agent 保持 `0.3.16`。
- 同机多 Worker 升级结束后，已登录且重新上报空闲窗口的 Worker 可独立恢复调度。其他未就绪的 Worker 继续预热。升级前仍等待整台设备的在途请求结束。
- 保留窗口归属、账号并发、队列和限流检查。升级前备份配置，必要时回退到 v0.22.401。

## v0.22.401

- 服务端、Chrome Bridge 和 Worker Bundle 同步升级，Linux 总控 Agent 保持 `0.3.16`。
- Linux 在线设备新增 Worker 时单独调度新授权，既有任务仍保留重试等待时间。命令执行中新增的任务在前一轮结束后继续处理。
- 短回复按完整原文匹配包含下划线等符号的正文，保留请求归属、稳定性、结束动作和网络证据检查。
- Web Chat 明确收到中断预览事件后，在当前标签页临时保留最多 4 条纯文本预览，每条最多 32000 字符，30 分钟内可在原账号和原会话刷新查看。不会转为正式正文。浏览器禁用存储时不保留。
- 无数据库迁移，升级前备份配置，必要时回退至 v0.22.400。

## v0.22.400

- 服务端、Chrome Bridge 和 Worker Bundle 同步更新，Linux 总控 Agent 保持 `0.3.16`。
- 增加 Mode 1 中断诊断。核验请求、流和回复节点归属后，仅记录采集范围类型及区块计数，不记录正文或链接。未改变请求终态、重试和归档策略。
- 无数据库迁移，升级前备份配置，必要时回退至 v0.22.399。

## v0.22.399

- 服务端、Chrome Bridge 和 Worker Bundle 同步升级，Linux 总控 Agent 保持 `0.3.16`。
- Mode 1 可运行代码块只显示一组语言、换行和复制控件，保留原生运行操作与状态轮询。未更改请求完成判定。
- 无数据库迁移，升级前备份配置，必要时回退至 v0.22.398。

## v0.22.398

- 服务端、Chrome Bridge 和 Worker Bundle 同步升级。Linux 总控 Agent 保持 `0.3.16`。
- Linux 子 Worker 在创建、清理旧槽位和重试前核对当前设备、授权及删除状态。忽略过期回执，避免覆盖正在删除的状态或重新创建已取消的 Worker。
- Mode 1 保留仅通过 title 命名的可见图标链接，已有无障碍名称优先。
- 升级前备份配置，等删除任务完成后再回退到 v0.22.397。本次无数据迁移。

## v0.22.397

- 服务端和 Chrome Worker Bundle 同步更新。Linux 总控 Agent 保持 `0.3.16`。
- 管理页删除子 Worker 会保存设备、总控、槽位、授权和扩展身份。该 Worker 停止接收新请求，在途请求结束后再清理。总控离线时保留任务，重连后先核对归属，身份不一致时停止操作。普通缓存清理仍要求在线并单独确认。
- 主机确认清理后保存回执，再撤销绑定和授权。服务端重启只继续尚未完成的阶段，最终保存成功才释放槽位。旧版 API 未明确请求恢复时，离线删除仍返回 409。
- DOT 恢复系统快照时兼容缺少文件封印常量的 Linux Python 构建。必须向内核核对全部封印，校验失败时不向导入程序输出内容。
- 升级前备份服务端数据和需要保留的 Worker 配置。回退前先确认所有清理任务都已完成。已删除的 Chrome 登录资料无法通过版本回退恢复。

## v0.22.396

- 服务端、Chrome Bridge、Worker Bundle 和 manifest 同步至 `0.22.396`。Linux 总控 Agent 目标版本为 `0.3.16`，需在设备列表执行更新，新版清理预检与卸载恢复依赖该版本。
- 清理前按设备预估 APT 下载缓存和过期的 Worker 下载文件。估算不包括旧归档日志。使用一次性确认，超时后须重新预检。只处理指定下载文件，最多 128 个、合计 256 MiB，跳过使用中的文件、链接和不明来源的文件。
- 整机卸载会停止该设备的 Worker、Chrome、Xvfb 和专用 Xray 服务，删除专属配置和登录数据。清理完成后如回执中断，重启只重发回执。收到服务端对相同设备的确认后才移除恢复任务。
- 升级前备份需要保留的配置和登录数据。不要用删除设备来测试普通清理。若需回退，先核实没有进行中的卸载任务，再通过宿主机更新器回到上一已验证版本。版本回退无法恢复已删除的主机数据。

## v0.22.395

- 统一管理页展示 Linux 设备清理、授权执行阶段、错误和卸载进度。Agent `0.3.15` 使用可写的专属锁目录，并在回收旧槽位前核对原身份。新 Worker 已接管时拒绝迟到的旧清理命令。

## v0.22.383

- 修复最终 Broker FIFO 覆盖 Free 账号并发策略的问题：Free 账号保持 5 个物理预热窗口，但同时只允许 1 个生成请求；付费账号继续使用配置的并发上限。
- Worker 计划升级期间，新请求进入服务端 FIFO；队列等待跨越重启和浏览器窗口预热，直到收到升级后的新鲜可接待窗口心跳。
- 队列等待有界，Worker 离线、队列超时和计划维护不再误报请求身份冲突 409；返回可重试 503 和 Retry-After。
- 窗口管理区分物理窗口数量与账号实际生成并发，并增加代理实时探测诊断。
- Server runtime、Chrome Bridge 和 Worker Bundle / manifest 同步升级至 `0.22.383`；Python package 和 Realtime Voice 协议保持不变。

## v0.22.382

- Web Chat 代码卡片去除重复背景和源页面的滚动按钮。已关闭窗口的同一快照停止自动回传，真实控件保留版本校验。
- 外部 Responses 在分配窗口前可短暂等待连接恢复。并发任务按剩余时间等待输入框，发送前仅允许持有写入权限的任务在受管任务窗口之间恢复焦点。
- 运行日志记录失败阶段和受限错误码。Server runtime、Chrome Bridge 和 Worker Bundle 同步升级。

## v0.22.381

- 全自动 Worker 只在任务写入或修正提示词时暂停开窗。空闲窗口误加载的提示词由该窗口清空，连续四次确认输入框为空后才可接待。
- Server runtime、Chrome Bridge 与 Worker Bundle / manifest 同步升级。Python package 和 Realtime Voice 协议保持不变。

## v0.22.376

- 发布 #1117 的 Linux Worker 版本一致性修复。保留 v0.22.375 标签，Server runtime、Chrome Bridge 与 Worker Bundle / manifest 同步升级；Python package 和 Realtime Voice 协议不变。

## v0.22.375

- 发布 #1047 的原生引用弹窗关闭修复。保留 v0.22.374 标签；Server runtime、Chrome Bridge、Worker Bundle / manifest 同步升级。Python package 和 Realtime Voice 协议不变。

## v0.22.374

- 保留已发布的 v0.22.373 标签不变。新版包含主分支最新的 Web Chat 与 Responses 运行契约声明。
- Server runtime、Chrome Bridge、Worker Bundle / manifest 同步升级；Python package 和 Realtime Voice 协议不变。

## v0.22.373

- Web Chat 插件自动使用改为按仓库/邮箱任务意图匹配，普通 JavaScript 技术讨论不会触发 GitHub/Gmail。
- 统一 Python、JavaScript 与原生快照代码卡片的语言标签、工具栏、复制和滚动布局。
- Responses 对未被 Worker 模型目录支持的外部文本模型，在默认模型已启用且未指定固定 Worker 时，沿用同一准入流程回退到 `default`；保留原始请求模型与回退诊断。
- Server runtime、Chrome Bridge、Worker Bundle / manifest 同步升级至 `0.22.373`；Python package 保持 `0.7.4`，Realtime Voice 协议不变。

## v0.22.323

- 修复 Web Chat GitHub 插件 Mode 2 规划请求在 AbortError / 空响应后的恢复：只接受同一请求、同一插件账户的可信原生 DOM 规划结果。
- 仅对已确认终止的 Mode 2 规划失败分配新请求 ID；保留已完成工具结果与持久化检查点，避免重复执行已成功的 GitHub 写入。
- 任务恢复失败时不再把可重试的规划错误误报为“可继续”，并增加五项专项回归测试。
- Server runtime、Chrome Bridge、Worker Bundle / manifest 同步升级至 `0.22.323`；Python package 保持 `0.7.4`，Realtime Voice 协议不变。


chat2api 同时包含服务端 Python 包、分层运行时/控制台、Chrome Bridge 和实时语音协议。它们是不同兼容面，**不再要求使用同一个版本号**，但必须通过统一契约明确各自含义。

## 当前版本面

- Python package：`0.7.4`
- Server runtime / console：`0.22.422`
- Chrome Bridge：`0.22.422`
- Chrome Bundle / manifest：`0.22.422`
- Realtime Voice protocol：`chat2api-live-v1`
- 生产入口：`app.entry:app`

## 为什么有多个版本号

`app/main.py` 是历史基础应用层，后续能力通过 `app/entry.py` 依序安装兼容补丁形成最终生产运行时。因此基础层中的旧 `APP_VERSION` 不能再被当作生产版本号。

各版本面的语义如下：

- **Python package version**：Python 发布/安装层版本，必须与 `app.__version__` 和 `pyproject.toml` 一致。
- **Server runtime / console version**：最终 `app.entry:app` 在全部兼容层安装完成后的运行时版本。
- **Chrome Bridge version**：服务端与浏览器扩展之间的兼容协议版本。
- **Chrome Bundle version**：`chrome_extension/manifest.json` 中实际交付的浏览器扩展包版本。
- **Realtime Voice protocol version**：外部实时语音客户端所依赖的 wire protocol 版本；当前为 chat2api 自定义协议，不等同于 OpenAI Realtime API wire protocol。

## 机器可读接口

生产服务提供：

```text
GET /version
```

当前正式契约的关键字段示例：

```json
{
  "object": "chat2api.version",
  "contract_version": 1,
  "server": {
    "package_version": "0.7.4",
    "runtime_version": "0.22.422",
    "expected_runtime_version": "0.22.422",
    "entrypoint": "app.entry:app",
    "runtime_aligned": true
  },
  "chrome_bridge": {
    "version": "0.22.422",
    "bundle_version": "0.22.422",
    "multimodal_revision": 85
  },
  "protocols": {
    "realtime_voice": "chat2api-live-v1"
  }
}
```

`runtime_aligned=false` 表示最终 FastAPI app 的实际版本与代码中声明的运行时契约出现漂移，应视为发布检查失败信号。

## 修改规则

以后涉及版本升级时必须同时遵守：

1. Python package 版本变化时，同步修改 `app/__init__.py` 和 `pyproject.toml`。
2. Chrome Bundle 发布时，以 `chrome_extension/manifest.json` 为真值，并同步 `app/runtime_contract.py` 中的 Bundle contract；wire protocol 仅在桥接协议兼容面变化时升级。
3. Server runtime / console 版本变化时，同步最新运行层和 `app/runtime_contract.py`。
4. Realtime wire protocol 只有在外部客户端协议兼容性发生变化时才升级，不随普通服务端修复自动升级。
5. `app/entry.py` 必须最后安装 `runtime_contract`，确保 `/version` 描述的是最终生产 app，而不是历史基础层。
6. README 只引用版本契约中的当前值，不再单独维护一套互相矛盾的“当前版本”。
7. `tests/test_runtime_contract.py` 必须保持通过，用来阻止 package、manifest、protocol 和文档再次漂移。
8. Worker 内容运行时升级时，bundle marker、content runtime contract、programmatic bootstrap 和 background runtime preflight 必须在同一次发布中对齐；如果采用兼容热修复并保持 manifest 版本不变，服务端 Worker 自动同步必须依据 `chrome_extension/` 路径变化强制刷新 Worker payload。涉及页面 MAIN-world 能力时还必须把 MAIN-world marker 纳入 runtime contract。
9. 自动处理 ChatGPT 页面弹窗只能执行无副作用的关闭/跳过动作；涉及授权、连接健康数据、付款、登录、验证、删除账号等动作必须保持人工确认，且 runtime preflight 必须把当前 UI hygiene revision 纳入完整性检查。

## v0.22.312

- Recover only a complete, same-request, owner-bound native JSON tool-planning snapshot after a Mode 1 page Fetch AbortError; keep Broker finality unchanged and continue to enforce the server-side read-only tool allowlist, OAuth binding and resource provenance.
- Recover the exact planner reservation after a server restart without redispatching an ambiguous request; never reuse provisional planner JSON as a user-visible final assistant answer.
- Keep the Web Chat composer in normal flex layout with a viewport-bounded scroll region so the input and account footer remain visible across browser resizing and zoom.
- Server runtime, Bridge, and Chrome Worker Bundle advance together to `0.22.312`; Python package `0.7.3` and the Voice wire protocol remain unchanged.

## v0.22.311

- Recover short text replies when ChatGPT's page-owned AbortSignal aborts after an explicit assistant SSE terminal: require the same stream, a unique native assistant Message ID, matching stable DOM text, and a server-committed final native snapshot acknowledgement.
- Restrict image-generation intent to the clause containing the creation verb and direct image object, preventing ordinary customer-service prompts that mention `[图片]` later from activating the 180-second media grace period.
- Remove the request-history operation column while retaining conversation viewing and log download.
- Add cross-origin iframe safe-fallback regression coverage: never read iframe documents/windows, and never expose credential-bearing, query/fragment-bearing, or non-HTTPS iframe URLs.
- Server runtime, Bridge, and Chrome Worker Bundle advance together to `0.22.311`; Python package `0.7.3` and the Voice wire protocol remain unchanged.

## v0.22.310

- Dot locally approved device screenshot and text requests with persistent single-use claims and revocation.
- Browser TURN relay admission, desktop user data directories and short-lease autosave.
- Durable bounded multi-agent dependency graph and native radio group acknowledgement consistency.
- Server, Bridge and Worker Bundle advance together; Python package and Voice wire protocol are unchanged.

## v0.22.309

- Dot encrypted app-environment checkpoint and commit-before-close.
- Opt-in receive-only desktop WebRTC transport with bounded ICE candidate admission and existing Dot task lease.
- Native ARIA disclosure component bound to its original panel.
- Optional durable dynamic multi-agent work allocation within selected read-only provider slots.
- Server, Bridge and Worker Bundle advance together to `0.22.309`; Python package and Voice wire protocol are unchanged.

## v0.22.308

- Dot desktop vision, encrypted independent workspace directory checkpoints and preview pacing.
- Provider-scoped read agents preserve durable evidence, pause and restart recovery.
- Native custom ARIA radio-group interactions.
- Server, Bridge and Worker Bundle advance together to `0.22.308`; Python package and Voice wire protocol are unchanged.

## v0.22.307

- Unified VP8/JPEG continuous frame relay and authenticated route renewal.
- First isolated offline Linux desktop runtime and browser checkpoint recovery.
- Server, Bridge and Worker Bundle advance together to `0.22.307`; Python package and Voice wire protocol are unchanged.

## v0.22.306

- Releases the merged native Canvas/WebGL VP8 stream with 4K bounds and keyframe recovery, Web Chat language detection and rich-content memory controls, and integrated Dot quotas, approvals, encrypted browser profile, Slack and preview features.
- Reject invalid replacement streams without retiring active sessions; reset an intra-batch gap at its recovery keyframe.
- Server, Bridge and Worker Bundle advance together; Python package and Voice wire protocol remain unchanged.

## v0.22.305

- Includes merged #979 durable cancellation, Voice transport recovery, SSE terminal replay and chunked native media fixes.
- Rotates bounded interactive media polling, pauses hidden tabs, and verifies exact release commit identity.
- Server, Bridge and Worker Bundle advance together to `0.22.305`; Python package and Voice wire protocol are unchanged.

## v0.22.304 compatibility hotfix

- Native Web Chat controls: typed, bounded checkbox/radio/range/select/disclosure and code-copy delivery, with legacy snapshot normalization and strict server/browser validation.
- Preserve individually SHA-256-verified image slots when other image identities in the same reply are incomplete; unverified slots remain placeholders.
- Align Worker and server text-budget accounting for interactive control labels.
- Keep the existing `0.22.304` Server/Bridge/manifest contract; the deployment Worker sync guard detects changed `chrome_extension/` paths and forces a Worker refresh without changing the wire protocol or manifest version.
- Worker native connected-app isolation v49 adds a fail-closed composer/app-picker preflight, injects a Worker-side no-native-app policy, and aborts/audits a detected native account-tool call. The post-detection abort is defense-in-depth, not proof that an upstream tool side effect was prevented; the Worker ChatGPT account must remain disconnected from GitHub and other external account apps.

## v0.22.300

- Web Chat 改为 HttpOnly 账户会话认证，用户登录后即可使用，不再要求在浏览器端创建、选择或保存 API Key。
- 管理后台“客户端配置”新增统一 Web Chat API Key 设置；密钥仅引用服务端托管 Key ID，不回显明文，并限制为超级管理员配置。
- 每个账户使用隐藏的内部身份 ID 隔离会话、附件、请求历史、租户和钱包归属；所有 Web Chat 请求统一使用服务端配置的共享 Key。
- 共享 Key 用量结算、配额预留、终态重放和重启恢复统一检查共享 Key 账本，同时保留旧版用户 Key 请求的历史结算兼容。
- Live Voice 使用账户会话与共享 Key，并在 WebSocket 握手及会话期间重新验证账户会话、共享 Key 和权限。
- Server runtime、Chrome Bridge、Worker Bundle / manifest 同步升级至 `0.22.300`；Python package 升级至 `0.7.3`。

## v0.22.299

- 修复 SSE 终态重放时先发布终态游标、后完成用量结算的风险；恢复路径必须先确认 API Key 账本结算持久化。
- 启动时恢复带有终态 Telemetry 的 reserved/committing 配额预留，再对账并清理过期预留。
- 加固 GPT-Live：一次性会话令牌限额与密钥撤销复核、每条输入最多 4 个附件、未确认输入队列上限、失败输入清理、同一多模态输入的用量去重。
- 修复 TTS 终态 Telemetry 已写入但用量回调短暂失败时的幂等重试。
- 引用来源跨工具事件窗口聚合并持久化；原生富内容消息也显示经过 URL 校验的来源卡片。
- 修复 Live Voice 文本输入在 Composer 更新缓慢时重复发送，以及覆盖用户未提交草稿的问题。
- Chrome Bundle 升级到 `0.22.299`，同步 Server Runtime、Bridge、manifest、runtime marker 和 preflight contract。

## v0.22.297

- 修复 `default` 请求在就绪 Worker 尚未验证具体模型时返回 503 的问题。
- 页面默认路由保留原生模型选择，省略推理强度时沿用当前页面设置。

## v0.22.296：Windows Worker 系统识别与统一版本契约

- Server runtime / console、Chrome Bridge 和 Chrome Bundle / manifest 统一升级至 `0.22.296`；Python package 保持 `0.7.2`。
- 修复 Windows Worker 系统识别：Chrome `runtime.getPlatformInfo()` 的 Windows OS token 为 `win`，扩展通过 `metadata.platform_os` 上报；管理页现在读取该字段并识别 `win/mac/linux`。
- 设备列表和 Worker 列表复用同一平台识别逻辑；Worker 公开 ID 继续显示 `ext_...`，不改变内部 Controller 身份和路由键。
- 增加 Windows 注册、WebSocket 状态上报及管理页平台 token 回归检查。
- 部署新版本后无需重新配对 Windows Worker；需刷新管理页确认 `win10-f` 显示 Windows。


## v0.22.168：Worker 工具中心和图片证据探针

- 服务端及 Chrome Worker bundle 统一升级为 `0.22.168`，Python package 版本保持 `0.7.1`。
- 新增 `Worker 工具` 管理页，可分别配置全局和单个 Worker 的 P0 图片、DOM 证据探针。
- 该诊断工具默认关闭。使用时先打开图片交付探针和聊天 DOM 探针，再发起新的图片相关请求。
- 文本聊天请求由 `request-v6`、专用图片请求由 `image-v3` 在真正的请求终态之前发送只读证据；成功与失败决策仍由原有控制器独占。
- `请求记录 → 查看对话 → 查看探针` 可跳转到证据时间线，`Worker 工具` 页面可通过请求 ID 下载诊断 ZIP。
- 证据不上传提示词正文、网页完整 HTML、图片字节或带签名的图片地址。单次运行事件和存储周期设有上限。
- 保留设计文档 `docs/worker-tools-probe-platform-design-v1.0.md`。网络、模型状态及选择器专项探针仍属于 P1，不能视为已实施。
- 新版首次启用需确认服务端版本和对应 Worker 版本均为 `0.22.168`，并在 TX03 实机复测。

## v0.22.169：P1 网络、模型与页面兼容探针

- Server Runtime / Console、Chrome Bridge、Worker Bundle 统一为 `0.22.169`；Python package 保持 `0.7.1`。
- 新增 `network_evidence_v1`：网络流是否出现、摘要事件数、字节数、终态存在性和未验证中断。
- 新增 `model_tool_state_v1`：模型选择器、推理控件、图片编辑及文件上传入口的选择器命中计数。
- 新增 `selector_compat_v1`：输入框、发送/停止按钮、聊天区与图片容器等页面结构计数。
- P1 三类探针沿用 P0 的管理员身份认证、请求归属、按 Worker 策略、最大事件数、证据 ZIP 和唯一请求终态控制权。
- 默认不启用；仅采集数值/布尔值，不保存 SSE 原文、登录信息、图片 URL 或整页 HTML。
- 详细范围、剩余 P2 工作和实机复测建议见 `docs/worker-tools-probe-implementation-status.md`。

## v0.22.170：图片生成结果交付、测试场恢复与可信媒体超时扩展

- 集成 #434、#435 和 #436：图片专用请求对不存在的 SSE 字段保留空值；后台测试场从服务端请求记录核对终态，浏览器连接中断后通过管理员权限恢复已归档图片。
- 生成图片归档于独立 FileStore；后台请求轮询只返回紧凑媒体标识，通过有权限的媒体接口加载，不再在状态查询中返回多 MB base64。
- 普通 Chat Completions 的同一 Worker 请求出现可信图片生成交接证据、且用户没有明确设置 timeout 时，原默认 300 秒超时可延长至 600 秒；普通文本及显式客户端超时不变。
- Worker request-v6 与服务端 RequestBroker 分别保持唯一终态决策权；图片交接标记、canvas 与探针事件不能直接产生 completed。
- 探针支持 60/120/240/480 秒检查点。TX03 实机仍需验证真实媒体、HTTP 完成、请求历史状态和客户端预览的一致性。


## v0.22.171：TX03 图片归属、天然尺寸捕获及自适应媒体超时修复

- 集成 PR #438：图片探针确认 1254×1254 blob 图片完成加载，但 DOM 显示尺寸不足 96px，旧提取器未能将其识别为本轮图片。仅在当前请求的可信图片工具交接后，允许天然宽高均不小于 256px 的新增主聊天区图片参与验证捕获。
- 继续排除侧边栏、用户上传、历史媒体及不可信来源；仅在图片实际传输并通过媒体验证后，由 request-v6 唯一请求控制器提交完成终态。
- 测试场普通对话模式取消硬编码的 timeout:300：普通文本默认 300 秒、可信图片生成交接使用原服务端 600 秒上限；图片专用接口保持显式 600 秒。
- 自动化回归、完整 CI、契约检查和生产镜像冒烟是合并与发布门槛；TX03 实机仍需验证实际图片字节交付与测试场预览。

## v0.22.172：TX03 图片处理命令误终态与媒体来源诊断修复

- 集成 PR #440：普通聊天请求明确要求生成图片时，如果网络终态内容是完整的本地 PIL 图片处理命令（例如 `bash -lc python ... /mnt/data/...png`），该命令不是图片实体，也不能作为 HTTP 200 成功图片回复。
- 唯一请求终态控制器 `request-v6` 在限定图像创建请求和确切 PIL 命令条件下继续验证本轮新增图片；成功必须有可传输的 PNG/JPEG/WebP/GIF 字节或合格来源。历史图片、用户上传及未校验的图像节点不予交付。
- 无法取得真实图片时以明确的错误终态结束，避免把构图代码误报为已生成图片。不会新增调度器，不会改变默认超时和独占终态决策权。
- 诊断补充图片主区域候选、提交前基线命中数、候选门槛排除数和传输失败统计，不记录完整 URL、网页 HTML 或图片原始数据。
- CI 增加 TX03 实例命令回归、原 Windows Worker 终态契约迁移；实机依旧需要验证 blob 图片字节真实传输、服务端状态以及测试场预览一致性。

## v0.22.173：生成图片同域转存与云对象存储配置

- 统一聊天流式与非流式图片交付：将 Markdown 的 Base64 raster 数据解析验证、归档到服务端，并以 chat2api 自身域名下的缩略图 URL 交付。任何尚未完成的内嵌图片数据不可逐字发送给下游客户端。
- 由 SQLite 管理转存媒体索引；将原图、384px WebP 缩略图分开保存。媒体下载需要不可猜测的随机令牌；服务端加密保存 S3 兼容云存储凭据，HTTP API 不回显密钥。
- 控制台新增“转存管理”：选择本地/S3 兼容对象存储、默认转存开关、归档统计及真实写入/读取测试。AWS S3、Cloudflare R2、MinIO 可通过 S3 兼容协议配置；其他云数据库和非 S3 后端尚未实现，未标为可用。
- 专用 /v1/images/generations 的 URL 返回使用自己归档的资源，而显式 response_format=b64_json 仍遵循兼容 API 语义。
- 注意：旧 FileStore 文件上传流程仍保留独立本地存储；已生成图片的旧版历史媒体不会自动追溯迁移。新云端存储需要管理员配置凭据并点击“测试存储连接”验证。
- 配套 mv3c Markdown 图片预览修复在 mv3c PR #17，缩略图点击时打开原图。两边应升级后实机交叉验证。
