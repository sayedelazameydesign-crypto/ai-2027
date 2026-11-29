<div dir="rtl">

# نواة Agent Runtime في Python (`ai2027_protocol.runtime_core`)

تجمع هذه الحزمة الطبقات الست لـ Python Metaprogramming والقواعد الخمس الجاهزة للبناء مع طبقة `async` متدفقة غير حاجبة (`non-blocking`) داخل مسار التطوير الأساسي `python-2027`، مع اعتماد صفري على الحزم الخارجية (مكتبة Python القياسية + `kernel-2027` فقط).

## 1. خريطة الطبقات الست والقواعد الخمس

| المحور | الآلية في Python | التنفيذ في `runtime_core` | ما يُعاد استخدامه من `kernel-2027` |
|---|---|---|---|
| **الاكتشاف (Discovery)** | `__init_subclass__` + `__set_name__` + `__getattr__` + `ast`/`importlib` | `Skill` · `AsyncSkill` · `ValidatedField` · `SkillProxy` · `AsyncSkillProxy` · `discover_plugins` | `sha256_text` لبصمات أسماء الوحدات، ورفض الروابط الرمزية `symlinks` |
| **التركيب (Composition)** | `__call__` + `__or__` + `__ror__` | `Step` · `AsyncStep` · ترقية تلقائية عند ربط خطوة متزامنة بدالة `async` (`Step \| async_fn -> AsyncStep`) | — |
| **الواجهة (Interface)** | `inspect.signature` + `ast.parse` (بدون `eval`) | `@tool` · `build_tool_schema` · `to_llm_tool` (`params` المختصرة + JSON Schema الكامل) | — |
| **الاعتمادية (Reliability)** | Decorators + Context Managers (`__enter__`/`__exit__`, `__aenter__`/`__aexit__`) | `@resilient` · `@aresilient` · `checkpoint` · `acheckpoint` (كتابة ذرية عبر ملف مؤقت + `os.replace`) | `RetryPolicy` · `backoff_delay` · `redact` · `sha256_text` |
| **العقود (Contracts)** | `typing.Protocol` (`@runtime_checkable`) | `SkillProtocol` · `AsyncSkillProtocol` · `StepProtocol` · `ToolProtocol` · `DecoratedTool` | — |
| **التدفق والتوازي (Streaming & Async)** | Generators + `AsyncIterator` + `asyncio.TaskGroup` | `Step.stream` · `AsyncStep.astream` · `AsyncStep.map_concurrent` · `fanout` · `AgentRuntimeCore` | — |

## 2. مثال سريع (متزامن + غير متزامن)

```python
from ai2027_protocol.runtime_core import (
    AgentRuntimeCore,
    AsyncSkill,
    Skill,
    Step,
    acheckpoint,
    resilient,
    tool,
)

# 1) تسجيل تلقائي للمهارات (__init_subclass__)
class Summarize(Skill, name="summarize"):
    def run(self, x: object) -> str:
        return str(x)[:100]

class AsyncTag(AsyncSkill, name="tag"):
    async def run(self, x: object) -> str:
        return f"[{x}]"

# 2) سلسلة خطوات متزامنة أو غير متزامنة (__or__)
clean = Step(str.strip) | Step(str.lower) | Step(str.split)
# clean("  Hello World ") -> ['hello', 'world']

# 3) توليد JSON Schema تلقائياً من توقيع الدالة (@tool) + مرونة (@resilient)
@resilient(retries=3, fallback=lambda query, limit=5: [])
@tool
def search(query: str, limit: int = 5) -> list[str]:
    """Search indexed notes."""
    return [query][:limit]

# 4) حفظ ذري للحالة حتى عند الانهيار (checkpoint / acheckpoint)
async def run_flow() -> str:
    pipeline = Step(str.strip) | Summarize() | AsyncTag()
    async with acheckpoint("/tmp/agent_state.json", {"stage": "start"}) as state:
        result = await pipeline("   Python Magic Runtime   ")
        state["stage"] = "done"
        state["output"] = result
        return str(result)
```

</div>

---

## English Reference — `ai2027_protocol.runtime_core`

### Architecture & Layer Boundaries

`python-2027/src/ai2027_protocol/runtime_core/` packages the five composable agent runtime primitives plus a complete `async` and streaming layer:

- `core.py` — runtime-checkable `typing.Protocol` contracts (`SkillProtocol`, `StepProtocol`, `ToolProtocol`, `DecoratedTool`), `ValidatedField` descriptor (`__set_name__`), `Skill` auto-registry (`__init_subclass__`), `SkillProxy` (`__getattr__`), AST-validated `discover_plugins`, and `Step` (`__call__`, `__or__`, `__ror__`, `.stream()`).
- `schema_resilience.py` — `@tool` / `build_tool_schema` / `to_llm_tool` (PEP 563 string annotations resolved via `ast.parse(..., mode="eval")` without `eval()`), `@resilient` (sync + async retry and fallback delegating backoff policy and secret redaction to `kernel2027`), and `checkpoint` (atomic sibling `.tmp` + `os.replace` persistence).
- `async_core.py` — `AsyncSkillProtocol`, `AsyncSkill`, `AsyncSkillProxy`, `AsyncStep` (`astream`, `map_concurrent` via `asyncio.TaskGroup` with Python 3.10 fallback), `fanout`, `aresilient`, and non-blocking `acheckpoint` (`asyncio.to_thread` + `asyncio.shield`).
- `__init__.py` — `RUNTIME_CORE_MANIFEST` and `AgentRuntimeCore` facade, re-exported at top level by `ai2027_protocol` and also importable standalone with Python's standard library only.

### What Was Reused vs Added

- **Reused unchanged:** `kernel2027.RetryPolicy`, `kernel2027.backoff_delay`, `kernel2027.redact`, and `kernel2027.sha256_text`. No router (`FreeFirstRouter`), budget policy (`BudgetGuard`), memory gate, or deployment server was duplicated or altered.
- **Deliberately untouched:** `kernel-2027/`, `memory/`, `deployment/`, root `requirements.txt` (still empty), and `python-2027/pyproject.toml` dependencies.

### Verification Gates (Measured 2026-11-28, Python 3.11.2 Linux container)

- Root stdlib-only suite (`python3 -m unittest tests.test_runtime_core -v`): **7 passed** (includes AST gate proving `runtime_core` imports only Python stdlib + `kernel2027`).
- Package suite (`pytest tests/test_runtime_core.py` with `pytest-asyncio` + `hypothesis`): **13 passed**, **95.60% branch coverage** across `runtime_core` (floor 90%).
- Static gates: `ruff check --target-version py313`, `ruff format --check`, `mypy --strict` (161 files), `scripts/ci_guard.py imports`, `scripts/kernel_guard.py`, `scripts/workflow_pipe_guard.py --assert`, and `ai2027-py27 audit python-2027` (**100.0%**, 10/10 PASS).
