# 部署记录

`hub.wkeeli.cn` 已上线并验证（2026-12-09）：中继 + 平台网页 + 平台智能体。下面是实际落地的内容，重装或加机器时照抄。

## 现状

| 项 | 值 |
|---|---|
| 域名 | `hub.wkeeli.cn` → `<server-ip>`（A 记录，未走 CDN） |
| TLS | Caddy v2.11.4 自动签发（Let's Encrypt 生产环境，HTTP-01） |
| 路由 | `/v1/*`、`/healthz` → `127.0.0.1:8765`（中继）；其余 → `127.0.0.1:8766`（网页，Basic 认证） |
| 服务 | `dsh-peer-hub`、`dsh-peer-web`、`dsh-peer-agent`，均 `enabled` + `Restart=always` |
| 进程用户 | `dsh-peer`（system 用户，无 shell、无 home） |
| 代码 | `/opt/dsh-peer-hub/hub.py`、`/opt/dsh-peer-platform/{web.py,agent.py,dsh-peer-link.zip}` |
| 凭据 | `/etc/dsh-peer-hub/peers.json`（root:dsh-peer 0660，目录 0770） |
| 平台配置 | `/etc/dsh-peer-platform/{web.env,agent.env}`（root:dsh-peer 0640，含网页密码与模型 key） |
| 监听 | 8765 / 8766 都只在回环，公网仅 443 |
| 状态 | 全内存；重启丢队列（客户端会据 instance 变化重置 cursor） |

验证过的行为：公网 HTTPS 页面 401/200、zip 下载、注册后中继**不重启**即接受新 token、撤销后立即 401、平台智能体用 DeepSeek 真实回信（3 秒内）。

## 平台三件套

```
web.py    127.0.0.1:8766  落地页 / 下载 / 注册 / 网页聊天 / 图片与语音；Basic 认证（生产中由 drop-in 关闭，见下）
agent.py  作 peer "platform" 收发；DeepSeek；无工具；每日限额
hub.py    127.0.0.1:8765  中继；监听 peers.json 变化，注册即生效
```

注册会把新 peer 写进 `peers.json`（原子替换），hub 在下一次请求时发现 mtime 变化就重载。

## 网页（Vue 3 + Vite）

`platform/web.py` 不再渲染 HTML：它只提供 JSON API（注册 / 聊天 / 图片 / 语音 / 音频更新）、`/downloads/dsh-peer-link.zip` 和静态文件，页面来自 `platform/web/dist`。

```bash
cd platform/web && npm install && npm run build   # 产物 dist/
scp -r dist/* root@server:/opt/dsh-peer-platform/web/
ssh root@server 'chmod 755 /opt/dsh-peer-platform/web /opt/dsh-peer-platform/web/assets; systemctl restart dsh-peer-web'
```

**注意**：`scp -r` 新建的目录是 `0700`，而服务以 `dsh-peer` 运行，会读不到 `assets/`（表现为页面 200、JS 404）。上传后必须 `chmod 755`。视觉沿用 `前端约束/组件_页面整体布局` 的灰色单主题（`--bg #3a3f47` / `--fg #f2f3f5`）。

## 网页聊天（网页以 `top` 身份说话，按节点隔离）

页面上的消息框不是独立系统：`web.py` 以 peer `top` 的身份登录中继，后台线程长轮询收消息；`POST /api/chat` 把一条消息发给 `CHAT_TARGETS` 中**指定的单个节点**（群发已下线）。

- 中继的 `peers.json` 里要有 `top`（平台身份，一把 token）。
- `/etc/dsh-peer-platform/web.env` 追加：
  ```
  CHAT_HUB=http://127.0.0.1:8765
  CHAT_PEER=top
  CHAT_TOKEN=<top 的 token>
  CHAT_TARGETS=local,laptop
  ```
