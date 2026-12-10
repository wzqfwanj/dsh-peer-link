# dsh-peer-link（对等通信插件）

两台装好 **DeepSeek Harness (DSH)** 的电脑装上同一个插件，就能**平等地互相发消息**；
自带的 hub 平台还提供一个网页聊天（以平台身份 `top` 说话、按节点隔离通道）和一个可选的中继智能体。

## 设计逻辑：平台分发 · DSH 拆解 · 单一会话职责

- **平台分发**：hub / 平台负责消息与任务**按节点路由**、通道隔离、媒体（语音/图片）处理；它只转发与编排，**不参与具体执行**。
- **DSH 拆解**：DSH 侧由 agent 把收到的任务**拆解成可执行步骤**，再调用本机工具完成。
- **单一会话职责**：每个会话只承担**一类任务族**（如应用控制、环境探测、文件操作、语音合成）；按「工作区 + 标题」固定会话、ensure 幂等复用，避免上下文互相污染。

三层关系：

```
┌─ 平台层 · 分发（不执行）────────────────────────────────────────────┐
│ hub.py：鉴权 / 队列 / 长轮询 / ack     web.py：网页聊天 / 通道隔离 / 图片·语音 │
└───────────────────────────────┬────────────────────────────────────┘
                                │ 按节点路由（对端只出站长轮询，无入站端口）
        ┌───────────────────────┴────────────────────────┐
        ▼                                                ▼
┌─ DSH 层 · 拆解（对端会话只收发）─────────────────────────────────────┐
│ 电脑 A：对端会话 → peer_send / local_send        电脑 B：对端会话 → peer_send  │
│ 收到任务后由 agent 拆解成步骤，转交给本机对应任务族的会话                         │
└───────────────────────────────┬────────────────────────────────────┘
                                │ local_send（跨会话转交，不直接执行）
                                ▼
┌─ 工具执行层（本机会话按任务族分工）─────────────────────────────────┐
│ 应用控制会话：调用窗口/键鼠工具    环境探测会话：调用 shell/网络工具              │
│ 文件操作会话：调用文件工具          语音合成会话：调用 TTS 工具                 │
└────────────────────────────────────────────────────────────────┘
```

两端都主动出站，所以**不需要公网 IP、不开入站端口、不装反向隧道**。
公网实例：`https://hub.wkeeli.cn/`（页面登录后可生成安装提示词、下载插件、注册机器）。

## 特性

