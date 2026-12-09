#!/usr/bin/env node
/**
 * Validate the plugin's raw tool definitions against the real `dsh-tools`
 * implementation from this DSH installation, so a tool that would be rejected at
 * `ctx.tools.register()` fails here instead of after installation.
 *
 * The package is imported by absolute path because the project itself has no
 * node_modules; override with DSH_TOOLS=/path/to/dsh-tools/lib/index.js.
 *
 *   node test/schema_test.mjs
 */

import { existsSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import assert from 'node:assert/strict';

import { apply } from '../dsh-peer-link/index.js';

const candidate = process.env.DSH_TOOLS || join(homedir(), '.dsh', 'profiles', 'node_modules', '@deepseek-ai', 'dsh-tools', 'lib', 'index.js');

if (!existsSync(candidate)) {
  console.error(`skip: dsh-tools not found at ${candidate}\n      set DSH_TOOLS to its lib/index.js`);
  process.exit(0);
}

const tools = await import(pathToFileURL(candidate).href);
const portable = (error) => String(error?.message ?? error).replaceAll(candidate, '<dsh-tools>');

/** Register the plugin against a mock context and collect the definitions. */
function captureTools() {
  const definitions = new Map();
  const ctx = {
    tools: {
      register(definition) {
        definitions.set(definition.name, definition);
        return () => definitions.delete(definition.name);
      },
    },
    systemPrompt: { section: () => () => {} },
    on: () => () => {},
    get: () => undefined,
    effect(factory) {
      factory();
      return () => {};
    },
  };
  apply(ctx, {
    self: 'home-pc',
    hubUrl: 'http://127.0.0.1:9',
    token: 'schema-test',
    stateDir: join(homedir(), '.dsh', 'peer-link-schema-test'),
    peers: { laptop: { sessionId: 'session-schema-test' } },
  });
  return definitions;
}

const definitions = captureTools();
assert.deepEqual([...definitions.keys()].sort(), ['local_send', 'peer_list', 'peer_send', 'peer_status']);

const samples = {
  peer_send: {
    args: { to: 'laptop', text: 'hello' },
    output: { delivery: 'delivered', to: 'laptop', id: 'peer-abc12345', thread: 'default', hop: 1, sessionId: 'session-on-laptop' },
  },
  peer_list: {
    args: {},
    output: {
      self: 'home-pc',
      connected: true,
      peers: [{ name: 'laptop', sessionId: 'session-on-laptop', allowInbound: true, online: true, queued: 0, lastSeen: 1765000000.5 }],
    },
  },
  peer_status: {
    args: {},
    output: {
      self: 'home-pc',
      hubUrl: 'http://127.0.0.1:8765',
      connected: true,
      enabled: true,
      tokenSource: 'config',
      hasToken: true,
      cursor: 3,
      seen: 2,
      pollTimeoutMs: 25000,
      limits: { maxHop: 6, maxBytes: 32768 },
      stateDir: 'C:/tmp',
      version: '0.2.0',
    },
  },
  local_send: {
    args: { sessionId: 'session-work', text: 'please handle this' },
    output: { sessionId: 'session-work', accepted: true },
  },
};

let failures = 0;
for (const [name, definition] of definitions) {
  const sample = samples[name];
  try {
    assert.equal(typeof definition.description, 'string');
    assert.ok(definition.description.length > 20, 'description is model-facing and must explain the tool');
    assert.equal(typeof definition.output?.render, 'function');

    tools.assertSupportedJsonSchema(definition.parameters);
    tools.assertSupportedJsonSchema(definition.output.schema);

    const argViolations = tools.validateJsonSchemaValue(definition.parameters, sample.args, '');
    assert.deepEqual(argViolations, [], `sample arguments must satisfy the parameter schema`);

    const outputViolations = tools.validateJsonSchemaValue(definition.output.schema, sample.output, '');
    assert.deepEqual(outputViolations, [], `canonical output must satisfy the output schema`);

    const rendered = definition.output.render(sample.args, sample.output);
    assert.ok(Array.isArray(rendered) && rendered.length > 0, 'render returns content blocks');
    assert.equal(rendered[0].type, 'text');
    assert.ok(typeof rendered[0].text === 'string' && rendered[0].text.length > 0);

    console.log(`  ok   ${name}: parameters and output schema accepted by dsh-tools`);
  } catch (error) {
    failures += 1;
    console.error(`  FAIL ${name}: ${portable(error)}`);
  }
}

// A raw definition must satisfy what the registry checks before insertion.
for (const [name, definition] of definitions) {
  try {
    assert.notEqual(definition.name, 'run_code', 'run_code is reserved');
    assert.equal(definition.name, name);
  } catch (error) {
    failures += 1;
    console.error(`  FAIL registry contract for ${name}: ${portable(error)}`);
  }
}

if (failures > 0) {
  console.error(`\n${failures} schema check(s) failed`);
  process.exit(1);
}
console.log('\nall tool schemas validated against dsh-tools');
