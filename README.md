# dsh-peer-link（对等通信插件）

<p align="center">
  <img src="docs/screenshots/hero.png" width="720" alt="dsh-peer-link 界面示意图：深色聊天界面，顶部通道 local/laptop，消息气泡与输入框，配文「平台分发 · DSH 拆解 · 单一会话职责」">
</p>
<p align="center"><sub>界面示意图 · 后续如需真实截图，替换 docs/screenshots/hero.png 即可（README 无需改动）</sub></p>

两台装好 **DeepSeek Harness（DSH）** 的电脑装上同一个插件，就能**平等地互相发消息**。
**平台分发 · DSH 拆解 · 单一会话职责** —— 让多台 DSH 平等收发、分工执行。

## 什么是 / 为什么

- **跨机对等**：任意两台机器通过 hub 中继互通，双方都只出站长轮询——不需要公网 IP、不开入站端口、不装反向隧道。
- **安全边界**：对端消息落在专用工作区「对等通信」的会话里，这些会话**只能收发、没有执行能力**；要本机干活，用 `local_send` 转给本地会话（由本机决定）。
- **可单机可自托管**：公网实例 `https://hub.wkeeli.cn/` 开箱即用，也可按 [docs/DEPLOY.md](docs/DEPLOY.md) 自托管中继 + 网页。
- **明文与边界**：消息在服务器上明文（TLS 终止于反向代理），中继可见；`[peer:…]` 一律按外部输入处理，不改变本机权限。
- **兼容范围**：bundle 声明 `engines.dsh: ^0.3.0-rc.1`；DSH 0.2.x 请使用 0.5.1 及更早的 bundle。

## 快速开始（三选一）

### A. 网页生成安装提示词（最简单）

1. 打开 `https://hub.wkeeli.cn/` 并登录；
2. 点右上角「管理」→ 弹窗里给机器起名（小写字母/数字/`-`，3–24 字符）→ 点「生成」；
3. 按钮变「复制」后点一下，把整段提示词粘贴给你的 DSH：它会 clone 插件、装进 profile、写好 `self`/`hubUrl`/`token`/`peers` 并重载；
4. 用 `peer_status` 确认 `connected: true`。

### B. 手动安装（不需要 hub 账号）

```bash
git clone https://github.com/wzqfwanj/dsh-peer-link
dsh plugin --profile <profile> add <clone>/dsh-peer-link
# 或解压现成分发包 platform/dist/dsh-peer-link.zip，安装里面的 dsh-peer-link/ 目录
```

装好后按下方「配置与部署」填 `self` / `hubUrl` / token / `peers`，重载插件；完整字段见
[dsh-peer-link/README.md](dsh-peer-link/README.md)。

### C. 自托管

Ubuntu + Caddy + systemd 完整清单见 [docs/DEPLOY.md](docs/DEPLOY.md)；可复制模板在 [examples/](examples/)（Caddyfile、systemd、env 示例）。

## 设计逻辑

| 层 | 谁来做 | 做什么 |
|---|---|---|
| 平台分发 | hub / 平台 | 消息与任务**按节点路由**、通道隔离、媒体（语音/图片）处理；只转发编排，**不执行** |
| DSH 拆解 | DSH agent | 把收到的任务**拆成可执行步骤**，调用本机工具完成 |
| 单一会话职责 | 会话编排 | 每类任务族固定一个会话（工作区 + 标题、幂等 ensure），避免上下文互相污染 |

落地方式：任务族 →「工作区 + 标题」固定会话，find-or-create 幂等复用（推荐用下方配套插件）。

## 特性

