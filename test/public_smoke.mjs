#!/usr/bin/env node
/**
 * Cross-network smoke test: the real plugin (two instances, mock Cordis
 * contexts) against a deployed hub over its public HTTPS URL.
 *
 * Nothing here touches a DSH profile; it proves DNS + TLS + Caddy + hub +
 * plugin wiring end to end from this machine.
 *
 *   PEER_HUB_URL=https://hub.example.com \
 *   PEER_TOKEN_HOME=... PEER_TOKEN_LAPTOP=... \
 *   node test/public_smoke.mjs
 */

import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import assert from 'node:assert/strict';

import { apply } from '../dsh-peer-link/index.js';

const hubUrl = process.env.PEER_HUB_URL;
const tokenHome = process.env.PEER_TOKEN_HOME;
const tokenLaptop = process.env.PEER_TOKEN_LAPTOP;

if (!hubUrl || !tokenHome || !tokenLaptop) {
  console.error('set PEER_HUB_URL, PEER_TOKEN_HOME and PEER_TOKEN_LAPTOP');
  process.exit(2);
}

const dirs = [];

function mockCtx() {
  const tools = new Map();
  const prompts = [];
  const disposers = [];
  const ctx = {
    tools: { register: (definition) => { tools.set(definition.name, definition); return () => {}; } },
    systemPrompt: { section: () => () => {} },
    get(service) {
      if (service !== 'sessionController') return undefined;
      return { async prompt(request) { prompts.push(request); return { accepted: true }; } };
    },
    effect(factory) { const dispose = factory(); disposers.push(dispose); return dispose; },
  };
  return {
    ctx, tools, prompts,
    stop() { for (const dispose of disposers) { try { dispose(); } catch { /* teardown */ } } },
  };
}

function config(self, token, peer, peerSession) {
  const stateDir = mkdtempSync(join(tmpdir(), 'peer-smoke-'));
  dirs.push(stateDir);
  return {
    self,
    hubUrl,
    token,
    stateDir,
    pollTimeoutMs: 2000,
    behavior: { sendMeta: true },
    peers: { [peer]: { sessionId: peerSession } },
  };
}

function waitFor(label, predicate, timeoutMs = 20000) {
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
      setTimeout(tick, 100);
    };
    tick();
  });
}

const a = mockCtx();
const b = mockCtx();
let exitCode = 0;
try {
  apply(a.ctx, config('home-pc', tokenHome, 'laptop', 'session-on-home-pc'));
  apply(b.ctx, config('laptop', tokenLaptop, 'home-pc', 'session-on-laptop'));

  await waitFor('both links to connect', async () => {
    const statusA = await a.tools.get('peer_status').execute({}, {});
    const statusB = await b.tools.get('peer_status').execute({}, {});
    return statusA.connected && statusB.connected;
  });
  console.log(`connected: ${hubUrl}`);

  const sentAt = Date.now();
  const receipt = await a.tools.get('peer_send').execute(
    { to: 'laptop', text: '公网联调：D 盘还剩多少？' },
    {},
  );
  assert.equal(receipt.delivery, 'delivered', JSON.stringify(receipt));
  const roundTrip = Date.now() - sentAt;
  console.log(`A -> B: ${receipt.delivery} in ${roundTrip} ms (thread ${receipt.thread}, hop ${receipt.hop})`);

  await waitFor('B to inject', () => b.prompts.length === 1);
  assert.match(b.prompts[0].content[0].text, /^\[peer:home-pc\]/);
  console.log(`B saw: ${b.prompts[0].content[0].text.slice(0, 60)}`);

  const reply = await b.tools.get('peer_send').execute({ to: 'home-pc', text: '还剩 120G' }, {});
  assert.equal(reply.delivery, 'delivered', JSON.stringify(reply));
  await waitFor('A to inject the reply', () => a.prompts.length === 1);
  assert.equal(a.prompts[0].sessionId, 'session-on-home-pc');
  assert.match(a.prompts[0].content[0].text, /hop 2/);
  console.log(`A saw: ${a.prompts[0].content[0].text.slice(0, 60)}`);

  const listed = await a.tools.get('peer_list').execute({}, {});
  console.log(`peer_list: ${listed.peers.map((peer) => `${peer.name} ${peer.online ? 'online' : 'offline'}`).join(', ')}`);
  console.log('\npublic smoke passed');
} catch (error) {
  exitCode = 1;
  console.error(`public smoke failed: ${error?.stack || error}`);
} finally {
  a.stop();
  b.stop();
  for (const dir of dirs) {
    try {
      rmSync(dir, { recursive: true, force: true });
    } catch {
      // best effort
    }
  }
}
process.exit(exitCode);
