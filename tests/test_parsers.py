"""Unit tests for the pure response parsers (no Home Assistant needed)."""

from __future__ import annotations

import importlib.util
from datetime import date
from pathlib import Path

_PATH = Path(__file__).parents[1] / "custom_components" / "romania_utilities" / "parsers.py"
_spec = importlib.util.spec_from_file_location("ru_parsers", _PATH)
p = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(p)

TODAY = date(2026, 11, 13)


# ── helpers ──

def test_to_float_formats():
    assert p.to_float("443,90") == 443.90
    assert p.to_float("1.234,56") == 1234.56
    assert p.to_float("1234.56") == 1234.56
    assert p.to_float("12,00 lei") == 12.0
    assert p.to_float(7) == 7.0
    assert p.to_float("") is None
    assert p.to_float(None) is None
    assert p.to_float(True) is None


def test_to_date_formats():
    assert p.to_date("21.11.2026") == date(2026, 11, 21)
    assert p.to_date("21/11/2026") == date(2026, 11, 21)
    assert p.to_date("20261121") == date(2026, 11, 21)
    assert p.to_date("2026-11-21T00:00:00.000+02:00") == date(2026, 11, 21)
    assert p.to_date("nonsense") is None
    assert p.to_date(None) is None


# ── E·ON ──

EON_RAW = {
    "contract": {"accountContract": "002100000002", "utilityType": "02"},
    "dashboard": {"balance": {"balance": "245,30"}},
    "unpaid": {
        "list": [
            {"invoiceNumber": "F2", "issuedValue": "245,30", "emissionDate": "2026-11-03",
             "maturityDate": "2026-11-17"},
        ]
    },
    "paid": [
        {"invoiceNumber": "F1", "issuedValue": "198,10", "emissionDate": "2026-10-02",
         "maturityDate": "2026-10-16"},
    ],
    "meter_index": {
        "readingPeriod": {"startDate": "2026-11-20", "endDate": "2026-11-27", "inPeriod": False},
        "indexDetails": {"devices": [{"indexes": [
            {"code": "R", "currentValue": 4521, "sentAt": "2026-10-22"},
        ]}]},
    },
    "graphic": {"consumption": [
        {"year": 2026, "month": 9, "consumptionValue": 40},
        {"year": 2026, "month": 10, "consumptionValue": 85.5},
        {"year": 2025, "month": 12, "consumptionValue": 300},
    ]},
    "prosum_balance": None,
}


def test_eon_contract_normalised():
    out = p.parse_eon_contract(EON_RAW, TODAY)
    assert set(out) == set(p.NORMALISED_KEYS)
    assert out["balance"] == 245.30
    assert out["last_invoice_number"] == "F2"
    assert out["last_invoice_amount"] == 245.30
    assert out["last_invoice_issue_date"] == date(2026, 11, 3)
    assert out["last_invoice_due_date"] == date(2026, 11, 17)
    assert out["last_invoice_paid"] is False
    assert out["unpaid_invoices"] == 1
    assert out["next_due_date"] == date(2026, 11, 17)
    assert out["days_until_due"] == 4
    assert out["consumption_unit"] == "m³"
    assert out["consumption_last_month"] == 85.5
    assert out["consumption_ytd"] == 125.5
    assert out["reading_window_start"] == date(2026, 11, 20)
    assert out["reading_window_end"] == date(2026, 11, 27)
    assert out["reading_window_open"] is False
    assert out["last_index"] == 4521
    assert out["last_index_date"] == date(2026, 10, 22)
    assert out["injected_index"] is None


def test_eon_all_paid_and_missing_parts():
    raw = {**EON_RAW, "unpaid": {"list": []}, "meter_index": None, "graphic": None,
           "dashboard": {"total": 0}}
    out = p.parse_eon_contract(raw, TODAY)
    assert out["balance"] == 0
    assert out["unpaid_invoices"] == 0
    assert out["last_invoice_number"] == "F1"
    assert out["last_invoice_paid"] is True
    assert out["days_until_due"] is None
    assert out["reading_window_open"] is None