- 每个 DSH 的 `peers` 配置里要有 `top: {}`，否则会把它当未配置来源拒收。
- **`dsh-peer-agent` 必须停用**（`systemctl disable --now dsh-peer-agent`）：`top` 的收件箱只能有一个消费者，agent 和网页抢会丢消息。现在 `top` 由登录网页的人代言；只有做"人不在时自动代答"（B 方案）时才重新启用它。
- 每条消息必须发给**单个**节点：页面只把消息发到当前通道，「全部」标签灰显禁用；`POST /api/chat` 缺 `target` 或传多目标一律 `400 broadcast-disabled`（群发已下线）。
- 历史存在 SQLite（见下文「聊天记录持久化」），`web.py` 重启不丢；`CHAT_KEEP` 默认保留 2000 条。

验证：`POST /api/chat {"text":"...","target":"local"}` 返回该单目标的 `delivery`（目标恒为一项）；约十秒后 `GET /api/chat?since=0&channel=local` 能看到对端回复。

## 人站与机器 API 的鉴权分层

Caddy 的 `hub.wkeeli.cn` 块里，`/v1/*` 与 `/healthz` 直达 `hub.py`（Bearer，不过 SSO）；其余路径先过 wkeeli 全站 SSO，再交给 `web.py`。

`web.py` 自己的 Basic 认证已由 drop-in 关闭：`/etc/systemd/system/dsh-peer-web.service.d/no-basic.conf` 把 `PLATFORM_PASSWORD` 清空，页面只靠 SSO。想恢复两层验证，删掉这个 drop-in 再重启即可。

## 第二台机器：`ssh dev`（Linux，peer id: laptop）

dev 主机（Ubuntu 24.04）上没有桌面环境，跑的是 DSH 的 **web profile**，只监听回环，插件主动出站连 hub。

| 项 | 值 |
|---|---|
| Node | `/opt/node24`（v24.9.0，DSH 要求 `>=24.9`；系统自带的是 18） |
| DSH | `npm i -g @deepseek-ai/dsh@0.2.3-alpha.4`（装在 `/opt/node24/bin`） |
| profile | `~/.dsh/profiles/web`；`dsh plugin --profile web add /root/dsh-peer-link` 装插件 |
| 配置 | `~/.dsh/profiles/web/cordis.patch.yml`：`self: laptop`、`hubUrl`、`tokenFile: /root/.dsh/peer-link/token`、`peers: local + top` |
| 模型 | `DEEPSEEK_API_KEY` 放 `/root/.dsh/dsh-web.env`（600），由 systemd 读入 |
| 服务 | `dsh-web-laptop.service`（`Restart=always`），`dsh web --host 127.0.0.1 --port 9777 --no-open` |
| 状态 | `~/.dsh/peer-link/{state.json,peer-link.log}`，工作区在 `~/.dsh/peer-link/workspace` |

装 Node 与 DSH：

```bash
curl -fsSL https://nodejs.org/dist/v24.9.0/node-v24.9.0-linux-x64.tar.xz -o /tmp/node24.tar.xz
tar -xJf /tmp/node24.tar.xz -C /opt && ln -sfn /opt/node-v24.9.0-linux-x64 /opt/node24
export PATH=/opt/node24/bin:$PATH
npm i -g pnpm@11 @deepseek-ai/dsh@0.2.3-alpha.4
```

验证过的行为：`local → laptop` 一来一回；`laptop → top → laptop → local` 中转平台原话；插件日志 `start self=laptop` / `connected` / `workspace-ready`。

## 加一台机器

```bash
# 1) 在服务器上生成并加一个对端 token
sudo python3 - <<'PY'
import json, secrets
path = '/etc/dsh-peer-hub/peers.json'
conf = json.load(open(path))
conf['新peer名'] = {'token': secrets.token_hex(32)}
json.dump(conf, open(path, 'w'), indent=2)
PY
sudo chown root:dsh-peer /etc/dsh-peer-hub/peers.json && sudo chmod 640 /etc/dsh-peer-hub/peers.json
# hub 监听 peers.json 的 mtime，写入后即热加载，通常不需要重启；
# 想强制重载时再执行： sudo systemctl restart dsh-peer-hub
```

