"""Stateless, exact-version Responses transport for standard Prompt Agents."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

import httpx
from azure.core.exceptions import AzureError, ClientAuthenticationError
from opentelemetry.instrumentation.utils import suppress_instrumentation

from app.foundry_agent_client import _contains_refusal, _normalize_project_endpoint

MAX_BYTES = 65_536
FailureCode = Literal[
    "authorization_failed",
    "unavailable",
    "invalid_response",
    "version_unverified",
    "refused",
    "timeout",
]


class PromptInvocationError(Exception):
    def __init__(self, code: FailureCode) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class PromptAgentVersion:
    name: str
    version: str

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", self.name):
            raise ValueError("Invalid Prompt Agent name.")
        if self.version.lower() == "latest" or not re.fullmatch(
            r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}", self.version
        ):
            raise ValueError("An exact Prompt Agent version is required.")

    def reference(self) -> dict[str, str]:
        return {"type": "agent_reference", "name": self.name, "version": self.version}


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field.")
        result[key] = value
    return result


class FoundryPromptClient:
    def __init__(
        self,
        project_endpoint: str | None,
        client: httpx.AsyncClient,
        get_token: Callable[[], Awaitable[str]],
    ) -> None:
        self._endpoint = _normalize_project_endpoint(project_endpoint)
        self._client = client
        self._get_token = get_token

    async def invoke(
        self,
        agent: PromptAgentVersion,
        input_text: str,
        *,
        timeout_seconds: float,
        before_dispatch: Callable[[], Awaitable[None]],
        tool_choice: Literal["none", "required"] = "none",
        max_output_tokens: int = 2200,
    ) -> dict[str, Any]:
        reference = agent.reference()
        payload: dict[str, Any] = {
            "agent_reference": reference,
            "input": [{"role": "user", "content": [{"type": "input_text", "text": input_text}]}],
            "store": False,
            "stream": False,
            "tool_choice": tool_choice,
            "max_output_tokens": max_output_tokens,
        }
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
        if len(encoded) > MAX_BYTES:
            raise ValueError("Prompt Agent request exceeds size limit.")
        body = await self._request(
            "POST",
            f"{self._endpoint}openai/v1/responses",
            timeout_seconds,
            content=encoded,
            before_dispatch=before_dispatch,
        )
        incomplete = body.get("incomplete_details")
        if (
            _contains_refusal(body)
            or _policy_error(body)
            or (isinstance(incomplete, dict) and incomplete.get("reason") == "content_filter")
        ):
            raise PromptInvocationError("refused")
        if body.get("status") != "completed" or body.get("error"):
            raise PromptInvocationError("invalid_response")
        reported = body.get("agent_reference")
        if not isinstance(reported, dict) or any(
            reported.get(field) != value for field, value in reference.items()
        ):
            raise PromptInvocationError("version_unverified")
        return body

    async def check_version(
        self,
        agent: PromptAgentVersion,
        timeout_seconds: float,
        *,
        expected: dict[str, Any] | None = None,
    ) -> None:
        body = await self._request(
            "GET",
            f"{self._endpoint}agents/{agent.name}/versions/{agent.version}?api-version=v1",
            timeout_seconds,
        )
        definition = body.get("definition")
        if (
            body.get("name") != agent.name
            or body.get("version") != agent.version
            or not isinstance(definition, dict)
            or definition.get("kind") != "prompt"
            or definition.get("harness") is not None
            or (
                expected is not None
                and any(
                    json.dumps(definition.get(key, [] if key == "tools" else None), sort_keys=True)
                    != json.dumps(value, sort_keys=True)
                    for key, value in expected.items()
                )
            )
        ):
            raise PromptInvocationError("version_unverified")

    async def _request(
        self,
        method: str,
        url: str,
        timeout_seconds: float,
        *,
        content: bytes | None = None,
        before_dispatch: Callable[[], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        try:
            with suppress_instrumentation():
                return await self._exchange(method, url, timeout_seconds, content, before_dispatch)
        except (TimeoutError, httpx.TimeoutException):
            raise PromptInvocationError("timeout") from None
        except httpx.HTTPError:
            raise PromptInvocationError("unavailable") from None

    async def _exchange(
        self,
        method: str,
        url: str,
        timeout_seconds: float,
        content: bytes | None,
        before_dispatch: Callable[[], Awaitable[None]] | None,
    ) -> dict[str, Any]:
        async with asyncio.timeout(timeout_seconds):
            try:
                token = await self._get_token()
            except ClientAuthenticationError:
                raise PromptInvocationError("authorization_failed") from None
            except AzureError:
                raise PromptInvocationError("unavailable") from None
            if not token:
                raise PromptInvocationError("authorization_failed")
            if before_dispatch is not None:
                await before_dispatch()
            headers = {
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "Accept-Encoding": "identity",
            }
            if content is not None:
                headers["Content-Type"] = "application/json"
            async with self._client.stream(
                method, url, headers=headers, content=content, follow_redirects=False
            ) as response:
                if response.status_code in {401, 403}:
                    raise PromptInvocationError("authorization_failed")
                if response.status_code not in {200, 400, 422}:
                    raise PromptInvocationError("unavailable")
                if response.headers.get("content-encoding", "identity") != "identity":
                    raise PromptInvocationError("invalid_response")
                raw = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=8192):
                    if len(raw) + len(chunk) > MAX_BYTES:
                        raise PromptInvocationError("invalid_response")
                    raw.extend(chunk)
                try:
                    body = json.loads(raw, object_pairs_hook=_unique_object)
                except (ValueError, RecursionError):
                    raise PromptInvocationError("invalid_response") from None
                if not isinstance(body, dict):
                    raise PromptInvocationError("invalid_response")
                if response.status_code != 200:
                    code = "refused" if method == "POST" and _policy_error(body) else "unavailable"
                    raise PromptInvocationError(code)
                return body


def _policy_error(body: dict[str, Any]) -> bool:
    error = body.get("error")
    return isinstance(error, dict) and error.get("code") in (
        "content_filter",
        "ResponsibleAIPolicyViolation",
    )
