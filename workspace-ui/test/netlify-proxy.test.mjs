// Tests for the Netlify edge proxy (netlify/edge-functions/api-proxy.mjs).
// The routing helper is pure and tested directly; the handler is tested with
// a mocked upstream fetch so no network is needed.
import { test } from 'node:test';
import assert from 'node:assert/strict';

const proxy = await import('../netlify/edge-functions/api-proxy.mjs');
const { resolveUpstream } = proxy;

const ENV = {
  STUDIO_API_URL: 'https://studio.example.com',
  LIVE_AGENT_API_URL: 'https://live.example.com',
  COMMAND_HUD_URL: 'https://hud.example.com',
};

test('studio-api prefix is stripped before forwarding to Studio', () => {
  const resolved = resolveUpstream('/studio-api/v1/studio/status', ENV);
  assert.equal(resolved.ok, true);
  assert.equal(resolved.url, 'https://studio.example.com/v1/studio/status');
});

test('auth prefix keeps its full path on the Studio backend', () => {
  const resolved = resolveUpstream('/auth/session', ENV);
  assert.equal(resolved.ok, true);
  assert.equal(resolved.url, 'https://studio.example.com/auth/session');
});

test('api prefix keeps its full path on the Live Agent backend', () => {
  const resolved = resolveUpstream('/api/health', ENV);
  assert.equal(resolved.ok, true);
  assert.equal(resolved.url, 'https://live.example.com/api/health');
});

test('ops prefix is stripped before forwarding to Command HUD', () => {
  const resolved = resolveUpstream('/ops/', ENV);
  assert.equal(resolved.ok, true);
  assert.equal(resolved.url, 'https://hud.example.com/');
});

test('unconfigured backend answers an honest 503, never a fake success', () => {
  const resolved = resolveUpstream('/studio-api/v1/studio/status', {});
  assert.equal(resolved.ok, false);
  assert.equal(resolved.status, 503);
  assert.equal(resolved.error, 'backend_not_configured');
});

test('unknown prefix is a 404', () => {
  const resolved = resolveUpstream('/something-else', ENV);
  assert.equal(resolved.ok, false);
  assert.equal(resolved.status, 404);
});

test('invalid upstream URL fails closed with a 500', () => {
  const resolved = resolveUpstream('/api/health', { LIVE_AGENT_API_URL: 'not a url' });
  assert.equal(resolved.ok, false);
  assert.equal(resolved.status, 500);
  assert.equal(resolved.error, 'invalid_backend_config');
});

test('handler proxies to the upstream and rewrites Host/Origin', async () => {
  const originalFetch = globalThis.fetch;
  const originalEnv = { ...process.env };
  process.env.STUDIO_API_URL = 'https://studio.example.com';
  let seenUrl;
  let seenInit;
  globalThis.fetch = async (url, init) => {
    seenUrl = url;
    seenInit = init;
    return new Response(JSON.stringify({ ok: true }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  };
  try {
    const request = new Request('https://celiapro1.netlify.app/studio-api/v1/studio/status', {
      headers: { Origin: 'https://celiapro1.netlify.app' },
    });
    const response = await proxy.default(request);
    assert.equal(response.status, 200);
    assert.deepEqual(await response.json(), { ok: true });
    assert.equal(seenUrl, 'https://studio.example.com/v1/studio/status');
    assert.equal(seenInit.headers.get('Host'), 'studio.example.com');
    assert.equal(seenInit.headers.get('Origin'), 'https://studio.example.com');
  } finally {
    globalThis.fetch = originalFetch;
    process.env = originalEnv;
  }
});

test('handler returns 503 JSON when no backend is configured', async () => {
  const originalEnv = { ...process.env };
  delete process.env.STUDIO_API_URL;
  delete process.env.LIVE_AGENT_API_URL;
  delete process.env.COMMAND_HUD_URL;
  try {
    const request = new Request('https://celiapro1.netlify.app/api/health');
    const response = await proxy.default(request);
    assert.equal(response.status, 503);
    const body = await response.json();
    assert.equal(body.error, 'backend_not_configured');
  } finally {
    process.env = originalEnv;
  }
});