def test_eon_prosumer_register():
    raw = {**EON_RAW, "meter_index": {"indexDetails": {"devices": [{"indexes": [
        {"code": "R", "currentValue": 100}, {"code": "P", "currentValue": 900},
    ]}]}}, "prosum_balance": {"balance": "-50,00"}}
    out = p.parse_eon_contract(raw, TODAY)
    assert out["last_index"] == 100
    assert out["injected_index"] == 900
    assert out["prosumer_balance"] == -50.0


def test_eon_flatten_collective_contract():
    items = [
        {"contractDetails": {"accountContract": "009900000001"},
         "subContracts": [
             {"contractDetails": {"accountContract": "002100000002", "utilityType": "02"}},
             {"contractDetails": {"accountContract": "002200000003", "utilityType": "01"}},
         ]},
        {"accountContract": "002100000004"},
    ]
    flat = p.eon_flatten_contracts(items)
    numbers = [p.eon_contract_label(i)[0] for i in flat]
    assert numbers == ["009900000001", "002100000002", "002200000003", "002100000004"]
    assert flat[1]["_parent"] == "009900000001"


# ── Hidroelectrica ──

def _wrap(data=None, **result):
    return {"responsestatus": 1, "status_code": 200, "result": {"Data": data, **result}}


HIDRO_RAW = {
    "bill": {"result": {"billamount": "443,90", "rembalance": "443,90",
                        "invoicenumber": "ID_05", "duedate": "20261121"}},
    "window": _wrap({"OpeningDate": "22", "ClosingDate": "26", "Is_Window_Open": "0"}),
    "history": _wrap([
        {"Date": "20/09/2025", "Index": 15000, "Registers": "1.8.0"},
        {"Date": "20/12/2025", "Index": 15400, "Registers": "1.8.0"},
        {"Date": "20/09/2026", "Index": 16500, "Registers": "1.8.0"},
        {"Date": "20/10/2026", "Index": 16866, "Registers": "1.8.0"},
        {"Date": "20/10/2026", "Index": 3000, "Registers": "1.8.0_P"},
    ]),
    "billing_history": {"result": {"objBillingHistoryEntity": None,
                                   "objBillingPaymentHistoryEntity": [
                                       {"channel": "Comp ANRE", "paymentDate": "15/06/2026",
                                        "amount": "120,50"},
                                       {"channel": "Card", "paymentDate": "15/07/2026",
                                        "amount": "300,00"},
                                   ]}},
}


def test_hidro_account_normalised():
    out = p.parse_hidro_account(HIDRO_RAW, TODAY)
    assert set(out) == set(p.NORMALISED_KEYS)
    assert out["balance"] == 443.90
    assert out["last_invoice_amount"] == 443.90
    assert out["last_invoice_number"] == "ID_05"
    assert out["last_invoice_due_date"] == date(2026, 11, 21)
    assert out["last_invoice_paid"] is False
    assert out["unpaid_invoices"] == 1
    assert out["days_until_due"] == 8
    assert out["reading_window_start"] == date(2026, 11, 22)
    assert out["reading_window_end"] == date(2026, 11, 26)
    assert out["reading_window_open"] is False
    assert out["last_index"] == 16866
    assert out["consumption_last_month"] == 366
    assert out["consumption_ytd"] == 1466
    assert out["injected_index"] == 3000
    assert out["compensation_ytd"] == 120.50


def test_hidro_paid_and_window_rolls_to_next_month():
    raw = {**HIDRO_RAW,
           "bill": {"result": {"billamount": "200,00", "rembalance": "0,00", "duedate": "20261020"}},
           "window": _wrap({"OpeningDate": "02", "ClosingDate": "06", "Is_Window_Open": "0"})}
    out = p.parse_hidro_account(raw, TODAY)
    assert out["unpaid_invoices"] == 0
    assert out["last_invoice_paid"] is True
    assert out["days_until_due"] is None
    assert out["reading_window_start"] == date(2026, 12, 2)
    assert out["reading_window_end"] == date(2026, 12, 6)


def test_hidro_accounts():
    resp = _wrap({"Table1": [{"UtilityAccountNumber": "8000000001", "AccountNumber": "A1",
                              "Pod": "RO1", "BpNumber": "B1"}],
                  "Table2": [{"UtilityAccountNumber": "8000000001"}]})
    accounts = p.hidro_accounts(resp)
    assert len(accounts) == 1
    assert accounts[0]["uan"] == "8000000001"
    assert accounts[0]["pod"] == "RO1"


