export type Language = 'ar' | 'en';
export type ConnectionState = 'checking' | 'online' | 'offline';

export interface BudgetSnapshot {
  max_spend_usd: number;
  spent_usd: number;
  allow_unknown_cost: boolean;
  known_zero_local_calls: number;
  declared_free_tier_calls: number;
  unknown_cost_blocked: number;
  paid_blocked: number;
  api_key_never_implies_free: boolean;
}

export interface MemoryStats {
  available: boolean;
  total_memories: number;
  verified_artifacts: number;
  refusals: number;
  noise_floor_p95: number;
}

export interface ProviderReadiness {
  provider: string;
  model: string;
  configured: boolean;
  is_remote: boolean;
  credential_state: string;
  billing_tier: string;
  cost_status: string;
  allowed_under_zero_budget: boolean;
  budget_reason: string;
}

export interface StudioConnectorStatus {
  connector_id: string;
  name: string;
  configured: boolean;
  credential_state: string;
  read_supported: boolean;
  write_requires_approval: boolean;
  notes: string[];
}

export interface StudioStatus {
  service: string;
  read_only: boolean;
  cost_usd: number;
  kernel_available: boolean;
  memory: MemoryStats;
  budget: BudgetSnapshot;
  observability: Record<string, unknown>;
  providers: ProviderReadiness[];
  connectors: StudioConnectorStatus[];
  sessions_count: number;
  pending_approvals: number;
}

export interface StudioPlanStep {
  step_id: number;
  title: string;
  status: string;
}

export interface StudioArtifact {
  path: string;
  kind: string;
  sha256: string | null;
  byte_size: number;
  verified: boolean;
  preview_url: string;
}

export interface StudioStep {
  step: number;
  thought: string;
  provider: string;
  model: string;
  latency_ms: number;
  invocations: Array<Record<string, unknown>>;
  outcomes: Array<Record<string, unknown>>;
}

export interface StudioSession {
  session_id: string;
  title: string;
  created_at: string;
  updated_at: string;
  status: 'idle' | 'running' | 'completed' | 'aborted' | 'failed' | string;
  mode: 'live-llm' | 'offline-deterministic' | string;
  provider: string;
  model: string;
  simulated_llm: boolean;
  cost_usd: number | null;
  trace_id: string;
  task: string;
  plan: StudioPlanStep[];
  steps: StudioStep[];
  artifacts: StudioArtifact[];
  approvals: string[];
  final_answer: string;
  checkpoint_step: number;
}

export interface StudioEvent {
  event: string;
  session_id: string;
  step: number;
  message: string;
  data: Record<string, unknown>;
  timestamp: string;
}

export interface StudioApproval {
  action_id: string;
  session_id: string;
  connector: string;
  summary: string;
  method: string;
  path: string;
  request_sha256: string;
  status: 'pending' | 'approved' | 'rejected' | string;
  created_at: string;
  decided_at: string | null;
  decision_note: string | null;
}

export interface HubConnector {
  id: string;
  name: string;
  state: 'unconfigured' | 'configured' | 'needs_resource_config' | string;
  auth_group: string;
  search_supported: boolean;
  read_supported: boolean;
  notes: string[];
}

export interface HubCatalog {
  source: 'connectors-hub';
  available: boolean;
  reason:
    | 'connected'
    | 'token_missing'
    | 'unauthorized'
    | 'service_unavailable'
    | 'upstream_error'
    | 'invalid_endpoint'
    | 'invalid_payload'
    | string;
  checked_at: string;
  connectors: HubConnector[];
}

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

// ---------------------------------------------------------------------------
// Backend binding (frontend → backend connection)
// ---------------------------------------------------------------------------
// The UI talks to three backends plus the Studio auth surface:
//   Agent Studio  (sessions, status, approvals, connectors catalog, auth)
//   Live Agent    (kernel file workspace)
//   Command HUD   (operations console)
// In local development the Vite dev server proxies the relative prefixes
// below to loopback services (see vite.config.ts). In production the same
// relative prefixes are served by the Netlify edge proxy
// (netlify/edge-functions/api-proxy.mjs), so the browser always stays
// same-origin and no credential ever enters the bundle.
// Operators may override each base at build time with VITE_* variables
// (URLs only — never tokens or secrets) when the backends are reachable
// directly. Defaults preserve the existing same-origin behaviour exactly.

