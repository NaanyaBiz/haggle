# Energy dashboard setup

Haggle feeds your AGL smart-meter history into Home Assistant as **external
statistics** — series named `haggle:…` that carry your real half-hourly usage,
written to the hours the energy was actually used. These, not the sensor
entities, are what belongs in the Energy dashboard.

> **The one rule:** in the Energy dashboard, always pick a `haggle:…`
> statistic (display names start with "AGL …"). Never pick a `sensor.…`
> entity. The sensor entities update once per daily poll, so the dashboard
> would attribute a whole day's energy to the poll hour — one big bar, on the
> wrong day (see [Troubleshooting](#troubleshooting) below).

## Which sources to add

Find your exact statistic IDs under **Developer Tools → Statistics**
(filter "haggle"). `<contract>` below is your AGL contract number.

| Your plan | Grid consumption | Return to grid (solar) | Do **not** add |
|---|---|---|---|
| **Flat rate** | `haggle:consumption_<contract>` — "AGL Electricity Consumption (…)" | — | any `sensor.…` entity |
| **Time-of-Use** | the per-tariff series only: `haggle:consumption_peak_…`, `…_offpeak_…`, `…_shoulder_…`, `…_normal_…`, `…_superoffpeak_…` ("AGL Electricity Consumption Peak/Off-Peak/Shoulder/Anytime/Super Off-Peak (…)"), every one that has data — retired ones included (see [Tariff windows](#tariff-windows-time-of-use-plans)) | — | the aggregate `haggle:consumption_<contract>` **as well** — the per-tariff series are a partition of it, so adding both counts every kWh twice |
| **Solar** (either plan type) | as above for your plan type | `haggle:generation_<contract>` — "AGL Solar Generation (…)" | any `sensor.…` entity |

Each consumption series has a matching cost series (`haggle:cost_…`,
`haggle:generation_credit_…`) if you use the dashboard's cost tracking.

## Tariff windows (time-of-use plans)

AGL attaches a tariff tag to every half-hour reading, and Haggle used to
split the per-band series by that tag. The tag often does not match the
plan: peak-rate usage arrives tagged "Anytime", and some flat-rate plans
show a spurious Peak band (#126, #224, #292). You can now tell Haggle
your plan's times instead.

**Set it up:** Settings → Devices & services → Haggle → **Configure** →
**Tariff windows**.

| Field | What to enter |
|---|---|
| Plan structure | **Time-of-use windows** for a ToU or EV plan; **Flat rate** for a single-rate plan (no per-band series); **Not configured** keeps the old tag-based split. |
| Fallback band | Where any time not covered by a window goes: **Off-Peak** for peak/shoulder/off-peak plans, **Anytime** for "one general rate plus cheaper windows" plans (most EV plans). |
| Peak / Shoulder / Off-Peak / Super Off-Peak windows | Times from your bill, local wall-clock time, half-hour steps: `15:00-21:00`. Separate several with commas. Add `weekdays` or `weekends` after a window that applies only on those days: `07:00-09:00 weekdays, 17:00-20:00 weekdays`. A window may wrap past midnight: `22:00-07:00`. |
| Rates (optional) | c/kWh including GST, as printed on the bill. They only feed the rate sensors (with a `rate_source` attribute); cost statistics always use AGL's own per-reading amounts. |

Examples:

| Plan | Windows | Fallback |
|---|---|---|
| Ausgrid-style 3-band (#126 bill) | Peak `15:00-21:00`, Shoulder `10:00-14:00` | Off-Peak |
| EV plan (cheap overnight window) | Super Off-Peak `00:00-06:00` | Anytime |
| Victorian Midday Power Saver | Peak `16:00-21:00`, Super Off-Peak `11:00-14:00` ("free"), Shoulder `14:00-16:00` ("solar soak") | Off-Peak |
| South Australian plan with a cheap midday ("solar sponge") window | Peak and the midday window **as printed on your bill**; put the midday window in Shoulder, or in Super Off-Peak if its rate is your plan's cheapest | Off-Peak |
| Weekday-only peak | Peak `16:00-20:00 weekdays` | Off-Peak |
| Seasonal peak (NSW Smart Saver, #334) | Peak months: Peak `15:00-21:00`. Other months: Off-Peak `00:00-24:00` and no Peak window. See [Seasonal plans](#seasonal-plans) | Off-Peak |

The #126 row is that customer's bill, where the windows apply every day.
Many NSW network time-of-use tariffs apply peak (and sometimes shoulder)
on weekdays only: check your bill and add `weekdays` where it says so.
Always take the exact times from your own bill; the rows above are
examples, not your network's tariff.

How it behaves:

- **From the next scheduled poll.** Saving changes nothing straight away.
  The next poll recalculates its own window (normally the last 7 days) in
  place. Hours before that keep their previous split. Changing the
  settings twice between polls applies only the last.
- **A band you stop using flatlines.** Its history stays and its total
  stops growing. Nothing is deleted, and no total ever steps down.
- **Statistic IDs never change**, so the dashboard entries you already
  have keep working.
- **Times are the contract's local time**, worked out from the service
  address (daylight saving handled). If the timezone cannot be worked
  out, Haggle holds the consumption import for up to 3 polls, then writes
  only the totals and raises a Repairs issue.

### Seasonal plans

Windows have no month setting yet
([#340](https://github.com/NaanyaBiz/haggle/issues/340)), so a plan whose
times change by season needs an edit at each change:

- **For a season with one rate all day, enter Off-Peak `00:00-24:00`**
  and clear the other windows. Don't choose Flat rate: that clears the
  last week of the per-band series, stops them, and drops your windows
  and rates.
- **Save the new windows 7 days after the season starts, before that
  day's poll.** For a season starting 1 November, save on 8 November. Each
  poll recalculates the last 7 days with the current settings, so saving
  earlier puts the last days of the old season in the wrong band, and
  saving later leaves the first days of the new one there. Neither is
  corrected afterwards. This assumes the default daily poll.

A new install applies one setting to its whole 30-day backfill, so a
season change inside those 30 days is split wrongly. The totals and the
total cost are exact throughout.

### Which series to add after configuring

- **Add every per-band consumption series that has ever had data,
  including retired ones** (for example "Anytime" after you configure
  Peak/Off-Peak windows). Hours before the change are in the old bands,
  hours after it in the new ones, and together they always add up to the
  total for every hour.
- **Never add the aggregate `haggle:consumption_<contract>` as well**; it
  double-counts every kWh.
- **Flat rate**: add only the aggregate.

### Limitations

- **Public holidays count as ordinary days.** On a plan whose weekday peak
  is free on public holidays, that day's peak-time kWh is counted as peak
  (about 10 days a year). Cost totals are unaffected: band cost is AGL's
  own per-reading amount.
- **History before the change keeps its old split.** A one-off
  recalculation of the last 30 days is a possible follow-up.
- **There is no Anytime rate field.** The **Unit rate** sensor shows the
  plan's general rate.
- **A free window has no rate.** Leave its rate blank (0 is not accepted);
  its rate sensor then reads `unknown`.
- **Solar export is not split by band.** AGL's per-reading feed-in amount
  already makes the credit right in total.
- **Controlled load** (hot-water tariffs, #274) is a separate meter
  channel, not a time window, and is not covered.
- **AGL's per-reading amounts may not be priced by time of use.** In the
  one real capture committed to the repo
  (`tests/fixtures/solar_hourly_response.json`), the "peak"-tagged slot at
  2026-07-01T07:30Z is priced at the same 0.37115 AUD/kWh as every
  "normal" slot. If that holds for your account, each band's cost is
  AGL's figure at the average rate. The diagnostics `band_profile` shows
  the implied c/kWh per half-hour, which makes this (and a wrong window)
  visible.
- **Rare per-band side effects, totals always exact.**
  - When a day errors on the first poll after configuring, that day's
    hours keep their old split. If they never had a split (a flat-rate
    history), the bands are empty for those hours and add up to less than
    the total there.
  - On a day where AGL returns less energy than is stored (a separate
    #300 safeguard, with a WARNING in the log), that day can mix old and
    new splits hour by hour.
  - When the one-off timezone re-alignment (#292) completes after you
    configure windows, the hour just before its window is exact in the
    band split too, provided AGL's tag for the readings moved out of it
    has not changed since they were stored. If AGL re-tagged them, that
    hour can count at most those moved readings twice in the band split
    (two half-hours in Queensland in Sydney daylight saving, one in South
    Australia). The totals stay exact.
  - Downgrading to a release without tariff windows (v0.5.x): it does
    not know Super Off-Peak, so for the trailing week its band split
    counts those hours twice (once in Super Off-Peak, once in the
    tag-based band). No total steps down.
  - Deleting the integration and adding it again: the new entry starts
    out not configured, so it splits by AGL's tag and does not retire the
    stored Super Off-Peak rows of the trailing week. For up to 7 days
    those hours count twice in the band split (once in Super Off-Peak,
    once in the tag-based band). No total steps down. Fix: configure your
    tariff windows again on the new entry.

## What the sensor entities are for

The sensors are for at-a-glance values, dashboards cards, and automations —
not for the Energy dashboard:

| Sensor | What it shows |
|---|---|
| **Consumption** | Cumulative kWh ever imported by the integration. Mirrors the statistics total; moves once per daily poll. Not selectable in the Energy dashboard (de-listed, [#147](https://github.com/NaanyaBiz/haggle/issues/147)). |
| **Consumption this period** | kWh so far in the current AGL billing period (matches the app's "Usage So Far"). Not selectable in the Energy dashboard (de-listed, [#147](https://github.com/NaanyaBiz/haggle/issues/147)). |
| **Consumption cost** | AUD so far in the current billing period. |
| **Bill projection** | AGL's own forecast for the current bill, read from the account overview. **Solar contracts:** AGL uses that slot for "Sold To Grid" instead, so no projection is available and this sensor stays `unknown` — it deliberately shows nothing rather than the wrong number ([#253](https://github.com/NaanyaBiz/haggle/issues/253)). Read `unknown` on a non-solar contract in v0.4.0 and earlier; fixed in v0.5.0. |
| **Unit rate / Supply charge** | Your plan's c/kWh (as AUD/kWh) and daily supply charge. |
| **Unit rate (peak / off-peak / shoulder / super off-peak)** | Per-band rates. Unconfigured entries: peak/off-peak/shoulder on ToU contracts only. With tariff windows: one per configured band (none for Flat), using your entered rate, else the plan's, else `unknown`; the `rate_source` attribute says which. |
| **Solar generation / Solar feed-in credit** | Cumulative exported kWh / credited AUD ever imported — solar contracts only. Like **Consumption**, these are running totals: do not compare them to the app's billing-period tile. **Solar generation** is not selectable in the Energy dashboard (de-listed, [#147](https://github.com/NaanyaBiz/haggle/issues/147)). |
| **Solar sold this period / Solar feed-in credit this period** | Exported kWh / credited AUD in the current billing period — these are the numbers that match the AGL app's "Sold To Grid" tile. **Solar sold this period** is not selectable in the Energy dashboard (de-listed, [#147](https://github.com/NaanyaBiz/haggle/issues/147)). Caveat: on **quarterly billing**, a period that started more than 30 days ago predates the backfill window, so these cover only the stored 30-day history and will read lower than the app until a new period starts. |
| **Solar feed-in rate** | Your feed-in tariff in AUD/kWh. |

## Data timing — what "normal" looks like

- **AGL's feed lags 24–48 hours.** Today is always empty; yesterday often
  arrives a day late. This is AGL/AEMO, not the integration.
- **First install backfills 30 days**, throttled to 7 days per daily poll —
  so the full month of history takes up to ~4–5 days to appear.
- **Solar period sensors start as `unknown`** and stay that way until the
  generation history has caught up (up to ~4 daily polls after
  installing/upgrading). They deliberately never show a partial number.
- Every poll re-fetches the trailing 7 days, so slots AGL fills in late are
  corrected automatically.

## Troubleshooting

Suspect a recently-updated Haggle version rather than your dashboard
config? Any prior release can be reinstalled safely — see
[Rollback / downgrade](../README.md#rollback--downgrade) in the README.

**A whole day shows as one big bar, on the wrong day.**
The dashboard is charting a `sensor.…` entity instead of the `haggle:…`
statistic. Remove the sensor from the dashboard's sources and add the
statistic (see the table above). Past days re-render correctly immediately —
the statistic already holds the hourly history. The kWh total sensors
(cumulative **and** *this period*, consumption **and** solar) are no longer
offered in the Energy source picker
([#147](https://github.com/NaanyaBiz/haggle/issues/147)), so new setups can't
hit this. On an install that had *already* charted one of these sensors, Home
Assistant raises a one-time **"state class removed"** repair — **resolve** it
(or delete that sensor's statistics under *Developer Tools → Statistics*) to
clear the now-stale source from the picker; dismissing the repair alone leaves
the old statistic selectable. (Reported as
[#137](https://github.com/NaanyaBiz/haggle/issues/137).)

**My daily kWh is exactly double the AGL app.**
Both the aggregate consumption series and the per-tariff series are added.
They overlap by design — keep only the per-tariff series (ToU) or only the
aggregate (flat rate).

**After deleting and re-adding Haggle, the per-band series add up to
more than the total for the last week.**
A re-added entry starts out with tariff windows not configured, so it
splits by AGL's tag again and leaves the stored Super Off-Peak rows of the
trailing week in place: for up to 7 days those hours count in both Super
Off-Peak and the tag-based band (no total steps down). Configure your
tariff windows again on the new entry (**Configure → Tariff windows**);
the next poll re-splits its window. The same applies after downgrading to
a release without tariff windows (see [Limitations](#limitations)).

**Solar sensors don't match the AGL app.**
Compare like with like: the *period* sensors match the app's billing-period
tile; the Energy dashboard's daily "Return to grid" bars match the app's
daily solar view. The cumulative **Solar generation** sensor is a running
total over all imported history and will never match a billing-period figure.
On quarterly billing the period sensors under-read once the billing period is
older than the 30-day backfill window (see the glossary above).

**Hourly bars are 30 minutes (SA / Broken Hill) or one hour (Queensland,
October–April) early — or, on v0.5.0-beta.1/beta.2, the first half-hour (SA /
Broken Hill) or first hour (Queensland) of every day is missing.**
AGL's API converts every meter's local slot labels to UTC through Sydney
time, wherever the meter actually is
([#292](https://github.com/NaanyaBiz/haggle/issues/292)). From
v0.5.0-beta.4 (see the CHANGELOG), slots are re-localised to your
contract's zone before import.

v0.5.0-beta.3 carried the same fix but was withdrawn. On its first poll it
could leave a few old rows behind, drawn as a **negative bar followed by an
inflated one**, typically around midday on a solar home or overnight on the
solar export series
([#300](https://github.com/NaanyaBiz/haggle/issues/300)). If you saw that,
upgrade to beta.5 or later. Each poll repairs the trailing week it
fetches again, and the 30-day re-alignment below covers older rows. There is
nothing to delete.

What gets repaired:

- **The trailing 7 days** are rewritten correctly on the first poll after
  upgrading. Rows are overwritten in place, with no doubled or negative bars.
- **From v0.5.0-beta.5, the 30 days before your upgrade** are re-aligned
  once, automatically (next entry).
- **History older than that** keeps the old timing: 30 min early for SA all
  year, 1 h early for Queensland across the October–April span. A Repairs
  notice tells you if you have such rows.

**Do not delete the `haggle:*` statistics to force a rebuild.** Haggle
backfills only 30 days, so a rebuild restores one month and loses
everything older for good. Nothing was ever missing, and apart from one
reading where the first corrected trailing week met the older rows (next
entry), nothing was counted twice; only the hour each slot sat in was off, so a reading near midnight could
show on the previous day. NSW, Victoria, Tasmania and the ACT were
never affected. Northern Territory and Western Australia are a separate
case; see the NT/WA entry below.

Two side effects of correct alignment are expected:

- On a time-of-use plan, the hours spanning a tariff boundary (e.g. 00:00,
  06:00, 10:00, 15:00 local) now show a mixed cost per kWh. That is
  correct: half the hour is on each rate.
- On an SA / Broken Hill / NT contract, the bar at local midnight belongs
  half to each day, because the hour straddles the day boundary.

The tariff *labels* AGL attaches to each slot are a separate matter
([#141](https://github.com/NaanyaBiz/haggle/issues/141)). To check
alignment, compare the hourly bars against the AGL portal's CSV export read
as **your** local time, not against the per-period sensors.

**After upgrading to v0.5.0-beta.5, the last month of hourly bars moved
(SA, Broken Hill, Queensland): the one-off timezone history re-alignment.**
This is expected and happens once. On the first poll after upgrading,
Haggle fetches the 30 days before today again and writes them back at the
correct hours. Rows are overwritten in place. Nothing is lost or counted
twice (a reading near midnight may move to its correct day). If you ran
beta.3 or beta.4, the total also drops by the one reading those betas
counted twice at the edge of their trailing week: one half-hour (SA) or
hour (Queensland) of consumption, and on a solar contract one
early-morning export slot
([#303](https://github.com/NaanyaBiz/haggle/issues/303)). If you ran
v0.5.0-beta.1 or beta.2, the first half-hour (SA) or first hour
(Queensland, since 4 October) that those versions never stored for each
day comes back for the re-aligned 30 days.

- **Who gets it.** Your contract runs it only if its zone (from your
  service address) differs from Sydney time somewhere in those 30 days,
  and never by more than one hour in any season. That covers SA and
  Broken Hill always, and Queensland when the 30 days include Sydney
  daylight-saving days. NSW, Victoria, Tasmania and the ACT do nothing. So
  do new installs, which have no older rows yet. NT and WA are excluded
  in every season (see the NT/WA entry below). An entry still catching up
  a backfill gap starts once its stored history reaches the 30-day
  window.
- **How long.** One poll for consumption (with cost and any time-of-use
  bands). On a solar contract, one more poll for solar export and feed-in
  credit. Each of these polls makes up to about 40 requests to AGL instead of
  the usual 10–19. During the solar poll, the "Solar sold this period" and "Solar
  feed-in credit this period" sensors may show `unknown` until it finishes.
- **Where the moved rows meet older rows**, nothing is counted twice and
  the bars are exact. The older row just before the month held the
  month's first 30 minutes (SA) or first hour (Queensland during Sydney
  daylight saving). Haggle moves that reading into its correct hour, so
  the month's first day shows its true total and the running total is
  exact. The day before keeps its old timing, like the rest of the older
  history. Solar export bars are exact too.
  - *Rare exception:* Haggle moves that reading only after confirming that
    the month's whole first day is stored in the old timing. If it cannot
    tell (for example a day where every reading equals the one an hour
    later, or a day AGL revised after Haggle stored it), it leaves the
    older row alone and that one reading stays counted twice. There is no
    negative bar.
- **When the beta.3/beta.4 double count stays.** The reading your first
  corrected poll counted twice (see above) is removed whenever the day it
  sits on is still inside the 30 days swept. It stays only:
  - on NT and WA contracts, which never run the re-alignment;
  - in the solar series, if solar statistics writes were off when the
    solar poll was due;
  - in a stage that gave up (next bullet);
  - if the stage finishes more than about three weeks (22 days) after that
    first corrected poll, for example an upgrade from beta.3/beta.4 that
    late, or an entry that spent that long catching up a backfill gap.

  The "this period" solar sensors include a remaining export slot while
  your bill period started on or before that day.
- **If AGL errors or rate-limits.** An interrupted or failed attempt never
  writes more than a normal poll would and leaves the rest of the month as
  it was. An AGL error on an older day still lets the normal trailing week
  refresh. A rate limit or connection failure usually stops the attempt
  before it reaches the trailing week, so that attempt writes nothing and
  the 30-minute retry picks it up. Nothing is half-moved or missing, but
  the reading that the first corrected poll counted twice where its
  trailing week met the older rows (a beta.3/beta.4 poll, or a failed
  attempt itself if you upgraded straight from an older release) stays
  counted twice until an attempt completes. An AGL error on
  an older day is retried at the next scheduled poll; errors on the six
  most recent days do not count, because the normal refresh fetches those
  days again anyway. A rate limit retries after 30 minutes, but only one
  rate-limited attempt counts per poll interval, and the third one counts
  as a failed attempt. After 3 failed attempts a stage gives up and keeps
  the old timing for that month, and the reading counted twice where the
  first corrected poll's trailing week met the older rows stays counted
  twice, so that stage's total stays high by that one reading. If
  consumption gave up, the solar stage still runs. Haggle then raises one
  Repairs issue that names what gave up and the date its last attempt
  started from. It is safe to dismiss. Do not delete statistics.
- **The history notice.** If rows *older* than the re-aligned month may
  still have the old timing, a Repairs notice appears once and never comes
  back after you dismiss it. Those rows stay as they are. Nothing is
  missing or counted twice; only the hour each slot sits in is early, so a
  reading near midnight can show on the previous day.
  - If you set this entry up on **0.5.0-beta.3 or later**, all of your
    history already has the correct timing. Your entry still runs the
    re-alignment once, and nothing changes, but you may get this notice
    too. Dismiss it.
- **Queensland timing.** If you upgrade by 3 November 2026, the month
  reaches back to 4 October, when Sydney's daylight saving began. That
  repairs all affected Queensland history. Upgrade later and the days from
  4 October to the start of the month keep the old timing; the notice
  covers them.
- **Solar statistics turned off.** If solar statistics writes are off in
  the integration's Options when the solar poll is due, solar history is
  not re-aligned, even if you turn writes back on later.
- **Checking progress in diagnostics.** Download diagnostics (see
  [docs/diagnostics.md](./diagnostics.md)) and look at `tz_realign`:

  | What you see | Meaning |
  |---|---|
  | `state: "pending"`, `series: "consumption"` | Consumption is next or in progress. |
  | `state: "pending"`, `series: "generation"` | Solar is next. |
  | `attempts` above 0 | Failed attempts so far for this stage, out of 3. `tried_from` is the first day the last incomplete attempt covered. |
  | `halts` above 0 | Rate-limited or interrupted attempts counted so far (at most one per poll interval). The third counts as one failed attempt. |
  | `state: "done"`, `reason: "complete"` | Finished. `notice: true` means the older-history notice was raised. `generation: "skipped"` means solar had nothing to move, or solar writes were off. |
  | `reason: "gave_up"` | At least one stage stopped after 3 failed attempts. `consumption` / `generation` say which (`"gave_up"`), and `gave_up_from` is the date the Repairs issue names. That stage's month keeps its old timing, nothing missing; its total stays high by the one reading the first corrected poll counted twice. |
  | `reason: "not_affected"` | Nothing needed moving. |
  | `reason: "fresh_install"` | Nothing needed moving. |
  | `reason: "unsupported_shift"` | Northern Territory or Western Australia, new installs included (next entry). |

**Northern Territory or Western Australia: older hourly bars are still
early, and no Repairs notice appeared.**
This is a known, recorded limitation (`SECURITY.md` RA-19). AGL converts
NT and WA timestamps through Sydney time too, and from v0.5.0-beta.3 new
data is corrected. The one-off history re-alignment is built and tested
only for shifts of up to one hour, though. NT's shift is 90 minutes while
Sydney is on daylight saving (30 minutes otherwise), and WA's is 2 hours
(3 during Sydney daylight saving).

Haggle therefore skips the re-alignment for these contracts. It logs one
INFO line, and diagnostics show `tz_realign.reason: "unsupported_shift"`,
in every season and on a brand-new install too. No Repairs notice is
raised.

What you see:

- History written before v0.5.0-beta.3 keeps the old timing: NT 30 or 90
  minutes early, WA 2 or 3 hours early. Nothing is missing, but readings
  from the first hours after midnight show on the previous day.
- **Your first corrected poll counted the start of one day twice.** That
  poll (beta.3/beta.4, or the first beta.5 poll if you upgraded directly)
  rewrote the trailing week, but the old-timing rows just before it
  already held the first slots of its first day, so those slots were
  stored again. Your consumption, cost and solar export totals stay high
  by up to one shift width: measured during Sydney daylight saving, up to
  3 hours of consumption (and 2.5 hours of export after dawn) in WA, 90
  minutes of each in NT. **Nothing is logged for this**, and there are no
  negative bars. On SA and Queensland the re-alignment removes the same
  bump (while it is less than about three weeks old); on NT and WA it
  stays. The only signal is
  `tz_realign.reason: "unsupported_shift"` in diagnostics.
- In that trailing week, at shifts over one hour, a few old-timing rows
  may also remain next to the corrected ones, so those hours can read high
  as well. When that happens the poll logs a WARNING, "AGL returned less
  energy than is stored". There are no negative bars.
- The decision goes by zone, not by season: Haggle looks at the largest
  shift over a whole year, so NT and WA are excluded whenever you upgrade,
  including between May and October when NT's shift is only 30 minutes.

AGL does not retail electricity in NT or WA, so this should not affect
anyone. If it affects you, please open an issue. If you would rather have
correct hourly timing than older history, the only manual remedy is a
full rebuild:

1. Delete the `haggle:*` rows from the recorder's `statistics` and
   `statistics_short_term` tables (the procedure the CHANGELOG uses for
   earlier recoveries).
2. Let the 30-day backfill rebuild them at the corrected hours. This takes
   about 5 daily polls.

**That permanently loses everything older than 30 days.** Do this only if
you accept the loss.

**Recent days are missing.**
Expected — 24–48 h feed lag. If a day is still missing after 3 days, check
`home-assistant.log` for `custom_components.haggle` warnings and open an
issue.
