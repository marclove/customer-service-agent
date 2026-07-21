# Durable-execution SDK discovery notes

Written for F10 Task 1. Everything below was verified by installing the real
packages into `.venv`, reading their source (not just the README), and running
small scripts against `DurableFunctionTestRunner` and the low-level
`Executor`/`CheckpointProcessor`/`Scheduler` stack. Signatures are copy-pasted
from the installed source, not guessed.

## Packages installed

```toml
# pyproject.toml — [project.optional-dependencies]
durable = [
    "aws-durable-execution-sdk-python-testing>=1.2",
    "aws-durable-execution-sdk-python>=1.7",
]
```

`aws-durable-execution-sdk-python-testing==1.2.1` depends on
`aws-durable-execution-sdk-python>=1.0.0` (installed: `1.7.0`) and `boto3`.
Both are real AWS OSS packages (`github.com/aws/aws-durable-execution-sdk-python`
and `.../aws-durable-execution-sdk-python-testing`), Apache-2.0, in Beta.

**Two packages, two layers:**
- `aws_durable_execution_sdk_python` — the **runtime SDK**: decorators, `DurableContext`, the actual step/wait/callback semantics. This is what workflow code imports.
- `aws_durable_execution_sdk_python_testing` — the **local test harness**: `DurableFunctionTestRunner`, an in-memory/file/sqlite execution store, and a full in-process scheduler that replaces the real Lambda service.

## READ THIS FIRST — biggest surprise vs. the plan's "Assumed API"

**The real API is 100% synchronous. There is no `async`/`await` anywhere in
the user-facing surface.** `@durable_execution` handlers, `@durable_step`
functions, and every `DurableContext` method (`.step()`, `.wait()`,
`.wait_for_callback()`, `.parallel()`, `.map()`) are plain blocking calls, not
coroutines. The testing runner's `InProcessInvoker.invoke()` calls
`self.handler(input, context)` directly (verified in
`aws_durable_execution_sdk_python_testing/invoker.py:127-140`) — no `await`.

This directly contradicts the plan's Assumed API block:

```python
# ASSUMED (plan) — WRONG, does not exist:
@durable.function
async def handle_email_workflow(ctx: DurableContext, raw_email_key: str):
    case = await ctx.step("ingest", step_ingest_activity, raw_email_key)
```

Task 2 must write `handle_email_workflow` as a **plain `def`**, and
`run_local` must be a plain `def` too (or a thin sync wrapper) — it drives
`DurableFunctionTestRunner`, which is itself blocking.

**Consequence for our async orchestrator functions:** `step_ingest`,
`run_agent_turn`, etc. in this repo are `async def`. Since durable steps are
sync, each activity wrapper must bridge with `asyncio.run(...)`:

```python
@durable_step
def step_ingest_activity(step_ctx: StepContext, raw_email_key: str) -> dict:
    case = asyncio.run(step_ingest(raw_email_key, deps))
    return case.model_dump(mode="json")
```

**Verified this is safe**: durable step bodies run on the SDK's own
worker thread (not inside a live asyncio event loop frame), so nesting
`asyncio.run()` inside a `@durable_step` function does **not** raise
`RuntimeError: asyncio.run() cannot be called from a running event loop`.
Confirmed empirically — a `@durable_step` function that called
`asyncio.run(some_coro())` executed successfully end-to-end under
`DurableFunctionTestRunner`.

---

## 1. Defining a durable function/workflow

Decorators, not classes. Top-level exports from `aws_durable_execution_sdk_python`:

```python
from aws_durable_execution_sdk_python import (
    DurableContext,
    StepContext,
    durable_execution,   # decorates the workflow entrypoint
    durable_step,        # decorates a step body
)

@durable_execution
def handler(event: Any, context: DurableContext) -> Any:
    ...
```

`durable_execution` signature (`aws_durable_execution_sdk_python/execution.py:166`):

```python
def durable_execution(
    func: Callable[[Any, DurableContext], Any] | None = None,
    *,
    boto3_client: Boto3LambdaClient | None = None,
    plugins: list[DurableInstrumentationPlugin] | None = None,
) -> Callable[[Any, LambdaContext], Any]
```