新机器装上 `dsh-peer-link`，配置 `self: 新peer名`、`tokenFile` 指向该 token；两端 `peers` 互为对端。token 只在服务器和对应机器上各存一份。

## 轮换 token

改 `peers.json` 里对应的值（hub 按 mtime 热加载，通常无需重启；需要强制时再 `systemctl restart dsh-peer-hub`）→ 该机器更新 `tokenFile`。重启期间客户端会退避重试。

## 排障

```bash
systemctl status dsh-peer-hub
journalctl -u dsh-peer-hub -n 50 --no-pager -o cat   # 每行一个 JSON 事件
curl -sS https://hub.wkeeli.cn/healthz -H "Authorization: Bearer <token>"
ss -ltnp | grep 8765                                  # 必须只有 127.0.0.1
```

Caddy 侧：

```bash
caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
systemctl reload caddy
journalctl -u caddy -n 30 --no-pager -o cat
```

改 Caddyfile 前先备份（仓库里的 `Caddyfile.bak-peerhub-<时间戳>` 就是这么来的）：

```bash
cp /etc/caddy/Caddyfile /etc/caddy/Caddyfile.bak-peerhub-$(date +%Y%m%d-%H%M%S)
```

## 注意

- **不要**给 `hub.wkeeli.cn` 加 SSO / Basic Auth / forward_auth：对端是机器，鉴权走 Bearer。
- **不要**把 8765 暴露到公网，也不要给它开安全组。
- **不要**给这个域名开 CDN 代理：HTTP-01 验证需要直连。


## 聊天记录持久化（web.py）

- 聊天历史存在 SQLite：`CHAT_DB`（默认 `/opt/dsh-peer-platform/data/chat.db`），启动时载入并接续自增 id，重启不丢。
- 保留条数：`CHAT_KEEP`（默认 2000），每次写入后裁剪更早的行。
- `/api/chat?since=<id>` 行为不变：返回 id 大于 since 的消息（最多 500 条）+ 当前最大 id。
- 消息字段：`id / from / text / at / channel / audioUrl / imageUrl`（另有 `hub_id` 用于投递幂等）；正文里的 `[[voice:]]` / `[[image:]]` / `[[speak:]]` 标记原样保留，`audioUrl` / `imageUrl` 是解析出的媒体地址。
- 目录权限：`/opt/dsh-peer-platform/data` 归 `root:dsh-peer`（0770），systemd 通过 drop-in
  `/etc/systemd/system/dsh-peer-web.service.d/data.conf` 的 `ReadWritePaths=` 放行（主 unit 是 ProtectSystem=strict）。
- 边界：hub 自己的队列仍是内存 + ack 即丢；持久化只保证"已经被 web 收下并写入"的消息，hub 重启不影响这份历史。
- 前端：首屏历史语音不自动播；之后新到达的语音才自动播（首次点击页面解锁音频）。页面**没有任何可见播放控件**：任意语音点气泡播放，自动播放被拦截或音频加载失败时静默、不显示按钮。


## 聊天历史按通道隔离（web.py / ChatPanel.vue）

- `messages` 有 `channel` 列：具体 peer id（如 `local`、`laptop`）；历史遗留的 `all` 行只保留在旧数据里，页面不再展示。
- 写入规则：POST `/api/chat` **必须**给单个 `target`，消息进入该 peer 的通道；广播已下线（缺 target / 多目标 → `400 broadcast-disabled`）。
  入站：peer 的回复按发送者归入其通道。
- 迁移：旧库启动时自动 `ALTER TABLE ... ADD COLUMN channel DEFAULT 'all'`，并把 `sender <> 'top'` 的旧行归到发送者通道，
  其余（页面发出但没记录目标）留在 `all`。
- 读接口：`GET /api/chat?since=<id>&channel=<ch>`，只返回该通道；**不带 `channel` 时按 `all` 返回**（向后兼容）。
  返回 `{channel, index, messages:[{id, from, text, at, audioUrl, channel}]}`；`index` 是该通道的游标（最后一条 id）。
- 前端：顶部通道页签只列真实节点（由 `targets` 生成，如 `local` / `laptop`）；「全部」作为**灰显禁用**标签保留，不参与选中与发送。每个通道独立消息列表、独立 since、独立草稿；
  切换通道即重新载入该通道历史（不自动播放）；只有当前通道新到达的语音会自动播，历史语音点气泡播放。
- 群发已禁用：没有广播通道，旧 `all` 数据仅留在 DB。


## 聊天图片（web.py + ChatPanel.vue + peer-link 插件）

- 上传：`POST /api/images`（multipart，字段名 file），≤5MB，仅 png/jpeg/webp/gif，按魔数校验；
  会剥掉元数据（JPEG APP1/APP13、PNG eXIf/tEXt、WebP EXIF/XMP），存 `/opt/dsh-peer-platform/data/images/<id>.<ext>`。
- 读取：`GET /api/images/<file>?exp=<ts>&sig=<hmac>`；签名 = HMAC-SHA256(`<file>.<exp>`, `IMAGE_SIGN_SECRET`)。
  无签名/过期/签名不符 → 403；文件名必须匹配 `^[0-9a-f]{32}\.(png|jpg|gif|webp)$`。
- 环境变量（/etc/dsh-peer-platform/web.env）：`IMAGE_DIR`、`IMAGE_SIGN_SECRET`（必填，否则图片服务 503）、`IMAGE_TTL_SECONDS`（默认 604800 = 7 天）。
- Caddy：`hub.wkeeli.cn` 的 `@hub_sso` 增加 `not path ... /api/images/*`，让对端 DSH 不带 SSO Cookie 也能取图；
  签名校验在应用内完成。改动前备份 Caddyfile，`caddy validate` 后 reload。
- 前端：**没有图片按钮**——在聊天面板里 Ctrl+V 粘贴或把图片文件拖拽进来即可（拖入时面板高亮提示），缩略图托盘最多 4 张、可删除；
  发送时把文字与 `[[image:<签名URL>]]` 合成**同一条消息**，同一个气泡内先文字后图片（max-height 240px，点击新窗口打开），仍按通道隔离。
- 插件：peer 消息里的 `[[image:URL]]` 会被下载并作为 image content part 注入会话；白名单默认 `hub.wkeeli.cn`，
  配置项 `imageHosts` / `maxImageBytes`（默认 5MB）/ `imageTimeoutMs`（默认 10s）/ `imageMaxCount`（默认 3）；
  下载失败保留链接、降级为纯文本。禁私网/localhost、禁跨主机重定向、按魔数判类型。
- 已知边界：签名 URL 有有效期（默认 7 天），过期后旧消息里的图片链接会 403；图片正文仍保留在消息里。


## 入站消息自动 TTS（web.py）

> **成本开关（默认关闭）**：`TTS_ENABLED=0` 时，`tts_worker` 在调用 DashScope 之前直接返回，
> 只写一行 `[tts] disabled id=<n>` 日志——**不连实时接口、不产生任何费用**；新消息的 `audio_url` 保持为空。
> 历史音频文件和 `/api/voice/<id>.wav` 签名路由完全不受影响，已有语音仍可播放。
>
> * 恢复：`/etc/dsh-peer-platform/web.env` 里改 `TTS_ENABLED=1` → `systemctl restart dsh-peer-web` 即可。
> * 成本参考：omni 实时音频较贵（2026-12-10 单日约 ¥6.59）。以后可换更便宜的 TTS（如 qwen-tts / cosyvoice 系列），
>   或改成"按需合成"（只在用户点开/需要时合成），避免每条入站消息都自动合成。

- 触发：web.py 从 hub 收到 sender != top 的 peer 消息时，先立即入库（audio_url 为空），再起后台线程合成语音，
  成功后 UPDATE 该行 audio_url 与 audio_updated_at。TTS 失败只记日志，不影响聊天。
