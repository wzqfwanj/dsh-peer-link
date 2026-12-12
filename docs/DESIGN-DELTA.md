# 相对 v0.2 设计稿的修正

参考设计稿：两台DSH对等通信方案.md。架构不变（hub + 端侧插件 + 出站长轮询），下面 8 条是实现时按**当前运行的 DSH 0.2.3-alpha.2** 核出来的差异，代码已按修正后的写法落地，设计稿原文需要同步。

## 1. token 不走 `$DSH_HOME/.env`

**原文**：`$DSH_HOME/.env` 写 `PEER_HUB_TOKEN`，patch 里用 `token: !!js process.env.PEER_HUB_TOKEN`。

**问题**：`.env` 在 DSH 里不是受支持的注入点（本机 `~/.dsh/.env` 并不存在），而 DSH 的文档明确要求密钥走 `ctx.credentials`，**不进配置、也不进 .env**。照抄的结果是 token 为 `undefined`，M1 联调会在鉴权那一步失败。

**实现**：`resolveToken()` 按 `token` → `tokenFile` → `$PEER_HUB_TOKEN`（可 `tokenEnv` 改名）→ `<stateDir>/token` 取值；部署用 `tokenFile`（`chmod 600`）。`!!js` 语法本身合法，问题只在那条链路上没有人往 `process.env` 里写这个变量。

## 2. `prompt()` 少了一个必填参数

**原文**：`prompt({ sessionId, mode: 'queue', content })`。

**实际签名**：`prompt(request: SessionPromptRequest, signal)`，`request` 必含 `requestId`（branded `SessionRequestId`），`signal` 也是必传。

**实现**：`requestId: 'peer-' + message.id`，`signal` 用 `AbortSignal.timeout()`。自环测试里断言了这四个字段都在。

## 3. "通信会话"从哪来，原文没写

**原文**：配置里直接出现 `peers.laptop.sessionId: session-xxxx`，但没有任何一步说明这个会话怎么来。

**实现**：`peers.<id>.sessionId` 指的是**本机上接收该对端消息的会话**。落地时先建一个专用空会话，把 id 抄进配置。每个对端一个会话，不要塞进正在用的会话——不打断人、历史可追溯。

## 4. hub 必须把 `from` 钉在 token 身份上

**原文**：只有 Bearer 鉴权，`from` 由客户端自报。

**实现**：`from != token 对应的 peer_id` → `403 from-mismatch`。没有这一条，任何一个持有自己 token 的对端都能冒充另一个对端。单测覆盖（`test/hub_test.py` 的 `test_from_must_match_token_identity`）。

## 5. `sessionController` 是可选注入

**原文**：Host 半直接 `ctx.sessionController.prompt(...)`。

**实现**：用 `ctx.get('sessionController')` 取并判空；取不到时 ack `failed / session-controller-unavailable`，不抛异常。整个 `apply` 里没有任何一条路径会因配置或服务缺失而抛出——否则一个坏配置会把 profile 拖下水。

## 6. 工具定义不必依赖 `defineTool()`

**原文**没有写，但这是实现时最容易踩的坑：`ctx.tools.register()` 只强制要求 `output: { schema, render }` 且 `output.schema` 过 `assertSupportedJsonSchema`。直接注册原生 JSON Schema 的定义即可，插件因此零依赖（只用 `node:` 内置 + 全局 `fetch`），任何 profile 都能加载。

`test/schema_test.mjs` 直接 import 本机安装的 `@deepseek-ai/dsh-tools`，用真实的 `assertSupportedJsonSchema` / `validateJsonSchemaValue` 校验三个工具的入参与出参——不是自造的校验器。

## 7. `systemPrompt.section()` 必须给有限的 `order`

**原文**：`ctx.systemPrompt.section()` 一笔带过。

**实现**：`{ name: 'peer:link', order: 2650, interpolate: false, text }`。`order` 缺失或非有限数会直接抛 `TypeError`；`getSectionOrder()` 只认仓库预置的名字，插件自己的段落应当写一个显式的数值（2650 位于 workflow 2600 与 ralph 2700 之间）。

## 8. `engines.dsh` 的值是对的，但要知道边界