export interface ApiBases {
  studio: string;
  liveAgent: string;
  ops: string;
  auth: string;
}

const DEFAULT_API_BASES: ApiBases = {
  studio: '/studio-api',
  liveAgent: '/api',
  ops: '/ops',
  auth: '/auth',
};

/**
 * Normalize one configured backend base. Accepts a same-origin path prefix
 * ("/studio-api") or an absolute http(s) URL without credentials, query or
 * fragment. Anything else fails closed with a descriptive error instead of
 * silently calling the wrong origin.
 */
export function normalizeApiBase(raw: unknown, fallback: string, label: string): string {
  if (raw === undefined || raw === null) return fallback;
  if (typeof raw !== 'string') throw new Error(`${label} must be a string URL or path prefix`);
  const value = raw.trim();
  if (value === '') return fallback;
  if (/\s/.test(value)) throw new Error(`${label} must not contain whitespace`);
  if (value.startsWith('/')) {
    if (value.startsWith('//')) throw new Error(`${label} must not be a protocol-relative URL`);
    return value.replace(/\/+$/, '') || '/';
  }
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    throw new Error(`${label} must be an absolute http(s) URL or a path prefix starting with /`);
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') {
    throw new Error(`${label} must use http or https`);
  }
  if (url.username || url.password) throw new Error(`${label} must not contain credentials`);
  if (url.search || url.hash) throw new Error(`${label} must not contain a query or fragment`);
  const pathname = url.pathname === '/' ? '' : url.pathname.replace(/\/+$/, '');
  return `${url.origin}${pathname}`;
}

/** Join a normalized base with an absolute path (must start with "/"). */
export function joinApiUrl(base: string, path: string): string {
  if (!path.startsWith('/')) throw new Error('API path must start with /');
  const cleanBase = base === '/' ? '' : base.replace(/\/+$/, '');
  return `${cleanBase}${path}`;
}

/** Read all backend bases from build-time environment values (pure, testable). */
export function readApiBases(env: Record<string, unknown>): ApiBases {
  return {
    studio: normalizeApiBase(env.VITE_STUDIO_API_URL, DEFAULT_API_BASES.studio, 'VITE_STUDIO_API_URL'),
    liveAgent: normalizeApiBase(env.VITE_LIVE_AGENT_API_URL, DEFAULT_API_BASES.liveAgent, 'VITE_LIVE_AGENT_API_URL'),
    ops: normalizeApiBase(env.VITE_COMMAND_HUD_URL, DEFAULT_API_BASES.ops, 'VITE_COMMAND_HUD_URL'),
    auth: normalizeApiBase(env.VITE_AUTH_API_URL, DEFAULT_API_BASES.auth, 'VITE_AUTH_API_URL'),
  };
}

export const API_BASES: ApiBases = readApiBases(
  (import.meta.env ?? {}) as Record<string, unknown>,
);

export function studioUrl(path: string): string {
  return joinApiUrl(API_BASES.studio, path);
}

export function liveAgentUrl(path: string): string {
  return joinApiUrl(API_BASES.liveAgent, path);
}

export function opsUrl(path: string): string {
  return joinApiUrl(API_BASES.ops, path);
}

export function authUrl(path: string): string {
  return joinApiUrl(API_BASES.auth, path);
}

// Only the signed CSRF cookie is readable; the opaque login cookie is HttpOnly.
export function csrfHeaders(): Record<string, string> {
  const prefix = '__Host-ai2027-csrf=';
  const value = document.cookie.split(';').map((part) => part.trim())
    .find((part) => part.startsWith(prefix))?.slice(prefix.length);
  return value ? { 'x-csrftoken': decodeURIComponent(value) } : {};
}

