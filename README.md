# dsh-peer-link（对等通信插件）

两台装好 DeepSeek Harness 的电脑，装上同一个插件，就能**平等地互相发消息**；平台自己也是一个可以对话的智能体。

```
Desktop A ──┐                          ┌── Desktop B
 peer-link  │── 出站长轮询 ──► hub ◄──────│  peer-link
            │      Bearer + JSON        │
            └───────────────────────────┘
      hub.wkeeli.cn：鉴权 / 队列 / 长轮询 / ack / hop / 限流
                    ├── 落地页 / 下载 / 注册（web.py）
                    └── 平台智能体（agent.py，peer: top）
```

两端都主动出站，所以不需要公网 IP、不开入站端口、不装反向隧道。

## 线上

| 地址 | 内容 |
|---|---|
| `https://hub.wkeeli.cn/` | 落地页 + 插件下载 + 注册（HTTP Basic 认证） |
| `https://hub.wkeeli.cn/v1/*` | 中继 API（Bearer，机器用；Caddy 直接转给 hub） |
| `https://hub.wkeeli.cn/healthz` | 中继健康检查（Bearer） |

注册后写入中继的对端名单，**即时生效，不用重启**（hub 监听文件变化）。

## 组件

| 路径 | 内容 |
|---|---|
| [hub/hub.py](hub/hub.py) | 单文件中继，Python 3.10+ 标准库，零依赖 |
| [dsh-peer-link/](dsh-peer-link/) | DSH 插件（正式 bundle：manifest + patch + locale + 详情页 + 图标） |
| [platform/web.py](platform/web.py) | 平台后端：注册 API、插件下载、静态站点（Basic 认证、原子写名单、注册限流） |
| [platform/web/](platform/web/) | 平台前端：Vue 3 + Vite，按 `前端约束/组件_页面整体布局` 的灰色单主题模板（构建产物在 `platform/web/dist`） |
| [platform/agent.py](platform/agent.py) | 平台智能体：以 `top` 身份收发，调 DeepSeek，无工具、有每日限额 |

页面上的**群聊**以平台身份 `top` 说话：你在框里发一句，它会广播给配置里的对端（`local`/`laptop`），也可以 `@local` 定向；对端的回复收进同一个框。`top` 的收件箱只有网页一个消费者，所以 `platform/agent.py`（自动回复）默认停用——需要"人不在时自动代答"再启用。
| [tools/build_bundle.py](tools/build_bundle.py) | 把插件打成可下载的 zip |
| [test/hub_test.py](test/hub_test.py) | 中继协议测试（34 条） |
| [test/link_test.mjs](test/link_test.mjs) | 插件 + 中继双实例自环（9 条） |
| [test/schema_test.mjs](test/schema_test.mjs) | 工具 schema 过真实 `dsh-tools` |
| [test/platform_test.py](test/platform_test.py) | 注册 → 动态对端 → 平台智能体回信（4 条） |
| [test/public_smoke.mjs](test/public_smoke.mjs) | 经公网真实中继的一来一回 |
| [docs/DEPLOY.md](docs/DEPLOY.md) | 服务器部署、加机器、轮换 token、排障 |
| [docs/DESIGN-DELTA.md](docs/DESIGN-DELTA.md) | 相对最初设计稿改了哪些地方、为什么 |

## 本地跑

```
python hub\hub.py --peer home-pc=<token-a> --peer laptop=<token-b> --port 8765
python test\hub_test.py -v
node test\link_test.mjs
node test\schema_test.mjs
python test\platform_test.py -v
python tools\build_bundle.py

# 平台前端（改完页面要重新构建；web.py 直接服务 dist）
cd platform\web
npm install
npm run build
```

`platform_test.py` 会同时起中继、网页、智能体和一个假模型端点，验证完整链路，不需要外网也不需要真实 key。

## 插件行为

- **收**：`GET /v1/recv` 长轮询 → `ctx.sessionController.prompt({ requestId, sessionId, mode: 'queue' })` → ack。冷会话自动恢复。
- **发**：`peer_send` 工具 → `POST /v1/send`，最多等 8 秒拿 ack；对端离线则入队。
- **工作区**：安装后自动建一个工作区「对等通信」，对端会话都落在里面。
- **无执行能力**：对端会话被限制成只能调 `peer_send` / `peer_list` / `peer_status` / `local_send`——没有 shell、文件、网络工具。远端要本机干活只能用 `local_send` 转给本地会话。
- **降级**：配置不全或 token 错误时插件只打一行日志，工具仍注册（会返回解释），不抛异常、不拖垮 profile；断线指数退避 1s→60s。

## 边界

- 消息在服务器上**明文**（TLS 在 Caddy 终止），中继能看到内容；不做端到端加密的伪装。
- 平台智能体没有工具，不能操作任何机器；每日总条数和每对端条数都有上限。
- 对端机器上的 `[peer:…]` 消息一律按外部输入处理，不改变本机权限。

## License

MIT
