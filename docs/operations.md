# 运维与排障手册

> 仓库规则：先完成全部操作，再提交并推送到 `origin/main`；每次修改都必须提交并推送。面向用户和仓库访客的说明必须使用中文（`AGENTS.md` 这类代理内部记录不受此限）。

本手册面向 **CLI 守护进程**（`sshtm run/start/...`）以及同目录下的 CLI 命令。桌面版（`sshtm gui`）的界面、托盘、开机自启动和凭据库行为见 [gui.md](gui.md)。完整配置字段见 [configuration.md](configuration.md)。

## 日常操作速查

```powershell
sshtm gui                                   # 打开桌面版（主入口）
sshtm init                                  # 生成示例配置；已存在时加 --force
sshtm check                                 # 校验配置；--strict 同时检查凭据文件和环境变量
sshtm check --strict                        # 示例配置里的 password_env 等会按当前环境检查
sshtm start                                 # 后台启动守护进程
sshtm status                                # 运行概览与各服务端/隧道状态
sshtm list --live                           # 隧道清单 + 实时状态
sshtm logs -n 100                           # 最近日志（在线时读内存环，离线时读日志文件尾部）
sshtm logs --level error -n 50              # 只读某级别及以上
sshtm stop                                  # 优雅停止并释放全部转发
sshtm restart                               # 重新读取配置并后台启动
sshtm reconnect [SERVER]                    # 立即重连（跳过退避）
sshtm restart-tunnel ID                     # 只重建某条隧道的转发
sshtm disable ID... / sshtm enable ID...    # 批量停用 / 启用
sshtm remove ID... | --server S --all | --all   # 批量删除
sshtm update ID --listen-port 9000          # 修改部分路段字段
sshtm server list | sshtm server update ID ... | sshtm server remove ID [--force]
sshtm trust SERVER | sshtm untrust SERVER
sshtm version                                # 版本
sshtm --version                              # 版本（全局参数）
```

- `sshtm` 全局参数 `--config`、`--state-dir`、`--json`、`--port` 可放在子命令之前或之后；`--json` 适合脚本解析。
- Windows 批处理包装：[scripts/sshtm.bat](../scripts/sshtm.bat) 透传参数；[scripts/start.bat](../scripts/start.bat)、`status.bat`、`stop.bat`、`restart.bat` 是 CLI 命令的快捷入口（不是桌面版启动脚本；桌面版请用根目录 [start.bat](../start.bat)）。
- 成功输出（`--json`）为 `{"ok": true, "result": ...}` 或命令特定的 JSON；失败时输出 `{"ok": false, "error": {"code", "message", "details"}}` 并返回对应退出码。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 成功 |
| 1 | 一般错误（`init` 目标已存在、启动失败等） |
| 2 | 配置错误（TOML 语法错误、字段校验失败、`run`/`start` 参数非法） |
| 3 | 守护进程未运行（需要运行中守护进程的命令） |
| 4 | 守护进程已在运行（状态目录冲突） |
| 5 | 请求被拒绝：校验失败、ID 冲突、引用不存在、`batch` 部分失败 |
| 6 | 等待守护进程就绪或停止超时 |

`status`、`stop`、`reconnect` 等命令在守护进程未运行时返回 3；`check`、`list`、`logs` 等可以离线读取配置或日志的命令通常不需要守护进程。

## 运行文件

状态目录默认：Windows `%LOCALAPPDATA%\sshtm`；其他平台 `$XDG_STATE_HOME/sshtm` 或 `~/.local/state/sshtm`。可用 `--state-dir` / `SSHTM_STATE_DIR` 覆盖。

| 文件 | 说明 |
| --- | --- |
| `daemon.json` | 运行中守护进程的控制地址、PID、启动时间和配置文件路径；正常退出时删除 |
| `control.token` | 本次启动随机生成的 32 字节 URL-safe 控制令牌；正常退出时删除 |
| `daemon.lock` | PID 锁文件；异常退出后若 PID 不存在会自动接管 |
| `known_hosts.json` | `accept-new` 策略记录的主机指纹（`host:port` → algorithm / fingerprint / recorded_at） |
| `logs/sshtm.log` | 守护进程日志（追加写入；当前不自动轮转） |
| `logs/daemon.stderr.log` | 后台启动的子进程标准错误输出（启动阶段异常栈等） |

