# Worker 诊断与运维工具中心：资源占用取证

## 目标

Worker 工具页面采用工具目录 + 独立工具面板。管理员每次只选择并运行一个工具；页面加载、刷新、切换工具只读取 Worker 状态和历史记录，不自动启动诊断任务。

当前工具入口：

- **资源占用取证**：Linux 主机和进程资源证据，独立运行、独立版本、独立 ZIP。
- **原生页面诊断**：按请求 ID 或 ChatGPT 历史链接采集页面证据。
- **请求过程探针**：按全局 / Worker 策略作用于新请求，不由本页自动触发。

未来新增 CPU、磁盘、网络、Chrome 页面生命周期、自动修复等工具时，应增加独立工具卡片、执行面板、服务端 API 和版本/权限约束，不把所有采集器串成一次“全量诊断”。

## 资源占用取证内容

单次执行采集：

- /proc/meminfo、/proc/vmstat、/proc/pressure/{memory,cpu,io}、Load Average、短采样 CPU 使用率、根文件系统空间。
- 重点进程 RSS、PSS、USS、SwapPss、线程数、状态、父 PID、CPU 百分比；Chrome 子进程按 browser / renderer / gpu / utility / zygote / crashpad 等类别汇总。
- Chrome cgroup memory.current、memory.peak、memory.events、memory.stat。
- Worker Agent、Chrome、Xray、Xvfb 的 systemd MemoryCurrent、MemoryPeak、重启次数、任务数、CPU 时间和服务状态。
- CDP 可达性、页面 / Worker target 数量及脱敏后的 target 类型；不保存标题、会话 URL 或会话 ID。
- 当前及上一启动周期的内核 OOM、blocked task、I/O、文件系统、NVMe、soft/hard lockup 事件；systemd-oomd 记录和 boot 列表。
- 服务端最近 120 次 Worker 资源心跳（约 30 分钟、约 15 秒一条），用于恢复重启前的资源趋势。

## 隐私和安全

- 仅管理员 API / 管理员会话可创建任务、查看记录和下载 ZIP。
- Worker 端只接受固定命令和固定 helper action；不接受任意 Shell、路径、URL 或用户代码。
- 独立采集脚本通过服务端 manifest 下载，校验工具 ID、来源、版本、字节数、SHA-256 和 Python 语法后原子安装。
- 不采集原始进程命令行、环境变量、浏览器标题、会话 ID、Cookie、浏览器配置目录文件或网络请求正文。
- 资源取证只读，不重启 Chrome、Xvfb、Xray，不改变 Worker 窗口数量，不抢占请求窗口，不执行原生页面诊断或请求探针。
- 服务端保存独立任务记录和 ZIP；任务不会改变请求终态或 Worker 请求队列。

## 首次启用

1. 在「Worker 管理」将目标 Linux Worker 更新到 device controller revision **r128**。这是一次性兼容层升级，提供独立资源工具的命令分发和固定 helper action。
2. 回到「Worker 工具 → 资源占用取证」，选择目标 Worker。
3. 点击「更新诊断工具」。该操作只安装 / 更新资源采集脚本，并验证 SHA-256；不重启 Chrome。
4. 点击「开始资源取证」。完成后在运行记录中点击「导出 ZIP」。
5. 将 ZIP 原样提供给维护人员分析。

若 Worker 离线，页面仍可查看服务端已保留的心跳历史，但不能执行即时取证。若控制器版本低于 r128，页面会提示先升级 Worker 控制器。

## 诊断包结构

- manifest.json：任务、Worker、工具版本、文件 SHA-256。
- worker-resource-diagnostic.json：完整结构化快照。
- host-resources.json：主机内存、Swap、CPU、PSI、磁盘、cgroup。
- process-memory.json：高内存进程 RSS / PSS / USS。
- chrome-process-memory.json：Chrome 子进程分类和 PSS 汇总。
- chrome-targets.json：CDP 可达性和脱敏后的页面 target 计数。
- systemd-memory.json：服务级资源统计。
- kernel-events.json：当前 / 上一启动周期的内核和 OOM 证据。
- server-heartbeat-history.json：服务端持久化的最近资源心跳。
- README.txt：采集范围和隐私说明。

## 解释边界

单次采样能定位“当前哪个进程占用最多”，心跳历史能还原最近约 30 分钟的内存压力趋势，cgroup 和内核日志能识别部分 OOM / 阻塞原因。若设备在没有持久化 journald 的情况下已经重启，或故障发生前 Worker 长时间无法上报，某些历史峰值仍可能不可恢复；诊断包应明确标注缺失证据，不推断为“没有发生 OOM”。


## 设备级持续监控与单按钮启停（r130）

资源占用取证现采用设备级监控会话：按钮空闲时显示“启动”，监控运行时同一个按钮显示“停止监控”。不再提供独立的“停止工具运行”按钮，也不在记录表格中提供第二套停止入口。

监控范围是整台 Linux 设备：
- 主机 CPU 使用率、load、CPU/Memory/I/O PSI；
- MemAvailable、Swap、根分区容量；
- /proc/vmstat 中的换页、major fault、direct reclaim 与 OOM 累计计数；
- 所有 chat2api-chrome*、chat2api-xvfb*、Worker Agent 与 Xray cgroup 的内存和 memory.events；
- 停止监控时补采全设备进程 RSS/PSS/USS、内核 OOM/阻塞/I/O 错误与 systemd-oomd 事件。

Chrome 进程、Chrome cgroup 和 CDP 标签页只作为资源归因辅助数据，不能限制监控范围。监控样本由设备控制器心跳提供，约每 15 秒一条；每个会话最多保存 720 条（约 3 小时），超过时自动停止并生成证据包。服务器重启导致会话中断时，保留已采样数据并生成部分证据包。

本次设备级 CPU、vmstat 和所有 slot cgroup 心跳字段要求 Linux Worker Device Controller r130。资源诊断脚本仍通过独立 SHA-256 更新；控制器版本不满足 r130 时，界面会阻止启动，避免把旧版的局部数据误报为完整设备监控。


### 多 slot 设备身份归并

同一物理设备上的各 Worker slot 共用主控制器的 host heartbeat。资源监控以 controller_worker_id 作为设备锁和心跳来源，避免选择非主 slot 时失去整机指标，也避免从两个 slot 同时启动重复的整机监控。每个 slot 的历史心跳保存主机 CPU/PSI/磁盘/vmstat 与所有 chat2api slot cgroup 计数。
