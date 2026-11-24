import asyncio
import json

import httpx
import pytest

from app.foundry_prompt_client import FoundryPromptClient, PromptAgentVersion, PromptInvocationError

PROJECT_URL = "https://example.services.ai.azure.com/api/projects/test"
AGENT = PromptAgentVersion("card-text", "3")
REFERENCE = {"type": "agent_reference", "name": "card-text", "version": "3"}


async def token() -> str:
    return "synthetic-token"


@pytest.mark.parametrize(
    ("reference", "error"),
    [(REFERENCE, None), (None, "version_unverified"), ({"version": "4"}, "version_unverified")],
)
def test_invoke_requires_provider_version_attestation(reference, error):
    async def exercise():
        events = []

        async def credential():
            events.append("credential")
            return await token()

        async def admit():
            assert events == ["credential"]
            events.append("admitted")

        def respond(request):
            assert events == ["credential", "admitted"]
            events.append("sent")
            assert request.method == "POST"
            assert str(request.url) == f"{PROJECT_URL}/openai/v1/responses"
            assert request.headers["authorization"] == "Bearer synthetic-token"
            assert json.loads(request.content) == {
                "agent_reference": REFERENCE,
                "input": [
                    {"role": "user", "content": [{"type": "input_text", "text": "synthetic"}]}
                ],
                "store": False,
                "stream": False,
                "tool_choice": "none",
                "max_output_tokens": 2200,
            }
            return httpx.Response(200, json={"status": "completed", "agent_reference": reference})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            client = FoundryPromptClient(PROJECT_URL, http, credential)
            operation = client.invoke(AGENT, "synthetic", timeout_seconds=1, before_dispatch=admit)
            if error:
                with pytest.raises(PromptInvocationError, match=error):
                    await operation
            else:
                assert (await operation)["agent_reference"] == REFERENCE
        assert events == ["credential", "admitted", "sent"]

    asyncio.run(exercise())


def test_version_readback_does_not_authorize_cancelled_dispatch():
    async def exercise():
        def respond(request):
            assert request.method == "GET"
            assert str(request.url) == f"{PROJECT_URL}/agents/card-text/versions/3?api-version=v1"
            return httpx.Response(
                200, json={"name": "card-text", "version": "3", "definition": {"kind": "prompt"}}
            )

        async def cancelled():
            raise asyncio.CancelledError

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            client = FoundryPromptClient(PROJECT_URL, http, token)
            await client.check_version(AGENT, timeout_seconds=1)
            with pytest.raises(asyncio.CancelledError):
                await client.invoke(
                    AGENT, "synthetic", timeout_seconds=1, before_dispatch=cancelled
                )

    asyncio.run(exercise())
