# sshtm — SSH 常驻隧道管理器

> **仓库规则（最高优先级）：先完成全部操作（代码、文档、验证，以及 GitHub 仓库描述等外部设置），再提交（`git commit`）并推送到 GitHub 的 `main` 分支（`origin/main`）。每次修改都必须提交并推送；只本地修改不提交、只提交不推送，均视为未完成。**
>
> **面向用户和仓库访客的说明必须使用中文**，包括 GitHub 仓库描述、提交信息与说明、Release 说明、README、`docs/` 文档、界面与命令行文案、包元数据等；`AGENTS.md` 这类代理内部记录不受此限。

`sshtm` 是一个用 Python 编写的 SSH 常驻端口转发管理器：它把一组需要长期存活的 `ssh -R`（远程转发）、`ssh -L`（本地转发）和 `ssh -D`（SOCKS5 动态代理）隧道当作可运维的服务来管理，支持在界面或命令行中在线增删改、断线按退避策略自动重连，并把密码/口令保存在操作系统凭据库中。

当前版本：**0.1.0**。仓库地址：<https://github.com/xingchen-Forever/ssh-reverse-tunnel-manager>。

![隧道总览（浅色，Windows 原生标题栏）](docs/screenshots/tunnels-light.png)

| 浅色 | 深色 |
| --- | --- |
| ![浅色主题](docs/screenshots/tunnels-light.png) | ![深色主题](docs/screenshots/tunnels-dark.png) |

## 功能概览

### 桌面版（主入口）

