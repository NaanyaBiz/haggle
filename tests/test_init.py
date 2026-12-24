"""Smoke tests for setup / unload roundtrip."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.haggle.const import (
    CONF_ACCOUNT_NUMBER,
    CONF_CONTRACT_NUMBER,
    CONF_LOCAL_TZ,
    CONF_REFRESH_TOKEN,
    DOMAIN,
)
from custom_components.haggle.coordinator import HaggleData

if TYPE_CHECKING:
    import pytest
    from homeassistant.core import HomeAssistant

_ENTRY_DATA = {
    CONF_REFRESH_TOKEN: "v1.testtoken",
    CONF_CONTRACT_NUMBER: "9999999999",
    CONF_ACCOUNT_NUMBER: "1234567890",
}

_COORDINATOR_DATA = HaggleData(
    consumption_period_kwh=200.0,
    consumption_period_cost_aud=45.00,
    bill_projection_aud=90.00,
    unit_rate_aud_per_kwh=0.33792,
    supply_charge_aud_per_day=1.31714,
    latest_cumulative_kwh=200.0,
)


async def test_setup_and_unload(hass: HomeAssistant) -> None:
    """Config entry sets up, registers sensor platform, then unloads cleanly."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=_ENTRY_DATA,
        unique_id="1234567890_9999999999",
    )
    entry.add_to_hass(hass)

    mock_session = MagicMock()
    mock_session.close = AsyncMock()

    with (
        patch(
            "custom_components.haggle.aiohttp.ClientSession",
            return_value=mock_session,
        ),
        patch(
            "custom_components.haggle.agl.client.AglAuth.async_ensure_valid_token",
            new_callable=AsyncMock,
            return_value="access_token",
        ),
        patch(
            "custom_components.haggle.coordinator.HaggleCoordinator._async_setup",
            new_callable=AsyncMock,
        ),
        patch(
            "custom_components.haggle.coordinator.HaggleCoordinator._async_update_data",
            new_callable=AsyncMock,
            return_value=_COORDINATOR_DATA,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert entry.runtime_data is not None
        assert entry.runtime_data.coordinator.last_update_success is True

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        # The integration owns its session (HagglePinningConnector cannot run
        # under HA's shared connector), so unload must close it.
        mock_session.close.assert_called_once()


async def test_failed_first_refresh_closes_the_session(hass: HomeAssistant) -> None:
    """#247: a failed first refresh must not strand the session/connector.

    `entry.runtime_data` is the only handle `async_unload_entry` has, and it
    is assigned AFTER `async_config_entry_first_refresh()`. That call raises
    ConfigEntryNotReady on any transient AGL/network error — a normal
    outcome — and HA then retries setup with backoff, so each attempt used
    to leak another session + connector.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=_ENTRY_DATA,
        unique_id="1234567890_9999999999",
    )
    entry.add_to_hass(hass)

    mock_session = MagicMock()
    mock_session.close = AsyncMock()

    with (
        patch(
            "custom_components.haggle.aiohttp.ClientSession",
            return_value=mock_session,
        ),
        patch(
            "custom_components.haggle.coordinator.HaggleCoordinator._async_setup",
            new_callable=AsyncMock,
        ),
        patch(
            "custom_components.haggle.coordinator.HaggleCoordinator._async_update_data",
            new_callable=AsyncMock,
            side_effect=UpdateFailed("AGL unreachable"),
        ),
    ):
        # Setup fails (ConfigEntryNotReady), but the session must be closed.
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    mock_session.close.assert_awaited_once()


async def test_failed_platform_setup_closes_the_session(
    hass: HomeAssistant,
) -> None:
    """The same leak one step later: if platform setup raises, HA marks the
    entry failed and never calls async_unload_entry, so runtime_data (set by
    then) is still unreachable for cleanup.

    Note the injected failure is an HA-internals one: since 2025.x
    async_forward_entry_setups swallows a platform's own setup failure and
    returns, so this covers the rare infrastructure-raise path rather than
    the common "platform returned False" case.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=_ENTRY_DATA,
        unique_id="1234567890_9999999999",
    )
    entry.add_to_hass(hass)

    mock_session = MagicMock()
    mock_session.close = AsyncMock()

    with (
        patch(
            "custom_components.haggle.aiohttp.ClientSession",
            return_value=mock_session,
        ),
        patch(
            "custom_components.haggle.agl.client.AglAuth.async_ensure_valid_token",
            new_callable=AsyncMock,
            return_value="access_token",
        ),
        patch(
            "custom_components.haggle.coordinator.HaggleCoordinator._async_setup",
            new_callable=AsyncMock,
        ),
        patch(
            "custom_components.haggle.coordinator.HaggleCoordinator._async_update_data",
            new_callable=AsyncMock,
            return_value=_COORDINATOR_DATA,
        ),
        patch.object(
            hass.config_entries,
            "async_forward_entry_setups",
            new_callable=AsyncMock,
            side_effect=RuntimeError("platform boom"),
        ),
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    mock_session.close.assert_awaited_once()


async def test_persist_failure_triggers_reauth(hass: HomeAssistant) -> None:
    """SAST-009: a failed config-entry update must start the reauth flow.

    When Auth0 has rotated the refresh token but our persist call to
    `async_update_entry` fails, in-memory state diverges from disk: the next HA
    restart loads a stale (revoked) token. Surface that immediately rather than
    letting the user discover it on next boot.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=_ENTRY_DATA,
        unique_id="1234567890_9999999999",
    )
    entry.add_to_hass(hass)

    mock_session = MagicMock()
    mock_session.close = AsyncMock()

    with (
        patch(
            "custom_components.haggle.aiohttp.ClientSession",
            return_value=mock_session,
        ),
        patch(
            "custom_components.haggle.agl.client.AglAuth.async_ensure_valid_token",
            new_callable=AsyncMock,
            return_value="access_token",
        ),
        patch(
            "custom_components.haggle.coordinator.HaggleCoordinator._async_setup",
            new_callable=AsyncMock,
        ),
        patch(
            "custom_components.haggle.coordinator.HaggleCoordinator._async_update_data",
            new_callable=AsyncMock,
            return_value=_COORDINATOR_DATA,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        persist = entry.runtime_data.auth._persist

        with (
            patch.object(
                hass.config_entries,
                "async_update_entry",
                side_effect=RuntimeError("storage layer unavailable"),
            ),
            patch.object(entry, "async_start_reauth") as mock_start_reauth,
        ):
            await persist("v1.rotated_new_token")

        mock_start_reauth.assert_called_once_with(hass)


async def test_pin_mismatch_emits_persistent_notification(hass: HomeAssistant) -> None:
    """SPKI mismatch must surface via HA persistent notification, not block the request.

    Closes AP-1: a LAN-MITM serving a different cert post-install is observable
    through this notification path. Match path stays silent.
    """
    from custom_components.haggle.agl.pinning import AGL_AUTH_HOST_NAME
    from custom_components.haggle.const import (
        CONF_PINNED_SPKI_AUTH,
        CONF_PINNED_SPKI_BFF,
    )

    pinned_data = {
        **_ENTRY_DATA,
        CONF_PINNED_SPKI_AUTH: "a" * 64,
        CONF_PINNED_SPKI_BFF: "b" * 64,
    }
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=pinned_data,
        unique_id="1234567890_9999999999",
    )
    entry.add_to_hass(hass)

    mock_session = MagicMock()
    mock_session.close = AsyncMock()

    with (
        patch(
            "custom_components.haggle.aiohttp.ClientSession",
            return_value=mock_session,
        ),
        patch(
            "custom_components.haggle.agl.client.AglAuth.async_ensure_valid_token",
            new_callable=AsyncMock,
            return_value="access_token",
        ),
        patch(
            "custom_components.haggle.coordinator.HaggleCoordinator._async_setup",
            new_callable=AsyncMock,
        ),
        patch(
            "custom_components.haggle.coordinator.HaggleCoordinator._async_update_data",
            new_callable=AsyncMock,
            return_value=_COORDINATOR_DATA,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        pin_check = entry.runtime_data.connector.on_new_connection
        assert pin_check is not None

        # Match: no notification.
        with patch(
            "custom_components.haggle.persistent_notification.async_create"
        ) as mock_notify:
            pin_check(AGL_AUTH_HOST_NAME, "a" * 64)
        mock_notify.assert_not_called()

        # Mismatch: notification fires with deterministic notification_id.
        with patch(
            "custom_components.haggle.persistent_notification.async_create"
        ) as mock_notify:
            pin_check(AGL_AUTH_HOST_NAME, "f" * 64)
        mock_notify.assert_called_once()
        kwargs = mock_notify.call_args.kwargs
        assert kwargs["notification_id"] == f"haggle_pin_mismatch_{AGL_AUTH_HOST_NAME}"
        assert AGL_AUTH_HOST_NAME in kwargs["message"]


async def test_pin_check_with_no_pin_stays_silent(hass: HomeAssistant) -> None:
    """Legacy entries (pre-TOFU, empty stored pins) must not warn on every poll."""
    from custom_components.haggle.agl.pinning import AGL_AUTH_HOST_NAME

    entry = MockConfigEntry(
        domain=DOMAIN,
        data=_ENTRY_DATA,  # no CONF_PINNED_SPKI_* keys
        unique_id="legacy",
    )
    entry.add_to_hass(hass)

    mock_session = MagicMock()
    mock_session.close = AsyncMock()

    with (
        patch(
            "custom_components.haggle.aiohttp.ClientSession",
            return_value=mock_session,
        ),
        patch(
            "custom_components.haggle.agl.client.AglAuth.async_ensure_valid_token",
            new_callable=AsyncMock,
            return_value="access_token",
        ),
        patch(
            "custom_components.haggle.coordinator.HaggleCoordinator._async_setup",
            new_callable=AsyncMock,
        ),
        patch(
            "custom_components.haggle.coordinator.HaggleCoordinator._async_update_data",
            new_callable=AsyncMock,
            return_value=_COORDINATOR_DATA,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        pin_check = entry.runtime_data.connector.on_new_connection
        assert pin_check is not None
        with patch(
            "custom_components.haggle.persistent_notification.async_create"
        ) as mock_notify:
            pin_check(AGL_AUTH_HOST_NAME, "anything")
        mock_notify.assert_not_called()


async def test_async_remove_entry_clears_orphan_entities(
    hass: HomeAssistant, aioclient_mock
) -> None:
    """Removing the integration must purge entity-registry rows for the entry.

    Without this, reinstalling the integration finds a colliding entity_id
    and renames the new sensor with a `_2` suffix, leaving an `unavailable`
    orphan forever.
    """
    from homeassistant.helpers import entity_registry as er

    from custom_components.haggle import async_remove_entry
    from custom_components.haggle.const import AGL_AUTH_HOST

    aioclient_mock.post(f"{AGL_AUTH_HOST}/oauth/revoke", status=200)

    entry = MockConfigEntry(
        domain=DOMAIN,
        data=_ENTRY_DATA,
        unique_id="1234567890_9999999999",
    )
    entry.add_to_hass(hass)

    registry = er.async_get(hass)
    registry.async_get_or_create(
        domain="sensor",
        platform=DOMAIN,
        unique_id=f"{entry.entry_id}_consumption_period_kwh",
        config_entry=entry,
    )
    registry.async_get_or_create(
        domain="sensor",
        platform=DOMAIN,
        unique_id=f"{entry.entry_id}_consumption_period_cost_aud",
        config_entry=entry,
    )
    assert len(er.async_entries_for_config_entry(registry, entry.entry_id)) == 2

    await async_remove_entry(hass, entry)

    assert er.async_entries_for_config_entry(registry, entry.entry_id) == []


async def test_async_remove_entry_clears_only_its_own_repairs_issues(
    hass: HomeAssistant, aioclient_mock
) -> None:
    from homeassistant.helpers import issue_registry as ir

    from custom_components.haggle import async_remove_entry
    from custom_components.haggle.const import AGL_AUTH_HOST

    aioclient_mock.post(f"{AGL_AUTH_HOST}/oauth/revoke", status=200)
    entry = MockConfigEntry(domain=DOMAIN, data=_ENTRY_DATA)
    entry.add_to_hass(hass)
    mine = [f"tariff_bands_legacy_{entry.entry_id}", f"x_{entry.entry_id}_2026"]
    others = [(DOMAIN, "tariff_bands_legacy_other"), ("light", mine[0])]
    for domain, issue_id in [*((DOMAIN, i) for i in mine), *others]:
        ir.async_create_issue(
            hass,
            domain,
            issue_id,
            is_fixable=False,
            is_persistent=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key="tariff_bands_legacy",
        )

    await async_remove_entry(hass, entry)

    assert set(ir.async_get(hass).issues) == set(others)


def test_device_info_does_not_claim_agl_authorship() -> None:
    """HA's Service-info card renders DeviceInfo as `model by manufacturer`.

    This is an unofficial third-party integration, so neither field may
    contain `AGL Australia` or claim AGL as the integration author. AGL
    is the upstream service the integration *talks to*, not the publisher.
    A future contributor restoring `manufacturer="AGL Australia"` or
    `model="AGL Energy API"` would silently re-introduce the v0.1.0 leak.
    """
    from custom_components.haggle.sensor import HaggleEnergySensor

    entry = MockConfigEntry(
        domain=DOMAIN,
        data=_ENTRY_DATA,
        unique_id="1234567890_9999999999",
        title="61 Sample Street SAMPLEVILLE QLD 4000",
    )
    coord = MagicMock()
    desc = MagicMock()
    desc.key = "latest_cumulative_kwh"
    sensor = HaggleEnergySensor(coord, entry, desc)
    info = sensor._attr_device_info
    assert info is not None
    manufacturer = info.get("manufacturer")
    model = info.get("model") or ""

    # Hard-line: we do not claim AGL identity.
    assert manufacturer != "AGL Australia"
    assert "AGL Australia" not in (manufacturer or "")
    assert model != "AGL Energy API"

    # Soft-line: the disclaimer must be visible somewhere in the device card.
    assert manufacturer == "Haggle"
    assert "unofficial" in model.lower()


async def test_remove_entry_revokes_grant(hass: HomeAssistant, aioclient_mock) -> None:
    """Removal POSTs a best-effort /oauth/revoke with client_id + token (CO-11.4)."""
    from custom_components.haggle import async_remove_entry
    from custom_components.haggle.const import AGL_AUTH_HOST, AGL_CLIENT_ID

    aioclient_mock.post(f"{AGL_AUTH_HOST}/oauth/revoke", status=200)
    entry = MockConfigEntry(
        domain=DOMAIN, data=_ENTRY_DATA, unique_id="1234567890_9999999999"
    )
    entry.add_to_hass(hass)
    await async_remove_entry(hass, entry)
    assert aioclient_mock.call_count == 1
    assert aioclient_mock.mock_calls[0][2] == {
        "client_id": AGL_CLIENT_ID,
        "token": _ENTRY_DATA[CONF_REFRESH_TOKEN],
    }


async def test_remove_entry_revoke_failure_swallowed(
    hass: HomeAssistant, aioclient_mock, caplog
) -> None:
    """A dead endpoint must not block removal or leak the token into logs."""
    import aiohttp
    from homeassistant.helpers import entity_registry as er

    from custom_components.haggle import async_remove_entry
    from custom_components.haggle.const import AGL_AUTH_HOST

    aioclient_mock.post(
        f"{AGL_AUTH_HOST}/oauth/revoke", exc=aiohttp.ClientError("boom")
    )
    entry = MockConfigEntry(
        domain=DOMAIN, data=_ENTRY_DATA, unique_id="1234567890_9999999999"
    )
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    registry.async_get_or_create(
        domain="sensor",
        platform=DOMAIN,
        unique_id=f"{entry.entry_id}_consumption_period_kwh",
        config_entry=entry,
    )

    await async_remove_entry(hass, entry)  # must not raise

    assert er.async_entries_for_config_entry(registry, entry.entry_id) == []
    assert _ENTRY_DATA[CONF_REFRESH_TOKEN] not in caplog.text


async def test_remove_entry_no_token_no_call(
    hass: HomeAssistant, aioclient_mock
) -> None:
    """An entry without a stored refresh token makes no network call."""
    from custom_components.haggle import async_remove_entry

    data = {k: v for k, v in _ENTRY_DATA.items() if k != CONF_REFRESH_TOKEN}
    entry = MockConfigEntry(domain=DOMAIN, data=data, unique_id="no-token")
    entry.add_to_hass(hass)
    await async_remove_entry(hass, entry)
    assert aioclient_mock.call_count == 0


async def test_pin_check_log_says_reconfigure_not_reauth(
    hass: HomeAssistant, caplog
) -> None:
    """#275 M7(i): the WARNING on SPKI mismatch must say 'Reconfigure', not 'reauth'.

    Pre-fix the message was '— investigate or reauth'. Reauth was never a
    working remediation for a pin mismatch (the token is still valid; reauth
    only fires when it expires), so the corrected text says 'Reconfigure'.
    """
    import logging

    from custom_components.haggle.agl.pinning import AGL_AUTH_HOST_NAME
    from custom_components.haggle.const import (
        CONF_PINNED_SPKI_AUTH,
        CONF_PINNED_SPKI_BFF,
    )

    pinned_data = {
        **_ENTRY_DATA,
        CONF_PINNED_SPKI_AUTH: "a" * 64,
        CONF_PINNED_SPKI_BFF: "b" * 64,
    }
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=pinned_data,
        unique_id="1234567890_9999999999",
    )
    entry.add_to_hass(hass)

    mock_session = MagicMock()
    mock_session.close = AsyncMock()

    with (
        patch(
            "custom_components.haggle.aiohttp.ClientSession",
            return_value=mock_session,
        ),
        patch(
            "custom_components.haggle.agl.client.AglAuth.async_ensure_valid_token",
            new_callable=AsyncMock,
            return_value="access_token",
        ),
        patch(
            "custom_components.haggle.coordinator.HaggleCoordinator._async_setup",
            new_callable=AsyncMock,
        ),
        patch(
            "custom_components.haggle.coordinator.HaggleCoordinator._async_update_data",
            new_callable=AsyncMock,
            return_value=_COORDINATOR_DATA,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        pin_check = entry.runtime_data.connector.on_new_connection
        assert pin_check is not None

        caplog.set_level(logging.WARNING, logger="custom_components.haggle")
        pin_check(AGL_AUTH_HOST_NAME, "f" * 64)

    warning_lines = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert warning_lines, "Expected at least one WARNING from _check_pin"
    warning_text = " ".join(r.getMessage() for r in warning_lines)
    assert "Reconfigure" in warning_text
    # 'reauth' must not appear — pre-fix it was '— investigate or reauth', which
    # sent users down a broken path (reauth is not a valid fix for a pin mismatch).
    assert "reauth" not in warning_text


async def test_check_pin_reads_stored_pins_live(hass: HomeAssistant) -> None:
    """#275 M7(i): _check_pin compares against LIVE entry.data, not setup locals.

    Reconfigure writes the new pins (and dismisses the notice) BEFORE the
    scheduled reload unloads the running instance. A connection opened in that
    window must compare against the NEW pin, or the notice the user just
    cleared comes straight back. Also pins the guidance text + shared id.
    """
    from custom_components.haggle.agl.pinning import AGL_AUTH_HOST_NAME
    from custom_components.haggle.const import (
        CONF_PINNED_SPKI_AUTH,
        CONF_PINNED_SPKI_BFF,
        PIN_MISMATCH_NOTIFICATION_ID,
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            **_ENTRY_DATA,
            CONF_PINNED_SPKI_AUTH: "a" * 64,
            CONF_PINNED_SPKI_BFF: "b" * 64,
        },
        unique_id="1234567890_9999999999",
    )
    entry.add_to_hass(hass)

    mock_session = MagicMock()
    mock_session.close = AsyncMock()

    with (
        patch(
            "custom_components.haggle.aiohttp.ClientSession",
            return_value=mock_session,
        ),
        patch(
            "custom_components.haggle.agl.client.AglAuth.async_ensure_valid_token",
            new_callable=AsyncMock,
            return_value="access_token",
        ),
        patch(
            "custom_components.haggle.coordinator.HaggleCoordinator._async_setup",
            new_callable=AsyncMock,
        ),
        patch(
            "custom_components.haggle.coordinator.HaggleCoordinator._async_update_data",
            new_callable=AsyncMock,
            return_value=_COORDINATOR_DATA,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        pin_check = entry.runtime_data.connector.on_new_connection
        assert pin_check is not None

        # Matches the CURRENT pin: silent, and must NOT be remembered by the
        # #280 dedupe set — once "a" becomes a mismatch below it is reported.
        with patch(
            "custom_components.haggle.persistent_notification.async_create"
        ) as mock_notify:
            pin_check(AGL_AUTH_HOST_NAME, "a" * 64)
        mock_notify.assert_not_called()

        # Simulate Reconfigure's write landing while this instance still runs.
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_PINNED_SPKI_AUTH: "c" * 64}
        )

        with patch(
            "custom_components.haggle.persistent_notification.async_create"
        ) as mock_notify:
            pin_check(AGL_AUTH_HOST_NAME, "c" * 64)  # the NEW pin: silent
        mock_notify.assert_not_called()

        with patch(
            "custom_components.haggle.persistent_notification.async_create"
        ) as mock_notify:
            pin_check(AGL_AUTH_HOST_NAME, "a" * 64)  # the OLD pin: now a mismatch
        mock_notify.assert_called_once()

    kwargs = mock_notify.call_args.kwargs
    assert kwargs["notification_id"] == PIN_MISMATCH_NOTIFICATION_ID.format(
        host=AGL_AUTH_HOST_NAME
    )
    assert kwargs["notification_id"] == "haggle_pin_mismatch_secure.agl.com.au"
    message = kwargs["message"]
    assert "Reconfigure" in message
    assert "do NOT re-pin" in message
    # Only 12-char prefixes may reach the log; the message carries none.
    assert "a" * 64 not in message
    assert "c" * 64 not in message


# ---------------------------------------------------------------------------
# #292 — _resolve_local_tz and AglClient construction
# ---------------------------------------------------------------------------

_MOCK_SESSION = MagicMock()
_MOCK_SESSION.close = AsyncMock()


def _setup_patches(*, return_data: object = None):
    """Context manager stack for a minimal successful setup."""
    from contextlib import ExitStack

    stack = ExitStack()
    stack.enter_context(
        patch(
            "custom_components.haggle.aiohttp.ClientSession",
            return_value=_MOCK_SESSION,
        )
    )
    stack.enter_context(
        patch(
            "custom_components.haggle.agl.client.AglAuth.async_ensure_valid_token",
            new_callable=AsyncMock,
            return_value="access_token",
        )
    )
    stack.enter_context(
        patch(
            "custom_components.haggle.coordinator.HaggleCoordinator._async_setup",
            new_callable=AsyncMock,
        )
    )
    stack.enter_context(
        patch(
            "custom_components.haggle.coordinator.HaggleCoordinator._async_update_data",
            new_callable=AsyncMock,
            return_value=return_data or _COORDINATOR_DATA,
        )
    )
    return stack


async def test_setup_with_stored_tz_sets_tz_is_contract_true(
    hass: HomeAssistant,
) -> None:
    """Setup with a stored CONF_LOCAL_TZ key gives AglClient tz_is_contract=True.

    Mutation: _resolve_local_tz always returns (tz, False) → tz_is_contract is
    False for address-derived zones; the Sydney-correction is never applied even
    when the zone is known (A3 violated); all SA/QLD slots stay shifted.
    """
    from zoneinfo import ZoneInfo

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={**_ENTRY_DATA, CONF_LOCAL_TZ: "Australia/Adelaide"},
        unique_id="1234567890_9999999999",
        minor_version=2,
    )
    entry.add_to_hass(hass)

    with _setup_patches():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    client = entry.runtime_data.client
    assert isinstance(client.local_tz, ZoneInfo)
    assert client.local_tz.key == "Australia/Adelaide"
    assert client.tz_is_contract is True


async def test_setup_with_empty_tz_falls_back_to_ha_zone(
    hass: HomeAssistant,
) -> None:
    """Setup with CONF_LOCAL_TZ='' gives AglClient tz_is_contract=False.

    Mutation: _resolve_local_tz returns (tz, True) for empty key →
    tz_is_contract is True but the zone is HA-derived; the correction would
    be applied against the wrong zone, shifting all slots by HA offset.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={**_ENTRY_DATA, CONF_LOCAL_TZ: ""},
        unique_id="1234567890_9999999999",
        minor_version=2,
    )
    entry.add_to_hass(hass)

    with _setup_patches():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    client = entry.runtime_data.client
    assert client.tz_is_contract is False


async def test_setup_with_hostile_tz_key_falls_back_logs_warning(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A hand-edited invalid CONF_LOCAL_TZ degrades to HA fallback + 1 WARNING.

    Mutation: _resolve_local_tz re-raises ZoneInfo exceptions → setup aborts
    with a ConfigEntryError on a hand-edited entry; user must use Developer
    Tools to fix it; effectively bricks the integration.
    The key must be bounded in the log — no raw user input > 64 chars.
    """
    hostile_key = "Not/AZone/With/A/Really/Long/Name/" + "x" * 100
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={**_ENTRY_DATA, CONF_LOCAL_TZ: hostile_key},
        unique_id="1234567890_9999999999",
        minor_version=2,
    )
    entry.add_to_hass(hass)

    with _setup_patches():
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    client = entry.runtime_data.client
    assert client.tz_is_contract is False
    # The WARNING must mention the bad key, but only up to 64 chars.
    warnings = [
        r
        for r in caplog.records
        if r.levelname == "WARNING" and "local_tz" in r.message
    ]
    assert warnings, "Expected a WARNING about the invalid local_tz key"
    # Raw hostile key must not appear beyond the 64-char bound.
    assert hostile_key not in warnings[0].message


async def test_pin_mismatch_is_reported_once_per_distinct_certificate(
    hass: HomeAssistant, caplog
) -> None:
    """#280: the same mismatching fingerprint is reported once per setup.

    The connector opens a new TLS connection per poll, so a single AGL
    rotation used to log a WARNING (and re-create the notice) on every
    connection until the user re-pinned. Now: one WARNING + one notice per
    distinct (host, fingerprint); a different fingerprint, or the other
    host, is still reported; a reload resets the memory.
    """
    import logging

    from custom_components.haggle.agl.pinning import (
        AGL_AUTH_HOST_NAME,
        AGL_BFF_HOST_NAME,
    )
    from custom_components.haggle.const import (
        CONF_PINNED_SPKI_AUTH,
        CONF_PINNED_SPKI_BFF,
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            **_ENTRY_DATA,
            CONF_PINNED_SPKI_AUTH: "a" * 64,
            CONF_PINNED_SPKI_BFF: "b" * 64,
        },
        unique_id="1234567890_9999999999",
    )
    entry.add_to_hass(hass)

    mock_session = MagicMock()
    mock_session.close = AsyncMock()

    with (
        patch(
            "custom_components.haggle.aiohttp.ClientSession",
            return_value=mock_session,
        ),
        patch(
            "custom_components.haggle.agl.client.AglAuth.async_ensure_valid_token",
            new_callable=AsyncMock,
            return_value="access_token",
        ),
        patch(
            "custom_components.haggle.coordinator.HaggleCoordinator._async_setup",
            new_callable=AsyncMock,
        ),
        patch(
            "custom_components.haggle.coordinator.HaggleCoordinator._async_update_data",
            new_callable=AsyncMock,
            return_value=_COORDINATOR_DATA,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        pin_check = entry.runtime_data.connector.on_new_connection
        assert pin_check is not None
        caplog.set_level(logging.WARNING, logger="custom_components.haggle")

        def warnings() -> int:
            return sum(
                1
                for r in caplog.records
                if r.levelno == logging.WARNING and "SPKI mismatch" in r.getMessage()
            )

        with patch(
            "custom_components.haggle.persistent_notification.async_create"
        ) as mock_notify:
            pin_check(AGL_AUTH_HOST_NAME, "f" * 64)
            pin_check(AGL_AUTH_HOST_NAME, "f" * 64)
            pin_check(AGL_AUTH_HOST_NAME, "f" * 64)
        assert mock_notify.call_count == 1
        assert warnings() == 1

        # A different certificate on the same host is a new event.
        with patch(
            "custom_components.haggle.persistent_notification.async_create"
        ) as mock_notify:
            pin_check(AGL_AUTH_HOST_NAME, "e" * 64)
        assert mock_notify.call_count == 1
        assert warnings() == 2

        # The other host is tracked separately.
        with patch(
            "custom_components.haggle.persistent_notification.async_create"
        ) as mock_notify:
            pin_check(AGL_BFF_HOST_NAME, "f" * 64)
            pin_check(AGL_BFF_HOST_NAME, "f" * 64)
        assert mock_notify.call_count == 1
        assert warnings() == 3

        # A reload resets the memory (the set is closure-local to the setup):
        # the same fingerprint is reported again, once.
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        pin_check = entry.runtime_data.connector.on_new_connection
        assert pin_check is not None
        with patch(
            "custom_components.haggle.persistent_notification.async_create"
        ) as mock_notify:
            pin_check(AGL_AUTH_HOST_NAME, "f" * 64)
            pin_check(AGL_AUTH_HOST_NAME, "f" * 64)
        assert mock_notify.call_count == 1, "reload must reset the dedupe memory"
        assert warnings() == 4


async def test_contract_zone_is_resolved_off_the_event_loop(
    hass: HomeAssistant,
) -> None:
    """ZoneInfo(key) reads a tzdata file on a cache miss; setup runs the
    resolver in the executor and pre-warms AGL's conversion zone there too.

    Mutation: call _resolve_local_tz inline / drop the pre-warm → the
    resolver runs on the loop thread (HA's blocking-call detector flags it
    on tzdata-package hosts) and the parser's first parse loads
    Australia/Sydney on the loop.
    """
    import threading

    from custom_components import haggle as haggle_init

    seen: dict[str, int] = {}
    real_resolve = haggle_init._resolve_local_tz

    def _spy(entry: MockConfigEntry) -> tuple[object, bool]:
        seen["ident"] = threading.get_ident()
        return real_resolve(entry)

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={**_ENTRY_DATA, CONF_LOCAL_TZ: "Australia/Adelaide"},
        unique_id="1234567890_9999999999",
        minor_version=2,
    )
    entry.add_to_hass(hass)

    with (
        _setup_patches(),
        # A plain function, not a Mock: the test harness runs Mock targets
        # inline instead of in the executor.
        patch("custom_components.haggle._resolve_local_tz", new=_spy),
        patch(
            "custom_components.haggle.dt_util.async_get_time_zone",
            new_callable=AsyncMock,
            return_value=None,
        ) as mock_prewarm,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert seen["ident"] != hass.loop_thread_id, "resolver ran on the event loop"
    mock_prewarm.assert_awaited_once_with("Australia/Sydney")
    assert entry.runtime_data.client.local_tz.key == "Australia/Adelaide"


async def test_migration_derives_zone_off_the_event_loop(
    hass: HomeAssistant,
) -> None:
    """The 1.1 → 1.2 migration's tz_for_address (ZoneInfo inside) runs in the
    executor. Mutation: call it inline → runs on the loop thread."""
    import threading

    from custom_components.haggle.agl.parser import tz_for_address

    seen: dict[str, int] = {}

    def _spy(address: str) -> object:
        seen["ident"] = threading.get_ident()
        return tz_for_address(address)

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="1 Sample Street SUBURB SA 5000",
        data=_ENTRY_DATA,
        unique_id="1234567890_9999999999",
        version=1,
        minor_version=1,
    )
    entry.add_to_hass(hass)
    with (
        patch("custom_components.haggle.tz_for_address", new=_spy),
        patch(
            "custom_components.haggle.async_setup_entry",
            new_callable=AsyncMock,
            return_value=True,
        ),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert seen["ident"] != hass.loop_thread_id, "tz_for_address ran on the loop"
    assert entry.data[CONF_LOCAL_TZ] == "Australia/Adelaide"
