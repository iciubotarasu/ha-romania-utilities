"""Turn raw provider responses into one normalised shape per contract.

Pure functions, standard library only, so they can be unit-tested without
Home Assistant. Every parser is tolerant: a missing or renamed field leaves a
single value as ``None`` instead of failing the whole update.

Normalised contract dict (all keys always present):

    balance                 float | None   amount still to pay, RON
    last_invoice_number     str | None
    last_invoice_amount     float | None   RON
    last_invoice_issue_date date | None
    last_invoice_due_date   date | None
    last_invoice_paid       bool | None
    next_due_date           date | None    earliest due date of unpaid invoices
    days_until_due          int | None     negative when overdue
    unpaid_invoices         int | None
    consumption_unit        str | None     "kWh" or "m³"
    consumption_last_month  float | None
    consumption_ytd         float | None
    reading_window_start    date | None
    reading_window_end      date | None
    reading_window_open     bool | None
    last_index              float | None
    last_index_date         date | None
    injected_index          float | None   prosumer export register, kWh
    prosumer_balance        float | None   RON (E·ON prosumer balance)
    compensation_ytd        float | None   RON (Hidroelectrica ANRE compensations)
"""

from __future__ import annotations

import json
import re
from calendar import monthrange
from datetime import UTC, date, datetime, timedelta
from typing import Any

NORMALISED_KEYS = (
    "balance",
    "last_invoice_number",
    "last_invoice_amount",
    "last_invoice_issue_date",
    "last_invoice_due_date",
    "last_invoice_paid",
    "next_due_date",
    "days_until_due",
    "unpaid_invoices",
    "consumption_unit",
    "consumption_last_month",
    "consumption_ytd",
    "reading_window_start",
    "reading_window_end",
    "reading_window_open",
    "last_index",
    "last_index_date",
    "last_index_type",
    "last_index_type_code",
    "distributor_window_start",
    "distributor_window_end",
    "injected_index",
    "prosumer_balance",
    "compensation_ytd",
    # Orange: live balances (services + device installments)
    "balance_total",
    "balance_installments",
    # e-bloc (maintenance fees)
    "list_month",
    "maintenance_total",
    "index_submitted",
    "meters",
)


def empty_contract() -> dict[str, Any]:
    return dict.fromkeys(NORMALISED_KEYS)


# ── generic helpers ──────────────────────────────────────────────────────────

_DATE_FORMATS = (
    "%d.%m.%Y",
    "%d/%m/%Y",
    "%Y-%m-%d",
    "%Y%m%d",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
    "%d.%m.%Y %H:%M:%S",
    "%d/%m/%Y %H:%M:%S",
    "%m/%d/%Y %H:%M:%S",
)


def to_date(value: Any) -> date | None:
    """Parse the date formats both providers use; None when unparseable."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    # ISO with fractional seconds / timezone: keep the date part only.
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            pass
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def to_float(value: Any) -> float | None:
    """Numbers arrive as numbers, '443,90', '1.234,56' or '1234.56'."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str):
        return None
    text = value.strip().replace("lei", "").replace("RON", "").replace(" ", "")
    if not text:
        return None
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


def first(mapping: Any, *keys: str) -> Any:
    """First non-empty value among ``keys`` in ``mapping``."""
    if not isinstance(mapping, dict):
        return None
    for key in keys:
        value = mapping.get(key)
        if value not in (None, "", "None"):
            return value
    return None


def as_list(data: Any, *keys: str) -> list[dict]:
    """A list of dicts, whether the response is a list or wraps one."""
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        for key in keys or ("list", "items", "data", "content"):
            value = data.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
    return []


def days_between(today: date, target: date | None) -> int | None:
    return (target - today).days if target else None


def _previous_month(today: date) -> tuple[int, int]:
    return (today.year - 1, 12) if today.month == 1 else (today.year, today.month - 1)


# ── E·ON ─────────────────────────────────────────────────────────────────────

_EON_AMOUNT_KEYS = (
    "issuedValue",
    "invoiceValue",
    "totalValue",
    "amount",
    "value",
    "balanceValue",
)
_EON_ISSUE_KEYS = ("emissionDate", "issueDate", "invoiceDate", "issuedDate")
_EON_DUE_KEYS = ("maturityDate", "dueDate", "scadenceDate")
_EON_NUMBER_KEYS = ("invoiceNumber", "number", "invoiceNo", "id")


def _eon_invoice(item: dict, paid: bool) -> dict[str, Any]:
    return {
        "number": str(first(item, *_EON_NUMBER_KEYS) or "") or None,
        "amount": to_float(first(item, *_EON_AMOUNT_KEYS)),
        "issue_date": to_date(first(item, *_EON_ISSUE_KEYS)),
        "due_date": to_date(first(item, *_EON_DUE_KEYS)),
        "paid": paid,
    }


def _invoice_sort_key(inv: dict[str, Any]) -> date:
    return inv["issue_date"] or inv["due_date"] or date.min


def eon_balance(dashboard: Any) -> float | None:
    """Balance from invoices/dashboard-data (or invoice-balance)."""
    if not isinstance(dashboard, dict):
        return None
    keys = ("balance", "total", "totalBalance", "balancePay", "balanceValue")
    nested = dashboard.get("balance")
    if isinstance(nested, dict):
        value = to_float(first(nested, *keys))
        if value is not None:
            return value
    for key in keys:
        value = dashboard.get(key)
        if not isinstance(value, dict):
            parsed = to_float(value)
            if parsed is not None:
                return parsed
    return None


def eon_registers(meter_index: Any) -> list[dict]:
    if not isinstance(meter_index, dict):
        return []
    details = meter_index.get("indexDetails") or {}
    registers: list[dict] = []
    for device in details.get("devices") or []:
        if isinstance(device, dict):
            registers.extend(r for r in device.get("indexes") or [] if isinstance(r, dict))
    return registers


def _eon_register(meter_index: Any, code: str) -> dict | None:
    for register in eon_registers(meter_index):
        if str(register.get("code") or "").upper() == code:
            return register
    return None


def _register_value(register: dict | None) -> float | None:
    return to_float(first(register, "currentValue", "oldSelfIndexValue", "value", "oldValue"))


# E·ON reading types (SAP): "01" read by the distributor, "02" self-reading.
# Other codes (estimates among them) are passed through as the raw code.
EON_READING_TYPES = {"01": "distributor", "02": "self_reading"}


