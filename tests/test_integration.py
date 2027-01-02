"""End-to-end tests on a real Home Assistant instance (pytest-homeassistant).

The rest of the suite drives the coordinator against a MagicMock hass. These
tests set the integration up the way Home Assistant does — config entry,
platforms, entity and device registries, services — to cover what a mock
cannot: entity ids, translations, setup/unload and reloads.
"""
from __future__ import annotations

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_mock_service, mock_restore_cache

from homeassistant.core import HomeAssistant, State, SupportsResponse
from homeassistant.helpers import entity_registry as er

from custom_components.homeshift.const import (
    CONF_CALENDAR_ENTITY,
    CONF_DAILY_COVER_ITEMS,
    CONF_HOLIDAY_CALENDAR,
    DOMAIN,
)

WORK_CALENDAR = "calendar.travail"
HOLIDAY_CALENDAR = "calendar.jours_feries"
COVER_ITEMS = [{"cover": "cover.salon", "window_sensor": "", "my_button": ""}]

# The entity ids dashboards, automations and the HomeShift card rely on.
EXPECTED_ENTITY_IDS = {
    "select.homeshift_day_mode",
    "select.homeshift_thermostat_mode",
    "number.homeshift_override_duration",
    "number.homeshift_early_switch",
    "sensor.homeshift_next_mode",
    "sensor.homeshift_next_mode_at",
    "sensor.homeshift_cover_open_time",
    "sensor.homeshift_cover_close_time",
    "binary_sensor.homeshift_covers_left_open",
}


