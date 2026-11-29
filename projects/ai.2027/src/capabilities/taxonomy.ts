/**
 * Capability taxonomy for Tools and queries.
 *
 * Three independent axes — kept separate on purpose:
 *   - Level  (ANI | AGI | ASI): reference context only. Every registered Tool
 *     in AI-2027 is ANI. Never attach Level to a Tool, Claim, Target, or Evidence.
 *   - Method (rules | ml | dl | rl): how a tool is built. Used for secondary
 *     filtering and cost/determinism hints (`dl` and `rl` refine `ml`).
 *   - Domain (nlp | cv | speech | robotics | data | code): what kind of
 *     problem the tool addresses. Primary routing axis.
 */

export const DOMAINS = [
  "nlp",
  "cv",
  "speech",
  "robotics",
  "data",
  "code",
] as const;
export type Domain = (typeof DOMAINS)[number];

export const METHODS = ["rules", "ml", "dl", "rl"] as const;
export type Method = (typeof METHODS)[number];

/**
 * Explicit parent links on the Method axis: `dl` and `rl` are specializations
 * of `ml`. A tool declared with `dl` (or `rl`) therefore satisfies a query
 * asking for `ml`, while the reverse does not hold.
 */
export const METHOD_PARENT: Readonly<Record<Method, Method | null>> = {
  rules: null,
  ml: null,
  dl: "ml",
  rl: "ml",
};

/**
 * Capability levels from AI literature. Exported for documentation, validation
 * of external text, and UI copy — NOT accepted on Tool definitions.
 */
export const LEVELS = {
  ani: {
    label: "Artificial Narrow Intelligence",
    executable: true,
    note: "Bounded task competence. Every registered Tool in AI-2027 is ANI.",
  },
  agi: {
    label: "Artificial General Intelligence",
    executable: false,
    note: "Cross-domain transfer without retraining. Approximated at system level by Orchestrator + Agent + Memory under human Approval, never claimed by a single Tool.",
  },
  asi: {
    label: "Artificial Superintelligence",
    executable: false,
    note: "Governance motivation for Approval, Verification, and A27P Evidence; never a capability claim.",
  },
} as const;
export type Level = keyof typeof LEVELS;

export function isDomain(value: string): value is Domain {
  return (DOMAINS as readonly string[]).includes(value);
}

export function isMethod(value: string): value is Method {
  return (METHODS as readonly string[]).includes(value);
}

/** Expand a set of methods to include implied ancestor methods (`dl -> ml`, `rl -> ml`). */
export function expandMethods(methods: readonly Method[]): Set<Method> {
  const out = new Set<Method>();
  for (const method of methods) {
    let cur: Method | null = method;
    while (cur !== null && !out.has(cur)) {
      out.add(cur);
      cur = METHOD_PARENT[cur];
    }
  }
  return out;
}
