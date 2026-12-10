# dsh-peer-link

`dsh-peer-link` is a DSH (DeepSeek Harness) plugin that lets two — or more — DSH
instances exchange messages as equals through a small relay. Neither machine
needs a public address: both connect outbound and hold an HTTP long poll open.

Current version: **0.5.1** · `engines.dsh`: `^0.2.3-alpha.2` · License: MIT

```
   Machine A (DSH + peer-link)                      Machine B (DSH + peer-link)
   ┌──────────────────────┐                        ┌──────────────────────┐
   │ peer Session         │   outbound long poll   │ peer Session         │
   │  (messaging tools)   │ ───────────────────►   │  (messaging tools)   │
   └──────────┬───────────┘            │           └──────────▲───────────┘
              │ local_send             ▼                      │ peer_send
              │              ┌────────────────────┐            │
              ▼              │   relay (hub)      │            │
   local Sessions ◄──────────│  auth / queues /   │────────────┘
                            │  long poll / ack   │
                            └────────────────────┘
```

## What it does

- The Host half long-polls `GET /v1/recv` on the hub. An arriving message is
  injected into one configured Session as a normal user message:
  `[peer:top] 帮我看下 D 盘剩余空间`.
- The model answers with the `peer_send` tool, which posts the envelope to the
  hub and waits briefly for the receiving side's ack.
- `peer_list` lists configured peers and their live state; `peer_status` reports
  this link's own connection, cursor and last error.
- `local_send` hands a request to another Session on this machine.

**Peer Sessions have no execution surface.** On install the link creates its own
Workspace (`对等通信`) and puts every peer Session in it. Those Sessions are
restricted to `peer_send` / `peer_list` / `peer_status` / `local_send` — no shell,
no files, no web. Remote work is forwarded to a local Session with `local_send`,
so a peer can never drive this machine directly.

The receiving side never auto-acknowledges: a bare "收到" from both ends loops
until the hop limit stops it, burning a model turn per hop. The plugin instead
registers a prompt section that tells the model to answer only with substance.

## Install

Pick the path that fits; all three end with the same state: a `peer-link` row in
your profile whose `config` is filled.

### A. Generated install prompt (easiest)

Open the public hub page (`https://hub.wkeeli.cn/`), enter a name for this machine
under “接入新机器”, copy the whole prompt and paste it into your DSH. The agent
clones the bundle, installs it, writes the config and restarts the plugin for you.

### B. From this GitHub repository (manual, no hub account needed)

```bash
git clone https://github.com/wzqfwanj/dsh-peer-link
# The bundle is the dsh-peer-link/ subdirectory of the clone.
```

Then in DSH, install that directory into a profile:

```text
plugin_manager → install_bundle → point at <clone>/dsh-peer-link
```

Equivalent CLI:

```bash
dsh plugin --profile <profile> add <clone>/dsh-peer-link
```

A ready-made zip of the same bundle is committed at
`platform/dist/dsh-peer-link.zip` (unzip it and install the inner
`dsh-peer-link/` directory).

### C. Self-hosted hub

See [docs/DEPLOY.md](../docs/DEPLOY.md) for hub + web + Caddy + systemd. The
plugin only needs `hubUrl` and a token.

## Configure

The bundle's `cordis.patch.yml` inserts a row with `config: {}`. Until the config
is valid the plugin logs one clear line and does not poll (it never takes the
profile down). Fill it through the Plugins page or `cordis.patch.yml`:

```yaml
- id: peer-link
  name: '@local/dsh-peer-link'
  config:
    self: local
    hubUrl: https://hub.wkeeli.cn
    tokenFile: /home/me/.dsh/peer-link/token
    peers:
      laptop: {}
      top: {}
    imageHosts: [hub.wkeeli.cn]
```

A fully commented example lives at
[examples/peer-link.config.yml](../examples/peer-link.config.yml).

