import {
  type Domain,
  type Method,
  expandMethods,
  isDomain,
  isMethod,
} from "../capabilities/taxonomy";
import { type Tool, getToolId } from "../core/tool";

export class DuplicateToolError extends Error {
  constructor(id: string) {
    super(`Tool already registered: ${id}`);
    this.name = "DuplicateToolError";
  }
}

export class InvalidToolError extends Error {
  constructor(reason: string) {
    super(`Invalid tool definition: ${reason}`);
    this.name = "InvalidToolError";
  }
}

export interface CapabilityQuery {
  /** Tool must cover every requested domain. */
  readonly domains?: readonly Domain[];
  /** Tool must cover every requested method (after `dl -> ml`, `rl -> ml` expansion). */
  readonly methods?: readonly Method[];
}

/**
 * In-memory Tool registry with capability indexing under a single canonical key.
 *
 * Boundary note: the registry answers "which tools could fit this query?" —
 * it never selects one on the Agent's behalf and never executes anything.
 */
export class ToolRegistry {
  private readonly tools = new Map<string, Tool>();

  register(tool: Tool): void {
    const trimmedId = tool?.id !== undefined ? tool.id.trim() : undefined;
    const trimmedName = tool?.name !== undefined ? tool.name.trim() : undefined;

    if (tool?.id !== undefined && !trimmedId) {
      throw new InvalidToolError("tool.id is required");
    }
    if (
      trimmedId !== undefined &&
      trimmedName !== undefined &&
      trimmedId !== trimmedName
    ) {
      throw new InvalidToolError(
        `tool.id ('${trimmedId}') and tool.name ('${trimmedName}') must match when both are provided`,
      );
    }

    const id = trimmedId ?? trimmedName;
    if (!id) throw new InvalidToolError("tool.id is required");
    if (!tool.description?.trim()) {
      throw new InvalidToolError(`tool '${id}' requires a description`);
    }
    if (typeof tool.execute !== "function") {
      throw new InvalidToolError(`tool '${id}' requires an execute function`);
    }
    if (tool.capabilities !== undefined) {
      if ("level" in tool.capabilities) {
        throw new InvalidToolError(
          `tool '${id}' capabilities must not declare 'level'; every Tool is ANI`,
        );
      }
      const { domains, methods } = tool.capabilities;
      if (!Array.isArray(domains) || domains.length === 0) {
        throw new InvalidToolError(
          `tool '${id}' capabilities.domains must be a non-empty array`,
        );
      }
      for (const d of domains) {
        if (!isDomain(d)) {
          throw new InvalidToolError(
            `tool '${id}' has unknown domain '${String(d)}'`,
          );
        }
      }
      if (methods !== undefined) {
        if (!Array.isArray(methods)) {
          throw new InvalidToolError(
            `tool '${id}' capabilities.methods must be an array`,
          );
        }
        for (const m of methods) {
          if (!isMethod(m)) {
            throw new InvalidToolError(
              `tool '${id}' has unknown method '${String(m)}'`,
            );
          }
        }
      }
    }
    if (this.tools.has(id)) throw new DuplicateToolError(id);
    this.tools.set(id, tool);
  }

  get(id: string): Tool | undefined {
    return this.tools.get(id) ?? this.tools.get(id.trim());
  }

  list(): Tool[] {
    return [...this.tools.values()];
  }

  /** Return all registered tools that satisfy every constraint in `query`. */
  find(query: CapabilityQuery = {}): Tool[] {
    const reqDomains = query.domains ?? [];
    const reqMethods = query.methods ?? [];
    if (reqDomains.length === 0 && reqMethods.length === 0) {
      return this.list();
    }
    return this.list().filter((tool) => matches(tool, reqDomains, reqMethods));
  }
}

export function matches(
  tool: Tool,
  reqDomains: readonly Domain[],
  reqMethods: readonly Method[],
): boolean {
  const caps = tool.capabilities;
  if (!caps) return false;
  for (const d of reqDomains) {
    if (!caps.domains.includes(d)) return false;
  }
  if (reqMethods.length > 0) {
    const have = expandMethods(caps.methods ?? []);
    for (const m of reqMethods) {
      if (!have.has(m)) return false;
    }
  }
  return Boolean(getToolId(tool));
}
