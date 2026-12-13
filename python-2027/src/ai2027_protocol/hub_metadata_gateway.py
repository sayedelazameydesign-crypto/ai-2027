"""Fixed-host anonymous GET-only Hub metadata adapter; no live transport by default."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

import httpx

from .hub_intelligence import (
    DiscoveredHubModel,
    HubModelCandidate,
    candidate_from_hub_json,
    validate_hub_repository,
)

MAX_HUB_METADATA_BYTES = 256 * 1024
_PIN = re.compile(r"[0-9a-f]{40}\Z")


class HubMetadataError(ValueError):
    """Safe error code without response body, tokens or external instructions."""


class HubMetadataGateway:
    """Metadata only; the caller must explicitly supply a separately authorized transport.

    The default cannot connect. No auth environment, HF token, cookies, SDK,
    inference, MCP tool calls, repo writes, Jobs, Spaces, file downloads or paging.
    Injecting a transport is not evidence of free access or permission to execute.
    """

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        """Leave outbound access disabled unless a trusted caller injects a transport."""
        self._transport = transport

    async def _get(self, path: str, params: dict[str, str] | None = None) -> tuple[Any, bytes]:
        if self._transport is None:
            raise HubMetadataError("HF_METADATA_TRANSPORT_NOT_AUTHORIZED")
        try:
            async with httpx.AsyncClient(
                transport=self._transport,
                trust_env=False,
                timeout=10.0,
                follow_redirects=False,
                headers={"Accept": "application/json"},
            ) as client:
                async with client.stream(
                    "GET", "https://huggingface.co" + path, params=params
                ) as r:
                    if r.status_code != 200:
                        raise HubMetadataError(f"HF_METADATA_HTTP_{r.status_code}")
                    if (
                        r.headers.get("content-type", "").split(";")[0].strip()
                        != "application/json"
                    ):
                        raise HubMetadataError("HF_METADATA_CONTENT_TYPE")
                    body = bytearray()
                    async for chunk in r.aiter_bytes():
                        if len(body) + len(chunk) > MAX_HUB_METADATA_BYTES:
                            raise HubMetadataError("HF_METADATA_SIZE_LIMIT")
                        body.extend(chunk)
            data = bytes(body)
            return json.loads(data), data
        except httpx.HTTPError:
            raise HubMetadataError("HF_METADATA_NETWORK_ERROR") from None
        except (json.JSONDecodeError, UnicodeError):
            raise HubMetadataError("HF_METADATA_INVALID_JSON") from None

    async def search_models(self, query: str, *, limit: int = 5) -> tuple[DiscoveredHubModel, ...]:
        """Discover bounded public references only; results are not admitted models."""
        if (
            not isinstance(query, str)
            or not 1 <= len(query.strip()) <= 96
            or any(ord(c) < 32 for c in query)
            or type(limit) is not int
            or not 1 <= limit <= 20
        ):
            raise HubMetadataError("HF_METADATA_INVALID_SEARCH")
        payload, _ = await self._get("/api/models", {"search": query.strip(), "limit": str(limit)})
        if not isinstance(payload, list) or len(payload) > limit:
            raise HubMetadataError("HF_METADATA_INVALID_SEARCH_RESPONSE")
        try:
            result = tuple(
                DiscoveredHubModel(repository_id=item["id"], reported_revision=item.get("sha"))
                for item in payload
            )
            if len({item.repository_id for item in result}) != len(result):
                raise ValueError("Duplicate discovery result.")
            return result
        except (ValueError, KeyError, TypeError, AttributeError):
            raise HubMetadataError("HF_METADATA_INVALID_SEARCH_RESPONSE") from None

    async def inspect_model(self, repository_id: str, revision: str) -> HubModelCandidate:
        """Fetch a single full-commit-pinned public model's metadata, never its files."""
        validate_hub_repository(repository_id)
        if not isinstance(revision, str) or not _PIN.fullmatch(revision):
            raise HubMetadataError("HF_METADATA_FULL_REVISION_REQUIRED")
        payload, body = await self._get(f"/api/models/{repository_id}/revision/{revision}")
        if not isinstance(payload, dict):
            raise HubMetadataError("HF_METADATA_INVALID_MODEL_RESPONSE")
        try:
            return candidate_from_hub_json(
                payload,
                repository_id=repository_id,
                revision=revision,
                response_bytes=body,
                observed_at=datetime.now(UTC),
            )
        except (ValueError, KeyError, TypeError, AttributeError):
            raise HubMetadataError("HF_METADATA_INVALID_MODEL_RESPONSE") from None
