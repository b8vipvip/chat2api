# chat2api

## 当前版本与运行契约

- Python package：`0.7.4`
- Server runtime / console：`0.22.400`
- Chrome Bridge：`0.22.400`
- 用户控制台：`/console`
- 运行中的服务端可通过 `GET /version` 查询服务器运行时、Chrome Bridge 与功能契约版本。
- 完整版本规则见 `docs/VERSIONING.md`。

语音生成与语音对话由当前运行时能力与 Worker 能力协同提供，具体可用状态以控制台和 `/version` 返回的能力契约为准。

## 在「Worker 管理」中添加设备和 Worker

1. 点击「新增设备」，填写名称并选择 Linux 或 Windows。此时设备下有 0 个 Worker。
2. Linux 主机首次安装时，在「未安装」旁点击「复制命令」，在对应主机执行一次。安装登记凭据只用于这台主机。需要代理时可在设备行单独设置。
3. 在设备行点击「新增 Worker」。每个 Worker 都有独立的授权码，可从 Worker 行复制。
4. Windows 在对应的 Chrome 配置文件中填写授权码，每个 Worker 使用独立的配置文件。Linux 由已安装的 Agent 通过一次性票据自动绑定。主机离线或尚未安装时，新建的记录会保留到 Agent 连接。

授权成功后仍需分别登录各 Worker 的 ChatGPT 账号。请勿将授权码或安装命令粘贴到公开日志中。

## 隐私、版权与使用限制协议

**Copyright © 2026 b8vipvip. All Rights Reserved.**

本仓库及其中包含的源代码、程序、脚本、扩展、文档、界面、设计、配置、构建产物及其他相关内容（以下统称“本项目”）均保留全部权利。

### 1. 隐私与安全

使用、测试或部署本项目时，应自行妥善保护账号、密码、API Key、Token、Cookie、配对码、浏览器登录状态、日志及其他可能涉及个人、账号或业务的数据。

未经相关权利人明确授权，不得收集、公开、传播、出售或以其他方式处理他人的个人信息、账号凭据、私密数据或业务数据。

### 2. 禁止未经授权的二次开发

除非事先取得版权所有者的**明确书面许可**，任何个人、组织或企业均不得基于本项目进行二次开发，包括但不限于：

- 修改、改编、重构或制作衍生版本；
- 将本项目全部或部分代码复制、移植、合并到其他项目；
- 以本项目为基础开发插件、客户端、服务端、SaaS、API 服务或其他衍生产品；
- 对本项目进行再发布、再许可、镜像分发或以其他形式向第三方提供。

### 3. 禁止未经授权的商业用途

除非事先取得版权所有者的**明确书面许可**，不得将本项目全部或部分内容直接或间接用于任何商业目的，包括但不限于：

- 收费软件、付费服务、订阅服务或 SaaS；
- 商业部署、代部署、代运营、技术服务或解决方案交付；
- 销售、出租、转售、授权或捆绑销售；
- 为企业、客户或其他第三方提供以本项目为基础的营利性服务；
- 通过广告、会员、佣金、增值服务或其他方式利用本项目直接或间接获利。

### 4. GitHub 平台上的查看与 Fork

本仓库当前公开托管于 GitHub。GitHub 服务条款可能赋予 GitHub 及 GitHub 用户为提供和使用 GitHub 服务所必需的查看、展示、存储及 Fork 等平台内权利。

**GitHub 平台允许的查看或 Fork 不代表版权所有者授予二次开发、商业使用、再发布、再许可或独立分发许可。** 除 GitHub 服务条款要求的必要平台权利以及适用法律另有规定外，本项目的其他权利均由版权所有者保留。

### 5. 授权

如需进行二次开发、商业使用、集成、分发或获得其他授权，请事先联系版权所有者并取得明确的书面许可。

未取得书面许可，不得将沉默、公开可访问、能够下载源代码、能够 Fork 仓库或能够阅读代码解释为授权。

### 6. 免责声明

本项目按“现状”提供，不对适销性、特定用途适用性、持续可用性、准确性或无错误作任何明示或默示保证。在适用法律允许的最大范围内，版权所有者不对因使用、部署、修改或依赖本项目而产生的任何直接或间接损失承担责任。

### 7. 权利保留

**除本协议明确授予以及 GitHub 服务条款或适用法律要求的权利外，所有权利均予保留。未经书面许可，禁止二次开发及商业用途。**

---

> 本 README 为本项目的版权、隐私与使用限制声明，不构成开源许可证。若本声明与 GitHub 对公开仓库强制适用的平台条款发生冲突，以 GitHub 平台条款在其适用范围内为准；这不当然扩大任何平台外的使用授权。


## Optional Dot compute runner

Dot browser/code/desktop execution uses a separately installed, operator-owned runner.
The Web Chat API container only receives its Unix socket (read-only directory mount);
it must never receive the Docker socket. See [Dot compute runner setup](docs/DOT_COMPUTE_RUNNER.md)
for gVisor, pinned images, encrypted persistent state, and socket configuration.
