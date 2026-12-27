# 配置参考（CLI 守护进程）

> 仓库规则：先完成全部操作，再提交并推送到 `origin/main`；每次修改都必须提交并推送。面向用户和仓库访客的说明必须使用中文（`AGENTS.md` 这类代理内部记录不受此限）。

CLI 守护进程的配置是 TOML 文件，包含 `[daemon]`、`[servers.<id>]` 和 `[tunnels.<id>]` 三段。完整可运行示例见 [sshtm.example.toml](../sshtm.example.toml)，也可以通过 `sshtm init` 生成。**桌面版不使用 TOML，而是使用 SQLite + `settings.json`**，详见 [gui.md](gui.md)。

## 文件位置

配置文件按以下顺序查找，先找到者生效：

1. `--config PATH`
2. 环境变量 `SSHTM_CONFIG`
3. 当前目录的 `./sshtm.toml`（存在时）
4. 用户配置目录：Windows `%APPDATA%\sshtm\config.toml`；其他平台 `$XDG_CONFIG_HOME/sshtm/config.toml` 或 `~/.config/sshtm/config.toml`

运行状态目录：

1. `--state-dir DIR`
2. 环境变量 `SSHTM_STATE_DIR`
3. 默认：Windows `%LOCALAPPDATA%\sshtm`；其他平台 `$XDG_STATE_HOME/sshtm` 或 `~/.local/state/sshtm`

一个守护进程对应一个配置文件和一个状态目录。状态目录被另一个守护进程占用时 `start` 会报告冲突；用不同的 `--config` 与 `--state-dir` 可运行多套实例。

> Windows 上桌面版默认也使用 `%LOCALAPPDATA%\sshtm` 作为数据目录，但文件名不同；两者都会使用 `known_hosts.json`。同时长期运行时，请给 CLI 单独指定 `--state-dir`，例如 `%LOCALAPPDATA%\sshtm-cli`。

## `[daemon]`

| 字段 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `host` | string | `"127.0.0.1"` | 控制接口监听地址，只允许 `127.0.0.1`、`localhost`、`::1` |
| `port` | int | `17321` | 控制接口端口（1–65535）；命令行 `--port` 可覆盖 |
| `log_level` | string | `"info"` | `debug` / `info` / `warning` / `error` |
| `reconnect_min_delay` | float | `1.0` | 连接退避的起始等待（秒） |
| `reconnect_max_delay` | float | `30.0` | 退避上限（秒），不得小于 `reconnect_min_delay` |
| `reconnect_factor` | float | `2.0` | 退避倍数，≥ 1.0 |
| `reconnect_jitter` | float | `0.2` | 抖动比例，0.0–1.0 |
| `stable_after` | float | `10.0` | 连接存活达到该秒数后，下次断开时重置退避计数；否则继续递增 |

退避公式（`failures` 从 0 开始）：

```text
raw   = min(reconnect_max_delay, reconnect_min_delay * reconnect_factor ** failures)
delay = raw * uniform(1 - reconnect_jitter, 1 + reconnect_jitter)
```

服务端连接和单条隧道的建立各自维护退避计数。`sshtm reconnect` 或在线修改服务端配置会重置该服务端的退避并触发重新连接。桌面设置页使用相同公式但独立配置（默认稳定判定 8.0 秒），见 [gui.md](gui.md)。

## `[servers.<id>]`

`<id>` 是服务端标识：字母、数字、下划线、点、短横线，以字母或数字开头，最长 64 字符；服务端 ID 与隧道 ID 各自在自己的命名空间内不区分大小写唯一。

### 连接目标

| 字段 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `host` | string | 必填 | 主机名、IP 或 `ssh_config` 的 `Host` 别名 |
| `port` | int | 省略 | SSH 端口。省略时使用 `ssh_config` 的 `Port` 再否则 22；显式值（含显式写 22）始终覆盖 ssh_config |
| `user` | string | 省略 | SSH 用户名。省略时使用 `ssh_config` 的 `User` 再否则当前登录用户 |
| `description` | string | 省略 | 备注，不参与连接 |

