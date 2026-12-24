# NexHub × EasyTier 集成方案

> 日期：2026-12-18  
> 分析对象：https://github.com/EasyTier/EasyTier  
> 源码基线：`main` @ `a2316199716be7a2b8cf5436b86b0caa81d46f80`（2026-12-17，工作区版本 2.7.1）  
> 结论：**把 EasyTier 作为官方的「内置组网组件」集成进 NexHub，由现有账号体系做控制面，EasyTier 做数据面；不替换 NPS，不做 EasyTier 源码级改造。**
>
> 实施状态：已在 NexHub v0.3.0 落地（客户端内置 EasyTier 2.6.4 组件、服务端 mesh 控制面、Windows 服务与组网页），并在 v0.3.1/v0.3.2 修复官方 HTTP 地址无法获取组网密钥的问题（旧配置自动迁移，登录/注册/设置里手动填写的官方 HTTP 地址也会立即规范为 HTTPS）；部署与运维说明见 `docs/SERVER_DEPLOY.md` 第 17 节。

## 1. 结论先行

推荐采用 **「预编译 sidecar + 独立 Windows 服务 + NexHub 自建控制面」**：

1. **客户端**：随 NexHub 安装包内置固定版本的 `easytier-core.exe`、`easytier-cli.exe`、`wintun.dll`、`WinDivert64.sys`、`Packet.dll`。NexHub 新增「组网」页；用户点「开启组网」后，由已有的 UAC helper 模式把文件装到受保护目录，并注册名为 `NexHubEasyTier` 的 Windows 服务。服务开机自启，不依赖 GUI 常驻。
2. **控制面**：网盘账号、设备身份、网络成员、邀请码和密钥全部由 NexHub 现有 FastAPI + SQLite 管理。服务端根据成员身份签发客户端 TOML 配置；客户端通过 `easytier-cli --output json` 读取运行状态。
3. **数据面**：设备间通过 EasyTier 虚拟网卡组成真正的三层局域网，能打洞时 P2P 直连，失败时走我们自建的 ECS 中继节点。**不经过 FastAPI，也不经过 NPS。**
4. **和 NPS 的关系**：NPS 继续服务浏览器访客、文件分享链接、非 NexHub 设备；EasyTier 负责已安装 NexHub 的电脑之间的远程桌面、共享局域网（NAS/打印机/内网服务）。两者并存、互为备选，第一阶段不自动迁移现有 NPS 隧道。
5. **落地顺序**：先做 1–2 天 PoC（两台 Windows + 一台 ECS 中继，验证打洞、回退中继、RDP、服务重启），再实现控制面与客户端 MVP，最后接 RDP 页面和成员管理。**不要一上来就把 EasyTier 嵌入 Python 进程或接入官方 Web 控制台。**

## 2. EasyTier 源码解析摘要

### 2.1 项目结构与可复用层

| 目录 | 作用 | 对 NexHub 的意义 |
| --- | --- | --- |
| `easytier-core` | 可移植核心：配置、协议、路由、peer、连接编排、包处理、实例生命周期 | 真正的能力中心，但仍是 Rust 库 |
| `easytier` | native 组合层：OS TUN/路由/DNS/UPnP、WS/WSS/QUIC/WG/KCP、`easytier-core.exe` / `easytier-cli.exe` | **直接复用发布的二进制** |
| `easytier-proto` | protobuf / RPC 类型 | 不需要直接依赖，CLI 已封装 |
| `easytier-gui` | Tauri 2 官方 GUI，含服务安装、提权、状态展示 | 可作为 UI/服务集成参考 |
| `easytier-web` | 官方 Web 管理端与配置同步 | 过重，v1 不接入；NexHub 已有账号/设备体系 |
| `easytier-go` / `easytier-ffi` / `easytier-js` | Go 封装、FFI、WASM | 未来做嵌入式场景再评估 |

源码依赖方向为 `easytier-proto <- easytier-core <- easytier`；`docs/core-architecture.md` 也在强调可移植核心和 host capability seam。

### 2.2 与集成直接相关的机制