- 基于 **PySide6（Qt 6.12）+ Qt Quick Controls 的官方 `FluentWinUI3` 风格**，使用 Windows 原生标题栏；按钮、输入框、页签、下拉框、开关、复选框、数值框、菜单、对话框、工具提示和列表项均使用该风格的现成控件，导航外壳、卡片、状态徽章和通知条由 QML 布局组合。界面文字使用系统默认字体，只有图标字形使用 Windows 自带图标字体。
- **隧道页**：四张统计卡；全部 / 运行中 / 重连中 / 已停用筛选；关键词搜索；按名称 / 状态 / 类型 / 添加时间排序；隧道卡片列表（状态徽章、启停开关、编辑、更多菜单）；行右键菜单与双击编辑；勾选多行后批量启用 / 停用 / 立即重连 / 删除；`Delete` 快捷删除；底部活动日志条可展开最近 7 条。
- **新建 / 编辑隧道对话框**：远程 `-R` / 本地 `-L` / 动态 `-D` 三种转发；主机 / `ssh_config` 别名（支持从已有隧道的主机中选择）、端口、用户名；监听与目标地址/端口；实时路径预览；自动 / Agent / 私钥 / 密码四种认证；可折叠的高级设置（SSH 配置文件、跳板机、主机密钥策略、known_hosts、保活间隔、保存后启用）；字段级行内校验，并自动滚动聚焦到第一个错误字段。
- **活动日志页**：按级别筛选、搜索、自动滚动、复制全部、清空内存显示；日志保留在本次运行的环形缓冲和滚动日志文件中。
- **设置页**：重连退避参数（带实时示例和范围校验）、浅色/深色主题即时预览、8 个预设强调色与 `#RRGGBB` 输入、开机自启动、关闭到托盘、已信任主机密钥、数据位置说明。
- **系统托盘**：开启关闭到托盘后，关闭窗口只隐藏界面，隧道保持在线；托盘菜单支持打开窗口、启停全部、立即重连全部和退出。
- 主题、强调色、字体和语义色说明见 [docs/gui.md](docs/gui.md#窗口与主题)。

### CLI 与守护进程

- 提供 `sshtm` 命令：本地配置管理、后台 JSON-RPC 控制接口、单服务端多隧道共享一条 SSH 连接、连接级与隧道级退避、主机密钥固定与校验。
- 支持密码、环境变量/文件凭据、私钥、OpenSSH 证书、ssh-agent、默认密钥、`ssh_config`、跳板链、ProxyCommand、GSSAPI、PKCS#11 和多种算法覆盖。
- 命令与配置分别见 [docs/operations.md](docs/operations.md) 和 [docs/configuration.md](docs/configuration.md)。

## 安装

要求 Python ≥ 3.11；当前版本在 **Windows 10 x64 + Python 3.15.3 + PySide6 6.12.1** 上实测。Linux/macOS 的 CLI 有兼容代码，但桌面版仅在 Windows 上验证。

```powershell
git clone https://github.com/xingchen-Forever/ssh-reverse-tunnel-manager.git
cd ssh-reverse-tunnel-manager
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
# 或者按项目内实测版本安装运行时与测试依赖：
.\.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
.\.venv\Scripts\sshtm.exe --version
```

运行时依赖：

| 依赖 | 用途 |
| --- | --- |
| `asyncssh`、`bcrypt` | SSH 协议、转发、加密 OpenSSH 私钥 |
| `tomlkit` | CLI 守护进程的 TOML 配置（保留注释） |
| `PySide6-Essentials` | 桌面 QML 运行时、Qt Quick Controls 与内置 `FluentWinUI3` 风格 |
| `keyring` | 把密码/口令保存到系统凭据库 |
| `pytest`、`pytest-asyncio` | 仅开发测试 |

- 桌面 QML 语法与内置 FluentWinUI3 风格来自 Qt 6.12；升级 Qt 时需要重新验证界面测试。
- 完整版本见 [requirements.lock.txt](requirements.lock.txt)。若 `pip install -e` 因缺少构建后端失败，先安装 `setuptools`，再执行带 `--no-build-isolation` 的安装命令。
- Windows 上 `python` 可能是应用商店占位别名；优先使用 `py -3` 或虚拟环境解释器。

## 启动桌面版

| 方式 | 命令 / 说明 |
| --- | --- |
| 批处理 | 双击或在 cmd 中运行 `start.bat [参数]`（优先 `.venv\Scripts\pythonw.exe`，无控制台窗口） |
| CLI 子命令 | `sshtm gui [--data-dir DIR] [--db PATH] [--log-level debug\|info\|warning\|error]` |
| 专用入口 | `sshtm-gui [同上参数]` |
| Python 模块 | `.\.venv\Scripts\python.exe -m sshtm.gui [同上参数]` |

`start.bat` 为纯 ASCII + CRLF，只做最小启动：切换到脚本目录，传入参数，然后无窗口启动。当前 `--version` 输出为 `sshtm 0.1.0`。首次运行需要在「设置」里决定是否开启开机自启动；它只在保存设置时写入当前用户的 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\sshtm` 项。

更完整的界面说明、截图、托盘行为与排障见 [docs/gui.md](docs/gui.md)。

## 安全模型

- **证书与密码分离**：ssh_config 别名只保存主机/端口/用户名/私钥路径等非敏感字段；桌面版的 SSH 密码与私钥口令只写入系统凭据库（Windows 凭据管理器，服务名 `sshtm.gui`，用户名是隧道 UUID），不写入数据库、设置文件、日志或错误消息。
- 桌面版默认 `strict` 主机密钥校验；`accept-new` 只在认证成功后记录指纹，之后指纹变化必须拒绝；`insecure` 需显式选择并显示风险提示。
- CLI 的密码/口令支持 `*_env` / `*_file` 等间接来源；若直接写入明文，保护依赖配置文件权限。控制接口只监听回环地址并需要随机令牌。
- 桌面版切换认证方式会丢弃旧方式的凭据；编辑时留空保留已存值；删除隧道时同时删除凭据库记录。

## 数据目录

桌面版默认数据目录：`%LOCALAPPDATA%\sshtm`（可用 `--data-dir` 或 `SSHTM_GUI_DATA_DIR` 覆盖）：

| 文件 | 内容 |
| --- | --- |
| `tunnels.sqlite3` | 桌面版隧道配置（非敏感字段） |
| `settings.json` | 重连策略、主题、强调色、关闭到托盘、开机自启动 |
| `known_hosts.json` | `accept-new` 信任指纹记录 |
| `logs/sshtm-gui.log` | 滚动日志文件（1 MB × 4） |

CLI 守护进程：

- 配置文件查找顺序：`--config` → `SSHTM_CONFIG` → `./sshtm.toml` → 用户配置目录（Windows `%APPDATA%\sshtm\config.toml`，其他平台 `~/.config/sshtm/config.toml`）。
- 状态目录查找顺序：`--state-dir` → `SSHTM_STATE_DIR` → Windows `%LOCALAPPDATA%\sshtm`（其他平台 `$XDG_STATE_HOME/sshtm` 或 `~/.local/state/sshtm`）。
- Windows 上桌面版与 CLI 的默认状态目录**是同一个目录**：桌面版文件名为 `tunnels.sqlite3`、`settings.json`、`logs/sshtm-gui.log`，CLI 文件名为 `daemon.json`、`control.token`、`daemon.lock`、`logs/sshtm.log` 等；两者都使用 `known_hosts.json`。若同时长期运行桌面版和 CLI 守护进程，建议给 CLI 指定独立的 `--state-dir`（例如 `%LOCALAPPDATA%\sshtm-cli`），并避免两套工具管理同一组端口。

## CLI 快速开始

CLI 与守护进程操作 TOML 配置，与桌面版 SQLite 的隧道配置互相独立。完整参数见 `sshtm <命令> --help`。

```powershell
# 1. 生成示例配置 sshtm.toml（已有文件时加 --force）
sshtm init

# 2. 添加服务端（密码从环境变量读取）
$env:VPS_SSH_PASSWORD = "your-password"
sshtm server add vps --host 203.0.113.10 --port 22 --user tunnel --password-env VPS_SSH_PASSWORD --host-key-policy accept-new

# 3. 添加一条远程转发：服务端 0.0.0.0:8080 → 运行 sshtm 的机器上的 127.0.0.1:8000
sshtm add web --server vps --type remote --listen 0.0.0.0:8080 --target 127.0.0.1:8000

# 4. 批量添加：服务端 8001-8010 分别转发到本机同号端口
sshtm add --server vps --ports 8001-8010 --listen-host 0.0.0.0 --target-host 127.0.0.1

# 5. 后台运行并查看状态
sshtm start
sshtm status
sshtm list --live

# 6. 常用操作
sshtm logs -n 50
sshtm disable web
sshtm enable web
sshtm restart-tunnel web
sshtm trust vps
sshtm stop
```

远程转发要让外部访问非回环地址时，服务端 sshd 需要允许 `AllowTcpForwarding` 和 `GatewayPorts`；客户端无法绕过服务端策略。

## 打包（可选）

[scripts/sshtm-gui.spec](scripts/sshtm-gui.spec) 提供 PyInstaller 打包配置，可配合 `pip install "pyinstaller>=6.13,<7"` 使用。该 spec 在 0.1.0 版本中未做实际构建验证，打包产物需要另行测试；发布前请确认 Qt QML 数据与 `PySide6` 插件已被正确收集完整。该选项目前不影响源码安装和 `start.bat` 运行。

## 文档

- [docs/README.md](docs/README.md)：文档索引与阅读顺序。
- [docs/gui.md](docs/gui.md)：桌面版界面、主题、托盘、自启动、凭据、测试与排障。
- [docs/architecture.md](docs/architecture.md)：桌面应用、CLI 守护进程、进程模型、状态机与核心设计。
- [docs/configuration.md](docs/configuration.md)：CLI 配置字段、凭据来源、ssh_config / 跳板机、主机密钥策略与批量 JSON。
- [docs/operations.md](docs/operations.md)：启动、日志、退出码、状态文件、常驻部署与排障。
- [AGENTS.md](AGENTS.md)：给编码代理与贡献者的开发规范、测试要求和提交流程。
- [sshtm.example.toml](sshtm.example.toml)：可运行的示例配置。

## 开发与测试

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"

# 全量测试
.\.venv\Scripts\python.exe -m pytest -q

# 仅 GUI 数据层与引擎
.\.venv\Scripts\python.exe -m pytest tests\test_gui_store.py tests\test_gui_engine.py -q

# 仅 QML 界面与桥接（模块会自动固定为离屏 Qt）
.\.venv\Scripts\python.exe -m pytest tests\test_gui_qml.py -q
```

- 桌面引擎测试使用真实 `asyncssh` 测试服务端与回显服务，覆盖 remote / local / dynamic 转发、自愈、退避、信任记录等。
- QML 测试加载真实的 `Main.qml`、全部页面与 `QmlBridge`，使用内存假 keyring，不读写真实凭据库。
- OpenSSH 集成测试需要 `sshd.exe`；未设置 `SSHTM_TEST_SSHD` 时自动跳过，详见 [AGENTS.md](AGENTS.md)。

## 已知限制

- 桌面版只在 Windows 10 + Python 3.15.3 + PySide6 6.12.1 上验证；依赖 Windows 原生标题栏、凭据管理器、注册表启动项和系统托盘。Linux/macOS 的桌面表现未验证。
- 桌面版每条启用隧道使用一条独立 SSH 连接；CLI 守护进程按服务端共享连接。两种模型不要混用同一组端口。
- 桌面版 Agent 认证需要可用的 `SSH_AUTH_SOCK`；Windows 原生 OpenSSH agent 的命名管道尚未在桌面版适配，可使用私钥文件或 `auto` 模式。
- 不支持纯交互式 OTP/键盘交互挑战；密码认证包含 keyboard-interactive 密码回退。
- PyInstaller 打包配置未在当前版本完成构建验证（见上文「打包」）。
- 当前仓库**尚未选定开源许可证**；在添加 LICENSE 之前默认保留所有权利。第三方依赖（Qt/PySide6、asyncssh 等）按其各自许可证分发，公开分发前请确认合规。