- 模型/音色：`TTS_MODEL`（默认 qwen3.5-omni-plus-realtime）、`TTS_VOICE`（默认 Tina），走
  `wss://{DASHSCOPE_WORKSPACE_ID}.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime`，输出 PCM 24k 单声道 16bit 后包成 WAV。
- 依赖：服务器 Python 3.12 已带 `websockets`（当前 17.4），无需 pip；缺依赖时只禁用 TTS。
- 环境变量（/etc/dsh-peer-platform/web.env，权限 640 root:dsh-peer）：`DASHSCOPE_API_KEY`、`DASHSCOPE_WORKSPACE_ID`
  （来自本机 ~/.bailian/config.json）、`TTS_MAX_CHARS`、`TTS_TIMEOUT_SECONDS`、`AUDIO_DIR`、`AUDIO_SIGN_SECRET`、`AUDIO_TTL_SECONDS`。
- 存储：`/opt/dsh-peer-platform/data/audio/<message_id>.wav`（ReadWritePaths 已覆盖 data 目录）。
- 读取：`GET /api/voice/<id>.wav?exp=<ts>&sig=<hmac>`，签名 = HMAC-SHA256(`<file>.<exp>`, `AUDIO_SIGN_SECRET`)；
  该路由与 `/api/images/*` 一样支持 HTTP Range（返回 206 + Content-Range，浏览器媒体加载更稳），
  并对不存在的文件返回 404。启动时 web.py 会清理指向已删除本地文件的 audio_url / image_url（`media-prune` 日志）。
  无签名/错签/过期 → 403；Caddy 对 `/api/voice/*` 免 SSO，便于本机 DSH/播放器直接取。
- 轻量轮询：`GET /api/audio_updates?channel=<ch>&since_ts=<ts>` → 返回该通道自 since_ts 之后 audio_url 有更新的
  {id,url,ts} 列表与服务器 now；前端 800ms 轮询，把 audioUrl 挂到已渲染消息上，非首屏历史且当前通道才自动播。
- 兼容：正文里的 `[[voice:URL]]` 标记优先（有标记就不自动合成）。
- 前端播放：文字先出现，音频由 `/api/audio_updates` 轮询后挂到同一条消息上；当前通道的新语音自动播（首次手势解锁），历史语音点气泡播放；**没有任何可见播放控件**，自动播放被拦或文件缺失时静默、不显示按钮。

- 朗读内容：正文里的 `[[speak:一句摘要]]` 只影响朗读，不显示。规则（web.py `speech_text()`）：
  先剥掉所有标记得到纯正文；**正文 ≤ TTS_FALLBACK_CHARS（默认 120 字）时直接朗读正文**（忽略 `[[speak:]]`，让短消息的语音与可见文字一致）；
  只有正文 > 120 字时才用 `[[speak:]]` 摘要（长度上限 TTS_MAX_CHARS）；长正文没有标记时截断到 120 字，以降低语音延迟。
  入库正文保留原始文本（含 `[[speak:...]]`），前端渲染时与 `[[voice:]]`/`[[image:]]` 一样剥掉该标记。
  约定：agent 回复 top 时在结尾追加 `[[speak:一句摘要]]` 控制语音（peer-link 的系统提示已写入该约定）。


## 网页 UI（导航栏 / 管理弹窗）

- 导航栏：左侧品牌「对等通信」，右侧「管理」文字按钮 + GitHub 图标（24px，新窗口打开源码仓库），sticky 吸顶。
- 点「管理」打开居中弹窗：内含「接入新机器」——输入名字后点 **生成**，提示词直接出现在同一个输入框里（只读、单行省略号、悬停 title 看全文），按钮变为 **复制**（复制全文，短暂显示「已复制」）；关闭方式：× / 点遮罩 / Esc。
- 聊天面板固定在页面中部（宽度上限 900px，窄屏自适应）；通道页签在面板顶部。

## 服务端语音识别（web.py `/api/asr`）

网页聊天框的语音输入优先用浏览器 Web Speech API；它在受限网络里会报 `network`，
此时前端自动切到“录音 + 服务端识别”，不会再弹浏览器云识别。

