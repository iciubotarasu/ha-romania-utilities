"""Orange: fixed-line history fallback and invoice PDF text parsing (no Home Assistant needed)."""

from __future__ import annotations

import importlib.util
from datetime import date
from pathlib import Path

_PATH = Path(__file__).parents[1] / "custom_components" / "romania_utilities" / "parsers.py"
_spec = importlib.util.spec_from_file_location("ru_parsers_orange", _PATH)
p = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(p)

TODAY = date(2026, 12, 8)

# Text as pypdf extracts it from an "Internet si TV" invoice (personal data removed).
FIXED_TEXT = """Ultima zi de plata: 21.12.2026
Factura Internet si TV
Numar factura: JAT000000001
Referinta interna: 0200000001
Data facturii: 07.12.2026
Cod abonat: 0400000000
Numar Orange:
     Linie Servicii Fixe: 200000000001
servicii
 rate produse
 Sumar cont
0,00
0,00
Sold la data emiterii
facturii curente (LEI) 0,00 Factura curenta
(LEI) 634,37
servicii
rate produse
446,95
187,42
634,37
446,95
187,42
Perioada Valoarea in lei
fara T.V.A.
 Detalii factura curenta
Abonamente
Abonament TV prin Cablu   (1) 29,43
Optiune IP Fix   (1) 06.12.26 - 05.01.27 9,18
Optiune HBO   (1) 06.12.26 - 05.01.27 13,78
Abonament Fibra   (1) 129,98
Total abonamente 182,37
Diverse
Chirie STB / CAM CI+ 9,18
Chirie STB / CAM CI+ supl 9,18
Chirie Internet Box Wi-Fi 9,18
Total diverse 27,54
Reduceri
Reducere optiune HBO 06.12.26 - 05.01.27 -13,78
Red chirie STB / CAM CI+ supl -9,18
Reducere chirie STB / CAM CI+ -9,18
Red Chirie Internet Box Wi-Fi -9,18
Reducere abonament TV Cablu -13,78
Reducere abonament Fibra -55,11
Total reduceri -110,21
Curs de schimb: 5,4672 lei/euro, conform prevederilor din Clauze Contractuale de Baza.
Total fara TVA (21%)
TVA (21%)
99,70
20,94
Total factura 200000000001 120,64
Pagina 1 din 3
"""

# A mobile invoice with amounts outside the VAT base and a consumption summary.
MOBILE_TEXT = """Ultima zi de plata: 21.12.2026
Factura
Numar factura: JAT000000002
Referinta interna: 5200000002
Data facturii: 07.12.2026
Detalii factura curenta
Abonamente
Abonament Fun 06.12.26 - 05.01.27 29,43
Restit. Abonament Fun 06.12.26 - 05.01.27 -27,55
Total abonamente 1,88
Costuri suplimentare 06.11.26 - 05.12.26
Servicii digitale interactive (ex. jocuri) 32,80
Colectare in numele tertilor 32,80
Total costuri suplimentare 65,60
Curs de schimb: 5,4672 lei/euro, conform prevederilor din Clauze Contractuale de Baza.
Total fara TVA (21%)
TVA (21%)
Total sume neincluse în baza de impozitare TVA
34,68
7,28
32,80
Total factura 0740000002 74,76
Sumar Consum
Incluse Disponibile Utilizate din Reportate
06.11.26-05.12.26 disponibile 06.12.26-05.01.27
Trafic national date (MB) 10.240 10.240 10.240 0
min internationale UE 100'00" 100'00" 09'35" 00'00"
Pagina 1 din 1
"""


def test_fixed_invoice_items_and_totals():
    inv = p.parse_orange_invoice_text(FIXED_TEXT)
    assert inv["reference"] == "0200000001"
    assert inv["issue_date"] == date(2026, 12, 7)
    assert inv["total"] == 120.64 and inv["net"] == 99.70 and inv["vat"] == 20.94
    assert inv["outside_vat"] == 0.0
    assert inv["exchange_rate"] == 5.4672
    assert len(inv["items"]) == 13
    assert round(sum(i["amount"] for i in inv["items"]), 2) == 99.70
    assert inv["account"] == {
        "previous_balance": 0.0,
        "current_invoice": 634.37,
        "services": 446.95,
        "installments": 187.42,
        "total_due": 634.37,
    }


def test_fixed_invoice_split_tv_internet():
    inv = p.parse_orange_invoice_text(FIXED_TEXT)
    tv = p.orange_invoice_values(inv, None, "tv")
    internet = p.orange_invoice_values(inv, None, "internet")
    assert tv["service_amount"] == 18.94
    assert internet["service_amount"] == 101.70
    assert round(tv["service_amount"] + internet["service_amount"], 2) == 120.64
    assert round(tv["invoice_subscriptions"] + tv["invoice_discounts"], 2) == 18.94
    assert {i["name"] for i in tv["invoice_items"]} >= {"Abonament TV prin Cablu", "Optiune HBO"}


