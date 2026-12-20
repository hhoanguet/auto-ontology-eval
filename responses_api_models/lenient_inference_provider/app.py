"""Gym's inference_provider, accepting a reply whose service tier OpenAI does not list.

Gym validates each provider reply against OpenAI's chat-completion schema, in
which ``service_tier`` is one of a fixed set of values. A router passes on
whatever its upstream provider reports, and some providers report a tier of
their own: one of OpenRouter's DeepSeek providers answers ``"asap"``. The
reply is then refused, a 500 that drops the question from the run (for the
policy model) or ends the Auto Ontology agent's question. Which provider
serves a call varies from call to call, so the failures look random.

This server clears a tier outside the schema's set before Gym validates the
reply, and is otherwise Gym's inference_provider unchanged. The tier is
billing metadata nothing downstream reads.
"""

from __future__ import annotations

from typing import Any, get_args

from nemo_gym.openai_utils import NeMoGymAsyncOpenAI, NeMoGymChatCompletion
from nemo_gym.server_utils import is_nemo_gym_fastapi_entrypoint
from responses_api_models.inference_provider.app import InferenceProvider

# The tiers Gym's schema accepts, read from the schema itself so that a Gym
# release that widens the set needs no edit here.
SERVICE_TIERS = frozenset(
    value
    for option in get_args(NeMoGymChatCompletion.model_fields["service_tier"].annotation)
    for value in (get_args(option) or (option,))
    if isinstance(value, str)
)


def schema_tier(reply: dict[str, Any]) -> dict[str, Any]:
    """*reply* with a ``service_tier`` Gym's schema refuses set to None."""
    if reply.get("service_tier") not in (None, *SERVICE_TIERS):
        reply["service_tier"] = None
    return reply


class SchemaTierClient(NeMoGymAsyncOpenAI):
    async def create_chat_completion(self, **kwargs: Any) -> dict[str, Any]:
        return schema_tier(await super().create_chat_completion(**kwargs))


class LenientInferenceProvider(InferenceProvider):
    def model_post_init(self, context: Any) -> None:
        super().model_post_init(context)
        # Gym's client is a pydantic model, so the method is replaced by
        # subclassing it rather than by patching the instance.
        self._client = SchemaTierClient(**self._client.model_dump())


if __name__ == "__main__":
    LenientInferenceProvider.run_webserver()
elif is_nemo_gym_fastapi_entrypoint(__file__):
    app = LenientInferenceProvider.run_webserver()  # noqa: F401
