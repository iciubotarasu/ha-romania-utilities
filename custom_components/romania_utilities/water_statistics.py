"""e-bloc: monthly cold / hot water as long-term statistics for the Energy dashboard.

The meters are read once a month. Each reading's water is spread evenly over
the hours since the previous reading, so the Energy dashboard shows a daily
average instead of one spike a month. The first run imports every
month e-bloc still lists; later runs only append months newer than the last
row, so a month dropping off e-bloc's list never shifts older totals.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta
from typing import Any

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticData, StatisticMetaData
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
)
from homeassistant.const import UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .ebloc_api import EblocClient, _rows
from .parsers import ebloc_monthly_water

try:  # 2025.x+: mean_type replaced has_mean
    from homeassistant.components.recorder.models import StatisticMeanType
except ImportError:  # pragma: no cover - older cores
    StatisticMeanType = None  # type: ignore[assignment]

_LOGGER = logging.getLogger(__name__)

KINDS = {"cold": "apă rece", "hot": "apă caldă"}
RECENT_MONTHS = 6  # months re-read on a normal update (context for skipped months)


def statistic_id(contract: dict[str, Any], kind: str) -> str:
    return f"{DOMAIN}:ebloc_{contract['asoc']}_{contract['id_ap']}_{kind}_water"


def _metadata(contract: dict[str, Any], kind: str, title: str) -> StatisticMetaData:
    meta: dict[str, Any] = {
        "has_sum": True,
        "name": f"{title} {KINDS[kind]}",
        "source": DOMAIN,
        "statistic_id": statistic_id(contract, kind),
        "unit_of_measurement": UnitOfVolume.CUBIC_METERS,
        "unit_class": "volume",
    }
    if StatisticMeanType is not None:
        meta["mean_type"] = StatisticMeanType.NONE
    else:  # pragma: no cover
        meta["has_mean"] = False
    return meta  # type: ignore[return-value]


def _start(day: date) -> datetime:
    """Local midnight of the reading day, as the hour the row belongs to."""
    return dt_util.as_utc(datetime.combine(day, time(0), tzinfo=dt_util.get_default_time_zone()))


async def async_update_water_statistics(
    hass: HomeAssistant, client: EblocClient, contract: dict[str, Any], raw: dict[str, Any]
) -> dict[str, Any]:
    """Import new water months; returns a short status for diagnostics."""
    recorder = get_instance(hass)
    last: dict[str, dict[str, Any] | None] = {}
    for kind in KINDS:
        sid = statistic_id(contract, kind)
        rows = await recorder.async_add_executor_job(
            get_last_statistics, hass, 1, sid, False, {"sum", "state"}
        )
        last[kind] = rows[sid][0] if rows.get(sid) else None

    months = [str(r["luna"]) for r in _rows(raw.get("months")) if r.get("luna")]
    backfill = all(v is None for v in last.values())
    wanted = months if backfill else months[:RECENT_MONTHS]
    replies: dict[str, Any] = {}
    for month in wanted:
        if month == (months[0] if months else None) and raw.get("meters") is not None:
            replies[month] = raw["meters"]  # already fetched for the meter sensors
            continue
        replies[month] = await client.fetch_meters(contract["asoc"], contract["id_ap"], month)

    readings = ebloc_monthly_water(raw.get("months"), replies)
    title = contract.get("name") or "e-bloc"
    status: dict[str, Any] = {"months_read": len(replies), "backfill": backfill}
    hour = timedelta(hours=1)
    for kind in KINDS:
        previous = last[kind]
        total = float(previous["sum"]) if previous and previous.get("sum") is not None else 0.0
        # Rows already stored end at the hour before this boundary.
        boundary = (
            dt_util.utc_from_timestamp(float(previous["start"])) + hour if previous else None
        )
        rows: list[StatisticData] = []
        for reading in readings:
            used = reading[f"{kind}_used"]
            if used is None:
                continue
            end = _start(reading["date"])
            begin = _start(reading["since"])
            if boundary is not None:
                if end <= boundary:
                    continue  # already imported
                begin = max(begin, boundary)
            hours = int((end - begin) / hour)
            if hours <= 0:
                continue
            index = reading[f"{kind}_index"]
            step = used / hours
            for n in range(hours):
                total += step
                row = StatisticData(start=begin + n * hour, sum=round(total, 4))
                if index is not None:
                    row["state"] = round(index - used + step * (n + 1), 4)
                rows.append(row)
            boundary = end
        if rows:
            async_add_external_statistics(hass, _metadata(contract, kind, title), rows)
        status[kind] = {"new_rows": len(rows), "total": round(total, 3)}
    return status
