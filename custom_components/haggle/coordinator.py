"""DataUpdateCoordinator for haggle.

Poll cycle (per AGL-API-FINDINGS.md section 3):
  - Hourly (30-min) series: daily, for yesterday. Don't poll today -- empty.
  - The Daily endpoint is not fetched (AglClient has no Daily method).

Historical data (past intervals) is pushed to HA's recorder via
async_add_external_statistics() rather than a live state update. This
ensures the Energy dashboard attributes consumption to the interval it
actually occurred in, not to the time of the poll.

Backfill strategy: first install pulls up to BACKFILL_DAYS of history, but
throttled to BACKFILL_CHUNK_DAYS per 24 h poll so we don't hammer the AGL
BFF on startup. Smart endpoint selection per day: days inside the current
billing period use Current/Hourly; older days use Previous/Hourly.

Once initial backfill is complete, every poll re-fetches the trailing
REWINDOW_DAYS so AGL's day-late AEMO backfills self-heal — a slot first
returned as a placeholder is overwritten once AGL has the real read. The
recorder is idempotent on (statistic_id, start), so the overwrite is safe.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import math
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import TYPE_CHECKING, Any, NamedTuple

from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util

from .agl.client import (
    AGLAuthError,
    AGLError,
    AGLRateLimitError,
    AGLTransportError,
)

# Single numeric-guard implementation (#241) — a local near-duplicate had drifted.
from .agl.parser import (
    agl_api_tz,
    agl_reported_timestamp,
    safe_float,
    tz_for_address,
)
from .const import (
    BACKFILL_CHUNK_DAYS,
    BACKFILL_DAYS,
    BACKFILL_INTER_REQUEST_DELAY,
    BAND_MODE_DERIVED,
    BAND_MODE_FLAT,
    BAND_MODE_HELD,
    BAND_MODE_INVALID,
    BAND_MODE_LEGACY,
    BAND_MODE_SUSPENDED,
    BAND_VOCAB,
    CONF_LOCAL_TZ,
    CONF_SOLAR_HEAL,
    CONF_SOLAR_STALL_SPANS,
    CONF_TARIFF_BANDS_APPLIED,
    CONF_TZ_REALIGN,
    DEFAULT_POLL_INTERVAL_HOURS,
    DOMAIN,
    ISSUE_LEARN_MORE_URL,
    ISSUE_TARIFF_BANDS_INVALID,
    ISSUE_TARIFF_BANDS_LEGACY,
    ISSUE_TARIFF_BANDS_SUSPENDED,
    ISSUE_TARIFF_LEARN_MORE_URL,
    ISSUE_TZ_HISTORY_BEFORE_REALIGN,
    ISSUE_TZ_REALIGN_GAVE_UP,
    MAX_BAND_HISTORY,
    MAX_POLL_INTERVAL_HOURS,
    MAX_SOLAR_HEAL_ATTEMPTS,
    MAX_STALL_SPAN_RECORDS,
    MAX_TZ_REALIGN_ATTEMPTS,
    MAX_TZ_REALIGN_HALTS,
    MIN_POLL_INTERVAL_HOURS,
    OPT_POLL_INTERVAL_HOURS,
    OPT_SOLAR_STATISTICS_ENABLED,
    OPT_TARIFF_BANDS,
    RECORDER_DRAIN_TIMEOUT,
    RETRY_INTERVAL_ON_ERROR,
    REWINDOW_DAYS,
    SOLAR_HEAL_DONE,
    SOLAR_HEAL_PENDING,
    SOLAR_STALL_GIVE_UP_CYCLES,
    STAT_CONSUMPTION,
    STAT_COST,
    STAT_GENERATION,
    STAT_GENERATION_CREDIT,
    TARIFF_LABELS,
    TARIFF_MODE_FLAT,
    TARIFF_OFFPEAK,
    TARIFF_PEAK,
    TARIFF_SHOULDER,
    TARIFF_SUPEROFFPEAK,
    TARIFF_TZ_HOLD_MAX_CYCLES,
    TOU_BANDS,
    TOU_SERIES_TARIFFS,
    TZ_REALIGN_COMPLETE,
    TZ_REALIGN_CONSUMPTION,
    TZ_REALIGN_DAYS,
    TZ_REALIGN_DONE,
    TZ_REALIGN_GAVE_UP,
    TZ_REALIGN_GENERATION,
    TZ_REALIGN_HISTORY_SCAN_DAYS,
    TZ_REALIGN_MAX_SHIFT,
    TZ_REALIGN_PENDING,
    TZ_REALIGN_REASON_FRESH_INSTALL,
    TZ_REALIGN_REASON_NOT_AFFECTED,
    TZ_REALIGN_REASON_UNSUPPORTED_SHIFT,
    TZ_REALIGN_SHIFT_SCAN_DAYS,
    TZ_REALIGN_SKIPPED,
)
from .tariff_windows import (
    RATE_BANDS,
    Table,
    band_of,
    band_profile,
    compile_table,
    desired_rate_bands,
    fingerprint,
    validate,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Mapping

    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

    from .agl.client import AglClient
    from .agl.models import IntervalReading

_LOGGER = logging.getLogger(__name__)

# Lower bound for the reach-back baseline lookup (#114). Earlier than any
# possible recorder row, so a series whose last stored hour predates the normal
# look-back window is still found. Bounded ABOVE at the fetch cutoff by the
# caller, so it never reads a sum from inside the rewindow being rewritten.
_EARLIEST_HISTORY = datetime(1970, 1, 1, tzinfo=UTC)

# One AGL interval. An hourly statistics key holds the slots starting at
# `key` and `key + _SLOT`; in a half-hour zone those can be different
# contract-local days (the local-midnight straddle bucket, #292 A4).
_SLOT = timedelta(minutes=30)
_HOUR = timedelta(hours=1)

# Float slack for the stale-key fill's per-day energy-conservation guard
# (#300). Batch and stored totals are sums of the same AGL floats, so a
# genuine convention re-key matches to ~1e-12; anything past this is lost
# energy, not rounding.
_CONSERVATION_SLACK_KWH = 1e-6


def _money(label: str | None) -> str:
    """Strip an AGL display-money label ("$1,234.56", "+ $7.43") to a numeric
    string; "" for missing/blank. A leading "-" survives on purpose so the
    negative-value guard downstream fires rather than being defeated here.
    """
    return (label or "").replace("$", "").replace(",", "").replace("+", "").strip()


def _clamped_poll_interval(options: Mapping[str, Any]) -> timedelta:
    """Read OPT_POLL_INTERVAL_HOURS, clamped to [MIN, MAX] (#228).

    Defensive clamp in addition to the options-flow vol.Range: covers an
    entry.options value ever set outside the options flow (e.g. hand-edited).
    """
    raw = options.get(OPT_POLL_INTERVAL_HOURS, DEFAULT_POLL_INTERVAL_HOURS)
    try:
        hours = int(raw)
    except TypeError, ValueError:
        hours = DEFAULT_POLL_INTERVAL_HOURS
    hours = max(MIN_POLL_INTERVAL_HOURS, min(MAX_POLL_INTERVAL_HOURS, hours))
    return timedelta(hours=hours)


def _dedupe_slots(intervals: list[IntervalReading]) -> list[IntervalReading]:
    """One meter reading per 30-min slot, last-wins.

    A slot can appear twice in one multi-day batch — day D's response
    carrying a row inside the trailing-slack window that day D+1's response
    then also returns — and both hourly aggregators SUM everything they are
    given, so within a single import a duplicated slot silently inflates the
    statistics (consumption/cost/ToU AND generation/credit — Codex pass-3
    and pass-4 P1s, PR #266; the recorder's idempotent overwrite only
    dedupes ACROSS imports, not within one). Last-wins: days are fetched in
    chronological order, so the later day's response is authoritative for
    its own slots. Shared by _import_intervals and _import_generation so
    the two paths cannot drift apart again.
    """
    by_slot: dict[datetime, IntervalReading] = {}
    for r in intervals:
        by_slot[r.dt] = r
    return list(by_slot.values())


def _iso_date(raw: object) -> date | None:
    """A persisted ISO date, or None when absent/malformed (hand-edited data)."""
    if not isinstance(raw, str):
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _iso_instant(raw: object) -> datetime | None:
    """A persisted ISO instant (UTC when naive), or None when absent/malformed."""
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


# Hourly buckets of one consumption batch: (hour_cons, hour_cost, band_cons,
# band_cost, bands_this_batch) — see HaggleCoordinator._bucket_hourly.
type _HourlyBuckets = tuple[
    dict[datetime, float],
    dict[datetime, float],
    dict[str, dict[datetime, float]],
    dict[str, dict[datetime, float]],
    set[str],
]

# Generation-stage gate verdicts for the timezone re-alignment (#292 PR2b).
_GATE_RUN = "run"
_GATE_WAIT = "wait"
_GATE_SKIP = "skip"


class _RealignSweep(NamedTuple):
    """One cycle's timezone history re-alignment stage (#292 PR2b).

    ``series`` is the stage (TZ_REALIGN_CONSUMPTION / _GENERATION) whose
    range is replaced by ``(start, yesterday)`` this cycle; ``start`` is the
    effective sweep start, max(frozen floor, today - TZ_REALIGN_DAYS) (C6).
    ``normal`` is the range that series would have fetched on a normal cycle
    — an incomplete stage degrades to exactly that (C1). ``ignore`` holds
    the #154 stall-span days a generation stage never counts as failures.
    """

    series: str
    start: date
    normal: tuple[date, date] | None
    ignore: frozenset[date] = frozenset()


class _BandPlan(NamedTuple):
    """One cycle's tariff-band attribution snapshot (#141).

    Resolved ONCE per cycle in _fetch_and_import (after the overview has
    refined the contract zone) so an Options save mid-cycle cannot split one
    cycle across two configurations. ``mode`` is a BAND_MODE_* value;
    ``config`` is the validated canonical options value (None for legacy and
    invalid); ``table`` is set only when bands are derived; ``ever_configured``
    arms the BAND_VOCAB family and the partition-exact band fill (D7) — False
    keeps a never-configured entry on v0.5.0's exact write path (AC5).
    ``ever_derived`` (legacy mode only) says windows have written band series,
    which must stay written whatever AGL's tags say.
    """

    mode: str = BAND_MODE_LEGACY
    config: Mapping[str, Any] | None = None
    table: Table | None = None
    fingerprint: str | None = None
    ever_configured: bool = False
    ever_derived: bool = False
    error: str | None = None


_LEGACY_PLAN = _BandPlan()


def _has_derived_basis(history: Iterable[object]) -> bool:
    """Whether the applied-settings history has a tariff-windows record."""
    return any(
        isinstance(item, dict) and item.get("mode") == BAND_MODE_DERIVED
        for item in history
    )


class _SeriesPick(NamedTuple):
    """The readings and value one statistics series sums (#292 PR2b R1).

    ``tariff`` is None for an aggregate series (every reading), else the ToU
    band whose readings it holds; ``cost`` selects ``cost_aud`` (cost,
    feed-in credit) over ``kwh``. Lets the floor-junction re-emit subtract
    and add back exactly what each series holds of the moved slots.
    """

    tariff: str | None = None
    cost: bool = False

    def members(self, readings: Iterable[IntervalReading]) -> list[IntervalReading]:
        """The readings this series holds."""
        return [r for r in readings if self.tariff in (None, r.rate_type)]

    def total(self, readings: Iterable[IntervalReading]) -> float:
        """This series' value summed over ``readings``."""
        return sum(r.cost_aud if self.cost else r.kwh for r in self.members(readings))


@dataclass(slots=True)
class _SweepBatches:
    """Everything one _fetch_range sweep collects before its import.

    ``marks`` records, per swept day, the length of each reading list BEFORE
    that day's fetch, so an incomplete re-alignment stage can keep exactly
    the days a normal cycle would have fetched (#292 PR2b, C1).
    ``*_skipped`` are the days a per-day AGL error skipped (never halts).
    """

    cons: list[IntervalReading] = field(default_factory=list)
    solar: list[IntervalReading] = field(default_factory=list)
    fetched_solar_days: list[date] = field(default_factory=list)
    cons_reading_days: set[date] = field(default_factory=set)
    solar_reading_days: set[date] = field(default_factory=set)
    cons_skipped: set[date] = field(default_factory=set)
    solar_skipped: set[date] = field(default_factory=set)
    marks: list[tuple[date, int, int]] = field(default_factory=list)


@dataclass
class HaggleData:
    """Typed coordinator data returned from _async_update_data."""

    consumption_period_kwh: float
    consumption_period_cost_aud: float
    bill_projection_aud: float | None
    unit_rate_aud_per_kwh: float | None
    supply_charge_aud_per_day: float | None
    latest_cumulative_kwh: float  # for the TOTAL_INCREASING sensor
    # ToU extras, defaulted to keep the dataclass backward-compatible.
    # active_tariffs gates conditional ToU rate-sensor registration; empty on a
    # flat-rate contract so those sensors never appear.
    active_tariffs: frozenset[str] = frozenset()
    unit_rate_peak_aud_per_kwh: float | None = None
    unit_rate_offpeak_aud_per_kwh: float | None = None
    unit_rate_shoulder_aud_per_kwh: float | None = None
    # Super Off-Peak rate (#141): only ever a configured rate (the plan
    # heuristic has no such band). rate_sources maps each rate band to
    # "configured" | "plan" | "none" (the sensor's `rate_source` attribute).
    unit_rate_superoffpeak_aud_per_kwh: float | None = None
    rate_sources: dict[str, str] = field(default_factory=dict)
    # Coverage attributes for the consumption_period sensor (#214). Sourced
    # from AGL's own bill-summary endpoint (consumption_period_kwh above),
    # which AGL computes itself and is NEVER locally truncated — so these are
    # always equal to each other and to bill_start once populated. None only
    # before the very first successful refresh (consumption_period_kwh is
    # always a float thereafter, never None).
    consumption_period_start: date | None = None
    consumption_period_covered_from: date | None = None
    # Solar extras — has_solar gates conditional generation-sensor
    # registration; False on non-solar contracts so those sensors never appear.
    has_solar: bool = False
    latest_generation_kwh: float = 0.0
    latest_generation_credit_aud: float = 0.0
    # Bill-period solar totals (match the AGL app's "Sold To Grid" tile).
    # None until the generation series has backfilled to the current rewindow
    # — publishing a mid-backfill partial would show numbers that can't match
    # the app (the exact confusion reported on #128 for beta.1).
    generation_period_kwh: float | None = None
    generation_period_credit_aud: float | None = None
    # Coverage attributes for the generation_period / generation_period_credit
    # sensors (#214). generation_period_start is bill_start (None until
    # published, same gate as the totals above). covered_from is the earliest
    # date actually included in the window computed by
    # _get_generation_period_totals — equal to generation_period_start unless
    # the generation series' stored history starts later than bill_start (the
    # documented quarterly-bill-longer-than-BACKFILL_DAYS limitation), in
    # which case generation_period_truncated is True and covered_from
    # reflects the true (later) start of the covered data rather than the
    # nominal bill start.
    generation_period_start: date | None = None
    generation_period_covered_from: date | None = None
    generation_period_truncated: bool = False
    # Solar feed-in tariff (AUD/kWh) from the plan's gstExclusiveRates.
    feed_in_rate_aud_per_kwh: float | None = None


class HaggleCoordinator(DataUpdateCoordinator[HaggleData]):
    """Fetches AGL data and drives statistics import."""

    config_entry: ConfigEntry[object]

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry[object],
        client: AglClient,
        contract_number: str,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=_clamped_poll_interval(entry.options),
            config_entry=entry,
        )
        self.client = client
        self.contract_number = contract_number
        self._latest_cumulative_kwh: float = 0.0
        # ToU bands (peak/offpeak/shoulder) known to have statistics for this
        # contract. Monotonic within a process; seeded from stored rows each
        # cycle so it survives restarts. Drives rate-sensor registration and
        # the schedule-reload-on-growth path in _maybe_reload_for_new_tariffs.
        self._active_tou_bands: set[str] = set()
        self._prev_active_tou_bands: set[str] = set()
        # Solar feed-in state. has_solar comes from /v3/overview each cycle;
        # _prev_has_solar drives the reload-when-solar-appears path.
        self._has_solar: bool = False
        self._prev_has_solar: bool = False
        # AGL's bill forecast from /v3/overview (#253); sticky across a FAILED
        # fetch only — a successful fetch assigns, including to empty.
        self._bill_projection_label: str = ""
        self._latest_generation_kwh: float = 0.0
        self._latest_generation_credit: float = 0.0
        # Last-seen bill period start — surfaced in diagnostics so period-vs-app
        # mismatch reports can be reasoned about without asking the user.
        self.last_bill_start: date | None = None
        # (chunk-start-iso, zero-progress cycle count) for the normal-path
        # backfill give-up (#154). In-memory by design — see _track_solar_stall.
        self._solar_stall: tuple[str, int] | None = None
        # True when the last sweep was HALTED mid-chunk (429/transport) —
        # _async_update_data schedules the #155 fast retry off this instead of
        # waiting a full day for the halted chunk (Codex on #157).
        self._sweep_halted: bool = False
        # (consumption, solar) days the last sweep skipped on a per-day AGL
        # error — the re-alignment's completion signal (#292 PR2b), same
        # side-channel pattern as _sweep_halted.
        self._sweep_skipped_days: tuple[frozenset[date], frozenset[date]] = (
            frozenset(),
            frozenset(),
        )
        # Tariff-band snapshot for this cycle (#141); legacy until the first
        # cycle resolves the options, so a direct _import_intervals caller
        # gets v0.5.0 behaviour.
        self._band_plan: _BandPlan = _LEGACY_PLAN
        # D6: consecutive cycles a configured entry held its consumption
        # import waiting for the contract zone (in-memory; restart resets).
        self._tz_hold_cycles = 0
        # True once the overview returned this contract with an address
        # tz_for_address cannot parse — the zone will never resolve.
        self._address_unparseable = False
        # The first hour of this cycle's consumption import (None = no
        # import), for the applied-settings history.
        self._last_cons_cutoff: datetime | None = None
        # Implied-price profile of the last consumption import (diagnostics).
        self.band_profile: dict[str, Any] | None = None
        # (kind, bands) of the ToU rate sensors sensor.py registered at the
        # last platform setup — the reload comparator (M4). None until then.
        self.rate_bands_registered: tuple[str, frozenset[str]] | None = None

    def _tariff_stat_ids(self, tariff: str) -> tuple[str, str]:
        """Return (consumption_id, cost_id) for a per-tariff series."""
        return (
            f"{DOMAIN}:{STAT_CONSUMPTION}_{tariff}_{self.contract_number}",
            f"{DOMAIN}:{STAT_COST}_{tariff}_{self.contract_number}",
        )

    def _generation_stat_ids(self) -> tuple[str, str]:
        """Return (generation_id, generation_credit_id) for the solar series."""
        return (
            f"{DOMAIN}:{STAT_GENERATION}_{self.contract_number}",
            f"{DOMAIN}:{STAT_GENERATION_CREDIT}_{self.contract_number}",
        )

    def _configured_poll_interval(self) -> timedelta:
        """Live-read the user's poll-interval option (#228), clamped to [MIN, MAX]."""
        return _clamped_poll_interval(self.config_entry.options)

    async def _async_setup(self) -> None:
        """No-op: first-install backfill is handled incrementally in _fetch_and_import."""

    async def _async_update_data(self) -> HaggleData:
        """Fetch yesterday's intervals, import statistics, return sensor data.

        Failure-aware cadence (#155): a failed poll retries after
        RETRY_INTERVAL_ON_ERROR instead of silently waiting a full 24 h (a
        transient AGL error at poll time previously looked exactly like "the
        poll never ran" — #126). The 24 h cadence is restored on the next
        clean success. ConfigEntryAuthFailed is left alone — the reauth flow
        owns that path, and hammering a rejected token would not help.

        A cycle whose backfill sweep was HALTED (429 or transport failure)
        still returns data — the partial import is safe and the sensors keep
        their values — but schedules the fast retry too, so the halted chunk
        is re-fetched in 30 minutes rather than tomorrow (Codex on #157).
        """
        configured_interval = self._configured_poll_interval()
        try:
            data = await self._fetch_and_import()
        except AGLAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except AGLError as err:
            if self.update_interval != RETRY_INTERVAL_ON_ERROR:
                _LOGGER.info(
                    "Poll failed (%s); retrying in %s instead of %s",
                    err,
                    RETRY_INTERVAL_ON_ERROR,
                    configured_interval,
                )
                self.update_interval = RETRY_INTERVAL_ON_ERROR
            raise UpdateFailed(str(err)) from err
        if self._sweep_halted:
            if self.update_interval != RETRY_INTERVAL_ON_ERROR:
                _LOGGER.info(
                    "Backfill sweep halted mid-chunk; retrying in %s",
                    RETRY_INTERVAL_ON_ERROR,
                )
                self.update_interval = RETRY_INTERVAL_ON_ERROR
        elif self.update_interval != configured_interval:
            _LOGGER.info("Poll succeeded; restoring %s cadence", configured_interval)
            self.update_interval = configured_interval
        return data

    async def _fetch_and_import(self) -> HaggleData:
        """Core update: fetch missing intervals + trailing rewindow, return data."""
        stat_id_cons = f"{DOMAIN}:{STAT_CONSUMPTION}_{self.contract_number}"

        # Fetch live sensor data first — summary gives bill_start for endpoint selection.
        summary = await self.client.async_get_usage_summary(self.contract_number)
        plan = await self.client.async_get_plan(self.contract_number)
        await self._refresh_from_overview()
        # Tariff-band snapshot (#141): after the overview (which settles
        # tz_is_contract), before any import — one configuration per cycle.
        band_plan = self._band_plan = self._resolve_band_plan()

        bill_start = self.last_bill_start = summary.start

        # Resume point comes from the consumption stat. The cost stat is written
        # in lockstep, and every cumulative-sum baseline is now looked up inside
        # _import_intervals (against the earliest fetched-interval hour), so the
        # cost stat's last row is no longer needed here.
        last_cons_sum, last_cons_date = await self._get_last_stat(stat_id_cons)

        # AGL `dateTime` slots are UTC once the parser has undone AGL's Sydney
        # conversion (#292); using `date.today()` (OS local time) would skew
        # the fetch range by a day around midnight in non-UTC zones.
        today = datetime.now(UTC).date()
        yesterday = today - timedelta(days=1)

        # Seed the sensor with the most-recent known cumulative; _fetch_range
        # bumps it forward when the import produces new rows.
        self._latest_cumulative_kwh = last_cons_sum or 0.0

        # Each series resolves its own fetch range from its own resume point,
        # chunk-capped independently. A single consumption-derived range would
        # starve a generation series added by upgrade: consumption is caught up,
        # so the range never reaches further back than the trailing rewindow and
        # the older BACKFILL_DAYS of solar history would never arrive.
        cons_range = self._chunked_range(
            self._resolve_fetch_start(today, last_cons_date), yesterday
        )

        # Pre-fetch generation resume state. last_gen_date also gates the
        # bill-period totals below: reading it BEFORE the fetch guarantees the
        # rows behind the bill_start baseline were committed in an earlier
        # cycle, not queued in the recorder by this one.
        solar_range, heal_ctx, last_gen_date = await self._prepare_solar_cycle(
            today, yesterday
        )

        # Mark which ToU bands already have stored statistics so the per-tariff
        # series are emitted only for a contract that has been seen using ToU
        # (flat-rate contracts stay on the aggregate series alone). The
        # per-tariff baseline sums themselves are resolved in _import_intervals.
        self._active_tou_bands |= await self._get_stored_tou_bands()

        # One-off timezone history re-alignment (#292 PR2b): a pending stage
        # replaces ITS series' range with the un-chunked window, the other
        # series keeps its normal chunk/rewindow. Planned after the solar
        # cycle, so a heal sweeping this cycle always wins it.
        realign = await self._plan_tz_realign(
            today,
            yesterday,
            last_cons_date,
            last_gen_date,
            heal_ctx,
            normal=(cons_range, solar_range),
        )
        cons_range, solar_range = self._realign_ranges(
            realign, cons_range, solar_range, yesterday
        )
        if band_plan.mode == BAND_MODE_HELD:
            # D6: a configured entry must never write band rows in the wrong
            # zone, and suspending only the bands would leave a permanent
            # hole once the zone resolves. Skip the consumption import
            # outright (no request): its resume point stays behind and the
            # normal rewindow/big-gap logic re-fetches the days later.
            cons_range = None

        fetch_complete = await self._fetch_with_heal_accounting(
            cons_range,
            solar_range,
            bill_start,
            heal_ctx,
            track_stall=self._should_track_stall(
                heal_ctx, solar_range, last_gen_date, realign
            ),
            today=today,
            realign=realign,
        )
        realign_complete = await self._settle_tz_realign(realign, today, last_gen_date)
        self._settle_band_cycle(band_plan)

        # Extract rates from plan.
        unit_rate_aud: float | None = None
        for rate in plan.unit_rates:
            if rate.get("type") == "c/kWh":
                cents = safe_float(rate.get("price"))
                unit_rate_aud = cents / 100.0
                break

        supply_charge_aud: float | None = None
        if plan.supply_charge_cents_per_day:
            supply_charge_aud = plan.supply_charge_cents_per_day / 100.0

        # Per-tariff rates (AUD/kWh): the configured rate, else the plan
        # heuristic (#90), else None (`unavailable`), never a misleading 0.0.
        band_rates, rate_sources = self._band_rates(band_plan, plan.tou_unit_rates)

        feed_in_cents = plan.feed_in_rate_cents_per_kwh
        feed_in_rate_aud = feed_in_cents / 100.0 if feed_in_cents is not None else None

        # Bill-period solar totals — after the fetch so this cycle's rows are
        # included in the in-memory latest sums. On a heal cycle the rewritten
        # pre-bill_start rows are still in the recorder's async write queue,
        # so a live baseline read would over-count (Codex P2 on #150). Rather
        # than blanking the sensors for the whole cycle, a COMPLETE sweep
        # drains the queue first and then reads through the proven totals
        # path (#152) — the sensors show the healed number the same cycle the
        # heal finishes. Incomplete sweep or drain timeout → stay suppressed
        # (`unknown`); a wrong number is worse than a blank one here.
        generation_period_kwh: float | None = None
        generation_period_credit: float | None = None
        generation_period_start: date | None = None
        generation_period_covered_from: date | None = None
        generation_period_truncated: bool = False
        # A persisted PENDING heal proves the stored chain is incomplete even
        # on a cycle that planned no sweep (e.g. solar writes frozen via
        # options, CO-10.3) — publishing totals from it would be a standing
        # undercount. A wrong number is worse than a blank one.
        # Frozen solar writes (options, CO-10.3) suppress the period totals
        # outright: with planning skipped, the heal DETECTOR never runs, so an
        # unhealed leading hole may exist with no pending record to prove it —
        # publishing would be a standing undercount. A wrong number is worse
        # than a blank one. (This also covers the persisted-PENDING case.)
        # When enabled, the gate is unchanged: no sweep in flight, or a
        # completed-and-drained sweep (#152) — the shortcut stays scoped to
        # cycles where a sweep actually ran. A generation re-alignment stage
        # rewrites pre-bill_start rows exactly like a heal (#292 PR2b).
        publish_period = await self._publish_period_gate(
            heal_ctx, fetch_complete, realign, realign_complete
        )
        if self._has_solar and publish_period:
            (
                generation_period_kwh,
                generation_period_credit,
                generation_period_covered_from,
                generation_period_truncated,
            ) = await self._get_generation_period_totals(
                bill_start, last_gen_date, today
            )
            if generation_period_kwh is not None:
                generation_period_start = bill_start

        # A new ToU band (or solar newly detected) appearing after first
        # refresh means sensors need to be added; schedule a loop-safe reload.
        self._maybe_reload_for_new_tariffs()

        # Parse bill-period totals.
        projection: float | None = None
        # safe_float here is the single bounded implementation from
        # agl.parser (#241) — the unbounded local copy stays deleted.
        period_kwh = safe_float(summary.consumption_kwh)
        period_cost = safe_float(_money(summary.cost_label))
        # /v3/overview only (#253). No usage-summary fallback: that response
        # carries no additionalLabel to key on, so a fallback is unguardable —
        # a solar summary value would sail past the label check straight into
        # this sensor (review finding). The field has never been observed at
        # the summary endpoint (blank in every release v0.1.0..v0.4.0).
        proj_label = _money(self._bill_projection_label)
        if proj_label:
            projection = safe_float(proj_label)

        return HaggleData(
            consumption_period_kwh=period_kwh,
            consumption_period_cost_aud=period_cost,
            bill_projection_aud=projection,
            unit_rate_aud_per_kwh=unit_rate_aud,
            supply_charge_aud_per_day=supply_charge_aud,
            latest_cumulative_kwh=self._latest_cumulative_kwh,
            active_tariffs=frozenset(self._active_tou_bands),
            unit_rate_peak_aud_per_kwh=band_rates[TARIFF_PEAK],
            unit_rate_offpeak_aud_per_kwh=band_rates[TARIFF_OFFPEAK],
            unit_rate_shoulder_aud_per_kwh=band_rates[TARIFF_SHOULDER],
            unit_rate_superoffpeak_aud_per_kwh=band_rates[TARIFF_SUPEROFFPEAK],
            rate_sources=rate_sources,
            # AGL computes period_kwh itself over the FULL nominal bill
            # period, so the covered window is never locally truncated —
            # period_start and covered_from are always bill_start (#214).
            consumption_period_start=bill_start,
            consumption_period_covered_from=bill_start,
            has_solar=self._has_solar,
            latest_generation_kwh=self._latest_generation_kwh,
            latest_generation_credit_aud=self._latest_generation_credit,
            generation_period_kwh=generation_period_kwh,
            generation_period_credit_aud=generation_period_credit,
            generation_period_start=generation_period_start,
            generation_period_covered_from=generation_period_covered_from,
            generation_period_truncated=generation_period_truncated,
            feed_in_rate_aud_per_kwh=feed_in_rate_aud,
        )

    @staticmethod
    def _should_track_stall(
        heal_ctx: tuple[date, int] | None,
        solar_range: tuple[date, date] | None,
        last_gen_date: date | None,
        realign: _RealignSweep | None,
    ) -> bool:
        """Whether this cycle's solar sweep feeds the #154 stall detector.

        Only chunks strictly BEYOND the last stored generation day: the
        trailing rewindow deliberately overlaps existing rows, and give-up
        markers written over real data would corrupt the cumulative chain
        (Codex on #157). Heal sweeps have their own attempt accounting, and
        so does a generation re-alignment stage (#292 PR2b, C9): its window
        may start exactly at last_gen_date + 1, and must never become
        give-up markers.
        """
        if heal_ctx is not None or solar_range is None:
            return False
        if realign is not None and realign.series == TZ_REALIGN_GENERATION:
            return False
        return last_gen_date is None or solar_range[0] > last_gen_date

    async def _publish_period_gate(
        self,
        heal_ctx: tuple[date, int] | None,
        fetch_complete: bool,
        realign: _RealignSweep | None,
        realign_complete: bool,
    ) -> bool:
        """Whether the bill-period solar totals may publish this cycle.

        A cycle that rewrites pre-bill_start generation rows — a heal sweep,
        or a generation re-alignment stage (#292 PR2b) — publishes only once
        that rewrite COMPLETED and the recorder drained (#152); otherwise
        the queued rows would bias the bill_start baseline. Any other cycle
        publishes whenever solar writes are enabled.
        """
        rewrite = heal_ctx is not None or (
            realign is not None and realign.series == TZ_REALIGN_GENERATION
        )
        if not rewrite:
            return self._solar_writes_enabled()
        done = fetch_complete if heal_ctx is not None else realign_complete
        return done and await self._recorder_drained()

    def _resolve_band_plan(self) -> _BandPlan:
        """This cycle's tariff-band snapshot (#141), from entry.options.

        | options            | contract zone        | mode              |
        |--------------------|----------------------|-------------------|
        | absent             | either               | legacy_type       |
        | invalid            | either               | invalid (no band) |
        | windows / flat     | address-derived      | derived / flat    |
        | windows / flat     | HA fallback          | held_tz, then     |
        |                    |                      | suspended_tz (D6) |

        ``tz_is_contract is True`` is the identity check the #300 fill uses:
        bands are derived from contract-local wall-clock time, and the fill
        that retires re-attributed rows only runs on the contract zone.
        """
        self._last_cons_cutoff = None
        options = self.config_entry.options
        stored = self.config_entry.data.get(CONF_TARIFF_BANDS_APPLIED)
        history = stored if isinstance(stored, list) else []
        if OPT_TARIFF_BANDS not in options:
            self._tz_hold_cycles = 0
            return _BandPlan(
                ever_configured=bool(stored),
                ever_derived=_has_derived_basis(history),
            )
        config, error = validate(options[OPT_TARIFF_BANDS])
        if config is None:
            return _BandPlan(BAND_MODE_INVALID, ever_configured=True, error=error)
        fp = fingerprint(config)
        if not self._fill_active():
            mode = self._tz_hold_mode()
            return _BandPlan(mode, config, None, fp, ever_configured=True)
        self._tz_hold_cycles = 0
        if config["mode"] == TARIFF_MODE_FLAT:
            return _BandPlan(BAND_MODE_FLAT, config, None, fp, ever_configured=True)
        return _BandPlan(
            BAND_MODE_DERIVED, config, compile_table(config), fp, ever_configured=True
        )

    def _tz_hold_mode(self) -> str:
        """D6: hold the consumption import while the contract zone is unknown,
        at most TARIFF_TZ_HOLD_MAX_CYCLES consecutive cycles — or not at all
        for an address that cannot parse (permanent) — then write the
        aggregate only."""
        if self._address_unparseable or (
            self._tz_hold_cycles >= TARIFF_TZ_HOLD_MAX_CYCLES
        ):
            _LOGGER.warning(
                "Tariff windows are configured but the contract timezone is "
                "unknown; writing the aggregate statistics only, no band "
                "series (#141)"
            )
            return BAND_MODE_SUSPENDED
        self._tz_hold_cycles += 1
        _LOGGER.info(
            "Tariff windows are configured but the contract timezone is not "
            "known yet; holding the consumption import (cycle %d of %d, #141)",
            self._tz_hold_cycles,
            TARIFF_TZ_HOLD_MAX_CYCLES,
        )
        return BAND_MODE_HELD

    @staticmethod
    def _band_rates(
        band_plan: _BandPlan, plan_cents: Mapping[str, float]
    ) -> tuple[dict[str, float | None], dict[str, str]]:
        """Per-band unit rates (AUD/kWh) and their source (AC8).

        A configured rate wins; else the plan-text heuristic (#90, never for
        superoffpeak); else None and source "none". A flat config has no band
        rates at all.
        """
        config = band_plan.config
        flat = config is not None and config["mode"] == TARIFF_MODE_FLAT
        configured: Mapping[str, float] = (
            config.get("rates", {}) if config is not None else {}
        )
        rates: dict[str, float | None] = {}
        sources: dict[str, str] = {}
        for band in RATE_BANDS:
            cents = plan_cents.get(band)
            if flat:
                rates[band], sources[band] = None, "none"
            elif band in configured:
                rates[band], sources[band] = configured[band], "configured"
            elif cents is not None:
                rates[band], sources[band] = cents / 100.0, "plan"
            else:
                rates[band], sources[band] = None, "none"
        return rates, sources

    def _settle_band_cycle(self, band_plan: _BandPlan) -> None:
        """After the fetch: record the applied basis (normally already done by
        the import itself), sync the Repairs."""
        self._record_band_basis(band_plan)
        self._sync_tariff_issues(band_plan)

    def _record_band_basis(self, band_plan: _BandPlan) -> None:
        """Append the applied attribution basis of a consumption import.

        entry.data[CONF_TARIFF_BANDS_APPLIED] is the self-describing record
        of when each basis started: one ``{fingerprint, mode, from}`` entry
        per change, ``from`` the import's first hour (rows before it keep the
        previous attribution). A return to legacy is recorded only on an
        entry that has history, so a never-configured entry never gets one
        (AC5). Written like the heal record — no reload listener fires.
        """
        cutoff = self._last_cons_cutoff
        if cutoff is None:
            return
        stored = self.config_entry.data.get(CONF_TARIFF_BANDS_APPLIED)
        history = list(stored) if isinstance(stored, list) else []
        if band_plan.mode in (BAND_MODE_DERIVED, BAND_MODE_FLAT):
            fp, mode = band_plan.fingerprint, band_plan.mode
        elif band_plan.mode == BAND_MODE_LEGACY and history:
            fp, mode = BAND_MODE_LEGACY, BAND_MODE_LEGACY
        else:
            return
        last = history[-1] if history else None
        if isinstance(last, dict) and last.get("fingerprint") == fp:
            return
        history.append({"fingerprint": fp, "mode": mode, "from": cutoff.isoformat()})
        kept = history[-MAX_BAND_HISTORY:]
        if not _has_derived_basis(kept):
            # The cap must not forget that windows wrote band series
            # (_BandPlan.ever_derived): keep the latest such record.
            derived = [item for item in history if _has_derived_basis([item])]
            kept = derived[-1:] + kept[len(derived[-1:]) :]
        _LOGGER.info(
            "Tariff band settings changed (%s); band statistics re-derived from "
            "%s; earlier hours keep the previous attribution (#141)",
            mode,
            cutoff.isoformat(),
        )
        self.hass.config_entries.async_update_entry(
            self.config_entry,
            data={
                **self.config_entry.data,
                CONF_TARIFF_BANDS_APPLIED: kept,
            },
        )

    def _sync_tariff_issues(self, band_plan: _BandPlan) -> None:
        """Create/delete the three tariff Repairs issues idempotently (m9).

        - legacy: an unconfigured entry WITH band series is told AGL's tag is
          unreliable and where to configure windows (D1);
        - invalid: the stored settings failed validation (no band rows);
        - suspended: configured, but the contract zone never resolved, so
          only the aggregate is written (D6).
        Each is deleted as soon as its condition clears.
        """
        legacy = band_plan.mode == BAND_MODE_LEGACY and bool(self._active_tou_bands)
        for key, active in (
            (ISSUE_TARIFF_BANDS_LEGACY, legacy),
            (ISSUE_TARIFF_BANDS_INVALID, band_plan.mode == BAND_MODE_INVALID),
            (ISSUE_TARIFF_BANDS_SUSPENDED, band_plan.mode == BAND_MODE_SUSPENDED),
        ):
            issue_id = f"{key}_{self.config_entry.entry_id}"
            if not active:
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)
                continue
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                is_persistent=True,
                severity=ir.IssueSeverity.WARNING,
                translation_key=key,
                translation_placeholders={"entry": self.config_entry.title},
                learn_more_url=ISSUE_TARIFF_LEARN_MORE_URL,
            )

    async def _refresh_from_overview(self) -> None:
        """Update the solar flag and bill projection from /v3/overview.

        Sticky-on-failure: an overview error keeps the previous values rather
        than flapping the generation series off for one cycle. hasSolar never
        goes back to False once seen True in-process — retiring a solar system
        mid-contract is rare enough that a reload/restart picking it up is fine.

        The bill projection lives ONLY here (#253): the usage-summary endpoint
        does not carry `additionalLabelValue`, which is why the sensor read
        `unknown` in every release up to v0.5.0-beta.1. Unlike has_solar the
        projection is NOT sticky across a successful fetch: AGL withdraws the
        label (period end, solar contracts), and a stale dollar figure is a
        wrong number — worse than a blank one (#152 principle). Stickiness
        applies only to a FAILED fetch, via the early return below.
        """
        try:
            contracts = await self.client.async_get_overview()
        except AGLError as err:
            _LOGGER.debug(
                "Overview fetch failed; keeping has_solar=%s: %s", self._has_solar, err
            )
            return
        for contract in contracts:
            if contract.contract_number == self.contract_number:
                self._has_solar = self._has_solar or contract.has_solar
                # Assign, don't keep-on-empty: unlike has_solar (legitimately
                # monotonic), AGL withdraws the projection — e.g. at period
                # end — and a stale dollar figure is a wrong number, which the
                # repo treats as worse than a blank one (#152 principle;
                # review finding). Failure-stickiness is preserved by the
                # early return in the except block above.
                self._bill_projection_label = contract.bill_projection_label
                # The interval-timestamp window must be the CONTRACT's local
                # day, not the HA instance's: a Sydney contract managed from
                # a Brisbane HA host is off by 1 h during DST, and the strict
                # lower bound would then drop the day's first slots on every
                # fetch (Codex pass-3 P1, PR #266). Best source available is
                # the service address's state; HA's tz (set at client
                # construction) remains the fallback when it doesn't parse.
                # set_contract_tz (not a bare attribute assignment) also
                # flags the zone as address-derived, which is what licenses
                # the parser to undo AGL's Sydney conversion (#292); the key
                # is persisted so the NEXT setup starts corrected from its
                # first chunk, overview reachable or not (#268).
                # Executor: a zone the setup pre-warm did not cache reads
                # tzdata from disk on first ZoneInfo(key) (#298).
                tz = await self.hass.async_add_executor_job(
                    tz_for_address, contract.address
                )
                self._address_unparseable = tz is None
                if tz is not None:
                    self.client.set_contract_tz(tz)
                    self._persist_contract_tz(tz)
                return
        # HTTP-successful overview WITHOUT the configured contract (contract
        # removed from the account, or its contractNumber dropped as malformed
        # by the totality guards): nothing current supports the stored
        # projection, so clear it rather than showing it indefinitely (Codex
        # review finding on PR #261). has_solar deliberately stays sticky —
        # it gates whether the generation series is written at all, and
        # flapping it off on one odd payload would halt statistics writes.
        self._bill_projection_label = ""
        _LOGGER.debug(
            "Configured contract absent from overview; cleared bill projection"
        )

    def _persist_contract_tz(self, tz: tzinfo) -> None:
        """Store the address-derived zone key in entry.data when it changes.

        CONF_LOCAL_TZ is the contract-zone authority read by async_setup_entry
        (#268): without it every restart ran its first chunk on the HA zone
        until the overview cycle refined the client, and after #292 a wrong
        zone means shifted timestamps rather than a dropped slot. Written
        like the rotated refresh token / heal record — no reload listener
        fires. A zone without an IANA key (not a ZoneInfo) is not persisted;
        the in-memory client still uses it.
        """
        key = getattr(tz, "key", "")
        if key and self.config_entry.data.get(CONF_LOCAL_TZ) != key:
            self.hass.config_entries.async_update_entry(
                self.config_entry,
                data={**self.config_entry.data, CONF_LOCAL_TZ: key},
            )

    def _contract_tz(self) -> tzinfo:
        """The zone every contract-local-midnight computation uses (#268).

        The client's zone is address-derived (CONF_LOCAL_TZ at setup, refined
        each overview cycle via set_contract_tz) with the HA instance's zone
        as the fallback — the same authority as the parser's interval window,
        so "local midnight" means one thing throughout this module. The
        isinstance narrowing keeps a client constructed without a zone on
        the fallback.
        """
        tz = self.client.local_tz
        return tz if isinstance(tz, tzinfo) else dt_util.get_default_time_zone()

    def _local_midnight_utc(self, day: date) -> datetime:
        """UTC instant of local midnight starting `day` in the contract zone.

        Replaces the HA-zone `dt_util.start_of_local_day` at every site that
        bounds a local day (heal floor, period-totals cutoff, covered_from,
        zero-export markers) — a Brisbane HA host managing an Adelaide
        contract otherwise bounds its days 30 min early (#268 acceptance
        criterion 2; Codex pass-5 P2). For a half-hour zone the result lands
        at :30 past a UTC hour, which is what the A4 straddle handling below
        keys on.
        """
        return datetime(
            day.year, day.month, day.day, tzinfo=self._contract_tz()
        ).astimezone(UTC)

    @staticmethod
    def _first_full_hour(dt: datetime) -> datetime:
        """`dt` if it is on the hour, else the next whole UTC hour (ceil).

        Statistics rows start on the UTC hour. For a half-hour zone the hourly
        bucket containing local midnight is split between two local days, so
        the first bucket a local day owns OUTRIGHT is the one after it.
        """
        floored = dt.replace(minute=0, second=0, microsecond=0)
        return floored if floored == dt else floored + timedelta(hours=1)

    def _with_overlap_day(
        self, rng: tuple[date, date] | None, today: date
    ) -> tuple[date, date] | None:
        """Start a half-hour-zone fetch range one day early (A4, #292).

        In a half-hour zone (SA, Broken Hill, NT) local midnight sits at :30
        past a UTC hour, so the hourly statistics bucket at every local-day
        boundary holds the previous day's 23:30 slot AND this day's 00:00
        slot. A batch starting at day S rewrites that bucket from its own
        half alone and the stored 23:30 slot leaves the cumulative chain for
        good (reproduced on the real recorder: 96 -> 95 kWh per sliding day).
        Fetching S-1 as well — the OVERLAP day, context only — fills the
        bucket whole; _straddle_trim_before then drops the batch's own first
        half-bucket (S-1's boundary with S-2), which is already stored.

        No overlap below the retention floor: a fresh install's first chunk
        (and a heal floor at today - BACKFILL_DAYS) loses that first day's
        00:00 CONSUMPTION slot, accepted and stated in the acceptance plan —
        AGL may not serve the day before, and a request that cannot succeed
        is wasted budget. The generation series loses nothing there: its
        00:00 export slot is zero-on-zero-filtered, so the batch's first
        slot is a later one and _straddle_trim_before leaves its bucket
        alone. Whole-hour zones are untouched: no extra request, ever.
        """
        if rng is None:
            return None
        start, end = rng
        if self._local_midnight_utc(start).minute == 0:
            return rng
        overlap = start - timedelta(days=1)
        if overlap < today - timedelta(days=BACKFILL_DAYS):
            return rng
        return overlap, end

    def _straddle_trim_before(
        self, intervals: list[IntervalReading]
    ) -> datetime | None:
        """Cutoff below which this batch's hourly buckets must be dropped (A4).

        Derived from batch CONTENT, never from the fetch plan: the batch does
        not own its first hourly bucket when its earliest slot IS the
        contract-local 00:00 slot of a half-hour zone (:30 past the UTC
        hour; the slot before it, same bucket, is the previous local day's
        23:30 and is not in the batch). Keying on the plan instead would
        re-open the loss on every path where the overlap day yields nothing
        — per-day AGL error, a zero-on-zero placeholder day, the retention
        floor on a big-gap resume — because the batch would then start at
        day S with a half-full boundary bucket that overwrites the stored
        full row.

        Returns None (no trim) for an empty batch, a batch whose first slot
        is on the hour, or a :30 first slot that is NOT local midnight. That
        last case covers a whole-hour zone (its :30 slots are ordinary
        half-hours inside the day) AND a half-hour zone whose day-opening
        slots were zero-on-zero and filtered by the parser — the generation
        series every night, a consumption meter reading exactly 0 — where
        the first slot is some later hh:00 local (also :30Z) and its
        bucket's other half is the same local day's, so the batch owns it
        outright. Keying on the minute alone trimmed that wholly-owned
        bucket too, permanently on a batch whose first day was not already
        stored (retention floor, frozen heal floor, big-gap resume).
        """
        if not intervals:
            return None
        first = min(r.dt for r in intervals)
        if first.minute == 0:
            return None
        local_day = first.astimezone(self._contract_tz()).date()
        if first != self._local_midnight_utc(local_day):
            return None
        return self._first_full_hour(first)

    @staticmethod
    def _drop_before(
        hourly: dict[datetime, float], cutoff: datetime
    ) -> dict[datetime, float]:
        """Hourly buckets at/after `cutoff` only (A4 straddle trim)."""
        return {h: v for h, v in hourly.items() if h >= cutoff}

    @classmethod
    def _drop_bands_before(
        cls, bands: dict[str, dict[datetime, float]], cutoff: datetime
    ) -> dict[str, dict[datetime, float]]:
        """_drop_before over per-tariff buckets; a band left empty is removed
        so no series is emitted with zero rows."""
        trimmed = {
            tariff: cls._drop_before(hourly, cutoff) for tariff, hourly in bands.items()
        }
        return {tariff: hourly for tariff, hourly in trimmed.items() if hourly}

    def _maybe_reload_for_new_tariffs(self) -> None:
        """Schedule a reload when the rate-sensor set (or solar) must change.

        ToU rate sensors are registered conditionally at platform setup, so
        a change only surfaces after a reload. Legacy (unconfigured) entries
        keep v0.5.0's GROWTH trigger: a ToU band first appearing after the
        first refresh. Loop-safe: `_active_tou_bands` only ever grows (it is
        seeded from stored statistics), so it fires at most once per band.
        Configured entries (#141, M4) compare the desired set — the same pure
        function sensor.py registers from — with what the platform actually
        registered, and reload on ANY difference (a band added or removed, or
        a switch between legacy and configured); after the reload the two are
        equal, so it cannot loop. The very first refresh (`self.data is
        None`) never reloads — the platform is set up fresh straight after.
        """
        new_bands = self._active_tou_bands - self._prev_active_tou_bands
        solar_appeared = self._has_solar and not self._prev_has_solar
        self._prev_active_tou_bands = set(self._active_tou_bands)
        self._prev_has_solar = self._has_solar
        kind, _ = self.desired_rate_sensors(self._active_tou_bands)
        if kind == "configured":
            new_bands = set()
        rate_change = self._rate_sensors_changed()
        if self.data is not None and (new_bands or solar_appeared or rate_change):
            _LOGGER.info(
                "New ToU tariff band(s) %s / solar_appeared=%s / rate sensors "
                "changed=%s detected; scheduling reload to update sensors",
                sorted(new_bands),
                solar_appeared,
                rate_change,
            )
            self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)

    def desired_rate_sensors(
        self, active_tou_bands: Iterable[str]
    ) -> tuple[str, frozenset[str]]:
        """``(kind, bands)``: the ToU rate sensors this entry should have.

        ``kind`` is "configured" for a valid tariff config (any effective
        mode — rates do not depend on the zone) and "legacy" otherwise
        (unconfigured, or an invalid stored value). The set comes from
        tariff_windows.desired_rate_bands, the one function sensor.py also
        registers from (M4).
        """
        config = self._band_plan.config
        kind = "configured" if config is not None else "legacy"
        return kind, desired_rate_bands(config, active_tou_bands)

    def diagnostic_bands(self) -> list[str]:
        """Bands whose series diagnostics reports coverage for (#141): the
        legacy active bands, or every BAND_VOCAB band once configured."""
        if self._band_plan.ever_configured:
            return list(BAND_VOCAB)
        return sorted(self._active_tou_bands)

    def _rate_sensors_changed(self) -> bool:
        """Whether the registered rate sensors differ from the desired set:
        any difference for a configured entry, a kind switch for legacy."""
        registered = self.rate_bands_registered
        if registered is None:
            return False
        kind, desired = self.desired_rate_sensors(self._active_tou_bands)
        if kind == "configured":
            return registered != (kind, desired)
        return registered[0] != kind

    def _resolve_fetch_start(
        self,
        today: date,
        last_stat_date: date | None,
    ) -> date:
        """Choose the first day to fetch per the resume-strategy decision tree.

        - First install: backfill from BACKFILL_DAYS ago.
        - Big gap (> REWINDOW_DAYS behind): resume incrementally from
          last_stat_date + 1.
        - Normal operation: re-fetch the trailing REWINDOW_DAYS so AGL's
          day-late AEMO backfills self-heal.

        The cumulative-sum baseline is NOT chosen here. _import_intervals looks
        it up from the recorder using the actual earliest fetched-interval hour
        as the cutoff. Deriving it from fetch_start UTC midnight was wrong:
        AGL's period= query is interpreted in the contract's local timezone, so
        the first new interval lands at (fetch_start - 1)T14:00Z for an AEST
        account; a cutoff at fetch_start T00:00Z folded ~10 h of
        about-to-be-overwritten old sums into the baseline, producing a phantom
        kWh jump in the cumulative sum every local midnight.
        """
        backfill_floor = today - timedelta(days=BACKFILL_DAYS)
        if last_stat_date is None:
            return backfill_floor
        if last_stat_date < today - timedelta(days=REWINDOW_DAYS):
            return last_stat_date + timedelta(days=1)
        return max(today - timedelta(days=REWINDOW_DAYS), backfill_floor)

    @staticmethod
    def _chunked_range(start: date, yesterday: date) -> tuple[date, date] | None:
        """Cap a series' fetch start to one BACKFILL_CHUNK_DAYS chunk.

        Returns None when the series has nothing to fetch (start past
        yesterday — AGL never has data for today).
        """
        if start > yesterday:
            return None
        return start, min(yesterday, start + timedelta(days=BACKFILL_CHUNK_DAYS - 1))

    async def _get_last_stat(self, stat_id: str) -> tuple[float | None, date | None]:
        """Return (last_sum, last_date) for stat_id, or (None, None) if no rows."""
        from homeassistant.components.recorder.statistics import (
            get_last_statistics,
        )
        from homeassistant.helpers.recorder import get_instance

        last = await get_instance(self.hass).async_add_executor_job(
            get_last_statistics, self.hass, 1, stat_id, True, {"start", "sum"}
        )
        if not last or stat_id not in last:
            return None, None
        rows = last[stat_id]
        if not rows:
            return None, None
        row = rows[0]
        val = row.get("sum")
        raw_start: float = row.get("start") or 0.0
        last_sum = float(val) if val is not None else None
        last_date: date | None = None
        if raw_start:
            last_date = datetime.fromtimestamp(raw_start, tz=UTC).date()
        return last_sum, last_date

    async def _get_baseline_sums(
        self,
        stat_id_cons: str,
        stat_id_cost: str,
        before_dt: datetime,
    ) -> tuple[float, float]:
        """Return cumulative sums at the last hour strictly before before_dt.

        Used by the trailing-rewindow path so newly-imported rows resume from
        the correct baseline. Looks back 2 days to tolerate sparse data, with a
        reach-back fallback for a series whose last row predates that window.
        Returns (0.0, 0.0) if the series has no stored rows at all.
        """
        sums = await self._baseline_sums_before(
            {stat_id_cons, stat_id_cost}, before_dt, look_back_days=2
        )
        return sums[stat_id_cons], sums[stat_id_cost]

    async def _get_tariff_baseline_sums(
        self, stat_ids: set[str], before_dt: datetime
    ) -> dict[str, float]:
        """Return {stat_id: cumulative sum at the last hour strictly before before_dt}.

        Batched (one recorder call for all per-tariff series) so adding ToU
        doesn't multiply executor round-trips. Looks back BACKFILL_DAYS — wide
        enough that a sparse band (e.g. shoulder only on weekdays) still finds
        its true last sum rather than resetting to 0.0.
        """
        return await self._baseline_sums_before(
            set(stat_ids), before_dt, look_back_days=BACKFILL_DAYS
        )

    async def _baseline_sums_before(
        self, stat_ids: set[str], before_dt: datetime, *, look_back_days: int
    ) -> dict[str, float]:
        """Return {stat_id: cumulative sum at the last hour strictly before before_dt}.

        Resolution is two-stage. First a cheap bounded window of `look_back_days`
        ending at before_dt — this covers the normal case and every
        sparse-but-recent band in a single batched recorder call. Any series
        with NO rows in that window is then resolved with a second lookup that
        reaches back to the start of recorded history (still bounded above at
        before_dt).

        The reach-back stage exists for #114: a per-tariff band can be absent
        for longer than the window (e.g. a shoulder band the plan stops using
        for a month) and then reappear inside the trailing rewindow. Without it
        the baseline falls to 0.0 and _emit_series restarts that series'
        cumulative sum from zero — a downward step that breaks its
        TOTAL_INCREASING monotonicity. The lookup stays strictly *before*
        before_dt (never get_last_statistics) precisely so it cannot read a sum
        from inside the rewindow rows about to be rewritten. A series with no
        stored rows at all resolves to 0.0.
        """
        if not stat_ids:
            return {}
        from homeassistant.components.recorder.statistics import (
            statistics_during_period,
        )
        from homeassistant.helpers.recorder import get_instance

        instance = get_instance(self.hass)

        async def _last_sums(start_dt: datetime, ids: set[str]) -> dict[str, float]:
            result = await instance.async_add_executor_job(
                statistics_during_period,
                self.hass,
                start_dt,
                before_dt,
                set(ids),
                "hour",
                None,
                {"sum"},
            )
            sums: dict[str, float] = {}
            for stat_id in ids:
                rows = result.get(stat_id) or []
                last = rows[-1].get("sum") if rows else None
                if last is not None:
                    sums[stat_id] = float(last)
            return sums

        out = await _last_sums(before_dt - timedelta(days=look_back_days), stat_ids)
        missing = {stat_id for stat_id in stat_ids if stat_id not in out}
        if missing:
            out.update(await _last_sums(_EARLIEST_HISTORY, missing))
        for stat_id in stat_ids:
            out.setdefault(stat_id, 0.0)
        return out

    async def _prepare_solar_cycle(
        self, today: date, yesterday: date
    ) -> tuple[tuple[date, date] | None, tuple[date, int] | None, date | None]:
        """Read generation resume state and plan this cycle's solar fetch.

        Returns (solar_range, heal_ctx, last_gen_date); all None on
        non-solar contracts. When the user has disabled solar statistics
        writes via options (CO-10.3), the stored sums are still read (the
        cumulative sensors keep their values) but no fetch/heal is planned.
        """
        if not self._has_solar:
            return None, None, None
        stat_id_gen, stat_id_credit = self._generation_stat_ids()
        last_gen_sum, last_gen_date = await self._get_last_stat(stat_id_gen)
        last_credit_sum, _ = await self._get_last_stat(stat_id_credit)
        self._latest_generation_kwh = last_gen_sum or 0.0
        self._latest_generation_credit = last_credit_sum or 0.0
        if not self._solar_writes_enabled():
            _LOGGER.debug(
                "Solar statistics writes disabled via options; skipping "
                "solar fetch/heal this cycle"
            )
            return None, None, last_gen_date
        solar_range, heal_ctx = await self._plan_solar_fetch(
            stat_id_gen, last_gen_date, today, yesterday
        )
        return solar_range, heal_ctx, last_gen_date

    def _solar_writes_enabled(self) -> bool:
        """User off-switch (options flow) for solar statistics writes (CO-10.3)."""
        return bool(self.config_entry.options.get(OPT_SOLAR_STATISTICS_ENABLED, True))

    async def _plan_solar_fetch(
        self,
        stat_id_gen: str,
        last_gen_date: date | None,
        today: date,
        yesterday: date,
    ) -> tuple[tuple[date, date] | None, tuple[date, int] | None]:
        """Return (solar_range, heal_ctx) for this cycle.

        `heal_ctx` is None on a normal cycle (chunked trailing rewindow), or
        `(floor, attempts)` when a one-time leading-hole heal (#128) is active.
        A generation series seeded only from the trailing rewindow (beta.1 shared
        the consumption resume point, so on a caught-up install solar got just the
        last REWINDOW_DAYS) has real rows from ~today-7 and nothing for the older
        billing-period days, which _resolve_fetch_start — keyed off the LAST row
        — never revisits. The heal re-imports the FULL floor..yesterday window in
        one contiguous batch so _import_generation rebuilds the whole cumulative
        chain from a correct baseline (a partial fill would step the sum down —
        #114 class).

        Completion is tracked in entry.data, not inferred (Codex P1/P2/P3). The
        `floor` is FROZEN when the heal starts — persisted BEFORE the fetch (Codex
        P2, pass 3) so an HA restart mid-heal resumes the same window instead of
        recomputing it from a later `today` and dropping the oldest day — and
        re-read from the pending record on every retry. The heal stays pending —
        retrying — until a sweep completes with no skipped day, then goes done.

        After done, the LEADING-HOLE trigger never re-arms (a permanently
        unfetchable gap must not re-sweep every poll), but a BROKEN CHAIN —
        the downward step a 429 on the give-up sweep can freeze — re-arms ONE
        bounded repair generation (#153): a fresh MAX_SOLAR_HEAL_ATTEMPTS
        budget marked `repair: true` in the record. A record that already
        carries the repair mark never re-arms again, so total lifetime sweeps
        are hard-capped at 2x MAX_SOLAR_HEAL_ATTEMPTS.
        """
        heal = self.config_entry.data.get(CONF_SOLAR_HEAL) or {}
        state = heal.get("state")
        if last_gen_date is not None:
            if state == SOLAR_HEAL_PENDING:
                floor = date.fromisoformat(heal["floor"])  # frozen at heal start
                return (floor, yesterday), (floor, int(heal.get("attempts", 0)))
            floor = today - timedelta(days=BACKFILL_DAYS)
            if state != SOLAR_HEAL_DONE:
                if await self._generation_needs_heal(stat_id_gen, floor, today):
                    # Freeze the floor NOW, before the multi-second fetch, so a
                    # restart mid-heal survives with the window intact. A resume
                    # cycle already has this record, so this is a no-op then.
                    self._write_solar_heal(
                        {
                            "state": SOLAR_HEAL_PENDING,
                            "floor": floor.isoformat(),
                            "attempts": 0,
                        }
                    )
                    return (floor, yesterday), (floor, 0)
            elif not heal.get("repair"):
                _, broken = await self._generation_heal_triggers(
                    stat_id_gen, floor, today
                )
                if broken:
                    _LOGGER.warning(
                        "Generation sum chain broken after heal completion; "
                        "arming one bounded repair generation (#153)"
                    )
                    self._write_solar_heal(
                        {
                            "state": SOLAR_HEAL_PENDING,
                            "floor": floor.isoformat(),
                            "attempts": 0,
                            "repair": True,
                        }
                    )
                    return (floor, yesterday), (floor, 0)
        normal = self._chunked_range(
            self._resolve_fetch_start(today, last_gen_date), yesterday
        )
        return normal, None

    async def _recorder_drained(self) -> bool:
        """Await the recorder committing queued statistics, bounded (#152).

        After a COMPLETE heal sweep the rewritten pre-bill_start rows are
        still in the recorder's async write queue; reading the bill_start
        baseline before they commit would over-read the period totals (the
        Codex P2 race on #150). Draining lets the proven
        _get_generation_period_totals path run against exact data on the same
        cycle the heal finishes. Returns False on timeout or recorder error —
        the caller keeps the suppression and the next normal cycle publishes.
        """
        from homeassistant.helpers.recorder import get_instance

        try:
            await asyncio.wait_for(
                get_instance(self.hass).async_block_till_done(),
                timeout=RECORDER_DRAIN_TIMEOUT,
            )
        except Exception:
            return False
        return True

    async def _fetch_with_heal_accounting(
        self,
        cons_range: tuple[date, date] | None,
        solar_range: tuple[date, date] | None,
        bill_start: date | None,
        heal_ctx: tuple[date, int] | None,
        *,
        track_stall: bool = False,
        today: date | None = None,
        realign: _RealignSweep | None = None,
    ) -> bool:
        """Run the fetch, guaranteeing heal attempts are counted on ANY exit.

        Belt-and-braces for #151: even an exception type the AGL client failed
        to wrap must count a heal attempt — otherwise a deterministic raise on
        an old heal-window day (a day only heal sweeps ever fetch) would
        re-fire an unbounded, uncounted 30-day sweep every cycle forever, with
        the whole integration unavailable throughout. A timezone
        re-alignment stage (#292 PR2b) gets the same accounting: any
        exception exit counts one attempt (CancelledError excepted).
        """
        if not (cons_range or solar_range):
            if heal_ctx is not None:
                self._persist_solar_heal(heal_ctx, complete=True)
            return True
        try:
            complete = await self._fetch_range(
                cons_range,
                solar_range,
                bill_start,
                known_bands=frozenset(self._active_tou_bands),
                track_stall=track_stall,
                today=today,
                realign=realign,
            )
        except asyncio.CancelledError:
            # HA unload/restart mid-sweep is not an AGL failure — the frozen
            # floor is already persisted, so the heal simply resumes on the
            # next start. Counting it would let a few quick restarts exhaust
            # the attempt budget with zero fetch failures (Codex on #157).
            raise
        except BaseException:
            if heal_ctx is not None:
                self._persist_solar_heal(heal_ctx, complete=False)
            if realign is not None:
                self._count_tz_realign_exception(realign)
            raise
        if heal_ctx is not None:
            self._persist_solar_heal(heal_ctx, complete=complete)
        return complete

    def _persist_solar_heal(self, heal_ctx: tuple[date, int], complete: bool) -> None:
        """Record heal progress in entry.data (Codex P1/P2/P3 on #150).

        A sweep that reached yesterday with no skipped day (429 or transient AGL
        5xx) is complete → done, never re-runs. Otherwise it stays pending —
        keeping the FROZEN floor so the retry re-fetches the same window — and
        bumps the attempt count; after MAX_SOLAR_HEAL_ATTEMPTS sweeps it gives up
        to done so a permanently-erroring old day can't wedge the heal forever
        (matching _fetch_day_solar's accepted rare-hole tradeoff). Written like
        the rotated refresh token — no reload listener fires.
        """
        floor, attempts = heal_ctx
        # The one-shot repair mark must survive every transition, or a broken
        # chain could re-arm repair generations forever (#153).
        repairing = bool(
            (self.config_entry.data.get(CONF_SOLAR_HEAL) or {}).get("repair")
        )
        new: dict[str, object]
        if complete:
            new = {"state": SOLAR_HEAL_DONE}
        elif attempts + 1 >= MAX_SOLAR_HEAL_ATTEMPTS:
            if repairing:
                _LOGGER.error(
                    "Solar chain repair gave up after %d attempts — a downward "
                    "step may persist in the generation statistics; manual "
                    "repair via Developer Tools → Statistics if it matters",
                    attempts + 1,
                )
            else:
                _LOGGER.warning(
                    "Solar heal gave up after %d attempts; some pre-rewindow "
                    "days may remain unfetched (persistent AGL error on old "
                    "solar dates)",
                    attempts + 1,
                )
            # Distinguish give-up from clean completion in the persisted record
            # (diagnostics) — both previously collapsed to {"state": "done"}.
            new = {
                "state": SOLAR_HEAL_DONE,
                "gave_up": True,
                "attempts": attempts + 1,
            }
            self._raise_heal_give_up_issue(floor, attempts + 1, repairing=repairing)
        else:
            new = {
                "state": SOLAR_HEAL_PENDING,
                "floor": floor.isoformat(),
                "attempts": attempts + 1,
            }
        if repairing:
            new["repair"] = True
        self._write_solar_heal(new)

    def _write_solar_heal(self, record: dict[str, object]) -> None:
        """Persist the heal record to entry.data if changed (like the rotated
        refresh token — no reload listener fires)."""
        if self.config_entry.data.get(CONF_SOLAR_HEAL) != record:
            self.hass.config_entries.async_update_entry(
                self.config_entry,
                data={**self.config_entry.data, CONF_SOLAR_HEAL: record},
            )

    def _raise_heal_give_up_issue(
        self, floor: date, attempts: int, *, repairing: bool
    ) -> None:
        """Raise an HA Repairs issue for a heal/repair give-up (CO-16.4).

        The give-up means a permanent hole (or a frozen downward step) in the
        solar statistics; a log WARNING most users never read is not an alert.
        Non-fixable (there is no automated remediation), persistent across
        restarts, one issue id per event class per contract. Never deleted by
        code — the underlying data condition is permanent; the user dismisses
        it once read. The heal and repair generations get distinct ids so a
        dismissed heal issue cannot swallow a later repair give-up.
        """
        kind = "solar_repair_gave_up" if repairing else "solar_heal_gave_up"
        # Issue id keys on entry_id (random hex), NOT the contract number —
        # ids serialize verbatim into HA's issue registry store, and the
        # Class B discipline keeps identifiers out of composite strings.
        # The entry placeholder (title = the entry's own display name) tells
        # multi-entry installs which contract needs attention.
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"{kind}_{self.config_entry.entry_id}",
            is_fixable=False,
            is_persistent=True,
            severity=ir.IssueSeverity.ERROR if repairing else ir.IssueSeverity.WARNING,
            translation_key=kind,
            translation_placeholders={
                "attempts": str(attempts),
                "floor": floor.isoformat(),
                "entry": self.config_entry.title,
            },
            learn_more_url=ISSUE_LEARN_MORE_URL,
        )

    async def _generation_needs_heal(
        self, stat_id_gen: str, floor: date, today: date
    ) -> bool:
        """True if the generation series must be re-imported from the floor.

        Starts the one-time heal only — retry, completion, and termination are
        owned by the persisted `solar_heal` record, not this detector (Codex
        docstring correction, 2026-07-08). Either trigger arms it; see
        _generation_heal_triggers for the two failure geometries.
        """
        leading, broken = await self._generation_heal_triggers(
            stat_id_gen, floor, today
        )
        return leading or broken

    async def _generation_heal_triggers(
        self, stat_id_gen: str, floor: date, today: date
    ) -> tuple[bool, bool]:
        """Return (leading_hole, chain_broken) for the generation series.

        LEADING HOLE — the earliest stored generation hour sits well after the
        backfill floor. A series backfilled from the floor carries a row (a
        real read, or a zero-export marker) at every day since the floor, so
        its first row is at/near the floor. A series seeded only from the
        trailing rewindow (the beta.1 upgrade artifact, #128) starts ~today-7
        with nothing before it; _resolve_fetch_start keys off the LAST row and
        never revisits those older days, stranding them permanently. This
        trigger is disarmed for good once the heal record is done — a
        permanently unfetchable leading gap must not re-sweep every poll.

        CHAIN BROKEN — a downward step in the cumulative sum of EITHER solar
        series, what a heal sweep interrupted mid-import leaves behind (#114
        class). The AUD credit chain is checked alongside kWh (Codex on #157):
        the two accumulate independently, so differing feed-in rates across a
        partial re-import can step credit down while kWh stays monotonic.
        Checked separately from the leading hole because it must survive the
        done state (#153): a 429 landing on the give-up sweep can freeze a
        step that the leading-hole logic never revisits. The repair it arms
        is bounded — see _plan_solar_fetch.

        A series with no rows in the window (fresh install) triggers neither;
        normal backfill from the floor handles it.
        """
        from homeassistant.components.recorder.statistics import (
            statistics_during_period,
        )
        from homeassistant.helpers.recorder import get_instance

        _, stat_id_credit = self._generation_stat_ids()
        floor_dt = self._local_midnight_utc(floor)
        now = datetime.now(UTC)
        result = await get_instance(self.hass).async_add_executor_job(
            statistics_during_period,
            self.hass,
            floor_dt,
            now,
            {stat_id_gen, stat_id_credit},
            "hour",
            None,
            {"start", "sum"},
        )
        rows = result.get(stat_id_gen) or []
        if not rows:
            return False, False

        # Leading hole: earliest stored hour is more than a day past the floor.
        # One day of slack absorbs the local-midnight-vs-UTC offset (a local day
        # begins on the previous UTC date in a positive-offset zone). Keyed off
        # the kWh series only — credit rides along in the same import batches.
        leading = False
        first_start = rows[0].get("start")
        if first_start is not None:
            first_date = datetime.fromtimestamp(float(first_start), tz=UTC).date()
            leading = first_date > floor + timedelta(days=1)

        # Broken chain: any downward step in EITHER cumulative sum.
        def _has_step(series_rows: list[Any]) -> bool:
            prev: float | None = None
            for row in series_rows:
                raw = row.get("sum")
                if raw is None:
                    continue
                s = float(raw)
                if prev is not None and s < prev - 1e-6:
                    return True
                prev = s
            return False

        broken = _has_step(rows) or _has_step(result.get(stat_id_credit) or [])
        return leading, broken

    # --- Timezone history re-alignment (#292 PR2b) ---------------------------
    # Rows written before the v0.5.0-beta.3 correction sit at AGL's
    # Sydney-converted hours. One full-window re-import per affected entry
    # moves the last TZ_REALIGN_DAYS onto the right hours; the record in
    # entry.data[CONF_TZ_REALIGN] (contract: const.py) drives it with the
    # solar heal's discipline — frozen floor persisted before the fetch,
    # bounded attempts, terminal done — plus a stage cursor and a separate
    # halt budget.

    def _read_tz_realign(self) -> dict[str, Any] | None:
        """The persisted re-alignment record, or None when absent/malformed.

        entry.data survives hand edits and downgrades: a record that does not
        parse is treated as never evaluated (the gates re-arm it) rather than
        trusted. Pending counters come back as ints.
        """
        raw = self.config_entry.data.get(CONF_TZ_REALIGN)
        if not isinstance(raw, dict) or not isinstance(raw.get("zone"), str):
            return None
        if raw.get("state") == TZ_REALIGN_DONE:
            return dict(raw)
        if raw.get("state") != TZ_REALIGN_PENDING or raw.get("series") not in (
            TZ_REALIGN_CONSUMPTION,
            TZ_REALIGN_GENERATION,
        ):
            return None
        try:
            date.fromisoformat(raw["floor"])
            attempts, halts = int(raw["attempts"]), int(raw["halts"])
        except KeyError, TypeError, ValueError:
            return None
        return {**raw, "attempts": attempts, "halts": halts}

    def _write_tz_realign(self, record: dict[str, Any]) -> None:
        """Persist the re-alignment record if changed (like the heal record —
        no reload listener fires)."""
        if self.config_entry.data.get(CONF_TZ_REALIGN) != record:
            self.hass.config_entries.async_update_entry(
                self.config_entry,
                data={**self.config_entry.data, CONF_TZ_REALIGN: record},
            )

    def _tz_realign_zone(self) -> str | None:
        """Gate (b): the contract zone key, or None while nothing may run.

        Requires the contract's OWN zone — the identity check the stale-key
        fill uses (_fill_active): under the HA-zone fallback neither the
        parser's correction nor the fill runs — a persisted CONF_LOCAL_TZ the
        client's zone matches, and the API zone the parser inverts through
        (C7: the same agl_api_tz helper, so a host without that tzdata arms
        nothing). None leaves every record exactly as it is: no write, no
        attempt counted.
        """
        zone = self.config_entry.data.get(CONF_LOCAL_TZ)
        if not isinstance(zone, str) or not zone or not self._fill_active():
            return None
        if agl_api_tz() is None or getattr(self._contract_tz(), "key", None) != zone:
            return None
        return zone

    async def _plan_tz_realign(
        self,
        today: date,
        yesterday: date,
        last_cons_date: date | None,
        last_gen_date: date | None,
        heal_ctx: tuple[date, int] | None,
        *,
        normal: tuple[tuple[date, date] | None, tuple[date, date] | None],
    ) -> _RealignSweep | None:
        """Evaluate the re-alignment record; return this cycle's stage or None.

        Every cycle, in order: the zone gate (_tz_realign_zone); a heal
        sweeping this cycle wins it outright (record untouched — two
        full-window sweeps in one cycle would double the AGL burst); done for
        the current zone is terminal. A record for a DIFFERENT zone is
        re-evaluated from scratch in every state, pending included (C8: new
        floor, counters reset), which allows one re-arm per real zone change.
        Arming writes the pending record BEFORE any fetch, freezing the floor
        across restarts. ``normal`` is this cycle's (consumption, solar)
        range as planned without the re-alignment — the C1 degrade target.
        """
        zone = self._tz_realign_zone()
        if zone is None or heal_ctx is not None:
            return None
        record = self._read_tz_realign()
        if record is not None and record["zone"] == zone:
            if record["state"] == TZ_REALIGN_DONE:
                return None
        else:
            record = await self._arm_tz_realign(zone, today, yesterday, last_cons_date)
            if record is None:
                return None
        return await self._plan_tz_realign_stage(record, today, last_gen_date, normal)

    async def _arm_tz_realign(
        self,
        zone: str,
        today: date,
        yesterday: date,
        last_cons_date: date | None,
    ) -> dict[str, Any] | None:
        """First evaluation for ``zone``: write a done record, or pending.

        Returns the pending record when a stage should sweep this cycle;
        None when a done record was written, or when consumption is not yet
        contiguous with the window (last stored day < floor - 1: the normal
        big-gap chunks run first and nothing is written, so the next cycle
        re-evaluates). Done reasons, checked in this order: unsupported_shift
        (M4/R3: the API/contract offset gap exceeds TZ_REALIGN_MAX_SHIFT
        somewhere in the TZ_REALIGN_SHIFT_SCAN_DAYS from the floor — a
        property of the ZONE, so NT, WA and Eucla are excluded in every
        season and even on a fresh install; RA-19), fresh_install (no
        history to move), not_affected (no shifted day in the WINDOW; the
        history notice may still fire for older rows).
        """
        floor = today - timedelta(days=TZ_REALIGN_DAYS)
        year_end = floor + timedelta(days=TZ_REALIGN_SHIFT_SCAN_DAYS - 1)
        shift = self._max_tz_shift(floor, year_end)
        if shift > TZ_REALIGN_MAX_SHIFT:
            _LOGGER.info(
                "Timestamp shift for zone %s reaches %s (> %s); the one-off "
                "history re-alignment does not support it — older rows keep "
                "their old timing, new data is corrected (#292, RA-19)",
                zone,
                shift,
                TZ_REALIGN_MAX_SHIFT,
            )
            self._write_tz_realign(
                {
                    "state": TZ_REALIGN_DONE,
                    "zone": zone,
                    "reason": TZ_REALIGN_REASON_UNSUPPORTED_SHIFT,
                }
            )
            return None
        if last_cons_date is None:
            self._write_tz_realign(
                {
                    "state": TZ_REALIGN_DONE,
                    "zone": zone,
                    "reason": TZ_REALIGN_REASON_FRESH_INSTALL,
                }
            )
            return None
        if last_cons_date < floor - timedelta(days=1):
            return None
        if not self._max_tz_shift(floor, yesterday):
            await self._publish_tz_realign_done(
                {
                    "state": TZ_REALIGN_DONE,
                    "zone": zone,
                    "reason": TZ_REALIGN_REASON_NOT_AFFECTED,
                    "floor": floor.isoformat(),
                },
                floor,
            )
            return None
        record: dict[str, Any] = {
            "state": TZ_REALIGN_PENDING,
            "zone": zone,
            "floor": floor.isoformat(),
            "series": TZ_REALIGN_CONSUMPTION,
            "attempts": 0,
            "halts": 0,
        }
        self._write_tz_realign(record)
        _LOGGER.info(
            "Re-aligning statistics from %s onward to the contract timezone "
            "%s (one-off, #292)",
            floor,
            zone,
        )
        return record

    async def _plan_tz_realign_stage(
        self,
        record: dict[str, Any],
        today: date,
        last_gen_date: date | None,
        normal: tuple[tuple[date, date] | None, tuple[date, date] | None],
    ) -> _RealignSweep | None:
        """This cycle's sweep for a pending record of the current zone.

        Every attempt sweeps [max(frozen floor, today - TZ_REALIGN_DAYS),
        yesterday] (C6): an aged floor (long poll interval, a heal or a
        contiguity wait in between) never grows the burst past
        TZ_REALIGN_DAYS; days before the effective start keep their old
        timing like the rest of the pre-floor history. An attempt budget
        exhausted by an exception exit ends the stage here.
        """
        if record["attempts"] >= MAX_TZ_REALIGN_ATTEMPTS:
            await self._end_tz_realign_stage(
                record, TZ_REALIGN_GAVE_UP, today, last_gen_date
            )
            return None
        floor = date.fromisoformat(record["floor"])
        start = max(floor, today - timedelta(days=TZ_REALIGN_DAYS))
        cons_normal, solar_normal = normal
        if record["series"] == TZ_REALIGN_CONSUMPTION:
            return _RealignSweep(TZ_REALIGN_CONSUMPTION, start, cons_normal)
        gate = await self._generation_stage_gate(last_gen_date, start)
        if gate == _GATE_SKIP:
            await self._finish_tz_realign(record, generation=TZ_REALIGN_SKIPPED)
            return None
        if gate == _GATE_WAIT:
            return None
        return _RealignSweep(
            TZ_REALIGN_GENERATION,
            start,
            solar_normal,
            self._stall_span_days(start, today),
        )

    async def _generation_stage_gate(
        self, last_gen_date: date | None, start: date
    ) -> str:
        """Run, wait or skip the generation stage this cycle.

        SKIP (permanent, generation 'skipped'): solar statistics writes are
        disabled (M3 — the options contract freezes ALL solar writes; a
        deferred stage would only age), or there is no generation history to
        move (no rows at all, solar or not). WAIT (record untouched, no
        attempt): _has_solar is False but generation rows exist — False only
        means "overview not seen this process" (C4) — or the generation
        series is not yet contiguous with the window.
        """
        if not self._solar_writes_enabled():
            return _GATE_SKIP
        if not self._has_solar:
            _, last = await self._get_last_stat(self._generation_stat_ids()[0])
            return _GATE_WAIT if last is not None else _GATE_SKIP
        if last_gen_date is None:
            return _GATE_SKIP
        if last_gen_date < start - timedelta(days=1):
            return _GATE_WAIT
        return _GATE_RUN

    @staticmethod
    def _realign_ranges(
        realign: _RealignSweep | None,
        cons_range: tuple[date, date] | None,
        solar_range: tuple[date, date] | None,
        yesterday: date,
    ) -> tuple[tuple[date, date] | None, tuple[date, date] | None]:
        """Replace the stage series' range with its un-chunked window."""
        if realign is None:
            return cons_range, solar_range
        window = (realign.start, yesterday)
        if realign.series == TZ_REALIGN_CONSUMPTION:
            return window, solar_range
        return cons_range, window

    async def _settle_tz_realign(
        self,
        realign: _RealignSweep | None,
        today: date,
        last_gen_date: date | None,
    ) -> bool:
        """Record this cycle's stage outcome; True when the stage completed.

        Complete: the stage ends (consumption → generation, generation →
        done). Halted: at most one halt per poll interval counts, and
        MAX_TZ_REALIGN_HALTS of them convert to one attempt (C5). Otherwise
        (a counted per-day skip) one attempt. MAX_TZ_REALIGN_ATTEMPTS ends
        the stage as gave_up. Completion is recomputed from the sweep's side
        channels with the same rule _fetch_range used for C1. An incomplete
        sweep records its effective start as ``tried_from`` (R4: what a
        give-up names, not the frozen floor).
        """
        if realign is None:
            return False
        record = self._read_tz_realign()
        if record is None or record["state"] != TZ_REALIGN_PENDING:
            return False
        if self._realign_sweep_complete(
            realign,
            halted=self._sweep_halted,
            skipped=self._sweep_skipped_days,
            today=today,
        ):
            swept = max(realign.start, _iso_date(record.get("swept_from")) or date.min)
            record = {**record, "swept_from": swept.isoformat()}
            await self._end_tz_realign_stage(
                record, TZ_REALIGN_COMPLETE, today, last_gen_date
            )
            return True
        record = {**record, "tried_from": realign.start.isoformat()}
        if self._sweep_halted:
            record = self._count_tz_realign_halt(record)
        else:
            record = {**record, "attempts": record["attempts"] + 1}
        if record["attempts"] >= MAX_TZ_REALIGN_ATTEMPTS:
            await self._end_tz_realign_stage(
                record, TZ_REALIGN_GAVE_UP, today, last_gen_date
            )
        else:
            self._write_tz_realign(record)
        return False

    def _count_tz_realign_halt(self, record: dict[str, Any]) -> dict[str, Any]:
        """Count a halted (429/transport) stage sweep (C5).

        A rate limit is account-wide and transient, so halts never burn the
        attempt budget directly. The #155 fast retry re-sweeps every 30 min,
        but only one halt per configured poll interval is counted
        (``last_halt_at``); the MAX_TZ_REALIGN_HALTS-th converts to ONE
        attempt and clears _sweep_halted so the coordinator drops back to
        its configured cadence instead of fast-retrying a 40-request sweep.
        """
        now = dt_util.utcnow()
        last = _iso_instant(record.get("last_halt_at"))
        if last is not None and now - last < self._configured_poll_interval():
            return record
        halts = record["halts"] + 1
        if halts < MAX_TZ_REALIGN_HALTS:
            return {
                **record,
                "halts": halts,
                "last_halt_at": now.isoformat(timespec="seconds"),
            }
        self._sweep_halted = False
        _LOGGER.info(
            "Timezone re-alignment halted %d times; counting one failed "
            "sweep and returning to the configured poll cadence (#292)",
            halts,
        )
        reset = {k: v for k, v in record.items() if k != "last_halt_at"}
        return {**reset, "halts": 0, "attempts": record["attempts"] + 1}

    def _count_tz_realign_exception(self, realign: _RealignSweep | None = None) -> None:
        """Count one attempt for a stage sweep that raised (#151 parity).

        Synchronous on purpose (it runs inside the exception handler): an
        exhausted budget is turned into the give-up transition by the next
        cycle's _plan_tz_realign_stage. Given the sweep, records its
        effective start as ``tried_from``, like an incomplete sweep (R4).
        """
        record = self._read_tz_realign()
        if record is None or record["state"] != TZ_REALIGN_PENDING:
            return
        record = {**record, "attempts": record["attempts"] + 1}
        if realign is not None:
            record["tried_from"] = realign.start.isoformat()
        self._write_tz_realign(record)

    async def _end_tz_realign_stage(
        self,
        record: dict[str, Any],
        outcome: str,
        today: date,
        last_gen_date: date | None,
    ) -> None:
        """Close a stage: consumption hands over to generation, generation
        finishes. A consumption give-up still runs the generation stage
        (C3): the two chains are independent, and one permanently failing
        consumption day must not leave all solar history shifted."""
        if outcome == TZ_REALIGN_GAVE_UP:
            _LOGGER.warning(
                "Timezone re-alignment of the %s statistics gave up after %d "
                "failed sweeps; that window keeps its old timing (#292)",
                record["series"],
                record["attempts"],
            )
        if record["series"] == TZ_REALIGN_GENERATION:
            await self._finish_tz_realign(record, generation=outcome)
            return
        nxt: dict[str, Any] = {
            "state": TZ_REALIGN_PENDING,
            "zone": record["zone"],
            "floor": record["floor"],
            "series": TZ_REALIGN_GENERATION,
            "attempts": 0,
            "halts": 0,
            "consumption": outcome,
        }
        if record.get("swept_from"):
            nxt["swept_from"] = record["swept_from"]
        if outcome == TZ_REALIGN_GAVE_UP:
            nxt["gave_up_from"] = self._tried_from(record).isoformat()
        start = max(
            date.fromisoformat(record["floor"]),
            today - timedelta(days=TZ_REALIGN_DAYS),
        )
        if await self._generation_stage_gate(last_gen_date, start) == _GATE_SKIP:
            await self._finish_tz_realign(nxt, generation=TZ_REALIGN_SKIPPED)
            return
        self._write_tz_realign(nxt)

    async def _finish_tz_realign(
        self, record: dict[str, Any], *, generation: str
    ) -> None:
        """Write the terminal done record after the generation stage.

        reason 'gave_up' when either stage gave up — one tz_realign_gave_up
        Repairs issue, naming the stage(s) and the effective start their last
        sweep tried (``gave_up_from``, R4), raised at this single terminal
        transition; else 'complete', with the hedged history notice when
        shifted rows predate the effective floor.
        """
        consumption = record.get("consumption", TZ_REALIGN_COMPLETE)
        gave_up = [
            stage
            for stage, outcome in (
                (TZ_REALIGN_CONSUMPTION, consumption),
                (TZ_REALIGN_GENERATION, generation),
            )
            if outcome == TZ_REALIGN_GAVE_UP
        ]
        done: dict[str, Any] = {
            "state": TZ_REALIGN_DONE,
            "zone": record["zone"],
            "reason": TZ_REALIGN_GAVE_UP if gave_up else TZ_REALIGN_COMPLETE,
            "floor": record["floor"],
            "consumption": consumption,
            "generation": generation,
        }
        if record.get("swept_from"):
            done["swept_from"] = record["swept_from"]
        if generation == TZ_REALIGN_SKIPPED:
            _LOGGER.info(
                "Generation statistics not re-aligned: no generation history, "
                "or solar statistics writes are disabled (#292)"
            )
        if not gave_up:
            notice_floor = _iso_date(done.get("swept_from")) or date.fromisoformat(
                record["floor"]
            )
            await self._publish_tz_realign_done(done, notice_floor)
            return
        sweeps = MAX_TZ_REALIGN_ATTEMPTS * len(gave_up)
        gave_up_from = self._gave_up_from(record, generation).isoformat()
        self._write_tz_realign(
            {
                **done,
                "sweeps": sweeps,
                "gave_up_from": gave_up_from,
                "notice": False,
                "history_from": None,
            }
        )
        self._raise_tz_realign_issue(
            ISSUE_TZ_REALIGN_GAVE_UP,
            {
                "floor": gave_up_from,
                "sweeps": str(sweeps),
                "stages": " and ".join(gave_up),
            },
        )

    @staticmethod
    def _tried_from(record: Mapping[str, Any]) -> date:
        """The effective start of a stage's last incomplete sweep (R4): its
        persisted ``tried_from``, else the frozen floor (hand-edited data, or
        a record written before the field existed)."""
        return _iso_date(record.get("tried_from")) or date.fromisoformat(
            record["floor"]
        )

    @classmethod
    def _gave_up_from(cls, record: Mapping[str, Any], generation: str) -> date:
        """The start a give-up names (R4): the earliest last-sweep start of
        the stage(s) that gave up — consumption's carried over as
        ``gave_up_from``, generation's own ``tried_from``."""
        starts = [
            day
            for day in (
                _iso_date(record.get("gave_up_from")),
                cls._tried_from(record) if generation == TZ_REALIGN_GAVE_UP else None,
            )
            if day is not None
        ]
        return min(starts) if starts else date.fromisoformat(record["floor"])

    async def _publish_tz_realign_done(
        self, done: dict[str, Any], notice_floor: date
    ) -> None:
        """Write a clean done record (complete / not_affected) with its
        notice verdict, and raise the history notice once when due."""
        notice, history_from = await self._shifted_history_before(notice_floor)
        self._write_tz_realign({**done, "notice": notice, "history_from": history_from})
        if notice:
            self._raise_tz_realign_issue(
                ISSUE_TZ_HISTORY_BEFORE_REALIGN, {"floor": notice_floor.isoformat()}
            )

    async def _shifted_history_before(self, floor: date) -> tuple[bool, str | None]:
        """(notice, history_from): may stored rows before ``floor`` be shifted?

        Bounded and best-effort, never blocking: a pure scan of
        [floor - TZ_REALIGN_HISTORY_SCAN_DAYS, floor) first — no shifted day
        there (NSW/VIC/TAS/ACT; QLD with no Sydney-DST day) means no notice
        and no recorder read. Otherwise the earliest stored consumption row
        in that span decides; a failed read still raises the notice (its
        text is hedged). ``history_from`` is that earliest local date when
        known — gating and diagnostics only, never claimed in the text.
        """
        lo = floor - timedelta(days=TZ_REALIGN_HISTORY_SCAN_DAYS)
        last = floor - timedelta(days=1)
        if not self._max_tz_shift(lo, last):
            return False, None
        stat_id = f"{DOMAIN}:{STAT_CONSUMPTION}_{self.contract_number}"
        try:
            earliest = await self._earliest_stat_date(
                stat_id, self._local_midnight_utc(lo)
            )
        except Exception:
            _LOGGER.debug(
                "Earliest-row read failed; raising the history notice anyway",
                exc_info=True,
            )
            return True, None
        if earliest is None:
            return False, None
        if earliest >= floor:
            return False, earliest.isoformat()
        return bool(self._max_tz_shift(max(earliest, lo), last)), earliest.isoformat()

    def _max_tz_shift(self, start: date, end: date) -> timedelta:
        """Largest |API-zone - contract-zone| UTC-offset gap on [start, end].

        That gap is exactly how far AGL's Sydney conversion moved a slot
        (relocalise_agl_timestamp). Wall times 00:00 and 23:30 of each day
        bracket the 02:00/03:00 DST transitions, so a transition day (QLD's
        2026-10-04) counts from its own date. Pure; the caller bounds the
        span (TZ_REALIGN_SHIFT_SCAN_DAYS for the zone exclusion, the window
        for not_affected, TZ_REALIGN_HISTORY_SCAN_DAYS for the notice). Zero
        without the API zone (C7: nothing can be inverted).
        """
        api = agl_api_tz()
        if api is None:
            return timedelta(0)
        tz = self._contract_tz()
        worst = timedelta(0)
        for n in range((end - start).days + 1):
            day = start + timedelta(days=n)
            for hour, minute in ((0, 0), (23, 30)):
                wall = datetime(day.year, day.month, day.day, hour, minute)
                api_off = api.utcoffset(wall) or timedelta(0)
                tz_off = tz.utcoffset(wall) or timedelta(0)
                worst = max(worst, abs(api_off - tz_off))
        return worst

    def _stall_span_days(self, lo: date, hi: date) -> frozenset[date]:
        """Days of the persisted #154 stall-give-up spans within [lo, hi].

        A generation stage never counts these as failures: AGL already
        failed them for SOLAR_STALL_GIVE_UP_CYCLES cycles and their marker
        rows are carried forward by the fill (or overwritten if AGL now
        serves them). Parsed defensively — hand-edited entry.data.
        """
        spans = self.config_entry.data.get(CONF_SOLAR_STALL_SPANS)
        days: set[date] = set()
        for span in spans if isinstance(spans, list) else []:
            if not isinstance(span, dict):
                continue
            start, end = _iso_date(span.get("start")), _iso_date(span.get("end"))
            if start is None or end is None:
                continue
            first, final = max(start, lo), min(end, hi)
            days.update(
                first + timedelta(days=n) for n in range((final - first).days + 1)
            )
        return frozenset(days)

    def _raise_tz_realign_issue(self, kind: str, placeholders: dict[str, str]) -> None:
        """Raise a re-alignment Repairs issue (WARNING, M2).

        Non-fixable and persistent (raised once, at a terminal transition —
        a non-persistent issue would vanish on the next restart). Id keyed
        on entry_id, never the contract number (Class B identifiers stay out
        of the issue registry store); ``entry`` names the entry for
        multi-entry installs.
        """
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"{kind}_{self.config_entry.entry_id}",
            is_fixable=False,
            is_persistent=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key=kind,
            translation_placeholders={"entry": self.config_entry.title, **placeholders},
            learn_more_url=ISSUE_LEARN_MORE_URL,
        )

    async def _get_stored_tou_bands(self) -> set[str]:
        """Return the ToU bands (peak/offpeak/shoulder) that already have stats.

        Used to mark a contract as Time-of-Use across restarts: a band is
        "stored" if its consumption series has any rows within the backfill
        window. One batched recorder call over the three band series.
        """
        from homeassistant.components.recorder.statistics import (
            statistics_during_period,
        )
        from homeassistant.helpers.recorder import get_instance

        id_to_band = {self._tariff_stat_ids(band)[0]: band for band in TOU_BANDS}
        now = datetime.now(UTC)
        look_back = now - timedelta(days=BACKFILL_DAYS + 1)
        result = await get_instance(self.hass).async_add_executor_job(
            statistics_during_period,
            self.hass,
            look_back,
            now,
            set(id_to_band),
            "hour",
            None,
            {"sum"},
        )
        return {band for stat_id, band in id_to_band.items() if result.get(stat_id)}

    async def _earliest_stat_date(self, stat_id: str, since: datetime) -> date | None:
        """Return the LOCAL date of the earliest stored row for stat_id at/after
        `since`, or None if there is none.

        Bounded at `since` (the caller passes the same bill_start local-midnight
        cutoff used for the baseline lookup) rather than reaching back to
        _EARLIEST_HISTORY: a row before that cutoff is irrelevant to the
        covered_from/truncated decision (see _get_generation_period_totals),
        and bounding avoids scanning a mature series' entire history just to
        read one row. Rows come back ascending, so the first row is the
        earliest — same assumption _baseline_sums_before / _generation_heal_triggers
        rely on.

        Converts to the CONTRACT-local date, not the raw UTC row timestamp
        (nor the HA instance's local date — #268). AGL's `period=` boundary
        and bill_start are both contract-local concepts (see the "AGL
        period= query is local-timezone" note elsewhere in this file); every
        AGL contract is in a positive-UTC-offset zone, so local midnight is
        stored under the PREVIOUS UTC calendar date. Comparing raw UTC dates
        against a local-date bill_start would misreport covered_from by a
        day in the truncated case (and could even mask a real one-day
        truncation as covered_from == bill_start).
        """
        from homeassistant.components.recorder.statistics import (
            statistics_during_period,
        )
        from homeassistant.helpers.recorder import get_instance

        now = datetime.now(UTC)
        result = await get_instance(self.hass).async_add_executor_job(
            statistics_during_period,
            self.hass,
            since,
            now,
            {stat_id},
            "hour",
            None,
            {"start"},
        )
        rows = result.get(stat_id) or []
        if not rows:
            return None
        first_start = rows[0].get("start")
        if first_start is None:
            return None
        return (
            datetime.fromtimestamp(float(first_start), tz=UTC)
            .astimezone(self._contract_tz())
            .date()
        )

    async def _get_generation_period_totals(
        self,
        bill_start: date,
        last_gen_date: date | None,
        today: date,
    ) -> tuple[float | None, float | None, date | None, bool]:
        """Return (kWh, AUD, covered_from, truncated) exported since bill_start.

        All four are None/False (kWh/AUD/covered_from None, truncated False)
        when the totals aren't publishable this cycle.

        Matches the AGL app's billing-period "Sold To Grid" tile: latest
        cumulative sum minus the stored sum at local midnight of bill_start.

        Gated on the PRE-FETCH generation resume point: values publish only
        once the series was already caught up to the trailing rewindow at the
        start of this cycle. Mid-backfill partials are suppressed (None →
        sensor `unknown`) because they cannot match the app — the exact
        confusion behind the beta.1 report on #128. Using the pre-fetch date
        also sidesteps the recorder's async write queue: every row behind the
        bill_start baseline was committed by an earlier cycle, never queued by
        this one. The latest sums are the in-memory values returned
        synchronously by _emit_series, so they are exact either way.

        Known limitation (not gated): a billing period longer than
        BACKFILL_DAYS — quarterly bills — starts before the backfill floor,
        so the baseline resolves to 0.0 and the totals cover only the stored
        history. Gating on it would leave quarterly-billed users permanently
        unavailable. #214 makes this self-describing: covered_from is the
        earliest stored generation row on/after bill_start (an extra recorder
        round-trip, made only when a value is actually going to publish — see
        the publish_period gate in _fetch_and_import), and truncated is True
        whenever that's later than bill_start.

        Half-hour timezones (e.g. ACST, local midnight = 14:30Z): the hourly
        row strictly before the cutoff contains the day's first 30-min slot,
        so at most one midnight slot folds into the baseline — solar export at
        local midnight is zero, so no correction is needed. The cutoff is
        local midnight in the CONTRACT zone (#268), not the HA instance's.
        """
        if last_gen_date is None or last_gen_date < today - timedelta(
            days=REWINDOW_DAYS
        ):
            return None, None, None, False
        stat_id_gen, stat_id_credit = self._generation_stat_ids()
        cutoff = self._local_midnight_utc(bill_start)
        base_gen, base_credit = await self._get_baseline_sums(
            stat_id_gen, stat_id_credit, cutoff
        )
        kwh = max(0.0, self._latest_generation_kwh - base_gen)
        credit = max(0.0, self._latest_generation_credit - base_credit)
        earliest = await self._earliest_stat_date(stat_id_gen, cutoff)
        covered_from = bill_start if earliest is None else max(bill_start, earliest)
        truncated = covered_from > bill_start
        return kwh, credit, covered_from, truncated

    async def _fetch_range(
        self,
        cons_range: tuple[date, date] | None,
        solar_range: tuple[date, date] | None,
        bill_start: date | None,
        *,
        known_bands: frozenset[str] = frozenset(),
        track_stall: bool = False,
        today: date | None = None,
        realign: _RealignSweep | None = None,
    ) -> bool:
        """Fetch per-series day ranges with smart endpoint selection, then import.

        Returns True only if the sweep reached the end of the range AND every
        solar-range day was fetched cleanly — False if an AGL 429 halted it early
        or any solar day was skipped by a transient AGL error (`_fetch_day_solar`
        → None). The caller keeps a solar heal pending until a run returns True,
        so a skipped old day is retried rather than silently left as a permanent
        hole (Codex P1/P2 on #150).

        Each series carries its own (start, end) so a generation series that is
        behind (e.g. solar support added by upgrade while consumption is caught
        up) backfills from its own resume point without re-fetching consumption
        days — and vice versa. A day outside both ranges is skipped without a
        request. Worst case (fully disjoint chunks) is 7 + 7 requests, the same
        peak load as a steady-state solar cycle (7 days x 2 requests).
        A heal sweep is the exception: its solar range spans the FROZEN
        floor..yesterday window un-chunked — 30 + 7 requests when the pending
        record is fresh, more if it aged while HA was offline (the floor
        deliberately never slides) — bounded per lifetime at
        2x MAX_SOLAR_HEAL_ATTEMPTS sweeps. A half-hour-zone contract (SA,
        Broken Hill, NT) adds exactly one leading OVERLAP day per series per
        cycle (#292 A4/A12: (7+1) + (7+1) normally) and nothing for a
        whole-hour zone. A timezone re-alignment stage (#292 PR2b) is the
        other exception: its series spans [max(floor, today -
        TZ_REALIGN_DAYS), yesterday] un-chunked — at most TZ_REALIGN_DAYS
        requests, never an overlap day (the retention guard) — while the
        other series keeps its normal (7 or 7+1) range, one stage per cycle.
        See TestComposedRequestCeiling for the regression-guarded totals.

        The overlap day is context only: its slots complete the local-day
        boundary bucket (see _with_overlap_day) but it never counts as a
        fetched solar day (no zero-export marker, no stall progress) and a
        per-day AGL error on it is non-fatal — a heal sweep cannot be kept
        pending by a day it only fetched for context. Stall tracking and
        give-up markers see the ORIGINAL ranges. `today` anchors the overlap
        retention guard; it defaults to the current UTC date for callers
        outside _fetch_and_import.

        Sleeps between requests so a chunk-of-7 first-install backfill doesn't
        hammer AGL's BFF in under a second. AGL rate limits are account-wide,
        so an AGLRateLimitError from either endpoint halts the whole chunk —
        each series resumes from its own last imported date next cycle.

        The consumption series keeps reading the proven Electricity endpoint —
        the solar endpoint's own consumption block is ignored until it has been
        reconciled against a real bill.

        ``realign`` marks a timezone re-alignment stage (#292 PR2b): that
        series' range is the un-chunked window. A COMPLETE stage imports the
        whole window with the exact floor junction and re-key recognition
        (R1/R2, see _import_sweep_batches); an incomplete
        one is trimmed to the days a normal cycle would have fetched BEFORE
        the import (C1), so a partial window never lands. The per-day skip
        sets are published as ``_sweep_skipped_days`` for the settle step.
        """
        self._sweep_halted = False
        self._sweep_skipped_days = (frozenset(), frozenset())
        if cons_range is None and solar_range is None:
            return True
        if today is None:
            today = datetime.now(UTC).date()
        cons_fetch = self._with_overlap_day(cons_range, today)
        solar_fetch = self._with_overlap_day(solar_range, today)
        ranges = [r for r in (cons_fetch, solar_fetch) if r is not None]
        # Provenance for the stale-key fill (#300) lives in acc.*_reading_days:
        # a day is authoritative for its stored keys only if ITS OWN fetch
        # returned >= 1 reading — never because a neighbour's trailing-slack
        # row is dated into it.
        acc = _SweepBatches()
        current = min(r[0] for r in ranges)
        loop_end = max(r[1] for r in ranges)
        first = True
        rate_limited = False
        while current <= loop_end:
            acc.marks.append((current, len(acc.cons), len(acc.solar)))
            first, day_rate_limited, day_skipped = await self._fetch_sweep_day(
                current,
                cons_fetch,
                solar_fetch,
                bill_start,
                first=first,
                all_intervals=acc.cons,
                solar_intervals=acc.solar,
                fetched_solar_days=acc.fetched_solar_days,
                cons_reading_days=acc.cons_reading_days,
                solar_reading_days=acc.solar_reading_days,
                solar_overlap=solar_range is not None and current < solar_range[0],
                cons_skipped_days=acc.cons_skipped,
            )
            if day_skipped:
                acc.solar_skipped.add(current)
            if day_rate_limited:
                rate_limited = True
                break
            current += timedelta(days=1)

        junction = self._realign_batches(realign, acc, halted=rate_limited, today=today)
        await self._import_sweep_batches(
            acc.cons,
            acc.solar,
            acc.fetched_solar_days,
            known_bands,
            cons_reading_days=acc.cons_reading_days,
            solar_reading_days=acc.solar_reading_days,
            junction=junction,
        )
        # Normal-path give-up (#154): only non-heal, non-rate-limited sweeps
        # count toward the stall detector — a 429 halts before days are even
        # attempted, and heal sweeps have their own attempt accounting.
        # fetched_solar_days never holds the overlap day, so "progressed"
        # means progress INSIDE the original range (A4(d)): an overlap day
        # that fetches fine while the whole chunk permanently errors must
        # not reset the counter and re-arm the #154 wedge.
        if track_stall and solar_range is not None and not rate_limited:
            await self._track_solar_stall(
                solar_range, bool(acc.fetched_solar_days), bool(acc.solar_skipped)
            )
        # If no intervals were fetched (e.g. AGL had no data for the whole
        # range), leave the cumulative seeds as the caller set them — the
        # most recent stored cumulative remains the sensor value.
        # Halted (429/transport) → _async_update_data schedules the #155 fast
        # retry so the chunk is re-fetched in minutes, not tomorrow. Skips are
        # NOT halts: per-day AGL HTTP errors are server-side and won't clear
        # in 30 minutes — the rewindow/heal machinery owns those.
        self._sweep_halted = rate_limited
        self._sweep_skipped_days = (
            frozenset(acc.cons_skipped),
            frozenset(acc.solar_skipped),
        )
        return not rate_limited and not acc.solar_skipped

    def _realign_batches(
        self,
        realign: _RealignSweep | None,
        acc: _SweepBatches,
        *,
        halted: bool,
        today: date,
    ) -> str | None:
        """The junction series for a COMPLETE re-alignment stage, else None.

        C1 (#292 PR2b): an incomplete stage — halted, or a counted per-day
        skip — must not import its partial window. A batch that stops or
        holes mid-window re-times only some days, and at the boundary of a
        day that kept the old convention a slot is lost (SA) or counted
        twice (QLD) — permanent once the stage gives up. So the stage
        series' batches are trimmed in place to exactly the days a normal
        cycle would have fetched; the import is then a normal one and the
        window's old rows stay untouched (monotone, daily totals exact).
        """
        if realign is None:
            return None
        skipped = (frozenset(acc.cons_skipped), frozenset(acc.solar_skipped))
        if self._realign_sweep_complete(
            realign, halted=halted, skipped=skipped, today=today
        ):
            return realign.series
        self._degrade_realign_batches(realign, acc, today)
        return None

    @staticmethod
    def _realign_sweep_complete(
        realign: _RealignSweep,
        *,
        halted: bool,
        skipped: tuple[frozenset[date], frozenset[date]],
        today: date,
    ) -> bool:
        """Whether a re-alignment stage's sweep completed (C2, #292 PR2b).

        Not halted, and no per-day skip of the STAGE's series in
        [start, today - REWINDOW_DAYS]: later days belong to the normal
        rewindow, which re-fetches them next cycle anyway, so they never
        cost an attempt. Skips in the other series never count, nor do
        #154 stall-span days on a generation stage. An HTTP-OK empty day is
        not a skip (a fully zero-on-zero battery day must not fail).
        """
        if halted:
            return False
        cons, solar = skipped
        days = cons if realign.series == TZ_REALIGN_CONSUMPTION else solar
        horizon = today - timedelta(days=REWINDOW_DAYS)
        return not any(
            realign.start <= day <= horizon and day not in realign.ignore
            for day in days
        )

    def _degrade_realign_batches(
        self, realign: _RealignSweep, acc: _SweepBatches, today: date
    ) -> None:
        """Keep only what a normal cycle would have fetched for the stage
        series (C1): its normal range, half-hour-zone overlap day included
        as context; the solar overlap day is never marked covered."""
        normal = realign.normal
        fetch = self._with_overlap_day(normal, today)

        def keep(day: date) -> bool:
            return fetch is not None and fetch[0] <= day <= fetch[1]

        if realign.series == TZ_REALIGN_CONSUMPTION:
            marks = [(day, n) for day, n, _ in acc.marks]
            acc.cons = self._readings_of_days(acc.cons, marks, keep)
            acc.cons_reading_days = {d for d in acc.cons_reading_days if keep(d)}
            return
        marks = [(day, n) for day, _, n in acc.marks]
        acc.solar = self._readings_of_days(acc.solar, marks, keep)
        acc.solar_reading_days = {d for d in acc.solar_reading_days if keep(d)}
        acc.fetched_solar_days = [
            d
            for d in acc.fetched_solar_days
            if normal is not None and normal[0] <= d <= normal[1]
        ]

    @staticmethod
    def _readings_of_days(
        readings: list[IntervalReading],
        marks: list[tuple[date, int]],
        keep: Callable[[date], bool],
    ) -> list[IntervalReading]:
        """The readings fetched on the days ``keep`` accepts (by fetch day,
        not reading date — a neighbour's trailing-slack row stays with the
        response that carried it). ``marks`` is (day, list length before
        that day's fetch), in sweep order."""
        bounds = [n for _, n in marks] + [len(readings)]
        kept: list[IntervalReading] = []
        for i, (day, _) in enumerate(marks):
            if keep(day):
                kept.extend(readings[bounds[i] : bounds[i + 1]])
        return kept

    async def _import_sweep_batches(
        self,
        all_intervals: list[IntervalReading],
        solar_intervals: list[IntervalReading],
        fetched_solar_days: list[date],
        known_bands: frozenset[str],
        *,
        cons_reading_days: Collection[date],
        solar_reading_days: Collection[date],
        junction: str | None = None,
    ) -> None:
        """Import what a sweep collected (extracted from _fetch_range, #187).

        The ``*_reading_days`` sets are each family's fetch provenance for the
        stale-key fill's per-day gate (#300) — see _stale_key_fill.
        ``junction`` names the series whose batch is a COMPLETE timezone
        re-alignment window (#292 PR2b): only that import rewrites the hour
        below the window (_realign_junction, R1) and recognises pure
        old-convention re-keys (_rekey_matches, R2); the other series'
        import this cycle is a normal one.
        """
        if all_intervals:
            await self._import_intervals(
                all_intervals,
                known_bands=known_bands,
                reading_days=cons_reading_days,
                junction=junction == TZ_REALIGN_CONSUMPTION,
            )
        # Partial solar batches import too — idempotent, and the trailing
        # rewindow re-fetches the last REWINDOW_DAYS so short gaps self-heal.
        # fetched_solar_days matters even with zero intervals: an all-zero
        # export day must still advance the generation resume point.
        if solar_intervals or fetched_solar_days:
            await self._import_generation(
                solar_intervals,
                fetched_days=fetched_solar_days,
                reading_days=solar_reading_days,
                junction=junction == TZ_REALIGN_GENERATION,
            )

    async def _fetch_sweep_day(
        self,
        current: date,
        cons_range: tuple[date, date] | None,
        solar_range: tuple[date, date] | None,
        bill_start: date | None,
        *,
        first: bool,
        all_intervals: list[IntervalReading],
        solar_intervals: list[IntervalReading],
        fetched_solar_days: list[date],
        cons_reading_days: set[date],
        solar_reading_days: set[date],
        solar_overlap: bool = False,
        cons_skipped_days: set[date] | None = None,
    ) -> tuple[bool, bool, bool]:
        """Fetch one sweep day for whichever series cover it, into the batches.

        Extends ``all_intervals`` / ``solar_intervals`` / ``fetched_solar_days``
        in place and returns ``(first, rate_limited, solar_skipped)``: ``first``
        threads the inter-request sleep bookkeeping back to the caller (no sleep
        before the very first request of the sweep); ``rate_limited`` is True if
        either endpoint returned a 429/transport halt (the caller stops the
        sweep); ``solar_skipped`` is True if a per-day AGL HTTP error skipped
        this solar day (the sweep is incomplete so a heal retries it). Extracted
        verbatim from the ``_fetch_range`` loop body — behaviour is unchanged
        (#187).

        ``solar_overlap`` marks the half-hour-zone OVERLAP day (#292 A4(c)):
        it is fetched for the boundary bucket only, so a per-day error on it
        neither flags the sweep incomplete nor counts it as fetched. A
        429/transport halt still halts — those are endpoint-wide and would
        hit the next day regardless. The consumption overlap day needs no
        special case: its per-day error is already the non-fatal `[]` skip.

        ``cons_reading_days`` / ``solar_reading_days`` collect the days whose
        OWN fetch returned at least one reading — the stale-key fill's
        provenance gate (#300). The overlap day counts when it returned
        readings: its response is authoritative for its own slots.
        ``cons_skipped_days`` collects consumption days a per-day AGL error
        skipped — the re-alignment's completion signal (#292 PR2b).
        """
        fetch_cons = cons_range is not None and (
            cons_range[0] <= current <= cons_range[1]
        )
        fetch_solar = solar_range is not None and (
            solar_range[0] <= current <= solar_range[1]
        )
        previous = bill_start is not None and current < bill_start
        if fetch_cons:
            if not first:
                await asyncio.sleep(BACKFILL_INTER_REQUEST_DELAY)
            first = False
            readings = await self._fetch_day_consumption(
                current, previous, skipped=cons_skipped_days
            )
            if readings is None:  # rate-limited — halt without touching solar
                return first, True, False
            all_intervals.extend(readings)
            if readings:
                cons_reading_days.add(current)
        if fetch_solar:
            if not first:
                await asyncio.sleep(BACKFILL_INTER_REQUEST_DELAY)
            first = False
            status = await self._fetch_solar_day_into(
                current,
                previous,
                solar_intervals,
                fetched_solar_days,
                solar_reading_days,
                context_only=solar_overlap,
            )
            if status == "halt":
                # 429 or transport failure — endpoint-wide, not per-day;
                # halt and retry the whole chunk next cycle.
                return first, True, False
            if status == "skip" and not solar_overlap:
                # Per-day AGL HTTP error on this solar day: unmarked, and the
                # sweep is flagged incomplete so a heal retries it rather than
                # declaring done with a hole. On normal cycles the return is
                # ignored and the trailing rewindow re-fetches it next cycle.
                return first, False, True
        return first, False, False

    async def _track_solar_stall(
        self, solar_range: tuple[date, date], progressed: bool, skipped: bool
    ) -> None:
        """Give-up counter for a solar chunk stuck on permanently-erroring days.

        Only a *successful* fetch marks a day as covered, so a contiguous span
        of ≥ BACKFILL_CHUNK_DAYS permanently-erroring days at `resume+1..`
        would refetch the identical chunk forever — the resume point never
        moves and the bill-period sensors stay gated for good (#154; realistic
        after HA has been offline past AGL's retention edge).

        After SOLAR_STALL_GIVE_UP_CYCLES consecutive cycles of zero progress
        on the SAME chunk, write zero-delta marker rows past the span (the
        beta.2 marker mechanism) with a WARNING — the accepted rare-hole
        tradeoff, now bounded. In-memory: a restart resets the count
        (conservative — more retries, never fewer).
        """
        if progressed or not skipped:
            self._solar_stall = None  # progress or clean sweep → reset
            return
        key = solar_range[0].isoformat()
        count = (
            self._solar_stall[1] + 1
            if self._solar_stall and self._solar_stall[0] == key
            else 1
        )
        if count < SOLAR_STALL_GIVE_UP_CYCLES:
            self._solar_stall = (key, count)
            return
        span = [
            solar_range[0] + timedelta(days=n)
            for n in range((solar_range[1] - solar_range[0]).days + 1)
        ]
        _LOGGER.warning(
            "Solar backfill made no progress on %s..%s for %d consecutive "
            "cycles (persistent AGL errors); marking the span as covered so "
            "the backfill can move on — those days remain a permanent hole",
            span[0],
            span[-1],
            count,
        )
        # No reading vouches for any day here, so the stale-key fill never
        # zeroes a stored row on this marker-only import (#300).
        await self._import_generation([], fetched_days=span, reading_days=())
        self._record_stall_give_up(span[0], span[-1], count)
        self._solar_stall = None

    def _record_stall_give_up(self, start: date, end: date, cycles: int) -> None:
        """Persist a stall give-up span and raise a Repairs issue (CO-16.4).

        The give-up writes zero-delta marker rows over the span, so the
        per-series coverage stats look healthy over the hole and the in-memory
        counter leaves no trace — this record is the only durable artifact.
        entry.data write follows the solar_heal pattern: no reload listener
        fires. Issue id is per-span so a later, different hole is not masked
        by a dismissal of an earlier one.
        """
        spans = list(self.config_entry.data.get(CONF_SOLAR_STALL_SPANS) or [])
        spans.append(
            {
                "start": start.isoformat(),
                "end": end.isoformat(),
                "cycles": cycles,
                "gave_up_at": dt_util.utcnow().isoformat(timespec="seconds"),
            }
        )
        self.hass.config_entries.async_update_entry(
            self.config_entry,
            data={
                **self.config_entry.data,
                CONF_SOLAR_STALL_SPANS: spans[-MAX_STALL_SPAN_RECORDS:],
            },
        )
        # entry_id not contract number (Class B stays out of the registry
        # store); the give-up DATE in the id means a recurrence of the same
        # span — possible after the user repairs the marker rows — raises a
        # fresh issue instead of staying swallowed by an old dismissal.
        gave_up_date = spans[-1]["gave_up_at"][:10]
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"solar_stall_gave_up_{self.config_entry.entry_id}"
            f"_{start.isoformat()}_{gave_up_date}",
            is_fixable=False,
            is_persistent=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key="solar_stall_gave_up",
            translation_placeholders={
                "start": start.isoformat(),
                "end": end.isoformat(),
                "cycles": str(cycles),
                "entry": self.config_entry.title,
            },
            learn_more_url=ISSUE_LEARN_MORE_URL,
        )

    async def _fetch_day_consumption(
        self, day: date, previous: bool, *, skipped: set[date] | None = None
    ) -> list[IntervalReading] | None:
        """Fetch one day of consumption intervals.

        Returns [] on a skippable AGL HTTP error (logged, the loop continues)
        and None on AGLRateLimitError OR AGLTransportError so the caller halts
        the chunk. Transport failures (network blip, timeout, challenge page)
        are endpoint-wide and transient — skipping the day would advance the
        resume point past it and leave a permanent hole (Codex on #157);
        halting retries the whole chunk next cycle instead. The skip tradeoff
        stays for genuine per-day HTTP errors (AGL permanently 500s very old
        dates — #34). A skipped day joins ``skipped`` when given — the
        empty list alone cannot tell an error from an HTTP-OK empty day.
        """
        try:
            if previous:
                return await self.client.async_get_usage_hourly_previous(
                    self.contract_number, day
                )
            return await self.client.async_get_usage_hourly(self.contract_number, day)
        except AGLRateLimitError as err:
            _LOGGER.warning(
                "AGL rate-limited at %s; halting backfill chunk: %s", day, err
            )
            return None
        except AGLTransportError as err:
            _LOGGER.warning(
                "Transport failure at %s; halting backfill chunk: %s", day, err
            )
            return None
        except AGLError as err:
            _LOGGER.debug("Fetch skip %s: %s", day, err)
            if skipped is not None:
                skipped.add(day)
            return []

    async def _fetch_day_solar(
        self, day: date, previous: bool
    ) -> list[IntervalReading] | None:
        """Fetch one day of solar feed-in intervals (same contract as above).

        Returns None on a skippable AGLError so the caller does NOT count the
        day as fetched (no zero-marker row). The day is retried while the
        resume point still trails it; once a LATER day in the chunk imports
        rows, resume moves past the gap and — outside the trailing rewindow —
        it is not revisited. Deliberate tradeoff, same skip-and-continue
        semantics as the consumption backfill (#34): halting at the first
        errored day would let a permanently-500ing old day (AGL does this on
        very old dates) stall the backfill and the period sensors forever,
        which is worse than a rare one-day historical hole.
        AGLRateLimitError and AGLTransportError propagate so the caller halts
        the whole chunk — transport failures are endpoint-wide/transient, and
        skipping the day would trade a retry for a permanent hole (Codex on
        #157).
        """
        try:
            return await self.client.async_get_solar_hourly(
                self.contract_number, day, previous=previous
            )
        except AGLRateLimitError, AGLTransportError:
            raise
        except AGLError as err:
            _LOGGER.debug("Solar fetch skip %s: %s", day, err)
            return None

    async def _fetch_solar_day_into(
        self,
        day: date,
        previous: bool,
        solar_intervals: list[IntervalReading],
        fetched_solar_days: list[date],
        reading_days: set[date],
        *,
        context_only: bool = False,
    ) -> str:
        """Fetch one solar day into the accumulators; classify the outcome.

        Returns "ok" (day fetched, marked covered), "skip" (per-day AGL HTTP
        error — unmarked, sweep is incomplete), or "halt" (429 or transport
        failure — caller halts the chunk; the whole thing retries next cycle).
        Only a *successful* fetch appends to `fetched_solar_days`, so a
        skipped day is retried while a heal is pending. A `context_only`
        day (the half-hour-zone overlap day, #292 A4) contributes its slots
        but is never marked covered: it was covered by an earlier cycle, and
        a zero-export marker for it could only overwrite real stored rows.
        A day that returned >= 1 reading (context-only included) also joins
        `reading_days`, the stale-key fill's provenance set (#300); an
        all-zero export day does not — it has no reading to vouch for it.
        """
        try:
            readings = await self._fetch_day_solar(day, previous)
        except (AGLRateLimitError, AGLTransportError) as err:
            _LOGGER.warning(
                "AGL %s at %s (solar); halting backfill chunk: %s",
                "rate limit"
                if isinstance(err, AGLRateLimitError)
                else "transport failure",
                day,
                err,
            )
            return "halt"
        if readings is None:
            return "skip"
        solar_intervals.extend(readings)
        if readings:
            reading_days.add(day)
        if not context_only:
            fetched_solar_days.append(day)
        return "ok"

    @staticmethod
    def _bucket_hourly(
        intervals: list[IntervalReading],
        vocab: Collection[str] = TOU_SERIES_TARIFFS,
    ) -> tuple[
        dict[datetime, float],
        dict[datetime, float],
        dict[str, dict[datetime, float]],
        dict[str, dict[datetime, float]],
        set[str],
    ]:
        """Bucket 30-min intervals into hourly aggregate + per-tariff sums.

        Returns (hour_cons, hour_cost, band_cons, band_cost, bands_this_batch).
        Per-tariff buckets are only populated for ``vocab`` rate types:
        TOU_SERIES_TARIFFS on the legacy path (v0.5.0), BAND_VOCAB for derived
        bands (#141, M5 — superoffpeak must land in a band), none for flat.
        """
        hour_cons: dict[datetime, float] = {}
        hour_cost: dict[datetime, float] = {}
        band_cons: dict[str, dict[datetime, float]] = {}
        band_cost: dict[str, dict[datetime, float]] = {}
        bands_this_batch: set[str] = set()
        for r in intervals:
            h = r.dt.replace(minute=0, second=0, microsecond=0)
            hour_cons[h] = hour_cons.get(h, 0.0) + r.kwh
            hour_cost[h] = hour_cost.get(h, 0.0) + r.cost_aud
            if r.rate_type in vocab:
                bc = band_cons.setdefault(r.rate_type, {})
                bk = band_cost.setdefault(r.rate_type, {})
                bc[h] = bc.get(h, 0.0) + r.kwh
                bk[h] = bk.get(h, 0.0) + r.cost_aud
                bands_this_batch.add(r.rate_type)
        return hour_cons, hour_cost, band_cons, band_cost, bands_this_batch

    def _fill_active(self) -> bool:
        """Whether the stale-key fill may run this import (#300).

        Only on the contract's OWN zone. On HA's fallback zone the parser
        neither corrects AGL's Sydney conversion nor windows the contract's
        real local day (it drops the day's first slots with a counted
        WARNING, deliberately loud — parser._IntervalTimestamps), so local
        dates are untrustworthy and a fill would zero corrected rows written
        on an earlier, correctly-zoned cycle. Identity check: a client mock's
        truthy attribute must not arm it.
        """
        return self.client.tz_is_contract is True

    async def _stored_hourly_states(
        self, stat_ids: Iterable[str], since: datetime
    ) -> dict[str, dict[datetime, float]]:
        """Stored hourly ``state`` per series, every row at/after ``since``.

        ONE batched executor read for the whole family (#300). Unbounded
        above on purpose: a stored row AFTER the batch's last key (a last
        day that errored this cycle) must be re-chained too, or it keeps a
        sum from the old chain. No read at all when the fill is inactive.
        A non-finite or negative stored state (never written by this
        integration) carries forward as 0.0, so the rebuilt chain can only
        rise.
        """
        if not self._fill_active():
            return {}
        from homeassistant.components.recorder.statistics import (
            statistics_during_period,
        )
        from homeassistant.helpers.recorder import get_instance

        ids = set(stat_ids)
        result = await get_instance(self.hass).async_add_executor_job(
            statistics_during_period,
            self.hass,
            since,
            None,
            ids,
            "hour",
            None,
            {"state"},
        )
        stored: dict[str, dict[datetime, float]] = {}
        for stat_id in ids:
            rows: dict[datetime, float] = {}
            for row in result.get(stat_id) or []:
                start, state = row.get("start"), row.get("state")
                if start is None or state is None:
                    continue
                key = datetime.fromtimestamp(float(start), tz=UTC)
                value = float(state)
                if key >= since:
                    rows[key] = value if math.isfinite(value) and value > 0 else 0.0
            stored[stat_id] = rows
        return stored

    def _key_days(self, key: datetime) -> set[date]:
        """Every contract-local date whose slots an hourly key holds (#300).

        The key holds the slots starting at ``key`` and ``key + 30 min``.
        In a whole-hour zone both share a date; in a half-hour zone the
        local-midnight straddle bucket holds two days, and a fill may only
        zero it when BOTH are authoritative.
        """
        tz = self._contract_tz()
        return {key.astimezone(tz).date(), (key + _SLOT).astimezone(tz).date()}

    def _stale_key_fill(
        self,
        series: dict[str, dict[datetime, float]],
        stored: Mapping[str, Mapping[datetime, float]],
        *,
        kwh_id: str,
        readings: list[IntervalReading],
        reading_days: Collection[date] | None,
        since: datetime,
        rekey: bool = False,
        partition_ids: Collection[str] = frozenset(),
    ) -> dict[str, dict[datetime, float]]:
        """Rewrite every stored key at/after ``since`` the batch has no value for.

        A convention change that moves slots between hourly keys (#292's
        timestamp correction, a downgrade and re-upgrade) leaves stored rows
        at keys the corrected batch never writes — the parser drops
        zero-on-zero slots, so "no batch data at a key" does not mean "key
        untouched". Such a row keeps its OLD running sum while every later
        row moves to the new chain: a downward step (#300, #114 class). A
        per-day AGL error mid-window does the same with the day's own kWh.

        So every stored key k >= ``since`` without a batch value is emitted:
        - 0.0 when every local day it holds (_key_days) is AUTHORITATIVE —
          the batch carries a reading dated that day AND, given
          ``reading_days``, that day's own fetch returned readings (a
          neighbour's trailing-slack row never vouches for a day);
        - otherwise its STORED state, carried forward unchanged, so a day
          the batch says nothing about keeps its hourly values exactly.
        Either way its sum is re-chained, so every row from ``since`` on is
        baseline + non-negative deltas — monotone without assuming every
        day was fetched. Fill only rewrites keys already stored; it never
        creates one. Baselines are untouched (strictly before ``since``).

        Conservation guard: a day whose stored energy would be zeroed is
        authoritative only if the batch has at least the day's stored kWh,
        less what the tail hour may legitimately hold of the next day's
        first slots (_non_conserving_days). Otherwise it carries forward, with
        one WARNING per import: a delivery regression stays visible rather
        than becoming silent kWh loss.

        ``rekey`` (a COMPLETE timezone re-alignment window only, #292 PR2b
        R2): a stale key that is a pure old-convention re-key of the batch
        (_rekey_matches; the provenance gate is unchanged) is exempt from
        that guard and zeroed across the family, so a day whose only excess
        is such a key passes, while a genuine regression on another key of
        the same day still carries forward with the WARNING. Never on a
        normal import.

        ``partition_ids`` (#141, D7 — band series of an entry that has EVER
        been configured; empty otherwise, so v0.5.0 output is unchanged):
        such a series' stale key is ALSO zeroed wherever the aggregate kWh
        series has a BATCH value — the batch speaks for that key's total, so
        the bands must partition it, even on a day that is not authoritative
        (a trailing-slack slot of an errored day). Without it the old band
        carries forward beside the new one: counted twice in the partition.
        Still re-chained, so still monotone; the fill still never creates a
        key, so a key no band ever stored keeps an empty partition (M1).
        """
        if not stored:
            return series
        gate = self._authoritative_days(readings, reading_days)
        stored_kwh = stored.get(kwh_id, {})
        rekeyed = (
            self._rekey_matches(readings, stored_kwh, series[kwh_id], gate)
            if rekey
            else set()
        )
        failed = self._non_conserving_days(
            readings, since, series[kwh_id], stored_kwh, gate, exempt=rekeyed
        )
        if failed:
            _LOGGER.warning(
                "AGL returned less energy than is stored for %d day(s) "
                "%s..%s; keeping their stored hourly values (#300)",
                len(failed),
                min(failed),
                max(failed),
            )
            gate -= failed
        stored_keys: set[datetime] = set().union(*stored.values())
        zero_ok = {key for key in stored_keys if self._key_days(key) <= gate}
        if rekeyed:
            _LOGGER.debug(
                "Re-alignment: %d stale old-convention key(s) re-keyed by the "
                "batch; zeroed (#292, #303)",
                len(rekeyed),
            )
            zero_ok |= rekeyed
        batch_keys = set(series[kwh_id]) if partition_ids else set()
        return {
            stat_id: self._fill_series(
                hourly,
                stored.get(stat_id, {}),
                zero_ok | batch_keys if stat_id in partition_ids else zero_ok,
            )
            for stat_id, hourly in series.items()
        }

    def _authoritative_days(
        self,
        readings: list[IntervalReading],
        reading_days: Collection[date] | None,
    ) -> set[date]:
        """Local dates the batch speaks for: dated by >= 1 READING (markers
        and buckets never count) and, given provenance, fetched as that day.
        Evaluated on the deduped readings before markers and the trim."""
        tz = self._contract_tz()
        days = {r.dt.astimezone(tz).date() for r in readings}
        return days if reading_days is None else days & set(reading_days)

    def _non_conserving_days(
        self,
        readings: list[IntervalReading],
        since: datetime,
        batch_kwh: Mapping[datetime, float],
        stored_kwh: Mapping[datetime, float],
        gate: set[date],
        *,
        exempt: Collection[datetime] = frozenset(),
    ) -> set[date]:
        """Authoritative days that would lose stored kWh to a zero fill.

        Only days holding a would-be-zeroed key with stored energy are
        checked, so the steady state (no stale keys) costs nothing. An
        ``exempt`` key (a pure re-key the batch re-emits at its true hour,
        #292 PR2b R2) neither puts its day at risk nor counts as owed.

        The correction only ever moves a reading LATER (#292), so a pure
        re-key can shift into a day's keys at most the next day's opening
        slots, which land in its last hour. A day passes when its batch kWh
        >= the stored kWh at keys dated that day, minus the stored kWh at
        those keys in the hour before the next local midnight. Both sides
        count only slots/keys at/after ``since`` (the batch's own window).
        """
        at_risk: set[date] = set()
        for key, state in stored_kwh.items():
            if state > 0 and key not in batch_kwh and key not in exempt:
                days = self._key_days(key)
                if days <= gate:
                    at_risk |= days
        if not at_risk:
            return set()
        tz = self._contract_tz()
        batch: dict[date, float] = dict.fromkeys(at_risk, 0.0)
        for r in readings:
            day = r.dt.astimezone(tz).date()
            if r.dt >= since and day in batch:
                batch[day] += r.kwh
        # Stored kWh per day, less the tail-hour allowance: keys from one
        # hour before the next local midnight on are not owed.
        tails = {
            day: self._local_midnight_utc(day + timedelta(days=1)) - timedelta(hours=1)
            for day in at_risk
        }
        owed: dict[date, float] = dict.fromkeys(at_risk, 0.0)
        for key, state in stored_kwh.items():
            day = key.astimezone(tz).date()
            if day in owed and key < tails[day] and key not in exempt:
                owed[day] += state
        return {
            day for day in at_risk if batch[day] < owed[day] - _CONSERVATION_SLACK_KWH
        }

    @staticmethod
    def _fill_series(
        hourly: dict[datetime, float],
        stored: Mapping[datetime, float],
        zero_ok: set[datetime],
    ) -> dict[datetime, float]:
        """One series' hourly values with its stale stored keys filled in:
        0.0 on an authoritative key, else the stored state carried forward.
        Batch values always win; no key outside ``stored`` is added."""
        filled = dict(hourly)
        for key, state in stored.items():
            if key not in filled:
                filled[key] = 0.0 if key in zero_ok else state
        return filled

    async def _import_intervals(
        self,
        intervals: list[IntervalReading],
        *,
        known_bands: frozenset[str] = frozenset(),
        reading_days: Collection[date] | None = None,
        junction: bool = False,
    ) -> None:
        """Aggregate 30-min intervals to hourly and push to recorder statistics.

        Always writes the aggregate consumption + cost series. On a ToU
        contract — when any peak/offpeak/shoulder interval has ever been seen
        (`known_bands`) or appears in this batch — it ALSO writes a per-tariff
        series for every tariff type present, so the per-tariff series sum back
        to the aggregate with no lost kWh. Flat-rate contracts (only `normal`)
        get the aggregate series alone, exactly as before.

        Every series' cumulative-sum baseline (aggregate AND per-tariff) is
        looked up against the recorder using the hour right before the EARLIEST
        fetched interval as the cutoff — never a fetch_start-derived UTC
        midnight. AGL's period= query is interpreted in the contract's local
        timezone, so the first interval of a day query lands at local midnight
        in UTC ((fetch_start - 1)T14:00Z for AEST, once the parser has undone
        AGL's Sydney conversion — #292), and a fixed-UTC cutoff would fold
        ~10 h of about-to-be-overwritten old sums into the baseline and
        re-add them — spiking the cumulative sum every local midnight.

        Half-hour zones (#292 A4): when the batch's earliest slot sits at :30
        past the UTC hour, its first hourly bucket is shared with the previous
        local day and is dropped from EVERY series (aggregate, cost, each ToU
        band) before the baseline cutoff is taken — the stored full row keeps
        the other half and the chain continues from the next hour. See
        _straddle_trim_before.

        Stale-key fill (#300): every import also rewrites the stored hourly
        rows at/after the batch's first key that the batch has no value for
        — zeroed on a day the batch is authoritative for, carried forward
        otherwise — so no stored row keeps a sum from an older chain. See
        _stale_key_fill. ``reading_days`` is the fetch provenance for that
        gate (the days whose own fetch returned readings); None trusts every
        local date the batch's readings fall on, for callers importing a
        self-contained batch.

        ``junction`` (a COMPLETE timezone re-alignment window only, #292
        PR2b R1/R2): the hour below the window is rewritten so the slots the
        OLD chain counted there move to their true hour — see
        _realign_junction — and a stale key that is a pure old-convention
        re-key of the batch is zeroed despite the conservation guard — see
        _rekey_matches. Never on a normal import.
        """
        from homeassistant.const import UnitOfEnergy

        stat_id_cons = f"{DOMAIN}:{STAT_CONSUMPTION}_{self.contract_number}"
        stat_id_cost = f"{DOMAIN}:{STAT_COST}_{self.contract_number}"
        band_plan = self._band_plan

        intervals = _dedupe_slots(intervals)
        raw_types = Counter(r.rate_type for r in intervals)
        # AGL's own tag per slot, before re-banding: the old-convention rows
        # below a re-alignment window were stored under it (#141 P2-1).
        raw_type = {r.dt: r.rate_type for r in intervals}
        # #141: from here on, inside this import, `rate_type` means the
        # STATISTICS band — AGL's tag on the legacy path, the locally derived
        # band otherwise — so bucketing, the junction picks and the re-key
        # all read ONE attribution.
        intervals = self._attribute_bands(intervals, band_plan)

        # Aggregate hourly buckets (all intervals) + per-tariff hourly buckets.
        buckets = self._trimmed_buckets(
            intervals,
            self._straddle_trim_before(intervals),
            self._bucket_vocab(band_plan),
        )
        hour_cons = buckets[0]

        # Nothing fetched → nothing to import, and no baseline lookup needed.
        if not hour_cons:
            return

        # Baseline cutoff = the earliest fetched interval hour. _get_baseline_sums
        # returns the cumulative sum at the last hour strictly before it, so the
        # to-be-overwritten rewindow rows are excluded regardless of timezone/DST.
        cutoff = min(hour_cons)
        self.band_profile = band_profile(
            intervals,
            raw_types,
            self._contract_tz(),
            (band_plan.config or {}).get("rates", {}),
        )

        series, picks, band_ids, tou_seen, bands = self._consumption_series(
            buckets, known_bands, band_plan
        )

        # Aggregate + per-tariff baselines and the stored rows for the fill,
        # overlapped on the executor. _get_tariff_baseline_sums short-circuits
        # to {} for an empty band set (flat-rate contract), so no extra
        # recorder round-trip is incurred there. A re-alignment junction
        # reads the stored rows first: its verdict decides the cutoff.
        if junction:
            cutoff, stored = await self._realign_junction(
                series,
                intervals,
                cutoff,
                kwh_id=stat_id_cons,
                picks=picks,
                stored_type=raw_type,
            )
            (initial_cons_sum, initial_cost_sum), band_sums = await asyncio.gather(
                self._get_baseline_sums(stat_id_cons, stat_id_cost, cutoff),
                self._get_tariff_baseline_sums(band_ids, cutoff),
            )
        else:
            (
                (initial_cons_sum, initial_cost_sum),
                band_sums,
                stored,
            ) = await asyncio.gather(
                self._get_baseline_sums(stat_id_cons, stat_id_cost, cutoff),
                self._get_tariff_baseline_sums(band_ids, cutoff),
                self._stored_hourly_states(series, cutoff),
            )
        # The applied-history ``from`` is the import's REAL first hour — after
        # a re-alignment junction has moved the cutoff down to ``prev``.
        self._last_cons_cutoff = cutoff
        series = self._stale_key_fill(
            series,
            stored,
            kwh_id=stat_id_cons,
            readings=intervals,
            reading_days=reading_days,
            since=cutoff,
            rekey=junction,
            partition_ids=band_ids if band_plan.ever_configured else frozenset(),
        )
        # Record the basis BEFORE its rows are queued (no await in between): a
        # later failure in the cycle must not leave band rows that a return to
        # legacy no longer knows about.
        self._record_band_basis(band_plan)

        kwh = UnitOfEnergy.KILO_WATT_HOUR
        contract = self.contract_number

        # Aggregate series (always; consumption first, then cost).
        cons_sum = self._emit_series(
            stat_id=stat_id_cons,
            name=f"AGL Electricity Consumption ({contract})",
            unit=kwh,
            unit_class="energy",
            hourly=series[stat_id_cons],
            initial_sum=initial_cons_sum,
        )
        self._emit_series(
            stat_id=stat_id_cost,
            name=f"AGL Electricity Cost ({contract})",
            unit="AUD",
            unit_class=None,
            hourly=series[stat_id_cost],
            initial_sum=initial_cost_sum,
        )

        # Per-tariff series (ToU contracts / configured bands only).
        self._active_tou_bands |= tou_seen
        if bands:
            self._emit_tariff_series(series, band_sums, bands)

        # Update the in-memory cumulative for the TOTAL_INCREASING sensor.
        # hour_cons is non-empty here (we returned early otherwise).
        self._latest_cumulative_kwh = cons_sum

    def _consumption_series(
        self,
        buckets: _HourlyBuckets,
        known_bands: frozenset[str],
        band_plan: _BandPlan = _LEGACY_PLAN,
    ) -> tuple[
        dict[str, dict[datetime, float]],
        dict[str, _SeriesPick],
        set[str],
        set[str],
        tuple[str, ...],
    ]:
        """Every series one consumption import may emit, keyed by statistic id.

        Returns (series, picks, band_ids, tou_seen, bands). Per-tariff series
        join for the band family (_band_family); a band absent from this
        batch enters EMPTY so the stale-key fill can still rewrite — retire —
        its stored rows (#300, #141) — an empty band that has none is never
        emitted. ``picks`` says what each series sums, for the re-alignment
        junction (#292 PR2b R1).
        """
        hour_cons, hour_cost, band_cons, band_cost, bands_this_batch = buckets
        stat_id_cons = f"{DOMAIN}:{STAT_CONSUMPTION}_{self.contract_number}"
        stat_id_cost = f"{DOMAIN}:{STAT_COST}_{self.contract_number}"
        bands, tou_seen = self._band_family(band_plan, known_bands, bands_this_batch)
        series = {stat_id_cons: hour_cons, stat_id_cost: hour_cost}
        picks = {stat_id_cons: _SeriesPick(), stat_id_cost: _SeriesPick(cost=True)}
        band_ids: set[str] = set()
        for tariff in bands:
            cons_id, cost_id = self._tariff_stat_ids(tariff)
            series[cons_id] = band_cons.get(tariff, {})
            series[cost_id] = band_cost.get(tariff, {})
            picks[cons_id] = _SeriesPick(tariff)
            picks[cost_id] = _SeriesPick(tariff, cost=True)
            band_ids.update((cons_id, cost_id))
        return series, picks, band_ids, tou_seen, bands

    @staticmethod
    def _band_family(
        band_plan: _BandPlan,
        known_bands: frozenset[str],
        bands_this_batch: set[str],
    ) -> tuple[tuple[str, ...], set[str]]:
        """(bands this import emits, legacy tou_seen).

        Legacy keeps v0.5.0's gate EXACTLY (M3): bands are written only on a
        contract seen using peak/offpeak/shoulder, over TOU_SERIES_TARIFFS; an
        entry that was ever configured also carries superoffpeak so a return
        to legacy retires it. An entry whose windows have written band series
        skips the gate: with every AGL tag "normal" nothing else would keep
        them written, and a dashboard built on them would silently stop. An
        entry that only ever chose Flat keeps the gate (no stray Anytime
        series on a flat plan). Derived and flat modes carry every BAND_VOCAB
        band (M5): configured bands take the batch, the rest enter empty and
        the fill retires whatever they have stored at/after the cutoff —
        without the family depending on a stored-band read. Held, suspended
        and invalid modes write no band rows at all (AC6).
        """
        if band_plan.mode == BAND_MODE_LEGACY:
            tou_seen = (set(known_bands) | bands_this_batch) & set(TOU_BANDS)
            if not tou_seen and not band_plan.ever_derived:
                return (), tou_seen
            if not band_plan.ever_configured:
                return TOU_SERIES_TARIFFS, tou_seen
            return BAND_VOCAB, tou_seen
        if band_plan.mode in (BAND_MODE_DERIVED, BAND_MODE_FLAT):
            return BAND_VOCAB, set()
        return (), set()

    @staticmethod
    def _bucket_vocab(band_plan: _BandPlan) -> tuple[str, ...]:
        """Rate types bucketed into band series (see _bucket_hourly)."""
        if band_plan.mode == BAND_MODE_DERIVED:
            return BAND_VOCAB
        if band_plan.mode == BAND_MODE_LEGACY:
            return TOU_SERIES_TARIFFS
        return ()

    def _attribute_bands(
        self, intervals: list[IntervalReading], band_plan: _BandPlan
    ) -> list[IntervalReading]:
        """Derived mode: copies with ``rate_type`` set to the local band (AC1).

        The band comes from the slot's CORRECTED (#292) start in the contract
        zone — derived mode is only ever resolved with ``tz_is_contract is
        True`` — and AGL's ``consumption.type`` plays no part. Every other
        mode returns the readings unchanged.
        """
        table = band_plan.table
        if band_plan.mode != BAND_MODE_DERIVED or table is None:
            return intervals
        tz = self._contract_tz()
        return [
            dataclasses.replace(r, rate_type=band_of(r.dt, tz, table))
            for r in intervals
        ]

    @classmethod
    def _trimmed_buckets(
        cls,
        intervals: list[IntervalReading],
        trim_before: datetime | None,
        vocab: Collection[str] = TOU_SERIES_TARIFFS,
    ) -> _HourlyBuckets:
        """_bucket_hourly with the A4 straddle trim applied to every series."""
        hour_cons, hour_cost, band_cons, band_cost, bands_this_batch = (
            cls._bucket_hourly(intervals, vocab)
        )
        if trim_before is not None:
            hour_cons = cls._drop_before(hour_cons, trim_before)
            hour_cost = cls._drop_before(hour_cost, trim_before)
            band_cons = cls._drop_bands_before(band_cons, trim_before)
            band_cost = cls._drop_bands_before(band_cost, trim_before)
            bands_this_batch &= set(band_cons)
        return hour_cons, hour_cost, band_cons, band_cost, bands_this_batch

    async def _realign_junction(
        self,
        series: dict[str, dict[datetime, float]],
        intervals: list[IntervalReading],
        cutoff: datetime,
        *,
        kwh_id: str,
        picks: Mapping[str, _SeriesPick],
        stored_type: Mapping[datetime, str] | None = None,
    ) -> tuple[datetime, dict[str, dict[datetime, float]]]:
        """Rewrite the hour below a re-alignment window (#292 PR2b R1).

        Returns (cutoff, stored): the import's baseline cutoff and the stored
        rows at/after it for the stale-key fill, from ONE batched read.

        Below the window the stored rows are in the OLD convention, where a
        slot sits at the instant AGL reported (agl_reported_timestamp) — 30
        min early in SA, 1 h early in QLD while Sydney is on DST — so the
        hour ``prev`` just below ``cutoff`` holds slots the batch re-emits at
        their true hour (SA the floor's 00:30, QLD-in-DST the floor's first
        hour, generation the first export slot after dawn). Importing from
        ``cutoff`` would count them twice. When _junction_matched confirms
        that old shape, ``prev`` joins every series with

            state = stored(prev) - Σ(matched old bucket) + Σ(trimmed half)

        — the trimmed half being the batch slots whose CORRECTED hour is
        ``prev`` (the SA floor's 00:00 slot, dropped by the A4 straddle
        trim) — and the cutoff moves to ``prev``, so the chain is rebuilt
        through the rewritten row: every moved slot in its true hour, the
        floor-day bar exact (SA keeps the floor-1 23:30 slot in its old row,
        on the same day bar). For 0.5.0-beta.1/beta.2 history (variant b)
        the same formula restores the floor's 00:00 slot those releases
        never stored.

        Cost and ToU bands follow the aggregate-kWh verdict, never their
        own, and subtract the matched slots at the batch's CURRENT value.
        Bands subtract them under the type they were STORED under —
        ``stored_type``, AGL's raw tag per slot, since the old-convention
        rows predate #141's derived bands — so a slot whose derived band
        differs leaves the band that holds it, while the trimmed half (new
        rows) keeps its derived band (#141 P2-1). A state that would go
        negative (a re-price up, or AGL re-typed a slot since it was stored)
        is clamped at 0 (DEBUG-logged), never a reason to double-count the
        aggregate; a re-price down, or the old band of a slot AGL re-typed,
        keeps at most the matched slots of over-count. A series
        with neither a stored ``prev`` row nor trimmed slots is skipped; a
        band holding a trimmed slot gains its ``prev`` key (the restored
        00:00 slot), and no other key is created — bands take
        no trimmed slot in Flat mode, which writes no band rows. Not confirmed (history
        written by the corrected parser, C10; a re-sweep over realigned
        rows; an ambiguous flat day; no API zone): ``prev`` is left
        untouched and the import starts at ``cutoff`` exactly as a normal
        one.
        """
        prev = cutoff - _HOUR
        stored = await self._stored_hourly_states(series, prev)
        matched = self._junction_matched(intervals, stored.get(kwh_id, {}), cutoff)
        if matched is None:
            _LOGGER.debug(
                "Re-alignment junction at %s: stored rows not confirmed as the "
                "old convention; left untouched (#292)",
                cutoff.isoformat(),
            )
            return cutoff, {
                stat_id: {key: v for key, v in rows.items() if key >= cutoff}
                for stat_id, rows in stored.items()
            }
        trimmed = [r for r in intervals if r.dt < cutoff]
        if stored_type is not None:
            matched = [
                dataclasses.replace(r, rate_type=stored_type.get(r.dt, r.rate_type))
                for r in matched
            ]
        flat = self._band_plan.mode == BAND_MODE_FLAT
        for stat_id, pick in picks.items():
            row = stored.get(stat_id, {}).get(prev)
            # Flat mode writes no band rows: a stored band gives up the moved
            # slots like any other but takes none back, and none is started.
            added = [] if flat and pick.tariff is not None else trimmed
            if row is None and not pick.members(added):
                continue
            state = (row or 0.0) - pick.total(matched) + pick.total(added)
            if state < -_CONSERVATION_SLACK_KWH:
                _LOGGER.debug(
                    "Re-alignment junction: %s at %s would go negative (%.6f); "
                    "clamped to 0 (re-priced or re-typed since stored, #292)",
                    stat_id,
                    prev.isoformat(),
                    state,
                )
            series[stat_id][prev] = max(0.0, state)
        _LOGGER.debug(
            "Re-alignment junction at %s: %d slot(s) moved out of the hour "
            "below the window (#292)",
            cutoff.isoformat(),
            len(matched),
        )
        return prev, stored

    def _junction_matched(
        self,
        intervals: list[IntervalReading],
        stored_kwh: Mapping[datetime, float],
        cutoff: datetime,
    ) -> list[IntervalReading] | None:
        """The old-convention bucket the stored hour below ``cutoff`` holds,
        or None when the stored rows are not confirmed old-convention.

        Decided on the aggregate kWh series alone, from rows already read:
        - the floor day's interior keys hold the OLD bucketing of the batch
          and it differs from the new one somewhere (_floor_day_is_old). One
          hour alone false-positives on a flat night profile (new-convention
          SA: a 23:30 reading equal to the next 00:30) and would make a
          re-sweep over realigned rows lose a slot;
        - stored(prev) equals, within _CONSERVATION_SLACK_KWH, one of two old
          buckets at ``prev``: (a) every batch reading AGL reported in
          [prev, cutoff), what v0.4 stored; (b) the same minus the readings
          reported before the contract-local midnight of their own corrected
          date, what 0.5.0-beta.1/beta.2 stored (their day window dropped
          those). Returns the matched variant's readings.
        """
        prev = cutoff - _HOUR
        stored = stored_kwh.get(prev)
        old = self._old_buckets(intervals)
        if stored is None or old is None:
            return None
        if not self._floor_day_is_old(intervals, old, stored_kwh, cutoff):
            return None
        tz = self._contract_tz()
        full = old.get(prev, [])
        windowed = [
            (reported, r)
            for reported, r in full
            if reported >= self._local_midnight_utc(r.dt.astimezone(tz).date())
        ]
        for variant in (full, windowed):
            readings = [r for _, r in variant]
            if readings and (
                abs(stored - sum(r.kwh for r in readings)) <= _CONSERVATION_SLACK_KWH
            ):
                return readings
        return None

    def _floor_day_is_old(
        self,
        intervals: list[IntervalReading],
        old: Mapping[datetime, list[tuple[datetime, IntervalReading]]],
        stored_kwh: Mapping[datetime, float],
        cutoff: datetime,
    ) -> bool:
        """Whether the window's first local day is stored in the OLD convention.

        Over its interior keys — after ``cutoff`` and early enough that both
        bucketings hold only that day's slots (key + 2 h <= next local
        midnight, the shift being at most 1 h) — every stored kWh row must
        equal the batch's old-convention bucket, and at least one key must
        tell the conventions apart. A day where they never differ (flat
        profile, no shift) is ambiguous: not confirmed, nothing moved.
        """
        tz = self._contract_tz()
        end = self._local_midnight_utc(cutoff.astimezone(tz).date() + timedelta(days=1))
        new: dict[datetime, float] = {}
        for r in intervals:
            if r.dt < end:
                hour = r.dt.replace(minute=0, second=0, microsecond=0)
                new[hour] = new.get(hour, 0.0) + r.kwh
        differs = False
        key = cutoff + _HOUR
        while key + 2 * _HOUR <= end:
            old_kwh = sum(r.kwh for _, r in old.get(key, ()))
            if abs(stored_kwh.get(key, 0.0) - old_kwh) > _CONSERVATION_SLACK_KWH:
                return False
            differs |= abs(old_kwh - new.get(key, 0.0)) > _CONSERVATION_SLACK_KWH
            key += _HOUR
        return differs

    def _old_buckets(
        self, readings: Iterable[IntervalReading]
    ) -> dict[datetime, list[tuple[datetime, IntervalReading]]] | None:
        """Readings keyed by the hour a release before the correction stored
        them at (agl_reported_timestamp, floored), each with that reported
        instant; None without the API zone (C7: nothing can be inverted)."""
        api_tz = agl_api_tz()
        if api_tz is None:
            return None
        tz = self._contract_tz()
        old: dict[datetime, list[tuple[datetime, IntervalReading]]] = {}
        for r in readings:
            reported = agl_reported_timestamp(r.dt, api_tz=api_tz, contract_tz=tz)
            key = reported.replace(minute=0, second=0, microsecond=0)
            old.setdefault(key, []).append((reported, r))
        return old

    def _rekey_matches(
        self,
        readings: list[IntervalReading],
        stored_kwh: Mapping[datetime, float],
        batch_kwh: Mapping[datetime, float],
        gate: set[date],
    ) -> set[datetime]:
        """Stale keys that are a pure old-convention re-key of the batch.

        Re-alignment imports only (#292 PR2b R2, #303). A release before the
        correction stored a slot at the hour AGL reported it. A stored key
        the batch has no value for, whose kWh equals (within
        _CONSERVATION_SLACK_KWH) the batch readings the OLD convention puts
        there, holds nothing but slots the batch re-emits at their true
        hour. That is the first-poll dawn double count: beta.3/beta.4
        re-timed the trailing week from a cutoff with the old dawn key just
        below it, so that day stores the dawn slot twice and the #301
        conservation guard (rightly, for a normal import) refuses to zero
        it. Decided once per FAMILY on its kWh series; a match is exempt
        from the conservation check and zeroed in every series of the
        family (cost, credit, each band).

        It never bypasses provenance: (i) every day the key holds is already
        in ``gate``; (ii) every reading counted is dated on one of those
        days — a cross-midnight coincidence (a flat night's 23:00 hour vs
        the next day's 00:00 pair) never matches, and the tail allowance
        already covers a genuine one; (iii) stored kWh > slack.
        """
        old = self._old_buckets(readings)
        if old is None:
            return set()
        tz = self._contract_tz()
        matched: set[datetime] = set()
        for key, state in stored_kwh.items():
            if key in batch_kwh or state <= _CONSERVATION_SLACK_KWH:
                continue
            days = self._key_days(key)
            slots = [r for _, r in old.get(key, ())]
            if not slots or not days <= gate:
                continue
            if any(r.dt.astimezone(tz).date() not in days for r in slots):
                continue
            if abs(state - sum(r.kwh for r in slots)) <= _CONSERVATION_SLACK_KWH:
                matched.add(key)
        return matched

    def _emit_tariff_series(
        self,
        series: Mapping[str, dict[datetime, float]],
        band_sums: Mapping[str, float],
        bands: Iterable[str],
    ) -> None:
        """Emit each per-tariff consumption/cost series that has rows to write.

        A series is emitted when the batch OR the stale-key fill gave it
        rows (#300); an empty one is skipped, so a band with neither batch
        data nor stored rows is never created.
        """
        from homeassistant.const import UnitOfEnergy

        contract = self.contract_number
        for tariff in bands:
            cons_id, cost_id = self._tariff_stat_ids(tariff)
            label = TARIFF_LABELS.get(tariff, tariff.title())
            for stat_id, name, unit, unit_class in (
                (
                    cons_id,
                    f"AGL Electricity Consumption {label} ({contract})",
                    UnitOfEnergy.KILO_WATT_HOUR,
                    "energy",
                ),
                (cost_id, f"AGL Electricity Cost {label} ({contract})", "AUD", None),
            ):
                hourly = series.get(stat_id)
                if not hourly:
                    continue
                self._emit_series(
                    stat_id=stat_id,
                    name=name,
                    unit=unit,
                    unit_class=unit_class,
                    hourly=hourly,
                    initial_sum=band_sums.get(stat_id, 0.0),
                )

    def _emit_series(
        self,
        *,
        stat_id: str,
        name: str,
        unit: str,
        unit_class: str | None,
        hourly: dict[datetime, float],
        initial_sum: float,
    ) -> float:
        """Build the cumulative hourly rows for one series and import them.

        Idempotent on (statistic_id, start) — safe for rewindow overwrites.
        Returns the final cumulative sum.
        """
        # Local imports: recorder must not be imported at module level.
        from homeassistant.components.recorder.models import (
            StatisticData,
            StatisticMeanType,
            StatisticMetaData,
        )
        from homeassistant.components.recorder.statistics import (
            async_add_external_statistics,
        )

        running = initial_sum
        stats: list[StatisticData] = []
        for h in sorted(hourly):
            running += hourly[h]
            stats.append(StatisticData(start=h, state=hourly[h], sum=running))
        async_add_external_statistics(
            self.hass,
            StatisticMetaData(
                mean_type=StatisticMeanType.NONE,
                unit_class=unit_class,
                has_sum=True,
                name=name,
                source=DOMAIN,
                statistic_id=stat_id,
                unit_of_measurement=unit,
            ),
            stats,
        )
        return running

    async def _import_generation(
        self,
        intervals: list[IntervalReading],
        *,
        fetched_days: Iterable[date] = (),
        reading_days: Collection[date] | None = None,
        junction: bool = False,
    ) -> None:
        """Aggregate solar feed-in intervals to hourly and push to statistics.

        Writes haggle:generation_<contract> (exported kWh, unit_class="energy"
        so it appears in the Energy dashboard "Return to grid" picker) and
        haggle:generation_credit_<contract> (AUD feed-in credit). Uses the same
        earliest-fetched-hour baseline cutoff as the consumption import — see
        _import_intervals for why a fetch_start-derived UTC midnight is wrong.

        A successfully fetched day whose intervals all filtered out (zero
        export: cloudy day, or a solar system newer than the backfill floor)
        still gets ONE zero-delta marker row at the first full hour of local
        midnight so the generation resume point advances. Without it the
        backfill would refetch the same all-zero chunk forever and the
        bill-period sensors would never unlock (Codex review, PR #144). An
        AEMO-lag placeholder day marked this way self-heals: the trailing
        rewindow re-fetches the last REWINDOW_DAYS and the idempotent import
        overwrites the marker (data lag is 24-48 h, well inside the window).

        Local midnight is the CONTRACT zone's (#268). In a half-hour zone the
        marker is CEILED to the next full hour (#292 A4(e)), never floored:
        the floored hour is the straddle bucket holding the previous day's
        23:30 export, and a zero marker there would overwrite it. The same
        straddle trim as _import_intervals drops the batch's shared first
        bucket (markers included) before the baseline cutoff is taken.

        Stale-key fill (#300): same rule as _import_intervals, over the
        generation and credit series, gated on feedIn READINGS — an all-zero
        export day is not a reading day, so its stored rows (an old floored
        marker included) are carried forward, never zeroed. Markers are
        added after the gate is fixed and keep their #292 A4(e) key.

        ``junction`` (a COMPLETE generation re-alignment window, #292 PR2b
        R1/R2): the hour below the window gives up the export slot the OLD
        chain counted there — the first one after dawn — to its true hour
        (_realign_junction), and a stale old dawn key the batch re-keys is
        zeroed despite the conservation guard (_rekey_matches, #303).
        """
        from homeassistant.const import UnitOfEnergy

        stat_id_gen, stat_id_credit = self._generation_stat_ids()
        intervals = _dedupe_slots(intervals)
        hour_kwh, hour_credit = self._generation_buckets(
            intervals, list(fetched_days), self._straddle_trim_before(intervals)
        )

        if not hour_kwh:
            return

        cutoff = min(hour_kwh)
        series = {stat_id_gen: hour_kwh, stat_id_credit: hour_credit}
        if junction:
            cutoff, stored = await self._realign_junction(
                series,
                intervals,
                cutoff,
                kwh_id=stat_id_gen,
                picks={
                    stat_id_gen: _SeriesPick(),
                    stat_id_credit: _SeriesPick(cost=True),
                },
            )
            base_gen, base_credit = await self._get_baseline_sums(
                stat_id_gen, stat_id_credit, cutoff
            )
        else:
            (base_gen, base_credit), stored = await asyncio.gather(
                self._get_baseline_sums(stat_id_gen, stat_id_credit, cutoff),
                self._stored_hourly_states(series, cutoff),
            )
        series = self._stale_key_fill(
            series,
            stored,
            kwh_id=stat_id_gen,
            readings=intervals,
            reading_days=reading_days,
            since=cutoff,
            rekey=junction,
        )

        contract = self.contract_number
        gen_sum = self._emit_series(
            stat_id=stat_id_gen,
            name=f"AGL Solar Generation ({contract})",
            unit=UnitOfEnergy.KILO_WATT_HOUR,
            unit_class="energy",
            hourly=series[stat_id_gen],
            initial_sum=base_gen,
        )
        credit_sum = self._emit_series(
            stat_id=stat_id_credit,
            name=f"AGL Solar Feed-in Credit ({contract})",
            unit="AUD",
            unit_class=None,
            hourly=series[stat_id_credit],
            initial_sum=base_credit,
        )
        self._latest_generation_kwh = gen_sum
        self._latest_generation_credit = credit_sum

    def _generation_buckets(
        self,
        intervals: list[IntervalReading],
        fetched_days: list[date],
        trim_before: datetime | None,
    ) -> tuple[dict[datetime, float], dict[datetime, float]]:
        """Hourly (kWh, credit) buckets of one generation batch: readings,
        then one zero-delta marker per fetched day without any (#292
        A4(e): ceiled to the first full hour), then the straddle trim."""
        hour_kwh: dict[datetime, float] = {}
        hour_credit: dict[datetime, float] = {}
        for r in intervals:
            h = r.dt.replace(minute=0, second=0, microsecond=0)
            hour_kwh[h] = hour_kwh.get(h, 0.0) + r.kwh
            hour_credit[h] = hour_credit.get(h, 0.0) + r.cost_aud

        for day in fetched_days:
            day_start = self._local_midnight_utc(day)
            day_end = self._local_midnight_utc(day + timedelta(days=1))
            if any(day_start <= h < day_end for h in hour_kwh):
                continue
            marker = self._first_full_hour(day_start)
            hour_kwh.setdefault(marker, 0.0)
            hour_credit.setdefault(marker, 0.0)

        if trim_before is not None:
            hour_kwh = self._drop_before(hour_kwh, trim_before)
            hour_credit = self._drop_before(hour_credit, trim_before)
        return hour_kwh, hour_credit