def test_empty_responses_never_raise():
    assert p.parse_eon_contract({}, TODAY) == p.empty_contract()
    out = p.parse_hidro_account({}, TODAY)
    assert out["consumption_unit"] == "kWh"
    assert out["balance"] is None


def test_eon_kind_and_unit_codes():
    assert p.eon_kind({"utilityType": "01"}) == "Electricity"
    assert p.eon_kind({"utilityType": "02"}) == "Gas"
    assert p.eon_kind({"utilityType": "00"}) == "Duo"
    assert p.eon_unit({"utilityType": "01"}, {"um": "KWH"}) == "kWh"
    assert p.eon_unit({"utilityType": "01"}, {"um": "M3"}) == "m³"
    assert p.eon_unit({"utilityType": "02"}, None) == "m³"
    assert p.eon_unit({"utilityType": "01"}, None) == "kWh"


def test_eon_contract_options_names():
    items = [{"contractDetails": {"accountContract": "009900000001", "utilityType": "00"},
              "subContracts": [{"contractDetails": {"accountContract": "002200000003",
                                                    "utilityType": "01", "productName": "Duo"}}]}]
    opts = p.eon_contract_options(items)
    assert opts["002200000003"]["name"] == "E·ON Electricity 002200000003"
    assert opts["002200000003"]["parent"] == "009900000001"
    assert "sub-contract of 009900000001" in opts["002200000003"]["label"]
    assert opts["009900000001"]["kind"] == "Duo"


def test_hidro_last_invoice_from_history_when_paid():
    raw = {**HIDRO_RAW,
           "bill": {"result": {"billamount": "0,00", "rembalance": "0,00", "duedate": "20261113"}},
           "billing_history": {"result": {"objBillingHistoryEntity": [
               {"amount": "150,20", "invoiceDate": "2026-09-14", "dueDate": "2026-09-29", "invoiceId": "A"},
               {"amount": "180,75", "invoiceDate": "2026-10-14", "dueDate": "2026-10-29", "invoiceId": "B"},
           ], "objBillingPaymentHistoryEntity": None}}}
    out = p.parse_hidro_account(raw, TODAY)
    assert out["last_invoice_amount"] == 180.75
    assert out["last_invoice_issue_date"] == date(2026, 10, 14)
    assert out["last_invoice_due_date"] == date(2026, 10, 29)
    assert out["last_invoice_number"] == "B"
    assert out["last_invoice_paid"] is True
    assert out["unpaid_invoices"] == 0


# ── e-bloc ──

EBLOC_RAW = {
    "info": {"1": {"datorie": "18755", "luna_afisata": "2026-10", "ultima_zi_plata": "2026-11-27",
                   "citire_contoare_start": "2026-11-01", "citire_contoare_end": "2026-11-04",
                   "contoare_citite": "1", "nr_pers_afisat": "2"}},
    "months": {"1": {"status": "ok", "luna": "2026-10", "citiri_contoare_inceput": "2026-11-01",
                     "citiri_contoare_sfarsit": "2026-11-04", "open": "1"}},
    "stat": {"0": {"status": "ok"},
             "1": {"luna": "2026-10", "suma": "4055", "coloana": "Apă rece"},
             "2": {"luna": "2026-10", "suma": "14700", "coloana": "Fond de reparaţii"},
             "3": {"luna": "2026-09", "suma": "9999", "coloana": "Apă rece"}},
    "meters": {"1": {"status": "ok", "id_contor": "0", "index_vechi": "0", "index_nou": "0"},
               "2": {"status": "ok", "id_contor": "900", "titlu": "AR 1", "index_vechi": "1234000",
                     "index_nou": "1234204", "data": "2026-11-03"}},
}