注意：

- Windows 上桌面版默认也使用 `%LOCALAPPDATA%\sshtm`。桌面版使用 `tunnels.sqlite3`、`settings.json`、`logs/sshtm-gui.log`，CLI 使用 `daemon.json`、`control.token`、`daemon.lock`、`logs/sshtm.log` 等；两者都会占用 `known_hosts.json`。同时长期使用时，请给 CLI 指定独立的状态目录，例如 `%LOCALAPPDATA%\sshtm-cli`，并避免两个入口管理同一组端口。
- CLI 守护进程的日志不自动轮转。长期运行时可以先 `sshtm stop`，归档 `logs/sshtm.log`，再 `sshtm start`；不要依赖运行中的进程自动切分文件。
- 桌面版日志使用滚动文件处理器（单文件 1 MB，保留 4 个文件），位于桌面版数据目录的 `logs/sshtm-gui.log`。

## 常驻部署建议

- **桌面版**：直接运行 `start.bat` 或 `sshtm gui`。设置页的「开机自动启动」会写 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\sshtm`（使用当前解释器/打包 exe）；平时可开启「关闭窗口时最小化到系统托盘」，从托盘退出才释放隧道。默认关闭窗口即停止全部转发。
- **CLI 后台运行**：`sshtm start` 以脱离控制台、无窗口的方式启动独立守护进程（Windows 使用 `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`）；关闭启动它的终端不会结束守护进程。`sshtm status` 可查看 PID 与 `config_path`。
- **需要登录自动启动 CLI**：可将 `scripts\start.bat` 或等价命令（含绝对路径的 `--config`）放入任务计划程序的登录触发器或 `shell:startup`。进程内部只负责连接/隧道的自愈；守护进程本身退出后需重新执行 `sshtm start`，如需进程崩溃自动重启可在任务计划程序中配置。
- **环境变量**：`start` 启动的守护进程继承启动终端的环境变量。使用 `--password-env`、`--passphrase-env` 或配置里的 `*_env` 时，确保变量在 `sshtm start` 时的环境中已经存在；也可以在配置中用 `*_file`。
- **多实例**：每套实例使用不同的 `--config` 与 `--state-dir`（必要时用 `--port` 覆盖控制端口）。目标端口也不能重叠。
- **控制接口**：只监听回环地址。不要把 `daemon.port` 转发到公网；需要脚本控制时优先通过本机 `sshtm` 命令或带 `X-Sshtm-Token` 的 `POST /rpc`。

## 排障手册

先查看 `sshtm status --json` 中的 `state`、`last_error.category`、`next_retry` 与 `bound_port`，再看 `sshtm logs -n 100`，最后核对配置与网络。错误类别定义见 [architecture.md](architecture.md#错误分类)。

| 现象 | 常见原因 | 处理 |
| --- | --- | --- |
| 服务端 `retrying`，`auth` | 密码/口令错误、私钥不被接受、认证方式被服务端禁用 | 核对 `user` 与凭据来源；检查 `preferred_auth`、服务端 `authorized_keys` / 认证配置；用 `server update` 修正后自动重连 |
| `config_error`，消息提到环境变量 | `password_env` / `passphrase_env` 指向的变量在守护进程环境中不存在 | 在启动守护进程的环境中设置变量后重启，或改用 `*_file` |
| `config_error`，消息提到文件/口令 | 密码/口令文件路径错误、内容为空、加密私钥缺少口令、known_hosts 不可读 | 修正路径和内容；加密私钥必须提供 `passphrase*` |
| `host_key` | strict 模式下主机未知或指纹不匹配；accept-new 下指纹变化 | 核对服务端主机密钥。确认变更可信后，用 `sshtm trust SERVER` 更新首次信任记录，或更新 known_hosts 文件；否则排查中间人 |
| `refused` | 服务端未监听该端口或防火墙拒绝 | 检查服务端 sshd 的监听地址、端口和防火墙 |
| `timeout` | 网络不可达、握手被丢包、跳板机不可达 | 检查网络与跳板；必要时增大 `connect_timeout` |
| `kex` | 客户端和服务端没有共同算法 | 检查 `kex_algs` / `server_host_key_algs` 等覆盖项 |
| 服务端 `connected`，某隧道 `retrying` 且 `forward_failed` | 远端端口被占用；sshd 禁止转发或不允许该监听地址 | 查看日志中的隧道 ID；释放端口或更换端口；检查服务端 `AllowTcpForwarding`、`GatewayPorts`、`PermitListen` |
| 隧道 `active`，但外部无法访问 remote 监听地址 | `GatewayPorts no` 导致只监听回环 | 服务端设置 `GatewayPorts yes` / `clientspecified` 并重载；客户端无法绕过 |
| 隧道 `active`，目标连接失败 | `remote` 的目标写成了服务端视角，或目标服务未运行 | `remote` 的目标从运行 sshtm 的机器视角可达；`local` 的目标从服务端视角可达 |
| 连接反复断开重连 | 网络不稳定或保活判定过严 | 适当增大 `keepalive_interval` / `keepalive_count_max` 或查看退避日志是否递增 |
| 所有隧道同时失败且类别 `connection_lost` | 所属 SSH 连接断开（服务端重启/网络中断） | 等待自动重连；日志中应出现重连间隔；检查连接是否被中间设备断开 |
| `status` 返回退出码 3 | 守护进程未运行、已停止或进程被结束 | 查看 `logs/daemon.stderr.log` 后执行 `sshtm start` |
| 启动提示状态目录已有守护进程 | 同一状态目录被另一个配置的守护进程占用 | 使用不同的 `--state-dir` |
| 在线修改未生效 | 修改了另一个配置文件/实例，或手工修改文件后未重启 | 核对 `sshtm status` 中的 `config_path`；手工修改后执行 `sshtm restart` |
| 控制端口冲突 | `daemon.port` 被其他程序占用或另一守护进程占用 | 使用 `sshtm start --port 其他端口` 或修改配置 |
| 日志过大 | CLI 日志不自动轮转 | 先停止再归档日志，然后重新启动 |

常用诊断命令：

```powershell
# 完整状态（含各隧道）
sshtm status --json | ConvertFrom-Json | ConvertTo-Json -Depth 6