- **组网模型**：每台设备一个虚拟 IP，同网络设备像同一局域网一样互相访问；无需为每个 RDP 端口在公网开端口。
- **NAT 穿透与中继**：优先 P2P 打洞；失败时通过共享节点/公共节点中继。README 明确：共享节点是「一个普通的 EasyTier 网络」，其他网络可以连接它并借其中继；`relay_network_whitelist` 支持 `*` 通配（`easytier-core/src/peers/whitelist.rs` 使用 wildmatch），可限制只为我们命名空间内的网络中继。
- **子网代理**：`proxy_network` / `--proxy-networks` 可把某台设备背后的整个局域网（如 `192.168.1.0/24`）共享给组网内其他设备；这是它比 NPS 单端口映射更强的点。
- **端口转发**：`port_forward` 也可做单端口转发，但 v1 不需要；先做设备到设备的虚拟 IP 访问和子网代理。
- **传输与加密**：TCP/UDP，另有 WSS/WG/KCP/QUIC 等；默认启用加密。身份由 `network_name + network_secret` 决定，secret 相同即可加入同一网络。**secret 必须按网络随机生成、当敏感凭据管理。**
- **高级凭据**：仓库 `easytier/docs/credential_peer.md` 有 Noise XX + X25519 和 trusted credential 设计，可做更细粒度临时凭据/吊销；偏新且复杂，不作为 MVP 依赖，列为后续安全增强选项。
- **STUN**：默认内置若干 `stun.easytier.cn` 服务器（`easytier-core/src/config/mod.rs`）。如不希望依赖第三方，可在 bootstrap 中关闭默认值或改为自建 STUN；中继回退仍可用，但 NAT 类型探测/打洞成功率可能受影响，必须实测。
- **Windows 依赖**：需要管理员权限创建 TUN 虚拟网卡和路由；官方 Windows 包已带 `wintun.dll`、`WinDivert64.sys`、`Packet.dll`。EasyTier 核心原生支持被 SCM 调度（`easytier/src/core.rs` 调用 `service_dispatcher::start`），官方 `easytier-cli service install/start/stop/status/uninstall` 可管理服务，不必自己用 `sc.exe` 拼。

### 2.3 关键接口（实现时按固定版本做适配层）

- **`easytier-core.exe`**
  - 支持 `-c/--config-file`、`--config-dir`（逐 TOML 加载）、`--rpc-portal`、`--daemon`、`--check-config`、`--state-dir`。
  - 一个 core 进程可以托管多个网络实例（每个 TOML 一个 `instance_name`），适合「一个服务 + config-dir」：`easytier-cli service install --name NexHubEasyTier ... -- --config-dir ... --rpc-portal 127.0.0.1:<port> --daemon`（具体参数顺序在选定版本上验证）。
  - 官方 GUI 的 `ServiceOptions::to_args_vec` 也是用 `--config-dir --rpc-portal --file-log-level --file-log-dir --daemon`，可复用其思路。
- **`easytier-cli.exe`**
  - 全局参数：`-p/--rpc-portal`（默认 `127.0.0.1:15888`）、`-o/--output table|json`、`-i/--instance-id`、`-n/--instance-name`。
  - 常用子命令：`node info`、`node config`、`peer`、`route`、`connector`、`vpn-portal`、`acl`、`port-forward`、`stats`、`service ...`。
  - **NexHub 只调用 `--output json` 并解析 JSON**，不解析表格输出。JSON 字段在不同版本间可能变化，适配层要有固定版本的 fixture 测试。
- **TOML 配置（顶层字段名来自 `easytier-core/src/config/toml.rs`）**
  - `instance_name`、`hostname`、`ipv4`、`dhcp`、`listeners`、`network_identity`、`peer`、`proxy_network`、`flags`、`stun_servers`、`routes`、`port_forward`、`acl` 等。
  - **不要用命令行传 `--network-secret`**（会出现在进程命令行/日志）；生成 TOML，权限收紧，通过 `-c` 传入。若一次要连接多个网络，用多个 TOML 文件放到 `configs/`。
  - 官方仓库内现成样例见 `easytier-contrib/easytier-mini/README.md`。

## 3. 总体架构

