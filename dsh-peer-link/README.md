# Peer link

Two DSH instances, on two machines, exchange messages through a small relay
(`peer-hub`). Neither machine needs a public address: both connect outbound and
hold an HTTP long poll open.

## What it does

- The Host half polls `GET /v1/recv` on the hub. A message that arrives is
  injected into one configured Session as a normal user message:
  `[peer:home-pc] 帮我看下 D 盘剩余空间`.
- The model answers with the `peer_send` tool, which posts the envelope to the
  hub and waits briefly for the receiving side's ack.
- `peer_list` shows the configured peers and their live state; `peer_status`
  shows this link's own connection, cursor, and last error.
- `local_send` hands a request to another Session on this machine.

**Peer Sessions have no execution surface.** On install the link creates its own
Workspace (`对等通信`) and puts every peer Session in it. Those Sessions are
restricted to `peer_send` / `peer_list` / `peer_status` / `local_send`: no shell,
no files, no web. Remote work is forwarded to a local Session with `local_send`,
so a peer can never drive this machine directly.

The receiving side never auto-acknowledges: a bare "收到" from both ends loops
until the hop limit stops it, burning a model turn per hop. The plugin instead
registers a prompt section that tells the model to answer only with substance.

## Install

1. Put the bundle somewhere stable on both machines.
2. Install it into the profile (`plugin_manager` → `install_bundle`, or the
   Plugins page).
3. Fill the `peer-link` row's config. The row ships empty and the plugin logs one
   clear line until it is valid.

```yaml
- id: peer-link
  name: '@local/dsh-peer-link'
  config:
    self: home-pc
    hubUrl: http://127.0.0.1:8765
    tokenFile: 'C:\Users\me\.dsh\peer-link\token'
    peers:
      laptop:
        sessionId: session-xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
        # or omit sessionId (optionally set cwd) and the link mints a dedicated
        # Session on the first message, then remembers it in state.json
        # autoCreate: true
        # cwd: 'D:\work'
    limits:
      maxHop: 6
      maxBytes: 32768
    # Inbound [[image:URL]] markers become image attachments when the download
    # passes these guards. Anything else stays a text link.
    imageHosts: [hub.wkeeli.cn]
    maxImageBytes: 5242880
    imageTimeoutMs: 10000
    imageMaxCount: 3
```

`peers.<id>.sessionId` is the Session that receives that peer's messages. Leave it
out (or set `autoCreate: true`) to have the link create one Session per peer on
first delivery — it appears in the GUI like any other Session and its id is
persisted, so it is created exactly once. Keeping peer traffic out of the Session
you are working in is deliberate either way.

The token is resolved in this order: `token`, `tokenFile`, `$PEER_HUB_TOKEN`
(or `tokenEnv`), then `<stateDir>/token`. It is never printed.

## Layout

| Path | Purpose |
|---|---|
| `index.js` | Host half: polling, injection, tools, prompt section |
| `cordis.patch.yml` | the Loader row this bundle inserts |
| `locale/{zh,en}.json` | Plugins-page title and description |
| `docs/DETAIL.md` | the detail page |

State lives in `<stateDir>/state.json` (cursor, dedupe ids, thread hops) and
`<stateDir>/peer-link.log` (one JSON line per event). `stateDir` defaults to
`$DSH_HOME/peer-link`.

## Images

A peer may append `[[image:https://...]]` markers to a message. Before the prompt
is injected, the link downloads each marker (at most `imageMaxCount`), checks the
URL against `imageHosts`, refuses private/localhost targets and cross-host
redirects, enforces `maxImageBytes` and `imageTimeoutMs`, sniffs the bytes for
png/jpeg/webp/gif, and then attaches them as `image` content parts ahead of the
text. The text keeps a note that the images came from that peer.

Any failure (off-host URL, oversized, unsupported type, HTTP error) leaves the
marker in the text, so the model still sees a plain link and the message is not
lost. `imageHosts` defaults to `[hub.wkeeli.cn]`; add your own hub hosts there.

## Limits

- At-least-once delivery: an unacked message is redelivered after a restart;
  the dedupe set stops the same message from triggering a second turn.
- Hub queues are in memory: a hub restart drops what was queued.
- Inbound text is untrusted input from another machine. It does not change this
  machine's permissions, and the prompt section says so explicitly.