def test_mobile_invoice_outside_vat_and_consumption():
    inv = p.parse_orange_invoice_text(MOBILE_TEXT)
    assert inv["outside_vat"] == 32.80
    values = p.orange_invoice_values(inv, None)
    assert values["service_amount"] == 74.76
    assert values["invoice_extras"] == round(32.80 * 1.21 + 32.80, 2)
    assert values["invoice_subscriptions"] == round((29.43 - 27.55) * 1.21, 2)
    assert values["data_used_mb"] == 10240
    assert values["eu_minutes_used"] == 9.58
    assert "account_total_due" not in values


def test_discount_removed_against_previous_invoice():
    now = p.parse_orange_invoice_text(FIXED_TEXT.replace("Reducere abonament Fibra -55,11\n", ""))
    before = p.parse_orange_invoice_text(FIXED_TEXT)
    internet = p.orange_invoice_values(now, before, "internet")
    assert internet["discounts_removed"] == ["Reducere abonament Fibra"]
    assert internet["discounts_changed"] is True
    tv = p.orange_invoice_values(now, before, "tv")
    assert tv["discounts_changed"] is False


def test_fibre_and_tv_borrow_the_fixed_line_invoice():
    history = {"data": [
        {"msisdn": "200000000001", "reference": "0200000000", "issueDate": "2026-12-07T00:00:00",
         "issuedAmount": 0.0, "status": "achitata", "hasDetailedInvoice": True},
        {"msisdn": "0740000003", "reference": "5200000003", "issueDate": "2026-12-07T00:00:00",
         "issuedAmount": 54.5, "status": "neachitata", "hasDetailedInvoice": True},
        {"msisdn": "200000000001", "reference": "0200000001", "issueDate": "2026-12-07T00:00:00",
         "issuedAmount": 120.64, "status": "neachitata", "hasDetailedInvoice": False},
        {"msisdn": "200000000001", "reference": "0199999999", "issueDate": "2026-11-07T00:00:00",
         "issuedAmount": 121.01, "status": "achitata", "hasDetailedInvoice": False},
    ]}
    raw = {
        "invoice_info": {"data": {
            "invoiceInfo": {"lastBillIssuedAmount": 0.0, "lastBillIssueDate": "2026-12-07T00:00:00"},
            "lastBill": {"reference": None, "dueDate": "2026-12-21T00:00:00"},
            "balanceData": {"serviceBalanceAmount": 0.0},
            "customerNumber": "0400000000",
        }},
        "history": history,
    }
    out = p.parse_orange_subscriber(raw, "230000000001", TODAY)
    assert out["last_invoice_amount"] == 120.64
    assert out["last_invoice_number"] == "0200000001"
    assert p.orange_invoice_refs(raw, "230000000001") == ("0200000001", "0199999999")
    assert p.orange_invoice_refs(raw, "0740000003") == ("5200000003", None)
    assert p.orange_customer(raw) == "0400000000"


def test_orange_service_and_account_owner():
    contracts = [
        {"id": "0740000001", "kind": "POSTPAY"},
        {"id": "210000000001", "kind": "Fixed_TV_Line"},
        {"id": "230000000001", "kind": "Broadband"},
    ]
    assert [p.orange_service(c) for c in contracts] == [None, "tv", "internet"]
    assert p.orange_account_contract(contracts) == "230000000001"
    assert p.orange_account_contract(contracts[:1]) == "0740000001"


def test_exchange_rate_drift_is_not_a_reduced_discount():
    before = p.parse_orange_invoice_text(FIXED_TEXT)
    drift = p.parse_orange_invoice_text(FIXED_TEXT.replace("-55,11", "-55,02"))
    assert p.orange_invoice_values(drift, before, "internet")["discounts_reduced"] == []
    halved = p.parse_orange_invoice_text(FIXED_TEXT.replace("-55,11", "-27,55"))
    values = p.orange_invoice_values(halved, before, "internet")
    assert values["discounts_reduced"] == ["Reducere abonament Fibra"]
    assert values["discounts_changed"] is True


def test_live_balances_with_installments():
    raw = {"invoice_info": {"data": {"balanceData": {
        "totalBalanceAmount": 634.37, "serviceBalanceAmount": 446.95,
        "installmentsBalanceAmount": 187.42}}}, "history": None}
    out = p.parse_orange_subscriber(raw, "0740000001", TODAY)
    assert (out["balance"], out["balance_installments"], out["balance_total"]) == (446.95, 187.42, 634.37)
    raw["invoice_info"]["data"]["balanceData"] = {"totalBalanceAmount": 84.47,
                                                  "serviceBalanceAmount": 84.47,
                                                  "installmentsBalanceAmount": None}
    out = p.parse_orange_subscriber(raw, "0740000001", TODAY)
    assert out["balance_installments"] == 0.0 and out["balance_total"] == 84.47