```text
┌──────────────────────────── Windows 客户端 ────────────────────────────┐
│  NexHub GUI（PyQt6）                                                   │
│   └─ 组网页 / RDP 页                                                   │
│        │ ① HTTPS：建网、入网、邀请、查询成员（现有登录态）              │
│        │ ② 本机提权操作：--et-admin helper（复用 --npc-admin 模式）     │
│        ▼                                                               │
│  easytier_service.py（不依赖 Qt，便于单测）                             │
│   ├─ 写 TOML / 安装并启动 NexHubEasyTier Windows 服务                  │
│   ├─ easytier-cli --rpc-portal 127.0.0.1:<port> --output json          │
│   └─ 解析 peer/route/node 状态，过滤敏感字段后给 UI                     │
│                                                                        │
│  NexHubEasyTier 服务（LocalSystem，开机自启）                           │
│   └─ easytier-core.exe --config-dir ... --daemon                      │
│        └─ Wintun 虚拟网卡 10.126.<n>.<x>                               │
└────────────────────────────────────────────────────────────────────────┘
        │ 控制面（HTTPS）                           │ 数据面（加密的 EasyTier）
        ▼                                            ▼
┌──────────────────────────── ECS 后端 ─────────┐   ┌─────────────────────────┐
│ FastAPI /api/mesh/*  +  SQLite  +  system_logs│   │ 其他已装 NexHub 的设备    │
│ 网络、成员、邀请码、加密后的 secret、IP 分配    │   │ 10.126.<n>.<y>           │
└───────────────────────────────────────────────┘   └─────────────────────────┘
        │ bootstrap 只经 HTTPS 返回 secret
        ▼
┌──────────────────────────── ECS 中继节点 ──────────────────────────────┐
│ 独立 systemd 服务：easytier-core（共享节点模式）                       │
│ 监听 TCP/UDP 11010；relay whitelist 仅允许 "nh-*"；不加入任何业务网络   │
│ 仅当 P2P 失败时转发流量；不是 FastAPI/NPS 进程                         │
└────────────────────────────────────────────────────────────────────────┘
```

**为什么不让 FastAPI 代理业务流量？** 文件/网页走已有限流和鉴权的 HTTP 接口；RDP/内网服务流量大且长连接，塞进 FastAPI 会把 Uvicorn worker 和公网带宽变成瓶颈。EasyTier 直接 P2P，失败才走专用中继，是最省 ECS 带宽、也最符合其设计的用法。

**为什么不在 GUI 进程里内嵌 core（FFI/PyO3）？** 需要管理员权限、崩溃会拖垮整个 NexHub、还要处理 Rust 目标平台/更新；独立服务更稳且能开机即在。

## 4. 控制面设计（NexHub 服务端）

### 4.1 数据表（SQLite，沿用 `server/app/db.py` 的迁移方式）

| 表 | 关键字段 | 说明 |
| --- | --- | --- |
| `mesh_networks` | `id`、`owner_id`、`name`、`network_name` UNIQUE、`secret_enc`、`cidr`、`created_at`、`updated_at` | NetworkName 用随机前缀 `nh-<random>`；secret 为 32 字节随机值，**加密后存库**（AES-GCM/Fernet，密钥放独立环境变量或密钥文件） |
| `mesh_members` | `id`、`network_id`、`user_id`、`device_id`、`device_name`、`virtual_ip`、`role`(owner/member)、`status`(active/disabled)、`created_at`、`last_seen_at`；UNIQUE(`network_id`,`device_id`)、UNIQUE(`network_id`,`virtual_ip`) | 一个网络里同一账号可有多台设备；用稳定 `device_id` 保证重复 enroll 幂等，不拿 hostname 当身份 |
| `mesh_invites` | `id`、`network_id`、`code_hash`、`created_by`、`expires_at`、`max_uses`、`used_count`、`created_at` | 明文邀请码只在创建时返回一次；哈希入库；12 位以上 base32 随机码，限速 |

- 每个网络分配独立 `/24`（例：全域池 `10.126.0.0/16`，第 n 个网络用 `10.126.<n>.0/24`，分配 `.2`–`.254`）。**不要所有客户共用一个 IP 段/secret。**
- 操作审计写入现有 `system_logs`，类别 `mesh`（建网、入网、踢人、轮换密钥等）；日志绝不包含 secret、邀请码明文、TOML 全文。
- 默认每个用户一个自建个人网络（点击开启时创建），以后可扩展团队网络/多网络；角色先只区分 owner/member。

