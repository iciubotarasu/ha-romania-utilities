"""Client for Vodafone România through the My Vodafone web API (authprime.vodafone.ro).

Vodafone's login is a browser flow (SMS code, bot protection), so Home
Assistant never logs in itself. The user signs in on vodafone.ro and pastes the
website's session (access + refresh token) once; from then on this client
renews it with ``dxl-aws-sso/refresh``, which needs no cookies or captcha.
Old refresh tokens keep working after a renewal, so the website and Home
Assistant can each keep their own copy.

Bills are scoped to the customer code the session has selected (``banId`` is
ignored), so each code is selected first: that returns a short-lived token for
it, used only for that code's bills; the main session is left as it is.
Nothing is changed on the account.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout

_LOGGER = logging.getLogger(__name__)

API_BASE = "https://authprime.vodafone.ro"
URL_REFRESH = f"{API_BASE}/dxl-aws-sso/refresh/shopcbuweb"
URL_ROLES = f"{API_BASE}/dxl-identity-selector/contact-roles"
URL_USERINFO = f"{API_BASE}/dxl-shop-cbu-customer/userinfo"
URL_BILLS = f"{API_BASE}/dxl-ebill/api/customerBill"
URL_SUBSCRIBERS = f"{API_BASE}/dxl-identity-selector/v2/bans/subscribers"
URL_SELECT = f"{API_BASE}/dxl-aws-sso/api/identity/selectedidentity/shopcbuweb"

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0 Safari/537.36 HomeAssistant-RomaniaUtilities"
)
# Renew at least this often; the keep-alive also uses it.
REFRESH_EVERY = 30 * 60


class VodafoneError(Exception):
    """Communication problem (network, 5xx, unexpected reply)."""


class VodafoneAuthError(VodafoneError):
    """The saved session was rejected — the user must paste a new one."""


class VodafoneClient:
    def __init__(self, session: ClientSession, tokens: dict[str, Any]) -> None:
        self._session = session
        self._access: str | None = tokens.get("access_token")
        self._refresh: str | None = tokens.get("refresh_token")
        self._refreshed_at = float(tokens.get("refreshed_at") or 0)
        self._lock = asyncio.Lock()
        self._timeout = ClientTimeout(total=30)

    @property
    def tokens(self) -> dict[str, Any]:
        return {
            "access_token": self._access,
            "refresh_token": self._refresh,
            "refreshed_at": self._refreshed_at,
        }

    @property
    def seconds_since_refresh(self) -> float:
        return time.time() - self._refreshed_at

    def _headers(self, auth: bool = True, token: str | None = None) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
            "Origin": "https://www.vodafone.ro",
            "Referer": "https://www.vodafone.ro/",
            "vf-trace-transaction-id": str(uuid.uuid4()),
        }
        if auth and (token or self._access):
            headers["Authorization"] = f"Bearer {token or self._access}"
        return headers

    # ── session ──

    async def refresh(self) -> None:
        """Swap the current pair for a new one (both tokens rotate)."""
        async with self._lock:
            await self._refresh_locked()

    async def _refresh_locked(self) -> None:
        if not self._refresh:
            raise VodafoneAuthError("No saved Vodafone session")
        try:
            async with self._session.post(
                URL_REFRESH,
                json={"accessToken": self._access or "", "refreshToken": self._refresh},
                headers={**self._headers(auth=False), "Content-Type": "application/json"},
                timeout=self._timeout,
            ) as resp:
                if resp.status in (400, 401, 403):
                    raise VodafoneAuthError(f"Session renewal rejected (HTTP {resp.status})")
                if resp.status != 200:
                    raise VodafoneError(f"Session renewal failed (HTTP {resp.status})")
                data = await resp.json(content_type=None)
        except (TimeoutError, ClientError, ValueError) as err:
            raise VodafoneError(f"Network error renewing the session: {err}") from err
        access = data.get("accessToken") if isinstance(data, dict) else None
        refresh = data.get("refreshToken") if isinstance(data, dict) else None
        if not access:
            raise VodafoneError("Session renewal reply without access token")
        self._access = access
        self._refresh = refresh or self._refresh
        self._refreshed_at = time.time()

    async def ensure_fresh(self, max_age: float = REFRESH_EVERY) -> bool:
        """Renew when the last renewal is older than ``max_age``. True if renewed."""
        async with self._lock:
            if self._access and time.time() - self._refreshed_at < max_age:
                return False
            await self._refresh_locked()
            return True

    # ── data ──

    async def _get(self, url: str, params: dict | None = None, token: str | None = None) -> Any:
        return await self._request("GET", url, params=params, token=token)

    async def _request(
        self,
        method: str,
        url: str,
        params: dict | None = None,
        body: Any = None,
        token: str | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> Any:
        await self.ensure_fresh()
        for attempt in (1, 2):
            headers = {**self._headers(token=token), **(extra_headers or {})}
            if body is not None:
                headers["Content-Type"] = "application/json"
            try:
                async with self._session.request(
                    method, url, params=params, json=body, headers=headers, timeout=self._timeout
                ) as resp:
                    if resp.status in (401, 403) and attempt == 1 and token is None:
                        await self.refresh()
                        continue
                    if resp.status in (401, 403) and token is not None:
                        # A customer-code token, not the saved session: retry next update.
                        raise VodafoneError(f"Customer-code token refused for {url}")
                    if resp.status in (401, 403):
                        raise VodafoneAuthError(f"Access denied for {url}")
                    if resp.status in (204, 404):
                        return None
                    if resp.status != 200:
                        raise VodafoneError(f"HTTP {resp.status} for {url}")
                    return await resp.json(content_type=None)
            except (TimeoutError, ClientError, ValueError) as err:
                raise VodafoneError(f"Error calling {url}: {err}") from err
        return None

    async def get_roles(self) -> list[dict]:
        data = await self._get(URL_ROLES, {"skipCache": "true"})
        return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []

    async def get_account_name(self) -> str | None:
        """The login's e-mail (or user name), used to name the entry."""
        try:
            data = await self._get(URL_USERINFO)
        except VodafoneAuthError:
            raise
        except VodafoneError as err:
            _LOGGER.debug("Vodafone userinfo unavailable: %s", err)
            return None
        if not isinstance(data, dict):
            return None
        for key in ("vfSsoEmail", "preferred_username", "username", "email"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    async def _ban_token(self, code: str, roles: list[dict]) -> str | None:
        """Select a customer code; returns an access token scoped to it."""
        role = next(
            (
                r for r in roles
                if str((r.get("ban") or {}).get("crmBanFaId") or "") == code
                and str(r.get("entityClass") or "").upper() == "BAN"
            ),
            None,
        )
        if role is None:
            _LOGGER.warning("Vodafone customer code %s is no longer on this login", code[-3:])
            return None
        subs = await self._request(
            "POST", URL_SUBSCRIBERS, body=role, extra_headers={"x-page-limit": "20"}
        )
        content = subs.get("content") if isinstance(subs, dict) else None
        if not isinstance(content, list) or not content or not isinstance(content[0], dict):
            return None
        selected = await self._request("POST", URL_SELECT, body=content[0])
        payload = selected.get("payload") if isinstance(selected, dict) else None
        tokens = payload.get("tokens") if isinstance(payload, dict) else None
        token = tokens.get("accessToken") if isinstance(tokens, dict) else None
        return token if isinstance(token, str) and token else None

    async def fetch_ban(
        self, contract: dict[str, Any], roles: list[dict] | None = None
    ) -> dict[str, Any]:
        """Raw bills (newest six) of one customer code."""
        code = str(contract["id"])
        if roles is None:
            roles = await self.get_roles()
        token = await self._ban_token(code, roles)
        if token is None:
            raise VodafoneError("Could not select the customer code")
        bills = await self._get(URL_BILLS, {"banId": code}, token=token)
        return {"bills": bills}
