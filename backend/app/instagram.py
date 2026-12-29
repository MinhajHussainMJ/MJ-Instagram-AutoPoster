from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx


@dataclass(frozen=True)
class InstagramAccount:
    instagram_user_id: str
    username: str
    page_id: str
    access_token: str
    expires_at: datetime | None


class InstagramError(Exception):
    def __init__(self, message: str, retryable: bool = False, ambiguous: bool = False):
        super().__init__(message)
        self.retryable = retryable
        self.ambiguous = ambiguous


class MetaGraphClient:
    required_scopes = (
        "pages_show_list",
        "pages_read_engagement",
        "instagram_basic",
        "instagram_content_publish",
    )

    def __init__(self, app_id: str, app_secret: str, api_version: str = "v22.0") -> None:
        self.app_id = app_id
        self.app_secret = app_secret
        self.api_version = api_version
        self.graph_url = f"https://graph.facebook.com/{api_version}"

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.request(method, url, params=params, data=data)
        except httpx.TimeoutException as error:
            raise InstagramError(
                "Meta request timed out.",
                retryable=True,
            ) from error
        except httpx.RequestError as error:
            raise InstagramError("Meta is temporarily unreachable.", retryable=True) from error

        try:
            body = response.json()
        except ValueError as error:
            raise InstagramError("Meta returned an unreadable response.", retryable=response.status_code >= 500) from error
        if response.is_error or "error" in body:
            details = body.get("error", {})
            message = str(details.get("message", "Meta Graph API request failed"))
            transient = bool(details.get("is_transient")) or response.status_code in (429, 500, 502, 503, 504)
            raise InstagramError(message, retryable=transient)
        return body

    async def exchange_code(self, code: str, redirect_uri: str) -> tuple[str, int]:
        body = await self._request(
            "GET",
            f"{self.graph_url}/oauth/access_token",
            params={
                "client_id": self.app_id,
                "client_secret": self.app_secret,
                "redirect_uri": redirect_uri,
                "code": code,
            },
        )
        return body["access_token"], int(body.get("expires_in", 0))

    async def exchange_long_lived_token(self, access_token: str) -> tuple[str, int]:
        body = await self._request(
            "GET",
            f"{self.graph_url}/oauth/access_token",
            params={
                "grant_type": "fb_exchange_token",
                "client_id": self.app_id,
                "client_secret": self.app_secret,
                "fb_exchange_token": access_token,
            },
        )
        return body["access_token"], int(body.get("expires_in", 0))

    async def discover_business_account(
        self, access_token: str, expires_in: int
    ) -> InstagramAccount:
        body = await self._request(
            "GET",
            f"{self.graph_url}/me/accounts",
            params={
                "fields": "id,name,access_token,instagram_business_account{id,username}",
                "access_token": access_token,
            },
        )
        for page in body.get("data", []):
            instagram = page.get("instagram_business_account")
            page_token = page.get("access_token")
            if instagram and page_token:
                expiry = datetime.now(timezone.utc) + timedelta(seconds=expires_in) if expires_in else None
                return InstagramAccount(
                    instagram_user_id=str(instagram["id"]),
                    username=instagram.get("username", "Instagram account"),
                    page_id=str(page["id"]),
                    access_token=page_token,
                    expires_at=expiry,
                )
        raise InstagramError(
            "No Instagram Business account linked to an accessible Facebook Page was found."
        )

    async def publish(self, account: InstagramAccount, image_url: str, caption: str) -> dict[str, str]:
        container = await self._request(
            "POST",
            f"{self.graph_url}/{account.instagram_user_id}/media",
            data={
                "image_url": image_url,
                "caption": caption,
                "access_token": account.access_token,
            },
        )
        container_id = str(container["id"])

        for _ in range(12):
            status = await self._request(
                "GET",
                f"{self.graph_url}/{container_id}",
                params={
                    "fields": "status_code,status",
                    "access_token": account.access_token,
                },
            )
            state = status.get("status_code")
            if state == "FINISHED":
                break
            if state in ("ERROR", "EXPIRED"):
                raise InstagramError(str(status.get("status", "Media container failed")))
            await asyncio.sleep(2)
        else:
            raise InstagramError("Media container did not finish processing in time.", retryable=True)

        try:
            published = await self._request(
                "POST",
                f"{self.graph_url}/{account.instagram_user_id}/media_publish",
                data={"creation_id": container_id, "access_token": account.access_token},
            )
        except InstagramError as error:
            if error.ambiguous or not error.retryable:
                raise
            raise InstagramError(str(error), error.retryable, ambiguous=True) from error

        media_id = str(published["id"])
        try:
            verified = await self._request(
                "GET",
                f"{self.graph_url}/{media_id}",
                params={
                    "fields": "id,permalink,timestamp",
                    "access_token": account.access_token,
                },
            )
        except InstagramError as error:
            raise InstagramError(str(error), retryable=False, ambiguous=True) from error
        return {
            "media_id": media_id,
            "permalink": str(verified.get("permalink", "")),
            "timestamp": str(verified.get("timestamp", "")),
        }