def test_ebloc_apartment_normalised():
    out = p.parse_ebloc_apartment(EBLOC_RAW, TODAY)
    assert set(out) == set(p.NORMALISED_KEYS)
    assert out["balance"] == 187.55
    assert out["maintenance_total"] == 187.55
    assert out["last_invoice_amount"] == 187.55
    assert out["list_month"] == date(2026, 10, 1)
    assert out["last_invoice_number"] == "2026-10"
    assert out["last_invoice_due_date"] == date(2026, 11, 27)
    assert out["unpaid_invoices"] == 1
    assert out["days_until_due"] == 14
    # 1–4 Nov has passed on 13 Nov: next window is projected to 1–4 Dec.
    assert out["reading_window_start"] == date(2026, 12, 1)
    assert out["reading_window_end"] == date(2026, 12, 4)
    assert out["reading_window_open"] is False
    assert out["index_submitted"] is True
    assert out["meters"] == [{"id": "900", "title": "AR 1", "index": 1234.204,
                              "consumption": 0.204, "reading_date": date(2026, 11, 3),
                              "submitted": True}]
    assert out["last_index"] == 1234.204
    assert out["consumption_last_month"] == 0.204
    assert out["consumption_unit"] == "m³"


def test_ebloc_index_not_submitted_shows_last_index():
    meters = {"2": {"status": "ok", "id_contor": "900", "titlu": "AR 1", "index_vechi": "30938",
                    "index_nou": "", "data": "2026-12-08"}}
    out = p.parse_ebloc_apartment({**EBLOC_RAW, "meters": meters}, TODAY)
    assert out["meters"] == [{"id": "900", "title": "AR 1", "index": 30.938, "consumption": None,
                              "reading_date": None, "submitted": False}]
    assert out["last_index"] == 30.938
    assert out["consumption_last_month"] is None


def test_ebloc_paid_and_open_window():
    raw = {**EBLOC_RAW, "info": {"1": {**EBLOC_RAW["info"]["1"], "datorie": "0",
                                       "citire_contoare_start": "2026-11-12",
                                       "citire_contoare_end": "2026-11-15"}}}
    out = p.parse_ebloc_apartment(raw, TODAY)
    assert out["balance"] == 0
    assert out["unpaid_invoices"] == 0
    assert out["days_until_due"] is None
    assert out["reading_window_open"] is True


def test_ebloc_contract_options():
    opts = p.ebloc_contract_options([{"asoc": "11", "id_ap": "7", "titlu": "Ap. 3", "asoc_name": "Bloc A"}])
    assert opts["11_7"]["name"] == "e-bloc Ap. 3"
    assert opts["11_7"]["label"] == "Bloc A · Ap. 3"


# ── Orange ──

ORANGE_SUBSCRIBERS = [
    {"msisdn": "0740000001", "status": "ACTIVE", "subscriberType": "POSTPAY",
     "subscriptionName": "Abonament Fun", "profileId": "P1", "subscriberId": "S1"},
    {"msisdn": "0740000002", "status": "ACTIVE", "subscriberType": "PREPAY",
     "profileId": "P2", "subscriberId": "S2"},
    {"msisdn": "0740000003", "status": "INACTIVE", "subscriberType": "POSTPAY"},
    {"msisdn": "FIX0001", "status": "ACTIVE", "subscriberType": "FIXED_INTERNET",
     "commercialName": "Internet Fibra", "profileId": "P1", "subscriberId": "S4"},
]


def test_orange_contract_options_keep_billable_postpaid_only():
    options = p.orange_contract_options(ORANGE_SUBSCRIBERS)
    assert list(options) == ["0740000001", "FIX0001"]
    assert options["0740000001"]["profile_id"] == "P1"
    assert options["0740000001"]["subscriber_id"] == "S1"
    assert options["FIX0001"]["label"] == "Internet Fibra (FIX0001)"


