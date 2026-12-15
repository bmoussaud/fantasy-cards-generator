# fantasy-cards-generator

## Architecture

[![Image-generation call flow: FastAPI, HTTP, MAF workflow, specialist agents,
text and image models, and persistence](docs/images/architecture.png)](docs/images/architecture.svg)

The generation diagram distinguishes local Python calls from HTTP boundaries.
The web framework is **FastAPI, not Flask**. FastAPI owns authentication,
moderation, image generation, and persistence.
All live card-text generation uses the Foundry hosted `card-orchestrator`;
its MAF workflow runs a single `card_generation` Agent against the text model.
The backend then calls the configured image model (`gpt-image-2` by default, or
`MAI-Image-2.7` via `FOUNDRY_IMAGE_MODEL`) directly with the resulting art prompt
(and an optional reference photo). The agent does not generate image pixels.
There is no direct card-text model path or automatic fallback. Cosmos DB, Blob Storage,
and Key Vault are reached through private endpoints; browsers receive artwork
through the backend.

[Editable draw.io source](docs/architecture.drawio) |
[Self-contained SVG](docs/images/architecture.svg) |
[Infrastructure overview](docs/images/architecture-overview.svg) |
[Architecture details and source evidence](docs/architecture.md)

## Prerequisites

- [uv](https://docs.astral.sh/uv/)
- Python 3.12+

## AI-assisted development

This repository uses **Microsoft HVE Core** through shared Copilot plugin
defaults. Start a Copilot-harness session with **RPI Agent** for research,
planning, implementation, and review. See [HVE Core setup](docs/hve-core.md)
for client trust/discovery checks and the project-specific guidance.

## Local setup

1. Copy the local environment template:
   ```bash
   cp .env.example .env
   ```
2. Sync dependencies:
   ```bash
   uv sync
   ```

## Run the app

```bash
uv run uvicorn app.entrypoint:app --reload
```

Open http://127.0.0.1:8000.

Authentication testing requires HTTPS on `https://localhost:8000` because the session cookie is
`Secure` and the default Entra redirect URIs in `.env.example` use HTTPS. Plain HTTP is fine only
for anonymous local UI work.

## Appearance

Use **Theme** in the header to choose **System**, **Light** (ivory and bronze),
or **Dark** (plum and gold). System follows your device, including changes while
the page is open. An explicit choice is remembered in this browser; selecting
System clears it. Themes change the interface, not the collectible cards.

## Authentication setup

Authentication is implemented with Microsoft Entra ID using the multi-tenant
`/organizations` OIDC authorization code flow + PKCE. Copy `.env.example` to
`.env`, provide the Entra values, and follow `docs/auth-setup.md` for app
registration details.

## Profile suggestions

My Profile can propose editable, fictional card roles and skills using public
Foundry managed Web Search only, with explicit public-name/context consent.
Successful suggestions fill the editable name, fictional title, role and expertise
directly, including a private 2–3 sentence explanation for each ability.
Explanations are editable and saved only with Save Profile, never sent to card
generation. Suggestions never save automatically. The feature is default-off.
See [profile enrichment and controlled activation](docs/profile-enrichment.md).

## Run tests

```bash
uv run pytest -q
```

To include hosted-agent integration and detailed telemetry coverage (also run in CI):

```bash
uv run --extra hosted-agent pytest -q
```

Hosted-agent tests are skipped when their optional SDK dependencies are not installed.

The issue qualification and remote Copilot execution process is documented in
[`docs/issue-to-copilot-workflow.md`](docs/issue-to-copilot-workflow.md).

## Card generation configuration

Application construction always uses the live Foundry agent and image clients;
there is no runtime environment switch for mocks. Automated tests inject their
deterministic clients explicitly. Startup requires valid local agent and
image-model configuration plus working Application Insights telemetry.
Dependency readiness then requires the exact active hosted-agent name/version
and managed-identity access before the revision receives traffic.

See `docs/card-generation-api.md` for the API contract, moderation policy, and
runtime settings.

Signed-in users can open `/app` to generate cards and `/my/cards` to browse
their own saved cards. In Azure persistence mode, the library reads card
metadata from Cosmos DB and streams Blob artwork through the same
backend-proxy image route (`GET /cards/{card_id}/image`) used by the card
generation flow, so the browser never talks to Blob Storage directly.

## Azure deployment

The separate Sweden Central DEV for #194 uses
`rg-fcag-dev-swedencentral` in `bmoussaudms`, not the historical `rg-fcag-dev`.
Its isolated bootstrap and model settings are documented in
[infra/README.md](infra/README.md#dev-in-sweden-central-alongside-the-existing-dev-issue-194).
See the [migration execution record](docs/dev-sweden-central-implementation-plan.md)
for verified deployment results, acceptance limits, and rollback. Do not copy
the historical azd state or delete the mixed historical resource group.

Provision the application with Azure Developer CLI:

```bash
azd env new dev
azd env set AZURE_LOCATION eastus2
azd env set CARD_ORCHESTRATOR_ENABLE_PREREQUISITES true
azd env set CARD_ORCHESTRATOR_CREATE_REGISTRY_CONNECTION true
azd up
```

The preprovision hook initializes an unset `CARD_ORCHESTRATOR_VERSION` from
`git rev-parse HEAD` and persists it before agent packaging. An explicit or
previously stored version is preserved, including on the second provision.
For a new release or rollback, set it to the intended source commit before
packaging; never reuse an identifier for different agent code. A standalone
`azd deploy card-orchestrator` does not run this provisioning hook.

`azd up` performs the clean bootstrap in dependency order: it provisions the
shared Foundry/ACR/Container Apps resources with the public placeholder image,
deploys `card-orchestrator`, copies azd's generated
`AGENT_CARD_ORCHESTRATOR_NAME` and `AGENT_CARD_ORCHESTRATOR_VERSION` values into
the web deployment inputs together with the validated
`CARD_ORCHESTRATOR_VERSION` artifact identity, re-provisions the Container App
with that exact active agent identity and expected application version, and only
then deploys `web-nat` on port 8000. The postdeploy hook rejects missing or
malformed platform or artifact versions before changing azd state. Bicep accepts
only an all-empty bootstrap or the complete
`FOUNDRY_AGENT_NAME`/`FOUNDRY_AGENT_VERSION`/`FOUNDRY_AGENT_EXPECTED_VERSION`
triplet. The repeated provision
preserves the currently deployed web image through `CONTAINER_IMAGE`, so it
cannot replace a running application with the bootstrap image. On a clean
environment, the empty value still selects the public placeholder until the
first web deployment. The repeated provision also does not rotate an existing
managed Entra client secret; clear that azd value only as part of an explicit
credential-rotation operation.

Provisioning also exports the existing text model deployment as
`AZURE_AI_MODEL_DEPLOYMENT_NAME`; agent lifecycle hooks reject a missing model
or artifact version before publication. After agent deployment, the postdeploy
hook pins the Foundry endpoint to that exact platform version with 100% traffic
before storing the web configuration. `@latest` is only a bootstrap selector,
not an acceptable steady-state readiness configuration.

The workload-profile Container Apps environment uses the delegated `aca-infra`
subnet and a NAT Gateway with a static public IP for public-service egress.
Cosmos DB, Blob Storage, and Key Vault have public network access disabled and
use private endpoints in the `private-endpoints` subnet, with private DNS zones
linked to the VNet. NAT allowlisting is not the Cosmos connectivity path.

See `infra/README.md` for infrastructure configuration, historical NAT cutover notes, and
the manual Entra redirect verification required when the replacement Container
Apps domain changes.

For the one-time dev-only Paul Smith and Jane Smith Entra user provisioning
setup, including Graph administrator consent, PIM activation, secure password
configuration, and the manual script flow, see
[`docs/entra-user-provisioning.md`](docs/entra-user-provisioning.md). Do not
commit passwords or place them in `.env` files tracked by source control.

Application telemetry is disabled locally by default and enabled in Azure through
the existing Application Insights connection-string secret. Monitoring resources,
safe defaults, alert routing, privacy exclusions, KQL, cost controls, and rollback
are documented in [`docs/operational-monitoring.md`](docs/operational-monitoring.md).
Azure SDK GenAI tracing is experimental; deployed runtimes set
`AZURE_EXPERIMENTAL_ENABLE_GENAI_TRACING=true`, and local developers can set the
same value in their ignored `.env` only when exercising telemetry.

The hosted agent uses the `gpt-5-5` deployment and the web backend uses
`gpt-image-2` for images. In `eastus2`, they target `gpt-5.5`
(`2026-04-24`, `GlobalStandard`) and `gpt-image-2`
(`2026-04-21`, `GlobalStandard`), respectively.

Model names, versions, SKUs, and capacities are parameters in
`infra/main.bicep`. Confirm alternatives in the target region's live Azure AI
Foundry catalog before overriding them because availability and quota vary by
subscription and region.