def eon_last_reading(register: dict | None) -> tuple[float | None, date | None, str | None, str | None]:
    """(index, date, readable type, raw type code) of a register's latest index.

    A self-reading submitted in the current window (``currentValue`` with
    ``sentAt``) wins; otherwise the last invoiced index (``oldValue`` with
    ``oldDate`` and ``oldReadingType``). ``readingDate`` is only filled while
    a reading is being submitted, so it is a last resort.
    """
    if not isinstance(register, dict):
        return None, None, None, None
    current = to_float(first(register, "currentValue", "oldSelfIndexValue"))
    if current is not None:
        when = to_date(first(register, "sentAt", "oldSelfIndexDate", "readingDate"))
        return current, when, "self_reading", str(register.get("readingType") or "") or None
    value = to_float(first(register, "oldValue", "value"))
    when = to_date(first(register, "oldDate", "readingDate"))
    code = str(register.get("oldReadingType") or "").strip() or None
    readable = EON_READING_TYPES.get(code, code) if code else None
    return value, when, readable, code


EON_UTILITY_TYPES = {"00": "Duo", "01": "Electricity", "02": "Gas"}


def eon_kind(item: Any) -> str | None:
    """Readable utility of a contract: utilityType 01 electricity, 02 gas, 00 collective."""
    code = str(first(item, "utilityType") or "").strip()
    if code in EON_UTILITY_TYPES:
        return EON_UTILITY_TYPES[code]
    return str(first(item, "serviceType", "division") or "") or None


def eon_unit(contract_info: Any, graphic: Any) -> str:
    unit = str(first(graphic, "unit", "measureUnit", "um") or "").lower()
    if unit in ("mc", "m3", "m³"):
        return "m³"
    if unit == "kwh":
        return "kWh"
    if eon_kind(contract_info) == "Gas":
        return "m³"
    text = " ".join(
        str(first(contract_info, key) or "")
        for key in ("serviceType", "division", "productName", "contractName")
    ).lower()
    return "m³" if "gaz" in text or "gas" in text else "kWh"


def parse_eon_contract(raw: dict[str, Any], today: date) -> dict[str, Any]:
    """Normalise the responses fetched for one E·ON account contract.

    ``raw`` keys: contract, dashboard, unpaid, paid, meter_index, graphic,
    prosum_balance. Any of them may be None.
    """
    out = empty_contract()
    out["balance"] = eon_balance(raw.get("dashboard"))

    unpaid = [_eon_invoice(i, False) for i in as_list(raw.get("unpaid"))]
    paid = [_eon_invoice(i, True) for i in as_list(raw.get("paid"))]
    if raw.get("unpaid") is not None:
        out["unpaid_invoices"] = len(unpaid)

    invoices = sorted(unpaid + paid, key=_invoice_sort_key, reverse=True)
    if invoices:
        last = invoices[0]
        out["last_invoice_number"] = last["number"]
        out["last_invoice_amount"] = last["amount"]
        out["last_invoice_issue_date"] = last["issue_date"]
        out["last_invoice_due_date"] = last["due_date"]
        out["last_invoice_paid"] = last["paid"]

    due_dates = sorted(i["due_date"] for i in unpaid if i["due_date"])
    out["next_due_date"] = due_dates[0] if due_dates else None
    out["days_until_due"] = days_between(today, out["next_due_date"])

    # Consumption from the monthly chart.
    graphic = raw.get("graphic")
    rows = as_list(graphic, "consumption", "list", "items")
    if rows:
        out["consumption_unit"] = eon_unit(raw.get("contract"), graphic)
        prev_year, prev_month = _previous_month(today)
        ytd = 0.0
        found_ytd = False
        for row in rows:
            year = int(to_float(row.get("year")) or 0)
            month = int(to_float(row.get("month")) or 0)
            value = to_float(first(row, "consumptionValue", "value", "consumption"))
            if value is None:
                continue
            if (year, month) == (prev_year, prev_month):
                out["consumption_last_month"] = round(value, 3)
            if year == today.year:
                ytd += value
                found_ytd = True
        if found_ytd:
            out["consumption_ytd"] = round(ytd, 3)

    # Meter reading window and index.
    meter_index = raw.get("meter_index")
    if isinstance(meter_index, dict):
        period = meter_index.get("readingPeriod") or {}
        out["reading_window_start"] = to_date(period.get("startDate"))
        out["reading_window_end"] = to_date(period.get("endDate"))
        out["distributor_window_start"] = to_date(period.get("startDateDistributor"))
        out["distributor_window_end"] = to_date(period.get("endDateDistributor"))
        in_period = first(period, "inPeriod", "allowedReading")
        if in_period is not None:
            out["reading_window_open"] = bool(in_period)
        elif out["reading_window_start"] and out["reading_window_end"]:
            out["reading_window_open"] = (
                out["reading_window_start"] <= today <= out["reading_window_end"]
            )
        consumption_register = _eon_register(meter_index, "R") or next(
            iter(eon_registers(meter_index)), None
        )
        (
            out["last_index"],
            out["last_index_date"],
            out["last_index_type"],
            out["last_index_type_code"],
        ) = eon_last_reading(consumption_register)
        out["injected_index"] = _register_value(_eon_register(meter_index, "P"))
        if out["consumption_unit"] is None and consumption_register is not None:
            out["consumption_unit"] = eon_unit(raw.get("contract"), None)

    prosum = raw.get("prosum_balance")
    if isinstance(prosum, dict) and prosum:
        out["prosumer_balance"] = eon_balance(prosum)
    return out


def eon_contract_label(item: dict) -> tuple[str, str]:
    """(account contract, human label) for the contract selection list."""
    number = str(first(item, "accountContract", "contractAccount", "accountContractNumber") or "")
    kind = eon_kind(item) or first(item, "productName")
    address = item.get("consumptionPointAddress") or item.get("address")
    if isinstance(address, dict):
        address = ", ".join(
            str(address[k]) for k in ("street", "streetNumber", "locality", "city") if address.get(k)
        )
    parts = [number]
    if kind:
        parts.append(str(kind))
    if address:
        parts.append(str(address))
    return number, " · ".join(parts)


def eon_flatten_contracts(items: list[dict]) -> list[dict]:
    """Contracts and their subcontracts (collective "DUO" contracts) as one list."""
    flat: list[dict] = []
    seen: set[str] = set()

    def add(entry: Any, parent: str | None) -> None:
        if not isinstance(entry, dict):
            return
        details = entry.get("contractDetails") if isinstance(entry.get("contractDetails"), dict) else entry
        number, _ = eon_contract_label(details)
        if number and number not in seen:
            seen.add(number)
            flat.append({**details, "_parent": parent})
        for sub in entry.get("subContracts") or entry.get("subcontracts") or []:
            add(sub, number or parent)

    for item in items:
        add(item, None)
    return flat


