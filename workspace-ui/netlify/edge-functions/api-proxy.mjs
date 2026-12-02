// Netlify Edge Function: same-origin production proxy for workspace-ui.
//
// The browser only ever talks to this site's own origin. This function
// forwards the four backend prefixes to the real backends whose URLs are
// configured server-side (never exposed to the browser):
//   /studio-api/*  -> STUDIO_API_URL   (prefix stripped, like Vite dev proxy)
//   /auth/*        -> STUDIO_API_URL   (full path kept; Studio serves /auth/*)
//   /api/*         -> LIVE_AGENT_API_URL (full path kept; Live Agent serves /api/*)
//   /ops/*         -> COMMAND_HUD_URL  (prefix stripped, like Vite dev proxy)
//
// Responses (including SSE streams) are returned untouched so session
// cookies and the signed CSRF cookie keep working same-origin. Host is
// rewritten to the upstream host and Origin to the upstream origin,
// mirroring the local Vite gateway, so backend same-origin checks pass.
// No credential is injected here: backends must enforce their own auth
// (Studio browser auth / API token, Live Agent token hashes).
//
// If a backend URL is not configured the function answers 503 with an
// honest JSON error instead of pretending to be connected.

export const config = {
  path: [
    '/studio-api',
    '/studio-api/*',
    '/api',
    '/api/*',
    '/ops',
    '/ops/*',
    '/auth',
    '/auth/*',
  ],
};

const ROUTES = [
  { prefix: '/studio-api', env: 'STUDIO_API_URL', strip: true },
  { prefix: '/auth', env: 'STUDIO_API_URL', strip: false },
  { prefix: '/api', env: 'LIVE_AGENT_API_URL', strip: false },
  { prefix: '/ops', env: 'COMMAND_HUD_URL', strip: true },
];

function readEnv(name) {
  const netlifyEnv = globalThis.Netlify?.env;
  if (netlifyEnv && typeof netlifyEnv.get === 'function') {
    const value = netlifyEnv.get(name);
    if (value) return value;
  }
  const procEnv = globalThis.process?.env;
  if (procEnv && procEnv[name]) return procEnv[name];
  return '';
}

function normalizeUpstream(raw, label) {
  const value = String(raw || '').trim();
  if (!value) return null;
  let url;
  try {
    url = new URL(value);
  } catch {
    throw new Error(`${label} must be an absolute http(s) URL`);
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') {
    throw new Error(`${label} must use http or https`);
  }
  if (url.username || url.password) throw new Error(`${label} must not contain credentials`);
  return url;
}

/**
 * Pure routing helper (exported for tests): map a request pathname to the
 * upstream URL, or explain why it cannot be proxied.
 * Returns { ok: true, url } or { ok: false, status, error, detail }.
 */
export function resolveUpstream(pathname, env) {
  const route = ROUTES.find(
    (candidate) => pathname === candidate.prefix || pathname.startsWith(`${candidate.prefix}/`),
  );
  if (!route) return { ok: false, status: 404, error: 'unknown_route', detail: `No backend route for ${pathname}` };
  let upstream;
  try {
    upstream = normalizeUpstream(env[route.env], route.env);
  } catch (error) {
    return { ok: false, status: 500, error: 'invalid_backend_config', detail: error.message };
  }
  if (!upstream) {
    return {
      ok: false,
      status: 503,
      error: 'backend_not_configured',
      detail: `${route.env} is not configured on this deployment; the ${route.prefix} backend is unreachable.`,
    };
  }
  const subPath = route.strip ? pathname.slice(route.prefix.length) || '/' : pathname;
  const basePath = upstream.pathname === '/' ? '' : upstream.pathname.replace(/\/+$/, '');
  return { ok: true, url: `${upstream.origin}${basePath}${subPath}` };
}

function jsonError(status, error, detail) {
  return new Response(JSON.stringify({ error, detail }), {
    status,
    headers: {
      'Content-Type': 'application/json; charset=utf-8',
      'Cache-Control': 'no-store',
    },
  });
}

export default async function apiProxy(request) {
  const url = new URL(request.url);
  const env = {
    STUDIO_API_URL: readEnv('STUDIO_API_URL'),
    LIVE_AGENT_API_URL: readEnv('LIVE_AGENT_API_URL'),
    COMMAND_HUD_URL: readEnv('COMMAND_HUD_URL'),
  };
  const resolved = resolveUpstream(url.pathname, env);
  if (!resolved.ok) return jsonError(resolved.status, resolved.error, resolved.detail);

  const upstream = new URL(resolved.url);
  const headers = new Headers(request.headers);
  headers.set('Host', upstream.host);
  // Mirror the local Vite gateway: present the upstream origin so backend
  // same-origin checks (BrowserBoundary) agree with this trusted proxy.
  headers.set('Origin', upstream.origin);
  headers.set('X-Forwarded-Host', url.host);
  headers.set('X-Forwarded-Proto', url.protocol.replace(':', ''));

  const method = request.method.toUpperCase();
  const init = { method, headers };
  if (method !== 'GET' && method !== 'HEAD') {
    init.body = request.body;
    init.duplex = 'half';
  }

  try {
    // Returned untouched: preserves SSE streaming and Set-Cookie headers.
    return await fetch(upstream.toString(), init);
  } catch {
    return jsonError(502, 'backend_unreachable', `The ${upstream.origin} backend could not be reached.`);
  }
}