def test_orange_unpaid_invoice():
    raw = {
        "invoice_info": {"data": {
            "customerNumber": "C1",
            "invoiceInfo": {"lastBillIssuedAmount": "61,50", "lastBillIssueDate": "2026-11-03"},
            "lastBill": {"dueDate": "2026-11-23", "reference": "INV-9"},
            "balanceData": {"serviceBalanceAmount": 61.5},
        }},
        "history": {"data": [
            {"msisdn": "0740000001", "reference": "INV-9", "issuedAmount": 61.5,
             "issueDate": "2026-11-03", "dueDate": "2026-11-23", "serviceBalanceAmount": 61.5},
            {"msisdn": "0740000001", "reference": "INV-8", "issuedAmount": 60.0,
             "issueDate": "2026-10-03", "dueDate": "2026-10-23", "serviceBalanceAmount": 0},
            {"msisdn": "0749999999", "reference": "OTHER", "issueDate": "2026-11-04",
             "serviceBalanceAmount": 10},
        ]},
    }
    out = p.parse_orange_subscriber(raw, "0740000001", TODAY)
    assert out["last_invoice_amount"] == 61.5
    assert out["last_invoice_issue_date"] == date(2026, 11, 3)
    assert out["last_invoice_due_date"] == date(2026, 11, 23)
    assert out["last_invoice_number"] == "INV-9"
    assert out["balance"] == 61.5
    assert out["unpaid_invoices"] == 1
    assert out["last_invoice_paid"] is False
    assert out["next_due_date"] == date(2026, 11, 23)
    assert out["days_until_due"] == 10


def test_orange_paid_from_history_with_epoch_dates():
    # 2026-10-03 00:00 and 2026-10-23 00:00 Europe/Bucharest, in epoch ms.
    raw = {"invoice_info": {"data": {"balanceData": {"serviceBalanceAmount": "0"}}},
           "history": {"data": [{"reference": "INV-8", "issuedAmount": "60",
                                 "issueDate": 1790978400000, "dueDate": 1792706400000,
                                 "serviceBalanceAmount": 0}]}}
    out = p.parse_orange_subscriber(raw, "0740000001", TODAY)
    assert out["last_invoice_amount"] == 60.0
    assert out["last_invoice_issue_date"] == date(2026, 10, 3)
    assert out["last_invoice_due_date"] == date(2026, 10, 23)
    assert out["balance"] == 0.0
    assert out["unpaid_invoices"] == 0
    assert out["last_invoice_paid"] is True
    assert out["next_due_date"] is None


def test_orange_empty_reply():
    out = p.parse_orange_subscriber({"invoice_info": None, "history": None}, "x", TODAY)
    assert out["balance"] is None and out["unpaid_invoices"] is None


def test_orange_unpaid_count_uses_status_not_repeated_balance():
    # Real replies repeat the account balance on every history item.
    hist = [{"issueDate": f"2026-{m:02d}-02T00:00:00", "issuedAmount": 29.6299991607666,
             "dueDate": None, "serviceBalanceAmount": 29.6299991607666, "msisdn": None,
             "status": "neachitata" if m == 12 else "achitata"} for m in range(1, 13)]
    raw = {"invoice_info": {"data": {
               "invoiceInfo": {"lastBillIssuedAmount": 29.6299991607666,
                               "lastBillIssueDate": "2026-12-02T00:00:00"},
               "lastBill": {"dueDate": "2026-12-16T00:00:00"},
               "balanceData": {"serviceBalanceAmount": 29.6299991607666}}},
           "history": {"data": hist, "itemCount": 12}}
    out = p.parse_orange_subscriber(raw, "FIX0001", date(2026, 12, 4))
    assert out["unpaid_invoices"] == 1
    assert out["balance"] == 29.63
    assert out["last_invoice_amount"] == 29.63
    assert out["next_due_date"] == date(2026, 12, 16)
    assert out["days_until_due"] == 12


def test_eon_last_index_from_invoiced_reading_with_type():
    # Issue #1: no submission in progress, so readingDate is null and the
    # last index, its date and its type come from oldValue / oldDate / oldReadingType.
    raw = {**EON_RAW, "meter_index": {
        "readingPeriod": {"startDate": "2026-12-08", "endDate": "2026-12-14",
                          "startDateDistributor": "2026-12-08", "endDateDistributor": "2026-12-14",
                          "inPeriod": False},
        "indexDetails": {"devices": [{"indexes": [
            {"code": "R", "oldValue": 1234, "oldDate": "2026-11-03", "oldReadingType": "01",
             "readingType": "01", "readingDate": None, "currentValue": None},
        ]}]},
    }}
    out = p.parse_eon_contract(raw, TODAY)
    assert out["last_index"] == 1234
    assert out["last_index_date"] == date(2026, 11, 3)
    assert out["last_index_type"] == "distributor"
    assert out["last_index_type_code"] == "01"
    assert out["distributor_window_start"] == date(2026, 12, 8)
    assert out["distributor_window_end"] == date(2026, 12, 14)