def eon_contract_options(items: list[dict]) -> dict[str, dict[str, Any]]:
    """Selectable contracts: id -> stored contract dict (+ ``label`` for the UI)."""
    options: dict[str, dict[str, Any]] = {}
    for item in eon_flatten_contracts(items):
        number, label = eon_contract_label(item)
        if not number:
            continue
        kind = eon_kind(item)
        if item.get("_parent"):
            label = f"{label} (sub-contract of {item['_parent']})"
        options[number] = {
            "id": number,
            "name": " ".join(p for p in ("E·ON", kind, number) if p),
            "kind": kind,
            "product": first(item, "productName"),
            "parent": item.get("_parent"),
            "label": label,
        }
    return options


# ── Hidroelectrica ───────────────────────────────────────────────────────────

REG_CONSUMPTION = "1.8.0"
REG_INJECTED = "1.8.0_P"


def hidro_payload(resp: Any) -> Any:
    """``result.Data`` of an iHidro response (dict or list)."""
    if isinstance(resp, dict) and isinstance(resp.get("result"), dict):
        return resp["result"].get("Data")
    return None


def hidro_result(resp: Any) -> dict:
    if isinstance(resp, dict) and isinstance(resp.get("result"), dict):
        return resp["result"]
    return {}


def hidro_accounts(user_setting: Any) -> list[dict[str, str]]:
    """Accounts from GetUserSetting (Table1 + Table2), de-duplicated."""
    data = hidro_payload(user_setting)
    if not isinstance(data, dict):
        return []
    accounts: list[dict[str, str]] = []
    seen: set[str] = set()
    for table in ("Table1", "Table2"):
        for entry in data.get(table) or []:
            if not isinstance(entry, dict):
                continue
            uan = str(entry.get("UtilityAccountNumber") or "").strip()
            if not uan or uan in seen:
                continue
            seen.add(uan)
            accounts.append(
                {
                    "uan": uan,
                    "account_number": str(entry.get("AccountNumber") or ""),
                    "pod": str(entry.get("Pod") or ""),
                    "bp_number": str(entry.get("BpNumber") or ""),
                    "address": str(first(entry, "Address", "ServiceAddress", "address") or ""),
                }
            )
    return accounts


def hidro_contract_options(user_setting: Any) -> dict[str, dict[str, Any]]:
    """Selectable iHidro accounts: UAN -> stored account dict (+ ``label``)."""
    return {
        acc["uan"]: {
            **acc,
            "id": acc["uan"],
            "name": f"Hidroelectrica {acc['account_number'] or acc['uan']}",
            "kind": "Electricity",
            "label": " · ".join(p for p in (acc["uan"], acc["account_number"], acc["address"]) if p),
        }
        for acc in hidro_accounts(user_setting)
    }


def hidro_readings(history: Any, register: str = REG_CONSUMPTION) -> list[tuple[date, float, dict]]:
    """Index readings for one register, oldest first."""
    data = hidro_payload(history)
    rows: list[tuple[date, float, dict]] = []
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict):
            continue
        if (item.get("Registers") or REG_CONSUMPTION) != register:
            continue
        when = to_date(item.get("Date"))
        index = to_float(item.get("Index"))
        if when is not None and index is not None:
            rows.append((when, index, item))
    rows.sort(key=lambda row: row[0])
    return rows


def _window_date(value: Any, today: date) -> date | None:
    """Window dates come as full dates or as a day of the current month."""
    parsed = to_date(value)
    if parsed:
        return parsed
    day = to_float(value)
    if day is None or not 1 <= day <= 31:
        return None
    last_day = monthrange(today.year, today.month)[1]
    return today.replace(day=min(int(day), last_day))


def _next_month(day: date) -> date:
    year, month = (day.year + 1, 1) if day.month == 12 else (day.year, day.month + 1)
    return day.replace(year=year, month=month, day=min(day.day, monthrange(year, month)[1]))


def parse_hidro_account(raw: dict[str, Any], today: date) -> dict[str, Any]:
    """Normalise the responses fetched for one iHidro account.

    ``raw`` keys: bill, window, history, billing_history. Any may be None.
    """
    out = empty_contract()
    out["consumption_unit"] = "kWh"

    bill = hidro_result(raw.get("bill"))
    if bill:
        out["balance"] = to_float(bill.get("rembalance"))
        out["last_invoice_amount"] = to_float(bill.get("billamount"))
        out["last_invoice_number"] = str(bill.get("invoicenumber") or "") or None
        out["last_invoice_due_date"] = to_date(bill.get("duedate"))
        out["last_invoice_issue_date"] = to_date(
            first(bill, "billdate", "invoicedate", "issuedate", "BillDate")
        )

    # GetBill only describes the invoice still to pay (amount 0 once paid), so
    # the last invoice comes from the billing history when there is one.
    history_result = hidro_result(raw.get("billing_history"))
    invoices = as_list(history_result.get("objBillingHistoryEntity"))
    if invoices:
        def inv_date(item: dict) -> date:
            return to_date(first(item, "invoiceDate", "billDate", "BillDate", "billdate")) or date.min

        newest = max(invoices, key=inv_date)
        if inv_date(newest) != date.min:
            out["last_invoice_issue_date"] = inv_date(newest)
            amount = to_float(first(newest, "amount", "invoiceAmount", "billamount"))
            if amount is not None:
                out["last_invoice_amount"] = amount
            out["last_invoice_due_date"] = (
                to_date(first(newest, "dueDate", "duedate")) or out["last_invoice_due_date"]
            )
            number = first(newest, "invoiceId", "invoiceNumber", "exbel")
            if number:
                out["last_invoice_number"] = str(number)

    if out["balance"] is not None:
        unpaid = out["balance"] > 0.009
        out["unpaid_invoices"] = 1 if unpaid else 0
        if out["last_invoice_amount"] is not None:
            out["last_invoice_paid"] = not unpaid
        if unpaid:
            out["next_due_date"] = out["last_invoice_due_date"]
    out["days_until_due"] = days_between(today, out["next_due_date"])

    # ANRE compensations (prosumers), current year, RON.
    payments = as_list(history_result.get("objBillingPaymentHistoryEntity"))
    comp_total = 0.0
    comp_found = False
    for payment in payments:
        if not str(payment.get("channel") or "").startswith(("Comp ANRE", "Comp ", "Compensare")):
            continue
        when, amount = to_date(payment.get("paymentDate")), to_float(payment.get("amount"))
        if when and amount is not None and when.year == today.year:
            comp_total += amount
            comp_found = True
    if comp_found:
        out["compensation_ytd"] = round(comp_total, 2)

    # Reading window.
    window = hidro_payload(raw.get("window"))
    if isinstance(window, dict) and window:
        start = _window_date(window.get("OpeningDate"), today)
        end = _window_date(window.get("ClosingDate"), today)
        is_open = str(window.get("Is_Window_Open", "")).strip() == "1"
        if start and end and end < today and not is_open:
            start = _window_date(window.get("NextMonthOpeningDate"), today) or _next_month(start)
            end = _window_date(window.get("NextMonthClosingDate"), today) or _next_month(end)
            if start < today:
                start, end = _next_month(start), _next_month(end)
        out["reading_window_start"] = start
        out["reading_window_end"] = end
        out["reading_window_open"] = is_open

    # Index history: last index and consumption derived from index deltas
    # (classic meters have no consumption curve).
    readings = hidro_readings(raw.get("history"))
    if readings:
        last_date, last_index, _ = readings[-1]
        out["last_index"] = last_index
        out["last_index_date"] = last_date
        if len(readings) >= 2:
            delta = last_index - readings[-2][1]
            if delta >= 0:
                out["consumption_last_month"] = round(delta, 3)
        before_year = [r for r in readings if r[0].year < today.year]
        if before_year:
            ytd = last_index - before_year[-1][1]
            if ytd >= 0:
                out["consumption_ytd"] = round(ytd, 3)
    injected = hidro_readings(raw.get("history"), REG_INJECTED)
    if injected:
        out["injected_index"] = injected[-1][1]
    return out


