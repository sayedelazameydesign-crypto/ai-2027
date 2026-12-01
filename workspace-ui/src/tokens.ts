/**
 * Spatial dark design tokens for CELIA.SH 2027 (Manus-inspired calm high-contrast shell).
 * Single source of truth shared between TypeScript components and contract tests.
 */

export const SPATIAL_TOKENS = {
  colors: {
    canvas: '#191919',
    sidebar: '#141414',
    card: '#222222',
    cardHover: '#282828',
    composerOuter: '#1c1c1c',
    composerInner: '#232323',
    elevated: '#262626',
    borderSubtle: 'rgba(255, 255, 255, 0.08)',
    borderStrong: 'rgba(255, 255, 255, 0.14)',
    textPrimary: '#f3f3f2',
    textSecondary: '#a1a1aa',
    textMuted: '#71717a',
  },
  accents: {
    website: '#4f8ff7',
    slides: '#e2645a',
    research: '#6bc453',
    video: '#d8a33a',
    explore: '#9ca3af',
    mint: '#7ee6a3',
  },
  fonts: {
    serifHero: '"Instrument Serif", "Playfair Display", Georgia, "Times New Roman", "Amiri", serif',
    sansUi:
      'Inter, "IBM Plex Sans Arabic", "Noto Sans Arabic", ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif',
    monoCode: '"JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace',
  },
} as const;