# 校验配置并检查凭据引用（环境变量必须在当前 shell 中存在）
sshtm check --strict

# 只查看错误日志
sshtm logs --level error -n 50

# 手动验证服务端转发能力（OpenSSH 客户端，独立于 sshtm 排查）
ssh -N -R 127.0.0.1:18080:127.0.0.1:80 -o ExitOnForwardFailure=yes user@host
```

## 安全建议

- 配置文件中不要写明文密码/口令；优先 `*_env` 或仅当前用户可读的 `*_file` 文件。Windows 上可用 `icacls` 去掉继承并仅授予当前用户。
- 高安全环境使用 `host_key_policy = "strict"` 并预置 known_hosts；`accept-new` 只在首次认证成功后记录，`insecure` 仅用于隔离测试。
- 控制接口只监听回环地址并要求随机令牌；不要把控制端口暴露到网络。
- 远程转发默认监听 `127.0.0.1`；需要对外监听时，由服务端 `GatewayPorts` 与防火墙共同限定暴露面。
- 日志、`status` 和 `get_config` 输出会屏蔽密码/口令；配置文件中的明文密码仍需依赖文件权限保护。
- 不要把真实私钥或带明文密码的配置文件加入 Git。`.gitignore` 已排除 `sshtm.toml`、`*.local.toml`、`secrets/`、私钥文件名、日志和常见运行产物。
- 与桌面版共用默认状态目录时，`known_hosts.json` 会同时被两个进程读取和写入；如果同时运行 CLI 与桌面版，建议将 CLI 隔离开。
