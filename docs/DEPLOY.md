# 部署记录（M1 服务端）

`hub.wkeeli.cn` 已上线并验证（2026-12-09）。下面是实际落地的内容，重装或加机器时照抄。

## 现状

| 项 | 值 |
|---|---|
| 域名 | `hub.wkeeli.cn` → `8.133.209.25`（A 记录，未走 CDN） |
| TLS | Caddy v2.11.4 自动签发（Let's Encrypt 生产环境，HTTP-01） |
| 反代 | `Caddyfile` 独立站点块 → `127.0.0.1:8765`，`flush_interval -1` |
| 服务 | systemd `dsh-peer-hub.service`，`enabled` + `Restart=always` |
| 进程用户 | `dsh-peer`（system 用户，无 shell、无 home） |
| 代码 | `/opt/dsh-peer-hub/hub.py`（root:root 0644） |
| 凭据 | `/etc/dsh-peer-hub/peers.json`（root:dsh-peer 0640） |
| 监听 | `127.0.0.1:8765`，公网只经 443 |
| 状态 | 全内存；重启丢队列（客户端会据 instance 变化重置 cursor） |

验证过的行为：公网 HTTPS `healthz` 正常、两台"插件实例"经公网一来回 175 ms（重启后 104 ms）、hub 重启后自动重连且消息不丢。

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
sudo systemctl restart dsh-peer-hub
```

新机器装上 `dsh-peer-link`，配置 `self: 新peer名`、`tokenFile` 指向该 token；两端 `peers` 互为对端。token 只在服务器和对应机器上各存一份。

## 轮换 token

改 `peers.json` 里对应的值 → `systemctl restart dsh-peer-hub` → 该机器更新 `tokenFile`。全量重启用 2 秒，期间客户端退避重试。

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
