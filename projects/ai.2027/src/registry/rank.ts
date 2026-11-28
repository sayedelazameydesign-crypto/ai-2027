import {
  type Domain,
  type Method,
  expandMethods,
} from "../capabilities/taxonomy";
import { type Tool, getToolId } from "../core/tool";
import type { CapabilityQuery, ToolRegistry } from "./registry";

export interface Candidate {
  readonly tool: Tool;
  /** Exact numerator (`query.domains.length + query.methods.length`). */
  readonly wanted: number;
  /** Exact denominator (`domains.length + expandMethods(methods).size`, or 0 when unannotated). */
  readonly declared: number;
  /**
   * Derived specificity ratio `wanted / declared` in `[0, 1]`.
   * For hash-chained Evidence, persist `wanted` and `declared` as integers via
   * `buildShortlistEvidence()` rather than serializing IEEE-754 floats.
   */
  readonly score: number;
}

export interface ShortlistCandidateEvidence {
  readonly declared: number;
  readonly domains: readonly Domain[];
  readonly methods: readonly Method[];
  readonly tool_id: string;
  readonly wanted: number;
}

export interface CapabilityShortlistEvidence {
  readonly candidates: readonly ShortlistCandidateEvidence[];
  readonly query: {
    readonly domains: readonly Domain[];
    readonly methods: readonly Method[];
  };
}

/** Derive specificity score from exact integer counts (`0` when `wanted` or `declared` is `0`). */
export function deriveCandidateScore(wanted: number, declared: number): number {
  return wanted === 0 || declared === 0 ? 0 : wanted / declared;
}

function compareRationalSpecificityDesc(a: Candidate, b: Candidate): number {
  const aZero = a.wanted === 0 || a.declared === 0;
  const bZero = b.wanted === 0 || b.declared === 0;
  if (aZero && bZero) return 0;
  if (aZero) return 1;
  if (bZero) return -1;
  const lhs = b.wanted * a.declared;
  const rhs = a.wanted * b.declared;
  if (lhs !== rhs) return lhs > rhs ? 1 : -1;
  return 0;
}

/**
 * Compare strings by Unicode code point (matching Python `str` ordering even
 * when supplementary-plane emoji collide with U+E000..U+FFFF BMP characters,
 * where UTF-16 `<` would diverge).
 */
export function compareCodePoints(a: string, b: string): number {
  const aPoints = Array.from(a, (ch) => ch.codePointAt(0)!);
  const bPoints = Array.from(b, (ch) => ch.codePointAt(0)!);
  const len = Math.min(aPoints.length, bPoints.length);
  for (let i = 0; i < len; i++) {
    if (aPoints[i] !== bPoints[i]) {
      return aPoints[i] < bPoints[i] ? -1 : 1;
    }
  }
  if (aPoints.length === bPoints.length) return 0;
  return aPoints.length < bPoints.length ? -1 : 1;
}

/**
 * Pure, deterministic candidate shortlisting for the Agent's `decide()` step.
 * Never calls an LLM, never executes a tool, compares exact rational ratios
 * (`wanted / declared`) via integer cross-multiplication, and breaks ties by
 * canonical tool identifier ascending.
 */
export function rankCandidates(
  registry: ToolRegistry,
  query: CapabilityQuery,
): Candidate[] {
  const reqDomains = query.domains ?? [];
  const reqMethods = query.methods ?? [];
  const wanted = reqDomains.length + reqMethods.length;

  return registry
    .find(query)
    .map((tool): Candidate => {
      if (wanted === 0 || !tool.capabilities) {
        return { tool, wanted: 0, declared: 0, score: 0 };
      }
      const uniqueDomains = new Set(tool.capabilities.domains).size;
      const declared =
        uniqueDomains + expandMethods(tool.capabilities.methods ?? []).size;
      const score = deriveCandidateScore(wanted, declared);
      return { tool, wanted, declared, score };
    })
    .sort(
      (a, b) =>
        compareRationalSpecificityDesc(a, b) ||
        compareCodePoints(getToolId(a.tool), getToolId(b.tool)),
    );
}

/**
 * Build an integer-only A27P shortlist Evidence payload (zero floats) so
 * canonical JSON serialization produces byte-identical hashes in TS and Python.
 */
export function buildShortlistEvidence(
  registry: ToolRegistry,
  query: CapabilityQuery = {},
): CapabilityShortlistEvidence {
  const domains = [...(query.domains ?? [])];
  const methods = [...(query.methods ?? [])];
  const ranked = rankCandidates(registry, { domains, methods });
  return {
    candidates: ranked.map((item): ShortlistCandidateEvidence => {
      const caps = item.tool.capabilities;
      return {
        declared: item.declared,
        domains: caps ? [...new Set(caps.domains)] : [],
        methods: caps ? [...new Set(caps.methods ?? [])] : [],
        tool_id: getToolId(item.tool),
        wanted: item.wanted,
      };
    }),
    query: { domains, methods },
  };
}

/** Deterministic canonical JSON serializer (sorted keys, no whitespace, zero floats). */
export function canonicalShortlistJson(
  evidence: CapabilityShortlistEvidence,
): string {
  const canonValue = (val: unknown): string => {
    if (val === null || typeof val === "number" || typeof val === "boolean") {
      return JSON.stringify(val);
    }
    if (typeof val === "string") {
      return JSON.stringify(val);
    }
    if (Array.isArray(val)) {
      return `[${val.map(canonValue).join(",")}]`;
    }
    const record = val as Record<string, unknown>;
    const keys = Object.keys(record).sort();
    return `{${keys.map((k) => `${JSON.stringify(k)}:${canonValue(record[k])}`).join(",")}}`;
  };
  return canonValue(evidence);
}