# ── e-bloc ───────────────────────────────────────────────────────────────────


def _ebloc_rows(reply: Any) -> list[dict]:
    if not isinstance(reply, dict):
        return []
    keys = sorted((k for k in reply if str(k).isdigit()), key=int)
    return [reply[k] for k in keys if isinstance(reply[k], dict)]


def _bani(value: Any) -> float | None:
    """e-bloc amounts are integers in bani (1/100 lei)."""
    number = to_float(value)
    return round(number / 100, 2) if number is not None else None


def _month_date(value: Any) -> date | None:
    """'2026-09' -> 2026-09-01."""
    return to_date(f"{value}-01") if isinstance(value, str) and len(value) == 7 else None


def _ebloc_water_kind(row: dict) -> str | None:
    """'cold' / 'hot' for an e-bloc water meter (RAR = cold, RAC = hot)."""
    title = str(row.get("titlu") or "").lower()
    if title.startswith("rar") or "rece" in title:
        return "cold"
    if title.startswith("rac") or "cald" in title:
        return "hot"
    return {"1": "cold", "2": "hot"}.get(str(row.get("tip") or ""))


def ebloc_monthly_water(months: Any, meters_by_month: dict[str, Any]) -> list[dict[str, Any]]:
    """Cold and hot water used per reading month, oldest first, in m³.

    ``months`` is AjaxGetIndexLuni, ``meters_by_month`` maps a month ("2026-09")
    to its AjaxGetIndexContoare reply. Indexes are in litres. A month is dated
    at the end of its reading window (the replies' own "data" is today's
    date). Water used is the rise of each meter's index since its last
    submitted reading, so a month without a submission is counted in the next
    one; a meter whose index went down (replaced) counts index_nou -
    index_vechi. Months without any submitted index are left out.
    """
    windows = {
        str(row.get("luna")): to_date(row.get("citiri_contoare_sfarsit"))
        for row in _ebloc_rows(months)
        if row.get("luna")
    }
    ordered = sorted(
        (m for m in meters_by_month if windows.get(m)), key=lambda m: windows[m]
    )
    last: dict[str, float] = {}
    kinds: dict[str, str] = {}
    out: list[dict[str, Any]] = []
    for month in ordered:
        used = {"cold": 0.0, "hot": 0.0}
        found = {"cold": False, "hot": False}
        for row in _ebloc_rows(meters_by_month[month]):
            meter = str(row.get("id_contor") or "0")
            kind = _ebloc_water_kind(row)
            if meter == "0" or kind is None:
                continue
            kinds[meter] = kind
            new, old = to_float(row.get("index_nou")), to_float(row.get("index_vechi"))
            if new is None:
                continue
            previous = last.get(meter, old)
            if previous is not None and new >= previous:
                delta = new - previous
            elif old is not None and new >= old:
                delta = new - old
            else:
                delta = 0.0
            used[kind] += delta / 1000
            found[kind] = True
            last[meter] = new
        if not (found["cold"] or found["hot"]):
            continue
        totals = {"cold": 0.0, "hot": 0.0}
        for meter, value in last.items():
            totals[kinds[meter]] += value / 1000
        if out:
            since = out[-1]["date"]
        else:  # the first reading: assume it covers the month before
            earlier = [windows[m] for m in windows if windows[m] and windows[m] < windows[month]]
            since = max(earlier) if earlier else windows[month] - timedelta(days=30)
        out.append(
            {
                "month": month,
                "date": windows[month],
                "since": since,
                **{f"{k}_used": round(used[k], 3) if found[k] else None for k in used},
                **{f"{k}_index": round(totals[k], 3) if found[k] else None for k in used},
            }
        )
    return out


def ebloc_contract_options(apartments: list[dict[str, str]]) -> dict[str, dict[str, Any]]:
    """Selectable apartments: '<asoc>_<id_ap>' -> stored contract dict (+ ``label``)."""
    options: dict[str, dict[str, Any]] = {}
    for apt in apartments:
        key = f"{apt['asoc']}_{apt['id_ap']}"
        title = apt.get("titlu") or f"Ap. {apt['id_ap']}"
        options[key] = {
            "id": key,
            "asoc": apt["asoc"],
            "id_ap": apt["id_ap"],
            "name": f"e-bloc {title}",
            "kind": "Maintenance",
            "label": " · ".join(p for p in (apt.get("asoc_name"), title) if p),
        }
    return options


