"""Client for Orange România through the My Orange mobile-app API (www.orange.ro).

The app logs in with an OAuth2 password grant against ``/accounts/token``
(the app's public client id/secret as Basic auth) and renews the session with
the refresh token. This route has no captcha; the web site's own login is not
used. Read-only: only GET requests after the token call.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import time
import uuid
from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout

from .parsers import _orange_is_mobile

_LOGGER = logging.getLogger(__name__)

API_BASE = "https://www.orange.ro"
URL_TOKEN = f"{API_BASE}/accounts/token"
URL_SUBSCRIBERS = f"{API_BASE}/myaccount/api/v5/subscribers"
URL_INVOICE_INFO = f"{API_BASE}/myaccount/api/v5/invoice/{{profile_id}}/{{msisdn}}/invoiceInfo"
URL_INVOICE_HISTORY = f"{API_BASE}/myaccount/api/v5/invoice/history"
URL_INVOICE_PDF = f"{API_BASE}/myaccount/api/v4/invoice/download/signed/{{reference}}"

# Public identifiers shipped in the My Orange Android app.
APP_CLIENT_ID = "07f501ee-3d7f-4eed-848c-658be314219c"
APP_CLIENT_SECRET = "cDlicFa9aaRETjgU9tDk6azeyUaBMAheQTfS"
APP_SCOPE = "oauth.userinfo.extended myaccountb2c.access openid"
APP_VERSION = "10.10.11"
USER_AGENT = "myorange_android okhttp/4.12.0"
TOKEN_MARGIN = 120
FIXED_HISTORY_TTL = 600  # one update cycle shares the fixed-line history
PDF_MAX_BYTES = 5 * 1024 * 1024


class OrangeError(Exception):
    """Communication problem (network, 5xx, unexpected reply)."""


class OrangeAuthError(OrangeError):
    """Credentials rejected — user action needed."""


class OrangeClient:
    def __init__(self, session: ClientSession, username: str, password: str) -> None:
        self._session = session
        self._username = username
        self._password = password
        self._access: str | None = None
        self._refresh: str | None = None
        self._expires_at = 0.0
        self._lock = asyncio.Lock()
        self._timeout = ClientTimeout(total=30)
        # Stable per login, like an installed app.
        self._device_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"romania_utilities/{username.lower()}"))
        self._session_id = uuid.uuid4().hex.upper()
        self._fixed_history: list[dict] | None = None
        self._fixed_history_at = 0.0

    # ── authentication ──

    async def _token(self, payload: dict[str, str]) -> None:
        basic = base64.b64encode(f"{APP_CLIENT_ID}:{APP_CLIENT_SECRET}".encode()).decode()
        headers = {
            "Accept": "application/json",
            "Authorization": f"Basic {basic}",
            "User-Agent": USER_AGENT,
            "X-App-Version": APP_VERSION,
            "X-Device-Id": self._device_id,
            "X-Device-Model": "Home Assistant",
            "X-Device-Os": "Android: 25 (7.1.2)",
        }
        try:
            async with self._session.post(
                URL_TOKEN, json=payload, headers=headers, timeout=self._timeout
            ) as resp:
                if resp.status in (400, 401, 403):
                    try:
                        body = await resp.json(content_type=None)
                    except ValueError:
                        body = {}
                    code = body.get("error") if isinstance(body, dict) else None
                    if code == "invalid_scope":
                        raise OrangeError("Orange rejected the requested scope")
                    raise OrangeAuthError(f"Login rejected (HTTP {resp.status}, {code or '-'})")
                if resp.status != 200:
                    raise OrangeError(f"Login failed (HTTP {resp.status})")
                data = await resp.json(content_type=None)
        except (TimeoutError, ClientError, ValueError) as err:
            raise OrangeError(f"Network error during login: {err}") from err
        access = data.get("access_token") if isinstance(data, dict) else None
        if not access:
            raise OrangeError("Login reply without access token")
        self._access = access
        self._refresh = data.get("refresh_token") or self._refresh
        try:
            lifetime = int(data.get("expires_in") or 3600)
        except (TypeError, ValueError):
            lifetime = 3600
        self._expires_at = time.time() + max(lifetime, 300)

    async def login(self) -> None:
        await self._token(
            {
                "grant_type": "password",
                "access_type": "offline",
                "username": self._username,
                "password": self._password,
                "scope": APP_SCOPE,
            }
        )

    async def ensure_session(self) -> None:
        async with self._lock:
            if self._access and time.time() < self._expires_at - TOKEN_MARGIN:
                return
            if self._refresh:
                try:
                    await self._token(
                        {"grant_type": "refresh_token", "refresh_token": self._refresh,
                         "scope": APP_SCOPE}
                    )
                    return
                except OrangeAuthError:
                    self._refresh = None
            await self.login()

    # ── data ──

    async def _get(self, url: str, params: dict | None = None) -> Any:
        await self.ensure_session()
        for attempt in (1, 2):
            headers = {
                "Accept": "application/json",
                "Authorization": f"Bearer {self._access}",
                "User-Agent": USER_AGENT,
                "X-App-Version": APP_VERSION,
                "X-Profile-Session-Id": self._session_id,
                "X-Tracking-Id": str(uuid.uuid4()),
            }
            try:
                async with self._session.get(
                    url, params=params, headers=headers, timeout=self._timeout
                ) as resp:
                    if resp.status in (401, 403) and attempt == 1:
                        self._expires_at = 0
                        await self.ensure_session()
                        continue
                    if resp.status in (401, 403):
                        raise OrangeAuthError(f"Access denied for {url}")
                    if resp.status in (204, 404):
                        return None
                    if resp.status != 200:
                        raise OrangeError(f"HTTP {resp.status} for {url}")
                    return await resp.json(content_type=None)
            except (TimeoutError, ClientError, ValueError) as err:
                raise OrangeError(f"Error calling {url}: {err}") from err
        return None

    async def get_subscribers(self) -> list[dict]:
        data = await self._get(URL_SUBSCRIBERS)
        items = data.get("msisdnList") if isinstance(data, dict) else None
        return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []

    async def fetch_subscriber(self, contract: dict[str, Any]) -> dict[str, Any]:
        """Raw invoice info and invoice history for one subscription."""
        raw: dict[str, Any] = {"invoice_info": None, "history": None}
        msisdn, profile_id = contract.get("msisdn") or contract["id"], contract.get("profile_id")
        if profile_id:
            raw["invoice_info"] = await self._get(
                URL_INVOICE_INFO.format(profile_id=profile_id, msisdn=msisdn)
            )
        info = raw["invoice_info"]
        data = info.get("data") if isinstance(info, dict) else None
        customer = data.get("customerNumber") if isinstance(data, dict) else None
        subscriber_id = contract.get("subscriber_id")
        if customer and subscriber_id:
            try:
                raw["history"] = await self._get(
                    URL_INVOICE_HISTORY,
                    {"customerNumber": str(customer), "subscriberId": str(subscriber_id)},
                )
            except OrangeAuthError:
                raise
            except OrangeError as err:
                _LOGGER.debug("Orange invoice history unavailable: %s", err)
        # Fibre/TV: Orange bills them on the account's fixed line, so when they
        # have no history of their own, borrow the fixed line's invoices.
        if customer and not _orange_is_mobile(msisdn) and not _history_items(raw["history"]):
            fixed = await self._fixed_line_history(str(customer))
            if fixed:
                raw["history"] = {"data": fixed, "itemCount": len(fixed), "source": "fixed_line"}
        return raw

    async def _fixed_line_history(self, customer: str) -> list[dict]:
        """Invoice history of every non-mobile post-paid line, merged and de-duplicated."""
        if (
            self._fixed_history is not None
            and time.time() - self._fixed_history_at < FIXED_HISTORY_TTL
        ):
            return self._fixed_history
        items: list[dict] = []
        seen: set[tuple] = set()
        for sub in await self.get_subscribers():
            number = str(sub.get("msisdn") or "").strip()
            sub_id = sub.get("subscriberId")
            kind = str(sub.get("subscriberType") or "").upper()
            if not number or not sub_id or _orange_is_mobile(number) or "PREPA" in kind:
                continue
            try:
                data = await self._get(
                    URL_INVOICE_HISTORY,
                    {"customerNumber": customer, "subscriberId": str(sub_id)},
                )
            except OrangeAuthError:
                raise
            except OrangeError as err:
                _LOGGER.debug("Orange history for fixed line unavailable: %s", err)
                continue
            for item in _history_items(data):
                key = (item.get("reference"), item.get("issueDate"), item.get("issuedAmount"))
                if key in seen:
                    continue
                seen.add(key)
                items.append({**item, "msisdn": item.get("msisdn") or number})
        self._fixed_history = items
        self._fixed_history_at = time.time()
        return items

    async def download_invoice(self, reference: str, customer: str) -> bytes:
        """The invoice PDF, as the My Orange site downloads it. Raises OrangeError."""
        await self.ensure_session()
        url = URL_INVOICE_PDF.format(reference=reference)
        for attempt in (1, 2):
            headers = {
                "Accept": "application/pdf,*/*",
                "Authorization": f"Bearer {self._access}",
                "User-Agent": USER_AGENT,
                "X-App-Version": APP_VERSION,
                "X-Profile-Session-Id": self._session_id,
                "X-Tracking-Id": str(uuid.uuid4()),
            }
            try:
                async with self._session.get(
                    url, params={"ocn": customer}, headers=headers, timeout=ClientTimeout(total=60)
                ) as resp:
                    if resp.status in (401, 403) and attempt == 1:
                        self._expires_at = 0
                        await self.ensure_session()
                        continue
                    if resp.status != 200:
                        raise OrangeError(f"Invoice PDF: HTTP {resp.status}")
                    data = bytearray()
                    async for chunk in resp.content.iter_chunked(64 * 1024):
                        data.extend(chunk)
                        if len(data) > PDF_MAX_BYTES:
                            raise OrangeError("Invoice PDF larger than expected")
                    body = bytes(data)
                    if not body.startswith(b"%PDF"):
                        kind = resp.headers.get("Content-Type", "?")
                        raise OrangeError(f"Invoice PDF: unexpected reply ({kind})")
                    return body
            except (TimeoutError, ClientError) as err:
                raise OrangeError(f"Invoice PDF download failed: {err}") from err
        raise OrangeError("Invoice PDF: access denied")


def _history_items(data: Any) -> list[dict]:
    items = data.get("data") if isinstance(data, dict) else None
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []
