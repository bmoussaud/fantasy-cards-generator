import asyncio
import json
from dataclasses import replace

import httpx
import pytest

from app.foundry_agent_client import FoundryAgentClient, FoundryAgentInvocationResult
from app.foundry_prompt_definitions import (
    CARD_TEXT,
    PROFILE_SEARCH,
    PROFILE_SYNTHESIS,
    prompt_definitions,
)
from app.foundry_prompt_routes import RoutedFoundryAgentClient
from app.generation import create_services
from app.profile_enrichment import EnrichmentFailure
from app.profile_enrichment_contract import ProfileEnrichmentRequest, ProfileEnrichmentResponse
from app.settings import load_app_settings

PROJECT = "https://example.services.ai.azure.com/api/projects/test"
REQUEST = ProfileEnrichmentRequest(
    operation="enrich_profile", publicName="Synthetic Researcher", transactionId="a" * 32
)
CARD = {
    "schemaVersion": 1,
    "name": "The Quiet Lantern",
    "cardType": "hero",
    "rarity": "rare",
    "manaCost": 1,
    "attack": 2,
    "health": 3,
    "rulesText": "Restore a small ward at dawn.",
    "flavorText": "",
    "artBrief": "A lantern above an ancient bridge",
    "abilities": [{"name": "Surveying", "description": "Trace secret paths across the marsh."}],
}


def _settings(card, profile):
    return replace(
        load_app_settings(),
        foundry_project_endpoint=PROJECT,
        card_text_backend=card,
        profile_enrichment_backend=profile,
        prompt_model="gpt-5-5",
        prompt_card_version="1",
        prompt_search_version="1",
        prompt_synthesis_version="1",
    )


class Credential:
    async def get_token(self, _scope):
        return "synthetic-token"


def _envelope(reference, value, *, annotations=(), extra=()):
    return {
        "status": "completed",
        "agent_reference": reference,
        "output": [
            *extra,
            {
                "type": "message",
                "content": [
                    {
                        "type": "output_text",
                        "text": json.dumps(value),
                        "annotations": list(annotations),
                    }
                ],
            },
        ],
    }


@pytest.mark.parametrize(
    ("card", "profile"),
    [("hosted", "hosted"), ("prompt", "hosted"), ("hosted", "prompt"), ("prompt", "prompt")],
)
def test_routes_and_readiness_independent(card, profile, monkeypatch):
    monkeypatch.setenv("PROFILE_ENRICHMENT_ENABLED", "true")
    settings = _settings(card, profile)
    if card == profile == "hosted":
        assert type(create_services(settings).agent_client) is FoundryAgentClient

    async def exercise():
        events = []
        definitions = prompt_definitions("gpt-5-5")

        def respond(request):
            assert request.method == "GET" and request.url.params["api-version"] == "v1"
            name, _, version = request.url.path.split("/")[-3:]
            events.append(name)
            return httpx.Response(
                200,
                json={
                    "name": name,
                    "version": version,
                    "definition": definitions[name],
                },
            )

        class Baseline(FoundryAgentClient):
            async def check_access(self, timeout_seconds):
                events.append("hosted")
                return "ok"

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            hosted = Baseline(settings, credential=Credential(), http_client=http)
            routed = RoutedFoundryAgentClient(settings, hosted)
            assert await routed.check_access(1) == "ok"
        expected = ["hosted"] if "hosted" in (card, profile) else []
        if card == "prompt":
            expected.append(CARD_TEXT)
        if profile == "prompt":
            expected.extend((PROFILE_SEARCH, PROFILE_SYNTHESIS))
        assert events == expected

    asyncio.run(exercise())