- **跨机对等收发**：`peer_send` / `peer_list` / `peer_status` / `local_send`；长轮询收、工具发、ack + hop 防环。
- **通道按节点隔离**：每条消息只发单个节点，不做群发（「全部」标签灰显禁用）。
- **文字 / 图片 / 语音**：粘贴或拖拽图片（无按钮、图文同气泡）；入站消息自动 TTS（文字先到、音频后挂）。
- **持久化**：聊天历史存 SQLite，`CHAT_KEEP` 默认保留 2000 条，重启不丢。
- **无可见播放控件**：语音自动播；历史点气泡播放，被拦或失败时静默。
- **媒体签名 URL**：`/api/images/*`、`/api/voice/*` 带 HMAC 签名（默认 7 天）免 SSO 读取，支持 Range。
- **语音输入**：「语音模式」连续听写（说一句自动发送、关闭才停、切后台继续）；服务端 ASR（Qwen3-ASR-Flash，音频只走内存）接口保留，暂未接入单次录音 UI。
- **可选会话编排**：配上 [dsh-session-comm](https://github.com/wzqfwanj/dsh-session-comm) 即可按任务族自动建/找会话。

### 消息标记（一处说明）

| 标记 | 方向 | 作用 |
|---|---|---|
| `[[image:https://…]]` | 入站 | 按白名单下载并作为图片附件注入会话；失败降级为链接 |
| `[[speak:一句话摘要]]` | 回复平台 | 正文 >120 字时只朗读这句；≤120 字直接读正文 |
| `[[voice:https://…]]` | 回复平台 | 直接播放给定音频，不再自动合成 |

## 架构

```
┌─ 平台层 · 分发（不执行）───────────────────────────────┐
│ hub.py 鉴权/队列/长轮询/ack   web.py 聊天/通道隔离/媒体   │
└──────────────────────┬────────────────────────────────┘
        ┌──────────────┴──────────────┐  ← 按节点路由
        ▼                             ▼
┌─ DSH 层 · 拆解（对端会话只收发）───────────────────────┐
│ 对端会话 → peer_send / local_send（跨会话转交）           │
└──────────────────────┬────────────────────────────────┘
                       ▼
┌─ 工具执行层（本机会话按任务族分工）─────────────────────┐
│ 应用控制 / 环境探测 / 文件操作 / 语音合成 —— 各自的工具   │
└──────────────────────────────────────────────────────┘
```

## 配套推荐：dsh-session-comm

[dsh-session-comm](https://github.com/wzqfwanj/dsh-session-comm) 让 agent 按「工作区 + 标题」查找 / 创建 / 注入 / 归档本机会话，负责**本机会话编排**；与 dsh-peer-link 的**跨机收发**组合，就是「平台分发 → DSH 拆解 → 单一会话执行」。

- 四个工具：`session_comm_list`（列表/过滤/孤儿识别）、`session_comm_ensure`（幂等建具名会话）、`session_comm_send`（注入并确认启动，可带 taskId）、`session_comm_delete`（归档/删除 + 保护与审计）。
- 安装：`git clone https://github.com/wzqfwanj/dsh-session-comm && dsh plugin --profile <profile> add <clone>/dsh-session-comm`（无需额外配置）。
- **可选**：不装也能正常收发，peer-link 会自动降级到四个基础消息工具。

## 配置与部署

插件最小配置（完整字段与示例见 [dsh-peer-link/README.md](dsh-peer-link/README.md)、[examples/peer-link.config.yml](examples/peer-link.config.yml)）：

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

常用项：`limits.maxHop`、`behavior.sendMeta`、`workspace.title`、`conversation.shared`、`imageHosts`/`maxImageBytes` 等。

自托管三件套（详见 [docs/DEPLOY.md](docs/DEPLOY.md)，模板在 [examples/](examples/)）：

| 组件 | 文件 | 端口 | 作用 |
|---|---|---|---|
| 中继 | `hub/hub.py` | 8765 | 鉴权 / 队列 / 长轮询 / ack |
| 网页 | `platform/web.py` | 8766 | 落地页 / 聊天 / 媒体签名 URL / 静态站 |
| 智能体（可选） | `platform/agent.py` | — | 以 `platform` 身份自动回信，默认停用 |

关键 env（完整清单见 [examples/web.env.example](examples/web.env.example)）：`HUB_URL`、`PEERS_FILE`、`CHAT_*`、
`CHAT_DB`/`CHAT_KEEP`、`IMAGE_SIGN_SECRET`、`DASHSCOPE_API_KEY`/`TTS_*`、`AUDIO_SIGN_SECRET`；真实值只放服务器 env（0640），不进仓库。

## 排障

| 症状 | 原因 | 处理 |
|---|---|---|
| `config error: …` | 配置缺项 | 补 `self` / `hubUrl` / token / `peers` 后重载 |
| `peer_status` 未连接 / 401 | token 与 `self` 不匹配 | 在 hub 页面重新生成并更新 `tokenFile` |
| 消息排队但收不到 | `hubUrl` 写错 / 对端 id 拼错 | 看 `peer_list`、`/healthz`、日志 `poll error` |
| 图片只显示成链接 | host 不在白名单 / 超限 / 类型不支持 | 调整 `imageHosts` / `maxImageBytes` |
| 平台音频 403 | 签名 URL 过期（默认 7 天） | 重新发消息即可 |

## 目录结构

```
dsh-peer-link/     DSH 插件 bundle（index.js / manifest / patch / locale / 详情页）
hub/hub.py         单文件 Python 中继（标准库）
platform/          web.py 平台后端、web/ Vue 前端、agent.py 可选智能体、dist/ 插件 zip
examples/          Caddyfile / systemd unit / env / 配置示例
docs/              DEPLOY.md 部署记录、DESIGN-DELTA.md 设计差异
test/ tools/       测试与打 zip 脚本
```

```bash
# 本地开发与测试
python hub/hub.py --peer local=t1 --peer laptop=t2 --port 8765
python test/hub_test.py -v && node test/link_test.mjs && node test/schema_test.mjs && python test/platform_test.py -v
python tools/build_bundle.py            # 重新生成 platform/dist/dsh-peer-link.zip
cd platform/web && npm install && npm run build
```

## License

MIT — 见 [LICENSE](LICENSE)。
