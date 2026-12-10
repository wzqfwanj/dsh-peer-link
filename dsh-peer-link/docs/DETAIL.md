# dsh-peer-link（对等通信插件）

让两台机器上的 DSH 互相发消息。本插件只负责**端侧**：接 hub 的消息、注入会话、提供发消息的工具。中继是 `peer-hub`（单文件 Python，见仓库根目录 `hub/`）。

## 能力

- **收**：Host 侧一直挂着一个出站 HTTP 长轮询（`GET /v1/recv`），不需要公网 IP、不监听任何入站端口。收到消息后调 `ctx.sessionController.prompt({ sessionId, mode: 'queue' })`，把它作为一条普通用户消息注入配置好的会话，冷会话会自动恢复。
- **发**：模型调用 `peer_send` 工具，插件打到 `POST /v1/send`，最多等 8 秒拿到对端 ack。
- **看**：`peer_list` 列出对端与在线状态；`peer_status` 报告本端连接、cursor、错误。两者都不会打印 token。
- **转**：`local_send` 把请求转给本机另一个会话（真正有执行能力的那个）。
- **约束**：注册一段 system prompt，说明 `[peer:<id>]` 开头的是**另一台机器**的请求、不是本机用户的授权，并且要求只在有实质内容时回复。
- **隔离**：安装后自动创建一个工作区「对等通信」，对端会话都落在里面；这些会话被限制成只能调 `peer_send` / `peer_list` / `peer_status` / `local_send`，外加（若装了会话工具插件并为其打开开关）`session_comm_list` / `session_comm_send`，**没有 shell、文件、网络工具**。远端要让本机干活，只能通过 `local_send` 转给本地会话，由本地会话的用户侧决定。
- **同一条对话**：所有对端共用同一个会话（`conversation.shared`，默认开），所以三台机器（两个 DSH + 平台智能体）的问答都在同一份记录里，agent 按 `[peer:<id>]` 分辨回给谁。想要"每台对端一个独立会话"，设 `conversation.shared: false`。

## 配置

插件行默认是 `config: {}`，`normalize()` 会校验并**拒绝运行**（只打一行日志，不抛异常、不影响 profile 启动）。填好这几项即可：

```yaml
- id: peer-link
  name: '@local/dsh-peer-link'
  config:
    self: home-pc                       # 本机 peer id，必须与 hub 的 peers.json 一致
    hubUrl: https://hub.wkeeli.cn       # 末尾斜杠会被去掉
    tokenFile: 'C:\Users\me\.dsh\peer-link\token'
    peers:
      laptop:
        sessionId: session-xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx   # 可省略：省略则首条消息时自动建一个
        allowInbound: true              # 可选，false 时收下但不注入
    pollTimeoutMs: 25000
    limits:
      maxHop: 6
      maxBytes: 32768
    behavior:
      sendMeta: false                   # 入站前缀里是否带 thread / hop
```

**token 的解析顺序**：`token` → `tokenFile` → `$PEER_HUB_TOKEN`（可用 `tokenEnv` 改名）→ `<stateDir>/token`。它不会出现在日志里。

**会话从哪来**：`peers.<id>.sessionId` 指定接收该对端消息的会话。**不填**（或写 `autoCreate: true`）时，插件在第一条消息到达时用 `sessionController.create()` 建一个专用会话，把 id 记进 `state.json`，之后一直复用——会话在 GUI 里和普通会话一样可见。会话被归档后注入会失败，发送方会收到 `nack: session-unavailable`。

## 运行时文件

| 路径 | 内容 |
|---|---|
| `<stateDir>/state.json` | cursor、去重 id 集合、每个 thread 的 hop |
| `<stateDir>/peer-link.log` | 每行一个 JSON 事件（start / connected / injected / sent / reject / poll-error …） |

`stateDir` 默认 `$DSH_HOME/peer-link`。

## 已知边界

- **至少一次投递**：对端在 ack 之前崩溃，重启后会重新收到同一条；本地去重集合保证不会触发第二次 turn。
- **hub 队列在内存里**：hub 重启 = 排队的消息丢失（M0–M2 的取舍）。
- **入站文本是不可信输入**：它不改变本机权限，system prompt 里已明确写了这一点。
- **没有 UI**：面板、附件、`/peer` 命令都还在 M2/M3。

## 自测

仓库根目录：

```
python test\hub_test.py -v     # hub 协议（34 条）
node test\link_test.mjs        # 插件 + hub 的双实例自环（8 条）
node test\schema_test.mjs      # 用真实 dsh-tools 校验工具 schema
```
