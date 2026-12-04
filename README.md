# Romania Utilities for Home Assistant

[![Donate with Revolut](https://img.shields.io/badge/Donate-Revolut-0666EB?logo=revolut&logoColor=white)](https://revolut.me/adrianz9m)

Bills, consumption and meter-reading data from **E·ON România** (gas and
electricity, Myline), **Hidroelectrica** (electricity, iHidro), **Orange
România** (mobile, internet and TV invoices, My Orange), **Vodafone România**
(mobile, internet and TV invoices, My Vodafone) and **e-bloc.ro**
(owners' association maintenance fees and water meters), as Home Assistant
sensors.

Unofficial and not affiliated with any of the providers. It uses the same private
APIs as the providers' own web and mobile apps, so a provider change can break
it until it is updated.

## Installation (HACS)

[![Open your Home Assistant instance and open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=randomdad156&repository=ha-romania-utilities&category=integration)

1. In HACS, search for **Romania Utilities** and download it (or use the
   button above), then restart Home Assistant.
2. **Settings → Devices & services → Add integration → Romania Utilities**.
3. Choose the provider, log in, and pick the contracts to add. Repeat for the
   other providers.

E·ON accounts with two-factor login get an extra step for the code that E·ON
sends by e-mail/SMS. The session is then kept alive, also across restarts; if
it ever expires, Home Assistant asks you to log in again (no background logins
that would send you unwanted codes).

**Vodafone** is set up differently. Its login asks for an SMS code and is
protected against bots, so Home Assistant does not log in itself. Instead you
give it the website's session once:

1. Log in at [vodafone.ro](https://www.vodafone.ro/ecare/dashboard) in a
   desktop browser.
2. Press F12, open **Console** and run (Chrome may ask you to type
   `allow pasting` first):

   ```js
   copy(JSON.parse(JSON.parse(localStorage['persist:root']).auth).baseSSO)
   ```

3. Paste the copied text into the Vodafone step in Home Assistant, then close
   the tab (don't log out).

Home Assistant renews the session by itself every 30 minutes. If Vodafone ever
ends it, Home Assistant asks for a new one the same way. All customer codes of
the login (for example mobile, and TV & internet) can be added.

## Entities (per contract)

| Entity | Notes |
|---|---|
| Balance due | RON |
| Last invoice amount | RON; attributes: number, paid, issue/due date |
| Last invoice issue date / due date | date |
| Next due date / Days until due | earliest unpaid invoice; negative when overdue |
| Unpaid invoices | count (Hidroelectrica: 1 when a balance is due) |
| Consumption last month / this year | kWh or m³. Hidroelectrica: difference between index readings |
| Meter reading window start / end | date |
| Meter reading window open | binary sensor |
| Invoice overdue | binary sensor |
| Last meter index | total-increasing, usable in the Energy dashboard. E·ON attributes: `reading_date`, `reading_type` (`distributor`, `self_reading`, or the raw code for other types such as estimates), `reading_type_code` |
| Distributor reading window start / end | E·ON, date; only when E·ON announces one |
| Injected energy index, prosumer balance, compensations | only for prosumers |

**e-bloc** apartments get: balance due, maintenance list total and month,
payment due date / days until due, meter reading window (start, end, open),
"water index submitted", and per water meter its index and last month's
consumption (m³). The integration only reads; it never submits indexes.

**Orange** subscriptions (post-paid mobile, internet, TV) get the billing
sensors only: balance due, last invoice amount / issue date / due date, next
due date, days until due, unpaid invoices and "invoice overdue". Prepaid cards
have no invoices and are not listed.

**Vodafone** customer codes get the same billing sensors. What is owed comes
from each bill's "left to pay" and the account balance; Vodafone's own payment
status is not used because it shows paid bills as partially paid.

Updates every 6 hours.

## Events

`romania_utilities_auth_failed` is fired when a provider rejects the saved
login, just before Home Assistant starts the re-authentication flow. Data:
`entry_id`, `provider`, `title`, `reason`. Useful for a push notification.

## How it talks to the providers

* **E·ON** – `api2.eon.ro`, the JSON API of the Myline web app (login,
  2FA, token refresh, contracts, invoices, consumption chart, meter index).
  The Myline web pages are behind a Cloudflare challenge; the API is not and
  needs no captcha.
* **Hidroelectrica** – the iHidro mobile app API (two-step login, then
  bill, billing history, reading window and index history). The iHidro web
  login requires a captcha, so it is not used.
* **e-bloc** – the site's own login form (no captcha) and the JSON
  `ajax/*.php` endpoints its pages use.
* **Orange** – the My Orange mobile app API (OAuth login with refresh token,
  subscriptions, invoice info and invoice history). The web site's login is
  not used.
* **Vodafone** – the My Vodafone web API (`authprime.vodafone.ro`): session
  renewal, customer codes and the last six bills. The login itself (SMS code,
  bot protection, reCAPTCHA) stays in your browser; Home Assistant only uses
  the session you paste.

Thanks to the MIT-licensed community projects
[HAForgeLabs/utilitati_romania](https://github.com/HAForgeLabs/utilitati_romania) and
[sfDuhNinja/hidro-ha](https://github.com/sfDuhNinja/hidro-ha), whose
documentation of these APIs made this possible. The code here is an
independent implementation.

## Diagnostics

**Settings → Devices & services → Romania Utilities → ⋮ → Download
diagnostics** gives the raw provider responses with credentials, tokens, names
and addresses redacted. Attach it to bug reports.

## Development

```bash
pip install pytest
pytest -q
```

## Support

The integration is free and open source. If it saves you time and you want
to say thanks, you can buy me a coffee via
[Revolut](https://revolut.me/adrianz9m). Completely optional.

[![Donate with Revolut](https://img.shields.io/badge/Donate-Revolut-0666EB?logo=revolut&logoColor=white)](https://revolut.me/adrianz9m)

## Licence

MIT