### 4.2 API（新增独立 router，例如 `server/app/routers/mesh_api.py`，在 `server/app/main.py` 注册）

| 方法与路径 | 用途 | 要点 |
| --- | --- | --- |
| `GET /api/mesh/networks` | 当前用户加入的网络 | 返回摘要、角色、我的虚拟 IP、成员列表（无 secret） |
| `POST /api/mesh/networks` | 创建网络 | `{name}`；生成 network_name/secret/cidr；owner 加入 |
| `POST /api/mesh/networks/{id}/enroll` | 当前设备注册并领取配置 | `{device_id, device_name}`；幂等分配 IP；返回 bootstrap（含 secret，仅 HTTPS） |
| `GET /api/mesh/networks/{id}/bootstrap?device_id=` | 重取/刷新配置（登录后或密钥轮换后） | 仅 active 成员；`Cache-Control: no-store`；校验 HTTPS |
| `POST /api/mesh/networks/{id}/invites` | 生成邀请码 | `{expires_in, max_uses}`；仅 owner |
| `POST /api/mesh/invites/accept` | 用邀请码加入 | 需已登录账号；校验哈希/过期/次数；幂等加入并 enroll 当前设备 |
| `PATCH/DELETE /api/mesh/networks/{id}/members/{member_id}` | 禁用/移除成员（或接受邀请） | 仅 owner；不能移除 owner 自己 |
| `POST /api/mesh/networks/{id}/rotate-secret` | 轮换网络密钥（立即踢出已移除设备/失窃设备） | 所有 active 成员下次 bootstrap 获得新 secret；客户端需重启/热更新对应实例 |
| `POST /api/mesh/networks/{id}/leave` | 当前用户设备退出 | 删除本机成员记录，调用 helper 移除该 TOML |
| `DELETE /api/mesh/networks/{id}` | 解散网络 | 仅 owner；通知客户端清理服务配置 |
| `GET/PUT /api/mesh/networks/{id}/acl` | 网络访问控制 | **Phase 3**，先定义数据模型，不在 MVP 暴露复杂编辑器 |

- Bootstrap 响应建议结构：`{network_id, network_name, network_secret, virtual_ip, cidr, mtu, listen_port, relays: ["tcp://...", "udp://..."], stun_servers: [...]}`。
- **Secret 只经 HTTPS bootstrap 下发**：复用现有可信 `X-Forwarded-Proto` 处理，HTTP 请求直接拒绝（4xx），不能把凭据回落到明文 HTTP。
- 兼容性：`server/app/compat.py` 的 `FEATURES` 增加 `"mesh"`（或 `"easytier"`）并提高 API 小版本；老客户端不看该功能，新客户端用特性标志决定是否显示「组网」页。
- 吊销语义要如实告知：EasyTier 的普通成员共享同一个 network_secret，移除成员后下次 bootstrap 才生效；要立即失效就调用 rotate-secret，让所有仍在网设备换密钥。高级的每设备凭据机制暂不作为 MVP 依赖。

### 4.3 服务端配置项（新增，全部默认关闭或显式配置）

```dotenv
NEXHUB_MESH_ENABLED=true
NEXHUB_MESH_RELAY_PEERS=tcp://relay.nexhub.oyeah.top:11010,udp://relay.nexhub.oyeah.top:11010
NEXHUB_MESH_SECRET_KEY=<32-byte-base64，用于加密 mesh_networks.secret_enc>
NEXHUB_MESH_CLIENT_LISTEN_PORT=11020
# 可选：自建 STUN，不配则走默认公开 STUN
```

`relay.nexhub.oyeah.top` 是建议域名，需要新加 DNS A 记录；未配置时可直接使用 ECS IP。`NEXHUB_MESH_SECRET_KEY` 丢失/更换会导致已有网络 secret 无法解密，需要重新轮换，部署时要纳入备份。

## 5. 客户端设计

### 5.1 目录、文件与服务

| 项 | 建议路径 / 名称 | 说明 |
| --- | --- | --- |
| 随包二进制 | `client/nexhub/resources/easytier/`（PyInstaller 打包进 `nexhub/resources`） | 固定 EasyTier 版本；构建时校验官方 release SHA256；同时放入 EasyTier LICENSE 与来源说明 |
| 安装目录 | `C:\Program Files\NexHub\EasyTier\` | 只读；core、cli、`wintun.dll`、`WinDivert64.sys`、`Packet.dll` 同目录 |
| 配置/状态/日志 | `C:\ProgramData\NexHub\EasyTier\{configs,state,logs}\` | **TOML 含 secret，ACL 仅 SYSTEM/Administrators**；不写 `%APPDATA%`，不写安装目录，不进 NexHub 普通日志 |
| Windows 服务 | `NexHubEasyTier` | 用官方 `easytier-cli service install`（或等价方式）注册，开机自启、失败重启；不要复用官方 EasyTier GUI 的服务名，避免互相覆盖 |
| RPC 管理端口 | `127.0.0.1:15889`（可配置，避开官方默认 15888） | 只绑定回环；不对公网/局域网开放 |
| 客户端监听端口 | TCP/UDP `11020`（避开官方默认 11010） | 端口被占用时由 helper 选备用端口并重写 `listeners`；服务端 bootstrap 中的 `listen_port` 仅作建议，实际端口本地决定 |

**权限/提权流程**：沿用 NPC 的成熟模式：GUI 以普通权限运行，首次「开启组网」弹 UAC，启动同一个 NexHub exe 的 `--et-admin` helper（新参数），helper 读取受限的临时请求 JSON，只接受白名单动作（install/update/enroll/leave/rotate/start/stop/uninstall/read-status），不执行任意 shell 命令；结果写入临时 JSON 返回 GUI。helper 负责：

1. 校验随包文件哈希/存在性；
2. 安装/更新二进制（更新前停止服务）；
3. 写入/更新带 secret 的 TOML，设置目录 ACL；
4. 安装并启动/重启 `NexHubEasyTier` 服务，必要时添加仅面向 core.exe / TUN 的防火墙规则；
5. 返回状态，失败返回可读错误码（缺驱动、服务安装失败、端口冲突、杀软拦截等）。

卸载客户端时一并停服务、删服务、清理 `C:\ProgramData\NexHub\EasyTier` 与配置；升级客户端时只替换二进制并重启服务，不重新生成网络身份。

> 注意：EasyTier 的 TUN 组件可能触发杀软/EDR 或 SmartScreen；必须在 Win10/Win11 干净机器上验证，并尽量使用官方签名的未修改二进制。由于 EasyTier 是 LGPL-3.0，发布包需附许可证和源码获取方式，且应作为独立可执行文件分发（不要静态链接进闭源主体）。

### 5.2 单个网络的 TOML 示例（由服务端 bootstrap 生成）

```toml
instance_name = "nh-15"
hostname = "nexhub-3f9a2c"
ipv4 = "10.126.15.7"
listeners = ["udp://0.0.0.0:11020", "tcp://0.0.0.0:11020"]

[network_identity]
network_name = "nh-<random>"
network_secret = "<server-issued>"

[[peer]]
uri = "tcp://relay.nexhub.oyeah.top:11010"

[[peer]]
uri = "udp://relay.nexhub.oyeah.top:11010"

# 可选：只在该用户明确开启「共享此设备局域网」时添加
# [[proxy_network]]
# cidr = "192.168.1.0/24"
```

- 文件名建议 `configs\net-<network_id>.toml`，`instance_name` 全局唯一；每加一个网络多一个 TOML。
- 写入前先用 `easytier-core --check-config -c <file>` 校验（具体参数组合按固定版本验证），再重启服务使配置生效（MVP 可接受重启服务短暂中断全部网络；后续可做逐实例热更新）。
- 端口选择：如果用户已安装官方 EasyTier 占用 11010/15888，NexHub 使用 11020/15889 即可共存；监听端口冲突时本地自动换端口并写回 TOML。

### 5.3 客户端模块划分

| 文件（建议） | 职责 |
| --- | --- |
| `client/nexhub/services/easytier_service.py` | 不依赖 Qt 的纯服务层：探测/安装/更新、生成 TOML、调用 helper、调用 `easytier-cli --output json`、适配/过滤状态、启停/重启、卸载清理 |
| `client/nexhub/views/mesh.py`（或 `networks.py`） | 「组网」页：网络卡片、设备列表、连接状态、成员/邀请、共享局域网开关、错误提示 |
| `client/nexhub/api_client.py` | 新增 `mesh_list_networks()`、`mesh_create_network()`、`mesh_enroll()`、`mesh_accept_invite()` 等薄封装 |
| `client/nexhub/main.py` 或入口 | 增加 `--et-admin` 提权 helper 路由（参考现有 `--npc-admin`） |
| `client/nexhub/workspace.py` | `PageSpec("mesh", "组网", "CONNECT", "...")` 并加入侧栏顺序（按产品决定放「内网穿透」后） |
| `client/nexhub/app.py` | 页面映射 `"mesh": MeshPage`；兼容服务端 FEATURES 缺失时隐藏/提示升级 |
| `client/nexhub/services/rdp_service.py`、RDP 页面 | 新增「通过 NexHub 组网连接」目标类型，生成 `full address:s:<虚拟IP>:3389` 的临时 .rdp；NPS 目标保留不动 |

测试建议放 `client/tests/`（helper 白名单、TOML 生成与解析、CLI fixture 解析、状态机）和 `server/tests/`（权限隔离/邀请码过期/幂等 enroll/密钥轮换）；现有 `smoke_api.py`、`smoke_gui.py` 增加组网页 smoke。UI 中所有 API/CLI 调用放 worker 线程，避免阻塞 Qt 事件循环。

### 5.4 状态读取与同步

- 轮询周期 3–5 秒：`easytier-cli --rpc-portal 127.0.0.1:15889 --output json node info`、`peer`、`route`（必要时 `connector`）。
- 通过 RPC 查到的是 EasyTier 的 peer 状态；用虚拟 IP 与 `GET /api/mesh/networks` 的成员表 join，展示名称/所属账号/设备别名；**不要把 CLI 输出原样塞进 UI 或日志**（`node config` 可能包含 secret，`node info` 也需字段白名单过滤）。
- 60 秒左右同步一次成员表；登录态失效（401）提示重新登录；成员被移除或网络被解散，停止并从本机删除对应 TOML；密钥轮换后重新 enroll/拉 bootstrap 并重启服务。
- 服务意外退出、网卡未创建、驱动缺失、端口占用都要变成页面上的明确状态，而不是静默显示「已连接」。

### 5.5 UI/UX（PyQt6 + Fluent）

**空状态**：「还没有组网」→ 主按钮「创建我的组网」，次按钮「使用邀请码加入」；下方说明「需要管理员权限安装组网组件，安装一次即可，开机自动连接」。

**网络详情页**建议包含：

1. **顶部状态卡**：`组网已开启 / 已停止`、网络名、本机虚拟 IP（可复制）、一键开启/停止、服务状态；显示实时连接类型（P2P 直连 / 中继 / 离线）、当前延迟、丢包。
2. **设备列表**：`设备名（所属账号）｜虚拟 IP｜状态｜延迟｜路径（p2p/relay）｜操作`。操作：`远程桌面`（调用 RDP 页预填虚拟 IP:3389）、`复制 IP`、`检测连通性`（按固定版本支持的 CLI 或 ping 虚拟 IP）。
3. **邀请成员**：生成邀请码（标明有效期和次数），复制后发给已登录 NexHub 的用户；显示已有成员/设备及其角色，owner 可移除成员。
4. **共享此设备的局域网**（默认关闭）：输入网段（如 `192.168.1.0/24`）→ 显示明显的安全提示（「开网内所有成员都可访问该网段」）→ 写入 TOML `[[proxy_network]]` 并重启服务。Phase 2/3 再评估端口级共享。
5. **网络管理**：改名、轮换密钥（踢出失窃设备）、退出网络、owner 解散；危险操作需二次确认并明确后果（轮换会让所有设备短暂重连）。
6. **诊断/安装向导**：安装组件（UAC）、修复安装、重启服务、查看脱敏后的诊断信息、卸载清理。

**与 RDP 页面联动**（Phase 2）：RDP 主机新建/编辑时连接方式可选「NPS 隧道」或「NexHub 组网」；后者下拉选择在线成员，保存 `transport = "mesh"` 及 `peer_virtual_ip`/设备标识，连接时实时确认该设备在线再调 `mstsc`。现有 NPS 记录不变，NPS 作为备选路线。

## 6. ECS 中继节点部署

- 新增独立 systemd 服务（例 `nexhub-easytier-relay.service`），运行官方 `easytier-core`，使用**自己的**共享节点 network_name/secret（与任何用户网络无关），不配置 `ipv4`：
  - 监听 `udp://0.0.0.0:11010`、`tcp://0.0.0.0:11010`；
  - flags 中 `relay_network_whitelist = "nh-*"`，只中继 NexHub 命名空间下的网络，避免变成开放中继；
  - RPC 仅 `127.0.0.1:<内部端口>`；
  - 日志级别适中，避免记录密钥；
