"""Application-owned orchestration for the two opt-in Prompt routes."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any

from app.foundry_agent_client import (
    FoundryAgentClient,
    FoundryAgentConfigurationError,
    FoundryAgentInvocationResult,
    GenerateCardAgentRequest,
)
from app.foundry_prompt_client import PromptAgentVersion, PromptInvocationError, _unique_object
from app.foundry_prompt_definitions import (
    CARD_TEXT,
    PROFILE_SEARCH,
    PROFILE_SYNTHESIS,
    PublicFinding,
    Selection,
    prompt_definitions,
)
from app.generation import GeneratedCardModel, HeuristicModerationService, derive_art_prompt
from app.profile_enrichment import EnrichmentFailure, EnrichmentSettings
from app.profile_enrichment_contract import (
    ProfileEnrichmentRequest,
    ProfileEnrichmentResponse,
    PublicReference,
)
from app.settings import AppSettings


def _decode(
    body: dict[str, Any], *, search: bool = False
) -> tuple[dict[str, Any], list[PublicReference]]:
    texts: list[str] = []
    citations: dict[str, PublicReference] = {}
    searched = False
    output = body.get("output")
    if not isinstance(output, list):
        raise ValueError("invalid_output")
    for item in output:
        if not isinstance(item, dict):
            raise ValueError("invalid_item")
        kind = item.get("type")
        if kind == "reasoning":
            continue
        if search and kind == "web_search_call" and item.get("status") == "completed":
            searched = True
            continue
        if kind != "message" or not isinstance(item.get("content"), list):
            raise ValueError("unexpected_output_item")
        for part in item["content"]:
            if (
                not isinstance(part, dict)
                or part.get("type") != "output_text"
                or not isinstance(part.get("text"), str)
            ):
                raise ValueError("invalid_output_text")
            texts.append(part["text"])
            annotations = part.get("annotations", [])
            if not isinstance(annotations, list) or (annotations and not search):
                raise ValueError("unexpected_annotations")
            for annotation in annotations:
                if not isinstance(annotation, dict) or annotation.get("type") != "url_citation":
                    raise ValueError("invalid_citation")
                citation = PublicReference(url=annotation.get("url"), title=annotation.get("title"))
                citations.setdefault(citation.url, citation)
    if len(citations) > 10 or len(texts) != 1 or (search and not searched):
        raise ValueError("unsupported_output")
    value = json.loads(texts[0], object_pairs_hook=_unique_object)
    if not isinstance(value, dict):
        raise ValueError("invalid_output")
    return value, list(citations.values())


async def _no_admission() -> None:
    pass


class RoutedFoundryAgentClient:
    def __init__(self, settings: AppSettings, hosted: FoundryAgentClient) -> None:
        self.settings = settings
        self.hosted = hosted
        self.profile_enabled = EnrichmentSettings.from_environment().enabled
        self.policy = HeuristicModerationService("original-fantasy-v1", record_telemetry=False)
        self.versions = {
            CARD_TEXT: settings.prompt_card_version,
            PROFILE_SEARCH: settings.prompt_search_version,
            PROFILE_SYNTHESIS: settings.prompt_synthesis_version,
        }

    def _target(self, name: str) -> PromptAgentVersion:
        try:
            prompt_definitions(self.settings.prompt_model or "")
            return PromptAgentVersion(name, self.versions[name] or "")
        except ValueError:
            raise FoundryAgentConfigurationError("Exact Prompt target unavailable.") from None

    async def aclose(self) -> None:
        await self.hosted.aclose()

    async def check_access(self, timeout_seconds: float) -> str:
        roles = []
        if self.settings.card_text_backend == "prompt":
            roles.append(CARD_TEXT)
        if self.profile_enabled and self.settings.profile_enrichment_backend == "prompt":
            roles.extend((PROFILE_SEARCH, PROFILE_SYNTHESIS))
        try:
            async with asyncio.timeout(timeout_seconds):
                if self.settings.card_text_backend == "hosted" or (
                    self.profile_enabled and self.settings.profile_enrichment_backend == "hosted"
                ):
                    status = await self.hosted.check_access(timeout_seconds)
                    if status != "ok":
                        return status
                if roles:
                    transport = self.hosted.prompt_transport()
                    targets = [self._target(role) for role in roles]
                    definitions = prompt_definitions(self.settings.prompt_model or "")
                    for target in targets:
                        await transport.check_version(
                            target, timeout_seconds, expected=definitions[target.name]
                        )
        except TimeoutError:
            return "timeout"
        except FoundryAgentConfigurationError:
            return "misconfigured"
        except PromptInvocationError as error:
            return {
                "authorization_failed": "unauthorized",
                "version_unverified": "misconfigured",
                "timeout": "timeout",
            }.get(error.code, "unavailable")
        return "ok"

    async def invoke(
        self,
        query: str,
        *,
        selected_expertise: list[str] | None = None,
    ) -> FoundryAgentInvocationResult:
        if self.settings.card_text_backend == "hosted":
            return await self.hosted.invoke(query, selected_expertise=selected_expertise)
        try:
            target = self._target(CARD_TEXT)
            async with asyncio.timeout(self.settings.foundry_agent_timeout_seconds):
                transport = self.hosted.prompt_transport()
                request = GenerateCardAgentRequest(
                    query=query, selectedExpertise=selected_expertise
                )
                await self._moderate(request.query, "pre_prompt")
                payload = json.dumps(request.specialist_payload())
                body = await transport.invoke(
                    target,
                    payload,
                    timeout_seconds=20,
                    before_dispatch=_no_admission,
                )
                value, _ = _decode(body)
                if "abilities" not in value:
                    raise ValueError("missing_abilities")
                card = GeneratedCardModel.model_validate(value, strict=True)
                art = derive_art_prompt(card)
                if not card.matches_expertise(selected_expertise):
                    raise ValueError("ability_selection_mismatch")
                await self._moderate(card.model_dump_json(), "post_text")
                await self._moderate(art, "post_art_prompt")
            return FoundryAgentInvocationResult(
                status="completed",
                success=True,
                schema_valid=True,
                card=card,
                art_prompt=art,
                agent_version=target.version,
            )
        except FoundryAgentConfigurationError:
            return FoundryAgentInvocationResult(status="configuration_error")
        except PromptInvocationError as error:
            status = {
                "refused": "policy_refusal",
                "version_unverified": "version_mismatch",
                "authorization_failed": "auth_error",
                "unavailable": "transient_error",
                "timeout": "transient_error",
            }.get(error.code, "invalid_response")
            return FoundryAgentInvocationResult(status=status, error_code=error.code)
        except TimeoutError:
            return FoundryAgentInvocationResult(status="transient_error", error_code="timeout")
        except (ValueError, RecursionError):
            return FoundryAgentInvocationResult(status="invalid_response")

    async def enrich_profile(
        self, query: ProfileEnrichmentRequest, *, before_dispatch: Callable[[], Awaitable[None]]
    ) -> ProfileEnrichmentResponse:
        if self.settings.profile_enrichment_backend == "hosted":
            return await self.hosted.enrich_profile(query, before_dispatch=before_dispatch)
        try:
            search, synthesis = (self._target(role) for role in (PROFILE_SEARCH, PROFILE_SYNTHESIS))
            transport = self.hosted.prompt_transport()
            name = " ".join(query.publicName.split())
            if not name or "@" in name or query.publicContext:
                raise ValueError("unsupported_profile_input")
            await self._moderate(name, "pre_prompt")
            body = await transport.invoke(
                search,
                json.dumps({"publicName": name}),
                timeout_seconds=30,
                before_dispatch=before_dispatch,
                tool_choice="required",
            )
            value, citations = _decode(body, search=True)
            finding = PublicFinding.model_validate(value)
            if finding.status != "matched":
                return ProfileEnrichmentResponse(status=finding.status)
            if not citations or not finding.evidence.strip():
                raise ValueError("missing_public_evidence")
            evidence = finding.evidence.strip()
            body = await transport.invoke(
                synthesis,
                json.dumps({"publicEvidence": evidence}),
                timeout_seconds=30,
                before_dispatch=before_dispatch,
            )
            value, _ = _decode(body)
            selection = Selection.model_validate(value)
            if selection.status == "no_evidence":
                if selection.role is not None or selection.skills or selection.descriptions:
                    raise ValueError("unexpected_selection")
                return ProfileEnrichmentResponse(status="no_evidence")
            proposal = ProfileEnrichmentResponse(
                status="completed",
                current_role=selection.role.strip() if selection.role else None,
                expertise=[item.strip() for item in selection.skills],
                expertise_descriptions=[item.strip() for item in selection.descriptions],
                publicReferences=citations,
            )
            await self._moderate(
                "\n".join(
                    [
                        proposal.current_role or "",
                        *proposal.expertise,
                        *proposal.expertise_descriptions,
                    ]
                ),
                "post_text",
            )
            return proposal
        except FoundryAgentConfigurationError:
            raise EnrichmentFailure("unavailable_configuration") from None
        except PromptInvocationError as error:
            status = {
                "authorization_failed": "authorization_failed",
                "unavailable": "unavailable",
                "refused": "refused",
                "timeout": "timeout",
            }.get(error.code, "invalid_response")
            raise EnrichmentFailure(status) from None
        except (ValueError, RecursionError):
            raise EnrichmentFailure("invalid_response") from None

    async def _moderate(self, text: str, stage: str) -> None:
        decision = await self.policy.moderate_text(text, stage=stage)
        if not decision.allowed:
            raise PromptInvocationError("refused")