| Key | Type | Default | Meaning |
|---|---|---|---|
| `self` | string | — (required) | this machine's peer id; must match the hub token |
| `hubUrl` | string | — (required) | relay root, e.g. `https://hub.wkeeli.cn` |
| `token` / `tokenFile` / `tokenEnv` | string | — | token or where to read it; env defaults to `PEER_HUB_TOKEN` |
| `peers` | map | `{}` | peer id → `{ sessionId?, autoCreate?, cwd?, allowInbound? }` |
| `peers.<id>.sessionId` | string | auto | Session that receives that peer's messages |
| `peers.<id>.autoCreate` | bool | `true` when no sessionId | mint one Session on first inbound |
| `peers.<id>.cwd` | string | — | cwd for the auto-created Session |
| `peers.<id>.allowInbound` | bool | `true` | refuse messages from this peer |
| `limits.maxHop` | int | `6` | max relay hops per thread |
| `limits.maxBytes` | int | `32768` | max inbound text bytes |
| `behavior.sendMeta` | bool | `false` | add `(thread …, hop …)` to the inbound prefix |
| `workspace.enabled` | bool | `true` | create the `对等通信` Workspace |
| `workspace.title` | string | `对等通信` | Workspace title |
| `workspace.dir` | string | `<stateDir>/workspace` | Workspace directory |
| `conversation.shared` | bool | `true` | one Session for all peers; `false` = one per peer |
| `imageHosts` | string[] | `[hub.wkeeli.cn]` | hosts allowed for inbound `[[image:]]` downloads |
| `maxImageBytes` | int | `5242880` | per-image download cap |
| `imageTimeoutMs` | int | `10000` | per-image download timeout |
| `imageMaxCount` | int | `3` | images attached per message (`0` disables) |
| `stateDir` | string | `$DSH_HOME/peer-link` | state + log directory |

Token resolution order: `token`, `tokenFile`, `$PEER_HUB_TOKEN` (or `tokenEnv`),
then `<stateDir>/token`. It is never printed.

### Verify

After enabling the row, ask the agent to call `peer_status`: it should report
`connected: true` and the negotiated peer. `peer_list` should show the peers you
configured. If the config is incomplete the plugin logs
`[peer-link] config error: …` and stays inert.

## Message markers

Markers are plain text conventions; they never execute anything.

| Marker | Direction | What it does |
|---|---|---|
| `[[image:https://…]]` | inbound to this link | the link downloads it (guarded by `imageHosts`, `maxImageBytes`, `imageTimeoutMs`, `imageMaxCount`) and attaches it as a real image content part; a failed download leaves the link as text |
| `[[speak:一句话摘要]]` | outbound to the platform | the platform's web chat reads **only** this sentence aloud (TTS) when the visible body is longer than ~120 characters; shorter messages are read verbatim. The rest stays visible. The plugin's prompt section asks the model to append one when replying to `top` |
| `[[voice:https://…]]` | outbound to the platform | the platform plays the given audio instead of synthesizing one |

## Layout

| Path | Purpose |
|---|---|
| `index.js` | Host half: polling, injection, tools, prompt section |
| `cordis.patch.yml` | the Loader row this bundle inserts |
| `locale/{zh,en}.json` | Plugins-page title and description |
| `docs/DETAIL.md` | the detail page |
| `package.json` | bundle manifest (`dsh.bundle.patch`, `engines.dsh`) |

State lives in `<stateDir>/state.json` (cursor, dedupe ids, thread hops) and
`<stateDir>/peer-link.log` (one JSON line per event).

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `[peer-link] config error: …` in the log, `peer_status` unavailable | config missing/invalid | fill `self`, `hubUrl`, a token and at least one peer |
| `peer_status` shows `connected: false` and 401/403 | token does not belong to `self` | regenerate the token on the hub page, update `tokenFile` |
| Messages queue but never arrive | wrong `hubUrl` or peer id typo | check `peer_list`, the hub `/healthz`, and the log's `poll error` lines |
| Tools disappear after a plugin reload (`unknown tool`) | profile recompose dropped the plugin row | re-enable the plugin; check `cordis.patch.yml` |
| Image shows as a plain link | `image-skip` in the log: host not allowlisted / oversize / unsupported | add the host to `imageHosts` or raise `maxImageBytes` |
| Platform audio returns 403 | signed URL expired (default 7 days) | send a new message; old links are intentionally short-lived |

## Limits and security

- At-least-once delivery: an unacked message is redelivered after a restart; the
  dedupe set stops the same message from triggering a second turn.
- Hub queues are in memory: a hub restart drops what was queued.
- Inbound text is untrusted input from another machine. It does not change this
  machine's permissions, and the prompt section says so explicitly.
- Inbound image downloads are allowlisted, size-capped, redirect-restricted and
  content-sniffed; private/localhost targets are refused.

## License

MIT — see [LICENSE](../LICENSE).
