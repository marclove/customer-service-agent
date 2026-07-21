from gamelan import Connection, Router, SessionConfig, SessionRunner, run_turn, stdlib

from tests.support import ScriptedLlmSource, text_part


async def test_scripted_source_completes_a_turn():
    llm = ScriptedLlmSource(script=[[text_part("Hello from the script.")]])
    router = Router([Connection("llm", llm)])
    config = SessionConfig(router.topology())
    # SessionRunner takes (transducers, config) — it resolves sources via
    # the router passed to run_turn, not at construction time (verified
    # against gamelan.runner.SessionRunner.__init__ and
    # gamelan/tests/test_run_turn.py::make_agent in Task 4 Step 2).
    runner = SessionRunner(stdlib(), config)
    await run_turn(
        runner, router, [], "LlmResponse",
        {"role": "user", "parts": [text_part("hi")], "input_tokens": 0, "output_tokens": 0},
    )
    # SessionRunner exposes kernel state via get_state(), not a `.state`
    # attribute (verified against gamelan.runner.SessionRunner in Task 4
    # Step 2).
    messages = runner.get_state().get("messages")
    assert messages[-1]["role"] == "assistant"
    assert "Hello from the script." in str(messages[-1])
