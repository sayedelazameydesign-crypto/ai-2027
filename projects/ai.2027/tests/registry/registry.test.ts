import { describe, expect, it, vi } from "vitest";
import { z } from "zod";

import { Orchestrator } from "../../src/core/orchestrator";
import type { Tool } from "../../src/core/tool";
import type { Task } from "../../src/core/types";
import {
  DOMAINS,
  LEVELS,
  METHODS,
  type Domain,
  type Method,
} from "../../src/capabilities/taxonomy";
import {
  DuplicateToolError,
  InvalidToolError,
  ToolRegistry,
} from "../../src/registry/registry";
import {
  buildShortlistEvidence,
  canonicalShortlistJson,
  deriveCandidateScore,
  rankCandidates,
} from "../../src/registry/rank";

function makeTool(
  id: string,
  domains?: Domain[],
  methods?: Method[],
): Tool {
  return {
    id,
    description: `tool ${id}`,
    inputSchema: { type: "object" },
    capabilities: domains ? { domains, methods } : undefined,
    execute: async (x) => x,
  };
}

describe("Capability taxonomy reference invariants", () => {
  it("exports the three independent axes and marks only ANI executable", () => {
    expect(DOMAINS).toEqual(["nlp", "cv", "speech", "robotics", "data", "code"]);
    expect(METHODS).toEqual(["rules", "ml", "dl", "rl"]);
    expect(LEVELS.ani.executable).toBe(true);
    expect(LEVELS.agi.executable).toBe(false);
    expect(LEVELS.asi.executable).toBe(false);
  });
});

describe("ToolRegistry", () => {
  it("registers and retrieves tools by id", () => {
    const r = new ToolRegistry();
    r.register(makeTool("a", ["nlp"], ["dl"]));
    expect(r.get("a")?.id).toBe("a");
    expect(r.get("missing")).toBeUndefined();
  });

  it("rejects duplicate ids, including cross-contract id vs name collisions", () => {
    const r1 = new ToolRegistry();
    r1.register(makeTool("dup", ["nlp"]));
    expect(() => r1.register(makeTool("dup", ["cv"]))).toThrow(
      DuplicateToolError,
    );

    // Point 1 check: Tool A with `id` (JSON Schema) + Tool B with `name` (Zod)
    const r2 = new ToolRegistry();
    r2.register(makeTool("shared-key", ["nlp"], ["rules"]));
    const zodSameKey: Tool<{ q: string }, string> = {
      name: "shared-key",
      description: "Zod tool colliding on canonical key",
      inputSchema: z.object({ q: z.string() }),
      capabilities: { domains: ["code"], methods: ["rules"] },
      execute: (input) => input.q,
    };
    expect(() => r2.register(zodSameKey)).toThrow(DuplicateToolError);

    // Reverse order: `name` registered first, then `id` with surrounding whitespace
    const r3 = new ToolRegistry();
    r3.register(zodSameKey);
    expect(() =>
      r3.register(makeTool("  shared-key  ", ["nlp"], ["dl"])),
    ).toThrow(DuplicateToolError);

    // Single tool with conflicting `id` and `name` must fail closed
    const r4 = new ToolRegistry();
    expect(() =>
      r4.register({
        id: "alpha",
        name: "beta",
        description: "Conflicting identifiers",
        inputSchema: { type: "object" },
        execute: (x) => x,
      }),
    ).toThrow(InvalidToolError);
  });

  it("validates id, description, execute, and capability values", () => {
    const r = new ToolRegistry();
    expect(() => r.register(makeTool("   ", ["nlp"]))).toThrow(
      InvalidToolError,
    );
    expect(() =>
      r.register({ ...makeTool("bad-desc", ["nlp"]), description: "" }),
    ).toThrow(InvalidToolError);
    expect(() => r.register(makeTool("empty-dom", []))).toThrow(
      InvalidToolError,
    );
    expect(() =>
      r.register(makeTool("bad-dom", ["quantum" as Domain])),
    ).toThrow(InvalidToolError);
    expect(() =>
      r.register(makeTool("bad-method", ["nlp"], ["magic" as Method])),
    ).toThrow(InvalidToolError);
    expect(() =>
      r.register({
        ...makeTool("bad-level", ["nlp"]),
        capabilities: {
          domains: ["nlp"],
          ...({ level: "agi" } as Record<string, unknown>),
        },
      }),
    ).toThrow(InvalidToolError);
  });

  it("keeps unannotated v1 tools valid, matching only an empty query", () => {
    const r = new ToolRegistry();
    r.register(makeTool("legacy"));
    expect(r.find({})).toHaveLength(1);
    expect(r.find({ domains: ["nlp"] })).toHaveLength(0);
  });

  it("filters by domain and expands dl / rl to satisfy ml queries", () => {
    const r = new ToolRegistry();
    r.register(makeTool("asr", ["speech"], ["dl"]));
    r.register(makeTool("vlm", ["cv", "nlp"], ["dl"]));
    r.register(makeTool("gbm", ["data"], ["ml"]));
    r.register(makeTool("linter", ["code"], ["rules"]));
    r.register(makeTool("policy", ["robotics"], ["rl"]));

    expect(r.find({ domains: ["speech"] }).map((t) => t.id)).toEqual(["asr"]);
    expect(
      r
        .find({ methods: ["ml"] })
        .map((t) => t.id)
        .sort(),
    ).toEqual(["asr", "gbm", "policy", "vlm"]);
    expect(
      r
        .find({ methods: ["dl"] })
        .map((t) => t.id)
        .sort(),
    ).toEqual(["asr", "vlm"]);
    expect(r.find({ domains: ["cv", "nlp"] }).map((t) => t.id)).toEqual([
      "vlm",
    ]);
  });

  it("supports v1 name-based Zod tools and plugs directly into Orchestrator", async () => {
    const r = new ToolRegistry();
    const echoTool: Tool<{ message: string }, { echoed: string }> = {
      name: "echo",
      description: "Deterministic NLP echo tool",
      inputSchema: z.object({ message: z.string().min(1) }),
      capabilities: { domains: ["nlp"], methods: ["rules"] },
      execute: (input) => ({ echoed: input.message }),
    };
    r.register(echoTool);

    expect(r.find({ domains: ["nlp"], methods: ["rules"] })).toEqual([echoTool]);

    const task: Task = {
      id: "task-tax-1",
      goal: "echo taxonomy",
      createdAt: "2026-11-28T00:00:00.000Z",
      status: "executing",
      requiresApproval: false,
      version: 1,
    };
    const orchestrator = new Orchestrator(r);
    const outcome = await orchestrator.handleDecision(
      task,
      { kind: "tool_request", toolName: "echo", input: { message: "ani-only" } },
      {
        planStepId: "step-1",
        executionId: "exec-1",
        now: vi
          .fn()
          .mockReturnValueOnce("2026-11-28T00:00:00.000Z")
          .mockReturnValueOnce("2026-11-28T00:00:01.000Z"),
      },
    );
    expect(outcome.kind).toBe("execution");
    if (outcome.kind === "execution") {
      expect(outcome.execution.status).toBe("succeeded");
      expect(outcome.execution.output).toEqual({ echoed: "ani-only" });
    }
  });
});

