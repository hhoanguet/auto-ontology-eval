"""The lenient model server must clear only the service tiers Gym's schema refuses."""

from __future__ import annotations

import importlib.util

from nemo_gym.openai_utils import NeMoGymChatCompletion

from auto_ontology_eval.paths import REPO_ROOT

_spec = importlib.util.spec_from_file_location(
    "lenient_inference_provider_app",
    REPO_ROOT / "responses_api_models/lenient_inference_provider/app.py",
)
app = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(app)


def _reply(tier):
    return {
        "id": "x", "object": "chat.completion", "created": 0, "model": "m",
        "service_tier": tier,
        "choices": [{"index": 0, "finish_reason": "stop",
                     "message": {"role": "assistant", "content": "hi"}}],
    }


def test_the_schema_tiers_are_read_from_gym():
    assert {"auto", "default", "flex", "scale", "priority"} <= app.SERVICE_TIERS


def test_a_provider_tier_is_cleared_and_then_validates():
    reply = app.schema_tier(_reply("asap"))
    assert reply["service_tier"] is None
    NeMoGymChatCompletion.model_validate(reply)


def test_schema_tiers_and_no_tier_pass_unchanged():
    for tier in (None, "default", "priority"):
        assert app.schema_tier(_reply(tier))["service_tier"] == tier
    reply = _reply("auto")
    del reply["service_tier"]
    assert "service_tier" not in app.schema_tier(reply)


def test_the_server_sends_through_the_schema_tier_client():
    """Gym's client is a pydantic model: the server swaps in the subclass."""
    import asyncio

    calls = []

    async def gym_create(self, **kwargs):
        calls.append(kwargs)
        return _reply("asap")

    client = app.SchemaTierClient(base_url="http://x/v1", api_key="k")
    original = app.NeMoGymAsyncOpenAI.create_chat_completion
    app.NeMoGymAsyncOpenAI.create_chat_completion = gym_create
    try:
        reply = asyncio.run(client.create_chat_completion(model="m", messages=[]))
    finally:
        app.NeMoGymAsyncOpenAI.create_chat_completion = original
    assert calls == [{"model": "m", "messages": []}]
    assert reply["service_tier"] is None
    copy = app.SchemaTierClient(**app.NeMoGymAsyncOpenAI(base_url="http://x/v1", api_key="k").model_dump())
    assert (copy.base_url, copy.api_key) == ("http://x/v1", "k")