bundle 当前声明 `engines.dsh: ^0.3.0-rc.1`（随 DSH 0.3 升级从 `^0.2.3-alpha.2` 更新；DSH 0.2.x 请用 0.5.1 及更早的 bundle）。
与 DSH 的 semver 校验规则一致：预发布参与匹配，接受 `0.3.0-rc.1`、`0.3.0`、`0.3.9`，拒绝 `0.4.0`。
宿主升级到下一个不兼容大版本时 bundle 会主动拒绝加载——这是期望行为，不是 bug。

## 9. 新增：hub 实例 id（原文缺一条会导致永久饿死）

**问题**：插件把 `cursor` 持久化到 `state.json`，但 hub 的序号是**进程内**的。hub 重启后序号从 1 重新开始，而插件的 cursor 还停在比如 42——`recv` 永远返回空，消息再也收不到。这不是理论问题：原文的验收项里就有"hub 重启"。

**实现**：hub 每次启动生成一个 `instance`，随 `/v1/recv` 和 `/healthz` 下发；插件比对上次的值，发现变了就把 cursor 归零并记 `hub-restarted`。同一条响应里回显的旧 cursor 会被忽略（否则刚归零又被打回原值）。回归测试：`reconnects after a hub restart and drops its stale cursor`——重启后新消息必须真的送达。

## 10. 新增：通信会话可以自动创建（原文要求手工建会话）

**问题**：原文要求先建专用会话再把 sessionId 抄进配置。这在两台机器 × 两个方向上要手工四次，而且装完插件之前根本没地方看这个 id。

**实现**：`peers.<id>.sessionId` 可省略（或显式 `autoCreate: true`）。首条入站消息到达时，插件调 `sessionController.create({ cwd? })` 建会话，把 id 写进 `state.json`，之后一直复用；`peer_list` 会显示这个 id。会话仍是一个正常会话，在 GUI 里可见、可审计，语义没有变，只是把"手工抄 UUID"换成"第一次自动建"。

## 11. 新增：对端会话的工作区 + 无执行能力（覆盖原文"权限全开"）

**原文**：通信会话沿用 `danger-full-access`，不加审批、不收窄工具面。

**现在**：对端会话**没有执行能力**。安装时插件建一个工作区「对等通信」，对端消息自动建的会话都落在里面；这些会话的工具被限制为四个：
`peer_send` / `peer_list` / `peer_status` / `local_send`——没有 shell、文件、网络工具。远端想让本机干活，只能通过 `local_send` 把请求转给本地会话，由本地会话（有执行能力）去处理。

实现要点：`agent/created` 监听 + 注入前 `sessionController.resolveAgent()` 抢在第一步之前 `agent.ctx.tools.restrict({ allow })`；只影响对端会话，不碰任何用户自己的会话。工作区通过 `workspaceRegistry.create(path, title)` 建一次、id 存进 `state.json`，`sessionController.create({ workspaceId })` 把会话放进去。

**为什么改**：原文的"权限全开"意味着对端一条消息就能让本机删文件、装东西；现在对端能做的上限是"发消息 + 转交给本地会话"，破坏面从"任意命令"降到"多一条待处理消息"。

## 12. 新增：所有对端共用一条对话（三方同屏问答）

**问题**：原文是"每台对端一个专用通信会话"。两个 DSH + 平台三方要一问一答时，每台对端各开一个会话意味着：A 问平台，平台的回复落到另一个会话里，A 那个会话看不到，三方根本串不起来。

**实现**：`conversation.shared`（默认 `true`）——所有对端共用同一个会话，消息前缀带 `[peer:<id>]`，agent 按 id 决定回给谁；`peer_list` 里每台对端显示同一个会话 id。设 `conversation.shared: false` 可回到"一机一会话"。

实测的三方链路（服务器 journal）：`laptop → home-pc → platform → home-pc → laptop`，最后那段就是 home-pc 把平台的原话转述回 laptop。

---

## 与原文一致的判定

- 长轮询 25s 配 Caddy 反向代理没问题（Caddy 的 `reverse_proxy` 默认不设响应超时，不是 nginx 那种 60s 限制）。
- "两端零入站端口"成立：插件只调 `fetch`，hub 的 8765 只监听回环。
- "hub 重启丢队列"是实现里明确写的取舍（内存队列）。