def parse_ebloc_apartment(raw: dict[str, Any], today: date) -> dict[str, Any]:
    """Normalise one e-bloc apartment.

    ``raw`` keys: info (AjaxGetHomeApInfo), months (AjaxGetIndexLuni),
    stat (AjaxGetHomeStat), meters (AjaxGetIndexContoare). Any may be None.
    """
    out = empty_contract()
    out["consumption_unit"] = "m³"
    info = next(iter(_ebloc_rows(raw.get("info"))), {})

    out["balance"] = _bani(info.get("datorie"))
    list_month = info.get("luna_afisata") or None
    out["list_month"] = _month_date(list_month)
    out["last_invoice_number"] = list_month  # the payment list plays the invoice's role
    due = to_date(info.get("ultima_zi_plata"))
    out["last_invoice_due_date"] = due

    # Maintenance total of the displayed list = sum of its itemised columns.
    total = 0
    found = False
    for row in _ebloc_rows(raw.get("stat")):
        if list_month and row.get("luna") == list_month:
            amount = to_float(row.get("suma"))
            if amount is not None:
                total += amount
                found = True
    if found:
        out["maintenance_total"] = round(total / 100, 2)
        out["last_invoice_amount"] = out["maintenance_total"]

    if out["balance"] is not None:
        unpaid = out["balance"] > 0.009
        out["unpaid_invoices"] = 1 if unpaid else 0
        out["last_invoice_paid"] = not unpaid
        if unpaid:
            out["next_due_date"] = due
    out["days_until_due"] = days_between(today, out["next_due_date"])

    # Meter-reading window: the current one from the apartment info, or the
    # most recent month's window, rolled one month ahead once it has passed.
    start = to_date(info.get("citire_contoare_start"))
    end = to_date(info.get("citire_contoare_end"))
    months = _ebloc_rows(raw.get("months"))
    if (start is None or end is None) and months:
        start = to_date(months[0].get("citiri_contoare_inceput"))
        end = to_date(months[0].get("citiri_contoare_sfarsit"))
    if start and end and end < today:
        start, end = _next_month(start), _next_month(end)
    out["reading_window_start"] = start
    out["reading_window_end"] = end
    if start and end:
        out["reading_window_open"] = start <= today <= end
    if info.get("contoare_citite") not in (None, ""):
        out["index_submitted"] = str(info.get("contoare_citite")) == "1"

    # Individual meters (indexes in thousandths of a m³).
    meters: list[dict[str, Any]] = []
    for row in _ebloc_rows(raw.get("meters")):
        if str(row.get("id_contor") or "0") == "0":
            continue
        new, old = to_float(row.get("index_nou")), to_float(row.get("index_vechi"))
        # Until this month's index is submitted, index_nou is empty: show the
        # last recorded index (index_vechi) instead of nothing.
        index = new if new is not None else old
        meters.append(
            {
                "id": str(row["id_contor"]),
                "title": str(row.get("titlu") or f"Meter {row['id_contor']}"),
                "index": round(index / 1000, 3) if index is not None else None,
                "consumption": round((new - old) / 1000, 3)
                if new is not None and old is not None and new >= old else None,
                "reading_date": to_date(row.get("data")) if new is not None else None,
                "submitted": new is not None,
            }
        )
    out["meters"] = meters
    if meters:
        out["last_index"] = meters[0]["index"]
        out["last_index_date"] = meters[0]["reading_date"]
        values = [m["consumption"] for m in meters if m["consumption"] is not None]
        if values:
            out["consumption_last_month"] = round(sum(values), 3)
    return out


# ── Orange (My Orange mobile-app API) ────────────────────────────────────────

ORANGE_PREPAY = ("PREPAY", "PREPAID")


def orange_billable(subscriber: dict) -> bool:
    """Active post-paid subscriptions (mobile, internet, TV); prepaid cards have no invoice."""
    if str(subscriber.get("status") or "").upper() != "ACTIVE":
        return False
    kind = str(subscriber.get("subscriberType") or "").upper()
    return not any(p in kind for p in ORANGE_PREPAY)


def orange_contract_options(subscribers: list[dict]) -> dict[str, dict[str, Any]]:
    """Selectable Orange subscriptions: MSISDN -> stored contract dict (+ ``label``)."""
    options: dict[str, dict[str, Any]] = {}
    for item in subscribers:
        msisdn = str(item.get("msisdn") or "").strip()
        if not msisdn or not orange_billable(item):
            continue
        name = first(item, "subscriptionName", "commercialName", "offerName",
                     "subscriberTypeDisplayName") or "Orange"
        options[msisdn] = {
            "id": msisdn,
            "msisdn": msisdn,
            "profile_id": str(item.get("profileId") or "") or None,
            "subscriber_id": str(item.get("subscriberId") or "") or None,
            "kind": str(item.get("subscriberType") or "") or None,
            "product": str(name),
            "label": f"{name} ({msisdn})",
        }
    return options


