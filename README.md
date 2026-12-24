# haggle

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=NaanyaBiz&repository=haggle&category=integration)
[![Latest release](https://img.shields.io/github/v/release/NaanyaBiz/haggle?include_prereleases&label=latest)](https://github.com/NaanyaBiz/haggle/releases)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/NaanyaBiz/haggle/badge)](https://scorecard.dev/viewer/?uri=github.com/NaanyaBiz/haggle)
[![OpenSSF Best Practices](https://www.bestpractices.dev/projects/13582/badge)](https://www.bestpractices.dev/projects/13582)

Home Assistant custom integration that pulls smart-meter usage from
[AGL Australia](https://www.agl.com.au/) and feeds it into the HA Energy
dashboard.

> **Unofficial community integration.** Not affiliated with, endorsed by, or
> supported by AGL Energy Limited. The API contract used by this integration is
> not publicly documented and may change at any time; any breakage will be
> addressed on a best-effort basis.
>
> **Australia only.** Requires an AGL Energy electricity account with a smart
> meter (most Australian metropolitan installations).
>
> Known limitation (recorded risk RA-19 in `SECURITY.md`): on Northern
> Territory and Western Australia contracts, hourly history stored before
> the [#292](https://github.com/NaanyaBiz/haggle/issues/292) timestamp fix
> is not re-aligned and stays early (these zones are excluded in every
> season). No reading is lost, but the first poll with the fix counted
> the start of one day twice (up to 90 minutes in NT, up to 3 hours in WA,
> for consumption and solar export alike), so the running total stays
> slightly high. No warning is logged for it. See
> [docs/energy-dashboard.md](https://github.com/NaanyaBiz/haggle/blob/main/docs/energy-dashboard.md).

> **Status** (current version: see the badge above or the
> [releases page](https://github.com/NaanyaBiz/haggle/releases)): the
> flat-rate consumption/cost path and **solar generation/feed-in** both
> shipped in stable as of v0.4.0, validated against real installs and the
> AGL app by volunteer beta testers
> ([#128](https://github.com/NaanyaBiz/haggle/issues/128)). **Time-of-Use**
> support is still in validation with real ToU customers
> ([#126](https://github.com/NaanyaBiz/haggle/issues/126)) — enable
> "Show beta versions" in HACS to try it. See
> [`CHANGELOG.md`](./CHANGELOG.md) for milestone detail.

## Why

AGL is one of Australia's largest electricity retailers. Their mobile app
exposes half-hourly interval data for smart-meter accounts. `haggle` uses the
same authenticated API endpoints that AGL's own mobile clients use, fetches
your smart-meter intervals, and feeds them into Home Assistant's long-term
statistics so the Energy dashboard shows your usage on the hours it actually
happened.

**It's a history tool, not a live monitor.** AGL publishes meter data 24–48 h
late (the national meter-data feed is behind), so yesterday's usage is the
newest you'll see, and no polling setting can change that. For real-time
power, use a local energy monitor (CT clamp, smart-meter reader, or your
inverter's integration). Haggle gives you the billed, AGL-matched history
alongside it.

## Install

Haggle is in the [HACS](https://hacs.xyz/) default store:

1. HACS → search **Haggle** → *Download*, then restart Home Assistant.
   (Or click the badge above on a machine with
   [My Home Assistant](https://my.home-assistant.io/) configured.)
2. *Settings* → *Devices & Services* → *Add integration* → search **AGL Haggle**.
3. A login URL is shown. Open it in your **real browser** (handles Akamai
   bot-protection and MFA transparently). Complete your AGL login.
4. After login, AGL redirects to a "Not Found" page. Copy the full URL from
   your browser's address bar and paste it into the HA dialog.
5. If you have multiple electricity contracts, select the one to monitor.

The integration will backfill 30 days of history on first run (throttled to
7 days per daily poll), then poll once per day. AGL interval data lags
24–48 h.

## Removing

Delete the Haggle entry from **Settings → Devices & Services**. On removal the
integration makes a best-effort call to AGL's sign-in service (Auth0) to revoke its
stored refresh token, so the grant does not outlive the install. If removal happens
while offline — or you deleted the files without removing the entry, or restored a
backup containing an old entry — revoke the session yourself in your AGL account's
security settings. Your imported `haggle:*` statistics are deliberately kept (they are
your own meter history); prune them via Developer Tools → Statistics if you want them
gone.

## Rollback / downgrade

Any prior release (except yanked ones) can be reinstalled:
**HACS → Haggle → ⋮ → Redownload → pick the version → restart HA.**

- **Config entries are downgrade-safe.** Newer versions only *add* keys
  to the stored entry (e.g. the solar-heal record, TLS-pin hashes, the
  contract timezone, the one-off timezone history re-alignment record);
  older versions ignore keys they don't know. The
  entry's *major* schema version has never changed — only a major bump
  could block a downgrade. Its *minor* version was bumped to 2 in v0.5.0
  (adds `local_tz`), which older versions load unchanged. No re-setup
  needed in either direction.
- **Statistics survive.** Downgrading never requires touching the
  recorder: imports are idempotent, so the older version simply
  overwrites the trailing rewindow with its own (identical) sums. A
  statistics wipe is only needed when the release notes for the version
  you are *leaving* say it wrote corrupted sums — the procedure (delete
  the `haggle:*` rows from `statistics` / `statistics_short_term`, let
  the 30-day backfill rebuild) is in the CHANGELOG entries that need it.
- **Solar caveat**: downgrading below v0.4.0 freezes the
  `haggle:generation_*` series (history stays, no new rows). On
  re-upgrade the gap backfills automatically.
- **Outage tolerance**: AGL data lags 24–48 h anyway and every poll
  re-fetches the trailing 7 days on top of a 30-day backfill floor —
  an outage or rollback window of hours-to-days loses no data.

Each stable release records a manual downgrade test to the previous
stable in its release PR (see `docs/releasing.md`).

## Energy dashboard

**Add the `haggle:…` statistics as your dashboard sources — never the
`sensor.…` entities.** The statistics carry your real half-hourly history;
the sensor entities update once per day and would render a whole day as one
bar on the wrong date.

- **Flat rate:** add `haggle:consumption_<contract>` as *Grid consumption*.
- **Time-of-Use:** add every per-tariff series that has data (peak /
  off-peak / shoulder / super off-peak / anytime) — not the aggregate as well, or every kWh counts twice.
- **Solar:** additionally add `haggle:generation_<contract>` as
  *Return to grid*.

Full setup guide, sensor glossary, data-timing expectations, and
troubleshooting: **[docs/energy-dashboard.md](./docs/energy-dashboard.md)**.

## Time-of-Use (ToU)

On a **Time-of-Use** or **EV** plan, enter your plan's times under
**Settings → Devices & services → Haggle → Configure → Tariff windows**.
`haggle` then assigns every half-hour to a band by its local start time and
writes a consumption + cost statistic per band (peak / off-peak / shoulder /
super off-peak / anytime), each selectable as its own Energy-dashboard
source, plus per-band unit-rate sensors. Examples for common plans:
[docs/energy-dashboard.md](./docs/energy-dashboard.md#tariff-windows-time-of-use-plans).

> **If you don't configure windows**, the split follows AGL's per-interval
> tag, which often does not match the plan
> ([#141](https://github.com/NaanyaBiz/haggle/issues/141)), and the per-band
> rate sensors are inferred from free-text plan wording and may read
> `unknown` ([#90](https://github.com/NaanyaBiz/haggle/issues/90)). Tariff
> windows are in validation with real AGL customers.

## Solar (feed-in)

On contracts with rooftop solar, `haggle` also fetches your export data and
writes `haggle:generation_<contract>` (exported kWh — an Energy-dashboard
*Return to grid* source) and `haggle:generation_credit_<contract>` (feed-in
credit). Sensors cover the current billing period (matching the AGL app's
"Sold To Grid" tile), cumulative totals, and your feed-in rate.

> Solar shipped in stable as of v0.4.0
> ([#128](https://github.com/NaanyaBiz/haggle/issues/128)) — the field
> mapping is confirmed against a real capture and the AGL app; no beta
> channel needed.

## Develop

See [`AGENTS.md`](./AGENTS.md) for the full dev workflow, subagent index,
and AGL API contract documentation.

## Provenance

The maintainer's code is generated by [Claude Code](https://claude.com/claude-code)
and reviewed by a human; contributions declare their own AI tooling, or none,
per commit (`Co-Authored-By: <tool> <email>` or `AI-Assisted: none`) — checked
by the local `require-provenance-trailer` commit-msg hook — and per PR via the
template's disclosure box (#283). See [`CONTRIBUTING.md`](./CONTRIBUTING.md)
§ Commit conventions.

## License

Apache-2.0 — see [`LICENSE`](./LICENSE).
