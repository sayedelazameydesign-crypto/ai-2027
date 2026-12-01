// Hermetic runtime tests of the actual TypeScript HTTP/SSE helpers, not live Google.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';

const source = readFileSync(new URL('../src/integrations.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
});
const api = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`);

test('JSON mutation forwards signed CSRF cookie and same-origin credentials, never bearer', async () => {
  const original = { document: globalThis.document, fetch: globalThis.fetch };
  try {
    globalThis.document = { cookie: 'language=ar; __Host-ai2027-csrf=signed.mock.value' };
    globalThis.fetch = async (url, options) => {
      assert.equal(url, '/auth/logout');
      assert.equal(options.credentials, 'same-origin');
      assert.equal(options.cache, 'no-store');
      assert.equal(options.headers['x-csrftoken'], 'signed.mock.value');
      assert.equal(options.headers.Authorization, undefined);
      return new Response(null, { status: 204 });
    };
    assert.equal(await api.requestJson('/auth/logout', { method: 'POST' }), null);
    globalThis.document = { cookie: 'language=ar' };
    assert.deepEqual(api.csrfHeaders(), {});
  } finally {
    globalThis.document = original.document;
    globalThis.fetch = original.fetch;
  }
});

test('SSE parser handles split UTF-8 bytes and multiple event frames', async () => {
  const frames = 'event: session_started\ndata: {"event":"session_started","message":"بدأ"}\n\n'
    + 'event: aborted\ndata: {"event":"aborted","message":"توقف"}\n\n';
  const bytes = new TextEncoder().encode(frames);
  const response = new Response(new ReadableStream({ start(controller) {
    for (const byte of bytes) controller.enqueue(new Uint8Array([byte]));
    controller.close();
  } }), { headers: { 'Content-Type': 'text/event-stream' } });
  const events = [];
  await api.readStudioEventStream(response, (event) => events.push(event));
  assert.deepEqual(events.map((event) => event.event), ['session_started', 'aborted']);
  assert.equal(events[1].message, 'توقف');
});

test('SSE does not turn an unauthorized response into a completed run', async () => {
  await assert.rejects(() => api.readStudioEventStream(
    new Response('{"detail":"Login required"}', { status: 401 }), () => {},
  ));
});