def test_eon_last_index_submitted_self_reading_and_unknown_codes():
    submitted = {"code": "ME", "oldValue": 1129, "oldDate": "2026-11-03", "oldReadingType": "02",
                 "currentValue": 1197, "sentAt": "2026-12-02 10:51:00", "readingType": "03",
                 "readingDate": None}
    assert p.eon_last_reading(submitted) == (1197.0, date(2026, 12, 2), "self_reading", "03")
    estimated = {"oldValue": 50, "oldDate": "2026-10-03", "oldReadingType": "07"}
    assert p.eon_last_reading(estimated) == (50.0, date(2026, 10, 3), "07", "07")
    assert p.eon_last_reading({"oldValue": 9, "oldDate": "2026-10-03", "oldReadingType": "02"})[2] == "self_reading"
    assert p.eon_last_reading(None) == (None, None, None, None)


# ── Vodafone ──

def _vf_bill(bill_date, due, amount, left, balance=0.0):
    return {
        "id": "x1", "billNo": "123", "billDate": bill_date, "paymentDueDate": due,
        "nextBillDate": "2026-12-14T08:00:00.000+00:00",
        "amountDue": {"value": amount, "unit": "lei"}, "leftToPay": {"value": left, "unit": "lei"},
        "paymentStatus": "PARTIALLY_PAID",
        "financialAccount": {"accountBalance": [{"amount": {"value": balance, "unit": "lei"}}]},
    }


def test_vodafone_session_formats():
    import json
    pair = {"accessToken": "AAA", "refreshToken": "RRR"}
    want = {"access_token": "AAA", "refresh_token": "RRR"}
    assert p.parse_vodafone_session(json.dumps(pair)) == want
    assert p.parse_vodafone_session("  " + json.dumps(pair) + "\n") == want
    # The whole redux-persist store: JSON strings inside JSON, baseSSO preferred.
    store = {"auth": json.dumps({"anonymous": {"accessToken": "X", "refreshToken": "Y"},
                                 "baseSSO": pair}), "_persist": "{}"}
    assert p.parse_vodafone_session(json.dumps(store)) == want
    assert p.parse_vodafone_session("hello") is None
    assert p.parse_vodafone_session('{"accessToken": "A"}') is None
    assert p.parse_vodafone_session(None) is None


def test_vodafone_contract_options():
    roles = [
        {"roleName": "Fixed Contract Owner", "entityClass": "Customer"},
        {"roleName": "Fixed Contract Owner", "entityClass": "BAN",
         "ban": {"crmBanFaId": "111", "billingBanBaStatus": "O"}},
        {"roleName": "Contract Owner", "entityClass": "BAN",
         "ban": {"crmBanFaId": "222", "billingBanBaStatus": "O"}},
        {"roleName": "Contract Owner", "entityClass": "BAN",
         "ban": {"crmBanFaId": "333", "billingBanBaStatus": "C"}},
    ]
    options = p.vodafone_contract_options(roles)
    assert list(options) == ["111", "222"]
    assert options["111"]["kind"] == "fixed" and options["111"]["name"] == "Vodafone TV & internet"
    assert options["222"]["kind"] == "mobile" and options["222"]["label"] == "Mobile (222)"


def test_vodafone_date():
    assert p.vodafone_date("2026-11-14T08:00:00.000+00:00") == date(2026, 11, 14)
    # Romanian midnight written in UTC belongs to the next day.
    assert p.vodafone_date("2026-11-13T22:00:00.000+00:00") == date(2026, 11, 14)
    assert p.vodafone_date("2026-11-14") == date(2026, 11, 14)
    assert p.vodafone_date(None) is None