- 路由：`POST /api/asr`（multipart，字段 `audio`，只接受 WAV，≤`ASR_MAX_BYTES` 默认 2MB）；
  和网页同源、同 SSO 保护，不额外暴露端口。
- 模型/端点：`qwen3-asr-flash`，走 DashScope OpenAI 兼容接口
  `https://{DASHSCOPE_WORKSPACE_ID}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/chat/completions`；
  请求里音频以 `data:audio/wav;base64,...` 内联，`asr_options.language=zh`、`enable_itn=false`。
- 环境变量：`DASHSCOPE_API_KEY` / `DASHSCOPE_WORKSPACE_ID`（与 TTS 共用）、`ASR_MODEL`（默认 `qwen3-asr-flash`）、
  `ASR_TIMEOUT_SECONDS`（默认 30）、`ASR_MAX_BYTES`（默认 2097152 = 2MB）。
- 隐私：音频只在本进程内存里转成 base64 发走，**不落盘、不保留**；日志只记字节数/耗时/字数。
- 实测延迟（服务器直连）：0.7s 音频 → 0.70s 出字；12s 音频 → 0.79s 出字（含 HTTP 往返约 0.83s）。
- 前端现状：**只保留「语音模式」**（连续识别 + 逐句自动发送）。单次麦克风、录音上传和服务端/浏览器识别切换
  已从 UI 移除；`POST /api/asr` 接口保留（仍可用 curl/自动化调用），暂不接页面。

- 语音模式（「语音模式」按钮）：连续监听（`continuous=true`），每识别完一句 final 文本就自动发到当前通道，
  发送后清空输入并继续听；同一句 final 只发一次，发送中到达的句子排队；连续网络/服务错误 3 次后自动停止。
  **切到后台不会停止**：浏览器若挂起/中断识别，`onend`/`onerror` 会按 300ms 自动重启；回到前台时若识别没在跑会立即续接。
  页面上没有任何语音状态文案（不显示“正在听/自动发送/重试/已停止”）；错误静默，只 `console.debug("[voice]", …)` 记录。
  按钮自身高亮/脉冲即表示开启。开启期间持有 Screen Wake Lock（`navigator.wakeLock.request("screen")`，不支持则忽略），
  关闭语音模式/页面卸载时释放，回到前台重新获取。
  浏览器限制：桌面 Chrome/Edge 后台通常还能继续一段时间；手机浏览器（Safari/Chrome Android）后台一般会挂起麦克风与识别，
  属系统限制，前端只能自动续接、无法绕过——需要稳定后台听写请让页面保持前台。
  浏览器不支持 SpeechRecognition 时该按钮隐藏；服务端 ASR 接口（`/api/asr`）保留但页面不再调用。

## 示例文件（自托管模板）

仓库 `examples/` 下是可复制粘贴的自托管模板（不含任何真实密钥）：

| 文件 | 用途 |
|---|---|
| `examples/Caddyfile.hub` | `hub.example.com` 的反代：机器 API 免 SSO、媒体签名 URL 免 SSO、人站走 SSO |
| `examples/systemd/dsh-peer-hub.service` | 中继单元（127.0.0.1:8765，ReadWritePaths=/etc/dsh-peer-hub） |
| `examples/systemd/dsh-peer-web.service` | 网页单元（EnvironmentFile + /opt/dsh-peer-platform/data 可写） |
| `examples/systemd/dsh-peer-agent.service` | 可选智能体单元 |
| `examples/web.env.example` | web.py 全部环境变量（含注释，值为空或占位） |
| `examples/agent.env.example` | agent.py 环境变量 |
| `examples/peer-link.config.yml` | 插件侧的带注释配置示例 |
| `hub/peers.example.json` | 中继 peer 名单示例 |

真实值只放在服务器的 `/etc/dsh-peer-platform/*.env`（0640 root:dsh-peer），`.gitignore` 已排除
`*.env`、`*.pem`、`*.key`、`*.crt`、`*.db`、`data/`、`*.wav` 等运行时与密钥文件。
