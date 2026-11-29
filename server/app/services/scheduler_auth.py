"""Checking the Google-signed identity token on /tasks/* requests (backend guide, section 6).

Cloud Tasks and Cloud Scheduler both sign their calls with the scheduler service account. The token
says who signed it (email) and who it's for (audience, this service's URL); both must match.
"""

import asyncio
from collections.abc import Mapping
from typing import Protocol, cast

import cachecontrol  # pyright: ignore[reportMissingTypeStubs]
import requests
from google.auth.transport.requests import Request
from google.oauth2 import id_token


class TokenVerifier(Protocol):
    async def verify(self, token: str, audience: str) -> Mapping[str, object]:
        """The token's claims. Raises ValueError for a bad, expired or wrongly addressed token."""
        ...


class GoogleTokenVerifier:
    def __init__(self) -> None:
        # Google's signing keys are fetched once and cached for as long as Google says, not per call.
        session = cachecontrol.CacheControl(requests.Session())
        self._request = Request(session=session)

    async def verify(self, token: str, audience: str) -> Mapping[str, object]:
        # Fetching keys blocks, so it runs in a worker thread (backend guide, section 3).
        claims = await asyncio.to_thread(id_token.verify_oauth2_token, token, self._request, audience)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        return cast(Mapping[str, object], claims)


def is_scheduler(claims: Mapping[str, object], service_account: str) -> bool:
    return claims.get("email") == service_account and claims.get("email_verified") is True
