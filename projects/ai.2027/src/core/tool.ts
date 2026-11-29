import { z } from "zod";

import type { Domain, Method } from "../capabilities/taxonomy";

/**
 * Narrow capability declaration for a single Tool.
 * Every Tool in AI-2027 is ANI by definition — there is no `level` field.
 */
export interface ToolCapabilities {
  /** At least one application domain the tool operates on. */
  readonly domains: readonly Domain[];
  /** Optional technical method(s); e.g. `["dl"]` also satisfies queries for `"ml"`. */
  readonly methods?: readonly Method[];
}

export interface ToolContext {
  readonly taskId?: string;
  readonly signal?: AbortSignal;
}

export interface ToolExecutionContext extends ToolContext {
  readonly metadata?: Readonly<Record<string, string>>;
  readonly capabilities?: readonly string[];
}

export type ToolInputSchema<TInput = unknown> =
  | z.ZodType<TInput>
  | Readonly<Record<string, unknown>>;

/**
 * Tool contract — additive update to the v1 contract.
 *
 * Tools are pure capabilities: they neither mutate Task lifecycle nor emit
 * Evidence; the Orchestrator owns execution and Evidence recording.
 * Supports both `id` (ADR-0007 registry contract) and `name` (v1 core contract),
 * as well as Zod runtime schemas or declarative JSON Schema objects.
 */
export interface Tool<TInput = unknown, TOutput = unknown> {
  readonly id?: string;
  readonly name?: string;
  readonly description: string;
  readonly inputSchema: ToolInputSchema<TInput>;
  /** Optional so v1 tools without annotations remain valid. */
  readonly capabilities?: ToolCapabilities;
  execute(
    input: TInput,
    context?: ToolExecutionContext,
  ): Promise<TOutput> | TOutput;
}

/**
 * Resolve the canonical registry key of a Tool (`id.trim()` when provided,
 * otherwise `name.trim()`). Both v1 `name`-based and ADR-0007 `id`-based tools
 * share the same canonical namespace.
 */
export function getToolId(tool: Pick<Tool<unknown, unknown>, "id" | "name">): string {
  if (tool.id !== undefined) {
    return tool.id.trim();
  }
  return (tool.name ?? "").trim();
}

function isZodSchema<TInput>(
  schema: ToolInputSchema<TInput>,
): schema is z.ZodType<TInput> {
  return (
    typeof schema === "object" &&
    schema !== null &&
    "safeParse" in schema &&
    typeof (schema as { safeParse?: unknown }).safeParse === "function"
  );
}

export class ToolInputValidationError extends Error {
  readonly toolName: string;
  readonly issues: z.ZodIssue[];

  constructor(toolName: string, issues: z.ZodIssue[]) {
    super(`Invalid input for tool "${toolName}".`);
    this.name = "ToolInputValidationError";
    this.toolName = toolName;
    this.issues = issues;
  }
}

export function validateToolInput<TInput>(
  tool: Tool<TInput, unknown>,
  input: unknown,
): TInput {
  if (isZodSchema(tool.inputSchema)) {
    const parsed = tool.inputSchema.safeParse(input);
    if (!parsed.success) {
      throw new ToolInputValidationError(getToolId(tool), parsed.error.issues);
    }
    return parsed.data;
  }
  return input as TInput;
}