@pytest.mark.parametrize("drift", ["missing", "loose", "wrong_schema"])
def test_readiness_rejects_missing_or_drifted_versioned_schema(drift):
    async def exercise():
        settings = _settings("prompt", "prompt")
        definition = prompt_definitions("gpt-5-5")[CARD_TEXT]
        if drift == "missing":
            del definition["text"]
        elif drift == "loose":
            definition["text"]["format"]["strict"] = 1
        else:
            definition["text"]["format"]["schema"]["required"].remove("abilities")

        def respond(request):
            assert request.method == "GET"
            assert request.url.path.endswith(f"/{CARD_TEXT}/versions/1")
            return httpx.Response(
                200, json={"name": CARD_TEXT, "version": "1", "definition": definition}
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            hosted = FoundryAgentClient(settings, credential=Credential(), http_client=http)
            routed = RoutedFoundryAgentClient(settings, hosted)
            assert await routed.check_access(1) == "misconfigured"

    asyncio.run(exercise())


@pytest.mark.parametrize("failure", [None, "version", "filter", "expertise"])
def test_prompt_card_boundaries(failure):
    async def exercise():
        settings = _settings("prompt", "hosted")

        def respond(request):
            data = json.loads(request.content)
            assert "text" not in data
            ref = data["agent_reference"]
            assert ref == {"name": CARD_TEXT, "version": "1", "type": "agent_reference"}
            assert data["tool_choice"] == "none"
            assert json.loads(data["input"][0]["content"][0]["text"]) == {
                "query": "Create a synthetic card",
                "selectedExpertise": ["Surveying"],
            }
            if failure == "filter":
                return httpx.Response(400, json={"error": {"code": "content_filter"}})
            if failure == "version":
                ref["version"] = "2"
            value = CARD if failure != "expertise" else {**CARD, "abilities": []}
            return httpx.Response(200, json=_envelope(ref, value))

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            hosted = FoundryAgentClient(settings, credential=Credential(), http_client=http)
            routed = RoutedFoundryAgentClient(settings, hosted)
            result = await routed.invoke(
                "Create a synthetic card", selected_expertise=["Surveying"]
            )
        assert (
            result.status
            == {
                None: "completed",
                "version": "version_mismatch",
                "filter": "policy_refusal",
                "expertise": "invalid_response",
            }[failure]
        )

    asyncio.run(exercise())


@pytest.mark.parametrize("failure", [None, "no-citations", "bad-citation", "cancel", "ambiguous"])
def test_profile_routes_admit_each_minimized_dispatch(failure):
    async def exercise():
        settings = _settings("hosted", "prompt")
        calls = []
        admissions = []
        evidence = "Synthetic evidence: survey mapping and quality control."

        async def admit():
            admissions.append(True)
            if failure == "cancel" and len(admissions) == 2:
                raise EnrichmentFailure("cancelled")

        def respond(request):
            data = json.loads(request.content)
            assert "text" not in data
            ref = data["agent_reference"]
            text = json.loads(data["input"][0]["content"][0]["text"])
            calls.append(ref["name"])
            assert ref["version"] == "1"
            if ref["name"] == PROFILE_SEARCH:
                assert text == {"publicName": "Synthetic Researcher"}
                assert data["tool_choice"] == "required"
                code = "ambiguous_identity" if failure == "ambiguous" else "matched"
                url = (
                    "https://private.internal/item"
                    if failure == "bad-citation"
                    else ("https://example.org/item")
                )
                annotations = (
                    []
                    if failure == "no-citations"
                    else [{"type": "url_citation", "url": url, "title": "Synthetic source"}]
                )
                body = _envelope(
                    ref,
                    {"status": code, "evidence": evidence},
                    annotations=annotations,
                    extra=[{"type": "web_search_call", "status": "completed"}],
                )
            else:
                assert ref["name"] == PROFILE_SYNTHESIS
                assert data["tool_choice"] == "none" and text == {"publicEvidence": evidence}
                body = _envelope(
                    ref,
                    {
                        "status": "supported",
                        "role": "Cartographer of Clouds",
                        "skills": ["Sky Survey"],
                        "descriptions": [
                            "Map the paths above the city. Reveal nearby drifting islands."
                        ],
                    },
                )
            return httpx.Response(200, json=body)

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            hosted = FoundryAgentClient(settings, credential=Credential(), http_client=http)
            routed = RoutedFoundryAgentClient(settings, hosted)
            if failure in ("no-citations", "bad-citation", "cancel"):
                with pytest.raises(EnrichmentFailure) as error:
                    await routed.enrich_profile(REQUEST, before_dispatch=admit)
                assert error.value.status == (
                    "cancelled" if failure == "cancel" else "invalid_response"
                )
            else:
                result = await routed.enrich_profile(REQUEST, before_dispatch=admit)
                assert result.status == ("ambiguous_identity" if failure else "completed")
        assert calls == ([PROFILE_SEARCH] if failure else [PROFILE_SEARCH, PROFILE_SYNTHESIS])

    asyncio.run(exercise())


@pytest.mark.parametrize(("card", "profile"), [("hosted", "prompt"), ("prompt", "hosted")])
def test_targeted_rollback_only_routes_the_selected_operation(card, profile):
    async def exercise():
        events = []
        settings = _settings(card, profile)

        class Hosted:
            async def invoke(self, *_args, **_kwargs):
                events.append("hosted-card")
                return FoundryAgentInvocationResult(status="transient_error")

            async def enrich_profile(self, *_args, **_kwargs):
                events.append("hosted-profile")
                return ProfileEnrichmentResponse(status="unavailable")

            def prompt_transport(self):
                events.append("prompt")
                return self

        async def admit():
            raise AssertionError("Invalid pin must prevent dispatch")

        routed = RoutedFoundryAgentClient(
            replace(settings, prompt_card_version="latest", prompt_search_version="latest"),
            Hosted(),
        )
        result = await routed.invoke("Create a synthetic card")
        assert result.status == ("transient_error" if card == "hosted" else "configuration_error")
        if profile == "hosted":
            assert (await routed.enrich_profile(REQUEST, before_dispatch=admit)).status == (
                "unavailable"
            )
        else:
            with pytest.raises(EnrichmentFailure) as error:
                await routed.enrich_profile(REQUEST, before_dispatch=admit)
            assert error.value.status == "unavailable_configuration"
        assert events == (["hosted-card"] if card == "hosted" else ["hosted-profile"])

    asyncio.run(exercise())