export async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      cache: 'no-store',
      ...init,
      credentials: 'same-origin',
      headers: { Accept: 'application/json', ...csrfHeaders(), ...(init?.headers ?? {}) },
    });
  } catch {
    throw new ApiError(0, 'network');
  }

  const bodyText = await response.text();
  let body: unknown = null;
  try {
    body = bodyText ? JSON.parse(bodyText) as unknown : null;
  } catch {
    body = null;
  }

  if (!response.ok) {
    const candidate = body && typeof body === 'object'
      ? ('detail' in body ? body.detail : 'error' in body ? body.error : null)
      : null;
    const message = typeof candidate === 'string' ? candidate : `HTTP ${response.status}`;
    throw new ApiError(response.status, message);
  }
  return body as T;
}

async function responseError(response: Response): Promise<ApiError> {
  let message = `HTTP ${response.status}`;
  try {
    const body = await response.json() as { detail?: unknown; error?: unknown };
    const detail = typeof body.detail === 'string' ? body.detail : body.error;
    if (typeof detail === 'string') message = detail;
  } catch {
    // Keep the status code as a truthful fallback for non-JSON error bodies.
  }
  return new ApiError(response.status, message);
}

export async function readStudioEventStream(
  response: Response,
  onEvent: (event: StudioEvent) => void,
): Promise<void> {
  if (!response.ok) throw await responseError(response);
  if (!response.body) throw new ApiError(0, 'stream_unavailable');

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';

  const dispatch = (chunk: string) => {
    const lines = chunk.replace(/^\uFEFF/, '').split(/\r?\n/);
    let eventName = '';
    const data: string[] = [];
    for (const line of lines) {
      if (line.startsWith('event:')) eventName = line.slice(6).trim();
      else if (line.startsWith('data:')) data.push(line.slice(5).trimStart());
    }
    if (data.length === 0) return;

    try {
      const parsed = JSON.parse(data.join('\n')) as Partial<StudioEvent>;
      if (!parsed || typeof parsed !== 'object') return;
      onEvent({
        event: eventName || (typeof parsed.event === 'string' ? parsed.event : 'message'),
        session_id: typeof parsed.session_id === 'string' ? parsed.session_id : '',
        step: typeof parsed.step === 'number' ? parsed.step : 0,
        message: typeof parsed.message === 'string' ? parsed.message : '',
        data: parsed.data && typeof parsed.data === 'object' ? parsed.data : {},
        timestamp: typeof parsed.timestamp === 'string' ? parsed.timestamp : new Date().toISOString(),
      });
    } catch {
      onEvent({
        event: eventName || 'message',
        session_id: '',
        step: 0,
        message: data.join('\n').slice(0, 500),
        data: {},
        timestamp: new Date().toISOString(),
      });
    }
  };

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let boundary = buffer.match(/\r?\n\r?\n/);
    while (boundary && boundary.index !== undefined) {
      const block = buffer.slice(0, boundary.index);
      buffer = buffer.slice(boundary.index + boundary[0].length);
      dispatch(block);
      boundary = buffer.match(/\r?\n\r?\n/);
    }
  }
  buffer += decoder.decode();
  if (buffer.trim()) dispatch(buffer);
}

export function formatTimestamp(value: string | number | undefined, lang: Language): string {
  if (value === undefined || value === '') return '—';
  const asNumber = typeof value === 'number' ? value : Number.NaN;
  const date = typeof value === 'number'
    ? new Date(asNumber > 10_000_000_000 ? asNumber : asNumber * 1000)
    : new Date(value);
  if (!Number.isFinite(date.getTime())) return '—';
  return new Intl.DateTimeFormat(lang === 'ar' ? 'ar-EG' : 'en-US', {
    dateStyle: 'medium',
    timeStyle: 'short',
  }).format(date);
}

export function artifactEndpoint(sessionId: string, artifactPath: string): string {
  const encodedPath = artifactPath.split('/').map((part) => encodeURIComponent(part)).join('/');
  return studioUrl(`/v1/studio/sessions/${encodeURIComponent(sessionId)}/artifacts/${encodedPath}`);
}

export function isPreviewableArtifact(path: string): boolean {
  return /\.(txt|md|json|csv|log|yaml|yml|xml|html|css|js|ts|py|svg)$/i.test(path);
}
