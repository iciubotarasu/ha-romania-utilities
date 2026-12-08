"""Data update coordinator: one per config entry (one provider login)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from aiohttp import CookieJar
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CoreState, Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import (
    async_create_clientsession,
    async_get_clientsession,
)
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_CONTRACTS,
    CONF_MFA_REQUIRED,
    CONF_PROVIDER,
    CONF_TOKENS,
    DOMAIN,
    EVENT_AUTH_FAILED,
    PROVIDER_EBLOC,
    PROVIDER_EON,
    PROVIDER_ORANGE,
    PROVIDER_VODAFONE,
    UPDATE_INTERVAL,
)
from .ebloc_api import EblocAuthError, EblocClient, EblocError
from .eon_api import REFRESH_MARGIN, EonAuthError, EonClient, EonError
from .hidro_api import HidroAuthError, HidroClient, HidroError
from .invoice_pdf import pdf_text
from .orange_api import OrangeAuthError, OrangeClient, OrangeError
from .parsers import (
    ACCOUNT_KEYS,
    orange_account_contract,
    orange_customer,
    orange_invoice_refs,
    orange_invoice_values,
    orange_service,
    parse_ebloc_apartment,
    parse_eon_contract,
    parse_hidro_account,
    parse_orange_invoice_text,
    parse_orange_subscriber,
    parse_vodafone_bills,
)
from .water_statistics import async_update_water_statistics
from .vodafone_api import REFRESH_EVERY, VodafoneAuthError, VodafoneClient, VodafoneError

_LOGGER = logging.getLogger(__name__)

KEEPALIVE_INTERVAL = timedelta(minutes=5)
KEEPALIVE_MARGIN = REFRESH_MARGIN  # renew when under 15 minutes are left


class UtilitiesCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Fetches every selected contract of one provider account."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.title}",
            update_interval=UPDATE_INTERVAL,
        )
        self.provider: str = entry.data[CONF_PROVIDER]
        session = async_get_clientsession(hass)
        if self.provider == PROVIDER_EON:
            # Own cookie jar: renewing the session needs E·ON's cookies, which are
            # saved with the tokens so a restart can still renew it.
            self.client: EonClient | HidroClient | EblocClient | OrangeClient | VodafoneClient = EonClient(
                async_create_clientsession(hass, cookie_jar=CookieJar()),
                entry.data[CONF_USERNAME],
                entry.data[CONF_PASSWORD],
                entry.data.get(CONF_TOKENS),
            )
        elif self.provider == PROVIDER_EBLOC:
            # e-bloc keeps a PHP session cookie, so it needs a private cookie jar.
            self.client = EblocClient(
                async_create_clientsession(hass, cookie_jar=CookieJar()),
                entry.data[CONF_USERNAME],
                entry.data[CONF_PASSWORD],
            )
        elif self.provider == PROVIDER_VODAFONE:
            # No password: the session pasted from vodafone.ro is renewed here.
            self.client = VodafoneClient(session, entry.data.get(CONF_TOKENS) or {})
        elif self.provider == PROVIDER_ORANGE:
            self.client = OrangeClient(
                session, entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD]
            )
        else:
            self.client = HidroClient(
                session, entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD]
            )
        self.contracts: list[dict[str, Any]] = entry.data.get(CONF_CONTRACTS, [])
        self.raw: dict[str, Any] = {}
        # Orange: parsed invoice PDFs by reference, kept in memory only (an
        # invoice never changes once issued, so each one is downloaded once).
        self._invoices: dict[str, dict[str, Any]] = {}
        self._invoice_download_running = False
        self._invoice_failures: dict[str, str] = {}
        # Set on the first rejected login. From then on nothing contacts the
        # provider again (no repeated logins with a rejected password) until the
        # user re-authenticates, which reloads the entry with a new coordinator.
        self.auth_failed = False
        self._keepalive_unsub: Callable[[], None] | None = None
        self._stop_listener: Callable[[], None] | None = None

    def _auth_failure(self, err: Exception) -> None:
        """Handle a rejected login exactly once: event, re-auth, stop keep-alive."""
        if self.auth_failed:
            return
        self.auth_failed = True
        self.async_stop_keepalive()
        _LOGGER.warning("%s rejected the saved login: %s", self.config_entry.title, err)
        self.hass.bus.async_fire(
            EVENT_AUTH_FAILED,
            {
                "entry_id": self.config_entry.entry_id,
                "provider": self.provider,
                "title": self.config_entry.title,
                "reason": str(err),
            },
        )

    @callback
    def async_start_keepalive(self) -> Callable[[], None]:
        """E·ON and Vodafone: renew the session regularly. Returns the stop callback.

        It stops when Home Assistant shuts down: a renewal that finishes after
        the final state write would leave the old, already replaced session on
        disk, and the next start would find it rejected.
        """
        self._keepalive_unsub = async_track_time_interval(
            self.hass, self.async_keepalive, KEEPALIVE_INTERVAL
        )
        self._stop_listener = self.hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, self._async_on_stop
        )

        @callback
        def _stop() -> None:
            self.async_stop_keepalive()
            if self._stop_listener is not None:
                self._stop_listener()
                self._stop_listener = None

        return _stop

    @callback
    def _async_on_stop(self, _event: Event) -> None:
        self._stop_listener = None  # a once-listener removes itself
        self.async_stop_keepalive()

    @callback
    def async_stop_keepalive(self) -> None:
        if self._keepalive_unsub is not None:
            self._keepalive_unsub()
            self._keepalive_unsub = None

    async def _async_update_data(self) -> dict[str, Any]:
        today = dt_util.now().date()
        if self.auth_failed:
            raise ConfigEntryAuthFailed("Waiting for re-authentication")
        try:
            if self.provider == PROVIDER_EON:
                data = await self._update_eon(today)
            elif self.provider == PROVIDER_EBLOC:
                data = await self._update_ebloc(today)
            elif self.provider == PROVIDER_ORANGE:
                data = await self._update_orange(today)
            elif self.provider == PROVIDER_VODAFONE:
                data = await self._update_vodafone(today)
            else:
                data = await self._update_hidro(today)
        except (
            EonAuthError, HidroAuthError, EblocAuthError, OrangeAuthError, VodafoneAuthError
        ) as err:
            self._auth_failure(err)
            raise ConfigEntryAuthFailed(str(err)) from err
        except (EonError, HidroError, EblocError, OrangeError, VodafoneError) as err:
            raise UpdateFailed(str(err)) from err
        return data

    async def _update_eon(self, today: Any) -> dict[str, Any]:
        client: EonClient = self.client  # type: ignore[assignment]
        allow_login = not self.config_entry.data.get(CONF_MFA_REQUIRED, False)
        data: dict[str, Any] = {}
        for contract in self.contracts:
            raw = await client.fetch_contract(contract["id"], allow_login)
            self.raw[contract["id"]] = raw
            data[contract["id"]] = parse_eon_contract(raw, today)
        self._persist_tokens(client.tokens)
        return data

    async def _update_hidro(self, today: Any) -> dict[str, Any]:
        client: HidroClient = self.client  # type: ignore[assignment]
        data: dict[str, Any] = {}
        for contract in self.contracts:
            raw = await client.fetch_account(contract)
            self.raw[contract["id"]] = raw
            data[contract["id"]] = parse_hidro_account(raw, today)
        return data

    async def _update_ebloc(self, today: Any) -> dict[str, Any]:
        client: EblocClient = self.client  # type: ignore[assignment]
        data: dict[str, Any] = {}
        for contract in self.contracts:
            raw = await client.fetch_apartment(contract["asoc"], contract["id_ap"])
            self.raw[contract["id"]] = raw
            data[contract["id"]] = parse_ebloc_apartment(raw, today)
            try:
                raw["water_statistics"] = await async_update_water_statistics(
                    self.hass, client, contract, raw
                )
            except EblocAuthError:
                raise
            except Exception as err:  # noqa: BLE001 - statistics must not break the update
                _LOGGER.warning("e-bloc water statistics not updated: %s", err)
                raw["water_statistics"] = {"error": str(err)}
        return data

    async def _update_orange(self, today: Any) -> dict[str, Any]:
        client: OrangeClient = self.client  # type: ignore[assignment]
        data: dict[str, Any] = {}
        for contract in self.contracts:
            raw = await client.fetch_subscriber(contract)
            self.raw[contract["id"]] = raw
            data[contract["id"]] = parse_orange_subscriber(raw, contract["id"], today)
        missing = await self._orange_invoice_details(data)
        if missing and self.data is None:
            # At setup the PDFs are fetched in the background so Home Assistant
            # starts fast; a refresh picks the parsed invoices up once they are in.
            if not self._invoice_download_running:
                self._invoice_download_running = True
                self.config_entry.async_create_background_task(
                    self.hass, self._download_invoices(client, missing), "orange invoice PDFs"
                )
        elif missing:
            # Later updates read a new invoice before publishing it, so the
            # sensors (and notifications) never show it without its details.
            failed: dict[str, str] = {}
            for reference, customer in missing.items():
                await self._orange_invoice(client, reference, customer, failed)
            self._invoice_failures = failed
            if failed:
                _LOGGER.debug("Orange invoice PDFs not read: %s", failed)
            await self._orange_invoice_details(data)
        return data

    async def _download_invoices(self, client: OrangeClient, missing: dict[str, str]) -> None:
        failed: dict[str, str] = {}
        added = False
        try:
            for reference, customer in missing.items():
                if await self._orange_invoice(client, reference, customer, failed):
                    added = True
        except OrangeAuthError as err:
            _LOGGER.debug("Orange invoice PDFs: login rejected: %s", err)
        finally:
            self._invoice_download_running = False
        self._invoice_failures = failed
        if failed:
            _LOGGER.debug("Orange invoice PDFs not read: %s", failed)
        if added:
            await self.async_request_refresh()

    async def _orange_invoice(
        self, client: OrangeClient, reference: str | None, customer: str, failed: dict[str, str]
    ) -> dict[str, Any] | None:
        if not reference:
            return None
        if reference in self._invoices:
            return self._invoices[reference]
        if reference in failed:
            return None
        try:
            body = await client.download_invoice(reference, customer)
            parsed = parse_orange_invoice_text(
                await self.hass.async_add_executor_job(pdf_text, body)
            )
        except OrangeAuthError:
            raise
        except OrangeError as err:
            failed[reference] = str(err)
            return None
        except Exception as err:  # noqa: BLE001 - a broken PDF must not stop the update
            failed[reference] = f"unreadable PDF: {err}"
            return None
        if not parsed.get("items"):
            failed[reference] = "no line items found in the PDF"
            return None
        self._invoices[reference] = parsed
        return parsed

    async def _orange_invoice_details(self, data: dict[str, Any]) -> dict[str, str]:
        """Line items, discounts, account summary and consumption from the parsed PDFs.

        Uses the invoices already parsed; returns the ones still to download
        (reference -> customer number). Failed downloads are retried on the
        next scheduled update.
        """
        failed = self._invoice_failures
        missing: dict[str, str] = {}
        used: set[str] = set()
        account: dict[str, Any] = {}
        for contract in self.contracts:
            cid = contract["id"]
            raw = self.raw.get(cid) or {}
            customer = orange_customer(raw)
            current_ref, previous_ref = orange_invoice_refs(raw, contract.get("msisdn") or cid)
            if not customer or not current_ref:
                continue
            used.update(r for r in (current_ref, previous_ref) if r)
            for ref in (current_ref, previous_ref):
                if ref and ref not in self._invoices:
                    missing[ref] = customer
            current = self._invoices.get(current_ref)
            previous = self._invoices.get(previous_ref) if previous_ref else None
            service = orange_service(contract)
            values = orange_invoice_values(current, previous, service)
            raw["invoice_pdf"] = {
                "reference": current_ref,
                "status": "ok" if current else failed.get(current_ref, "downloading"),
                "previous_status": (
                    "ok" if previous else failed.get(previous_ref or "", "downloading")
                ),
            }
            if not values:
                continue
            # The account summary is printed once; it goes on one subscription.
            for key in ACCOUNT_KEYS:
                if key in values:
                    account[key] = values.pop(key)
            if service and values.get("service_amount") is not None:
                data[cid]["last_invoice_amount"] = values["service_amount"]
            values.pop("service_amount", None)
            data[cid].update(values)
        owner = orange_account_contract(self.contracts)
        if account and owner in data:
            data[owner].update(account)
        # Forget invoices that are no longer the newest or the previous one.
        for reference in [r for r in self._invoices if r not in used]:
            del self._invoices[reference]
        return missing

    async def _update_vodafone(self, today: Any) -> dict[str, Any]:
        client: VodafoneClient = self.client  # type: ignore[assignment]
        data: dict[str, Any] = {}
        roles = await client.get_roles()
        for contract in self.contracts:
            raw = await client.fetch_ban(contract, roles)
            self.raw[contract["id"]] = raw
            data[contract["id"]] = parse_vodafone_bills(raw, today)
        self._persist_tokens(client.tokens)
        return data

    def _persist_tokens(self, tokens: dict[str, Any]) -> None:
        """Keep the latest session so restarts don't need a new (2FA) login."""
        if tokens.get("access_token") and tokens != self.config_entry.data.get(CONF_TOKENS):
            self.hass.config_entries.async_update_entry(
                self.config_entry, data={**self.config_entry.data, CONF_TOKENS: tokens}
            )

    async def async_keepalive(self, _now: Any = None) -> None:
        """E·ON only: renew the session before the access token expires.

        Access tokens last well under an hour while data is polled every 6
        hours, so without this the token would always be expired by the next
        poll and a 2FA account would need a new code every time.
        """
        if self.auth_failed or self.hass.state is not CoreState.running:
            return
        if self.provider == PROVIDER_VODAFONE:
            await self._vodafone_keepalive()
            return
        if self.provider != PROVIDER_EON:
            return
        client: EonClient = self.client  # type: ignore[assignment]
        if client.seconds_left > KEEPALIVE_MARGIN:
            return
        try:
            await client.ensure_session(
                allow_login=not self.config_entry.data.get(CONF_MFA_REQUIRED, False)
            )
        except EonAuthError as err:
            self._auth_failure(err)
            self.config_entry.async_start_reauth(self.hass)
            return
        except EonError as err:
            _LOGGER.debug("E·ON keep-alive failed, will retry: %s", err)
            return
        self._persist_tokens(client.tokens)

    async def _vodafone_keepalive(self) -> None:
        """Vodafone: renew the pasted session regularly so it never goes idle."""
        client: VodafoneClient = self.client  # type: ignore[assignment]
        try:
            renewed = await client.ensure_fresh(REFRESH_EVERY)
        except VodafoneAuthError as err:
            self._auth_failure(err)
            self.config_entry.async_start_reauth(self.hass)
            return
        except VodafoneError as err:
            _LOGGER.debug("Vodafone keep-alive failed, will retry: %s", err)
            return
        if renewed:
            self._persist_tokens(client.tokens)