- 阿里云安全组 / 防火墙放行 TCP 11010、UDP 11010（若改端口同步修改 `NEXHUB_MESH_RELAY_PEERS`），**不要**把核心 RPC 端口暴露公网。现有 FastAPI/nginx/NPS 不动。
- `NEXHUB_MESH_RELAY_PEERS` 支持多个 peer（未来加第二台中继），客户端 TOML 全部写入，坏一台仍有备选。
- 估算：正常 P2P 时中继几乎无业务流量（只有发现/信令）；P2P 失败才消耗 ECS 带宽。上线后监控 `easytier-cli stats`、网卡流量、连接数，必要时限制中继网络池或单独放小规格 ECS，别拖累网盘/NPS 的 ECS 带宽。
- 若使用域名 `relay.nexhub.oyeah.top`，需新加 A 记录并开放安全组；HTTPS 证书对这个中继端口不是必需的（TCP/UDP 原始传输）。

## 7. 安全、权限与合规要点

| 风险点 | 方案 |
| --- | --- |
| secret / 邀请码泄露 | 服务端加密存 secret；仅 HTTPS bootstrap 下发；邀请码只存哈希、限时次数限；日志与遥测脱敏；本机 TOML 用 `ProgramData` 受限 ACL，不写 `%APPDATA%` |
| 任意同网段成员可访问电脑 | 同网络是扁平三层网；靠「邀请制 + owner 控成员」做第一层；**MVP 页面明确说明**加入者可访问你开启的 RDP/服务；不要默认开子网代理；ACL 后续提供模板（仅 owner 可达、只允许 3389 等） |
| 移除成员后旧设备仍在线 | 普通移除在下一次同步/重连生效；需要立即失效时调用 rotate-secret（所有设备换密钥重连）；文档和 UI 写清楚，不要把普通移除宣传成立即吊销 |
| 本机回环 RPC | 只绑定 `127.0.0.1` 随机/固定非默认端口；UI 只经白名单过滤字段；若 `node config` 返回 secret，确保不进入 UI/日志；不开放给局域网 |
| 第三方共享节点/STUN | 默认只连自建中继；可配置自建 STUN；绝不把用户 secret 发给官方公共节点；bootstrap 中 relay/STUN 都来自服务端配置 |
| 提权面 | `--et-admin` helper 只接受预定义动作，参数通过受限临时文件，不拼接 shell；目标路径固定到受保护目录；不要以管理员权限运行 GUI 主进程 |
| 杀软/企业策略 | Wintun/WinDivert 类驱动可能被 EDR 拦；安装向导给明确错误与回滚；提前在目标企业环境验证；按官方二进制哈希分发 |
| 许可 | EasyTier LGPL-3.0：随包附 LICENSE、保留源码链接/获取方式；不修改二进制（或修改则按 LGPL 提供对应源码）；咨询法务确认分发方式；NexHub 自身 PyQt 许可另行遵守 |
| IP 冲突 | 默认池 `10.126.0.0/16` 避开常见家庭 `192.168.x.x`，但企业内网可能占用 `10.x`；网络段可配置，冲突时提示改段，不强行路由 |

## 8. 分阶段落地计划（粗略人日，仅供排期参考）