describe("rankCandidates & integer-only shortlist Evidence", () => {
  it("ranks narrower tools above broader ones and breaks ties deterministically by id", () => {
    const r = new ToolRegistry();
    r.register(makeTool("general", ["nlp", "cv", "speech"], ["dl"]));
    r.register(makeTool("focused-b", ["nlp"], ["rules"]));
    r.register(makeTool("focused-a", ["nlp"], ["rules"]));

    const ranked = rankCandidates(r, { domains: ["nlp"] });
    expect(ranked.map((c) => c.tool.id)).toEqual([
      "focused-a",
      "focused-b",
      "general",
    ]);
    expect(ranked[0].wanted).toBe(1);
    expect(ranked[0].declared).toBe(2);
    expect(ranked[2].wanted).toBe(1);
    expect(ranked[2].declared).toBe(5);
    expect(ranked[0].score).toBeGreaterThan(ranked[2].score);
  });

  it("serializes shortlist Evidence with exact integers (wanted, declared) and zero floats", () => {
    const r = new ToolRegistry();
    // 1/3 repeating decimal if serialized as float (domains=1 + expandMethods(['dl'])=2 -> declared=3)
    r.register(makeTool("asr-dl", ["speech"], ["dl"]));
    // 1/2 exact ratio (domains=1 + rules=1 -> declared=2)
    r.register(makeTool("asr-rules", ["speech"], ["rules"]));

    const evidence = buildShortlistEvidence(r, { domains: ["speech"] });
    const canonical = canonicalShortlistJson(evidence);

    // Must match Python `kernel2027.canonical_json(evidence.model_dump())` byte-for-byte
    expect(canonical).toBe(
      '{"candidates":[{"declared":2,"domains":["speech"],"methods":["rules"],"tool_id":"asr-rules","wanted":1},{"declared":3,"domains":["speech"],"methods":["dl"],"tool_id":"asr-dl","wanted":1}],"query":{"domains":["speech"],"methods":[]}}',
    );
    expect(canonical).not.toContain("0.333");
    expect(canonical).not.toContain("score");
    expect(canonical).not.toContain("level");
    expect(
      deriveCandidateScore(
        evidence.candidates[1].wanted,
        evidence.candidates[1].declared,
      ),
    ).toBeCloseTo(1 / 3, 12);
  });

  it("preserves unescaped UTF-8 (Arabic + emoji + supplementary vs U+FF01 ordering) identically to Python", () => {
    const r = new ToolRegistry();
    r.register(makeTool("محلل-نصوص-🧪", ["nlp"], ["dl"]));
    r.register(makeTool("أداة-تلخيص-🤖", ["nlp"], ["rules"]));
    // U+FF01 ('！') has code point 0xFF01 < 0x1F916 ('🤖'), whereas UTF-16 '<' would invert them
    r.register(makeTool("！-bmp-high", ["nlp"], ["rules"]));
    r.register(makeTool("🤖-bot", ["nlp"], ["rules"]));

    const evidence = buildShortlistEvidence(r, { domains: ["nlp"] });
    const canonical = canonicalShortlistJson(evidence);

    expect(canonical).toBe(
      '{"candidates":[' +
        '{"declared":2,"domains":["nlp"],"methods":["rules"],"tool_id":"أداة-تلخيص-🤖","wanted":1},' +
        '{"declared":2,"domains":["nlp"],"methods":["rules"],"tool_id":"！-bmp-high","wanted":1},' +
        '{"declared":2,"domains":["nlp"],"methods":["rules"],"tool_id":"🤖-bot","wanted":1},' +
        '{"declared":3,"domains":["nlp"],"methods":["dl"],"tool_id":"محلل-نصوص-🧪","wanted":1}' +
        '],"query":{"domains":["nlp"],"methods":[]}}',
    );
    expect(canonical).not.toContain("\\u");
  });
});
