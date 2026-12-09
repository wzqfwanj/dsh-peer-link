#!/usr/bin/env node
/**
 * One-shot probe: send a message as one peer and wait for the other side's
 * reply, through the deployed hub.
 *
 * This is the acceptance tool for a single real DSH endpoint: run it with the
 * *other* peer's token while this machine's plugin is installed, and it stands
 * in for the machine that does not exist yet.
 *
 *   PEER_HUB_URL=https://hub.wkeeli.cn \
 *   PEER_TOKEN=<the sender peer's token> PEER_SELF=laptop PEER_TO=home-pc \
 *   PEER_TEXT='联调测试：请用一句话回复收到' \
 *   node test/peer_probe.mjs
 *
 * Prints: the delivery receipt, then every inbound message seen within the
 * window (so the remote agent's answer shows up here). Never prints the token.
 */

const hubUrl = (process.env.PEER_HUB_URL || '').replace(/\/+$/, '');
const token = process.env.PEER_TOKEN || '';
const self = process.env.PEER_SELF || '';
const to = process.env.PEER_TO || '';
const text = process.env.PEER_TEXT || '联调测试：收到请用一句话回复';
const waitMs = Number(process.env.PEER_WAIT_MS || 30000);

if (!hubUrl || !token || !self || !to) {
  console.error('set PEER_HUB_URL, PEER_TOKEN, PEER_SELF and PEER_TO');
  process.exit(2);
}

const auth = { authorization: `Bearer ${token}` };
const id = `probe-${Date.now().toString(36)}`;

async function call(path, init = {}) {
  const response = await fetch(hubUrl + path, {
    ...init,
    headers: { ...auth, ...(init.body ? { 'content-type': 'application/json' } : {}) },
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(`${body.error ?? response.status}: ${body.detail ?? ''}`);
  return body;
}

try {
  const sent = await call('/v1/send', {
    method: 'POST',
    body: JSON.stringify({ id, from: self, to, thread: 'probe', hop: 1, text }),
  });
  console.log(`sent  ${id}  ${self} -> ${to}`);
  console.log(`ack   ${sent.delivery}${sent.sessionId ? `  session=${sent.sessionId}` : ''}${sent.error ? `  error=${sent.error}` : ''}`);

  if (sent.delivery === 'nack') process.exit(1);

  const deadline = Date.now() + waitMs;
  const collectAll = process.env.PEER_ALL === '1';
  let seen = 0;
  let cursor = 0;
  while (Date.now() < deadline) {
    const batch = await call(`/v1/recv?cursor=${cursor}&timeout=10`);
    for (const message of batch.messages ?? []) {
      console.log(`recv  ${message.id}  from=${message.from}  thread=${message.thread}  hop=${message.hop}`);
      console.log(`      ${message.text.replace(/\s+/g, ' ').slice(0, 400)}`);
      await call('/v1/ack', { method: 'POST', body: JSON.stringify({ ids: [message.id], status: 'injected' }) });
      seen += 1;
      if (!collectAll) {
        console.log('done  reply received');
        process.exit(0);
      }
    }
    cursor = batch.cursor ?? cursor;
  }
  if (collectAll && seen > 0) {
    console.log(`done  ${seen} message(s) received`);
    process.exit(0);
  }
  console.log(`done  no reply within ${waitMs} ms (message was ${sent.delivery}; check the peer's session)`);
  process.exit(1);
} catch (error) {
  console.error(`probe failed: ${error?.message ?? error}`);
  process.exit(2);
}