### 凭据

一个服务端可以同时配置多种凭据来源，按认证偏好与服务器允许的方法尝试。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `password` | string | 明文登录密码（不推荐写入配置文件） |
| `password_env` | string | 保存密码的环境变量**名称**，从守护进程进程环境读取 |
| `password_file` | string | UTF-8 密码文件路径，读取时去除末尾一个换行 |
| `key_files` | string[] | 私钥文件列表（OpenSSH / PEM / PKCS#8）；`~` 和环境变量会展开 |
| `certificate_files` | string[] | OpenSSH 用户证书（`*-cert.pub`）；也可按 `<私钥>-cert.pub` 命名让 asyncssh 自动配对 |
| `passphrase` | string | 私钥口令明文（不推荐） |
| `passphrase_env` | string | 保存私钥口令的环境变量名称 |
| `passphrase_file` | string | 私钥口令文件路径 |
| `use_agent` | bool | 默认 `true`，尝试 ssh-agent 中的密钥 |
| `agent_path` | string | 自定义 agent 套接字/命名管道路径；省略时由 asyncssh 按平台查找 |
| `use_default_keys` | bool | 默认 `true`；未配置显式密钥时尝试 `~/.ssh/id_*` 默认密钥 |
| `identities_only` | bool | 默认 `false`。为 `true` 时：有显式密钥则禁用 agent；无显式密钥则禁用 agent 身份，仅使用显式来源 |
| `preferred_auth` | string[] | 认证方法顺序：`agent`、`publickey`、`password`、`keyboard-interactive`、`gssapi` |
| `password_only` | bool | 默认 `false`。为 `true` 时仅尝试密码与 keyboard-interactive 密码回退，不回退到 agent/密钥。桌面版的「密码」认证使用此模式 |
| `gssapi` | bool | 默认 `false`；启用 GSSAPI，需要安装可选的 `gssapi` 依赖 |
| `gss_host` | string | GSSAPI 目标主机名 |
| `pkcs11_provider` | string | PKCS#11 提供者库路径，透传给 asyncssh |
| `pkcs11_pin` | string | PKCS#11 PIN；输出、状态与日志中脱敏 |

凭据解析规则：

- 密码优先级：`password` > `password_file` > `password_env`；口令同理。同一类来源配置多个时只使用优先级最高的。
- `password_env` / `passphrase_env` 指向的变量在守护进程环境中不存在时，连接失败并记录 `config_error`，错误信息包含缺失变量名。
- 私钥有口令时必须提供某个 `passphrase*` 来源；口令错误归为 `auth`。
- 服务端证书需要由受信任 CA 签发，且在 `authorized_keys` 中配置了对应 `cert-authority`、`principals` 匹配登录用户并允许端口转发。

### ssh_config、跳板机与代理

| 字段 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `ssh_config` | string[] | 省略 | 省略时读取默认 `~/.ssh/config`；非空列表只读取这些文件；空数组 `[]`（CLI：`--ssh-config ""`）完全不读取 ssh_config |
| `proxy_jump` | string | 省略 | 跳板链 `[user@]host[:port][,[user@]host[:port]...]`；IPv6 写成 `[addr]:port`，每一跳由前序连接承载 |
| `proxy_command` | string | 省略 | OpenSSH 风格 ProxyCommand 字符串，交给 asyncssh 解析 |

- 从 `ssh_config` 别名可获得 `HostName`、`Port`、`User`、`IdentityFile`、`ProxyJump`、`ProxyCommand`、`UserKnownHostsFile` 等；显式 `port` / `user` 覆盖对应值。
- 显式 `proxy_jump` 的每一跳继承该服务端的凭据与算法设置；跳板别名自身的主机/端口/用户可通过 ssh_config 解析。各跳使用相同的 `host_key_policy`，`accept-new` 下独立记录指纹。
- `proxy_jump` 与 `proxy_command` 不应同时配置；同时配置时 asyncssh 使用 `proxy_command`，跳板链不生效。配置校验不会拒绝这一组合。

