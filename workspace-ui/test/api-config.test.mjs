// Tests for the frontend → backend binding configuration in integrations.ts.
// Real, source-executed checks (no mocks of the logic under test): they fail
// if defaults drift from the Vite/Netlify proxy prefixes or if invalid
// backend URLs are silently accepted.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';

const source = readFileSync(new URL('../src/integrations.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
});
const api = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`);

test('defaults preserve the same-origin proxy prefixes exactly', () => {
  assert.deepEqual(api.API_BASES, {
    studio: '/studio-api',
    liveAgent: '/api',
    ops: '/ops',
    auth: '/auth',
  });
});

test('URL helpers build the same paths the backends serve', () => {
  assert.equal(api.studioUrl('/v1/studio/status'), '/studio-api/v1/studio/status');
  assert.equal(api.liveAgentUrl('/health'), '/api/health');
  assert.equal(api.opsUrl('/'), '/ops/');
  assert.equal(api.authUrl('/session'), '/auth/session');
  assert.equal(
    api.artifactEndpoint('s1', 'a/b.txt'),
    '/studio-api/v1/studio/sessions/s1/artifacts/a/b.txt',
  );
});

test('normalizeApiBase accepts path prefixes and absolute URLs', () => {
  assert.equal(api.normalizeApiBase('/custom', '/fallback', 'X'), '/custom');
  assert.equal(api.normalizeApiBase('/custom/', '/fallback', 'X'), '/custom');
  assert.equal(api.normalizeApiBase('https://api.example.com', '/fallback', 'X'), 'https://api.example.com');
  assert.equal(api.normalizeApiBase('https://api.example.com/base/', '/fallback', 'X'), 'https://api.example.com/base');
  assert.equal(api.normalizeApiBase('', '/fallback', 'X'), '/fallback');
  assert.equal(api.normalizeApiBase(undefined, '/fallback', 'X'), '/fallback');
  assert.equal(api.normalizeApiBase('  ', '/fallback', 'X'), '/fallback');
});

test('normalizeApiBase fails closed on unsafe values', () => {
  assert.throws(() => api.normalizeApiBase('//evil.example.com', '/f', 'X'), /protocol-relative/);
  assert.throws(() => api.normalizeApiBase('https://user:pass@api.example.com', '/f', 'X'), /credentials/);
  assert.throws(() => api.normalizeApiBase('https://api.example.com?x=1', '/f', 'X'), /query/);
  assert.throws(() => api.normalizeApiBase('ftp://api.example.com', '/f', 'X'), /http/);
  assert.throws(() => api.normalizeApiBase('not a url', '/f', 'X'), /whitespace|absolute/);
  assert.throws(() => api.normalizeApiBase(42, '/f', 'X'), /must be a string/);
});

test('joinApiUrl requires absolute paths and joins without double slashes', () => {
  assert.equal(api.joinApiUrl('/studio-api', '/v1/studio/status'), '/studio-api/v1/studio/status');
  assert.equal(api.joinApiUrl('https://api.example.com/', '/health'), 'https://api.example.com/health');
  assert.throws(() => api.joinApiUrl('/api', 'health'), /must start with/);
});

test('readApiBases maps VITE_* variables and ignores unrelated env', () => {
  const bases = api.readApiBases({
    VITE_STUDIO_API_URL: 'https://studio.example.com',
    VITE_LIVE_AGENT_API_URL: '/custom-live',
    UNRELATED: 'https://evil.example.com',
  });
  assert.deepEqual(bases, {
    studio: 'https://studio.example.com',
    liveAgent: '/custom-live',
    ops: '/ops',
    auth: '/auth',
  });
});

test('no secret-like VITE_ variable is read by the binding config', () => {
  const envKeys = [...source.matchAll(/env\.([A-Z_]+)/g)].map((match) => match[1]);
  const viteKeys = [...new Set(envKeys.filter((key) => key.startsWith('VITE_')))];
  assert.deepEqual(viteKeys.sort(), [
    'VITE_AUTH_API_URL',
    'VITE_COMMAND_HUD_URL',
    'VITE_LIVE_AGENT_API_URL',
    'VITE_STUDIO_API_URL',
  ]);
});