def test_vodafone_bills_all_paid():
    raw = {"bills": [
        _vf_bill("2026-10-14T07:00:00.000+00:00", "2026-10-28T08:00:00.000+00:00", 29.32, 0),
        _vf_bill("2026-11-14T08:00:00.000+00:00", "2026-11-28T08:00:00.000+00:00", 29.38, 0),
    ]}
    out = p.parse_vodafone_bills(raw, date(2026, 12, 4))
    assert out["last_invoice_amount"] == 29.38
    assert out["last_invoice_issue_date"] == date(2026, 11, 14)
    assert out["last_invoice_due_date"] == date(2026, 11, 28)
    assert out["balance"] == 0
    assert out["unpaid_invoices"] == 0
    assert out["last_invoice_paid"] is True
    assert out["next_due_date"] is None and out["days_until_due"] is None


def test_vodafone_bills_unpaid():
    raw = {"bills": [
        _vf_bill("2026-12-14T08:00:00.000+00:00", "2026-12-28T08:00:00.000+00:00", 30.0, 30.0, 30.0),
        _vf_bill("2026-11-14T08:00:00.000+00:00", "2026-11-28T08:00:00.000+00:00", 29.38, 0, 30.0),
    ]}
    out = p.parse_vodafone_bills(raw, date(2026, 12, 20))
    assert out["balance"] == 30.0
    assert out["unpaid_invoices"] == 1
    assert out["last_invoice_paid"] is False
    assert out["next_due_date"] == date(2026, 12, 28)
    assert out["days_until_due"] == 8


def test_vodafone_bills_empty():
    out = p.parse_vodafone_bills({"bills": None}, TODAY)
    assert out["balance"] is None and out["last_invoice_amount"] is None


def test_ebloc_monthly_water_history():
    months = {"1": {"luna": "2026-10", "citiri_contoare_sfarsit": "2026-11-05"},
              "2": {"luna": "2026-09", "citiri_contoare_sfarsit": "2026-10-05"},
              "3": {"luna": "2026-08", "citiri_contoare_sfarsit": "2026-09-05"},
              "4": {"luna": "2026-07", "citiri_contoare_sfarsit": "2026-08-05"}}
    def reply(cold_old, cold_new, hot_old, hot_new):
        # e-bloc's own "data" is today's date, never the reading date.
        return {"1": {"id_contor": "0"},
                "2": {"id_contor": "1", "titlu": "RAR Buc", "tip": "1",
                      "index_vechi": cold_old, "index_nou": cold_new, "data": "2026-12-08"},
                "3": {"id_contor": "2", "titlu": "RAC Buc", "tip": "2",
                      "index_vechi": hot_old, "index_nou": hot_new, "data": "2026-12-08"}}
    by_month = {
        "2026-10": reply("30938", "", "3734", ""),          # not submitted yet
        "2026-09": reply("29900", "30938", "3500", "3734"),
        "2026-08": reply("28500", "", "3400", ""),          # skipped month
        "2026-07": reply("27000", "28000", "3300", "3400"),
    }
    rows = p.ebloc_monthly_water(months, by_month)
    assert [r["month"] for r in rows] == ["2026-07", "2026-09"]
    assert rows[0]["date"] == date(2026, 8, 5) and rows[1]["date"] == date(2026, 10, 5)
    # Each reading covers the time since the previous one (the first: since the month before).
    assert rows[0]["since"] == date(2026, 7, 6) and rows[1]["since"] == date(2026, 8, 5)
    assert rows[0]["cold_used"] == 1.0 and rows[0]["hot_used"] == 0.1
    # September carries August too: 28000 -> 30938.
    assert rows[1]["cold_used"] == 2.938 and rows[1]["hot_used"] == 0.334
    assert rows[1]["cold_index"] == 30.938


def test_ebloc_monthly_water_replaced_meter():
    months = {"1": {"luna": "2026-09", "citiri_contoare_sfarsit": "2026-10-05"},
              "2": {"luna": "2026-08", "citiri_contoare_sfarsit": "2026-09-05"}}
    by_month = {
        "2026-08": {"2": {"id_contor": "1", "titlu": "RAR WC", "index_vechi": "90000", "index_nou": "91000"}},
        "2026-09": {"2": {"id_contor": "1", "titlu": "RAR WC", "index_vechi": "0", "index_nou": "500"}},
    }
    rows = p.ebloc_monthly_water(months, by_month)
    assert [r["cold_used"] for r in rows] == [1.0, 0.5]
