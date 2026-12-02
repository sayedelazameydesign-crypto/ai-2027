/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** Agent Studio base URL or same-origin path prefix (default /studio-api). URLs only, never secrets. */
  readonly VITE_STUDIO_API_URL?: string;
  /** Live Agent base URL or same-origin path prefix (default /api). URLs only, never secrets. */
  readonly VITE_LIVE_AGENT_API_URL?: string;
  /** Command HUD base URL or same-origin path prefix (default /ops). URLs only, never secrets. */
  readonly VITE_COMMAND_HUD_URL?: string;
  /** Studio auth base URL or same-origin path prefix (default /auth). URLs only, never secrets. */
  readonly VITE_AUTH_API_URL?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