`event` is whatever input you started the execution with (a JSON string in
the testing SDK's `runner.run(input=...)`). `context: DurableContext` is
supplied by the framework — this is the object all step/wait/callback calls
go through. There is no class you subclass; you just write a function and
decorate it.

## 2. Steps: declaration and checkpointing

`@durable_step` wraps a plain callable so it can be handed to `context.step()`
(`aws_durable_execution_sdk_python/context.py:103`):

```python
def durable_step(
    func: Callable[Concatenate[StepContext, Params], T],
) -> Callable[Params, Callable[[StepContext], T]]:
    """Wrap your callable into a named function that a Durable step can run."""
```

Usage (`context.step` signature, `context.py:765`):

```python
@durable_step
def validate_order(step_ctx: StepContext, order_id: str) -> dict:
    step_ctx.logger.info("Validating order", extra={"order_id": order_id})
    return {"order_id": order_id, "valid": True}

def step(
    self,
    func: Callable[[StepContext], T],
    name: str | None = None,
    config: StepConfig | None = None,
) -> T: ...

# in the workflow body:
validation = context.step(validate_order(order_id), name="validate_order")
```

Note the calling convention: `validate_order(order_id)` (calling the
`@durable_step`-wrapped function with its business args, *not* `step_ctx`)
returns a zero-arg-except-`StepContext` closure; `context.step(...)` is what
actually invokes it and checkpoints the result. `name=` is what shows up in
`result.get_step("validate_order")` in tests — if omitted it falls back to
`func.__name__`.

Checkpointing is automatic and synchronous from the caller's point of view:
`context.step()` blocks, checkpoints the result (or replays a previously
checkpointed result if this is a replay), and returns the value directly (no
future/promise to `.result()` on — that pattern is reserved for callbacks,
see §3). `StepConfig` supports `retry_strategy: Callable[[Exception, int],
RetryDecision]` and a custom `serdes` for non-JSON-native payloads.

For **grouping steps** (our `step_agent_turn` doing several sub-operations,
or nesting), use `context.run_in_child_context(func, name=...)` or the
`@durable_with_child_context` decorator — this shows up in test results as a
`ContextOperation` (`result.get_context(name)`), and its own `ctx.step(...)`
calls are checkpointed as children.

## 3. Wait-for-callback (this is the human-review pause)

This is the SDK's native "pause the workflow until an external system replies"
primitive. Key file: `aws_durable_execution_sdk_python/operation/callback.py`.

**Token/handle type:** `context.create_callback()` returns a `Callback`
object with a `callback_id: str` (this **is** our `callback_token`) and a
blocking `.result()` method:

```python
class Callback(Generic[T]):
    def __init__(self, callback_id: str, operation_id: str, state, serdes=None): ...
    def result(self) -> T | None:
        """Blocks until the result is available; internally raises
        SuspendExecution (a BaseException) to pause the Lambda invocation
        until the external system resolves the callback, then replays."""
```

The convenience method is `context.wait_for_callback(submitter, name=None,
config=None)` (`context.py:817`), used via `wait_for_callback_handler`
(`operation/callback.py`):

```python
def wait_for_callback_handler(context, submitter, name=None, config=None) -> Any:
    callback: Callback = context.create_callback(name=f"{name} create callback id", config=config)

    def submitter_step(step_context: StepContext):
        return submitter(callback.callback_id, WaitForCallbackContext(logger=step_context.logger))

    context.step(func=submitter_step, name=f"{name} submitter", config=step_config)
    return callback.result()   # blocks/suspends until resolved
```

**Important**: the SDK generates the `callback_id` for you *inside*
`wait_for_callback` — you do not create the token elsewhere and hand it to
the SDK. The idiomatic pattern is: your `submitter` callback receives the
freshly-created `callback_id` and is responsible for **routing it to wherever
external code needs it** (write it onto the `ReviewItem`, publish it to a
queue, etc.), all as one checkpointed step. Usage:

```python
def submit_to_reviewer(callback_id: str, ctx, case, agent_result):
    queue_activity(case, agent_result, callback_token=callback_id)  # our step_queue

decision = context.wait_for_callback(
    lambda cb_id, ctx: submit_to_reviewer(cb_id, ctx, case, agent_result),
    name="await_reviewer_decision",
)
```

**Reconciliation needed for Task 2**: our current design (per the plan's
Assumed API) does `queue` as one step producing an `item["callback_token"]`,
then separately does `ctx.wait_for_callback(token=item["callback_token"])`.
The real SDK does not support waiting on a pre-existing/externally-supplied
token — `wait_for_callback`'s submitter is *where* queueing must happen, using
the SDK-minted `callback_id`. Task 2 should fold `step_queue` into the
`submitter` closure rather than calling it before `wait_for_callback`.

**Resolving the callback from external code** — this is what the review UI
(or the test/demo driver) calls. On the runtime `Executor`
(`aws_durable_execution_sdk_python_testing/executor.py`), exposed conveniently
on `DurableFunctionTestRunner`:

```python
runner.send_callback_success(callback_id: str, result: bytes | None = None) -> None
runner.send_callback_failure(callback_id: str, error: ErrorObject | None = None) -> None
runner.send_callback_heartbeat(callback_id: str) -> None
```

`result` is raw bytes (JSON-encode yourself, e.g.
`json.dumps({"decision": "approve"}).encode()`); the default (pass-through)
serdes hands the workflow back a `str` you must `json.loads` yourself unless
you pass a custom `SerDes` on `CallbackConfig`.

**Gotcha verified by running it**: to find a pending callback by name via
`runner.wait_for_callback(execution_arn, name=..., timeout=...)` (a
test-harness convenience that polls execution history for a `CallbackStarted`
event), the name you must pass is **`f"{name} create callback id"`**, not the
bare `name` you passed to `context.wait_for_callback(..., name="X")` —
because `wait_for_callback_handler` appends `" create callback id"` /
`" submitter"` suffixes to build the two sub-operation names. Confirmed:
`runner.wait_for_callback(arn, name="await_reviewer_decision create callback id")`
found the callback; `name="await_reviewer_decision"` alone timed out.

`CallbackConfig`/`WaitForCallbackConfig` (`config.py:514`, `:533`):

```python
@dataclass(frozen=True)
class CallbackConfig:
    timeout: Duration = field(default_factory=Duration)          # 0 = no timeout scheduled
    heartbeat_timeout: Duration = field(default_factory=Duration)  # 0 = disabled
    serdes: SerDes | None = None

class WaitForCallbackConfig(CallbackConfig):
    retry_strategy: Callable[[Exception, int], RetryDecision] | None = None
```

Verified: `timeout_seconds > 0` gates whether the test executor schedules a
timeout at all (`executor.py:_schedule_callback_timeouts`) — the zero default
means **no timeout is enforced unless you explicitly set one**, so an
unconfigured review wait blocks indefinitely (correct for our human-review
use case; don't accidentally set a `Duration()` default expecting a timeout).

## 4. Local execution — the testing runner entry point

```python
from aws_durable_execution_sdk_python_testing.runner import (
    DurableFunctionTestRunner,
    DurableFunctionTestResult,
)

with DurableFunctionTestRunner(handler=handler) as runner:
    result: DurableFunctionTestResult = runner.run(input="json string", timeout=10)

assert result.status is InvocationStatus.SUCCEEDED   # from aws_durable_execution_sdk_python.execution
assert result.result == '...'                          # JSON string
step = result.get_step("step_ingest")                  # StepOperation, .result is a JSON string
ctx_op = result.get_context("some_child_context_name")
```

`DurableFunctionTestRunner.__init__(self, handler: Callable, poll_interval:
float = 1.0)` wires up, internally: `Scheduler` (its own background
asyncio-event-loop thread) → `InMemoryExecutionStore` (hardcoded — see §5 for
why this matters) → `CheckpointProcessor` → `InMemoryServiceClient` (fakes
the AWS Lambda-service checkpoint API) → `InProcessInvoker` (calls your
handler in-process) → `Executor` (orchestrates the invoke/suspend/resume
lifecycle).

For split async-style control (needed for the wait-for-callback human loop,
since you must resolve the callback *between* starting and finishing the
run):

```python
execution_arn = runner.run_async(input=json.dumps(payload))     # returns immediately
callback_id = runner.wait_for_callback(execution_arn, name="...", timeout=10)
runner.send_callback_success(callback_id, result=json.dumps({"decision": "approve"}).encode())
result = runner.wait_for_result(execution_arn, timeout=10)       # blocks until terminal
```

There's also `DurableChildContextTestRunner` for testing a
`@durable_with_child_context`-decorated block in isolation (wraps it in a
synthetic `@durable_execution` handler), and `DurableFunctionCloudTestRunner`
/ `WebRunner` for testing against a real deployed function or a local HTTP
server — not needed for our POC.

Verified end-to-end with a real script exercising `step_ingest` → `wait_for_callback`
→ `send_callback_success` → `SUCCEEDED` result; see the "biggest surprise" and
callback-naming notes above, both discovered by actually running this.

## 5. Crash/replay simulation

**No fault-injection API exists.** There is no `runner.crash()` or
`inject_fault()` method anywhere in the testing SDK. What exists instead —
and what actually proves durability — is that **every single invocation
already re-loads full execution state from the store and replays it**:

```python
# aws_durable_execution_sdk_python_testing/executor.py:_invoke_handler
async def invoke() -> None:
    execution: Execution = self._store.load(execution_arn)   # fresh load, every time
    invocation_input = self._invoker.create_invocation_input(execution=execution)
    ...
    invoke_response = self._invoker.invoke(function_name, invocation_input, ...)
```

`DurableContext` operations (`context.step()`, `.wait_for_callback()`, etc.)
check `state.get_checkpoint_result(operation_id)` before doing any real work
— if a checkpoint already exists (because this is a replay), the step body
does **not** re-execute; the checkpointed result is returned directly. This
*is* the replay/determinism guarantee, and it fires on every suspend→resume
cycle even within a single `DurableFunctionTestRunner` process (e.g., after
every `wait_for_callback` suspension).

**To prove replay survives an actual process boundary** (what Task 3 needs),
`DurableFunctionTestRunner` itself is not enough — its `__init__` hardcodes
an `InMemoryExecutionStore`, which dies with the Python process. Use a
persistent store instead and rebuild the low-level stack pointed at the same
storage location:

```python
from aws_durable_execution_sdk_python_testing.stores.filesystem import FileSystemExecutionStore
from aws_durable_execution_sdk_python_testing.stores.sqlite import SQLiteExecutionStore  # alternative
from aws_durable_execution_sdk_python_testing.checkpoint.processor import CheckpointProcessor
from aws_durable_execution_sdk_python_testing.client import InMemoryServiceClient
from aws_durable_execution_sdk_python_testing.invoker import InProcessInvoker
from aws_durable_execution_sdk_python_testing.executor import Executor
from aws_durable_execution_sdk_python_testing.scheduler import Scheduler

def build_stack(store, handler):
    scheduler = Scheduler(); scheduler.start()
    checkpoint_processor = CheckpointProcessor(store=store, scheduler=scheduler)
    service_client = InMemoryServiceClient(checkpoint_processor)
    invoker = InProcessInvoker(handler, service_client)
    executor = Executor(store=store, scheduler=scheduler, invoker=invoker,
                         checkpoint_processor=checkpoint_processor)
    checkpoint_processor.add_execution_observer(executor)
    return scheduler, executor

# "Process 1": run to the suspend point, then tear everything down.
store_a = FileSystemExecutionStore.create(tmpdir)
scheduler_a, executor_a = build_stack(store_a, handler)
arn = executor_a.start_execution(start_input).execution_arn
# ... poll store_a.load(arn) until it's suspended on the callback ...
scheduler_a.stop()   # simulates the crash: this process's scheduler/executor is gone

# "Process 2": brand-new Scheduler/CheckpointProcessor/Executor/Invoker,
# same on-disk directory.
store_b = FileSystemExecutionStore.create(tmpdir)
scheduler_b, executor_b = build_stack(store_b, handler)
history = executor_b.get_execution_history(arn)
callback_id = [e for e in history.events if e.event_type == "CallbackStarted"][-1].callback_started_details.callback_id
executor_b.send_callback_success(callback_id=callback_id, result=b'{"approved": true}')
# ... poll store_b.load(arn).is_complete ...
```

**Gotcha verified while building this**: `executor.wait_until_complete(arn,
timeout)` is keyed off an **in-process** `_completion_events` dict populated
only by `start_execution` on *that same* `Executor` instance — calling it on
`executor_b` (which never started this execution) immediately raises
`ResourceNotFoundException`, even though the execution genuinely exists on
disk. For a simulated second process, poll `store.load(execution_arn).is_complete`
directly instead of calling `wait_until_complete`.

**This was run end-to-end and passed**: a `@durable_step`-wrapped
`step_ingest` was instrumented with a call counter. After "process 1" ran it
once and suspended on `wait_for_callback`, "process 2" (fresh
Executor/Scheduler/CheckpointProcessor, same `FileSystemExecutionStore`
directory) resolved the callback and drove the execution to
`InvocationStatus.SUCCEEDED` — **the call counter stayed at 1**, i.e.
`step_ingest`'s body was not re-executed; its checkpointed result was
replayed from the persisted history. That is the actual crash/replay proof
Task 3 needs, and the recipe above (not a convenience method) is how to get
it.

`SQLiteExecutionStore.create_and_initialize(db_path)` is a drop-in
alternative to `FileSystemExecutionStore.create(storage_dir)` if a single
JSON-per-execution file layout isn't wanted.

## 6. Asyncio constraints & JSON-serializability

- **Sync only**, as covered above: workflow handlers, step bodies, and every
  `DurableContext`/`StepContext` method are plain blocking calls. `asyncio.run()`
  nested inside a step body works (verified) because step bodies execute off
  the scheduler's own event-loop thread, not inside a live event-loop frame.
- The **testing harness's own internals** use `asyncio` (the `Scheduler` runs
  a dedicated background thread with its own event loop for timers/callback
  suspension), but this is purely internal plumbing — irrelevant to how you
  write workflow/step code.
- **Serialization**: `aws_durable_execution_sdk_python/serdes.py` implements a
  codec-based scheme — plain JSON for primitives/simple lists, an envelope
  format `{"t": <type-tag>, "v": <value>}` for everything else (supports
  `datetime`, `Decimal`, `UUID`, `bytes`, dataclasses, etc. beyond raw JSON).
  Bottom line: **step/callback inputs and outputs must go through this
  serdes and end up JSON-persisted** (`FileSystemExecutionStore.save` does a
  literal `json.dump(execution.to_json_dict())`). Passing a Pydantic model
  directly will not round-trip automatically — call `.model_dump(mode="json")`
  before returning it from a step, matching the plan's existing
  "activities are thin JSON-in/JSON-out wrappers" rule. The default serdes is
  effectively pass-through for strings (confirmed: a `bytes` callback result
  round-trips as the raw JSON *string*, not a parsed dict — call
  `json.loads()` yourself on the received value, or supply a custom `SerDes`
  via `CallbackConfig(serdes=...)` / `StepConfig(serdes=...)`).

## Mapping table (per the plan)

| Our concept | SDK construct |
|---|---|
| Workflow per case | `@durable_execution def handle_email_workflow(event, context: DurableContext)`; one `DurableFunctionTestRunner(handler=...).run_async(input=json.dumps({...}))` per case, keyed by the returned `execution_arn` |
| `step_ingest` / `step_agent_turn` / `step_queue` / `step_send` as checkpointed steps | Each wrapped as `@durable_step def x_activity(step_ctx: StepContext, ...) -> dict`, bridged to the existing `async def` orchestrator function via `asyncio.run(...)` inside the wrapper, invoked in the workflow body as `context.step(x_activity(...), name="step_x")` |
| Wait for reviewer decision (`callback_token`) | `context.wait_for_callback(submitter, name="await_reviewer_decision")`; `submitter(callback_id, ctx)` is where `step_queue` must run so the SDK-minted `callback_id` becomes our `callback_token` on the `ReviewItem`; external resolution via `runner.send_callback_success(callback_id, result=json.dumps({"decision": ...}).encode())` (or the low-level `Executor.send_callback_success` in production/Task-3 code) |
| Local execution in tests | `with DurableFunctionTestRunner(handler=handle_email_workflow) as runner: result = runner.run(input=...)` (or `run_async`/`wait_for_callback`/`send_callback_success`/`wait_for_result` for the split flow needed by the human-review wait) |
| Crash/replay simulation | No fault-injection API. Persist to `FileSystemExecutionStore` (or `SQLiteExecutionStore`), tear down the `Scheduler`/`Executor`/`CheckpointProcessor` stack (simulating process death), rebuild a fresh stack pointed at the same store path, and resolve/continue — the SDK's own per-invocation "reload `Execution` from store + skip already-checkpointed step bodies" behavior is the replay guarantee; verified with a call-counter assertion (see §5) |

## Open items for Task 2 to resolve explicitly

1. `handle_email_workflow` and all activities must be plain `def`, not `async def`.
2. `step_queue` must move inside the `wait_for_callback` submitter closure (the callback_id doesn't exist before that call).
3. Each activity needs an `asyncio.run(...)` bridge to call the existing async orchestrator functions; this was verified safe under the testing runner.
4. Step/callback payloads must be `.model_dump(mode="json")`-ed (or similarly JSON-plain) before returning — the default serdes round-trips strings/JSON but not Pydantic models.
5. `runner.wait_for_callback(execution_arn, name=...)` and any `result.get_callback(name)` lookups need the exact operation name including the SDK's `" create callback id"` / `" submitter"` suffixes, not the bare name passed to `wait_for_callback(..., name=...)`.