def orange_date(value: Any) -> date | None:
    """Orange dates: text, or epoch milliseconds (as the app's JSON often uses)."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 10**11:
        # Romanian local midnight is 21:00/22:00 UTC the day before; shifting by
        # 3 h lands on the right calendar day without a time-zone database.
        return datetime.fromtimestamp(value / 1000 + 3 * 3600, tz=UTC).date()
    if isinstance(value, str) and value.isdigit() and len(value) >= 12:
        return orange_date(int(value))
    return to_date(value)


def _orange_is_mobile(number: Any) -> bool:
    """Romanian mobile MSISDN: 07xxxxxxxx or 407xxxxxxxx."""
    digits = str(number or "").strip().lstrip("+")
    return digits.isdigit() and (
        (len(digits) == 10 and digits.startswith("07"))
        or (len(digits) == 11 and digits.startswith("407"))
    )


def _orange_no_detail(item: dict) -> bool:
    value = item.get("hasDetailedInvoice")
    return value is False or str(value).strip().lower() == "false"


def _orange_zero_paid(item: dict) -> bool:
    """0-lei documents already marked paid (e.g. the account's opening document)."""
    amount = to_float(first(item, "issuedAmount", "amount"))
    return (amount is None or abs(amount) <= 0.009) and not _orange_unpaid(item)


def _orange_history(raw_history: Any, msisdn: str) -> list[dict]:
    items = as_list(raw_history, "data")
    own = [i for i in items if str(i.get("msisdn") or "") == msisdn]
    if not own:
        # Fibre/TV subscribers have no history of their own: the bill is issued
        # on the account's fixed line (a non-mobile number, or an item with
        # hasDetailedInvoice false). Skip paid 0-lei documents.
        fixed = [
            i for i in items
            if (i.get("msisdn") and not _orange_is_mobile(i.get("msisdn")))
            or (not i.get("msisdn") and _orange_no_detail(i))
        ]
        own = [i for i in (fixed or items) if not _orange_zero_paid(i)]
    return sorted(own, key=lambda i: orange_date(i.get("issueDate")) or date.min, reverse=True)


def orange_invoice_refs(raw: dict[str, Any], msisdn: str) -> tuple[str | None, str | None]:
    """References of the subscription's newest and previous invoice (0-lei documents skipped)."""
    refs: list[str] = []
    for item in _orange_history(raw.get("history"), msisdn):
        ref = str(item.get("reference") or "").strip()
        if ref and ref not in refs and not _orange_zero_paid(item):
            refs.append(ref)
    return (refs[0] if refs else None), (refs[1] if len(refs) > 1 else None)


def orange_customer(raw: dict[str, Any]) -> str | None:
    info = raw.get("invoice_info")
    data = info.get("data") if isinstance(info, dict) else None
    customer = data.get("customerNumber") if isinstance(data, dict) else None
    return str(customer) if customer else None


def orange_service(contract: dict[str, Any]) -> str | None:
    """'tv' / 'internet' for fixed subscriptions billed together, else None."""
    kind = str(contract.get("kind") or "").lower()
    if "tv" in kind:
        return "tv"
    if "broadband" in kind or "internet" in kind or "fib" in kind:
        return "internet"
    return None


ACCOUNT_KEYS = ("account_total_due", "account_services", "account_installments")


def orange_account_contract(contracts: list[dict[str, Any]]) -> str | None:
    """The subscription that carries the account-wide sensors: internet, else TV, else the first."""
    for wanted in ("internet", "tv"):
        for contract in contracts:
            if orange_service(contract) == wanted:
                return contract["id"]
    return contracts[0]["id"] if contracts else None


def _orange_unpaid(item: dict) -> bool:
    """History items carry a status ("achitata" / "neachitata"); their
    serviceBalanceAmount is the account balance, repeated on every item."""
    status = str(item.get("status") or "").strip().lower()
    if status:
        return status.startswith(("neachit", "partial", "unpaid", "restant"))
    return (to_float(item.get("serviceBalanceAmount")) or 0) > 0.009


def _money(value: Any) -> float | None:
    number = to_float(value)
    return round(number, 2) if number is not None else None


def parse_orange_subscriber(raw: dict[str, Any], msisdn: str, today: date) -> dict[str, Any]:
    """Normalise invoiceInfo (+ invoice history) for one Orange subscription."""
    out = empty_contract()
    info = raw.get("invoice_info")
    data = info.get("data") if isinstance(info, dict) and isinstance(info.get("data"), dict) else {}
    invoice = data.get("invoiceInfo") if isinstance(data.get("invoiceInfo"), dict) else {}
    last_bill = data.get("lastBill") if isinstance(data.get("lastBill"), dict) else {}
    balance = data.get("balanceData") if isinstance(data.get("balanceData"), dict) else {}
    history = _orange_history(raw.get("history"), msisdn)
    newest = history[0] if history else {}

    out["last_invoice_amount"] = _money(invoice.get("lastBillIssuedAmount"))
    from_history = False
    if out["last_invoice_amount"] is None or abs(out["last_invoice_amount"]) <= 0.009:
        hist_amount = _money(newest.get("issuedAmount"))
        if hist_amount is not None and (out["last_invoice_amount"] is None or abs(hist_amount) > 0.009):
            from_history = out["last_invoice_amount"] is not None
            out["last_invoice_amount"] = hist_amount
    out["last_invoice_issue_date"] = orange_date(invoice.get("lastBillIssueDate")) or orange_date(
        newest.get("issueDate")
    )
    out["last_invoice_due_date"] = orange_date(last_bill.get("dueDate")) or orange_date(
        newest.get("dueDate")
    )
    if from_history:
        number = newest.get("reference") or last_bill.get("reference")
    else:
        number = last_bill.get("reference") or newest.get("reference")
    out["last_invoice_number"] = str(number) if number else None

    out["balance"] = _money(balance.get("serviceBalanceAmount"))
    # Device installments are billed on the same account, outside the services balance.
    out["balance_total"] = _money(balance.get("totalBalanceAmount"))
    out["balance_installments"] = _money(balance.get("installmentsBalanceAmount"))
    if out["balance_installments"] is None and out["balance_total"] is not None:
        out["balance_installments"] = 0.0
    if out["balance"] is None and newest:
        out["balance"] = _money(newest.get("serviceBalanceAmount"))

    unpaid = [i for i in history if _orange_unpaid(i)]
    if history:
        out["unpaid_invoices"] = len(unpaid)
    elif out["balance"] is not None:
        out["unpaid_invoices"] = 1 if out["balance"] > 0.009 else 0

    if out["balance"] is not None:
        owing = out["balance"] > 0.009
        if out["last_invoice_amount"] is not None:
            out["last_invoice_paid"] = not owing
        if owing:
            dues = [d for d in (orange_date(i.get("dueDate")) for i in unpaid) if d]
            out["next_due_date"] = min(dues) if dues else out["last_invoice_due_date"]
    out["days_until_due"] = days_between(today, out["next_due_date"])
    return out


# ── Orange invoice PDF (text extracted from the PDF) ─────────────────────────

ORANGE_SECTIONS = {
    "abonamente": "subscriptions",
    "diverse": "rentals",
    "reduceri": "discounts",
    "costuri suplimentare": "extras",
}
_AMOUNT = r"-?\d{1,3}(?:\.\d{3})*,\d{2}"
_PERIOD = r"\d\d\.\d\d\.\d\d\s*-\s*\d\d\.\d\d\.\d\d"
_ITEM = re.compile(
    rf"^(?P<name>.+?)\s+(?:\(\d+\)\s+)?(?:(?P<period>{_PERIOD})\s+)?(?P<amount>{_AMOUNT})$"
)
_CONSUMPTION_VALUE = r"(?:\d+'\d\d\"?|\d[\d.]*)"
_CONSUMPTION_ROW = re.compile(
    rf"^(?P<name>\D.*?)\s+(?P<included>{_CONSUMPTION_VALUE})\s+(?P<available>{_CONSUMPTION_VALUE})"
    rf"\s+(?P<used>{_CONSUMPTION_VALUE})\s+(?P<carried>{_CONSUMPTION_VALUE})$"
)
DISCOUNT_TOLERANCE = 0.05  # a discount must shrink by more than 5% to count as reduced
ORANGE_TV_WORDS = ("tv", "hbo", "stb", "cam ci", "cablu", "televiz")
ORANGE_INTERNET_WORDS = ("fibra", "internet", "ip fix", "broadband")


def _ro_amount(text: str) -> float:
    return float(text.replace(".", "").replace(",", "."))


def _consumption_value(text: str) -> float | None:
    """'10.240' -> 10240 (MB); "09'35\"" -> 9.58 (minutes)."""
    text = text.strip().rstrip('"')
    if "'" in text:
        minutes, _, seconds = text.partition("'")
        try:
            return round(int(minutes) + int(seconds or 0) / 60, 2)
        except ValueError:
            return None
    try:
        return float(text.replace(".", ""))
    except ValueError:
        return None


def orange_service_class(name: str) -> str:
    """'tv', 'internet' or 'other' for one line of a fixed-services invoice."""
    lowered = name.lower()
    if any(word in lowered for word in ORANGE_TV_WORDS):
        return "tv"
    if any(word in lowered for word in ORANGE_INTERNET_WORDS):
        return "internet"
    return "other"


def _after(text: str, label: str) -> str | None:
    match = re.search(rf"{label}\s*:?\s*([^\n]+)", text)
    return match.group(1).strip() if match else None


def parse_orange_invoice_text(text: str) -> dict[str, Any]:
    """Line items, totals, account summary and consumption of one Orange invoice.

    Amounts of line items are as printed: in lei, without VAT.
    """
    out: dict[str, Any] = {
        "reference": _after(text, "Referinta interna"),
        "invoice_number": _after(text, "Numar factura"),
        "issue_date": to_date(_after(text, "Data facturii")),
        "due_date": to_date(_after(text, "Ultima zi de plata")),
        "items": [],
        "consumption": [],
        "vat_rate": 0.21,
        "net": None,
        "vat": None,
        "outside_vat": 0.0,
        "total": None,
        "exchange_rate": None,
        "account": None,
    }
    vat = re.search(r"TVA \((\d+(?:[.,]\d+)?)%\)", text)
    if vat:
        out["vat_rate"] = float(vat.group(1).replace(",", ".")) / 100
    rate = re.search(r"Curs de schimb:\s*(\d+,\d+)", text)
    if rate:
        out["exchange_rate"] = _ro_amount(rate.group(1))
    total = re.search(rf"Total factura\s+\S+\s+({_AMOUNT})", text)
    if total:
        out["total"] = _ro_amount(total.group(1))

    # Net and VAT: the amounts that follow the "Total fara TVA" label.
    totals = re.search(r"Total fara TVA.*?(?=Total factura)", text, re.S)
    if totals:
        numbers = [_ro_amount(n) for n in re.findall(rf"(?m)^\s*({_AMOUNT})\s*$", totals.group(0))]
        if len(numbers) >= 2:
            out["net"], out["vat"] = numbers[0], numbers[1]
    if out["total"] is not None and out["net"] is not None and out["vat"] is not None:
        out["outside_vat"] = round(max(out["total"] - out["net"] - out["vat"], 0.0), 2)

    # Account summary (printed on the account's main invoice only).
    current = re.search(rf"Factura curenta\s*\(LEI\)\s*({_AMOUNT})", text)
    if current:
        tail = text[current.end():]
        split = re.search(rf"servicii\s+rate produse\s+({_AMOUNT})\s+({_AMOUNT})", tail)
        previous = re.search(rf"facturii curente \(LEI\)\s*({_AMOUNT})", text)
        prev = _ro_amount(previous.group(1)) if previous else 0.0
        cur = _ro_amount(current.group(1))
        out["account"] = {
            "previous_balance": prev,
            "current_invoice": cur,
            "services": _ro_amount(split.group(1)) if split else None,
            "installments": _ro_amount(split.group(2)) if split else None,
            "total_due": round(prev + cur, 2),
        }

    section: str | None = None
    in_consumption = False
    for raw_line in text.splitlines():
        line = " ".join(raw_line.split())
        if not line:
            continue
        lowered = line.lower()
        if lowered.startswith("sumar consum"):
            section, in_consumption = None, True
            continue
        if in_consumption:
            row = _CONSUMPTION_ROW.match(line)
            if row:
                out["consumption"].append(
                    {
                        "name": row["name"].strip(),
                        "included": _consumption_value(row["included"]),
                        "available": _consumption_value(row["available"]),
                        "used": _consumption_value(row["used"]),
                        "carried_over": _consumption_value(row["carried"]),
                        "unit": "min" if "'" in row["used"] else "MB",
                    }
                )
                continue
            if lowered.startswith(("pagina", "orange romania")):
                in_consumption = False
            continue
        heading = next((key for key in ORANGE_SECTIONS if lowered.startswith(key)), None)
        if heading and not _ITEM.match(line):
            section = ORANGE_SECTIONS[heading]
            continue
        if section is None:
            continue
        if lowered.startswith(("curs de schimb", "total fara tva", "pagina")):
            section = None
            continue
        if lowered.startswith("total "):
            continue
        item = _ITEM.match(line)
        if item:
            out["items"].append(
                {
                    "section": section,
                    "name": item["name"].strip(),
                    "period": item["period"],
                    "amount": _ro_amount(item["amount"]),
                }
            )
    return out


def _with_vat(net: float, rate: float) -> float:
    return round(net * (1 + rate), 2)


def orange_invoice_values(
    invoice: dict[str, Any] | None,
    previous: dict[str, Any] | None,
    service: str | None = None,
) -> dict[str, Any]:
    """Sensor values from a parsed invoice, all amounts with VAT.

    ``service`` ('tv' / 'internet') keeps only that part of a fixed-services
    invoice; lines that are neither TV nor internet count as internet.
    """
    values: dict[str, Any] = {}
    if not invoice or not invoice.get("items"):
        return values
    rate = invoice.get("vat_rate") or 0.21

    def keep(item: dict) -> bool:
        if service is None:
            return True
        cls = orange_service_class(item["name"])
        return cls == service or (service == "internet" and cls == "other")

    items = [i for i in invoice["items"] if keep(i)]
    sums = {key: 0.0 for key in ("subscriptions", "rentals", "discounts", "extras")}
    for item in items:
        sums[item["section"]] = sums.get(item["section"], 0.0) + item["amount"]

    # Extras may hold amounts outside the VAT base (donations, collections for
    # third parties): those are paid as they are, the rest gets VAT.
    outside = (invoice.get("outside_vat") or 0.0) if service is None else 0.0
    taxable_extras = sums["extras"] - outside
    values["invoice_subscriptions"] = _with_vat(sums["subscriptions"] + sums["rentals"], rate)
    values["invoice_discounts"] = _with_vat(sums["discounts"], rate)
    values["invoice_extras"] = round(_with_vat(taxable_extras, rate) + outside, 2)
    part_total = round(
        values["invoice_subscriptions"] + values["invoice_discounts"] + values["invoice_extras"], 2
    )
    if service is None and invoice.get("total") is not None:
        part_total = invoice["total"]
    elif service == "internet" and invoice.get("total") is not None:
        # The two parts always add up to the printed total.
        tv = orange_invoice_values(invoice, None, "tv").get("service_amount") or 0.0
        part_total = round(invoice["total"] - tv, 2)
    values["service_amount"] = part_total
    # As printed on the invoice: lei without VAT.
    values["invoice_items"] = [
        {"section": i["section"], "name": i["name"], "amount": i["amount"]} for i in items
    ]
    values["invoice_exchange_rate"] = invoice.get("exchange_rate")

    # Discounts compared with the previous invoice (same service only).
    if previous and previous.get("items"):
        def discounts(inv: dict) -> dict[str, float]:
            out: dict[str, float] = {}
            for i in inv["items"]:
                if i["section"] == "discounts" and keep(i):
                    out[i["name"]] = out.get(i["name"], 0.0) + i["amount"]
            return out

        now, before = discounts(invoice), discounts(previous)
        values["discounts_removed"] = sorted(n for n in before if n not in now)
        # Discounts are priced in euro: ignore the few bani the exchange rate moves them.
        values["discounts_reduced"] = sorted(
            n for n in before
            if n in now and abs(now[n]) < abs(before[n]) * (1 - DISCOUNT_TOLERANCE) - 0.01
        )
        values["discounts_added"] = sorted(n for n in now if n not in before)
        values["discounts_previous"] = _with_vat(sum(before.values()), rate)
        values["discounts_changed"] = bool(
            values["discounts_removed"] or values["discounts_reduced"]
        )

    if invoice.get("account"):
        account = invoice["account"]
        values["account_total_due"] = account.get("total_due")
        values["account_services"] = account.get("services")
        values["account_installments"] = account.get("installments")

    rows = invoice.get("consumption") or []
    if rows:
        values["consumption_rows"] = rows
        data = [r for r in rows if r["unit"] == "MB"]
        minutes = [r for r in rows if r["unit"] == "min"]
        if data:
            values["data_included_mb"] = sum(r["included"] or 0 for r in data)
            values["data_used_mb"] = sum(r["used"] or 0 for r in data)
        if minutes:
            values["eu_minutes_used"] = round(sum(r["used"] or 0 for r in minutes), 2)
    return values


# ── Vodafone (My Vodafone web API) ───────────────────────────────────────────


def parse_vodafone_session(text: Any) -> dict[str, str] | None:
    """Find the website's access + refresh token in what the user pasted.

    Accepts the ``baseSSO`` object ({"accessToken", "refreshToken"}), any JSON
    that contains one (searched recursively, also inside JSON-encoded strings
    as in ``persist:root``), or a dict that already has both.
    """

    def walk(value: Any, depth: int = 0) -> dict[str, str] | None:
        if depth > 6:
            return None
        if isinstance(value, str):
            text = value.strip()
            if text[:1] in "{[":
                try:
                    return walk(json.loads(text), depth + 1)
                except ValueError:
                    return None
            return None
        if isinstance(value, dict):
            access, refresh = value.get("accessToken"), value.get("refreshToken")
            if isinstance(access, str) and isinstance(refresh, str) and access and refresh:
                return {"access_token": access.strip(), "refresh_token": refresh.strip()}
            # Prefer the website's main session when the whole store is pasted.
            ordered = sorted(value.items(), key=lambda kv: kv[0] != "baseSSO")
            for _key, item in ordered:
                found = walk(item, depth + 1)
                if found:
                    return found
        if isinstance(value, list):
            for item in value:
                found = walk(item, depth + 1)
                if found:
                    return found
        return None

    return walk(text)


def vodafone_contract_options(roles: list[dict]) -> dict[str, dict[str, Any]]:
    """Selectable customer codes (BANs) of a Vodafone login -> stored contract dict."""
    options: dict[str, dict[str, Any]] = {}
    for role in roles:
        if str(role.get("entityClass") or "").upper() != "BAN":
            continue
        ban = role.get("ban") if isinstance(role.get("ban"), dict) else {}
        code = str(ban.get("crmBanFaId") or "").strip()
        if not code or code in options:
            continue
        status = str(ban.get("billingBanBaStatus") or "").upper()
        if status and status not in ("O", "OPEN", "ACTIVE"):
            continue
        role_name = str(role.get("roleName") or "")
        kind = "fixed" if "fixed" in role_name.lower() else "mobile"
        product = "TV & internet" if kind == "fixed" else "Mobile"
        options[code] = {
            "id": code,
            "kind": kind,
            "product": product,
            "name": f"Vodafone {product}",
            "label": f"{product} ({code})",
        }
    return options


def vodafone_date(value: Any) -> date | None:
    """ISO timestamps in UTC; shifted by 3 h to land on the Romanian calendar day."""
    if isinstance(value, str) and "T" in value:
        try:
            moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return to_date(value)
        if moment.tzinfo is not None:
            return datetime.fromtimestamp(moment.timestamp() + 3 * 3600, tz=UTC).date()
        return moment.date()
    return to_date(value)


def _vf_amount(node: Any) -> float | None:
    if isinstance(node, dict):
        return _money(node.get("value"))
    return _money(node)


def parse_vodafone_bills(raw: dict[str, Any], today: date) -> dict[str, Any]:
    """Normalise the customerBill list (newest six bills) of one customer code.

    ``paymentStatus`` is not reliable (paid bills read PARTIALLY_PAID), so what
    is still owed comes from ``leftToPay`` and the account balance.
    """
    out = empty_contract()
    bills = as_list(raw.get("bills"), "content", "data")
    if not bills:
        return out
    bills = sorted(bills, key=lambda b: vodafone_date(b.get("billDate")) or date.min, reverse=True)
    newest = bills[0]

    out["last_invoice_amount"] = _vf_amount(newest.get("amountDue"))
    out["last_invoice_issue_date"] = vodafone_date(newest.get("billDate"))
    out["last_invoice_due_date"] = vodafone_date(newest.get("paymentDueDate"))
    number = newest.get("billNo") or newest.get("id")
    out["last_invoice_number"] = str(number) if number else None

    account = newest.get("financialAccount") if isinstance(newest.get("financialAccount"), dict) else {}
    balances = account.get("accountBalance") if isinstance(account.get("accountBalance"), list) else []
    balance = None
    for item in balances:
        if isinstance(item, dict):
            balance = _vf_amount(item.get("amount"))
            if balance is not None:
                break

    def left(bill: dict) -> float | None:
        return _vf_amount(bill.get("leftToPay"))

    unpaid = [b for b in bills if (left(b) or 0) > 0.009]
    if balance is None and any(left(b) is not None for b in bills):
        balance = round(sum(left(b) or 0 for b in bills), 2)
    out["balance"] = balance
    out["unpaid_invoices"] = len(unpaid)

    newest_left = left(newest)
    if newest_left is not None:
        out["last_invoice_paid"] = newest_left <= 0.009
    elif balance is not None:
        out["last_invoice_paid"] = balance <= 0.009

    if unpaid or (balance or 0) > 0.009:
        dues = [d for d in (vodafone_date(b.get("paymentDueDate")) for b in unpaid) if d]
        out["next_due_date"] = min(dues) if dues else out["last_invoice_due_date"]
    out["days_until_due"] = days_between(today, out["next_due_date"])
    return out