### 主机密钥校验

| 字段 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `host_key_policy` | string | `"strict"` | `strict` / `accept-new` / `insecure` |
| `known_hosts` | string | 省略 | `strict` 使用的 known_hosts 文件；省略时由 asyncssh 按 ssh_config 的 `UserKnownHostsFile` 或默认 `~/.ssh/known_hosts` 校验 |
| `host_key_alias` | string | 省略 | 在 known_hosts 中用该别名查找主机密钥 |

| 策略 | 行为 |
| --- | --- |
| `strict` | 只接受 known_hosts 中已有的主机密钥（或其中 CA 签发的有效主机证书）；未知主机或指纹变化都拒绝并归为 `host_key` |
| `accept-new` | 首次连接接受密钥，并在**认证成功后**将 `SHA256` 指纹记录到状态目录 `known_hosts.json`（以实际 `host:port` 为键）；之后同端点出现不同指纹则拒绝且不覆盖原记录。`sshtm trust SERVER` 可主动获取并固定，`sshtm untrust SERVER` 移除 |
| `insecure` | 不校验主机密钥（`known_hosts=None`），只适用于明确知晓风险的隔离测试环境 |

`accept-new` 存在首次连接中间人风险；高安全环境应使用 `strict` 并通过可信渠道预置 known_hosts。

### 超时、保活与算法

| 字段 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `connect_timeout` | float | `15.0` | 单次连接总时限秒数，含跳板链与认证 |
| `keepalive_interval` | float | `15.0` | SSH 应用层保活间隔秒数；`0` 禁用 |
| `keepalive_count_max` | int | `3` | 连续多少次保活无响应判定连接失效；`0` 表示不因保活断开 |
| `tcp_keepalive` | bool | `true` | 启用 TCP 层 keepalive |
| `kex_algs` | string[] | 省略 | 覆盖密钥交换算法列表（asyncssh 语法，支持 OpenSSH 风格名称） |
| `encryption_algs` | string[] | 省略 | 覆盖加密算法 |
| `mac_algs` | string[] | 省略 | 覆盖 MAC 算法 |
| `server_host_key_algs` | string[] | 省略 | 覆盖服务端主机密钥算法 |

## `[tunnels.<id>]`

`<id>` 规则同服务端 ID。

| 字段 | 类型 | 适用类型 | 说明 |
| --- | --- | --- | --- |
| `server` | string | 全部 | 引用的服务端 ID，必须存在 |
| `type` | string | 全部 | `remote`（ssh -R）/ `local`（ssh -L）/ `dynamic`（ssh -D / SOCKS5） |
| `listen_host` | string | 全部 | 监听地址。`remote` 默认空字符串（由服务端决定，实际绑定受 `GatewayPorts` 影响）；`local` / `dynamic` 默认 `127.0.0.1`，空字符串也归一化为 `127.0.0.1` |
| `listen_port` | int | 全部 | 监听端口 0–65535；允许 `0` 由系统/服务端自动分配，实际端口在状态 `bound_port` 中报告 |
| `target_host` | string | `remote` / `local` | 转发目标主机（必填）；`dynamic` 不允许设置 |
| `target_port` | int | `remote` / `local` | 转发目标端口（必填）；`dynamic` 不允许设置 |
| `enabled` | bool | 全部 | 默认 `true`；`false` 时保留配置但不建立转发 |
| `description` | string | 全部 | 备注 |

转发语义：

