# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.5.0-beta.1] - 2026-08-11

### Added

- **User-configurable poll interval** (#228): the integration's Options now
  expose a poll-interval throttle (default 24 h, up to 168 h/7 days) for
  users who want to reduce AGL request volume. Only ever lengthens the
  cadence — the 24 h floor (below which AGL genuinely has no newer data) is
  enforced both by the options-flow validation and a defensive clamp in the
  coordinator. Read live each cycle, same no-reload-listener pattern as the
  existing solar-statistics toggle.

### Changed

- **Dev-dependency bump** (`homeassistant` 2026.7.4, `aiohttp` 3.14.3,
  `ruff` 0.16.1, `pre-commit` 4.6.1, `zizmor` 1.28.0): `pytest-homeassistant-custom-component`
  held at 0.13.347 rather than Dependabot's proposed 0.13.349, which pulls
  in `homeassistant` 2026.8.0 prerelease builds — revisit once phcc tracks
  a stable 2026.8.x. `ruff` 0.16 enabled `PLR0917` (too many positional
  args); `coordinator._emit_series` and its six call sites moved to
  keyword-only arguments — no behaviour change.
- **Dev-dependency bump** (`homeassistant` 2026.8.0 stable — unblocks the
  `pytest-homeassistant-custom-component` hold above, floor lifted to
  0.13.351, `uv lock` resolved 0.13.354; `ruff` 0.16.1, `zizmor` 1.29.0):
  bundled with a Dependabot **security** update for two transitive dev
  dependencies — `pyjwt` 2.12.1 → 2.13.0 (5 GHSA fixes: JWK-as-HMAC-secret
  algorithm confusion, `PyJWK`/`PyJWKClient` algorithm allow-list bypass,
  detached-payload DoS, non-HTTP(S) URI SSRF, JWKS cache wipe on transient
  fetch error) and `pillow` 12.2.0 → 12.3.0 (closes ~10 open high/medium
  advisories: heap out-of-bounds writes, decompression-bomb bypasses,
  JPEG2000 scratch-buffer DoS, Windows command injection). Both are
  dev-only — `manifest.json` ships no requirements, so neither reaches a
  user's HA install — but real CVEs, not routine bumps, so taken rather
  than held.
- **Release/test acceptance posture updated for the maintainer's AGL →
  Amber retailer migration** (2026-07-28, `SECURITY.md` RA-16,
  `docs/releasing.md`, `docs/testing.md`, `docs/compliance/conformance.md`):
  the maintainer no longer holds a live AGL account and cannot
  personally exercise any AGL-authenticated flow. Beta-soak acceptance,
  reconciliation, the downgrade test, and diagnostics E2E verification
  now depend entirely on volunteer beta testers reporting on GitHub
  issues; a release requiring live-AGL verification is held, not
  shipped, until a volunteer confirms it. The pre-merge live-HA manual
  test requirement for config-flow/sensor changes is dropped — merge
  proceeds on green CI, with real-world validation happening at the
  beta-soak stage.

## [0.5.0-beta.2] - 2026-10-07

**Escaped defects closed this release:** 8 (5 sev:high) — #275, #253, #247, #246, #243, #242, #241, #126.

### Added

- **`period_start` / `covered_from` attributes on the "this period" sensors**
  (#214): `consumption_period`, `generation_period` ("Solar sold this
  period"), and `generation_period_credit` ("Solar feed-in credit this
  period") now expose the billing window their total actually covers.
  `consumption_period` is sourced from AGL's own bill-summary total, so
  `period_start` and `covered_from` always match the nominal bill start.
  `generation_period`/`generation_period_credit` are computed locally
  (`_get_generation_period_totals`) and — for a billing period longer than
  the local backfill floor (a quarterly bill) — `covered_from` can be later
  than the nominal `period_start`; in that case a `truncated: true`
  attribute is also present, making the existing quarterly-bill
  under-coverage limitation self-describing instead of silent.

### Security

- **Claude Code hook execution is now TOFU-pinned** (#245) and **git ref
  names are sanitized before entering the per-prompt context** (#244) —
  both found by the Codex Security deep scan. Checking out an untrusted
  branch could previously (a) replace any `.claude/hooks/*.sh` script and
  have it execute automatically under the maintainer's identity on the
  next ordinary action (Claude Code performs no hook content verification
  and no cross-session approval — verified against v2.1.239), and (b) via
  a crafted branch name, forge instruction-shaped markup into every
  prompt. Now: the hook wiring lives only in the untracked
  `settings.local.json`, every hook command verifies the whole scripts
  directory against the untracked `.claude/hooks.sha256` pin store and
  fails closed on mismatch, trust is granted only by the maintainer
  running `scripts/pin-hooks.sh` after review, and branch/worktree names
  are stripped to a strict character allowlist. The
  `guard-main-branch.sh` false positive on `cd "$VAR" && git commit`
  from a worktree is also fixed (unresolvable targets defer to the
  server-side ruleset instead of guessing from the CWD). Adversarial
  review of the control itself then closed three more holes: a hostile
  branch force-tracking (`git add -f`) its own pin store — git silently
  overwrites gitignored files on checkout — is refused at runtime (a
  TRACKED pin store is never trusted) and blocked by a CI gate;
  `pin-hooks.sh` refuses symlinked hook scripts (shasum follows links)
  and shows the committed delta vs origin/main, which `git status`
  cannot; and the hash tooling falls back from `shasum` to `sha256sum`
  so the fail-closed design cannot self-DoS a Perl-less Linux host.
  Cross-vendor review then found that `git -C <path> commit` had NEVER
  matched the main-branch guard (the entry pattern required commit/push
  immediately after `git` — the `-C` handling below it was dead code),
  fixed along with `$PWD`-target resolution; the wiring installer now
  writes through the worktree symlink instead of forking it; and for
  the irreducible checkout-time wiring-substitution window (Claude Code
  loads hook config from any working-tree settings file with no
  approval), `pin-hooks.sh` generates an optional managed-settings
  deployment (`allowManagedHooksOnly`) that closes it completely at
  machine-policy level.

- **The gitleaks CI self-test now regression-tests this repo's own rules**
  (#248). It previously seeded a built-in `github-pat` pattern into a
  scratch directory containing no `.gitleaks.toml`, so it only ever proved
  the binary was alive: a PR narrowing one of the four repo-specific rules
  (Auth0 refresh tokens, AGL account/contract identifiers in fields, usage
  URLs, and statistic IDs) passed it every time. A second self-test now
  seeds each rule's own pattern and asserts that rule's ID fires. It is
  deliberately per-rule rather than "did anything fire" — with the
  refresh-token rule weakened, the default `generic-api-key` rule matches
  the same seed, so a finding-count check would still have passed.

- **`safe_float` now bounds magnitude, not just finiteness** (#241;
  renamed from `_safe_float` — it is a cross-module API, review finding).
  `1e308` is finite, so it passed the guard unchanged — and
  `1e308 + 1e308` evaluates to `inf` with no exception raised. Two such
  readings in one hourly bucket, or a cumulative sum crossing the ceiling,
  therefore produced exactly the non-finite `sum` the finite check existed
  to prevent, corrupting a `haggle:*` series permanently. Values above
  `MAX_AGL_NUMERIC` (1e6 — roughly 2 GW of continuous draw in a 30-minute
  slot) are now rejected to `0.0`, never clamped to the bound, since a zero
  delta leaves the sum untouched while a clamped 1e6 would write a
  permanent false spike. The bound is part of the fuzz invariant.
  - The two near-duplicate `safe_float` copies are collapsed into one:
    `coordinator.py` imports the parser's. They had already drifted (one
    returned `-0.0` where the other normalised to `0.0`), and an upper
    bound added to one copy but not the other would be worse than none.
  - `docs/threat-model.md` **T-1** claimed this was mitigated while naming
    the exact value that defeated it. Corrected.
- **Interval timestamps are validated against the requested day** (#242).
  `parse_interval_readings` took no period argument and the client
  discarded the `period=` it had just built, while
  `coordinator._import_intervals` derives its cumulative-sum baseline
  cutoff from `min(hour_cons)` — straight from response content. A single
  injected interval with an old `dateTime` pinned that cutoff before all
  real recorder history, so the baseline resolved to `0.0` instead of the
  true multi-year total and the same import wrote today's genuine hours on
  top of it: a large downward step in the `sum` column. That is the #114
  failure class, reachable from one crafted timestamp rather than only a
  resume-gap edge case. Readings outside the requested day's window are now
  dropped, at all three fetch sites including solar. The window is derived
  from the configured local timezone — local midnight to next local
  midnight plus 2 h of trailing-only slack, computed in UTC (AGL reads
  `period=` in the contract's local timezone and returns UTC, so a one-day
  query legitimately spans two UTC dates; DST is handled by the timezone
  data). A coarser ±1-date window applies only when no timezone is
  available. Recorded as threat-model **T-4**.

- **Malformed-but-200 token responses no longer escape structured handling**
  (#243). Two OAuth call sites shielded their transport layer but left the
  schema-trusting code that follows it unguarded, so a 200 whose body was
  valid JSON of the wrong shape raised a raw
  `AttributeError`/`KeyError`/`TypeError`/`ValueError`/`OverflowError`.
  Verified against the pre-fix code: `null`, `[]`, a missing
  `access_token`, `expires_in: "<hostile>"` and `expires_in: 10**20` all
  escaped as raw exceptions.
  - **Availability.** Every coordinator catch site is built around the
    `AGLError` family, so a raw escape crashed the update cycle before the
    #155 failure-retry cadence could run.
  - **Information disclosure.** `int("<hostile>")` puts its input into the
    `ValueError` message, and `diagnostics.py` republishes
    `str(last_exception)` verbatim into a file users attach to public
    GitHub issues. A structured `error` field was separately echoed whole
    into an `AGLAuthError` — a 500-character payload reached HA Persistent
    Notifications intact. Both now degrade to a type name / a
    length-capped, type-checked slug.
  - Malformed bodies now raise **retryable** `AGLTransportError`, never
    `AGLAuthError`: a bad response is not an auth failure and must not burn
    a working grant on a reauth prompt.
  - In the config flow, the same class previously aborted onboarding with
    an untranslated "Unknown error"; it now surfaces the intended
    `cannot_connect`. `_exchange_code` had no direct test coverage at all —
    every existing config-flow test mocks it out.

- **Release artifact now fails closed on symlinks** (#246). `release.yml`
  built `haggle.zip` with `zip -r` and no `-y`, which **dereferences**
  symlinks — the link is stored as a regular file containing the target's
  live bytes. Verified empirically: a link to a file outside the tree
  produced a zip entry holding that file's content verbatim. Since HACS
  extracts this artifact straight into
  `<config>/custom_components/haggle/`, a symlink committed under the
  integration directory would have inlined arbitrary repo or runner
  content into the published release — the project's highest-consequence
  supply-chain surface. The build now refuses outright if any symlink
  exists under `custom_components/haggle/`, and also passes `-y`. The
  guard is the control: `-y` alone merely converts content-inlining into
  a traversal path extracted on the user's machine, so neither measure is
  sufficient by itself. No user-facing change; no shipped release was
  affected (the integration directory has never contained a symlink).
- **Licence gate narrowed to network copyleft (AGPL/SSPL); plain GPL no
  longer denied** (RA-17). The released artifact ships zero third-party
  code — `haggle.zip` is `custom_components/haggle/` alone
  (`manifest.json` `requirements: []`), which the release SBOMs attest —
  so no dependency is ever redistributed and plain-copyleft obligations
  cannot attach. Meanwhile the Home Assistant transitive tree carries
  three GPL-3.0 packages this project can neither drop nor redistribute
  (`hass-nabucasa`, its own dependency `snitun`, and `pyric`).
  The previous denylist blocked exactly **one** of those three — not by
  policy but by metadata accident: `hass-nabucasa` declares a modern SPDX
  `license_expression`, while the other two declare only a legacy trove
  classifier the action does not normalise. It blocked a parent while
  admitting its own child, and fired on declaration format rather than
  licence. AGPL/SSPL stay denied: genuinely surprising obligations,
  absent from the tree today, and a real signal if they ever appear.
  No user-facing change.
- **Licence-gate limitations now recorded rather than assumed away**
  (#262): the check matches SPDX identifiers only (trove classifiers slip
  through) and is diff-scoped, so a dependency already in the tree is
  never re-examined — which is why `hass-nabucasa` went unexamined from
  #52 until #258. `SECURITY.md § Supply chain` and the CO-5.1 / CO-5.2 /
  CO-7.1 / CO-9.2 / CO-12.3 conformance rows previously described the
  gate without either qualification, overstating its assurance.

### Changed

- **Dev-dependency bump** (`pytest-homeassistant-custom-component` floor
  0.13.361, `uv lock` resolved 0.13.364 → `homeassistant` 2026.9.1;
  `ruff` 0.16.6, `mypy` 2.3.1, `pre-commit` 4.6.2, `zizmor` 1.30.0):
  Dependabot raised the `pyproject.toml` floors but left `uv.lock` stale,
  so the `uv lock --check` CI gate (#185) failed — regenerated here, which
  is the whole point of that gate. `ruff` 0.16.6 enabled no new rules
  against this tree (check, format, and mypy all clean, no source edits).
  The `hacs.json` runtime floor stays at 2026.7.0 deliberately: nothing in
  this bump is a runtime requirement (`manifest.json` ships no
  `requirements`, so users get HA from core), and lifting it would strand
  HACS users on 2026.7/2026.8 — including the #253 reporter — for no
  behavioural gain.
- **`pip` 26.1.2 → 26.2** in the `uv` group, closing
  `GHSA-qwm4-qh6w-59xr` (doubly-encoded package URLs from indexes).
  Dev-lockfile only.
- **Dev-dependency bump, 2026-10-07 rollup** (`pytest-homeassistant-custom-component`
  floor 0.13.365, `uv lock` resolved 0.13.367 → `homeassistant` 2026.9.4;
  `ruff` 0.16.10, `zizmor` 1.30.1; `anyio` 4.14.1 → 4.15.1 in the `uv`
  group): rolls Dependabot #271 and #273. #271 again raised the
  `pyproject.toml` floors without regenerating `uv.lock`, failing the
  `uv lock --check` gate — regenerated here. No new lint findings and no
  source edits. `hacs.json` stays at 2026.7.0 for the same reason as the
  previous bump: none of this is a runtime requirement.
  The same rollup lifts two transitive dev-lockfile packages to close open
  Dependabot alerts: `urllib3` 2.7.0 → 2.8.0 (3 alerts) and `virtualenv`
  21.6.0 → 21.14.5 (4 alerts, via `pre-commit`); with `anyio` that closes
  10 of the 25 open alerts. `PyJWT` (14 alerts) and `cryptography` (3)
  cannot move: `homeassistant` 2026.9.4 pins them exactly
  (`PyJWT==2.13.0`, `cryptography==48.0.1`), and users get both from HA
  core, never from haggle. Haggle does not use PyJWT. It uses
  `cryptography` only to extract the leaf-certificate public key for TLS
  pinning, and never calls the X.509 chain verifier the open advisories
  are about.

### Fixed

- **Reconfigure now exists and re-pins AGL's TLS certificate fingerprints**
  (#275): AGL replaced the keys on `secure.agl.com.au` and
  `api.platform.agl.com.au` on 2026-09-08, and every install pinned before
  then shows "AGL certificate changed" on every new connection with no way
  to clear it — the notice pointed at a Reconfigure option that was never
  implemented. That dead end has existed in every release since pinning
  shipped (v0.2.0-beta.1). Settings → Devices & services → AGL Haggle → ⋮ →
  **Reconfigure** now logs in again, refreshes the sign-in, re-pins each
  host whose certificate was captured, and dismisses the notice. Deleting
  and re-adding the integration to clear the warning is no longer needed.
  - **Reauthentication can now succeed.** In every earlier release it ended
    "already configured" and kept the rejected token, so a dead sign-in
    also meant deleting and re-adding the integration. Reauth refreshes the
    sign-in only and keeps existing pins (it fills a pin only where none
    was stored), so a reauth prompt that someone else caused cannot quietly
    accept an intercepted certificate. Reconfigure is the deliberate
    re-pin; it also repairs a dead sign-in and clears a pending reauth
    prompt.
  - Both flows reuse the entry's own contract (no picker) and keep all
    solar heal and stall state. A login that does not own the entry's
    contract is refused with nothing changed. An entry created without a
    contract number cannot be repaired in place: Reconfigure tells you to
    remove and re-add it before any login is asked for, and a reauth for
    such an entry ends without a prompt (remove and re-add it instead).
  - If a certificate could not be captured, the old fingerprint is kept,
    the warning stays, and Reconfigure says so. The warning is shared by
    every Haggle entry, so with several contracts it clears once every
    entry has been reconfigured.
  - **Only re-pin on a network you trust**: re-pinning behind a
    TLS-intercepting proxy or security appliance trusts that device's
    certificate.

- **A failed first poll no longer leaks the HTTP session** (#247). The
  integration owns its `aiohttp` session (the TLS-pinning connector cannot
  run under HA's shared one), and `entry.runtime_data` — the only handle
  unload uses to close it — is assigned *after* the mandatory first
  refresh. That refresh raises `ConfigEntryNotReady` on any transient AGL
  or network error, which is a normal outcome, and Home Assistant then
  retries setup with backoff: each attempt stranded another session and
  connector, held open until aiohttp's finalizer eventually noticed.
  Setup now closes the session on any failure, covering platform setup too.

- **Bill projection sensor no longer reads `unknown`** (#253): the sensor has
  never worked in any released version. `parse_bill_period` read the
  projection from `additionalLabelValue` at the root of the *usage-summary*
  response, where AGL does not return it — the parser's own comment said as
  much ("callers can populate from overview") but no caller ever did, and
  `parse_overview` discarded the field entirely. The projection is now read
  from `/v3/overview`, which the coordinator already fetches every cycle, so
  there is no extra request.
  - The usage-summary root is **not** consumed at all (review finding: it
    carries no label to key on, so a fallback there is unguardable — a
    solar value would bypass the check). A projection AGL withdraws is
    cleared on the next successful poll rather than lingering stale; only
    a FAILED overview fetch keeps the previous value.
  - Read is **label-keyed**, not positional. AGL reuses one
    `additionalLabel`/`additionalLabelValue` slot per contract for different
    quantities: a plain contract shows `"Bill Projection" / "$139.15"`, a
    solar contract shows `"Sold To Grid" / "+ $7.43"`. Reading the value
    positionally would publish feed-in credit as the bill projection.
  - **Known limitation:** on a solar contract AGL occupies that slot with
    "Sold To Grid", so no projection is available from this endpoint and the
    sensor stays `unknown` — deliberately, rather than showing a wrong number.
- **Setup no longer offers, or silently auto-selects, a contract it cannot
  serve** (#260): every usage endpoint is hardcoded to AGL's `Electricity`
  path, but contract discovery listed every contract on the account. An
  account whose only contract was gas had it auto-selected with no choice and
  no warning, producing a config entry where every call failed unexplained;
  mixed accounts offered gas as a valid-looking option. Non-electricity
  contracts are now filtered before both the picker and the single-contract
  fast path, and a gas-only account aborts with a clear message. The filter
  fails open — a contract whose fuel type AGL does not report stays
  selectable, since locking out a working install would be worse than the
  bug being fixed.

## [0.5.0-beta.3] - 2026-10-09

**Withdrawn — see 0.5.0-beta.4.** The trailing-week rewrite below could
step the cumulative sum down (#300); fixed under [Unreleased].

**Escaped defects closed this release:** 0. (#292, sev:high, is partly fixed here and closes with the follow-up history-realign release.)

### Added

- **The contract's timezone is now stored on the config entry**
  (`local_tz`, derived from the service address; closes #268). It is
  written at setup, refreshed by reauth and Reconfigure, and persisted by
  each overview cycle; existing entries are migrated from their title
  (config-entry minor version 1 → 2 — a minor bump that older versions
  load unchanged, so downgrading stays safe). The first backfill chunk and
  the solar period-sensor boundaries now use the contract's own midnight
  even when the account overview is unreachable or the HA instance runs in
  a different timezone. A renamed entry title migrates to "unknown" and
  picks the zone up on its first successful overview fetch.
- **Diagnostics schema v3**: `coordinator.contract_timezone` (the zone the
  parser corrects into) and `entry.data.local_tz` (the persisted key),
  beside HA's own `timezone` — the triple needed to triage a timestamp
  report. Both are IANA zone names (at finest `Australia/Broken_Hill`, a
  single-postcode locality — documented as an accepted non-identifying
  residual in `docs/diagnostics.md` and the threat model).

### Changed

- **One extra AGL request per series per poll for half-hour-zone contracts**
  (SA / Broken Hill / NT): `3 + 8 + 8` on a solar contract instead of
  `3 + 7 + 7`. Whole-hour zones are unchanged.
- **The reauth prompt now explains itself** (#284, from @stevelea's review
  of #277). When AGL rejects the stored sign-in, the repair form has its
  own `reauth_confirm` step that says why it appeared, that logging in
  again repairs the entry without losing history, and that it keeps the
  existing certificate pins (Reconfigure is the step that re-pins).
  Previously it showed the fresh-install "Log in to AGL" text with no
  context. An exchange error during reauth now re-shows that same form.

- **Dev-dependency bump, 2026-10-09 rollup** (`homeassistant` floor 2026.9.4,
  `uv lock` resolved **2026.10.0**; `pytest-homeassistant-custom-component`
  floor 0.13.368 → resolved 0.13.371; `ruff` 0.16.10; `mypy` 2.4.0; and
  transitively `cryptography` 48.0.1 → 50.0.1, which closes the three open
  `cryptography` Dependabot alerts, plus `aiohttp` 3.14.4): rolls Dependabot
  #291. HA 2026.10 replaced `voluptuous` with `probatio` in the
  data-entry-flow API, so `config_flow.py` now imports `probatio` when
  present and falls back to `voluptuous` on HA < 2026.10 (the runtime floor
  stays 2026.7.0; #294 tracks dropping the fallback). No behaviour change.

### Fixed

- **Interval timestamps were 30 minutes early for South Australian and
  Broken Hill contracts all year, and one hour early for Queensland
  contracts while New South Wales is on daylight saving** (#292; escaped,
  sev:high — present in every published release; also closes #268). AGL's
  API labels each slot with the meter's local wall-clock start and converts
  that label to UTC through `Australia/Sydney` whatever the contract's own
  zone: every usage response declares `"timeZone": "Australia/Sydney"`, a
  Queensland contract's included. Confirmed twice over — the reporter's 887
  hourly totals reconcile to the watt-hour only when the AGL CSV's local
  labels are read as Sydney time, and the maintainer's own raw Queensland
  captures from both DST seasons show the same thing (summer days start at
  `13:00Z`, Sydney's midnight, an hour before Brisbane's). NSW, Victoria,
  Tasmania and the ACT were never affected; Queensland is unaffected from
  April to October.
  - The parser now inverts the conversion into the contract's zone
    (`relocalise_agl_timestamp`) before the day-window check, keyed on the
    response's declared `timeZone` (Sydney as the fallback) so it
    self-corrects if AGL ever converts per contract. The correction only
    ever moves a slot later, so the #242 no-leading-slack guard is
    unchanged. On v0.5.0-beta.1/beta.2 the bug also surfaced as a daily
    "Dropped N interval(s) outside the window" WARNING (one slot on SA /
    Broken Hill, two on Queensland while Sydney is on DST) and a missing
    first half-hour (SA) or first hour (Queensland, since 4 October) on
    every day — that is gone.
  - **What self-heals and what does not.** Statistics rows are keyed on the
    UTC hour and imports overwrite in place, so the trailing 7-day rewindow
    is rewritten correctly on the first poll after upgrading — no doubled
    bars; the intended artefact is a one-off upward bump of one slot (SA)
    or one hour (QLD) at the junction with the old rows. (As shipped in
    this beta, old-convention rows at hours the corrected batch did not
    write survived as ghost rows and could step the sum down — #300, fixed
    in 0.5.0-beta.4.) **History older than the trailing week stays shifted
    for now** (SA: 30 min; QLD: 1 h for the October–April span). A
    follow-up change re-aligns the 30 days before the upgrade in place and
    raises a Repairs notice for anything older. **Do not delete the
    `haggle:*` statistics to force a rebuild**: rows older than ~30 days
    cannot be re-fetched from AGL, and daily totals are already correct —
    only the hour each slot sits in is off.
  - The correction is applied only when the contract's zone is known from
    its service address. Under the Home Assistant-timezone fallback the
    parser behaves exactly as before (dropped slots and a WARNING) and
    logs one WARNING at setup naming the fallback, so a mis-zoned entry
    stays loud instead of being silently shifted by Sydney's full offset.
    One DEBUG line per fetch (`custom_components.haggle.agl.parser`)
    records the first raw → corrected timestamp as evidence for testers.
  - **Half-hour zones lost one 30-minute slot per day — hidden until now.**
    With correct timestamps an Adelaide day starts at `14:30Z`, so the
    hourly bucket at every local-day boundary is shared by two days. Each
    sliding batch rewrote that row with only its own half, dropping the
    previous day's 23:30 slot from the cumulative sum for good (reproduced
    on the real recorder: 96 → 95 kWh per sliding day). Half-hour-zone
    contracts now fetch one extra leading day per series and trim the
    partial first bucket from every series — derived from what the batch
    actually contains, not from the plan, so a failed overlap fetch cannot
    re-open the loss. Zero-export marker rows start at the first full hour
    for the same reason. The trim fires only when the batch's first slot IS
    the contract-local 00:00 slot: a batch opening on a later hh:00 local
    slot (the day's earlier slots were zero-on-zero and filtered — every
    generation batch) owns that bucket outright and keeps it. Accepted
    residuals: a fresh half-hour-zone install has no overlap day at the
    30-day floor and loses the very first day's 00:00 consumption slot (the
    generation series loses nothing: its 00:00 export slot is always
    filtered); a transient error on the overlap day is non-fatal, but that
    batch's own 00:00 half-slot is NOT restored by the next cycle's overlap
    (an overlap day's own 00:00 is always inside the trimmed first bucket).
    In the steady-state rewindow the previous cycle already wrote that
    bucket whole, so nothing is lost; during initial backfill or a big-gap
    chunk resume it is one 30-min slot permanently missing per such error
    (the stored 23:30 half is intact; the chain stays monotone).
  - The Daily endpoint is not affected: its `dateTime` is the local calendar
    date with a literal `00:00:00Z` (verified against raw captures), and it
    is not used at runtime anyway.
  - The `consumption.type` tariff mislabelling the reporter also noted on
    #292 is unchanged by this fix — that is #141.
  - **Acceptance** (`docs/releasing.md` beta-soak rule): the reporter on
    #292 confirms, on the beta carrying this fix, that diagnostics show
    `contract_timezone: Australia/Adelaide`, that the WARNING is gone, that
    the trailing week reconciles to the AGL CSV read as Adelaide time, and
    that every day inside the rewindow sums to the CSV daily total across
    three consecutive polls (a day short by exactly one slot is the
    straddle bug). Queensland is confirmed from the maintainer's local
    captures; no separate Queensland volunteer is required. v0.5.0 stable
    is gated on this fix AND the follow-up 30-day re-alignment both being
    merged, plus the reporter's confirmation.

- **The "AGL certificate changed" warning no longer repeats on every
  connection** (#280). A single AGL key rotation logged the WARNING, and
  re-created the notice, each time the connector opened a TLS connection —
  every poll, and more under retries — until the user re-pinned. Each
  distinct mismatching fingerprint is now reported once per entry setup; a
  different certificate is still reported, and a reload or restart resets
  that memory. The notice itself stays up until re-pinned. If you
  dismiss it without re-pinning, it is not re-raised for that same
  certificate until the entry is reloaded or Home Assistant restarts
  (previously it came back on the next connection); a different
  certificate still raises a fresh warning and notice.
- The Reconfigure refusal ("does not include the contract this entry
  monitors") now says that if Home Assistant had asked you to
  re-authenticate, reloading the entry brings that prompt back — an open
  Reconfigure flow suppresses it (#280).

## [0.5.0-beta.4] - 2026-10-10

**v0.5.0-beta.3 was withdrawn** about 75 minutes after publication, before
any install outside the project (the release was converted back to a draft).
This release carries everything listed under [0.5.0-beta.3] above plus the
fix below. Anyone who did install beta.3 should upgrade: each beta.4 poll
repairs the beta.3 rows inside its own trailing week; any older ones (if
beta.3 ran for more than a day before the upgrade) are fixed by the coming
30-day re-alignment.

**Escaped defects closed this release:** 1 (1 sev:high) — #300. (#292, sev:high, stays open until the 30-day history re-alignment release.)

### Fixed

- **The #292 timestamp correction could make the Energy dashboard show a
  negative hour** (#300; escaped, sev:high — v0.5.0-beta.3 only). On the
  first poll after upgrading, the trailing week is rewritten at the
  corrected hours. The old and corrected timestamps put different
  half-hour slots into each hourly statistics row. Where both corrected
  slots in an hour read zero (for example, the end of a solar home's
  midday zero-import block), AGL's zero-on-zero placeholder filter left the
  batch with nothing to write at that hour. The old row therefore survived
  with a running sum from the old chain, above its newly written
  neighbour: a downward step in the cumulative sum (the #114 class),
  drawn as a negative bar followed by an inflated one. Reproduced on the
  real recorder: 5 × 0.38 kWh on a South Australian contract and
  4 × 0.78 kWh on a Queensland contract during daylight saving; the solar
  generation series can do the same at night. Every import now also
  rewrites every stored hourly row from the start of its window onward
  (including any after the last hour it fetched) that the batch has no
  value for:
  - **Zero** when the batch is authoritative for every contract-local day
    the hour belongs to. A day is authoritative when its own fetch
    returned readings and the batch holds at least the day's stored kWh
    (less what its last hour may hold of the next day's first slots). For
    a half-hour zone's local-midnight hour, both days must be
    authoritative.
  - **Its stored value, carried forward** otherwise (a day that errored,
    returned nothing, or would lose energy). The hour's kWh is unchanged
    and only its running sum is re-chained, so a mid-week AGL error can no
    longer leave a stale sum behind either. A day that would lose energy
    also logs one WARNING per import (count and date range only).
  - The rewrite never creates an hour or a statistic that was not already
    stored, and it runs only when the contract's zone comes from its
    service address. Under the Home Assistant-timezone fallback, imports
    behave exactly as before. It costs one extra recorder read per import
    and no extra AGL requests.
  - On beta.3 installs, each beta.4 poll repairs the trailing week it
    re-fetches. Any later change that moves slots between hours
    (including a downgrade followed by a re-upgrade) repairs itself the
    same way, for the hours inside the next poll's week. Rows that have
    already aged out of that week keep their step until the follow-up
    30-day re-alignment release: beta.3 rows when the upgrade came days
    after beta.3's last poll, and rows a downgrade left outside the
    re-upgrade's week. History older than the trailing week also keeps
    the #292 shift until that release, as described under [0.5.0-beta.3].

## [Unreleased]

### Added

- **Tariff windows: per-band statistics follow your plan's times, not
  AGL's tag** (#141). AGL's per-reading tariff tag often does not match
  the plan: peak-rate usage arrives tagged "Anytime", and flat-rate plans
  grow a spurious Peak band (#126, #224, #292). The integration's Options
  now open on a menu with a new **Tariff windows** screen:
  - **Plan structure**: Not configured (the current behaviour), Flat
    rate (no per-band statistics) or Time-of-use windows.
  - **Windows per band** in local wall-clock time and half-hour steps,
    for example peak `15:00-21:00` and shoulder `10:00-14:00`. A window
    can wrap past midnight (`22:00-07:00`) and can apply to `weekdays` or
    `weekends` only (`07:00-09:00 weekdays`). Overlaps on the same days
    are rejected; any time not covered goes to the fallback band you pick
    (Off-Peak or Anytime).
  - A fifth band, **Super Off-Peak**, for EV charging windows and the
    "free" window of Victoria's Midday Power Saver tariff (put its "solar
    soak" window in Shoulder). It gets its own series and rate sensor.
  - **Optional rates** in c/kWh including GST (1–500), feeding the rate
    sensors. Each rate sensor gains a `rate_source` attribute:
    `configured`, `plan` (the plan-text heuristic, #90) or `none`.

  Each half-hour reading is assigned a band from its corrected (#292)
  start time in the contract's own timezone, DST-aware. Statistic IDs do
  not change, so existing Energy dashboards keep working. Band cost stays
  AGL's own per-reading amount, so band totals always add up to the bill.
  Settings take effect from the next scheduled poll: that poll's window
  (normally the last 7 days) is recalculated in place; earlier hours keep
  their previous split. A band you stop using flatlines from that point
  and is never deleted, and no sum ever steps down. See
  `docs/energy-dashboard.md` for which series to add.
  - **Known limitations.** Windows have no month setting (#340): on a
    seasonal plan, edit them at each season change (see "Seasonal plans" in
    `docs/energy-dashboard.md` for when). Public holidays count as ordinary days (kWh can
    move between bands on about 10 days a year; cost totals are
    unaffected). Solar export is not split by band. Controlled load (#274)
    is a separate meter channel, not a time window. When the one-off
    timezone re-alignment (#292) runs on a configured entry, the band split
    of the hour below its window is exact, provided AGL's tag for the
    readings moved out of that hour is unchanged since they were stored;
    if AGL re-tagged them, at most those readings (one half-hour SA, two
    QLD in Sydney daylight saving) count twice in the band split. On a
    downgrade to v0.5.x, stored Super Off-Peak hours of the last week count
    twice in the band split; after deleting and re-adding the integration
    the same happens until you configure the windows again on the new
    entry. No total steps down in either case.
  - **Nothing changes unless you configure it.** An entry that has never
    been configured writes exactly what v0.5.0 wrote (golden-tested). If
    it has per-band series, it gets one Repairs notice explaining that
    AGL's tag is unreliable; this default will change in a future release.
- **Repairs issues** `tariff_bands_legacy`, `tariff_bands_invalid` (the
  stored settings failed validation, so only the totals are written) and
  `tariff_bands_suspended` (see Changed). Each is created once and
  removed when its condition clears.
- **Diagnostics schema v5**: a top-level `tariff_bands` block (validated
  settings, effective mode, validation error code, fingerprint, history of
  setting changes, stored and configured bands, rate sources),
  `coordinator.band_profile` (implied c/kWh by local half-hour and by band,
  rounded to 2 dp with coarse counts, so a tester's file shows whether the
  windows match the bill; no kWh values, no timestamps) and allowlisted
  `entry.options`. See `docs/diagnostics.md`.

### Changed

- **Rate sensors follow the tariff settings.** A configured entry
  registers a rate sensor for each configured band (none for Flat), and
  the entry reloads once when that set changes. **Rate sensors for bands
  you no longer use are removed from the entity registry**: a renamed
  entity ID, customisation or automation that targets a removed sensor
  (for example the spurious "Unit rate (peak)" from #224) is lost.
  Unconfigured entries keep today's sensors.
- **Configured entry, contract timezone unknown**: rather than put
  readings in the wrong band, the consumption import is held (up to 3
  polls, so the days are re-fetched once the zone is known). After that,
  or at once if the service address cannot be parsed, only the totals are
  written and the `tariff_bands_suspended` Repairs issue is raised. Solar
  statistics are never held.

### Fixed

- **Saving the options no longer drops settings from another screen.**
  The single options step used to replace every stored option with the
  form's own fields; every step now merges into the existing options.
- **Setup on an AGL login with no contracts now stops with a clear message** (#267). Before, it silently created an entry with no contract number, and every poll then failed with no explanation.
- Contract-timezone lookups in the config flow and the overview refresh no longer read timezone data from disk on Home Assistant's event loop (#298).

- **Deleting the integration now also removes its Repairs notices.** They
  used to stay for good, naming an entry that no longer existed.

### Targets for next sprint

- #340 — month-limited tariff windows for seasonal plans (#334).
- #90 — validate the ToU plan rate-mapping heuristic against a real ToU plan
  capture (reduced priority: #141's manual rate entry demotes the heuristic
  to a fallback).
- #141 follow-ups (deferred by design): a one-off 30-day re-derive when the
  settings change, a manual contract-timezone override, a public-holiday
  calendar, a generation band split, controlled load (#274).
- #141 AC12 soak: diagnostics from one volunteer on a 3-band plan and one
  on an EV or Super Off-Peak plan whose `band_profile` matches the bill.

## [0.5.0] - 2026-10-23

**Escaped defects closed this release:** 0. (The 0.5.0 beta line closed
eleven — #126, #241, #242, #243, #246, #247, #253, #275, #292, #300,
#303 — each counted in its own beta entry below.)

Stable promotion of the 0.5.0 beta line (zero integration-code diff from
v0.5.0-beta.5). The entries under [0.5.0-beta.1] through [0.5.0-beta.5]
carry the full mechanics; this section consolidates what changes for a
user upgrading from v0.4.0.

### Acceptance evidence

- **Beta soak**: v0.5.0-beta.5 published 2026-10-12 → 11 days in the wild,
  zero regressions reported by volunteer beta testers (RA-16 — the
  maintainer no longer holds a live AGL account). The confirming Adelaide
  install (#292) upgraded 0.4.0 → beta.5 on 2026-10-22; the maintainer
  accepted the soak on the strength of the full-window reconciliation
  below (decision recorded 2026-10-23).
- **App reconciliation**: 2026-10-23, @stuarthallows on #292 — 571/572
  consumption hours and 353/353 export hours match the AGL portal CSV to
  the watt-hour at Adelaide local time across the re-aligned window
  (2026-09-22 → 2026-10-21); export total exact at 971.144 kWh. The one
  open consumption hour is the live half-hour straddle bucket, completed
  by the next poll. Far inside the ≤0.05 kWh/day threshold.
- **Beta blockers**: 0 open (`beta-blocker` label) — #292, #300, #303 all
  closed, #292 confirmed end-to-end on a real Adelaide meter.
- **Downgrade test**: not performed for the 0.5.0 line — no volunteer has
  run it (RA-16). Recorded as an explicit gap per the maintainer's
  decision (2026-10-23), rather than blocking the release or fabricating
  a result. Follow-up: ask a volunteer beta tester to run it post-release
  and record the result retroactively.

### Fixed

- **Interval timestamps were 30 minutes early for South Australian and
  Broken Hill contracts all year, and one hour early for Queensland
  contracts while Sydney is on daylight saving** (#292; escaped, sev:high —
  present in every release since v0.1.0; also closes #268). AGL's API
  labels each slot with the meter's local wall-clock time converted to UTC
  through `Australia/Sydney` whatever the contract's zone. The parser now
  inverts that conversion into the contract's own zone — keyed on the
  response's declared `timeZone`, so it self-corrects if AGL ever converts
  per contract — and a **one-off re-alignment moves the last 30 days of
  stored history to the corrected hours, in place** (two stages:
  consumption, then solar; at most ~41 requests per stage poll; an exact
  bar-by-bar junction where the window meets older history). Rows older
  than the window keep the old timing and are covered by a one-time
  Repairs notice. NSW/VIC/TAS/ACT were never affected. **NT and WA are
  deliberately excluded from the history re-alignment** (shift over one
  hour; recorded risk RA-19). **Upgrading from v0.4.0 on an affected
  zone:** expect one or two larger polls (~40 requests), the last 30 days
  of hourly bars moving 30 minutes (SA) or one hour (QLD) later, the
  "this period" solar sensors reading `unknown` during the solar-stage
  poll, and one Repairs notice if older shifted history exists. **Do not
  delete the `haggle:*` statistics to force a rebuild** — only 30 days
  can be re-fetched; older rows are correct in total, just early.
  Confirmed on a real Adelaide meter (Acceptance evidence above);
  Queensland confirmed from raw captures. Mechanics, residuals and edge
  cases: [0.5.0-beta.3] through [0.5.0-beta.5].
- **Half-hour zones (SA / Broken Hill / NT) no longer lose one 30-minute
  slot per day** at the shared local-midnight statistics bucket: an
  overlap-day fetch plus a content-derived trim keeps the boundary bucket
  whole on every sliding rewindow, chunk boundary and resume
  ([0.5.0-beta.3]).
- **Reconfigure now exists and re-pins AGL's TLS certificate
  fingerprints, and reauthentication can now succeed** (#275; escaped,
  sev:high). AGL rotated its certificates on 2026-09-08 and every pinned
  install showed "AGL certificate changed" with no in-product remedy;
  reauth had ended "already configured" in every prior release. Settings
  → Devices & services → AGL Haggle → ⋮ → **Reconfigure** logs in again,
  re-pins, and dismisses the notice; reauth repairs the sign-in only and
  never touches stored pins. The warning no longer repeats on every
  connection (#280), and the reauth prompt now explains itself (#284).
- **Bill projection no longer reads `unknown` on non-solar contracts**
  (#253; escaped, sev:med — it had never worked in any release). Now read
  label-keyed from the overview response. On solar contracts AGL fills
  that slot with "Sold To Grid", so no projection is available there and
  the sensor stays `unknown` by design.
- **Setup no longer offers, or silently auto-selects, a gas contract it
  cannot serve** (#260): non-electricity contracts are filtered before
  both the picker and the single-contract fast path; a gas-only account
  aborts with a clear message.
- **A failed first poll no longer leaks the HTTP session** (#247;
  escaped): setup closes its session and connector on any failure, so
  Home Assistant's setup-retry backoff cannot strand connections.

### Added

- **User-configurable poll interval** (#228): the integration's Options
  expose a poll-interval throttle (default 24 h, up to 168 h / 7 days).
  It only ever lengthens the cadence — the 24 h floor is enforced twice.
- **`period_start` / `covered_from` (and `truncated`) attributes on the
  "this period" sensors** (#214), making the quarterly-bill
  under-coverage limitation self-describing instead of silent.
- **The contract's timezone is stored on the config entry** (#268;
  config-entry minor version 1 → 2, downgrade-safe), derived from the
  service address and refined every overview cycle.
- **Diagnostics schema v4** (v3 added the timezone triple; v4 the
  `tz_realign` re-alignment record) — anonymised and public-safe as
  before.

### Security

- Runtime hardening, all escaped and closed in [0.5.0-beta.2]:
  `safe_float` now bounds magnitude, not just finiteness (#241); interval
  timestamps are validated against the requested day's window (#242);
  malformed-but-200 OAuth responses degrade to structured, retryable
  errors instead of leaking payload text into notifications and
  diagnostics (#243).
- Repo/supply-chain hardening (no runtime exposure): the release zip
  fails closed on symlinks (#246); Claude Code hook execution is
  TOFU-pinned and ref names sanitised (#244/#245); the gitleaks self-test
  now regression-tests this repo's own rules (#248); the licence gate is
  narrowed to network copyleft with its limitations recorded (RA-17,
  #262).

### Changed

- **Dev-dependency bump** (`homeassistant` 2026.10.2, `aiohttp` 3.14.5,
  `pytest-homeassistant-custom-component` 0.13.373, `ruff` 0.17.1,
  `pre-commit` 4.7.0, `zizmor` 1.31.1; `certifi` 2026.10.23 via the
  lockfile): routine floors-and-lockfile roll, no code changes. The
  `aiohttp` floor hold from the two previous cycles (#311, #313) is
  lifted — `homeassistant` 2026.10.2 moved its own exact pin to 3.14.5,
  so the >=3.14.5 floor resolves cleanly again. All dev-only —
  `manifest.json` ships no requirements, so nothing reaches a user's HA
  install. (Earlier cycles' rollups are in the beta entries below.)
- **Half-hour-zone contracts make one extra AGL request per series per
  poll** (`3 + 8 + 8` on a solar contract instead of `3 + 7 + 7`);
  whole-hour zones unchanged.
- **Acceptance posture** (RA-16): the maintainer no longer holds a live
  AGL account, so beta-soak acceptance, reconciliation, downgrade tests
  and diagnostics verification depend on volunteer beta testers reporting
  on GitHub issues ([0.5.0-beta.1]).

## [0.5.0-beta.5] - 2026-10-12

**Escaped defects closed this release:** 2 (2 sev:high) — #292, #303.

### Added

- **Diagnostics schema v4**: a top-level `tz_realign` block carries the
  record of the one-off history re-alignment described under Fixed. It
  shows the state, stage, frozen start date, attempt and halt counters,
  the start date of the last incomplete attempt (`tried_from`) and of a
  give-up (`gave_up_from`), the outcome, and whether the history notice
  was raised. It holds only dates,
  counts, fixed status words and the contract's IANA zone key (already in
  schema v3), so it adds no identifiers. See `docs/diagnostics.md`.

### Fixed

- **History written before the #292 timestamp correction is re-aligned
  once, in place, for the last 30 days** (#292; escaped, sev:high, closes
  with this release). v0.5.0-beta.3 and beta.4 corrected new data and
  rewrote the trailing week. Older rows still sat 30 minutes early (South
  Australia and Broken Hill, all year) or one hour early (Queensland, from
  2026-10-04 while Sydney is on daylight saving). On the first poll after
  upgrading, an affected entry fetches the 30 days before today again and
  imports them at the corrected hours, overwriting the rows in place.
  - **Which entries run it.** An entry runs it only when two things hold.
    Its address-derived contract zone must never differ from Sydney time
    by more than one hour in any season (checked over the year from the
    window start, so the answer depends on the zone, not on the date you
    upgrade). And it must differ from Sydney time on at least one day of
    the 30-day window. That means SA and Broken Hill always, and
    Queensland whenever the window includes Sydney daylight-saving days.
    These entries do nothing:
    - NSW, Victoria, Tasmania and the ACT, which were never shifted.
    - Queensland entries whose window falls wholly in Sydney standard time.
      These can still get the history notice below if they hold older rows
      from a Sydney daylight-saving period.
    - New installs with no stored history (an NT or WA one is recorded as
      excluded instead; next bullet).

    An entry still on the Home Assistant-timezone fallback (no
    address-derived zone yet) waits, untouched, until the zone is known.
    An entry still catching up a backfill gap waits until its stored
    history reaches the window.
    The re-alignment runs once per contract zone. A real change of the
    contract's zone evaluates it once more.
  - **Northern Territory and Western Australia contracts get no history
    re-alignment, in any season. This is a recorded risk (`SECURITY.md`
    RA-19).** Their shift is larger than the one hour the repair is built
    and tested for: NT is 90 minutes while Sydney is on daylight saving
    (30 minutes otherwise), and WA is 2–3 hours. The exclusion goes by
    zone: Haggle checks the largest shift over the whole year from the
    window start, so NT and WA are excluded in every season, whenever the
    entry is first evaluated. For these entries Haggle:
    - records `tz_realign.reason: "unsupported_shift"`;
    - logs one INFO line;
    - makes no extra requests;
    - raises no Repairs notice.

    Their history from before the correction stays at the old times (NT
    30 or 90 minutes early, WA 2 or 3 hours early). Data from
    v0.5.0-beta.3 onward is still corrected. **The first corrected poll
    also counted the start of one day twice, silently.** That poll
    (beta.3/beta.4, or the first beta.5 poll on a direct upgrade) rewrote
    the trailing week from the junction day's first corrected hour, but
    the old-timing rows just before that hour already held the junction
    day's first slots, so they were imported again. Consumption, cost and
    solar export stay high by up to the shift width: measured in Sydney
    daylight saving, WA the first 3 hours of consumption and the first
    2.5 hours of export after dawn, NT 90 minutes of each. No WARNING is
    logged and the sum never steps down. On SA and Queensland the
    re-alignment removes the same bump (see "The junction day of the first
    corrected poll" below); NT and WA never run it. At shifts
    over one hour the #300 fill's conservation guard can also keep some
    old-timing rows next to the corrected ones in that trailing week
    (that one *is* logged as a WARNING), so a few more hours may be counted
    twice. AGL does not retail electricity in either territory, so no
    affected customer is known.
    The manual remedy, and what it costs, is in `docs/energy-dashboard.md`.
    The shift check runs before every other check, so a brand-new NT/WA
    install also records `"unsupported_shift"` (it has no old rows to
    move), and diagnostics always show the same reason for these zones.
  - **Two stages, one poll each.** Consumption goes first: kWh, cost and
    every time-of-use band series. On a solar contract, generation and
    feed-in credit follow on the next poll. While one stage runs, the other
    family keeps its normal 7-day refresh.
  - **Request cost.** A stage poll makes at most 3 + 30 + 8 = 41 AGL
    requests. That is 40 in a whole-hour zone, and 33 for the consumption
    stage of a non-solar contract. A normal poll makes 3 + 7 + 7 (8 + 8
    in a half-hour zone). Each attempt sweeps from the later of the frozen
    start date and today − 30 up to yesterday. A long poll interval or a
    delayed stage therefore never makes the burst bigger. Days that drop
    out of the window before a sweep completes keep their old timing,
    like older history.
  - **Only a complete sweep rewrites the window.** An incomplete sweep
    writes no more than a normal poll would and never touches the rest of
    the window:
    - a sweep where AGL errors on any day from the window start through
      today − 7 (inclusive) still refreshes the normal trailing week,
      exactly as a normal poll would;
    - a sweep that hits a rate limit (HTTP 429) or a connection failure
      stops where it was interrupted. The sweep runs oldest day first, so
      a halt inside the window usually comes before the trailing week and
      that poll writes nothing at all; the 30-minute retry picks it up.

    The untouched rows keep their old timing and no step in the sum.
    Nothing is missing, though a reading near midnight can still show on
    the previous day, and until a sweep completes the reading the first
    corrected poll counted twice stays counted twice (see "The junction
    day of the first corrected poll" below). Errors on the
    six most recent days (today − 6 to yesterday) never count against the
    re-alignment, because the normal refresh re-fetches those days anyway.
    Retries work like this:
    - A failed sweep is not fast-retried. It waits for the next scheduled
      poll, and the third failed sweep ends the stage. An unexpected error
      that aborts the poll also counts as one failed sweep; an HA restart
      does not.
    - A rate-limited or interrupted sweep uses the usual 30-minute retry,
      but at most one such halt counts per poll interval. The third
      counted halt counts as one failed sweep and returns the entry to its
      normal poll cadence. Under a persistent rate limit, the 30-minute
      retries therefore last at most about two poll intervals per failed
      sweep.
  - **A give-up keeps the old timing and one double-counted reading.** A
    stage gives up after 3 failed sweeps. A consumption give-up still runs
    the generation stage. The window that gave up keeps its old timing (a
    reading near midnight can show on the previous day), nothing is
    missing and there are no negative bars. But the first corrected poll
    (beta.3/beta.4, or the first beta.5 poll on a direct upgrade) counted
    one reading twice where its trailing week met the older rows (next
    bullet). Only a complete stage removes that, so after a give-up that
    stage's total stays high by that one reading (pinned by a
    real-recorder test for consumption).
    One WARNING Repairs issue, raised once, names the stage(s) that gave
    up and the date their last attempt started from.
  - **The junction with older history is exact, bar by bar.** At the
    start of the window the new rows meet older rows that still have the
    old timing. The older hour just before the window holds the window's
    first half-hour (SA) or first hour (Queensland during Sydney daylight
    saving). Haggle first checks that the window's whole first day is
    stored in the old timing. It then moves that slot out of the older
    hour into its correct hour, rewriting that one older row in the same
    import. The running total is exact, the window's first day reads its
    true total, and the day before keeps its old timing like the rest of
    the older history. Solar export gets the same treatment at dawn: the
    window's first early-morning export slot (and its feed-in credit) is
    moved out of the older hour just before it into its correct hour, just
    as exactly.
  - **The junction day of the first corrected poll.** The first corrected
    poll (beta.3/beta.4, or the first beta.5 poll on a direct upgrade)
    counted one reading twice where its trailing week met the older rows:
    one half-hour (SA) or one hour (Queensland) of consumption and cost,
    and on a solar contract one early-morning export slot (#303, below).
    The re-alignment removes both, and re-chains any beta.3 or downgrade
    step, whenever that day is inside the window it sweeps. That holds for
    a stage that completes within about three weeks (30 − 7 − 1 = 22 days)
    of that first corrected poll. The double count stays only:
    - on NT and WA entries, which never run the re-alignment (RA-19);
    - in the solar series of an entry whose solar statistics writes were
      off when the solar stage was due;
    - in the series of a stage that gave up;
    - when the stage first completes after that day has left its window,
      for example an upgrade from beta.3/beta.4 more than about three weeks
      after their first poll, or an entry that spent that long catching up
      a backfill gap. An older bump sits below the window's baseline and
      stays. The sum never steps down.
  - **0.5.0-beta.1/beta.2 history is completed.** Those releases never
    stored the first half-hour (SA / Broken Hill) or first hour
    (Queensland, since 4 October) of each day. The re-alignment restores
    them for the re-aligned 30 days, including the window's first day.
  - **What you see.**
    - In the first poll after upgrading (two on a solar contract), the
      last 30 days of hourly bars move 30 minutes (SA) or one hour
      (Queensland) later.
    - During the generation-stage poll, the "this period" solar sensors
      read `unknown` until the stage finishes and the recorder catches up,
      the same as during a solar heal.
    - Afterwards, if rows older than the window may still have the old
      timing, Haggle raises one WARNING Repairs notice. It appears once and
      is never raised again. Those rows stay as they are; read the notice
      and dismiss it.
    - Diagnostics `tz_realign` shows the progress.
    - **Do not delete the `haggle:*` statistics.** Haggle backfills only
      30 days, so a rebuild restores one month and loses everything older
      for good.
  - **Entries set up on 0.5.0-beta.3 or beta.4** already have correct
    history. The gate goes by zone, though, so an SA, Broken Hill or
    Queensland-in-daylight-saving entry still runs the sweep once (one
    poll of about 40 requests). The junction check sees that the window's
    first day is stored in the new timing and leaves the older hour alone,
    so nothing changes. Such an entry may still get the history notice,
    whose text tells entries set up on 0.5.0-beta.3 or later that they can
    dismiss it. This is accepted rather than guessed around.

    There is one accepted, unlikely exception, on entries with old-timing
    history. The junction check compares energy, not timestamps, across
    the whole first day of the window (to within 0.000001 kWh). If it
    cannot confirm the old timing, it leaves the older hour alone. That
    happens when no hour of that day tells the two timings apart (every
    reading the same as the one an hour later, as a constant load can
    produce), or when AGL has revised that day's readings since Haggle
    stored them. The window's first half-hour (SA) or first hour
    (Queensland) then stays counted twice, as it would have been without
    the check. The sum still never steps down.
  - **Queensland timing.** If you upgrade by 3 November 2026, the window
    starts on or before 4 October, so all Queensland history since Sydney's
    daylight saving began is re-aligned. If you upgrade later, the days
    from 4 October to the window's start keep the old timing, and the
    history notice covers them.
  - **Edge cases.**
    - If solar statistics writes are turned off in Options when the
      generation stage is due, that stage is skipped for good (INFO log).
      Turning writes back on does not re-run it.
    - A pending solar leading-hole heal always runs first.
    - Generation days inside a recorded #154 give-up span never count as
      failures.
    - Progress survives restarts, reauth and Reconfigure.
    - Downgrading to beta.4 is safe: the extra entry key is ignored. On
      re-upgrade the re-alignment resumes where it stopped.

- **beta.4's first poll counted one dawn export slot twice on solar
  entries** (#303; escaped, sev:high — v0.5.0-beta.4 only). On an SA,
  Broken Hill or Queensland-in-daylight-saving solar entry, the first
  corrected poll rewrote the trailing week at the corrected hours. On the
  first day of that week, the old row holding the first export slot after
  dawn had no corrected value at its own hour, and #301's conservation
  guard saw more energy stored for that day than AGL delivered (the slot
  was stored at both hours). It therefore kept the old row. Generation
  and feed-in credit stayed high by that one slot (SA: 30 minutes;
  Queensland: up to one hour; about 0.36 kWh on the real recorder), with
  no negative bar. The re-alignment's solar stage now removes it. During
  a re-alignment import only, a stored hour the batch has no value for is
  cleared when its energy equals exactly what the old timing puts at that
  hour (a pure re-timing, not a delivery shortfall). Every day that hour
  belongs to must still have been fetched successfully, as #301 requires;
  only the energy-conservation check is waived. The same decision clears
  the matching credit row. Such a day no longer logs the "AGL returned
  less energy than is stored" WARNING. A real shortfall is still kept and still
  logged. Normal polls are unchanged. Generation and credit end exactly
  at the corrected totals for SA and Queensland (real-recorder tests).
  The same limits as the consumption junction apply: see "The junction
  day of the first corrected poll" above.


---

## [0.4.0] - 2026-07-29

**Escaped defects closed this release:** 1 (0 sev:high) — #147.

### Acceptance evidence

- **Beta soak**: v0.4.0-beta.6 published 2026-07-14 → 14 days in the wild,
  zero regressions reported by volunteer beta testers (RA-16 — the maintainer
  no longer holds a live AGL account; see SECURITY.md).
- **App reconciliation**: 2026-07-01 capture, confirmed 2026-07-06 by
  @kaizersoje on issue #128 — outer `feedIn.quantity` sum = 8.019 kWh vs the
  AGL app's "Sold to Grid 8.02 kWh" tile (delta 0.001 kWh, well within the
  ≤0.05 kWh threshold). See AGENTS.md "Solar Generation" for the full record.
- **Beta blockers**: 0 open (`beta-blocker` label) — #159 closed 2026-07-28/29
  after @kaizersoje's full diagnostics E2E confirmation (contract/account/
  refresh-token grep zero hits, statistics coverage matches Developer Tools,
  solar_heal/bill_period_start/last_exception all sane).
- **Downgrade test**: not performed for the 0.4.0 line — the maintainer no
  longer holds a live AGL account (RA-16) and no volunteer has run it yet.
  Recorded as an explicit gap per Dave's explicit decision to proceed without
  it this cycle, rather than blocking the release or fabricating a result.
  Follow-up: ask a volunteer beta tester to run it post-release and record
  the result retroactively.

### Added

- **Project roadmap** (`ROADMAP.md`): the direction for roughly the next
  twelve months plus explicit non-goals — single-retailer (AGL Australia)
  only, electricity and its solar feed-in only, read-only Energy-dashboard
  import, and no telemetry, device control, or portal scraping.
- **Agent-side release/merge gates** (`.claude/`): the `/pr` command now
  refuses to merge with unchecked checklist boxes (the human-review
  disclosure box in particular); `/release` pre-conditions enforce the
  `docs/releasing.md` acceptance gate for stables (soak computation,
  beta-blocker check, evidence collection); the release-manager agent
  records the acceptance evidence in the release PR body and the
  escaped-defect count line in the CHANGELOG section.
- **The secure-SDLC standard this repository operates under is now
  committed** (`docs/compliance/secure-sdlc-standard.md` — 19 control
  objectives / 94 statements, industry-agnostic v1.0) together with the
  statement-level **conformance map**
  (`docs/compliance/conformance.md`): mechanism-per-statement with
  citations into the committed tree and the SECURITY.md risk-acceptance
  register. Every `CO-x.y` reference in code comments, docs, and workflows
  now resolves in-tree. The detailed conformance-review report and work
  papers remain the maintainer's private material (now gitignored);
  threat-register count corrected 19 → 18 in two docs (review finding).

- **Recorder-backed sum-chain regression tests**
  (`tests/test_recorder_statistics.py`, CO-15.6): the three defect classes
  that previously escaped through the mocked recorder seam — the v0.3.0
  phantom-midnight spike, the #114 reach-back monotonicity break, and ToU
  partition completeness — now also run against HA's real statistics engine
  (phcc `recorder_mock`, in-memory SQLite), catching semantic drift between
  the import logic and the recorder's actual cumulative-sum handling.
- **Test-strategy + fixture-provenance docs** (CO-15.1, CO-10.2):
  `docs/testing.md` (the four test layers, required depth per change type,
  the 89 % ratcheting coverage floor, when live-HA manual testing is
  required) and `tests/fixtures/PROVENANCE.md` (fixture anonymisation rule
  plus the provenance record for the one real solar capture — contributed
  publicly by its account holder on #128 — and the three-part rule for any
  future real fixture).
- **Weekly compat canary** (`.github/workflows/compat.yml`, CO-15.6): runs
  the full suite against the latest `pytest-homeassistant-custom-component`
  and `homeassistant` (including betas) every Tuesday — days-early warning
  of upstream HA breakage. Non-blocking by construction (never a PR check);
  failures open or refresh a single `ha-compat` issue.
- **Release acceptance policy** (`docs/releasing.md`, CO-15.5, CO-10.1):
  standing beta-soak rule (≥ 7 days on the maintainer's live HA +
  AGL-app reconciliation + zero open `beta-blocker` issues before any
  stable), the hotfix-evidence rule for stables that skip the ladder, the
  once-per-stable manual downgrade test, and the acceptance-evidence
  record every stable release PR must carry. New `beta-blocker` label
  gates promotion.
- **Rollback / downgrade guide** (README, CO-15.6): any prior release can
  be reinstalled via HACS Redownload — config entries are downgrade-safe
  (newer versions only add keys; schema version has never changed),
  statistics survive (idempotent imports; a wipe is only ever needed when
  leaving a version whose release notes say it corrupted sums), and
  downgrading below v0.4.0 merely freezes the solar series until
  re-upgrade. Cross-linked from the Energy-dashboard troubleshooting doc.
- **Issue taxonomy + quarterly delivery metrics** (CO-17.3/18.1/18.3):
  severity (`sev:high/med/low`), priority (`P1/P2/P3`), `debt` and
  `escaped` labels with the triage rule in AGENTS.md;
  `scripts/delivery_metrics.py` + `docs/delivery-metrics.md` (change-failure
  proxy, bug→fix-release latency, CHANGELOG/tag/release reconciliation, and
  the recorded time-to-restore exception); the `/release` flow now records
  a per-release escaped-defect count in the CHANGELOG. CHANGELOG `[0.3.2]`
  annotated `[NEVER RELEASED]` — it was never tagged; its changes shipped
  in v0.4.0-beta.1.

### Changed

- **The kWh total sensors are no longer selectable as Energy-dashboard
  sources** (#147, #137): the cumulative `Consumption` / `Solar generation`
  totals *and* their `… this period` counterparts. They carried
  `device_class=energy` + a total `state_class`, so Home Assistant offered them
  in the source picker — but their state only moves once per daily poll, so the
  dashboard attributed a whole day's kWh to the poll hour, on the wrong day
  (AGL data lags 24–48 h). The correct sources are the `haggle:…` statistics,
  which place every kWh in its true hour; these sensors remain as at-a-glance
  totals on the device card. **Upgrading:** new installs are unaffected; on an
  install where one of these sensors had already recorded long-term statistics,
  HA raises a one-time `state class removed` repair — **resolve** it (or delete
  that sensor's statistics under Developer Tools → Statistics) to remove the
  now-stale source from the picker; dismissing the repair alone leaves the old
  statistic selectable.

- **Continuity & succession plan** (`SECURITY.md`): documents that, on the
  maintainer's death or permanent departure, project ownership (the GitHub
  account/repository and the release-signing key) passes to next of kin per the
  maintainer's will, with the account recovery codes + signing-key backup
  retained so the executor can operate the account directly (GitHub's
  deceased-user process, which transfers the repository but not account login,
  is the fallback). Amends risk-acceptance **RA-04** (bus factor 1) to an
  accepted-with-plan posture; living incapacity/unreachability and
  estate-administration latency are recorded as the residual.

## [0.4.0-beta.6] — 2026-07-14

### Security

- **HACS now installs the attested release zip itself** (`zip_release` +
  fixed `haggle.zip` asset) instead of a source snapshot — the deployed
  bytes are the Sigstore-attested bytes (SDLC remediation WP4).
- **Release workflow hardened**: fail-closed gates refuse tags not on
  `main` or not signed by the allowed release identity
  (`.github/allowed_signers`); per-release SPDX + CycloneDX SBOMs are
  generated (hash-verified syft), attested against the zip's digest, and
  attached; a check-run conclusion snapshot ships as a release asset.

- **Agent governance docs** (SDLC remediation WP6): the haggle-triage
  routine's authoritative spec is now committed at
  `docs/agents/triage-routine.md` under repo-first change control (edits land
  here, then sync to the platform — CO-12.8), with a manual injection-replay
  corpus (`docs/agents/injection-corpus.md`) gating any prompt change;
  AGENTS.md gains the AI-toolchain table and the human-approved
  merge/tag boundary statement grounded in the committed permission policy.
- **Living threat model committed + SECURITY.md overhauled** (SDLC
  remediation WP5): the STRIDE model now lives in-repo at
  `docs/threat-model.md` (redacted, current-state, 19 threats tracked to
  disposition), replacing SECURITY.md's pointer at a gitignored path that
  404'd on GitHub. SECURITY.md gains a consequence profile & risk tier,
  severity-graduated response SLAs, a gating policy matching the live
  ruleset, credential-exposure / end-of-life / known-vulnerable-release
  playbooks, an evidence-retention note, a quarterly access review
  (`scripts/access-review.sh`) and a consolidated risk-acceptance register.
  Also corrects the overstated claim that Home Assistant OS encrypts
  `.storage` at rest (SECURITY.md + `config_flow.py` comment) — the
  config-entry store is plaintext JSON on every install type absent
  host-level full-disk encryption.
- **Scorecard remediation batch verified** (#179): aggregate **7.0 → 7.5**
  across the same-day runs — Fuzzing 0→10 (atheris harness credited),
  Token-Permissions 9→10, Signed-Releases −1→8 (v0.4.0-beta.5 is the first
  release with an attested zip asset; attestation verified end-to-end),
  Branch-Protection −1→3 (`protect-main` ruleset readable; the higher
  tiers require human approvers — accepted for a solo-maintained repo),
  CII-Best-Practices 0→5 (badge detected: Passing). All nine
  regression-watch checks held at 10. SECURITY.md "Own Scorecard posture"
  rewritten to the new state. Last mover: the `Maintained` repo-age gate
  (~Aug 2026).
- **Release tags are now SSH-signed**, and local commits are signed by
  default (`gpg.format ssh`). Server-side signed-commit enforcement,
  initially deferred, was enabled in the 2026-07-13 hardening batch
  (`required_signatures` in the `protect-main` ruleset) — workable because
  squash merges to `main` are GitHub-signed; rollback stays on the table
  if it blocks a legitimate flow (first Dependabot cycle is the tripwire).
- **OpenSSF Best Practices badge earned at passing level** (#172):
  registered as [bestpractices.dev project 13582](https://www.bestpractices.dev/projects/13582)
  with all 66 passing criteria answered and evidenced (100%); badge added
  to the README. Confirmed scored by the Scorecard `CII-Best-Practices`
  check ("badge detected: Passing", 0 → 5).

### Added

- **New Configure option to freeze solar statistics writes** (SDLC remediation
  WP7, CO-10.3): backfill, self-heal, and give-up markers can be switched off
  without uninstalling or downgrading — a deployment-vs-exposure control for
  the integration's one semi-irreversible effect. Existing statistics are
  untouched; takes effect from the next poll; consumption is unaffected.
- **Removing the integration now best-effort revokes the AGL/Auth0
  refresh-token grant server-side** (SDLC remediation WP7, CO-11.4) — the one
  piece of user data this integration controls that would otherwise outlive
  uninstall. Failures are swallowed (removal never blocks on network state);
  the README documents the AGL-side fallback for offline removals.

### Fixed

- Regression tests now pin the composed per-cycle AGL request ceiling
  (17 calls on a worst-case normal cycle, 40 on a lifetime-bounded heal
  sweep) so refactors cannot silently inflate the polite-client budget;
  the `_fetch_range` request-budget docstring corrected to match (SDLC
  remediation WP7, CO-16.2).

- **Solar give-up states now raise actionable HA Repairs issues** instead of
  only logging (SDLC remediation WP7, CO-16.4): heal/repair exhaustion and
  stall give-up each create a persistent Repairs issue in Settings, the heal
  record distinguishes give-up from clean completion (`gave_up`/`attempts`),
  and stall give-up spans are persisted and surfaced in diagnostics
  (schema v2) — previously the zero-delta marker rows made these permanent
  holes invisible behind healthy-looking coverage stats.

### CI

- **Settings-as-code + weekly drift detection** (SDLC remediation WP3,
  CO-9.1/9.3/6.3): the repo control plane (rulesets, public repo settings,
  admin-only settings snapshot) is committed under `.github/settings/`;
  `settings-drift.yml` re-exports weekly with the unprivileged workflow token
  and files an issue on divergence. Settings changes are PR-first from now on;
  the 2026-07-13 WP1 hardening batch is the recorded bootstrap exception.
- **Fuzzing on every PR** (SDLC remediation WP2, PR-B): the atheris smoke
  (120 s) now runs unconditionally on every PR — no `paths:` filter — so it
  can become a required check; the corpus persists across runs via
  `actions/cache` (weekly 600 s runs deepen it) and crash inputs upload as
  artifacts on failure.
- **Merge-blocking security and quality gates** (SDLC remediation WP2, PR-A):
  gitleaks full-history secret scan with repo-specific Auth0/AGL rules
  (`.gitleaks.toml`) closing the `--no-verify` bypass; PR dependency-review
  (vulnerabilities ≥ moderate + strong-copyleft licence denylist); coverage
  floor `--cov-fail-under=89`; ruff C901 complexity gate at 12; shellcheck +
  actionlint + zizmor (medium+) over scripts and workflows;
  `persist-credentials: false` on every checkout.

### Changed

- **Release flow updated for the `protect-main` ruleset** (`/release` +
  `release-manager`): the version bump now goes via a short-lived PR;
  the signed tag is created on the squash-merge commit and pushed
  separately. The old direct-commit-to-main flow bounces off the ruleset.

---

## [0.4.0-beta.5] — 2026-07-12

> **Pre-release, security/supply-chain batch** (2026-07 dependency review +
> OpenSSF Scorecard remediation). No runtime feature changes — parser
> hardening, continuous fuzzing, and the first release shipping an attested
> zip asset with Sigstore provenance.

### Security

- **AGL response parsers are now total over arbitrary JSON** (#173): a
  MITM-crafted or corrupt body can no longer crash a poll cycle via the
  parser layer. Fixed crash classes — whitespace/numeric `usage.quantity`
  (`IndexError`/`AttributeError` in `parse_bill_period`), non-dict nodes at
  any envelope level (`.get` on list/str/int), unhashable
  `consumption.type` values (`TypeError` on set membership), missing
  `contractNumber` (`KeyError` — entry now skipped), and non-str plan
  titles (`.lower()` on int). Regression-pinned in
  `tests/test_parser.py::TestParserTotality`.
- **Continuous fuzzing of the parsers** (#173): atheris harness
  (`tests/fuzz/fuzz_parser.py`) asserts totality plus the finite/
  non-negative numeric guarantee, seeded from the anonymised fixtures;
  runs weekly and on parser changes (`fuzz.yml`, hash-pinned install).
  Addresses the OpenSSF Scorecard Fuzzing check.

Supply-chain surface reduction from the 2026-07 dependency review (no
user-facing impact — the integration still ships zero pip requirements):

- **Codecov upload removed from CI.** The upload was write-only (no badge,
  no consumer) while running third-party vendor code on every push/PR.
  Coverage still prints inline via `--cov-report=term-missing`.
- **Release workflow now uses the first-party `gh` CLI** instead of
  `softprops/action-gh-release` — no third-party code runs in the only
  workflow holding `contents: write` + `id-token: write`.
- **Single lint/type toolchain.** The pre-commit ruff/mypy hooks now run
  `uv run ruff` / `uv run mypy` (`language: system`), so the versions come
  from `uv.lock` — the tag-pinned mirror hooks had drifted to ruff v0.7.4 /
  mypy v1.13.0 against locked 0.15.20 / 2.2.0, a standing local-vs-CI
  disagreement. Removes the orphaned `types-beautifulsoup4` stub (zero bs4
  call sites since v0.1.x) and fixes the stale `py313`/`python3.13`
  remnants (`ruff target-version = "py314"`).
- **Pre-commit hook revs frozen to commit SHAs** (were mutable tags — the
  last unpinned code-fetch path in the repo). Refresh with
  `pre-commit autoupdate --freeze`.
- **OpenSSF Scorecard workflow + README badge** (`scorecard.yml`,
  SHA-pinned, `publish_results: true`). At review time the repo's direct
  dependencies measured 5.4–7.4; the repo itself attests releases — a check
  none of its dependencies pass.
- **Releases now ship an attested artifact**: `release.yml` builds
  `haggle-<ver>.zip` and uploads it with its Sigstore provenance bundle
  (`.zip.sigstore`) as release assets (verify:
  `gh attestation verify haggle-<ver>.zip --repo NaanyaBiz/haggle`). HACS
  install path unchanged (`zip_release` stays false). Also adds the
  missing top-level `permissions: {}` to `release.yml` (Scorecard
  Token-Permissions 9→10). First Scorecard self-assessment: **7.0/10**;
  the remaining deductions are triaged in `SECURITY.md` ("Own Scorecard
  posture") with follow-ups in #171 (ruleset), #172 (Best Practices
  badge), #173 (parser fuzzing).
- **Threat model updated**: `SECURITY.md` "Supply chain" now records the
  full posture — zero shipped requirements and the dev-only bump risk
  calculus, the 167-package lockfile attribution (~90% HA-ecosystem tax,
  hash-pinned), no-third-party-actions-in-privileged-workflows rule, the
  accepted branch-SHA pins (`hacs/action`, `home-assistant/actions`), and
  the diminishing-returns line (what is deliberately kept).

### Changed

- **Dependabot now ignores `pytest`** (`dependabot.yml`): its effective
  version is exact-pinned inside `pytest-homeassistant-custom-component`
  (0.13.346 → `pytest==9.0.3`), so independent floor bumps install
  nothing different and a floor above phcc's pin deadlocks the whole
  grouped update (#120 replayed on #170). pytest upgrades arrive via
  phcc's own bumps.
- **Dependabot PRs are now grouped** (one weekly PR per ecosystem instead
  of ~8 individual ones — the previous flow hand-batched them anyway; 8 of
  the repo's 50 commits were dependency-maintenance churn).
- **`pytest-homeassistant-custom-component` widened to a range**
  (`>=0.13.344,<0.14`, was an exact patch pin). Upstream releases
  near-daily, so the exact pin manufactured a guaranteed weekly bump PR
  and caused two resolver deadlocks (#106, #120). `uv.lock` remains the
  reproducibility authority.

---

## [0.4.0-beta.4] — 2026-07-09

> **Pre-release for community validation** (#128 round 4 / resilience batch).
> First release carrying the **diagnostics platform** — bug reports can now
> attach an anonymized *Download diagnostics* file — plus five coordinator
> resilience fixes hardened across two adversarial review rounds. If you
> upgraded through beta.1 on a solar contract: the one-time history heal now
> also shows *Solar sold this period* the same cycle it finishes, instead of
> blanking it for a day or more.

### Added

- **Diagnostics platform** (`diagnostics.py`): the integration card now has a
  **Download diagnostics** button producing an anonymized JSON for bug
  reports — refresh token redacted; account/contract numbers replaced
  everywhere (statistic IDs and unique_id included) by stable `anon-…`
  references; SPKI pins reduced to booleans. Payload carries integration
  version, timezone, coordinator state (plan type, ToU bands, solar flags,
  period totals, bill-period start, last update error), the one-time solar
  heal record, and per-series statistics **coverage** (`first_date`,
  `last_date`, `row_count`, `last_sum`) — the earliest-row field is what
  makes a #128-class leading hole visible at a glance. Versioned by
  `schema_version` (see `docs/diagnostics.md`); the bug-report form now asks
  for the file.
- **Faster recovery from failed polls** (#155): a poll that fails with a
  transient AGL error now retries after 30 minutes instead of silently
  waiting a full 24 h (which looked exactly like "the poll never ran",
  #126). The 24 h cadence restores on the next success; auth failures still
  hand over to the reauth flow untouched.
- **Bounded give-up for stalled backfill chunks** (#154): a contiguous span
  of permanently-erroring solar days no longer refetches the identical
  chunk forever — after 3 consecutive zero-progress cycles the span is
  marked as covered (with a WARNING) so the backfill moves on. Rate-limited
  sweeps never count toward the give-up.

### Fixed

- **AGL client transport shield** (#151): network errors, timeouts, and a
  200 response with a non-JSON body (e.g. a bot-protection challenge page)
  now surface as retryable `AGLError` instead of crashing the whole update
  cycle. Previously a deterministic transport failure on an old
  heal-window day could re-fire an unbounded 30-day sweep every cycle with
  the integration unavailable throughout — the heal's give-up cap never
  engaged because the crash bypassed its attempt accounting. Belt-and-
  braces: a heal attempt is now counted on *any* sweep exit, even for
  exception types the client fails to wrap. A network blip during token
  refresh is likewise retryable and no longer masquerades as an auth
  failure.
- **Period solar sensors no longer go blank during the one-time heal**
  (#152): a heal sweep that completes cleanly now waits for the recorder to
  commit the rewritten rows and then publishes *Solar sold this period* /
  *feed-in credit this period* the same cycle — no more 1–3 days of
  `unknown` after upgrading. Incomplete sweeps (rate-limited or skipped
  days) stay suppressed: a wrong number is worse than a blank one.
- **Broken-chain repair survives heal give-up** (#153): a downward
  cumulative-sum step frozen by a rate limit on the heal's final attempt is
  now detected after the heal is done and repaired by one bounded repair
  generation (fresh attempt budget, marked `repair` so it can never loop).
  Lifetime sweeps are hard-capped either way.

### Security

- Dev lockfile refreshed, clearing 19 of 24 open Dependabot alerts (aiohttp
  3.13.5 → 3.14.1, cryptography 47.0.0 → 48.0.1, homeassistant 2026.5.1 →
  2026.7.0, zeroconf 0.148.0 → 0.150.0, uv 0.11.8 → 0.11.25). The committed
  `uv.lock` had gone stale against the `homeassistant>=2026.7.0` floor.
  **No user impact either way**: `manifest.json` ships zero Python
  requirements — users get all of these libraries from their Home Assistant
  core install, never from this integration. The remaining 5 alerts (PyJWT ≤
  2.12.1) are pinned exactly by HA core and sit in code paths this repo never
  imports (token-expiry decoding is a hand-rolled base64 of the JWT payload);
  dismissed with reasons, will clear when HA bumps PyJWT upstream.
- `aiohttp` dev floor raised to `>=3.14.1` (HA 2026.7.0 relaxed its exact
  pin), superseding Dependabot #106.

---

## [0.4.0-beta.3] — 2026-07-07

> **Pre-release for community validation** (#128 round 3). Ships the solar
> generation **leading-hole heal** for installs that upgraded through beta.1:
> those seeded their generation series from only the trailing rewindow, so the
> older billing-period days were never fetched and *Solar sold this period*
> undercounted the AGL app. This build re-imports the full window once to
> backfill them. If you upgraded from beta.1 on a solar contract, please
> confirm *Solar sold this period* and the Energy dashboard "Return to grid"
> bars line up with the app after a poll cycle or two.

### Fixed

- Solar generation: heal a **leading hole** in the generation statistics for
  contracts upgraded from beta.1 (#128). Beta.1 seeded the generation series
  from the *consumption* resume point, so on a caught-up install solar imported
  only the trailing `REWINDOW_DAYS` and the older billing-period days were never
  fetched — `_resolve_fetch_start` keys off the series' last row and never
  revisits them, permanently stranding (for the reporter) 24–27 June (~27 kWh)
  and making *Solar sold this period* undercount the AGL app. The coordinator
  now detects a leading hole (earliest stored row well after the backfill floor)
  and re-imports the full window in one contiguous batch via the existing hourly
  endpoint, so the cumulative chain is recomputed from a correct baseline. The
  heal is a one-time repair whose progress is recorded in the config entry
  (`solar_heal` = `{state, floor, attempts}`): the backfill floor is **frozen**
  when the heal starts so a rate-limited retry re-fetches the same window
  instead of sliding forward and dropping its oldest day; it stays *pending* —
  retrying — while any day was skipped (429 or a transient AGL error), up to a
  few attempts, then *done* and never re-runs, so an interrupted heal finishes
  and a permanently-erroring old day can't wedge it or re-sweep every poll.
  Bill-period solar totals are suppressed for a heal cycle (avoiding a transient
  over-read while the rewritten rows are still queued). Fresh installs and
  flat/ToU/non-solar contracts are unaffected.

### Documentation

- **Energy dashboard setup guide** (`docs/energy-dashboard.md`): which
  `haggle:…` statistics to add per plan type (flat / ToU / solar), sensor
  glossary, data-timing expectations, and troubleshooting — including the
  "whole day as one bar on the wrong date" symptom caused by charting a
  `sensor.…` entity instead of a statistic (#137, also observed on #126).
- README refreshed: HACS default-store install (no more custom-repository
  steps), current status (ToU in validation, solar in beta), new Energy
  dashboard and Solar sections. `info.md` no longer tells users the
  cumulative Consumption sensor "fits the Grid consumption slot" — that
  instruction was the #137 footgun.

---

## [0.4.0-beta.2] — 2026-07-06

> **Pre-release for community validation** (#128 round 2). The beta.1 solar
> field mapping is now **capture-validated**: on the tester's real 2026-07-01
> capture the parser reproduces the AGL app's figures exactly (sold to grid
> 8.019 kWh / $1.363 vs the app's 8.02 / $1.36; consumption 6.072 / $2.254 vs
> 6.07 / $2.25). The mismatch reported against beta.1 was a *window* artifact
> — a cumulative-since-backfill sensor compared against the app's
> billing-period tile — not a data bug. Beta.2 adds bill-period sensors that
> match the app tile directly.

### Added

- **Bill-period solar sensors** (#128): **Solar sold this period** (kWh) and
  **Solar feed-in credit this period** (AUD) — computed from the generation
  statistics since the current bill period start, so they line up with the
  AGL app's "Sold To Grid" tile. They read `unknown` until the generation
  series has backfilled to the trailing rewindow (a mid-backfill partial
  could never match the app). Note: on quarterly billing the 30-day backfill
  window is shorter than the bill period, so these sensors cover the stored
  history only.
- **Solar feed-in rate sensor** (#128): AGL reports the feed-in tariff under
  `gstExclusiveRates` (FiT is GST-free) — the parser previously only read
  `gstInclusiveRates`, so the rate never surfaced. New **Solar feed-in rate**
  sensor (AUD/kWh) registers on solar contracts when the plan carries a
  feed-in rate.

### Fixed

- **Generation series now backfills independently of consumption** (#128).
  Previously the fetch window was resolved from the consumption series'
  resume point alone, so an install that *upgraded* into solar support only
  ever received the trailing 7-day rewindow of export history — the older
  ~23 days of the 30-day backfill never arrived. Each series now resolves its
  own chunked fetch range from its own resume point; disjoint ranges skip the
  other series' days (no extra load on AGL's BFF).
- **Zero-export days no longer stall the solar backfill.** A successfully
  fetched day whose feed-in intervals are all zero (cloudy day, or a solar
  system newer than the 30-day backfill floor) now writes a single
  zero-delta marker row so the generation resume point advances; previously
  a full chunk of such days was refetched forever and the period sensors
  never unlocked. Found by Codex review on the beta.2 PR.
- `tests/fixtures/solar_hourly_response.json` replaced with the tester's real
  full-day capture (48 slots, 11 non-zero export slots, mixed
  `normal`/`peak` feedIn types); reconciliation totals are locked in as
  regression tests.

---

## [0.4.0-beta.1] — 2026-07-05

> **Pre-release for community validation.** Solar generation support (#128)
> has not yet been confirmed against a live solar contract, and the
> `"pending"` interval filter (#126) awaits confirmation from an affected
> ToU account. Install via HACS with "Show beta versions" enabled.

### Added

- **Solar generation (feed-in) support** (#128). Contracts that report
  `hasSolar` in `/v3/overview` now also fetch the `ElectricitySolar` Hourly
  endpoint each cycle and write two new statistics series per contract:
  - `haggle:generation_<contract>` — exported kWh (`unit_class="energy"`), an
    Energy-dashboard **"Return to grid"** source
  - `haggle:generation_credit_<contract>` — AUD feed-in credit
  Values come from the response's `feedIn` block (outer `quantity`/`amount`,
  same schema as `consumption` — documented from a real capture provided on
  #128). Two new sensors, **Solar generation** (cumulative kWh) and **Solar
  feed-in credit** (cumulative AUD), register only on solar contracts;
  non-solar installs are unchanged. Backfill, trailing-rewindow self-healing,
  and the earliest-fetched-hour baseline rule all apply to the new series.
  If solar is added to a contract later, the integration detects the
  `hasSolar` flip on the next poll and reloads to add the sensors.

### Fixed

- **Parser now filters `consumption.type = "pending"` intervals (#126).** AGL
  returns `"pending"` (distinct from `"none"`) for 30-min and daily slots where
  the AEMO meter read exists in their system but has not yet been delivered to the
  BFF — confirmed via proxy trace. These slots carry non-zero `quantity`/`amount`
  values that look real but are preliminary estimates; letting them through caused
  phantom readings in the statistics that were never overwritten once the real AEMO
  value arrived (unlike the zero-on-zero placeholder case). Both
  `parse_interval_readings` and `parse_daily_readings` now skip `"pending"` the
  same way they skip `"none"`.

### Changed

- **Platform floor raised to Home Assistant 2026.7.0** (was 2026.6.3); `hacs.json`
  minimum bumped to match. Test harness pinned to
  `pytest-homeassistant-custom-component>=0.13.344,<0.13.345` (which pins
  `homeassistant==2026.7.0` and `pytest==9.0.3`); `ruff>=0.15.20`.
  `pytest` stays at `>=8.0` — `phcc==0.13.344` pins `pytest==9.0.3` exactly, so
  the Dependabot `pytest>=9.1.1` bump (#120) is unsatisfiable alongside phcc and
  is excluded from this rollup.
  `aiohttp` remains at `>=3.13.5` — HA still pins `aiohttp==3.13.5`, so
  Dependabot PR #106 (`aiohttp>=3.14.1`) is left open until HA moves upstream.
- **GitHub Actions rolled forward (all SHA-pinned)**:
  `actions/checkout` v7.0.0, `actions/setup-python` v6.3.0,
  `github/codeql-action` v4.36.3.

---

## [0.3.2] — 2026-06-24 [NEVER RELEASED]

> **Never tagged or published.** The 0.3.2 version bump merged to `main`
> (PR #119) and `manifest.json` briefly read 0.3.2, but no `v0.3.2` tag or
> GitHub Release was ever created — HACS users could never install this
> version. Everything below first shipped in **v0.4.0-beta.1**
> (2026-07-05).

### Fixed

- **Per-tariff cumulative-sum baseline could reset to 0 for a long-absent band
  (#114).** The trailing-rewindow baseline lookup searched only the
  `BACKFILL_DAYS` (30-day) window before the fetch cutoff. A ToU band absent for
  longer than that window but with older stored history resolved to a `0.0`
  baseline; if the band then reappeared inside the 7-day rewindow, its cumulative
  `sum` restarted from zero — a downward step that breaks the per-band
  `TOTAL_INCREASING` monotonicity for that one series. Baseline resolution now
  has a second, reach-back stage: any series with no rows in the normal window is
  looked up again from the start of recorded history, still bounded strictly
  *before* the fetch cutoff (never `get_last_statistics`, which would read a sum
  from inside the rewindow rows about to be rewritten). The cheap windowed lookup
  still resolves the normal and sparse-but-recent case in a single batched call;
  the reach-back fires only for genuinely missing series. The same hardening now
  also covers the aggregate baseline. Regression tests:
  `test_baseline_reaches_back_when_band_absent_from_window`,
  `test_baseline_no_reach_back_when_band_in_window`, and a per-hour partition
  assertion `test_per_tariff_states_partition_aggregate`.

### Changed

- **Platform floor raised to Home Assistant 2026.6.3** (was 2026.5.1);
  `hacs.json` minimum bumped to match, so HACS refuses to install on older HA.
  Test harness pinned to `pytest-homeassistant-custom-component>=0.13.339,<0.13.340`
  (which pins `homeassistant==2026.6.3`), and dev-tooling floor `ruff>=0.15.17`.
  `aiohttp` stays at `>=3.13.5`: HA pins `aiohttp==3.13.5` exactly, so the
  dependabot `aiohttp>=3.14.1` bump (#106) is unsatisfiable until HA moves it
  upstream — left open rather than merged.
- **GitHub Actions rolled forward (all SHA-pinned)**: `actions/checkout` v6.0.3,
  `astral-sh/setup-uv` v8.2.0, `codecov/codecov-action` v7.0.0,
  `github/codeql-action` v4.36.2, and `home-assistant/actions/hassfest`.

### Notes

- **#91 (clear external statistics on uninstall) — resolved as won't-implement,
  retain history.** Deleting the `haggle:*` recorder statistics on uninstall
  would silently and unrecoverably destroy the user's historical Energy-dashboard
  data. Orphaned statistics are harmless and the user can prune them on their own
  terms via **Developer Tools → Statistics**. `async_remove_entry` now documents
  the deliberate omission so it isn't "fixed" later.

---

## [0.3.1] — 2026-06-21

### Fixed

- **Phantom kWh spike in the cumulative sum at every local midnight.** The
  trailing rewindow looked up its cumulative-sum baseline at `fetch_start`
  UTC midnight, but AGL's `period=` query is interpreted in the contract's
  local timezone — the first interval of a day query lands at
  `(fetch_start - 1)T14:00Z` for an AEST account. The baseline therefore folded
  ~10 h of about-to-be-overwritten old sums in, and the new chain re-added
  those hours' deltas, producing a phantom `+N kWh` jump in the recorder `sum`
  column every local-midnight UTC row. The per-hour `state` was always correct,
  but the Energy dashboard plots hourly deltas as `sum[h] - sum[h-1]`, so the
  spike was visible there. `_import_intervals` now resolves the baseline — for
  the aggregate **and** every per-tariff ToU series — at the actual earliest
  fetched-interval hour, which is correct regardless of timezone or DST.
  Confirmed against the live recorder: 8 phantom spikes at `T14:00Z` of
  10–27 kWh, including in the ToU `consumption_normal` series. Regression test:
  `test_baseline_looked_up_at_earliest_fetched_hour`.
- **Recovery for existing installs.** New rows inside the current 7-day
  rewindow are rewritten with correct sums on the next poll. Older rows outside
  the rewindow keep their historical phantom — to clear them, delete the
  `haggle:*` rows from `statistics` / `statistics_short_term` and let the
  30-day backfill rebuild from scratch (same procedure as the v0.2.1 undercount
  recovery).

---

## [0.3.0] — 2026-06-20

**Stable release.** Promotes `0.3.0-beta.1` to stable after a multi-week live
soak. Headline feature: **Time-of-Use (ToU) tariff support** — per-tariff
consumption/cost statistics plus per-band rate sensors, with flat-rate contracts
unchanged. No code change vs `0.3.0-beta.1`; see the `[0.3.0-beta.1]` entry below
for the full breakdown.

> **Time-of-Use caveat.** ToU has not been validated against a real AGL ToU
> account — the maintainer's live contract is flat-rate, and the original
> requester (#82) did not return to test the beta. The flat-rate path is the
> soaked, stable path. On ToU contracts the consumption/cost **split** is driven
> by the documented per-interval `consumption.type` and is expected correct, but
> the per-band **rate sensors** use an unvalidated plan-text heuristic (#90) and
> may read `unavailable`; a sparse-band cumulative-sum edge case is tracked in #114.

Closes #82.

---

## [0.3.0-beta.1] — 2026-05-29

### Added

- **Time-of-Use (ToU) tariff support** (#82). On contracts whose AGL interval
  data is tagged with `peak`/`offpeak`/`shoulder` tariff types, the integration
  now writes a separate consumption + cost statistic per tariff band
  (`haggle:consumption_peak_<contract>`, `…_offpeak_…`, `…_shoulder_…`, plus a
  `…_normal_…`/anytime band so the parts sum back to the aggregate). Each is an
  independent Energy-dashboard source with `unit_class="energy"`.
  - Adds per-tariff unit-rate sensors (peak/off-peak/shoulder, `AUD/kWh`,
    `state_class=MEASUREMENT`), registered only on ToU contracts so flat-rate
    users see no empty sensors.
  - Flat-rate contracts are unchanged — only the existing aggregate
    `haggle:consumption_<contract>` / `cost_<contract>` series are written.
  - **Energy dashboard**: ToU users should add only the per-tariff consumption
    series (not the aggregate as well) to avoid double-counting; flat-rate users
    add only the aggregate.
  - Switching an existing flat-rate contract to a ToU plan: the per-tariff
    statistics appear automatically on the next poll; the integration schedules
    a one-off reload so the new per-tariff rate sensors register.

### Changed

- **Dev-tooling floor bumped**: `pytest-cov>=7.1.0` (was `>=5.0`); the
  lock already had 7.1.0 so no re-resolve needed.
- **Security patch**: `idna` 3.13 → 3.15 (uv.lock) — resolves CVE-2026-45409.
- **GitHub Actions pinned SHAs updated**: `codeql-action` v4.35.4 → v4.36.0,
  `codecov-action` v6.0.0 → v6.0.1, `home-assistant/actions/hassfest`
  SHA updated to `868e6cb4`.

### Fixed

- Corrected stale code comments that named `consumption.values.quantity` (inner,
  DPI-scaled) as the kWh source of truth in `models.py` and `client.py`; the
  metered value is `consumption.quantity` (outer), as the parser already used.

Closes #73, #75, #77, #83, #85.

---

## [0.2.3] — 2026-05-15

### Changed

- **Platform floor bumped to Home Assistant 2026.5.1** (was `2026.5.0`).
  Tracks the `pytest-homeassistant-custom-component` test harness
  (`0.13.330` pins `homeassistant==2026.5.1`); the test fixture and the
  runtime floor stay aligned. `hacs.json:homeassistant` updated to match.
- **Dev-tooling floors bumped**: `ruff>=0.15.13` (was `>=0.15.12`),
  `mypy>=2.1.0` (was `>=2.0.0`). Pipeline runs clean against the existing
  codebase.
- **`uv.lock` regenerated** for the patch bumps above.

Closes #61, #62, #63.

### Repo

- `.gitignore` adds `security/` so locally-staged security review scratch
  doesn't get accidentally committed.

---

## [0.2.2] — 2026-05-15

### Changed

- **Platform floor bumped to Home Assistant 2026.5.0.** Tracks the
  `pytest-homeassistant-custom-component` test harness (`0.13.329` pins
  `homeassistant==2026.5.0`); the test fixture and the runtime floor stay
  aligned. The 13-CVE closure from 2026.4 (`aiohttp==3.13.5`,
  `cryptography>=46.0.6`, `orjson>=3.11.6`) is preserved at-or-above on
  2026.5.0. `hacs.json:homeassistant` updated to match.
- **Runtime dep floor `aiohttp>=3.13.5`** (was `>=3.13.4`). Matches what HA
  2026.4+ already bundles; eliminates a stale floor.
- **Dev-tooling floors bumped**: `ruff>=0.15.12`, `mypy>=2.0.0`,
  `pre-commit>=4.6.0`. No new diagnostics surfaced — ruff and mypy both run
  clean against the existing codebase.
- **CI action SHAs rolled forward**: `astral-sh/setup-uv@v7.6.0 → v8.1.0`,
  `github/codeql-action@v4.35.3 → v4.35.4`. Both pinned to 40-char SHAs.
- **`uv.lock` regenerated** — notable transitive bumps: `urllib3 2.6.3 →
  2.7.0`, `sqlalchemy 2.0.41 → 2.0.49`, `pyopenssl 26.0.0 → 26.1.0`.

Closes #60, #61, #62, #63, #64, #65, #66, #69 (rolled up into one release
so the test harness and runtime floor land together).

---

## [0.2.1] — 2026-05-15

### Fixed

- **Energy meter undercounting (severe).** The parser was reading kWh from
  `consumption.values.quantity` (a DPI/chart-scaled helper), not
  `consumption.quantity` (the real meter read). This undercounted the Energy
  dashboard by 4-73% per day with no consistent ratio. Confirmed against the
  AGL portal "MyUsageData" CSV across 11 mitm captures, 2026-05-12. Cost
  values were already read correctly from `consumption.amount` and are
  unaffected. Anyone running v0.1.0 / v0.2.0-beta.{1,2,3} should wipe the
  `haggle:*` rows from `statistics` / `statistics_short_term` after upgrading
  and let the 30-day backfill rebuild from scratch.
- **AGL placeholder days no longer create phantom zero rows.** On days where
  AEMO hasn't delivered the meter reads yet, AGL returns intervals with a
  non-`none` type but `quantity == 0 && amount == 0`. The parser now drops
  these instead of writing 24 zero-kWh hourly rows that the resume logic
  would never re-check.
- **Trailing rewindow self-heals AGL backfills.** Every poll now re-fetches
  the last `REWINDOW_DAYS` (default 7) so a slot first returned as a
  placeholder is overwritten when AGL has the real read. The cumulative-sum
  baseline for the rewindow is looked up via `statistics_during_period`
  (sum at the hour right before fetch_start UTC midnight), not the latest
  stored sum.

---

## [0.2.0] — 2026-05-05

**Stable release.** Promotes `v0.2.0-beta.3` to stable after a clean 24 h+ live soak.
No code change vs `0.2.0-beta.3`.

Cumulative changes since `v0.1.0` (yanked) — see `[0.2.0-beta.1]`..`[0.2.0-beta.3]`
for the per-beta breakdown:

- Trust-On-First-Use TLS pinning for both AGL hosts.
- 14-finding SAST sweep + supply-chain hardening (SHA-pinned actions, scoped
  permissions, build-provenance attestation).
- Platform floor bumped to Python 3.14.2 / HA 2026.4.4 — closes 13 inherited CVEs.
- DeviceInfo no longer claims AGL Energy authorship.
- Six issue-tail fixes (#34, #35, #37, #38, #49, #50) + monetary state_class
  follow-up (PR #59).
- LICENSE canonicalized so GitHub auto-detects `Apache-2.0`.

---

## [0.2.0-beta.3] — 2026-05-05

### Fixed
- **Clear `state_class_removed` Repairs on `unit_rate` / `supply_charge`.**
  v0.2.0-beta.2 dropped `state_class=MEASUREMENT` from these to fix the
  inverse warning (#49), but that triggered HA's `state_class_removed`
  Repair on installs that had previously recorded stats. Root cause was
  using `device_class=MONETARY` for unit prices in the first place —
  MONETARY is for cumulative amounts, not rates. Drop MONETARY from
  `unit_rate` / `supply_charge` and restore `state_class=MEASUREMENT`;
  HA's price-tracking integrations (Nordpool, Tibber) use the same
  pattern. `bill_projection` keeps MONETARY without `state_class` —
  it's a forecast total, not a rate. Repairs banner clears on the next
  coordinator update.

---

## [0.2.0-beta.2] — 2026-05-04

### Fixed
- **GitHub now detects the license as Apache-2.0.** `LICENSE` was
  byte-for-byte the canonical Apache-2.0 template *except* the appendix
  placeholders had been filled in (`2026 Naanya Biz`) and the closing
  paragraph re-wrapped, which is enough to flip GitHub's `licensee`
  matcher to `NOASSERTION`. Replaced `LICENSE` with the verbatim
  template from https://www.apache.org/licenses/LICENSE-2.0.txt and
  moved the copyright attribution to a sibling `NOTICE` file (Apache-2.0
  § 4(d)). Verify with
  `gh api repos/NaanyaBiz/haggle/license --jq '.license.spdx_id'` →
  `Apache-2.0`. Closes #54.
- **MONETARY sensors no longer log a state-class warning on every poll.**
  HA rejects `state_class=MEASUREMENT` on `device_class=MONETARY`; drop
  the invalid `state_class` from `bill_projection`, `unit_rate`, and
  `supply_charge`. Closes #49.
- **Backfill loop now sleeps between per-day fetches and halts on 429.**
  First-install backfill no longer fires up to 7 GETs in <1 s; on
  rate-limit the loop stops so the next 24 h cycle resumes from the
  gap rather than silently dropping post-429 days. Closes #34.
- **Removing the integration now purges its entity-registry rows.**
  `async_remove_entry` walks the registry and deletes orphans for the
  config entry, preventing `_2`-suffixed re-installs. Closes #50.

### Changed
- **Coordinator overlaps recorder reads.** Both `get_last_statistics`
  lookups (consumption + cost) now run via `asyncio.gather`, halving
  the wall time of the resume-point computation. Closes #35.
- **Code cleanup.** Drop unused `SCAN_INTERVAL_DAILY`,
  `SCAN_INTERVAL_PLAN`, `TOKEN_REFRESH_MARGIN_SECONDS` constants; drop
  the `__all__` re-export block from `agl/client.py`; correct the
  `agl/__init__.py` docstring to reference `agl-api-explorer`. Remove
  defensive `NotImplementedError` catches in the coordinator and the
  dict-fallback branch in `HaggleEnergySensor.native_value` — neither
  path is reachable from production code. Closes #37, #38.

---

## [0.2.0-beta.1] — 2026-05-04

First post-flip beta. Major work since v0.1.0:

- **Trust-On-First-Use TLS pinning** for both AGL hosts (closes AP-1
  from `security/2026-05-02T04-43Z/`).
- **14-finding SAST sweep** addressing AP-2/AP-4/AP-6 chains.
- **Supply-chain hardening**: all GitHub Actions SHA-pinned;
  workflow-level `permissions: read-all`; HACS validation gate
  un-suppressed; release.yml hardened against changelog interpolation.
- **Repo posture files**: `SECURITY.md`, `CODEOWNERS`,
  `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, weekly CodeQL scan,
  build-provenance attestations on release.
- **Platform bump** to Python 3.14.2 / HA 2026.4.4 — closes the 13
  outstanding aiohttp/cryptography/orjson CVEs at the source.
- **Branding correction**: `DeviceInfo.manufacturer` no longer
  claims AGL Energy authorship.

This is the first version intended for HACS submission. Marked beta
until it has soak-time on independent installs.

### Changed
- **Platform floor bumped to Python 3.14.2 + Home Assistant 2026.4.4.**
  HA 2026.4 ships `aiohttp==3.13.5` (closes 9 CVEs in SCA-M01..M04 +
  SCA-L01..L06), `cryptography>=46.0.7` (closes SCA-M05 + SCA-L08), and
  `orjson>=3.11.7` (closes SCA-H02). HA 2026.4 itself requires Python
  3.14.2, so the integration's `requires-python` and CI matrix follow.
  Net effect: 13 of the 21 Dependabot alerts auto-close as `state=fixed`
  on the next scan; the remaining 8 were already dismissed as not-used
  on 2026-05-03. Bumps `hacs.json:homeassistant` to `2026.4.4`, so HACS
  refuses to install on older HA. CHANGELOG previously deferred this to
  v0.2.x; the live install verified clean on 2026-05-03 so we bring it
  forward.
- **`pyproject.toml`** — `requires-python>=3.14.2`, `homeassistant>=2026.4.4`,
  `aiohttp>=3.13.4`, `pytest-homeassistant-custom-component>=0.13.325,<0.13.326`.
  Ruff `target-version = "py314"`; mypy `python_version = "3.14"`.
- **`.github/workflows/ci.yml`** — matrix `python-version: ["3.14"]`.
- **Three `test_config_flow` tests** now patch `async_setup_entry` to a
  no-op stub. pytest-HA 0.13.325 is stricter about socket use during
  `flow.CREATE_ENTRY` teardown; previously the coordinator's first
  refresh leaked through. Patch is harmless — the tests assert
  flow-level state (entry data shape, PKCE secret zeroing), not setup
  behaviour.

### Fixed
- **`DeviceInfo` no longer claims AGL authorship.** `sensor.py` previously
  set `manufacturer="AGL Australia"` and `model="AGL Energy API"`, which
  HA's "Service info" card rendered as `AGL Energy API by AGL Australia`
  — implying the integration was an official AGL product. It is not.
  Updated to `manufacturer="Haggle"` and
  `model="AGL smart-meter (unofficial integration)"`. Added a regression
  test that asserts neither field contains the AGL name. README and
  info.md already carry the "unofficial / not affiliated with AGL"
  disclaimer; this fix brings the in-app HA UI into line with the docs.
- **TOFU SPKI pinning was silently broken on every install.** The first
  attempt (#45) extracted the SPKI from `resp.connection.transport` after
  the response context entered, but aiohttp had already released the
  Connection back to its pool — `resp.connection` was `None` and the
  capture silently degraded to no-pin (verified empty in live `entry.data`
  on 2026-05-03). Replaced with a `HagglePinningConnector` (`TCPConnector`
  subclass) that overrides `_wrap_create_connection` to capture the SPKI
  during the TLS handshake itself, before any response object exists.
  The connector exposes `observed[host]` and an optional
  `on_new_connection(host, spki)` callback for warn-on-mismatch validation.
  New regression tests stand up a real local TLS server with a known cert
  and assert the connector populates `observed` correctly — these would
  have caught the lifecycle bug. The integration owns its own
  `aiohttp.ClientSession(connector=HagglePinningConnector)` rather than
  HA's shared session (HA's shared connector cannot be subclassed); the
  session is closed in `async_unload_entry`.

### Added
- **`SECURITY.md`** at the repo root — disclosure path
  (`security@naanya.biz` and GitHub private security advisories), threat
  model summary including the TOFU pinning behaviour, scope, and
  coordinated-disclosure expectations.
- **`CONTRIBUTING.md`** — dev loop, commit conventions, branch and PR
  workflow, and a pointer to `AGENTS.md` for AGL-specific contribution
  steps.
- **`CODE_OF_CONDUCT.md`** — Contributor Covenant 2.1 with private
  reporting via `security@naanya.biz`.
- **`.github/CODEOWNERS`** — `@naanyabiz` owns everything; auto-routes
  PR review requests once branch protection requires them.
- **`.github/workflows/codeql.yml`** — Python CodeQL scan on every push
  to `main`, every PR, and weekly on Monday. Uses the
  `security-extended,security-and-quality` query packs.
- **Build-provenance attestation in `release.yml`** — every tag-triggered
  GitHub Release now ships a Sigstore-rooted attestation against the
  `custom_components/haggle/` source tree via
  `actions/attest-build-provenance`. Verify with `gh attestation verify`.
- **AGENTS.md "GitHub Issues Workflow" section** documenting when to
  open an issue vs PR, the `Closes #N` convention, and that issues are
  the canonical place for "do this next round" items (closes #22).

### Added (previous)
- **Trust-On-First-Use TLS certificate pinning** for `secure.agl.com.au` and
  `api.platform.agl.com.au`. The SHA-256 SPKI hash of each AGL host's leaf
  certificate is captured during the initial PKCE config flow and persisted
  to the config entry; every subsequent token refresh and BFF request is
  observed and compared. Mismatches surface as a HA persistent notification
  (`haggle_pin_mismatch_<host>`) plus a WARNING log — they do **not** block
  the request, so a legitimate AGL cert rotation cannot brick HACS users.
  Re-pin via the standard Reconfigure flow on the integration card. New
  module `custom_components/haggle/agl/pinning.py`. Closes AP-1 from
  `security/2026-05-02T04-43Z/`.

### Fixed
- **`coordinator.py` uses UTC for the fetch range** instead of the OS local
  date. AGL `dateTime` slots are UTC; `date.today()` on a non-UTC HA host
  could fetch tomorrow's empty data or skip yesterday entirely around
  midnight. (#31)
- **`config_flow._exchange_code` and `_fetch_contracts` use HA's shared
  aiohttp client** (`async_get_clientsession(hass)`) instead of creating a
  throwaway `aiohttp.ClientSession()` per call. Inherits HA's TCP connector
  pool. (#28)
- **`__init__.py::async_setup_entry` uses `async_create_clientsession(hass)`**;
  the manual `session.close()` in `async_unload_entry` is gone — HA owns the
  session lifecycle now. The `session` field on `HaggleRuntimeData` is
  removed since callers no longer need to reach for it. (#29)

### Removed
- **Three never-called `AglClient` methods**: `async_get_servicehub`,
  `async_get_usage_daily`, `async_close`. (#32)
- **`CONF_ACCESS_TOKEN` and `CONF_ACCESS_TOKEN_EXPIRY` constants** from
  `const.py` and the empty-string/zero values that were being written into
  `entry.data` on creation. AGENTS.md already prohibited persisting access
  tokens; the code was a footgun for future contributors. (#26)
- **`beautifulsoup4` runtime dependency**. Zero call sites in
  `custom_components/`; was a dead dep that every HACS installer downloaded for
  no reason. Removed from `manifest.json` and `pyproject.toml` (also drops
  `types-beautifulsoup4` from dev deps and the `soupsieve` / typed-stub
  transitives from `uv.lock`). Resolves SCA noise plus HACS-posture B1/B2
  from `security/2026-05-02T04-43Z/`.

### Security
- **PKCE verifier and challenge are zeroed after a successful exchange**.
  The flow object can persist in memory across multi-step retries; a stale
  one-shot verifier is one less secret to leak. (#27)
- **Note on `aiohttp` CVE coverage**: the 9 CVEs against `aiohttp==3.13.3`
  flagged in the security review (SCA-M01, SCA-M04, SCA-L01..L06) are fixed in
  `aiohttp>=3.13.4`, which Home Assistant bundles starting with `2026.4.0`. HA
  `2026.4.0` also bumps the Python floor to `3.14.2`, so a hard `aiohttp>=3.13.4`
  pin would force a Python platform bump for every HACS user. Deferred to a
  v0.2.x release that promotes the platform floor deliberately. Users on
  HA `2026.4.0+` already receive the patched runtime.
- **Pin all GitHub Actions to commit SHAs** across `ci.yml`, `hacs.yml`,
  `hassfest.yml`, `release.yml`. Closes the supply-chain branch-poisoning vector
  on `hacs/action@main` and `home-assistant/actions/hassfest@master`.
- **Add `permissions: read-all` to `ci.yml`, `hacs.yml`, `hassfest.yml`**.
  `release.yml` retains its job-level `contents: write`.
- **Remove `continue-on-error: true` from the HACS validation step**. The
  underlying validation passes (`All (8) checks passed` confirmed against
  `main`); the suppression flag was hiding real failures from CI.
- **Switch `release.yml` to `body_path:`** instead of interpolating
  `${{ steps.changelog.outputs.body }}` directly into the release body, removing
  the shell-context injection vector.
- **Hash refresh-token before using it as a fallback `unique_id`** in the config
  flow. The HA entity registry is plaintext JSON on disk; previously the first
  16 chars of the live OAuth2 refresh token landed there when contracts were
  unavailable at setup time. Now uses `sha256(refresh_token)[:16]`. (SAST-001)
- **Use the return value of `AglAuth.async_force_refresh`** on the 401-retry
  path in `AglClient._get` instead of reading `_auth._token_set.access_token`
  via private-attribute access. The retry path no longer silently masks auth
  failures. (SAST-002)
- **Redact AGL/Auth0 response bodies from exceptions** that propagate to
  `ConfigEntryAuthFailed` / `UpdateFailed`. Bodies and PII-bearing URLs now go
  to `_LOGGER.debug` only — they no longer surface in HA Persistent
  Notifications or the default `home-assistant.log`. Affects token refresh,
  the `_get` error path, and the config-flow `_fetch_contracts` overview call.
  (SAST-003, SAST-004)
- **Consolidate the `auth0-client` SDK identity blob** to a single
  `AGL_AUTH0_CLIENT` constant in `const.py`. Previously the same JSON shape was
  base64-encoded twice with different field ordering — once in `const.py`,
  once in `agl/client.py` — risking inconsistent headers per call site.
  (SAST-006)
- **Allowlist plan-rate fields** in `parse_plan` instead of forwarding the
  raw API rate dict via `dict(rate)`. Only `kind`, `type`, `title`, `price`
  propagate into `PlanRates.unit_rates` — closes the open-schema vector that
  a MITM AGL response could exploit to inject keys into coordinator state.
  (SAST-007)
- **Bound numeric API values** with a shared `_safe_float()` helper in
  `agl/parser.py` and `coordinator.py`. Non-finite (`inf`, `nan`) and negative
  values clamp to `0.0` with a warning so adversarial AGL responses can no
  longer poison the recorder via `async_add_external_statistics`. (SAST-008)
- **Trigger reauth on persist failure**: if `async_update_entry` raises while
  saving a rotated refresh token, `__init__.py::_persist_refresh_token` now
  calls `entry.async_start_reauth(hass)` immediately instead of silently
  continuing in split-brain state. (SAST-009)

---

## [0.1.0] [YANKED] — 2026-05-02

> **Withdrawn 2026-05-04.** The GitHub Release for `v0.1.0` was deleted from
> https://github.com/NaanyaBiz/haggle/releases. The git tag `v0.1.0`
> (`fb25813`) is preserved for history. Reasons:
>
> - Trust-On-First-Use TLS pinning was silently a no-op — `entry.data` was
>   verified empty on the live install on 2026-05-03 — meaning installs
>   accepted any AGL-presented certificate without comparison. Fixed in
>   v0.2.0-beta.1.
> - `DeviceInfo` rendered as `AGL Energy API by AGL Australia` in HA's
>   Service info card, falsely implying official AGL authorship. Fixed in
>   v0.2.0-beta.1.
> - 13 unpatched CVEs against the bundled `aiohttp` / `cryptography` /
>   `orjson` (all gated on the HA platform floor at the time). Closed by
>   the Python 3.14.2 / HA 2026.4.4 bump in v0.2.0-beta.1.
>
> Anyone running v0.1.0 should reinstall from v0.2.0-beta.1 (HACS users:
> enable "Show beta versions" or wait for v0.2.0 stable).

### Fixed
- **`_fetch_contracts` token-type bug**: config flow was passing the short-lived
  `access_token` to `AglAuth` as a `refresh_token`; Auth0 rejected it, contracts
  fell back to empty, and every API URL became `.../Electricity/?...` (HTTP 404).
  `_fetch_contracts` now makes a direct `aiohttp` GET to `/v3/overview` with a
  `Authorization: Bearer` header — no `AglAuth` involved.
- **HTTP 500 on all Hourly/Daily usage endpoints**: AGL's BFF requires three
  headers (`Accept-Features`, `Client-Device`, `Accept-Language`) and a `scaling`
  query parameter that were missing from `AglClient._default_headers` and the
  usage URL builders. Captured from mitmproxy iOS session 2026-05-01.
- **`consumption_period_kwh` always 0**: `parse_bill_period` hardcoded
  `consumption_kwh=0.0`; now parses `usage.quantity` ("259 kWh" → `259.0`).
- **Consumption statistic invisible in Energy dashboard**: `StatisticMetaData`
  was registered with `unit_class=None`; HA's Energy picker filters on
  `unit_class="energy"`. Fixed — statistic now appears in the grid-consumption
  source dropdown.

### Changed
- **Chunked throttled backfill**: first-install backfill no longer fires 30 API
  calls at startup. `_async_setup` is now a no-op; `_fetch_and_import` fetches
  at most `BACKFILL_CHUNK_DAYS=7` days per 24 h poll cycle, working backwards
  from the most-recently-imported date.
- **Smart endpoint selection**: days inside the current billing period use
  `Current/Hourly`; older days use `Previous/Hourly`. Selection is driven by
  `bill_period.start` returned by the usage-summary endpoint.

### Added
- **Consumption cost sensor** (`consumption_period_cost_aud`): AUD cost for the
  current billing period, sourced from `usage.amount` in the AGL summary response.
- **`AGL_ACCEPT_FEATURES`, `AGL_CLIENT_DEVICE`, `AGL_SCALING`** constants
  (captured from iOS app 8.38.0-531 via mitmproxy).
- **`BACKFILL_CHUNK_DAYS`** constant (default 7) controlling how many days are
  fetched per poll cycle.
- **config_flow.py**: `_fetch_contracts` failure no longer silently creates a
  broken entry with empty contract/account numbers. Now shows a `cannot_connect`
  error on the `select_contract` step so the user can retry.
- **config_flow.py**: INFO log after `_async_create_entry` records account +
  contract numbers.
- **__init__.py**: INFO log at top of `async_setup_entry` records contract
  number. `_persist_refresh_token` wrapped in try/except — ERROR on failure,
  DEBUG (token length only) on success.
- **coordinator.py**: INFO log at start of 30-day backfill (contract + day
  count); INFO at end (interval count, day count, both statistic IDs). INFO
  log on incremental path (date range + interval count).
- **agl/client.py**: Token-refresh log promoted DEBUG → INFO; now includes
  `expires_at` ISO timestamp.
- **info.md / README.md**: Install steps rewritten to document the actual PKCE
  flow (authorize URL → browser login → paste callback URL) instead of the
  stale email+OTP flow.
- **Three new review subagents** under `.claude/agents/`: `code-quality-reviewer`,
  `security-reviewer`, `async-performance-reviewer`. Auto-trigger on edits to
  the relevant areas of `custom_components/haggle/`; complement the existing
  five domain agents.

### Removed
- **`consumption_today` sensor**: AGL data has a 24–48 h AEMO feed lag; this
  sensor was always 0 and only caused confusion.

---

## [0.0.1-dev] — 2026-05-01 (Sprint 1 — not yet formally released)

### Added
- **PKCE config flow** (`config_flow.py`): generates Auth0 authorize URL with
  PKCE S256 challenge; user opens URL in their real browser (handles Akamai
  bot-protection + MFA), pastes callback URL back; integration extracts `code`
  and exchanges for `refresh_token` + `access_token`. Multiple-contract
  households get a contract-selection step.
- **AGL client** (`agl/client.py`): `AglAuth` decodes JWT `exp`, refreshes
  access token ≤2 min before expiry, and persists the rotated `refresh_token`
  via callback. `AglClient` implements all data endpoints: overview, Current
  and Previous hourly intervals, daily series, usage summary, plan/rates.
- **Typed models** (`agl/models.py`): `TokenSet`, `Contract`, `IntervalReading`,
  `DailyReading`, `BillPeriod`, `PlanRates`.
- **Parser** (`agl/parser.py`): JSON → typed dataclasses. Uses
  `consumption.values.quantity` as kWh source-of-truth (not the UI-rounded
  `consumption.quantity`). Filters `type=none` (future/unavailable) intervals.
- **Coordinator statistics import** (`coordinator.py`): On first install,
  backfills 30 days from `/Previous/Hourly`. On each 24 h poll, fetches missing
  days via `get_last_statistics` resume point and imports via
  `async_add_external_statistics`. 30-min intervals aggregated to hourly UTC
  buckets. Statistic IDs: `haggle:consumption_<contract>` (kWh) and
  `haggle:cost_<contract>` (AUD). Running `sum` threads through all rows for
  idempotent re-import.
- **Live sensors** (`sensor.py`): `consumption_period_kwh`,
  `consumption_period_cost_aud`, `bill_projection_aud`, `unit_rate_aud_per_kwh`,
  `supply_charge_aud_per_day`, `latest_cumulative_kwh`.
- **Test suite**: 63 tests — `test_init.py`, `test_config_flow.py`,
  `test_agl_client.py`, `test_parser.py` (22 tests),
  `test_coordinator_statistics.py` (26 tests). JSON fixtures under `tests/fixtures/`.
- **`/pr` slash command** with worktree-aware merge documentation.

### Infrastructure (pre-Sprint 1)
- Initial repo scaffolding: license, README, `.gitignore`, `.gitattributes`.
- Python tooling: `pyproject.toml` with ruff (strict), mypy (strict), pytest;
  `pre-commit` with ruff/mypy/gitleaks/commitlint; devcontainer.
- AI/Claude infrastructure: `.claude/` with hooks, 5 subagents, slash commands;
  `AGENTS.md` (canonical) with `CLAUDE.md` symlink; `scripts/wt` worktree helper.
- CI: hassfest, hacs validation, ruff/mypy/pytest matrix, release workflow on tag.
- HACS metadata: `hacs.json`, `info.md`, placeholder `brand/icon.png`.

### Notes
- Repo remains private until a live install against a real AGL account is verified.
  Flip to public for HACS submission.