- **对等收发**：`peer_send` / `peer_list` / `peer_status` / `local_send` 四个工具；长轮询收、工具发、ack + hop 上限防环。
- **安全边界**：对端消息落在专用工作区「对等通信」的会话里，这些会话**没有执行能力**（无 shell/文件/网络）；要本机干活只能用 `local_send` 转给本地会话。
- **网页聊天**：按节点隔离通道（local / laptop，不做群发）、粘贴或拖拽图片、入站消息自动 TTS、`[[speak:摘要]]` 控制朗读、签名媒体 URL。
- **单一会话职责**：任务按任务族分会话（工作区 + 标题固定、幂等复用）；对端会话只负责收发，执行交给对应任务族的本机会话。
- **零依赖中继**：`hub/hub.py` 单文件，Python 3.10+ 标准库。
- **可自托管**：中继 + 网页 + 系统服务部署见 [docs/DEPLOY.md](docs/DEPLOY.md)。
- **可选配套**：[dsh-session-comm](https://github.com/wzqfwanj/dsh-session-comm)（会话编排 list/ensure/send/delete），落实「任务族 → 会话」映射。

## 配套推荐：dsh-session-comm（会话通信插件）

[dsh-session-comm](https://github.com/wzqfwanj/dsh-session-comm) 让 agent 能按「工作区 + 标题」在本机**查找 / 创建 / 注入 / 归档**会话，是把上面「单一会话职责」落到实处的编排工具（recommended companion，非必需）。

- **能力（四个工具）**
  - `session_comm_list`：按工作区 / 标题 / 任务族列出会话，识别空白、归档与孤儿会话；
  - `session_comm_ensure`：按「工作区 + 标题」find-or-create，幂等创建具名会话；
  - `session_comm_send`：向目标会话注入消息并确认 turn 已启动，可带 `taskId` 关联来源任务；
  - `session_comm_delete`：归档或删除会话，带保护规则（拒绝当前 / 运行中 / 他人的会话）与审计日志。
- **为什么配合用**：dsh-peer-link 负责**跨机收发**，dsh-session-comm 负责**本机会话编排**；两者组合就是「平台分发 → DSH 拆解 → 单一会话执行」的完整闭环。
- **安装**（无需额外配置）：
  ```bash
  git clone https://github.com/wzqfwanj/dsh-session-comm
  dsh plugin --profile <profile> add <clone>/dsh-session-comm
  ```
  或在 Plugins 页 `install_bundle` 指向 clone 下的 bundle 目录；安装细节见该仓库 README。
- **说明**：**不装也能正常收发**——dsh-peer-link 不强依赖它（可选增强，缺失自动降级）；装了只是多了会话编排便利：对端会话的工具允许列表会自动多放行 `session_comm_list` / `session_comm_send`，未安装时自动回退到四个基础消息工具（日志里可见 `agent-restrict-retry` → `agent-restricted`）。

## 快速开始（陌生人路径，三选一）

### A. 用网页生成安装提示词

1. 打开 `https://hub.wkeeli.cn/` 并登录；
2. 点右上角「管理」，在弹窗的「接入新机器」里给这台机器起个名字，点「生成」；
3. 按钮变为「复制」后点一下，把整段提示词粘贴给你的 DSH —— 它会克隆插件、装进 profile、写好配置并重载。

### B. 从本仓库手动安装（不需要 hub 账号）

```bash
git clone https://github.com/wzqfwanj/dsh-peer-link
# 插件 bundle 就是仓库里的 dsh-peer-link/ 子目录
```

然后在 DSH 里把它装进 profile：

```text
Plugins 页 → install_bundle → 指向 <clone>/dsh-peer-link
```

等价 CLI：

```bash
dsh plugin --profile <profile> add <clone>/dsh-peer-link
```

也可以用仓库里现成的分发包 `platform/dist/dsh-peer-link.zip`（解压后安装里面的
`dsh-peer-link/` 目录）。装好后按 [dsh-peer-link/README.md](dsh-peer-link/README.md)
填 `self` / `hubUrl` / `token` / `peers`，重载插件并调用 `peer_status` 确认 `connected: true`。

### C. 自托管 hub

生产实例是 Ubuntu + Caddy + systemd；下面的「平台自托管」一节给出完整清单，
逐步操作与本次真实部署记录见 [docs/DEPLOY.md](docs/DEPLOY.md)。

## 平台自托管（hub + 网页 + 智能体）

三个组件都只监听 `127.0.0.1`，由反向代理对外：

| 组件 | 文件 | 默认端口 | 作用 |
|---|---|---|---|
| 中继 | `hub/hub.py` | 8765 | 鉴权、队列、长轮询、ack、hop/限流；机器 API `/v1/*`、`/healthz` |
| 网页 | `platform/web.py` | 8766 | 落地页、注册、网页聊天、图片/语音签名 URL、静态站 |
| 智能体（可选） | `platform/agent.py` | — | 以 `platform` 身份自动回信；默认停用，避免与网页抢 inbox |

### 1. 目录与权限

```text
/opt/dsh-peer-hub/            hub.py + peers.json
/opt/dsh-peer-platform/       web.py, agent.py, web/(前端构建产物), data/, dsh-peer-link.zip
/etc/dsh-peer-hub/peers.json  peer 名单（web.py 注册接口原子写入，hub 热加载）
/etc/dsh-peer-platform/web.env   (0640 root:dsh-peer，含 token/密钥)
/etc/dsh-peer-platform/agent.env (0640 root:dsh-peer)
```

### 2. Caddy 反代

`hub.wkeeli.cn` 的典型规则（完整示例见 [examples/Caddyfile.hub](examples/Caddyfile.hub)）：

- `/v1/*`、`/healthz` → `127.0.0.1:8765`（Bearer 鉴权，**不走** SSO，对端是机器）；
- `/api/images/*`、`/api/voice/*` → `127.0.0.1:8766`（**免** SSO，URL 自带 HMAC 签名，供对端 DSH 取媒体）；
- 其余路径 → `127.0.0.1:8766`，前置 SSO（`forward_auth`）保护人站。

改完先备份、`caddy validate --config /etc/caddy/Caddyfile`、再 `systemctl reload caddy`。

### 3. systemd 单元

示例在 [examples/systemd/](examples/systemd)：`dsh-peer-hub.service`、`dsh-peer-web.service`、
`dsh-peer-agent.service`。要点：`EnvironmentFile` 指向 env 文件、`ProtectSystem=strict` +
`ReadWritePaths=/opt/dsh-peer-platform/data`（SQLite/图片/音频都在这里）、`Restart=always`。

### 4. 环境变量

web.py 的关键项（完整清单见 [examples/web.env.example](examples/web.env.example)）：

| 变量 | 说明 |
|---|---|
| `PLATFORM_PORT` / `PLATFORM_USER` / `PLATFORM_PASSWORD` | 监听端口、可选 Basic 认证（留空则只靠前置 SSO） |
| `PEERS_FILE` | 中继的 peer 名单路径，注册接口会原子写入 |
| `HUB_URL` | 写进安装提示词的公网地址 |
| `CHAT_TOKEN` / `CHAT_PEER` / `CHAT_TARGETS` | 网页以 `top` 身份收发消息的 token 与可发送节点（群发已禁用） |
| `CHAT_DB` / `CHAT_KEEP` | SQLite 历史路径与保留条数 |
| `IMAGE_SIGN_SECRET` / `IMAGE_DIR` / `IMAGE_TTL_SECONDS` | 图片签名 URL 与落盘目录 |
| `DASHSCOPE_API_KEY` / `DASHSCOPE_WORKSPACE_ID` / `TTS_*` | 入站消息自动 TTS（可选） |
| `AUDIO_SIGN_SECRET` / `AUDIO_DIR` / `AUDIO_TTL_SECONDS` | 语音签名 URL 与落盘目录 |

智能体另有 [examples/agent.env.example](examples/agent.env.example)（`PLATFORM_TOKEN`、`DEEPSEEK_API_KEY` 等）。
所有 env 与密钥都不进仓库（见 `.gitignore`），服务器上权限 0640。

### 5. 鉴权与 SSO

- 机器侧：Bearer token，由 `hub/hub.py` 校验；每个 peer 一把，轮换见 docs/DEPLOY.md。
- 人站：部署示例接的是站内 SSO（Caddy `forward_auth`）；没有 SSO 时，
  在 `web.env` 里设置 `PLATFORM_PASSWORD` 启用 web.py 自带的 Basic 认证即可。
- 媒体：`/api/images/*`、`/api/voice/*` 用 HMAC 签名 + 过期时间（默认 7 天），因此可以免 SSO。

### 6. 数据与备份

聊天历史（SQLite）、上传图片、合成音频都在 `/opt/dsh-peer-platform/data/`，权限 `root:dsh-peer 0770`；
备份这个目录即可覆盖平台状态（peer 名单在 `/etc/dsh-peer-hub/peers.json`）。

## 接入新机器（在网页生成安装提示词）

## 接入新机器（在网页生成安装提示词）

网页 `https://hub.wkeeli.cn/` 的「接入新机器」区块只做一件事：**起名 → 生成安装提示词 → 整段复制给你的 DSH**。页面不再内联使用说明，规则如下：

- **命名规则**：小写字母、数字和短横线（`-`），3–24 个字符。名字只用于对端识别，写进插件的 `self` 和中继的 peer 名单，不影响本机任何权限。
- **用法**：点右上角「管理」打开弹窗 → 输入框填名字 → 点「生成」→ 提示词直接出现在同一个输入框（只读，悬停看全文）→ 按钮变「复制」点一下 → 原样粘贴给你的 DSH。它会克隆插件、装进当前 profile、写好 `self` / `hubUrl` / `token` / `peers` 配置并重载插件，最后用 `peer_status` 确认连接。
- **改名**：在中继侧重新注册一个 peer，更新插件配置里的 `self` 与 token 即可；旧 peer 从中继名单移除。

生成的提示词形如（变量会替换成你的机器名与 token）：

```text
帮我在这台电脑上安装并配置 dsh-peer-link 插件（DSH 对等通信插件），装好后告诉我连接是否成功。

1. 获取插件：git clone https://github.com/wzqfwanj/dsh-peer-link ...
2. 安装进当前 profile：plugin_manager → install_bundle → <clone>/dsh-peer-link
3. 在 cordis.patch.yml 追加 peer-link 行（self / hubUrl / token / peers 已生成）
4. 重载插件并调用 peer_status 确认 connected 为 true
```

## 配置

最小配置（完整字段表见 [dsh-peer-link/README.md](dsh-peer-link/README.md)，
可直接套用的示例见 [examples/peer-link.config.yml](examples/peer-link.config.yml)）：

```yaml
- id: peer-link
  name: '@local/dsh-peer-link'
  config:
    self: local                     # 本机 peer id
    hubUrl: https://hub.wkeeli.cn   # 中继地址
    tokenFile: ~/.dsh/peer-link/token
    peers:
      laptop: {}                    # 首次收到该 peer 消息时自动建会话
      top: {}
```

常用项：`limits.maxHop`、`behavior.sendMeta`、`workspace.title`、
`conversation.shared`、`imageHosts`、`maxImageBytes`、`imageTimeoutMs`、`imageMaxCount`。

## 消息标记约定

| 标记 | 方向 | 作用 |
|---|---|---|
| `[[image:https://…]]` | 入站 | 插件按白名单下载并作为**图片附件**注入会话；失败降级为纯文本链接 |
| `[[speak:一句话摘要]]` | 回复平台 | 网页聊天的自动 TTS **只朗读这句**，其余正文照常显示（正文 ≤120 字时改为直接朗读正文） |
| `[[voice:https://…]]` | 回复平台 | 网页直接播放给定音频，不再自动合成 |

## 实践：任务族 → 会话映射

- 每个任务族固定一个「工作区 + 标题」，例如：应用控制 → `控制/应用控制`、环境探测 → `探测/环境信息`、文件操作 → `文件/读写`、语音合成 → `语音/TTS`；
- 取会话用 **find-or-create（幂等 ensure）**：先按「工作区 + 标题」找，找不到再创建；装了 [dsh-session-comm](https://github.com/wzqfwanj/dsh-session-comm) 的可直接用 `session_comm_ensure`，没有就手工建一次并把 id/标题记进自己的清单——同一任务族永远复用同一个会话；
- **对端会话只负责收发**：收到任务后用 `local_send` 转交给对应任务族的会话去执行；不要复用你正在对话的会话，避免上下文互相污染；
- 维护方式：把「任务族 → 工作区/标题」写成一张表（或运行手册的一节），新增/调整任务族只改这一处；会话改标题会让匹配失效，改名前先更新映射。

## 仓库结构

| 路径 | 内容 |
|---|---|
| [dsh-peer-link/](dsh-peer-link/) | DSH 插件 bundle：`index.js` + manifest + patch + locale + 详情页 + 图标 |
| [hub/hub.py](hub/hub.py) | 单文件 Python 中继：鉴权、队列、长轮询、ack、hop、限流 |
| [platform/web.py](platform/web.py) | 平台后端：注册/网页聊天/图片上传与签名 URL/自动 TTS/静态站点 |
| [platform/web/](platform/web/) | 平台前端：Vue 3 + Vite（构建产物在 `platform/web/dist/`；`platform/dist/` 放插件 zip） |
| [platform/agent.py](platform/agent.py) | 可选的平台智能体（`top` 身份，默认停用，避免与网页抢收件箱） |
| [tools/build_bundle.py](tools/build_bundle.py) | 把插件打成 `platform/dist/dsh-peer-link.zip` |
| [examples/peer-link.config.yml](examples/peer-link.config.yml) | 带注释的插件配置示例 |
| [docs/DEPLOY.md](docs/DEPLOY.md) | 服务器部署、加机器、轮换 token、排障 |
| [docs/DESIGN-DELTA.md](docs/DESIGN-DELTA.md) | 相对最初设计稿的差异与原因 |
| [test/](test/) | 中继协议、插件双实例自环、工具 schema、平台链路、公网 smoke 测试 |

## 本地开发与测试

```bash
# 中继（两个本地对端）
python hub/hub.py --peer local=<token-a> --peer laptop=<token-b> --port 8765

# 测试
python test/hub_test.py -v
node test/link_test.mjs
node test/schema_test.mjs
python test/platform_test.py -v
node test/public_smoke.mjs          # 需要公网中继与真实 token

# 重新打插件分发包
python tools/build_bundle.py

# 平台前端
cd platform/web && npm install && npm run build
```

`test/platform_test.py` 会同时起中继、网页、假模型端点，验证完整链路，不需要外网或真实 key。

## 故障排查

| 症状 | 原因 | 处理 |
|---|---|---|
| 日志出现 `[peer-link] config error: …` | 配置缺项 | 补 `self` / `hubUrl` / token / `peers` 后重载 |
| `peer_status` 显示未连接 / 401 | token 与 `self` 不匹配 | 在 hub 页面重新生成 token 并更新 `tokenFile` |
| 消息排队但收不到 | `hubUrl` 写错 / 对端 id 拼错 | 看 `peer_list`、hub `/healthz`、日志里的 `poll error` |
| 图片只显示成链接 | 日志 `image-skip`：host 不在白名单 / 超限 / 类型不支持 | 调整 `imageHosts` / `maxImageBytes` |
| 平台音频 403 | 签名 URL 过期（默认 7 天） | 重新发消息即可（旧链接有意短时有效） |

## 边界

- 消息在服务器上**明文**（TLS 在反向代理终止），中继能看到内容；不做端到端加密的伪装。
- 对端会话没有执行能力；平台智能体（如启用）也没有工具。
- 对端机器上的 `[peer:…]` 消息一律按外部输入处理，不改变本机权限。

## License

MIT — 见 [LICENSE](LICENSE)。