- `remote`：SSH 服务端在 `listen_host:listen_port` 监听；访问该端口的连接经隧道回到运行 sshtm 的机器，再由 sshtm 连接 `target_host:target_port`。因此 `remote` 的目标地址是从**运行 sshtm 的机器**视角可达的地址（例如 `127.0.0.1` 表示本机服务）。
- `local`：sshtm 在本机 `listen_host:listen_port` 监听，经 SSH 服务端由服务端连接 `target_host:target_port`。目标地址从**服务端**视角可达。
- `dynamic`：sshtm 在本机 `listen_host:listen_port` 提供 SOCKS5，目标地址由服务端解析和连接。

服务端 sshd 需要允许对应方向的 `AllowTcpForwarding` 和 `PermitListen`。`remote` 要让外部访问非回环地址，需要 `GatewayPorts yes` 或 `clientspecified`；否则可能仅绑定回环地址。连接已建立但服务端拒绝监听时，隧道进入 `retrying`，`last_error.category = "forward_failed"`。

## 在线修改与持久化

- 守护进程在线时，`server add/update/remove`、`add`、`remove`、`enable`、`disable`、`update`、`restart-tunnel` 和 `batch` 通过回环控制接口即时生效并写回配置。
- 写回使用临时文件 + 原子替换，保留未涉及的表、键和注释；被删除的隧道/服务端表被移除。
- 批量添加/启用等整批操作先完整校验，任一失败则整批不生效、配置文件不变。
- 守护进程运行时手工修改配置文件不会被热加载，需 `sshtm restart`。若之后又通过 CLI 在线修改，CLI 会以守护进程内存中的配置为基础写回，从而覆盖手工改动。
- `server update` 会重建该服务端的 SSH 连接，其隧道随之恢复。隧道更新中，只有 `description` 等不影响转发的字段不会重建监听；`type` / `listen_*` / `target_*` 或重新启用会重建该隧道的监听，不影响同服务端其他隧道。

## 批量操作 JSON 清单

`sshtm batch --file ops.json`（`-` 表示标准输入）接受数组或 `{"operations": [...]}` 包装：

```json
[
  {"op": "add_tunnel", "tunnel": {"id": "api", "server": "vps", "type": "remote", "listen_host": "0.0.0.0", "listen_port": 9000, "target_host": "127.0.0.1", "target_port": 9001}}
]
```

| `op` | 字段 | 说明 |
| --- | --- | --- |
| `add_server` | `id`, `server` | 添加服务端 |
| `update_server` | `id`, `changes` | 修改服务端 |
| `remove_server` | `id`, `force`（可选） | 删除服务端 |
| `add_tunnel` | `tunnel`（字段同 `[tunnels.<id>]`，可含 `id`） | 添加一条隧道 |
| `add_tunnels` | `tunnels` | 批量添加，整批原子 |
| `update_tunnel` | `id`, `changes` | 修改隧道 |
| `remove_tunnel` | `id` 或 `ids` | 删除隧道 |
| `remove_tunnels` | `ids` / `server` / `all` | 批量删除 |
| `enable_tunnel` / `disable_tunnel` | `id` 或 `ids` | 启用/停用 |
| `reconnect` | `server`（可选） | 触发重连 |

按顺序执行，遇到第一个错误立即停止；之前的成功操作保留，之后的不再执行。输出包含 `total`、`succeeded`、`results` 和失败时的 `failed`（`index`、`op`、`error`）。全部成功退出码 0，有失败退出码 5。

## 配置安全

- 不要把真实密码/口令写进会提交的配置文件；优先使用 `*_env` 或仅当前用户可读的 `*_file`。控制接口日志与 `status` / `get_config` 会屏蔽凭据，但配置文件本身不会自动加密。
- 示例配置中的 `203.0.113.10`、`203.0.113.20`、`10.0.0.9` 等地址属于文档示例范围，不对应真实服务。
- 默认 `strict` 主机密钥校验；仅在明确知晓风险时使用 `insecure`。首次信任记录保存在数据目录 `known_hosts.json`。
