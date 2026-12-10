#!/usr/bin/env node
/**
 * End-to-end self-loop for the peer link: one real hub subprocess per test,
 * two real plugin instances (A and B), and a mock Cordis context standing in
 * for DSH.
 *
 * It covers what the Python protocol tests cannot: the Host half's polling,
 * Session injection, ack, thread/hop bookkeeping, and the tool surface.
 *
 *   node test/link_test.mjs
 */

import { spawn } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import assert from 'node:assert/strict';
import { createInterface } from 'node:readline';

import { apply, inject as injectList, name as pluginName } from '../dsh-peer-link/index.js';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = dirname(HERE);
const HUB = join(ROOT, 'hub', 'hub.py');
const PYTHON = process.env.DSH_TEST_PYTHON || 'python';

let failures = 0;
const dirs = [];

/** Start a hub with the tokens these tests use and return its base URL. */
async function startHub(port = 0) {
  const proc = spawn(PYTHON, [HUB, '--peer', 'home-pc=token-home', '--peer', 'laptop=token-laptop', '--peer', 'platform=token-platform', '--port', String(port), '--ack-wait', '5'], {
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  const actualPort = await new Promise((resolve, reject) => {
    const reader = createInterface({ input: proc.stdout });
    const timer = setTimeout(() => reject(new Error('hub did not print its listening line')), 10000);
    reader.once('line', (line) => {
      clearTimeout(timer);
      try {
        const hello = JSON.parse(line);
        assert.equal(hello.event, 'listening');
        resolve(hello.port);
      } catch (error) {
        reject(error);
      }
    });
    proc.stderr.on('data', (chunk) => process.stderr.write(`[hub] ${chunk}`));
    proc.once('exit', (code) => reject(new Error(`hub exited early with code ${code}`)));
  });
  return {
    url: `http://127.0.0.1:${actualPort}`,
    stop: () => new Promise((resolve) => {
      proc.once('exit', resolve);
      proc.kill();
    }),
  };
}

/** A Cordis-shaped context: only what the plugin actually touches. */
function mockCtx({ autoCreate = false, workspace = false, liveAgents = [] } = {}) {
  const tools = new Map();
  const sections = [];
  const disposers = [];
  const prompts = [];
  const created = [];
  const workspaces = [];
  const restrictions = [];
  const listeners = new Map();
  const ctx = {
    tools: {
      register(definition) {
        assert.equal(typeof definition.name, 'string');
        assert.equal(typeof definition.description, 'string');
        assert.equal(typeof definition.output?.render, 'function');
        tools.set(definition.name, definition);
        return () => tools.delete(definition.name);
      },
    },
    systemPrompt: {
      section(section) {
        sections.push(section);
        return () => {};
      },
    },
    on(event, listener) {
      const list = listeners.get(event) ?? [];
      list.push(listener);
      listeners.set(event, list);
      return () => {
        const index = list.indexOf(listener);
        if (index >= 0) list.splice(index, 1);
      };
    },
    get(service) {
      if (service === 'sessionController') {
        return {
          async prompt(request, signal) {
            prompts.push({ request, hasSignal: Boolean(signal) });
            return { accepted: true };
          },
          ...(autoCreate
            ? {
                async create(request) {
                  const sessionId = `session-auto-${created.length + 1}`;
                  created.push({ request, sessionId });
                  return { sessionId };
                },
              }
            : {}),
        };
      }
      if (service === 'workspaceRegistry' && workspace) {
        return {
          async create(path, title) {
            const id = `ws-${workspaces.length + 1}`;
            workspaces.push({ id, path, title });
            return { id, path, title };
          },
        };
      }
      if (service === 'agents') {
        return { list: () => liveAgents };
      }
      return undefined;
    },
    effect(factory) {
      const dispose = factory();
      disposers.push(dispose);
      return dispose;
    },
  };
  return {
    ctx, tools, sections, prompts, created, workspaces, restrictions,
    /** Deliver one plugin event to its listeners. */
    emit(event, payload) {
      for (const listener of listeners.get(event) ?? []) listener(payload);
    },
    stop() {
      for (const dispose of disposers) {
        try {
          dispose();
        } catch {
          // A shutdown error must not mask a test failure.
        }
      }
    },
  };
}

function stateDir(prefix = 'peer-link-') {
  const dir = mkdtempSync(join(tmpdir(), prefix));
  dirs.push(dir);
  return dir;
}

function linkConfig(hubUrl, self, token, peer, peerSession, extra = {}) {
  return {
    self,
    hubUrl,
    token,
    stateDir: stateDir(),
    pollTimeoutMs: 1000,
    behavior: { sendMeta: true },
    peers: { [peer]: { sessionId: peerSession } },
    ...extra,
  };
}

function waitFor(label, predicate, timeoutMs = 8000) {
  return new Promise((resolve, reject) => {
    const started = Date.now();
    const tick = async () => {
      let value;
      try {
        value = await predicate();
      } catch (error) {
        return reject(error);
      }
      if (value) return resolve();
      if (Date.now() - started > timeoutMs) return reject(new Error(`timed out waiting for ${label}`));
      setTimeout(tick, 50);
    };
    tick();
  });
}

const tests = [
  {
    label: 'exports the Host plugin form',
    async fn() {
      assert.equal(pluginName, 'peer-link');
      assert.deepEqual(injectList, ['tools', 'systemPrompt']);
      assert.equal(typeof apply, 'function');
    },
  },
  {
    label: 'a misconfigured row degrades instead of throwing',
    async fn() {
      const broken = mockCtx();
      apply(broken.ctx, {});
      assert.equal(broken.tools.size, 3, 'tools stay registered so the model gets an explanation');
      await assert.rejects(() => broken.tools.get('peer_send').execute({ to: 'x', text: 'y' }, {}), /not running/);
      broken.stop();
    },
  },
  {
    label: 'two links exchange one round trip and inject into their Sessions',
    async fn() {
      const hub = await startHub();
      const a = mockCtx();
      const b = mockCtx();
      try {
        // peers.<id>.sessionId is the *local* Session that receives that
        // peer's messages, so each side names its own Session.
        apply(a.ctx, linkConfig(hub.url, 'home-pc', 'token-home', 'laptop', 'session-on-home-pc'));
        apply(b.ctx, linkConfig(hub.url, 'laptop', 'token-laptop', 'home-pc', 'session-on-laptop'));

        await waitFor('both links to connect', async () => {
          const statusA = await a.tools.get('peer_status').execute({}, {});
          const statusB = await b.tools.get('peer_status').execute({}, {});
          return statusA.connected && statusB.connected;
        });

        const section = a.sections[0];
        assert.ok(section, 'prompt section registered');
        assert.equal(section.name, 'peer:link');
        assert.ok(Number.isFinite(section.order), 'section order must be finite');
        assert.equal(section.interpolate, false);

        const receipt = await a.tools.get('peer_send').execute({ to: 'laptop', text: '看一下 D 盘剩余空间' }, {});
        assert.equal(receipt.delivery, 'delivered', JSON.stringify(receipt));
        assert.equal(receipt.sessionId, 'session-on-laptop');
        assert.equal(receipt.hop, 1);

        await waitFor('B to inject', () => b.prompts.length === 1);
        const inbound = b.prompts[0];
        assert.equal(inbound.request.sessionId, 'session-on-laptop');
        assert.equal(inbound.request.mode, 'queue');
        assert.match(inbound.request.requestId, /^peer-/);
        assert.equal(inbound.request.content[0].type, 'text');
        assert.match(inbound.request.content[0].text, /^\[peer:home-pc\]/);
        assert.match(inbound.request.content[0].text, /thread default, hop 1/);
        assert.ok(inbound.hasSignal, 'injection passes a cancellation signal');

        const reply = await b.tools.get('peer_send').execute({ to: 'home-pc', text: '还剩 120G' }, {});
        assert.equal(reply.delivery, 'delivered', JSON.stringify(reply));
        assert.equal(reply.thread, 'default', 'an omitted thread continues the inbound thread');
        assert.equal(reply.hop, 2, 'hop increments on the reply');

        await waitFor('A to inject the reply', () => a.prompts.length === 1);
        assert.equal(a.prompts[0].request.sessionId, 'session-on-home-pc');
        assert.match(a.prompts[0].request.content[0].text, /^\[peer:laptop\]/);
        assert.match(a.prompts[0].request.content[0].text, /thread default, hop 2/);

        // The link must never print its token, not even through the status tool.
        const status = await a.tools.get('peer_status').execute({}, {});
        assert.ok(!JSON.stringify(status).includes('token-home'), 'status must not leak the token');
        assert.equal(status.hasToken, true);

        const listed = await a.tools.get('peer_list').execute({}, {});
        assert.equal(listed.peers[0].name, 'laptop');
        assert.equal(listed.peers[0].sessionId, 'session-on-home-pc');
        assert.equal(listed.peers[0].online, true);
      } finally {
        a.stop();
        b.stop();
        await hub.stop();
      }
    },
  },
  {
    label: 'the hop limit stops a runaway exchange',
    async fn() {
      const hub = await startHub();
      const a = mockCtx();
      const b = mockCtx();
      try {
        const limits = { maxHop: 1, maxBytes: 32768 };
        apply(a.ctx, linkConfig(hub.url, 'home-pc', 'token-home', 'laptop', 'session-b', { limits }));
        apply(b.ctx, linkConfig(hub.url, 'laptop', 'token-laptop', 'home-pc', 'session-a', { limits }));

        await waitFor('links to connect', async () => (await a.tools.get('peer_status').execute({}, {})).connected);

        const receipt = await a.tools.get('peer_send').execute({ to: 'laptop', text: 'first' }, {});
        assert.equal(receipt.hop, 1);

        await waitFor('B to inject', () => b.prompts.length === 1);
        await assert.rejects(
          () => b.tools.get('peer_send').execute({ to: 'home-pc', text: 'reply' }, {}),
          /hop limit/,
        );
      } finally {
        a.stop();
        b.stop();
        await hub.stop();
      }
    },
  },
  {
    label: 'unknown peers and oversized text are refused before touching the hub',
    async fn() {
      const hub = await startHub();
      const a = mockCtx();
      try {
        apply(a.ctx, linkConfig(hub.url, 'home-pc', 'token-home', 'laptop', 'session-b', {
          limits: { maxHop: 6, maxBytes: 8 },
        }));

        await assert.rejects(() => a.tools.get('peer_send').execute({ to: 'nobody', text: 'hi' }, {}), /unknown peer/);
        await assert.rejects(() => a.tools.get('peer_send').execute({ to: 'laptop', text: 'this is too long' }, {}), /limit is 8/);
      } finally {
        a.stop();
        await hub.stop();
      }
    },
  },
  {
    label: 'a wrong token keeps the link disconnected instead of crashing',
    async fn() {
      const hub = await startHub();
      const a = mockCtx();
      try {
        apply(a.ctx, linkConfig(hub.url, 'home-pc', 'wrong-token', 'laptop', 'session-b'));
        await waitFor('the poll to fail', async () => {
          const status = await a.tools.get('peer_status').execute({}, {});
          return status.connected === false && typeof status.lastError === 'string';
        });
        const status = await a.tools.get('peer_status').execute({}, {});
        assert.match(status.lastError, /unauthorized/);
      } finally {
        a.stop();
        await hub.stop();
      }
    },
  },
  {
    label: 'reconnects after a hub restart and drops its stale cursor',
    async fn() {
      let hub = await startHub();
      const a = mockCtx();
      const b = mockCtx();
      try {
        apply(a.ctx, linkConfig(hub.url, 'home-pc', 'token-home', 'laptop', 'session-on-home-pc'));
        apply(b.ctx, linkConfig(hub.url, 'laptop', 'token-laptop', 'home-pc', 'session-on-laptop'));
        await waitFor('initial connect', async () => {
          const [statusA, statusB] = [
            await a.tools.get('peer_status').execute({}, {}),
            await b.tools.get('peer_status').execute({}, {}),
          ];
          return statusA.connected && statusB.connected;
        });

        // Advance B's persisted cursor past 1 so a restarted hub's numbering
        // (which starts again at 1) would starve it without the instance check.
        const before = await a.tools.get('peer_send').execute({ to: 'laptop', text: 'before restart' }, {});
        assert.equal(before.delivery, 'delivered', JSON.stringify(before));
        await waitFor('B to inject the pre-restart message', () => b.prompts.length === 1);

        const port = Number(new URL(hub.url).port);
        await hub.stop();
        await waitFor('the links to notice the outage', async () => {
          const [statusA, statusB] = [
            await a.tools.get('peer_status').execute({}, {}),
            await b.tools.get('peer_status').execute({}, {}),
          ];
          return statusA.connected === false && statusB.connected === false && typeof statusB.lastError === 'string';
        }, 10000);

        hub = await startHub(port);
        await waitFor('both links to reconnect', async () => {
          const [statusA, statusB] = [
            await a.tools.get('peer_status').execute({}, {}),
            await b.tools.get('peer_status').execute({}, {}),
          ];
          return statusA.connected && statusB.connected;
        }, 15000);

        const after = await a.tools.get('peer_send').execute({ to: 'laptop', text: 'after restart' }, {});
        assert.equal(after.delivery, 'delivered', JSON.stringify(after));
        await waitFor('B to inject the post-restart message', () => b.prompts.length === 2, 12000);
        assert.match(b.prompts[1].request.content[0].text, /after restart/);
      } finally {
        a.stop();
        b.stop();
        await hub.stop();
      }
    },
  },
  {
    label: 'a message already seen before a restart is acked, not injected twice',
    async fn() {
      const hub = await startHub();
      const b = mockCtx();
      try {
        // Queue a message while the link is down, then hand the link a state
        // file that already records that id: the receiver must ack the
        // redelivery instead of starting a second turn.
        const messageId = 'peer-fixed-0001';
        const sent = await fetch(`${hub.url}/v1/send`, {
          method: 'POST',
          headers: { authorization: 'Bearer token-home', 'content-type': 'application/json' },
          body: JSON.stringify({ id: messageId, from: 'home-pc', to: 'laptop', thread: 'default', hop: 1, text: 'already handled' }),
        }).then((response) => response.json());
        assert.equal(sent.delivery, 'queued', JSON.stringify(sent));

        const config = linkConfig(hub.url, 'laptop', 'token-laptop', 'home-pc', 'session-on-laptop');
        writeFileSync(
          join(config.stateDir, 'state.json'),
          JSON.stringify({ version: 1, cursor: 0, hubInstance: '', seen: [messageId], threads: {}, lastInbound: null }),
          'utf8',
        );
        apply(b.ctx, config);

        await waitFor('the link to drain the queue', async () => {
          const listed = await b.tools.get('peer_list').execute({}, {});
          return listed.peers[0]?.queued === 0;
        });
        // Give a wrongly-injecting implementation the same window a browser
        // round trip would need; the prompt list must stay empty.
        await new Promise((resolve) => setTimeout(resolve, 700));
        assert.equal(b.prompts.length, 0, 'a duplicate must not start a model turn');
        assert.equal((await b.tools.get('peer_status').execute({}, {})).seen, 1);
      } finally {
        b.stop();
        await hub.stop();
      }
    },
  },
  {
    label: 'auto-creates one dedicated Session and reuses it across restarts',
    async fn() {
      const hub = await startHub();
      const a = mockCtx();
      const b = mockCtx({ autoCreate: true });
      let b2 = null;
      try {
        const configB = linkConfig(hub.url, 'laptop', 'token-laptop', 'home-pc', '');
        apply(a.ctx, linkConfig(hub.url, 'home-pc', 'token-home', 'laptop', 'session-on-home-pc'));
        apply(b.ctx, configB);

        await waitFor('both links to connect', async () => {
          const statusA = await a.tools.get('peer_status').execute({}, {});
          const statusB = await b.tools.get('peer_status').execute({}, {});
          return statusA.connected && statusB.connected;
        });

        const first = await a.tools.get('peer_send').execute({ to: 'laptop', text: 'first' }, {});
        assert.equal(first.delivery, 'delivered', JSON.stringify(first));
        assert.equal(first.sessionId, 'session-auto-1', 'the ack carries the minted Session');
        assert.equal(b.created.length, 1);
        await waitFor('B to inject', () => b.prompts.length === 1);
        assert.equal(b.prompts[0].request.sessionId, 'session-auto-1');

        const second = await a.tools.get('peer_send').execute({ to: 'laptop', text: 'second' }, {});
        assert.equal(second.delivery, 'delivered');
        await waitFor('B to inject again', () => b.prompts.length === 2);
        assert.equal(b.created.length, 1, 'a second message must reuse the Session');

        // A restart must find the minted Session in state.json, not mint another.
        b.stop();
        b2 = mockCtx({ autoCreate: true });
        apply(b2.ctx, configB);
        await waitFor('the restarted link to connect', async () => (await b2.tools.get('peer_status').execute({}, {})).connected);

        const third = await a.tools.get('peer_send').execute({ to: 'laptop', text: 'third' }, {});
        assert.equal(third.delivery, 'delivered', JSON.stringify(third));
        await waitFor('the restarted link to inject', () => b2.prompts.length === 1);
        assert.equal(b2.created.length, 0, 'no second Session after a restart');
        assert.equal(b2.prompts[0].request.sessionId, 'session-auto-1');

        const listed = await b2.tools.get('peer_list').execute({}, {});
        assert.equal(listed.peers[0].autoCreate, true);
        assert.equal(listed.peers[0].sessionId, 'session-auto-1', 'peer_list reports the minted Session');
      } finally {
        a.stop();
        b.stop();
        if (b2) b2.stop();
        await hub.stop();
      }
    },
  },
  {
    label: 'creates its own Workspace and restricts peer Sessions to messaging',
    async fn() {
      const hub = await startHub();
      const a = mockCtx({ workspace: true });
      const b = mockCtx({ autoCreate: true, workspace: true });
      try {
        apply(a.ctx, linkConfig(hub.url, 'home-pc', 'token-home', 'laptop', 'session-on-home-pc'));
        apply(b.ctx, linkConfig(hub.url, 'laptop', 'token-laptop', 'home-pc', ''));

        await waitFor('the Workspace to be created', () => b.workspaces.length === 1);
        assert.equal(b.workspaces[0].title, '对等通信');
        assert.ok(b.workspaces[0].path.endsWith('workspace'), b.workspaces[0].path);

        await waitFor('both links to connect', async () => (await a.tools.get('peer_status').execute({}, {})).connected);

        const sent = await a.tools.get('peer_send').execute({ to: 'laptop', text: 'hello workspace' }, {});
        assert.equal(sent.delivery, 'delivered', JSON.stringify(sent));
        await waitFor('B to inject', () => b.prompts.length === 1);
        assert.equal(b.prompts[0].request.sessionId, 'session-auto-1');
        assert.equal(b.created[0].request.workspaceId, 'ws-1', 'the peer Session belongs to the link Workspace');

        // A peer Session agent gets exactly the messaging tools.
        const restricted = [];
        b.emit('agent/created', {
          agent: {
            id: 'session-auto-1',
            ctx: {
              tools: {
                restrict(filter) {
                  restricted.push(filter);
                  return () => {};
                },
              },
            },
          },
        });
        await new Promise((resolve) => setTimeout(resolve, 100));
        assert.equal(restricted.length, 1, 'the peer Session must be restricted');
        // The base messaging tools are always allowed; the session-comm tools may
        // ride along when that plugin is present (they stay gated by its own
        // per-Session switch), so only require the base set and reject anything
        // else that is not one of those opt-in tools.
        const allowed = [...restricted[0].allow].sort();
        for (const name of ['local_send', 'peer_list', 'peer_send', 'peer_status']) {
          assert.ok(allowed.includes(name), `peer Session must keep ${name}`);
        }
        assert.deepEqual(
          allowed.filter((name) => !name.startsWith('session_comm_')),
          ['local_send', 'peer_list', 'peer_send', 'peer_status'],
        );

        // A non-peer Session is untouched: restrict must never be called.
        b.emit('agent/created', {
          agent: {
            id: 'some-other-session',
            ctx: {
              tools: {
                restrict() {
                  throw new Error('a non-peer Session must not be restricted');
                },
              },
            },
          },
        });
        await new Promise((resolve) => setTimeout(resolve, 100));

        // local_send hands the request to a local Session that can execute.
        const receipt = await b.tools.get('local_send').execute({ sessionId: 'some-other-session', text: '请处理这个请求' }, {});
        assert.equal(receipt.accepted, true);
        assert.equal(receipt.sessionId, 'some-other-session');
        assert.equal(b.prompts[b.prompts.length - 1].request.sessionId, 'some-other-session');
      } finally {
        a.stop();
        b.stop();
        await hub.stop();
      }
    },
  },
  {
    label: 'all peers share one conversation Session, so three parties can answer',
    async fn() {
      const hub = await startHub();
      const a = mockCtx();
      const b = mockCtx({ autoCreate: true, workspace: true });
      try {
        apply(a.ctx, linkConfig(hub.url, 'home-pc', 'token-home', 'laptop', 'session-on-home-pc'));
        apply(b.ctx, linkConfig(hub.url, 'laptop', 'token-laptop', 'home-pc', '', {
          peers: { 'home-pc': {}, platform: {} },
        }));
        await waitFor('B to connect', async () => (await b.tools.get('peer_status').execute({}, {})).connected);

        // First sender: the DSH at home-pc.
        const first = await a.tools.get('peer_send').execute({ to: 'laptop', text: 'home-pc 在吗' }, {});
        assert.equal(first.delivery, 'delivered', JSON.stringify(first));
        await waitFor('B to inject the first peer', () => b.prompts.length === 1);

        // Second sender: the platform agent, through the same hub.
        const sent = await fetch(`${hub.url}/v1/send`, {
          method: 'POST',
          headers: { authorization: 'Bearer token-platform', 'content-type': 'application/json' },
          body: JSON.stringify({ id: 'platform-test-01', from: 'platform', to: 'laptop', thread: 't1', hop: 1, text: '平台也在' }),
        }).then((response) => response.json());
        assert.equal(sent.delivery, 'delivered', JSON.stringify(sent));

        await waitFor('B to inject the platform message', () => b.prompts.length === 2);
        assert.equal(b.created.length, 1, 'both peers must share one Session');
        assert.equal(b.prompts[0].request.sessionId, b.prompts[1].request.sessionId);

        const listed = await b.tools.get('peer_list').execute({}, {});
        assert.equal(listed.peers.length, 2);
        assert.equal(listed.peers[0].sessionId, listed.peers[1].sessionId, 'peer_list reports the shared Session');
      } finally {
        a.stop();
        b.stop();
        await hub.stop();
      }
    },
  },
];
console.log('peer link self-loop');
for (const { label, fn } of tests) {
  try {
    await fn();
    console.log(`  ok   ${label}`);
  } catch (error) {
    failures += 1;
    console.error(`  FAIL ${label}\n       ${error?.stack || error}`);
  }
}

for (const dir of dirs) {
  try {
    rmSync(dir, { recursive: true, force: true });
  } catch {
    // best effort
  }
}

if (failures > 0) {
  console.error(`\n${failures} test(s) failed`);
  process.exit(1);
}
console.log('\nall link tests passed');
