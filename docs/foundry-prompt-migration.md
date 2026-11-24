# Foundry Prompt Agent migration: offline preparation

The active Azure dev baseline is Hosted `card-orchestrator` v19. This document
does not authorize deployment, live tests, activation, or retirement. The
FastAPI routes default to Hosted until separately activated.

## Dev definitions published on 2026-11-19

The standard Prompt definitions in `app/foundry_prompt_definitions.py` were
published to `fantasy-cards-dev` (East US 2) with the existing deployment
`gpt-5-5`. Exact-version reads confirmed the stored definitions:

| Agent | Version | Tools |
|---|---|---|
| `fcag-r1-card-text` | `1` | None |
| `fcag-r1-profile-search` | `1` | `web_search_preview` (`low` context) |
| `fcag-r1-profile-synthesis` | `1` | None |

Publication itself did not invoke Responses or Web Search, or modify the web
revision, routing, Hosted v19, model deployment, or RBAC.

## Corrected definitions published to DEV on 2026-11-20

The deployed r1 transport sends `text.format` alongside `agent_reference`.
DEV Foundry returned HTTP 400 (`invalid_payload`, parameter `text`,
“Not allowed when agent is specified”) for both card text and profile
synthesis. A card diagnostic without `text` completed and reported version
`1`, but does not demonstrate structured output or non-latest execution.
Do not enable either Prompt selector with that web image. The corrected
transport omits `text`; each version `2` sets a strict schema in its
[versioned Prompt Agent definition](https://learn.microsoft.com/en-us/javascript/api/@azure/ai-projects/promptagentdefinition)
and FastAPI still validates the result. Readiness rejects missing or different
schema settings on the exact pinned version. The model, tools and instructions
are unchanged from v1.

DEV exact-version reads matched all three v2 definitions. Off-traffic card and
synthesis probes returned strictly valid results with v2 references. A capped
Web Search probe for a fictitious name completed and correctly abstained; it
does not validate the positive citation path. The corrected web code has not
replaced the active DEV image. Keep Hosted v19 until the independent version,
runtime identity, privacy, paired parity, and rollback gates pass. Profile also
requires a positive cited result through search and synthesis.

## Local UI pins on 2026-11-20

The local HTTPS UI uses `gpt-5-5` with card `5`, profile search `4`, and
profile synthesis `2`. This is not an Azure Container Apps cutover. Card
versions `2`–`4` matched an older Pydantic runtime but did not match the
locked runtime: the generated `schemaVersion` schema differed in both the
output format and the schema embedded in the instructions.

Generate publishable definitions from the web app's locked environment
(`uv sync --frozen`, Python 3.12+, Pydantic 2.13.4 for these pins). Pass
`prompt_definitions("gpt-5-5")[CARD_TEXT]` to the Azure AI Projects SDK as
`PromptAgentDefinition` and create an immutable version only if no existing
pin matches. Verify the raw exact-version GET with the same runtime before
selecting the new pin. Do not normalize away schema differences or relax
readiness. Card v5 passed a synthetic strict-schema invocation; profile v4/v2
passed definition readiness only in this local activation.

## Exact-version contract

The project-scoped Responses route is `/openai/v1/responses`, as documented by
the [Python SDK](https://github.com/Azure/azure-sdk-for-python/blob/main/sdk/ai/azure-ai-projects/azure/ai/projects/_patch.py).
The Microsoft .NET SDK serializes
[`AgentReference`](https://github.com/Azure/azure-sdk-for-net/blob/main/sdk/ai/Azure.AI.Extensions.OpenAI/src/Generated/Models/AgentReference.Serialization.cs)
with `name`, `type`, and `version`; its
[result extension](https://github.com/Azure/azure-sdk-for-net/blob/main/sdk/ai/Azure.AI.Extensions.OpenAI/src/Custom/ResponseResultExtensions.cs)
reads the service's `agent_reference`. The transport rejects absent or mismatched
references. These sources and local fixtures do not establish that the target
service returns the executed version rather than echoing the request. The
[management GET](https://learn.microsoft.com/rest/api/microsoft-foundry/aiproject#agents)
only verifies that the named standard Prompt version exists.

Before any activation, use a separately authorized isolated test with two
versions of the same agent and distinct synthetic outputs. Verify that each
requested version executes even when it is not latest, that a nonexistent
version is rejected, and that response identity and independently observed
execution agree. Missing or conflicting evidence blocks activation.

## Routing and rollback acceptance

The server-side settings `CARD_TEXT_BACKEND` and `PROFILE_ENRICHMENT_BACKEND`
each default to `hosted` and independently accept `prompt`. Prompt requires an
explicit `FOUNDRY_PROMPT_MODEL` and the relevant exact pins:
`FOUNDRY_PROMPT_CARD_VERSION` or both `FOUNDRY_PROMPT_SEARCH_VERSION` and
`FOUNDRY_PROMPT_SYNTHESIS_VERSION`. The profile feature and consent gates remain
separate. `/healthz` reads selected definitions without inference; `/livez`
does not call Foundry. Test independent selection with local fakes before
any authorized live comparison:

| Card text | Profile search and synthesis | Expected |
|---|---|---|
| Hosted | Hosted | Default; recover the existing route and response contracts. |
| Prompt | Hosted | Only card text changes. Artwork retry never calls either text backend. |
| Hosted | Prompt | Only profile changes. No synthesis without admitted, cited evidence. |
| Prompt | Prompt | Each request keeps its original mode and version; failures never cross over. |

From Prompt/Prompt, exercise rollback of each route independently. Preserve
idempotency keys and safe partial cards. A change affects new requests only;
never resubmit an in-flight call or use the other route on failure.

Each route needs a separate activation decision backed by paired synthetic
quality results, latency and cost distributions, success and refusal rates,
and security and privacy parity. A separate profile gate verifies the actual
Web Search service, terms, egress, citation annotations, structured output, and
retention. `store:false` is not proof of zero vendor retention. Keep v19 as the
rollback baseline until stabilization and separately approved retirement.

## Card moderation parity

| Hosted v19 control | Prompt route |
|---|---|
| Web pre-prompt, then Hosted pre-prompt under `original-fantasy-v1` | Both checks run in FastAPI before the Prompt POST. |
| Specialist policy refusal and strict output/selected expertise | Provider policy codes and refusals win; reject malformed output, unexpected tools, citations, or reordered/missing abilities. No fallback. |
| Generation and final-text gates on the same serialized card | One check of the same serialized card under the same policy after strict validation. Existing web post-text check also remains. |
| Hosted art prompt gate and web gate on the actual image input | FastAPI applies the former Hosted rule to the same derived art prompt and keeps the existing check on the actual image input. |
| Web photo and image moderation, composition, persistence and retry | Unchanged; Prompt text receives no photo. Retry does not generate text again. Detailed Prompt payload capture is disabled. |