| 阶段 | 内容 | 验收标准 | 估算 |
| --- | --- | --- | --- |
| P0 PoC | 两台 Win10/11 + ECS 中继：手工 TOML 启动 core、注册服务、虚拟 IP 互通、检查 P2P/中继、虚拟 IP 上 RDP、重启自启、断网/阻断 UDP 回退中继 | 全链路可演示；记录 CLI JSON 样例、端口/防火墙需求、驱动与杀软表现 | 1–2 天 |
| P1 MVP | 服务端表/迁移/API/features；客户端 `easytier_service.py`、`--et-admin` helper、服务安装、组网页（创建/加入/开关/设备列表/邀请/退出）、打包随包二进制 | 新机器：登录 → 一键安装（UAC）→ 建网 → 第二台加入 → 列表显示在线与虚拟 IP → 退出/卸载清理干净；重启后服务自动恢复 | 3–5 天 |
| P2 RDP/分享体验 | RDP 页组网目标、NPS 页面入口提示/备选、成员禁用/移除、轮换密钥、脱敏诊断 | 从 RDP 页选在线成员可拉起 `mstsc`；轮换后旧 secret 失效、所有活跃设备自动换配置 | 2–3 天 |
| P3 高级组网 | 子网代理 UI 与安全提示、端口转发、ACL 模板、多网络/团队网络、可选中继多节点/配额、WireGuard portal（手机访问）评估 | 按需验收，每项独立开关 | 3–5 天+ |
| P4 加固发布 | Win10/11 多环境回归、AV/SmartScreen 测试、升级/卸载、文档、回滚开关、产物重建与签名 | 发布检查表全过；关闭 feature 开关不影响现有 NPS/分享/网盘 | 2–3 天 |

**回滚策略**：所有入口由服务端 `FEATURES` 的 `"mesh"` 标志 + 客户端本地开关控制；出问题可隐藏组网页、停止服务，现有 NPS/网盘/RDP 流程零改动、不受影响。EasyTier 版本先固定，不自动跟随 GitHub main。

## 9. 开放问题（实施前需要拍板/验证）

1. **EasyTier 版本**：`v2.6.4` 是当前最新稳定版，`v2.7.1` 仍是 prerelease 且源码 main 领先。建议 PoC 先用 **v2.6.4**（或确认 v2.7.1 足够稳定后固定），并用该版本实际输出校准 CLI JSON 字段与 `service install` 参数；后续升级只跟 NexHub 客户端版本走。
2. **中继带宽归属**：用现有 ECS 共享带宽还是单独一台小 ECS？建议 PoC 先在现有 ECS 11010 上验证，上线前评估峰值中继流量与限速。
3. **是否需要手机/非 NexHub 访问**：v1 不做；未来可用 EasyTier 的 WireGuard VPN Portal 或继续用 NPS/公网 Web 分享。
4. **ACL/凭据粒度**：v1 用网络级 secret + 邀请成员；若客户要求「每设备独立吊销」，需要评估 EasyTier 新 credential 机制或自建中继侧策略，工作量另计。
5. **STUN 自建**：若要完全摆脱 `stun.easytier.cn`，PoC 时测试自建 STUN 或关闭默认 STUN 后的打洞/回退表现。
6. **打包体积/可选组件**：内置 core 使安装包增加约 30–40MB；如果介意，可做 Inno Setup 可选组件或首次启用时从自己服务器下载（下载包必须签名+哈希校验）；v1 推荐随包内置，减少失败点。

## 10. 参考源码位置（EasyTier 克隆基线）

- `README_CN.md`：共享节点与中继说明、自建公共共享节点、许可证。
- `docs/core-architecture.md`：可移植核心/Host 能力分层。
- `easytier/src/core.rs`：core CLI 选项、配置合并、Windows service dispatcher。
- `easytier-core/src/config/toml.rs`：TOML 字段与结构（`instance_name`、`network_identity`、`peer`、`proxy_network` 等）。
- `easytier/src/easytier-cli.rs`：CLI 全局参数、`--output json`、`service` 子命令。
- `easytier-core/src/peers/whitelist.rs`：relay network whitelist 通配匹配。
- `easytier-gui/src-tauri/src/lib.rs`：官方 GUI 的服务启动参数与状态集成参考。
- `easytier/docs/credential_peer.md`：临时凭据/trusted credential 设计（后续安全增强）。
- 本机克隆（未入库、已在 `.gitignore`）：`.tmp/EasyTier`；下载的官方 Windows 包：`.tmp/easytier-windows-x86_64-v2.6.4.zip`。
