"""Smoke tests against a real Home Assistant core and recorder.

The decision logic is covered by test_logic.py without Home Assistant. These
check what that cannot: that every recorder, registry and flow API the
integration imports still exists in the installed core, and that the entry
sets up, shows its options and unloads. They run in CI against stable and beta
Home Assistant, which is what warns before a release breaks the integration.
"""

from __future__ import annotations

from datetime import timedelta
from functools import partial
import time

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.components.recorder.statistics import async_import_statistics, get_metadata
from pytest_homeassistant.components.recorder.common import async_wait_recording_done
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.recorder import get_instance
import homeassistant.util.dt as dt_util

from custom_components.statistics_curator import DOMAIN, REUSED_ISSUE_PREFIX, STORAGE_KEY


async def test_config_flow_confirms_then_creates_the_entry(
    recorder_mock, hass: HomeAssistant
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    (entry,) = hass.config_entries.async_entries(DOMAIN)
    assert entry.state is ConfigEntryState.LOADED


async def test_entry_loads_registers_the_service_and_unloads(
    recorder_mock, hass: HomeAssistant
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, title="Statistics Curator")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert hass.services.has_service(DOMAIN, "curate")

    # A pass over a recorder with nothing to settle exercises validate_statistics
    # and get_metadata for real.
    await hass.services.async_call(DOMAIN, "curate", {}, blocking=True)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert not hass.services.has_service(DOMAIN, "curate")


async def test_options_flow_shows_the_policy_form(
    recorder_mock, hass: HomeAssistant
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, title="Statistics Curator")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"


SLEEP_SCORE = "sensor.sleep_score"
UID = "00:24:e4:f1:9f:66_sleep_score"


def _flagged_record(platform: str) -> dict:
    return {
        "domain": "sensor",
        "platform": platform,
        "unique_id": UID,
        "device_id": None,
        "removed_at": time.time(),
        "id_reused": True,
    }


async def _load_with_flagged_record(
    recorder_mock, hass: HomeAssistant, hass_storage, old_platform_configured: bool
) -> None:
    """An entity renamed from openwithings to openthings, flagged by v1.1.2."""
    er.async_get(hass).async_get_or_create(
        "sensor", "openthings", UID, suggested_object_id="sleep_score"
    )
    if old_platform_configured:
        MockConfigEntry(domain="openwithings").add_to_hass(hass)
    async_import_statistics(
        hass,
        {
            "source": "recorder",
            "statistic_id": SLEEP_SCORE,
            "name": None,
            "unit_of_measurement": "%",
            "has_sum": False,
            "mean_type": StatisticMeanType.ARITHMETIC,
            "unit_class": None,
        },
        [
            {
                "start": dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
                - timedelta(hours=2),
                "mean": 80.0,
                "min": 70.0,
                "max": 90.0,
            }
        ],
    )
    await async_wait_recording_done(hass)
    ir.async_create_issue(
        hass,
        DOMAIN,
        REUSED_ISSUE_PREFIX + SLEEP_SCORE,
        is_fixable=True,
        is_persistent=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="id_reused",
        translation_placeholders={
            "statistic_id": SLEEP_SCORE,
            "platform": "openwithings",
            "unique_id": UID,
        },
    )
    hass_storage[STORAGE_KEY] = {
        "version": 1,
        "data": {SLEEP_SCORE: _flagged_record("openwithings")},
    }
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, title="Statistics Curator")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_reuse_flag_from_an_integration_rename_is_healed_on_load(
    recorder_mock, hass: HomeAssistant, hass_storage
) -> None:
    await _load_with_flagged_record(recorder_mock, hass, hass_storage, False)

    assert ir.async_get(hass).async_get_issue(DOMAIN, REUSED_ISSUE_PREFIX + SLEEP_SCORE) is None
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    assert SLEEP_SCORE not in entry.runtime_data.removed
    # Only the memory goes: the history is untouched.
    metas = await get_instance(hass).async_add_executor_job(
        partial(get_metadata, hass, statistic_ids={SLEEP_SCORE})
    )
    assert SLEEP_SCORE in metas


async def test_reuse_flag_stays_while_the_old_platform_is_still_configured(
    recorder_mock, hass: HomeAssistant, hass_storage
) -> None:
    await _load_with_flagged_record(recorder_mock, hass, hass_storage, True)

    assert ir.async_get(hass).async_get_issue(DOMAIN, REUSED_ISSUE_PREFIX + SLEEP_SCORE)
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    assert entry.runtime_data.removed[SLEEP_SCORE]["id_reused"] is True
