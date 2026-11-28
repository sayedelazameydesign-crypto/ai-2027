import { describe, expect, it } from "vitest";

import taxonomySpec from "../../../../protocol/capability-taxonomy.json";
import {
  DOMAINS,
  LEVELS,
  METHODS,
  METHOD_PARENT,
} from "../../src/capabilities/taxonomy";

describe("Single-source conformance against protocol/capability-taxonomy.json", () => {
  it("matches DOMAINS, METHODS, METHOD_PARENT, and LEVELS 1:1 with zero drift", () => {
    expect(taxonomySpec.schema_version).toBe("1.0.0");
    expect(taxonomySpec.adr).toBe("docs/adr/0007-capability-taxonomy.md");
    expect(taxonomySpec.reference_doc).toBe("docs/agent/ai-taxonomy.md");
    expect(DOMAINS).toEqual(taxonomySpec.domains);
    expect(METHODS).toEqual(taxonomySpec.methods);
    expect(METHOD_PARENT).toEqual(taxonomySpec.method_parent);
    expect(LEVELS).toEqual(taxonomySpec.levels);
  });
});