def make_entry(data: dict | None = None, options: dict | None = None, version: int = 5) -> MockConfigEntry:
    """Return a HomeShift config entry wired to the two test calendars."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="HomeShift",
        version=version,
        data={CONF_CALENDAR_ENTITY: WORK_CALENDAR, CONF_HOLIDAY_CALENDAR: HOLIDAY_CALENDAR, **(data or {})},
        options=options or {},
    )


async def setup_entry(hass: HomeAssistant, entry: MockConfigEntry, *, calendar_state: str = "off") -> None:
    """Add the entry, create the calendars it reads, and set it up."""
    hass.states.async_set(WORK_CALENDAR, calendar_state)
    hass.states.async_set(HOLIDAY_CALENDAR, "off")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def homeshift_entity_ids(hass: HomeAssistant, entry: MockConfigEntry) -> set[str]:
    """Return the entity ids registered for the entry."""
    return {e.entity_id for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)}


@pytest.mark.parametrize("language", ["en", "fr"])
async def test_entity_ids_do_not_depend_on_the_language(hass: HomeAssistant, language: str) -> None:
    """A French install gets the same entity ids as an English one (audit A1).

    Names come from the translations, so Home Assistant would otherwise
    derive select.homeshift_mode_jour on a French instance.
    """
    hass.config.language = language
    entry = make_entry(options={CONF_DAILY_COVER_ITEMS: COVER_ITEMS})

    await setup_entry(hass, entry)

    assert EXPECTED_ENTITY_IDS <= homeshift_entity_ids(hass, entry)


async def test_names_follow_the_instance_language(hass: HomeAssistant) -> None:
    hass.config.language = "fr"
    entry = make_entry()

    await setup_entry(hass, entry)

    state = hass.states.get("select.homeshift_day_mode")
    assert state.attributes["friendly_name"] == "HomeShift Mode Jour"
    # The mode itself depends on the day (work day, weekend); what this test
    # checks is that it is shown with the French display names.
    assert state.state in {"Maison", "Travail", "Télétravail", "Absence"}


async def test_unconfigured_features_leave_no_stale_entity(hass: HomeAssistant) -> None:
    """Removing the covers from the options removes their entities (audit A5)."""
    entry = make_entry(
        options={
            CONF_DAILY_COVER_ITEMS: COVER_ITEMS,
            "cover_entities": ["cover.sud"],
            "cover_temp_sensor": "sensor.exterieur",
        }
    )
    await setup_entry(hass, entry)
    ids = homeshift_entity_ids(hass, entry)
    assert "sensor.homeshift_cover_open_time" in ids
    assert "binary_sensor.homeshift_cover_heat_active" in ids

    hass.config_entries.async_update_entry(entry, options={})
    await hass.async_block_till_done()

    ids = homeshift_entity_ids(hass, entry)
    assert "sensor.homeshift_cover_open_time" not in ids
    assert "sensor.homeshift_cover_close_time" not in ids
    assert "binary_sensor.homeshift_covers_left_open" not in ids
    assert "binary_sensor.homeshift_cover_heat_active" not in ids
    assert "select.homeshift_day_mode" in ids


async def test_removing_the_entry_deletes_its_stores(hass: HomeAssistant, hass_storage: dict) -> None:
    """No orphan .storage files once the integration is deleted (audit A4)."""
    entry = make_entry(options={CONF_DAILY_COVER_ITEMS: COVER_ITEMS})
    await setup_entry(hass, entry)
    await hass.services.async_call(
        "select", "select_option", {"entity_id": "select.homeshift_day_mode", "option": "Away"}, blocking=True
    )
    await hass.async_block_till_done()
    keys = [key for key in hass_storage if entry.entry_id in key]
    assert keys, "the coordinator should have persisted its state"

    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert not [key for key in hass_storage if entry.entry_id in key]


async def test_diagnostics_report_the_configuration_and_the_state(hass: HomeAssistant) -> None:
    from custom_components.homeshift.diagnostics import async_get_config_entry_diagnostics

    entry = make_entry(options={CONF_DAILY_COVER_ITEMS: COVER_ITEMS})
    await setup_entry(hass, entry)

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    assert diagnostics["entry"]["version"] == 5
    assert diagnostics["entry"]["options"][CONF_DAILY_COVER_ITEMS] == COVER_ITEMS
    assert diagnostics["coordinator"]["data"]["day_mode_key"] in {"home", "work", "remote", "away"}
    assert "cover_open_time" in diagnostics["covers"]


async def test_entities_belong_to_one_service_device(hass: HomeAssistant) -> None:
    from homeassistant.helpers import device_registry as dr

    entry = make_entry()
    await setup_entry(hass, entry)

    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert len(devices) == 1
    assert devices[0].entry_type is dr.DeviceEntryType.SERVICE
    assert devices[0].name == "HomeShift"


# ---------------------------------------------------------------------------
# Setup, unload and reload
# ---------------------------------------------------------------------------


async def test_setup_and_unload(hass: HomeAssistant) -> None:
    from homeassistant.config_entries import ConfigEntryState
    from homeassistant.const import STATE_UNAVAILABLE

    entry = make_entry(options={CONF_DAILY_COVER_ITEMS: COVER_ITEMS})
    await setup_entry(hass, entry)

    assert entry.state is ConfigEntryState.LOADED
    coordinator = entry.runtime_data
    assert hass.services.has_service(DOMAIN, "sync_calendar")
    assert hass.services.has_service(DOMAIN, "refresh_schedulers")

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED
    # The services stay registered (async_setup); a call is refused, see below.
    assert hass.services.has_service(DOMAIN, "sync_calendar")
    assert hass.states.get("select.homeshift_day_mode").state == STATE_UNAVAILABLE
    # No timer of the unloaded coordinator may fire later.
    assert coordinator._cancel_next_mode_timer is None
    assert coordinator._cancel_cover_open_timer is None
    assert coordinator._cancel_cover_close_timer is None


async def test_saving_options_reloads_the_entry(hass: HomeAssistant) -> None:
    from custom_components.homeshift.const import CONF_DAY_MODE_MAP

    entry = make_entry()
    await setup_entry(hass, entry)
    first = entry.runtime_data

    hass.config_entries.async_update_entry(
        entry, options={CONF_DAY_MODE_MAP: "home:House, work:Office, remote:Remote, away:Away"}
    )
    await hass.async_block_till_done()

    second = entry.runtime_data
    assert second is not first
    assert "Office" in hass.states.get("select.homeshift_day_mode").attributes["options"]


async def test_a_failing_first_refresh_leaves_no_timer_behind(hass: HomeAssistant) -> None:
    """ConfigEntryNotReady: the coordinator HA gives up on must not keep timers (audit P2)."""
    from unittest.mock import patch

    from homeassistant.config_entries import ConfigEntryState

    from custom_components.homeshift.coordinator import HomeShiftCoordinator

    built: list[HomeShiftCoordinator] = []
    original = HomeShiftCoordinator._schedule_cover_timers

    def _spy(self):
        built.append(self)
        original(self)

    entry = make_entry(options={CONF_DAILY_COVER_ITEMS: COVER_ITEMS})
    with (
        patch.object(HomeShiftCoordinator, "_schedule_cover_timers", _spy),
        patch(
            "custom_components.homeshift.cover_manager.CoverManager.async_check_heat_protection",
            side_effect=RuntimeError("boom"),
        ),
    ):
        hass.states.async_set(WORK_CALENDAR, "off")
        hass.states.async_set(HOLIDAY_CALENDAR, "off")
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert built, "the first refresh should have armed the cover timers"
    for coordinator in built:
        assert coordinator._cancel_cover_open_timer is None
        assert coordinator._cancel_cover_close_timer is None
        assert coordinator._cancel_next_mode_timer is None


# ---------------------------------------------------------------------------
# Calendar outage (audit B2)
# ---------------------------------------------------------------------------


async def test_an_unavailable_calendar_keeps_the_mode(hass: HomeAssistant, freezer) -> None:
    """Remote day, then the calendar drops out: the mode stays on Remote."""
    freezer.move_to("2026-03-03 18:00:00+00:00")  # Tuesday, 10:00 in the test time zone
    entry = make_entry()
    hass.states.async_set(
        WORK_CALENDAR,
        "on",
        {"message": "Remote", "start_time": "2026-03-03 00:00:00", "end_time": "2026-03-04 00:00:00"},
    )
    hass.states.async_set(HOLIDAY_CALENDAR, "off")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("select.homeshift_day_mode").state == "Remote"

    hass.states.async_set(WORK_CALENDAR, "unavailable")
    await hass.services.async_call(DOMAIN, "sync_calendar", blocking=True)
    await hass.async_block_till_done()

    assert hass.states.get("select.homeshift_day_mode").state == "Remote"

    hass.states.async_set(WORK_CALENDAR, "off")
    await hass.services.async_call(DOMAIN, "sync_calendar", blocking=True)
    await hass.async_block_till_done()

    assert hass.states.get("select.homeshift_day_mode").state == "Work"


# ---------------------------------------------------------------------------
# Schedulers configured on a French instance (audit B1)
# ---------------------------------------------------------------------------


async def test_french_setup_then_schedules_drive_the_schedulers(hass: HomeAssistant, freezer) -> None:
    """The two-step setup (calendars, day mode), then the schedules from Configure.

    The schedules are stored by mode key, so a French instance running on
    Maison/Travail turns the work-day schedule on.
    """
    from homeassistant.data_entry_flow import FlowResultType
    from pytest_homeassistant.common import async_mock_service

    freezer.move_to("2026-03-03 18:00:00+00:00")  # Tuesday: a work day
    hass.config.language = "fr"
    hass.states.async_set(WORK_CALENDAR, "off")
    hass.states.async_set(HOLIDAY_CALENDAR, "off")
    hass.states.async_set("switch.schedule_bureau", "off")
    hass.states.async_set("switch.schedule_maison", "on")
    turn_on = async_mock_service(hass, "switch", "turn_on")
    turn_off = async_mock_service(hass, "switch", "turn_off")

    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert flow["step_id"] == "calendars"
    flow = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_CALENDAR_ENTITY: WORK_CALENDAR, CONF_HOLIDAY_CALENDAR: HOLIDAY_CALENDAR}
    )
    assert flow["step_id"] == "mapping"
    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {"defaults_section": {}, "keywords_section": {}})
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]

    options = hass.config_entries.options
    flow = await options.async_init(entry.entry_id)
    flow = await options.async_configure(flow["flow_id"], {"next_step_id": "mode_switches"})
    sections = [str(marker) for marker in flow["data_schema"].schema]
    assert sections == ["mode_home", "mode_work", "mode_remote", "mode_away"]
    assert flow["description_placeholders"]["name_work"] == "Travail"
    flow = await options.async_configure(
        flow["flow_id"],
        {
            "mode_home": {"schedulers_home": ["switch.schedule_maison"]},
            "mode_work": {"schedulers_work": ["switch.schedule_bureau"]},
            "mode_remote": {},
            "mode_away": {},
        },
    )
    assert flow["menu_options"][0] == "finalize"
    flow = await options.async_configure(flow["flow_id"], {"next_step_id": "finalize"})
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    assert flow["data"]["schedulers_per_mode"]["work"] == ["switch.schedule_bureau"]
    await hass.async_block_till_done()
    await hass.services.async_call(DOMAIN, "refresh_schedulers", blocking=True)
    await hass.async_block_till_done()

    assert hass.states.get("select.homeshift_day_mode").state == "Travail"
    turned_on = [entity for call in turn_on for entity in call.data["entity_id"]]
    turned_off = [entity for call in turn_off for entity in call.data["entity_id"]]
    assert "switch.schedule_bureau" in turned_on
    assert "switch.schedule_maison" in turned_off
    assert "switch.schedule_bureau" not in turned_off


async def test_ha_chauffage_follows_the_day_mode_and_the_thermostat_mode(hass: HomeAssistant, freezer) -> None:
    """The ha-chauffage table from Configure, then the thermostat mode drives ha-chauffage.

    ha-chauffage is stood in for by its services and the Control switch it
    registers per thermostat.
    """
    from homeassistant.core import SupportsResponse
    from homeassistant.data_entry_flow import FlowResultType
    from homeassistant.helpers import entity_registry as er
    from pytest_homeassistant.common import async_mock_service

    freezer.move_to("2026-03-03 18:00:00+00:00")  # Tuesday: a work day
    hass.config.language = "fr"
    activated: list[str] = []

    async def get_schedules(_call):
        return {
            "schedules": [{"id": "travail_hiver", "name": "Travail hiver"}, {"id": "travail_ete", "name": "Travail été"}],
            "active_schedule": activated[-1] if activated else "normal",
            "rules_choice": None,
            "default_schedule": None,
        }

    async def activate_schedule(call):
        activated.append(call.data["schedule"])

    hass.services.async_register("chauffage", "get_schedules", get_schedules, supports_response=SupportsResponse.ONLY)
    hass.services.async_register("chauffage", "activate_schedule", activate_schedule)
    control = er.async_get(hass).async_get_or_create(
        "switch", "chauffage", "chauffage_entry_climate.salon_control", suggested_object_id="salon_pilotage"
    )
    hass.states.async_set(control.entity_id, "on")
    hass.states.async_set("climate.salon", "heat", {"hvac_modes": ["off", "heat", "cool"]})
    turn_on = async_mock_service(hass, "switch", "turn_on")
    turn_off = async_mock_service(hass, "switch", "turn_off")
    set_hvac = async_mock_service(hass, "climate", "set_hvac_mode")

    entry = make_entry()
    await setup_entry(hass, entry)
    options = hass.config_entries.options
    flow = await options.async_init(entry.entry_id)
    flow = await options.async_configure(flow["flow_id"], {"next_step_id": "schedulers"})
    assert flow["description_placeholders"]["status"] == "ha-chauffage trouvé."
    flow = await options.async_configure(
        flow["flow_id"],
        {
            "mode_home": {},
            "mode_work": {"work_heating": "travail_hiver", "work_cooling": "travail_ete"},
            "mode_remote": {},
            "mode_away": {},
        },
    )
    flow = await options.async_configure(flow["flow_id"], {"next_step_id": "finalize"})
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert hass.states.get("select.homeshift_day_mode").state == "Travail"

    await hass.services.async_call(
        "select", "select_option",
        {"entity_id": "select.homeshift_thermostat_mode", "option": "Climatisation"}, blocking=True,
    )
    await hass.async_block_till_done()
    assert activated == ["travail_ete"]

    await hass.services.async_call(
        "select", "select_option",
        {"entity_id": "select.homeshift_thermostat_mode", "option": "Eteint"}, blocking=True,
    )
    await hass.async_block_till_done()
    assert [call.data["entity_id"] for call in turn_off] == [[control.entity_id]]
    assert [(call.data["entity_id"], call.data["hvac_mode"]) for call in set_hvac] == [("climate.salon", "off")]

    hass.states.async_set(control.entity_id, "off")
    await hass.services.async_call(
        "select", "select_option",
        {"entity_id": "select.homeshift_thermostat_mode", "option": "Chauffage"}, blocking=True,
    )
    await hass.async_block_till_done()
    assert activated == ["travail_ete", "travail_hiver"]
    assert [call.data["entity_id"] for call in turn_on] == [[control.entity_id]]


def changed_marks(flow) -> set[str]:
    """Return the menu entries the flow marks as changed and not saved yet."""
    placeholders = flow["description_placeholders"]
    return {key for key, value in placeholders.items() if key.startswith("changed_") and value}


async def test_options_menu_marks_the_unsaved_sections(hass: HomeAssistant, freezer) -> None:
    """Sectioned input goes through the real flow manager, and the menu marks
    the entries whose section was changed."""
    from homeassistant.data_entry_flow import FlowResultType

    freezer.move_to("2026-03-03 18:00:00+00:00")
    hass.config.language = "fr"
    entry = make_entry(data={CONF_DAILY_COVER_ITEMS: COVER_ITEMS})
    await setup_entry(hass, entry)
    options = hass.config_entries.options

    flow = await options.async_init(entry.entry_id)
    assert flow["step_id"] == "menu"
    assert not changed_marks(flow)
    assert flow["description_placeholders"]["cover_count"] == "1"

    # Pages submitted untouched, on an entry that never stored their values,
    # write the form defaults: no change to report.
    for step, untouched in (
        (
            "mapping",
            {
                "defaults_section": {},
                "keywords_section": {"event_keywords_home": "Vacances", "event_keywords_remote": "Télétravail"},
            },
        ),
        ("names", {"day_modes_section": {}, "thermostat_section": {}}),
        ("mode_switches", {"mode_home": {}, "mode_work": {}, "mode_remote": {}, "mode_away": {}}),
        ("schedulers", {}),
    ):
        flow = await options.async_configure(flow["flow_id"], {"next_step_id": step})
        flow = await options.async_configure(flow["flow_id"], untouched)
    assert not changed_marks(flow)
    flow = await options.async_configure(flow["flow_id"], {"next_step_id": "covers_menu"})
    flow = await options.async_configure(flow["flow_id"], {"next_step_id": "covers"})
    flow = await options.async_configure(flow["flow_id"], {"trigger_section": {}, "action_section": {}})
    assert not changed_marks(flow)
    flow = await options.async_configure(flow["flow_id"], {"next_step_id": "daily_cover_schedule"})
    flow = await options.async_configure(flow["flow_id"], {"close_section": {}, "open_section": {}})
    assert not changed_marks(flow)

    flow = await options.async_configure(flow["flow_id"], {"next_step_id": "daily_cover_schedule"})
    assert flow["type"] is FlowResultType.FORM
    flow = await options.async_configure(
        flow["flow_id"],
        {"close_section": {"daily_cover_close_elevation": -4}, "open_section": {}},
    )
    assert flow["step_id"] == "covers_menu"

    flow = await options.async_configure(flow["flow_id"], {"next_step_id": "menu"})
    assert changed_marks(flow) == {"changed_daily_cover_schedule", "changed_covers_menu"}

    flow = await options.async_configure(flow["flow_id"], {"next_step_id": "finalize"})
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["daily_cover_close_elevation"] == -4
    assert "close_section" not in entry.options
    # Saving the options reloads the entry: let it finish before the teardown.
    await hass.async_block_till_done()


# ---------------------------------------------------------------------------
# Manual cover control: buttons and services
# ---------------------------------------------------------------------------


async def test_cover_buttons_exist_only_with_daily_covers(hass: HomeAssistant) -> None:
    entry = make_entry()
    await setup_entry(hass, entry)
    ids = homeshift_entity_ids(hass, entry)
    assert "button.homeshift_open_covers" not in ids
    assert "button.homeshift_close_covers" not in ids

    hass.config_entries.async_update_entry(entry, options={CONF_DAILY_COVER_ITEMS: COVER_ITEMS})
    await hass.async_block_till_done()
    ids = homeshift_entity_ids(hass, entry)
    assert {"button.homeshift_open_covers", "button.homeshift_close_covers"} <= ids

    hass.config_entries.async_update_entry(entry, options={})
    await hass.async_block_till_done()
    ids = homeshift_entity_ids(hass, entry)
    assert "button.homeshift_open_covers" not in ids


@pytest.mark.parametrize("language", ["en", "fr"])
async def test_cover_button_ids_and_names(hass: HomeAssistant, language: str) -> None:
    hass.config.language = language
    entry = make_entry(options={CONF_DAILY_COVER_ITEMS: COVER_ITEMS})
    await setup_entry(hass, entry)

    registry = er.async_get(hass)
    open_entry = registry.async_get("button.homeshift_open_covers")
    close_entry = registry.async_get("button.homeshift_close_covers")
    assert open_entry.unique_id == f"{entry.entry_id}_open_covers"
    assert close_entry.unique_id == f"{entry.entry_id}_close_covers"
    assert open_entry.translation_key == "open_covers"
    assert close_entry.translation_key == "close_covers"
    expected = {"en": "HomeShift Open covers", "fr": "HomeShift Ouvrir les volets"}[language]
    assert hass.states.get("button.homeshift_open_covers").attributes["friendly_name"] == expected
    assert hass.states.get("button.homeshift_open_covers").attributes["icon"] == "mdi:window-shutter-open"
    assert hass.states.get("button.homeshift_close_covers").attributes["icon"] == "mdi:window-shutter"


@pytest.mark.parametrize(
    ("press", "service"),
    [
        (("button", "press", {"entity_id": "button.homeshift_open_covers"}), "open_cover"),
        (("button", "press", {"entity_id": "button.homeshift_close_covers"}), "close_cover"),
        ((DOMAIN, "open_covers", {}), "open_cover"),
        ((DOMAIN, "close_covers", {}), "close_cover"),
    ],
)
async def test_buttons_and_services_move_the_covers(hass: HomeAssistant, freezer, press: tuple, service: str) -> None:
    from pytest_homeassistant.common import async_mock_service

    freezer.move_to("2026-03-03 11:00:00+00:00")  # 03:00 local: no scheduled open or close due
    entry = make_entry(options={CONF_DAILY_COVER_ITEMS: COVER_ITEMS})
    hass.states.async_set("cover.salon", "open")
    await setup_entry(hass, entry)
    calls = async_mock_service(hass, "cover", service)

    domain, name, data = press
    await hass.services.async_call(domain, name, data, blocking=True)
    await hass.async_block_till_done()

    assert len(calls) == 1
    assert calls[0].data["entity_id"] == ["cover.salon"]


async def test_a_cover_moves_as_soon_as_it_is_available_again(hass: HomeAssistant, freezer) -> None:
    """No need to wait for the next poll, and a cover that merely moves triggers nothing."""
    from pytest_homeassistant.common import async_mock_service

    freezer.move_to("2026-03-03 22:00:00+00:00")  # a Tuesday, 14:00 local
    hass.states.async_set("cover.salon", "unavailable")
    opened = async_mock_service(hass, "cover", "open_cover")
    entry = make_entry(
        options={CONF_DAILY_COVER_ITEMS: COVER_ITEMS, "daily_cover_open_time_map": "home:08:00, work:08:00"}
    )
    await setup_entry(hass, entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert opened == []

    hass.states.async_set("cover.salon", "closed")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert [call.data["entity_id"] for call in opened] == [["cover.salon"]]

    hass.states.async_set("cover.salon", "unavailable")
    hass.states.async_set("cover.salon", "open")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(opened) == 1


async def test_a_failing_cover_leaves_the_buttons_available(hass: HomeAssistant) -> None:
    """No cover service registered: the press is logged, nothing turns unavailable."""
    from homeassistant.const import STATE_UNAVAILABLE

    entry = make_entry(options={CONF_DAILY_COVER_ITEMS: COVER_ITEMS})
    await setup_entry(hass, entry)

    await hass.services.async_call("button", "press", {"entity_id": "button.homeshift_close_covers"}, blocking=True)
    await hass.async_block_till_done()

    assert hass.states.get("button.homeshift_close_covers").state != STATE_UNAVAILABLE
    assert hass.states.get("select.homeshift_day_mode").state != STATE_UNAVAILABLE


async def test_cover_services_are_refused_once_the_entry_is_unloaded(hass: HomeAssistant) -> None:
    from homeassistant.exceptions import ServiceValidationError

    entry = make_entry(options={CONF_DAILY_COVER_ITEMS: COVER_ITEMS})
    await setup_entry(hass, entry)
    assert hass.services.has_service(DOMAIN, "open_covers")

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert hass.services.has_service(DOMAIN, "open_covers")
    with pytest.raises(ServiceValidationError) as raised:
        await hass.services.async_call(DOMAIN, "open_covers", {}, blocking=True)
    assert raised.value.translation_key == "not_loaded"


HEAT_PUMP_SWITCH = "switch.salon_enable_auto_start_stop"
HEAT_PUMP_CLIMATE = "climate.salon"
HEAT_PUMP_ITEMS = [{"switch": HEAT_PUMP_SWITCH, "setpoint_thresholds": {"heating": 19.0}}]


async def test_heat_pump_auto_start_stop_follows_the_setpoint(hass: HomeAssistant) -> None:
    """Heating keeps the climate running at its threshold and lets it stop below; a setpoint change is followed."""
    from pytest_homeassistant.common import async_mock_service

    hass.states.async_set(HEAT_PUMP_SWITCH, "on", {"friendly_name": "Salon Enable auto start/stop"})
    hass.states.async_set(HEAT_PUMP_CLIMATE, "heat", {"temperature": 21.0})
    turn_on = async_mock_service(hass, "switch", "turn_on")
    turn_off = async_mock_service(hass, "switch", "turn_off")
    entry = make_entry(options={"auto_start_stop_items": HEAT_PUMP_ITEMS})
    await setup_entry(hass, entry)

    sensor = hass.states.get("sensor.homeshift_auto_start_stop")
    assert sensor is not None
    # Thermostat off at first: not driven, nothing written.
    assert turn_off == [] and turn_on == []
    assert sensor.attributes["climates"][0]["driven"] is False

    await hass.services.async_call(
        "select", "select_option", {"entity_id": "select.homeshift_thermostat_mode", "option": "Heating"}, blocking=True
    )
    assert [call.data["entity_id"] for call in turn_off] == [HEAT_PUMP_SWITCH]

    # An eco slot lowers the setpoint under the threshold: the switch goes back on.
    hass.states.async_set(HEAT_PUMP_SWITCH, "off", {"friendly_name": "Salon Enable auto start/stop"})
    hass.states.async_set(HEAT_PUMP_CLIMATE, "heat", {"temperature": 17.5})
    await hass.async_block_till_done()
    assert [call.data["entity_id"] for call in turn_on] == [HEAT_PUMP_SWITCH]
    status = hass.states.get("sensor.homeshift_auto_start_stop").attributes["climates"][0]
    assert status["name"] == "Salon"
    assert (status["driven"], status["comfort"], status["setpoint"], status["threshold"]) == (True, False, 17.5, 19.0)


async def test_the_auto_start_stop_sensor_goes_with_its_configuration(hass: HomeAssistant) -> None:
    hass.states.async_set(HEAT_PUMP_SWITCH, "on")
    entry = make_entry(options={"auto_start_stop_items": HEAT_PUMP_ITEMS})
    await setup_entry(hass, entry)
    assert "sensor.homeshift_auto_start_stop" in homeshift_entity_ids(hass, entry)

    hass.config_entries.async_update_entry(entry, options={})
    await hass.async_block_till_done()
    assert "sensor.homeshift_auto_start_stop" not in homeshift_entity_ids(hass, entry)


# -- durations across a restart -------------------------------------------------


def _coordinator_store(entry: MockConfigEntry, **data) -> dict:
    key = f"custom_components.homeshift.coordinator.state.{entry.entry_id}"
    return {key: {"version": 1, "minor_version": 1, "key": key, "data": data}}


async def test_a_restart_in_the_early_window_keeps_the_early_mode(
    hass: HomeAssistant, freezer, hass_storage: dict
) -> None:
    """Remote was pre-activated 15 min before its event: a restart must not switch to Work and back."""
    await hass.config.async_set_time_zone("Europe/Paris")
    freezer.move_to("2027-01-04T08:45:00+01:00")  # a Monday

    async def get_events(call):
        entity_id = call.data["entity_id"]
        entity_id = entity_id if isinstance(entity_id, str) else entity_id[0]
        event = {"summary": "Remote", "start": "2027-01-04T09:00:00+01:00", "end": "2027-01-04T18:00:00+01:00"}
        return {entity_id: {"events": [event] if entity_id == WORK_CALENDAR else []}}

    hass.services.async_register("calendar", "get_events", get_events, supports_response=SupportsResponse.ONLY)
    turned_on = async_mock_service(hass, "switch", "turn_on")
    turned_off = async_mock_service(hass, "switch", "turn_off")
    hass.states.async_set("switch.work", "off")
    hass.states.async_set("switch.remote", "on")
    entry = make_entry(options={"schedulers_per_mode": {"work": ["switch.work"], "remote": ["switch.remote"]}})
    hass_storage.update(
        _coordinator_store(
            entry, day_mode_key="remote", override_duration_minutes=45, early_switch_minutes=30
        )
    )

    await setup_entry(hass, entry)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("select.homeshift_day_mode").state == "Remote"
    assert hass.states.get("number.homeshift_early_switch").state == "30.0"
    assert hass.states.get("number.homeshift_override_duration").state == "45.0"
    assert turned_on == [] and turned_off == []


async def test_durations_saved_by_an_older_version_still_come_back(hass: HomeAssistant, hass_storage: dict) -> None:
    """Nothing stored by the coordinator yet: the number entities restore their last state."""
    mock_restore_cache(
        hass, [State("number.homeshift_early_switch", "30"), State("number.homeshift_override_duration", "60")]
    )
    entry = make_entry()
    hass_storage.update(_coordinator_store(entry, day_mode_key="work"))

    await setup_entry(hass, entry)

    assert hass.states.get("number.homeshift_early_switch").state == "30.0"
    assert hass.states.get("number.homeshift_override_duration").state == "60.0"


async def test_a_duration_is_stored_when_it_is_set(hass: HomeAssistant, hass_storage: dict) -> None:
    entry = make_entry()
    await setup_entry(hass, entry)

    await hass.services.async_call(
        "number", "set_value", {"entity_id": "number.homeshift_early_switch", "value": 90}, blocking=True
    )

    [data] = [stored["data"] for key, stored in hass_storage.items() if "coordinator.state" in key]
    assert data["early_switch_minutes"] == 90
