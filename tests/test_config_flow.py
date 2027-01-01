"""Tests for HomeShift's config_flow: schema builders, map (de)serialization, and step wiring."""
from __future__ import annotations

import json
import re
from datetime import date, datetime, time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import voluptuous as vol
from homeassistant.data_entry_flow import section

import custom_components.homeshift.config_flow as cf
from custom_components.homeshift.const import (
    CLOSE_ELEVATION_MAX,
    CLOSE_ELEVATION_MIN,
    CONF_CALENDAR_ENTITY,
    CONF_CHAUFFAGE_SCHEDULES,
    CONF_COVER_ACTION,
    CONF_COVER_ENTITIES,
    CONF_COVER_TEMP_SENSOR,
    CONF_COVER_TEMP_THRESHOLD,
    CONF_DAILY_COVER_CLOSE_ELEVATION,
    CONF_DAILY_COVER_OPEN_ELEVATION,
    CONF_DAILY_COVER_ITEMS,
    CONF_ITEM_COVER,
    CONF_DAILY_COVER_OPEN_TIME_MAP,
    CONF_DAY_MODE_MAP,
    CONF_EVENT_MODE_MAP,
    CONF_HOLIDAY_CALENDAR,
    CONF_SCHEDULERS_PER_MODE,
    CONF_SUNRISE_EARLIEST,
    DEFAULT_DAILY_COVER_CLOSE_ELEVATION,
    DEFAULT_DAILY_COVER_OPEN_ELEVATION,
    DEFAULT_DAILY_COVER_OPEN_TIME,
    DEFAULT_DAY_MODE_MAP,
)


def _make_hass(language: str = "en", switch_states: list | None = None) -> MagicMock:
    """Return a MagicMock hass suitable for config_flow schema builders/steps."""
    hass = MagicMock()
    hass.config.language = language
    hass.states.async_all.return_value = switch_states or []
    hass.states.get.return_value = MagicMock()  # any entity_id "exists"
    hass.config_entries.async_entries.return_value = []  # nothing configured yet
    hass.services.has_service.return_value = False  # no ha-chauffage
    return hass


def _with_chauffage(hass: MagicMock, schedules: list[dict], rules_choice: str | None = None) -> MagicMock:
    """Give a mock hass the ha-chauffage services, answering get_schedules."""
    hass.services.has_service.return_value = True
    hass.services.async_call = AsyncMock(
        return_value={
            "schedules": schedules,
            "active_schedule": schedules[0]["id"] if schedules else None,
            "rules_choice": rules_choice,
            "default_schedule": None,
        }
    )
    return hass


def _fields(schema: vol.Schema) -> dict:
    """Return every field marker of a form, sections unfolded, with its selector."""
    fields: dict = {}
    for marker, value in schema.schema.items():
        if isinstance(value, section):
            fields.update(_fields(value.schema))
        else:
            fields[marker] = value
    return fields


def _markers(schema: vol.Schema) -> dict:
    """Return every field marker of a form, sections unfolded, by field name."""
    return {marker.schema: marker for marker in _fields(schema)}


# ---------------------------------------------------------------------------
# Day-mode map helpers (shared with covers' daily open-time map)
# ---------------------------------------------------------------------------

class TestParseDayModeMap:
    """_parse_day_mode_map: 'Key:Display, ...' -> ordered dict."""

    def test_parses_default_map(self):
        result = cf._parse_day_mode_map(DEFAULT_DAY_MODE_MAP)
        assert result == {"home": "Home", "work": "Work", "remote": "Remote", "away": "Away"}

    def test_ignores_entries_without_colon(self):
        result = cf._parse_day_mode_map("home:Home, garbage, work:Work")
        assert result == {"home": "Home", "work": "Work"}

    def test_empty_string_yields_empty_map(self):
        assert cf._parse_day_mode_map("") == {}


class TestRebuildDayModeMap:
    """_rebuild_day_mode_map: per-mode display fields -> 'Key:Display, ...' string, consuming fields."""

    def test_rebuilds_from_display_fields(self):
        data = {CONF_DAY_MODE_MAP: "home:Home, work:Work"}
        user_input = {"day_display_home": "Maison", "day_display_work": "Boulot"}
        result = cf._rebuild_day_mode_map(user_input, data)
        assert result == "home:Maison, work:Boulot"

    def test_falls_back_to_current_display_when_field_missing(self):
        data = {CONF_DAY_MODE_MAP: "home:Home, work:Work"}
        result = cf._rebuild_day_mode_map({}, data)
        assert result == "home:Home, work:Work"

    def test_pops_consumed_fields_from_user_input(self):
        data = {CONF_DAY_MODE_MAP: "home:Home"}
        user_input = {"day_display_home": "Maison"}
        cf._rebuild_day_mode_map(user_input, data)
        assert "day_display_home" not in user_input


# ---------------------------------------------------------------------------
# Daily cover open-time per-mode map (mirrors day-mode map pattern)
# ---------------------------------------------------------------------------

class TestDailyOpenTimeFields:
    """_daily_open_time_fields: one selector field per configured day-mode key."""

    def test_one_field_per_day_mode(self):
        data = {CONF_DAY_MODE_MAP: DEFAULT_DAY_MODE_MAP}
        fields = cf._daily_open_time_fields(data)
        field_names = {marker.schema for marker in fields}
        assert field_names == {
            "daily_open_time_home",
            "daily_open_time_work",
            "daily_open_time_remote",
            "daily_open_time_away",
        }

    def test_default_is_sunrise_when_no_current_map(self):
        data = {CONF_DAY_MODE_MAP: "home:Home"}
        fields = cf._daily_open_time_fields(data)
        (marker,) = fields.keys()
        assert marker.default() == DEFAULT_DAILY_COVER_OPEN_TIME

    def test_reflects_existing_map_value(self):
        data = {
            CONF_DAY_MODE_MAP: "home:Home, away:Away",
            CONF_DAILY_COVER_OPEN_TIME_MAP: "home:sunrise, away:skip",
        }
        fields = cf._daily_open_time_fields(data)
        defaults = {marker.schema: marker.default() for marker in fields}
        assert defaults["daily_open_time_home"] == "sunrise"
        assert defaults["daily_open_time_away"] == "skip"


class TestRebuildDailyOpenTimeMap:
    """_rebuild_daily_open_time_map: per-mode fields -> 'Key:Value, ...' string, consuming fields."""

    def test_rebuilds_from_user_input(self):
        data = {CONF_DAY_MODE_MAP: "home:Home, work:Work, away:Away"}
        user_input = {
            "daily_open_time_home": "08:30",
            "daily_open_time_work": "sunrise",
            "daily_open_time_away": "skip",
        }
        result = cf._rebuild_daily_open_time_map(user_input, data)
        assert result == "home:08:30, work:sunrise, away:skip"

    def test_falls_back_to_default_when_field_missing(self):
        data = {CONF_DAY_MODE_MAP: "home:Home"}
        result = cf._rebuild_daily_open_time_map({}, data)
        assert result == f"home:{DEFAULT_DAILY_COVER_OPEN_TIME}"

    def test_falls_back_to_existing_map_value_when_field_missing(self):
        data = {
            CONF_DAY_MODE_MAP: "home:Home, away:Away",
            CONF_DAILY_COVER_OPEN_TIME_MAP: "home:sunrise, away:skip",
        }
        result = cf._rebuild_daily_open_time_map({}, data)
        assert result == "home:sunrise, away:skip"

    def test_allows_custom_time_value(self):
        data = {CONF_DAY_MODE_MAP: "home:Home"}
        user_input = {"daily_open_time_home": "09:15"}
        result = cf._rebuild_daily_open_time_map(user_input, data)
        assert result == "home:09:15"

    def test_pops_consumed_fields_from_user_input(self):
        data = {CONF_DAY_MODE_MAP: "home:Home"}
        user_input = {"daily_open_time_home": "sunrise"}
        cf._rebuild_daily_open_time_map(user_input, data)
        assert "daily_open_time_home" not in user_input

    def test_away_mode_not_special_cased(self):
        """Away has no hardcoded default: it follows the map like any other mode (opens like Home unless configured otherwise)."""
        data = {CONF_DAY_MODE_MAP: "home:Home, away:Away"}
        result = cf._rebuild_daily_open_time_map({}, data)
        assert result == f"home:{DEFAULT_DAILY_COVER_OPEN_TIME}, away:{DEFAULT_DAILY_COVER_OPEN_TIME}"


# ---------------------------------------------------------------------------
# Schema builders
# ---------------------------------------------------------------------------

def json_dumps(value) -> str:
    """Serialize translations, to scan them for placeholders."""
    import json

    return json.dumps(value, ensure_ascii=False)


def _translations(lang: str) -> dict:
    """Load one of the integration's translation files."""
    import json
    from pathlib import Path

    path = Path(cf.__file__).parent / "translations" / f"{lang}.json"
    return json.loads(path.read_text(encoding="utf-8"))


class TestTranslationsMatchTheForms:
    """Every generated field has a translated label (audit A2)."""

    def test_day_mode_display_fields_are_translated(self):
        fields = {str(marker) for marker in cf._day_mode_display_fields({CONF_DAY_MODE_MAP: DEFAULT_DAY_MODE_MAP})}
        for lang in ("en", "fr"):
            for flow in ("config", "options"):
                section = _translations(lang)[flow]["step"]["names"]["sections"]["day_modes_section"]
                assert fields <= set(section["data"]), (lang, flow)


class TestCoversSchema:
    """_covers_schema: field set matches the close-only, native-schedule design."""

    def test_top_level_is_two_sections_the_covers_being_ticked_in_the_cover_list(self):
        schema = cf._covers_schema(_make_hass(), {})
        assert [str(marker) for marker in schema.schema] == [
            "trigger_section",
            "action_section",
        ]

    def test_field_names(self):
        hass = _make_hass()
        schema = cf._covers_schema(hass, {})
        field_names = set(_markers(schema))
        assert field_names == {
            "cover_temp_sensor",
            "cover_temp_threshold",
            "cover_my_button",
            "cover_action",
            "cover_weather_entity",
            "cover_forecast_threshold",
        }

    def test_no_reopen_or_time_window_fields(self):
        """Old fields removed when heat protection became close-only & schedule-driven."""
        hass = _make_hass()
        schema = cf._covers_schema(hass, {})
        field_names = set(_markers(schema))
        assert "cover_reopen_temp" not in field_names
        assert "cover_time_start" not in field_names
        assert "cover_time_end" not in field_names

    def test_action_labels_come_from_the_translations(self):
        """Labels are translated by the frontend, not picked in Python (audit A2)."""
        schema = cf._covers_schema(_make_hass(language="fr"), {})
        fields = _fields(schema)
        action_marker = next(m for m in fields if m.schema == CONF_COVER_ACTION)
        config = fields[action_marker].config
        assert config["options"] == ["close_cover", "stop_cover"]
        assert config["translation_key"] == CONF_COVER_ACTION
        for lang in ("en", "fr"):
            options = _translations(lang)["selector"][CONF_COVER_ACTION]["options"]
            assert set(options) == {"close_cover", "stop_cover"}

    def test_open_time_labels_come_from_the_translations(self):
        fields = cf._daily_open_time_fields({CONF_DAY_MODE_MAP: "home:Home"})
        config = next(iter(fields.values())).config
        assert config["options"] == ["sunrise", "skip"]
        assert config["custom_value"] is True
        for lang in ("en", "fr"):
            options = _translations(lang)["selector"][config["translation_key"]]["options"]
            assert set(options) == {"sunrise", "skip"}

    def test_defaults_pulled_from_existing_data(self):
        hass = _make_hass()
        schema = cf._covers_schema(hass, {CONF_COVER_TEMP_THRESHOLD: 32.5})
        assert _markers(schema)[CONF_COVER_TEMP_THRESHOLD].default() == 32.5


class TestDailyCoverSchema:
    """_daily_cover_schema: base fields + one open-time field per day mode."""

    def test_includes_base_and_per_mode_fields(self):
        hass = _make_hass()
        data = {CONF_DAY_MODE_MAP: DEFAULT_DAY_MODE_MAP}
        schema = cf._daily_cover_schema(hass, data)
        field_names = set(_markers(schema))
        assert {
            CONF_SUNRISE_EARLIEST,
            CONF_DAILY_COVER_CLOSE_ELEVATION,
            "daily_open_time_home",
            "daily_open_time_work",
            "daily_open_time_remote",
            "daily_open_time_away",
        }.issubset(field_names)

    def test_close_and_open_are_two_sections(self):
        schema = cf._daily_cover_schema(_make_hass(), {CONF_DAY_MODE_MAP: DEFAULT_DAY_MODE_MAP})
        assert [str(marker) for marker in schema.schema] == ["close_section", "open_section"]
        close = schema.schema[next(iter(schema.schema))].schema
        assert {str(marker) for marker in close.schema} == {
            CONF_DAILY_COVER_CLOSE_ELEVATION,
            "close_when_window_shuts",
        }

    def test_closing_behind_a_shut_window_is_off_until_enabled(self):
        assert _markers(cf._daily_cover_schema(_make_hass(), {}))["close_when_window_shuts"].default() is False
        enabled = cf._daily_cover_schema(_make_hass(), {"close_when_window_shuts": True})
        assert _markers(enabled)["close_when_window_shuts"].default() is True

    def test_no_independent_heat_window_fields(self):
        """Heat window start/end were merged into this schedule; no separate config remains."""
        hass = _make_hass()
        schema = cf._daily_cover_schema(hass, {})
        field_names = set(_markers(schema))
        assert "cover_time_start" not in field_names
        assert "cover_time_end" not in field_names


class TestValidateCalendars:
    """_validate_calendars: error keys for missing/invalid calendar entities."""

    def test_no_errors_when_both_exist(self):
        hass = _make_hass()
        errors = cf._validate_calendars(hass, {CONF_CALENDAR_ENTITY: "calendar.a", CONF_HOLIDAY_CALENDAR: "calendar.b"})
        assert errors == {}

    def test_error_when_calendar_missing(self):
        hass = MagicMock()
        hass.states.get.return_value = None
        errors = cf._validate_calendars(hass, {CONF_CALENDAR_ENTITY: "calendar.a", CONF_HOLIDAY_CALENDAR: "calendar.b"})
        assert errors[CONF_CALENDAR_ENTITY] == "invalid_calendar"
        assert errors[CONF_HOLIDAY_CALENDAR] == "invalid_calendar"

    def test_no_error_when_calendar_entity_blank(self):
        """CONF_CALENDAR_ENTITY is only validated if provided (falsy short-circuits the check)."""
        hass = MagicMock()
        hass.states.get.return_value = None
        errors = cf._validate_calendars(hass, {CONF_CALENDAR_ENTITY: "", CONF_HOLIDAY_CALENDAR: "calendar.b"})
        assert CONF_CALENDAR_ENTITY not in errors
        assert CONF_HOLIDAY_CALENDAR in errors


class TestSchedulerHelpers:
    """The ha-chauffage table and the switches per day mode."""

    def test_the_table_has_one_field_per_day_mode_and_thermostat_mode(self):
        schema = cf._chauffage_schema({CONF_DAY_MODE_MAP: "home:Home, work:Work"}, [{"id": "normal", "name": "Normal"}])
        assert [str(marker) for marker in schema.schema] == ["mode_home", "mode_work"]
        assert list(_markers(schema)) == [
            "home_heating", "home_cooling", "home_ventilation",
            "work_heating", "work_cooling", "work_ventilation",
        ]

    def test_the_table_offers_the_schedules_by_name_and_prefills_the_stored_ones(self):
        schema = cf._chauffage_schema(
            {CONF_DAY_MODE_MAP: "home:Home", CONF_CHAUFFAGE_SCHEDULES: {"home": {"heating": "winter"}}},
            [{"id": "winter", "name": "Winter"}, {"id": "summer", "name": "Summer"}],
        )
        fields = _fields(schema)
        marker = next(m for m in fields if m.schema == "home_heating")
        assert marker.description == {"suggested_value": "winter"}
        assert fields[marker].config["options"] == [
            {"value": "winter", "label": "Winter"},
            {"value": "summer", "label": "Summer"},
        ]

    def test_a_stored_schedule_gone_from_ha_chauffage_is_still_offered(self):
        schema = cf._chauffage_schema(
            {CONF_DAY_MODE_MAP: "home:Home", CONF_CHAUFFAGE_SCHEDULES: {"home": {"cooling": "old"}}},
            [{"id": "winter", "name": "Winter"}],
        )
        options = next(iter(_fields(schema).values())).config["options"]
        assert {"value": "old", "label": "old (?)"} in options

    def test_extract_chauffage_keeps_the_filled_cells(self):
        data = {CONF_DAY_MODE_MAP: "home:Home, work:Work"}
        user_input = {"mode_home": {"home_heating": "winter", "home_cooling": ""}, "mode_work": {}}
        assert cf._extract_chauffage(user_input, data) == {"home": {"heating": "winter"}}

    def test_the_switches_are_picked_among_all_switches(self):
        schema = cf._schedulers_schema({CONF_DAY_MODE_MAP: "home:Home"})
        selector_ = next(iter(_fields(schema).values()))
        assert isinstance(selector_, cf.selector.EntitySelector)
        assert selector_.config["domain"] == ["switch"]

    def test_extract_schedulers_reads_the_mode_sections(self):
        data = {CONF_DAY_MODE_MAP: "home:Home, work:Work"}
        user_input = {"mode_home": {"schedulers_home": ["switch.a"]}, "mode_work": {}}
        result = cf._extract_schedulers(user_input, data)
        assert result == {"home": ["switch.a"], "work": []}

    def test_mode_placeholders_give_names_and_counts(self):
        data = {
            CONF_DAY_MODE_MAP: "home:Maison, work:Travail",
            CONF_SCHEDULERS_PER_MODE: {"home": ["switch.a", "switch.b"]},
        }
        assert cf._mode_placeholders(data) == {
            "name_home": "Maison",
            "count_home": "2",
            "name_work": "Travail",
            "count_work": "0",
        }

    def test_extract_schedulers_normalizes_single_string_to_list(self):
        data = {CONF_DAY_MODE_MAP: "home:Home, work:Work"}
        user_input = {"schedulers_home": "switch.a", "schedulers_work": ["switch.b", "switch.c"]}
        result = cf._extract_schedulers(user_input, data)
        assert result == {"home": ["switch.a"], "work": ["switch.b", "switch.c"]}

    def test_extract_schedulers_defaults_missing_mode_to_empty_list(self):
        data = {CONF_DAY_MODE_MAP: "home:Home, work:Work"}
        result = cf._extract_schedulers({}, data)
        assert result == {"home": [], "work": []}


class TestMappingSchema:
    """_mapping_schema: the rules, then the calendar keywords of each mode."""

    def test_has_the_rules_then_the_keywords(self):
        schema = cf._mapping_schema({CONF_DAY_MODE_MAP: DEFAULT_DAY_MODE_MAP})
        sections = {str(marker): value for marker, value in schema.schema.items()}
        assert list(sections) == ["defaults_section", "keywords_section"]
        assert sections["defaults_section"].options["collapsed"] is False
        assert sections["keywords_section"].options["collapsed"] is False

    def test_one_keyword_field_per_mode_prefilled_from_the_stored_map(self):
        schema = cf._mapping_schema(
            {CONF_DAY_MODE_MAP: "home:Maison, remote:Télétravail", CONF_EVENT_MODE_MAP: "Vacances:home, TT:remote, Congés:home"}
        )
        markers = _markers(schema)
        assert markers["event_keywords_home"].description == {"suggested_value": "Vacances, Congés"}
        assert markers["event_keywords_remote"].description == {"suggested_value": "TT"}

    def test_a_mode_written_by_its_name_is_matched_back_to_its_key(self):
        keywords = cf._event_keywords_by_mode(
            {CONF_DAY_MODE_MAP: "home:Maison, remote:Télétravail", CONF_EVENT_MODE_MAP: "TT:Télétravail, X:unknown"}
        )
        assert keywords == {"home": "", "remote": "TT"}

    def test_the_names_have_their_own_form(self):
        schema = cf._names_schema({CONF_DAY_MODE_MAP: DEFAULT_DAY_MODE_MAP})
        assert [str(marker) for marker in schema.schema] == ["day_modes_section", "thermostat_section"]
        assert "day_display_home" in _markers(schema)
        assert "thermostat_display_heating" in _markers(schema)

    def test_mode_dropdowns_show_display_names_and_store_keys(self):
        schema = cf._mapping_schema({CONF_DAY_MODE_MAP: "home:Maison, work:Travail"})
        fields = _fields(schema)
        marker = next(m for m in fields if m.schema == "mode_default")
        assert fields[marker].config["options"] == [
            {"value": "home", "label": "Maison"},
            {"value": "work", "label": "Travail"},
        ]


# ---------------------------------------------------------------------------
# ConfigFlow step wiring
# ---------------------------------------------------------------------------

class TestConfigFlowMenu:
    """The first setup is a two-step wizard; the options menu offers every section."""

    async def test_the_first_setup_starts_with_the_calendars(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        result = await flow.async_step_user()
        assert result["step_id"] == "calendars"

    async def test_user_step_aborts_when_already_configured(self):
        """A second entry would mean two coordinators driving the same covers."""
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        flow.hass.config_entries.async_entries.return_value = [MagicMock()]
        result = await flow.async_step_user()
        assert result["type"] == "abort"
        assert result["reason"] == "single_instance_allowed"

    async def test_the_calendars_lead_to_the_day_mode_then_the_entry(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        result = await flow.async_step_calendars(
            {CONF_CALENDAR_ENTITY: "calendar.a", CONF_HOLIDAY_CALENDAR: "calendar.b"}
        )
        assert result["step_id"] == "mapping"
        result = await flow.async_step_mapping({"defaults_section": {}, "keywords_section": {}})
        assert result["type"] == "create_entry"
        assert result["data"][CONF_CALENDAR_ENTITY] == "calendar.a"

    async def test_finalize_absent_when_incomplete(self):
        flow = _make_options_flow({})
        result = await flow.async_step_init()
        assert result["menu_options"] == ["calendars", "mapping", "schedulers", "mode_switches", "covers_menu", "heat_pumps", "names"]

    async def test_finalize_last_while_nothing_changed(self):
        flow = _make_options_flow({CONF_CALENDAR_ENTITY: "calendar.a"})
        result = await flow.async_step_init()
        assert result["menu_options"][-1] == "finalize"
        assert result["description_placeholders"]["pending_count"] == "0"

    async def test_finalize_first_once_a_section_changed(self):
        flow = _make_options_flow({CONF_CALENDAR_ENTITY: "calendar.a", CONF_DAY_MODE_MAP: "home:Home"})
        await flow.async_step_init()
        result = await flow.async_step_mode_switches({"mode_home": {"schedulers_home": ["switch.a"]}})
        assert result["menu_options"][0] == "finalize"
        assert result["description_placeholders"]["pending_count"] == "1"

    async def test_covers_menu_groups_the_three_cover_sections(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        result = await flow.async_step_covers_menu()
        assert result["step_id"] == "covers_menu"
        assert result["menu_options"] == ["cover_items", "daily_cover_schedule", "covers", "menu"]

    async def test_menus_fill_every_placeholder_their_translations_use(self):
        """A placeholder missing from the step shows as raw {braces} in the dialog."""
        flow = _make_options_flow({CONF_CALENDAR_ENTITY: "calendar.a"})
        await flow.async_step_init()
        for step in ("menu", "covers_menu"):
            result = await getattr(flow, f"async_step_{step}")()
            given = set(result["description_placeholders"])
            for lang in ("en", "fr"):
                for category in ("config", "options"):
                    texts = _translations(lang)[category]["step"][step]
                    used = set(re.findall(r"\{(\w+)\}", json_dumps(texts)))
                    assert used <= given, (step, lang, category, used - given)

    async def test_forms_fill_every_placeholder_their_translations_use(self):
        flow = _make_options_flow({CONF_CALENDAR_ENTITY: "calendar.a"})
        await flow.async_step_init()
        for step in ("calendars", "mapping", "names", "schedulers", "mode_switches", "covers", "daily_cover_schedule", "cover_item_add"):
            result = await getattr(flow, f"async_step_{step}")()
            given = set(result.get("description_placeholders") or {})
            for lang in ("en", "fr"):
                for category in ("config", "options"):
                    texts = _translations(lang)[category]["step"][step]
                    used = set(re.findall(r"\{(\w+)\}", json_dumps(texts)))
                    assert used <= given, (step, lang, category, used - given)


class TestConfigFlowCalendarsStep:
    """async_step_calendars: validates, stores, and moves on."""

    async def test_valid_input_updates_data_and_returns_to_the_menu(self):
        flow = _make_options_flow({})
        await flow.async_step_init()
        result = await flow.async_step_calendars({CONF_CALENDAR_ENTITY: "calendar.a", CONF_HOLIDAY_CALENDAR: "calendar.b"})
        assert result["step_id"] == "menu"
        assert flow._data[CONF_CALENDAR_ENTITY] == "calendar.a"

    async def test_invalid_input_redisplays_form_with_errors(self):
        flow = cf.HomeShiftConfigFlow()
        hass = MagicMock()
        hass.states.get.return_value = None
        flow.hass = hass
        result = await flow.async_step_calendars({CONF_CALENDAR_ENTITY: "calendar.a", CONF_HOLIDAY_CALENDAR: "calendar.b"})
        assert result["step_id"] == "calendars"
        assert result["errors"]
        assert CONF_CALENDAR_ENTITY not in flow._data


class TestConfigFlowCoversStep:
    """async_step_covers: stores whatever fields the form submits verbatim."""

    async def test_stores_submitted_fields(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        result = await flow.async_step_covers({CONF_COVER_ENTITIES: ["cover.salon"], CONF_COVER_ACTION: "stop_cover"})
        assert result["step_id"] == "covers_menu"
        assert flow._data[CONF_COVER_ENTITIES] == ["cover.salon"]
        assert flow._data[CONF_COVER_ACTION] == "stop_cover"

    async def test_shows_form_when_no_input(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        result = await flow.async_step_covers()
        assert result["step_id"] == "covers"

    async def test_flattens_its_sections(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        await flow.async_step_covers(
            {
                CONF_COVER_ENTITIES: ["cover.salon"],
                "trigger_section": {CONF_COVER_TEMP_SENSOR: "sensor.temp", CONF_COVER_TEMP_THRESHOLD: 31},
                "action_section": {CONF_COVER_ACTION: "stop_cover"},
            }
        )
        assert flow._data[CONF_COVER_TEMP_SENSOR] == "sensor.temp"
        assert flow._data[CONF_COVER_TEMP_THRESHOLD] == 31
        assert flow._data[CONF_COVER_ACTION] == "stop_cover"
        assert "trigger_section" not in flow._data
        assert "action_section" not in flow._data


class TestConfigFlowMappingSchedulersShowForm:
    """Steps that only build+return a form when called with no input."""

    async def test_mapping_shows_form(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        result = await flow.async_step_mapping()
        assert result["step_id"] == "mapping"

    async def test_schedulers_shows_form(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        result = await flow.async_step_schedulers()
        assert result["step_id"] == "schedulers"

    async def test_daily_cover_schedule_shows_form(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        result = await flow.async_step_daily_cover_schedule()
        assert result["step_id"] == "daily_cover_schedule"

    async def test_calendars_shows_form_with_no_input(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        result = await flow.async_step_calendars()
        assert result["step_id"] == "calendars"


class TestConfigFlowDailyCoverScheduleStep:
    """async_step_daily_cover_schedule: rebuilds the per-mode open-time map before storing."""

    async def test_rebuilds_open_time_map_into_data(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        flow._data[CONF_DAY_MODE_MAP] = "home:Home, away:Away"
        result = await flow.async_step_daily_cover_schedule(
            {
                "daily_open_time_home": "sunrise",
                "daily_open_time_away": "skip",
            }
        )
        assert result["step_id"] == "covers_menu"
        assert flow._data[CONF_DAILY_COVER_OPEN_TIME_MAP] == "home:sunrise, away:skip"

    async def test_reads_the_close_and_open_sections(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        flow._data[CONF_DAY_MODE_MAP] = "home:Home"
        await flow.async_step_daily_cover_schedule(
            {
                "close_section": {CONF_DAILY_COVER_CLOSE_ELEVATION: -3},
                "open_section": {"daily_open_time_home": "07:45"},
            }
        )
        assert flow._data[CONF_DAILY_COVER_CLOSE_ELEVATION] == -3
        assert flow._data[CONF_DAILY_COVER_OPEN_TIME_MAP] == "home:07:45"
        assert "close_section" not in flow._data

    async def test_per_mode_fields_not_leaked_into_stored_data(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        flow._data[CONF_DAY_MODE_MAP] = "home:Home"
        await flow.async_step_daily_cover_schedule({"daily_open_time_home": "08:30"})
        assert "daily_open_time_home" not in flow._data


class TestConfigFlowMappingStep:
    """async_step_mapping: the rules and the keywords; async_step_names: the names."""

    async def _flow(self):
        flow = _make_options_flow({CONF_CALENDAR_ENTITY: "calendar.a", CONF_DAY_MODE_MAP: DEFAULT_DAY_MODE_MAP})
        await flow.async_step_init()
        return flow

    async def test_the_keywords_of_each_mode_are_stored_as_one_map(self):
        flow = await self._flow()
        result = await flow.async_step_mapping(
            {
                "defaults_section": {},
                "keywords_section": {"event_keywords_home": "Vacation, Holiday ", "event_keywords_remote": "Remote:x"},
            }
        )
        assert result["step_id"] == "menu"
        assert flow._data[CONF_EVENT_MODE_MAP] == "Vacation:home, Holiday:home, Remotex:remote"
        assert not any(key.startswith("event_keywords_") for key in flow._data)

    async def test_a_keyword_given_for_two_modes_is_refused(self):
        flow = await self._flow()
        result = await flow.async_step_mapping(
            {"defaults_section": {}, "keywords_section": {"event_keywords_home": "Off", "event_keywords_away": "off"}}
        )
        assert result["type"] == "form"
        assert result["errors"] == {"base": "duplicate_keyword"}
        assert _markers(result["data_schema"])["event_keywords_away"].description == {"suggested_value": "off"}

    async def test_resubmitting_the_keywords_changes_nothing(self):
        flow = _make_options_flow({CONF_CALENDAR_ENTITY: "calendar.a", CONF_EVENT_MODE_MAP: "Vacation:home, Remote:remote"})
        await flow.async_step_init()
        result = await flow.async_step_mapping(
            {"defaults_section": {}, "keywords_section": {"event_keywords_home": "Vacation", "event_keywords_remote": "Remote"}}
        )
        assert marked(result) == set()

    async def test_the_names_rebuild_both_maps(self):
        flow = await self._flow()
        result = await flow.async_step_names(
            {"day_modes_section": {"day_display_home": "Maison"}, "thermostat_section": {"thermostat_display_heating": "Chauffe"}}
        )
        assert result["step_id"] == "menu"
        assert "home:Maison" in flow._data[CONF_DAY_MODE_MAP]
        assert "heating:Chauffe" in flow._data["thermostat_mode_map"]
        assert marked(result) == {"changed_names"}

    async def test_a_name_with_a_comma_is_refused_and_redisplayed(self):
        flow = await self._flow()
        result = await flow.async_step_names(
            {"day_modes_section": {"day_display_home": "Maison, repos"}, "thermostat_section": {}}
        )
        assert result["type"] == "form"
        assert result["errors"] == {"base": "invalid_mode_name"}
        assert _markers(result["data_schema"])["day_display_home"].default() == "Maison, repos"
        assert "Maison, repos" not in flow._data.get(CONF_DAY_MODE_MAP, "")

    async def test_an_empty_name_is_refused(self):
        flow = await self._flow()
        result = await flow.async_step_names(
            {"day_modes_section": {}, "thermostat_section": {"thermostat_display_off": "  "}}
        )
        assert result["errors"] == {"base": "invalid_mode_name"}

    async def test_two_modes_with_the_same_name_are_refused(self):
        flow = await self._flow()
        result = await flow.async_step_names(
            {"day_modes_section": {"day_display_work": "home"}, "thermostat_section": {}}
        )
        assert result["errors"] == {"base": "duplicate_mode_name"}

    async def test_names_are_stored_trimmed(self):
        flow = await self._flow()
        result = await flow.async_step_names(
            {"day_modes_section": {"day_display_home": "  Maison "}, "thermostat_section": {}}
        )
        assert result["step_id"] == "menu"
        assert "home:Maison," in flow._data[CONF_DAY_MODE_MAP]


class TestConfigFlowSchedulersStep:
    """async_step_schedulers: the ha-chauffage table; async_step_mode_switches: the switches."""

    async def test_stores_the_table(self):
        flow = _make_options_flow({CONF_CALENDAR_ENTITY: "calendar.a", CONF_DAY_MODE_MAP: "home:Home"})
        await flow.async_step_init()
        result = await flow.async_step_schedulers({"mode_home": {"home_heating": "winter", "home_cooling": "summer"}})
        assert result["step_id"] == "menu"
        assert flow._data[CONF_CHAUFFAGE_SCHEDULES] == {"home": {"heating": "winter", "cooling": "summer"}}
        assert marked(result) == {"changed_schedulers"}
        assert result["description_placeholders"]["chauffage_count"] == "2"

    async def test_lists_the_ha_chauffage_schedules(self):
        flow = _make_options_flow({CONF_CALENDAR_ENTITY: "calendar.a", CONF_DAY_MODE_MAP: "home:Home"})
        _with_chauffage(flow.hass, [{"id": "winter", "name": "Winter"}])
        await flow.async_step_init()
        form = await flow.async_step_schedulers()
        assert form["description_placeholders"]["status"] == "ha-chauffage found."
        assert next(iter(_fields(form["data_schema"]).values())).config["options"] == [
            {"value": "winter", "label": "Winter"}
        ]

    async def test_without_ha_chauffage_the_form_says_so_and_has_no_field(self):
        flow = _make_options_flow({CONF_CALENDAR_ENTITY: "calendar.a"})
        await flow.async_step_init()
        form = await flow.async_step_schedulers()
        assert "not loaded" in form["description_placeholders"]["status"]
        assert not form["data_schema"].schema

    async def test_activation_rules_are_warned_in_the_instance_language(self):
        flow = _make_options_flow({CONF_CALENDAR_ENTITY: "calendar.a"})
        flow.hass.config.language = "fr"
        _with_chauffage(flow.hass, [{"id": "winter", "name": "Hiver"}], rules_choice="tempo")
        await flow.async_step_init()
        form = await flow.async_step_schedulers()
        assert "règles d'activation" in form["description_placeholders"]["status"]
        assert "« tempo »" in form["description_placeholders"]["status"]

    async def test_stores_the_switches(self):
        flow = _make_options_flow({CONF_CALENDAR_ENTITY: "calendar.a", CONF_DAY_MODE_MAP: "home:Home"})
        await flow.async_step_init()
        result = await flow.async_step_mode_switches({"schedulers_home": "switch.a"})
        assert result["step_id"] == "menu"
        assert flow._data[CONF_SCHEDULERS_PER_MODE] == {"home": ["switch.a"]}

    async def test_a_scheduler_schedule_driving_a_climate_is_flagged(self):
        flow = _make_options_flow(
            {
                CONF_CALENDAR_ENTITY: "calendar.a",
                CONF_DAY_MODE_MAP: "home:Home",
                CONF_SCHEDULERS_PER_MODE: {"home": ["switch.heating", "switch.vanes", "switch.lights"]},
            }
        )
        states = {
            "switch.heating": _state(
                {"actions": [{"service": "climate.set_temperature", "data": {"temperature": 20}}], "friendly_name": "Heating"}
            ),
            "switch.vanes": _state(
                {"actions": [{"service": "climate.set_swing_horizontal_mode"}], "friendly_name": "Vanes"}
            ),
            "switch.lights": _state({"actions": [{"service": "light.turn_on"}], "friendly_name": "Lights"}),
        }
        flow.hass.states.get.side_effect = states.get
        await flow.async_step_init()
        form = await flow.async_step_mode_switches()
        assert form["description_placeholders"]["climate_schedules"] == "Heating"

    async def test_nothing_flagged_shows_a_dash(self):
        flow = _make_options_flow({CONF_CALENDAR_ENTITY: "calendar.a"})
        flow.hass.states.get.side_effect = lambda entity_id: None
        await flow.async_step_init()
        form = await flow.async_step_mode_switches()
        assert form["description_placeholders"]["climate_schedules"] == "—"


def _state(attributes: dict) -> MagicMock:
    state = MagicMock()
    state.attributes = attributes
    state.name = attributes.get("friendly_name")
    return state


class TestSchedulersAreKeyedByModeKey:
    """Schedulers are stored per day mode key, whatever the language or labels."""

    async def test_french_instance_without_visiting_mapping(self):
        """The form lists the modes the coordinator runs on, keyed by mode key.

        Before, a French instance that skipped the Mapping step got a form
        built on the English labels and stored {"Work": [...]}, which the
        coordinator (running on "Travail") never matched.
        """
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass(language="fr")
        form = await flow.async_step_mode_switches()
        sections = [str(marker) for marker in form["data_schema"].schema]
        assert sections == ["mode_home", "mode_work", "mode_remote", "mode_away"]
        assert list(_markers(form["data_schema"])) == [
            "schedulers_home",
            "schedulers_work",
            "schedulers_remote",
            "schedulers_away",
        ]
        assert form["description_placeholders"]["name_work"] == "Travail"

        await flow.async_step_mode_switches({"schedulers_work": ["switch.bureau"]})
        assert flow._data[CONF_SCHEDULERS_PER_MODE] == {
            "home": [],
            "work": ["switch.bureau"],
            "remote": [],
            "away": [],
        }

    async def test_renaming_a_mode_keeps_its_schedulers(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass(language="fr")
        flow._data[CONF_SCHEDULERS_PER_MODE] = {"work": ["switch.bureau"]}
        await flow.async_step_names({"day_modes_section": {"day_display_work": "Bureau"}, "thermostat_section": {}})
        form = await flow.async_step_mode_switches()
        defaults = {name: marker.default() for name, marker in _markers(form["data_schema"]).items()}
        assert defaults["schedulers_work"] == ["switch.bureau"]
        assert form["description_placeholders"]["name_work"] == "Bureau"


class TestConfigFlowFinalize:
    """async_step_finalize: creates the config entry with the accumulated data."""

    async def test_creates_entry_with_accumulated_data(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        flow._data[CONF_CALENDAR_ENTITY] = "calendar.a"
        result = await flow.async_step_finalize()
        assert result["title"] == "HomeShift"
        assert result["data"][CONF_CALENDAR_ENTITY] == "calendar.a"

    def test_options_flow_accessor_returns_options_flow(self):
        flow_handler = cf.HomeShiftConfigFlow.async_get_options_flow(MagicMock())
        assert isinstance(flow_handler, cf.HomeShiftOptionsFlow)


# ---------------------------------------------------------------------------
# OptionsFlow step wiring
# ---------------------------------------------------------------------------

def _make_options_flow(entry_data: dict, entry_options: dict | None = None) -> cf.HomeShiftOptionsFlow:
    """Build a HomeShiftOptionsFlow with hass/handler wired for the config_entry property."""
    flow = cf.HomeShiftOptionsFlow()
    hass = _make_hass()
    entry = MagicMock()
    entry.data = entry_data
    entry.options = entry_options or {}
    hass.config_entries.async_get_known_entry.return_value = entry
    flow.hass = hass
    flow.handler = "test_entry"
    return flow


class TestOptionsFlowInit:
    """async_step_init: pre-populates _data from the existing entry before showing the menu."""

    async def test_prepopulates_from_entry_and_shows_menu(self):
        flow = _make_options_flow({CONF_CALENDAR_ENTITY: "calendar.a"})
        result = await flow.async_step_init()
        assert result["step_id"] == "menu"
        assert flow._data[CONF_CALENDAR_ENTITY] == "calendar.a"
        assert result["menu_options"][-1] == "finalize"

    async def test_options_override_entry_data(self):
        flow = _make_options_flow({CONF_COVER_TEMP_THRESHOLD: 30.0}, entry_options={CONF_COVER_TEMP_THRESHOLD: 32.0})
        await flow.async_step_init()
        assert flow._data[CONF_COVER_TEMP_THRESHOLD] == 32.0


class TestOptionsFlowDailyCoverScheduleStep:
    """Same rebuild-map behavior as the config flow's step."""

    async def test_rebuilds_open_time_map(self):
        flow = _make_options_flow({CONF_DAY_MODE_MAP: "home:Home, away:Away"})
        await flow.async_step_init()
        result = await flow.async_step_daily_cover_schedule(
            {"daily_open_time_home": "08:30", "daily_open_time_away": "skip"}
        )
        assert result["step_id"] == "covers_menu"
        assert flow._data[CONF_DAILY_COVER_OPEN_TIME_MAP] == "home:08:30, away:skip"


class TestOptionsFlowFinalize:
    """async_step_finalize: saves accumulated _data as the entry's options."""

    async def test_saves_data_as_options(self):
        flow = _make_options_flow({CONF_CALENDAR_ENTITY: "calendar.a"})
        await flow.async_step_init()
        result = await flow.async_step_finalize()
        assert result["title"] == ""
        assert result["data"][CONF_CALENDAR_ENTITY] == "calendar.a"


class TestOptionsFlowShowForms:
    """Each step mirrors the config flow's: shows its form when called with no input."""

    async def test_calendars_shows_form(self):
        flow = _make_options_flow({})
        await flow.async_step_init()
        result = await flow.async_step_calendars()
        assert result["step_id"] == "calendars"

    async def test_calendars_invalid_input_shows_errors(self):
        flow = _make_options_flow({})
        flow.hass.states.get.return_value = None
        await flow.async_step_init()
        result = await flow.async_step_calendars({CONF_CALENDAR_ENTITY: "calendar.a", CONF_HOLIDAY_CALENDAR: "calendar.b"})
        assert result["step_id"] == "calendars"
        assert result["errors"]

    async def test_mapping_shows_form_and_accepts_input(self):
        flow = _make_options_flow({CONF_DAY_MODE_MAP: DEFAULT_DAY_MODE_MAP})
        await flow.async_step_init()
        form = await flow.async_step_mapping()
        assert form["step_id"] == "mapping"
        result = await flow.async_step_mapping({"defaults_section": {}, "keywords_section": {}})
        assert result["step_id"] == "menu"

    async def test_mode_switches_shows_form_and_accepts_input(self):
        flow = _make_options_flow({CONF_DAY_MODE_MAP: "home:Home"})
        await flow.async_step_init()
        form = await flow.async_step_mode_switches()
        assert form["step_id"] == "mode_switches"
        result = await flow.async_step_mode_switches({"schedulers_home": "switch.a"})
        assert result["step_id"] == "menu"
        assert flow._data[CONF_SCHEDULERS_PER_MODE] == {"home": ["switch.a"]}

    async def test_covers_shows_form_and_accepts_input(self):
        flow = _make_options_flow({})
        await flow.async_step_init()
        form = await flow.async_step_covers()
        assert form["step_id"] == "covers"
        result = await flow.async_step_covers({CONF_COVER_ENTITIES: ["cover.a"]})
        assert result["step_id"] == "covers_menu"
        assert flow._data[CONF_COVER_ENTITIES] == ["cover.a"]

    async def test_daily_cover_schedule_shows_form(self):
        flow = _make_options_flow({CONF_DAY_MODE_MAP: "home:Home"})
        await flow.async_step_init()
        form = await flow.async_step_daily_cover_schedule()
        assert form["step_id"] == "daily_cover_schedule"


def marked(result) -> set[str]:
    """Return the menu entries marked as changed and not saved yet."""
    placeholders = result["description_placeholders"]
    return {key for key, value in placeholders.items() if key.startswith("changed_") and value}


class TestPendingChanges:
    """The menu marks the entries whose section was changed and not saved yet.

    The mark is a symbol, not a section name: the flow only knows the language
    of the instance, not that of the person's profile, so a translated name
    could be in the wrong language.
    """

    async def test_nothing_pending_when_the_options_open(self):
        flow = _make_options_flow({CONF_CALENDAR_ENTITY: "calendar.a"})
        result = await flow.async_step_init()
        assert marked(result) == set()

    async def test_a_changed_section_is_marked(self):
        flow = _make_options_flow({CONF_CALENDAR_ENTITY: "calendar.a", CONF_DAY_MODE_MAP: "home:Home"})
        await flow.async_step_init()
        result = await flow.async_step_mode_switches({"mode_home": {"schedulers_home": ["switch.a"]}})
        assert marked(result) == {"changed_mode_switches"}
        assert result["description_placeholders"]["changed_mode_switches"] == cf.PENDING_MARK

    async def test_resubmitting_the_same_values_changes_nothing(self):
        flow = _make_options_flow(
            {
                CONF_CALENDAR_ENTITY: "calendar.a",
                CONF_HOLIDAY_CALENDAR: "calendar.b",
            }
        )
        await flow.async_step_init()
        result = await flow.async_step_calendars(
            {CONF_CALENDAR_ENTITY: "calendar.a", CONF_HOLIDAY_CALENDAR: "calendar.b"}
        )
        assert marked(result) == set()

    async def test_a_cleared_field_never_set_is_not_a_change(self):
        flow = _make_options_flow({CONF_CALENDAR_ENTITY: "calendar.a"})
        await flow.async_step_init()
        result = await flow.async_step_covers({CONF_COVER_ENTITIES: []})
        assert marked(result) == set()

    async def test_the_covers_entry_is_marked_with_its_section(self):
        flow = _make_options_flow({CONF_CALENDAR_ENTITY: "calendar.a"})
        await flow.async_step_init()
        await flow.async_step_cover_item_add({CONF_ITEM_COVER: "cover.a"})
        result = await flow.async_step_menu()
        assert marked(result) == {"changed_cover_items", "changed_covers_menu"}

    async def test_every_marker_is_filled_and_used_by_the_translations(self):
        flow = _make_options_flow({CONF_CALENDAR_ENTITY: "calendar.a"})
        await flow.async_step_init()
        menu = await flow.async_step_menu()
        covers_menu = await flow.async_step_covers_menu()
        for category in ("config", "options"):
            for lang in ("en", "fr"):
                steps = _translations(lang)[category]["step"]
                for step, result in (("menu", menu), ("covers_menu", covers_menu)):
                    texts = json_dumps(steps[step])
                    used = set(re.findall(r"\{(changed_\w+)\}", texts))
                    assert used, (category, lang, step)
                    assert used <= set(result["description_placeholders"]), (category, lang, step)


# ---------------------------------------------------------------------------
# Individual covers (add / remove one cover + its optional window sensor)
# ---------------------------------------------------------------------------

class TestCoverItemHelpers:
    """_cover_items* helpers: normalize, summarize, add/update and remove."""

    def test_drops_entries_without_a_cover(self):
        data = {CONF_DAILY_COVER_ITEMS: [{"cover": "cover.a"}, {"window_sensor": "binary_sensor.b"}, "junk"]}
        assert cf._cover_items(data) == [{"cover": "cover.a"}]

    def test_summary_lists_each_cover_with_its_roles_and_sensor(self):
        data = {
            CONF_DAILY_COVER_ITEMS: [
                {"cover": "cover.a", "window_sensor": "binary_sensor.b"},
                {"cover": "cover.c", "window_sensor": ""},
            ],
            CONF_COVER_ENTITIES: ["cover.c", "cover.d"],
        }
        assert cf._cover_items_summary(data).splitlines() == [
            "- **cover.a** 🕒 · 🪟 binary_sensor.b",
            "- **cover.c** 🕒 🌡️",
            "- **cover.d** 🌡️",
        ]

    def test_summary_shows_the_my_button(self):
        data = {CONF_DAILY_COVER_ITEMS: [{"cover": "cover.a", "window_sensor": "", "my_button": "button.my_a"}]}
        assert cf._cover_items_summary(data) == "- **cover.a** 🕒 · My: button.my_a"

    def test_summary_uses_the_given_names(self):
        data = {CONF_DAILY_COVER_ITEMS: [{"cover": "cover.a", "window_sensor": "binary_sensor.b"}]}
        names = {"cover.a": "Volet bureau", "binary_sensor.b": "Fenêtre bureau"}
        assert cf._cover_items_summary(data, names.get) == "- **Volet bureau** 🕒 · 🪟 Fenêtre bureau"

    def test_summary_when_nothing_configured(self):
        assert cf._cover_items_summary({}) == "—"

    def test_menu_offers_edit_and_remove_only_when_covers_exist(self):
        assert cf._cover_items_menu_options({}) == ["cover_item_add", "covers_menu"]
        assert cf._cover_items_menu_options({CONF_COVER_ENTITIES: ["cover.a"]}) == [
            "cover_item_add",
            "cover_item_pick",
            "cover_item_remove",
            "covers_menu",
        ]

    def test_add_appends_a_new_cover(self):
        data = {CONF_DAILY_COVER_ITEMS: [{"cover": "cover.a", "window_sensor": ""}]}
        result = cf._apply_cover_item_add({"cover": "cover.b", "window_sensor": "binary_sensor.b"}, data)
        assert result == {
            CONF_DAILY_COVER_ITEMS: [
                {"cover": "cover.a", "window_sensor": ""},
                {"cover": "cover.b", "window_sensor": "binary_sensor.b", "my_button": ""},
            ],
            CONF_COVER_ENTITIES: [],
        }

    def test_re_adding_a_cover_updates_it_in_place(self):
        data = {
            CONF_DAILY_COVER_ITEMS: [
                {"cover": "cover.a", "window_sensor": "binary_sensor.old"},
                {"cover": "cover.b", "window_sensor": ""},
            ]
        }
        result = cf._apply_cover_item_add({"cover": "cover.a", "my_button": "button.new"}, data)
        assert result[CONF_DAILY_COVER_ITEMS] == [
            {"cover": "cover.a", "window_sensor": "", "my_button": "button.new"},
            {"cover": "cover.b", "window_sensor": ""},
        ]

    def test_the_roles_put_the_cover_in_each_list(self):
        result = cf._apply_cover_item_add({"cover": "cover.a", "daily": False, "heat_protection": True}, {})
        assert result == {CONF_DAILY_COVER_ITEMS: [], CONF_COVER_ENTITIES: ["cover.a"]}
        both = cf._apply_cover_item_add({"cover": "cover.a", "daily": True, "heat_protection": True}, {})
        assert both == {
            CONF_DAILY_COVER_ITEMS: [{"cover": "cover.a", "window_sensor": "", "my_button": ""}],
            CONF_COVER_ENTITIES: ["cover.a"],
        }

    def test_unticking_a_role_takes_the_cover_out_of_its_list(self):
        data = {CONF_DAILY_COVER_ITEMS: [{"cover": "cover.a"}], CONF_COVER_ENTITIES: ["cover.a", "cover.b"]}
        result = cf._apply_cover_item_add({"cover": "cover.a", "daily": True, "heat_protection": False}, data)
        assert result[CONF_COVER_ENTITIES] == ["cover.b"]

    def test_a_cover_needs_a_role(self):
        assert cf._validate_cover_roles({"daily": False, "heat_protection": False}) == {"base": "no_cover_role"}
        assert cf._validate_cover_roles({"daily": True}) == {}

    def test_remove_drops_the_selected_covers_from_both_lists(self):
        data = {
            CONF_DAILY_COVER_ITEMS: [
                {"cover": "cover.a", "window_sensor": ""},
                {"cover": "cover.b", "window_sensor": ""},
            ],
            CONF_COVER_ENTITIES: ["cover.a", "cover.c"],
        }
        assert cf._apply_cover_item_remove({"remove_covers": ["cover.a"]}, data) == {
            CONF_DAILY_COVER_ITEMS: [{"cover": "cover.b", "window_sensor": ""}],
            CONF_COVER_ENTITIES: ["cover.c"],
        }

    def test_remove_with_nothing_selected_keeps_everything(self):
        data = {CONF_DAILY_COVER_ITEMS: [{"cover": "cover.a", "window_sensor": ""}]}
        assert cf._apply_cover_item_remove({}, data) == {
            CONF_DAILY_COVER_ITEMS: [{"cover": "cover.a", "window_sensor": ""}],
            CONF_COVER_ENTITIES: [],
        }

    def test_add_schema_has_a_required_cover_its_roles_and_two_optional_fields(self):
        schema = cf._cover_item_add_schema()
        markers = {marker.schema: marker for marker in schema.schema}
        assert list(markers) == ["cover", "daily", "heat_protection", "window_sensor", "my_button"]
        assert isinstance(markers["cover"], vol.Required)
        assert markers["daily"].default() is True
        assert markers["heat_protection"].default() is False

    def test_remove_schema_offers_every_configured_cover(self):
        data = {
            CONF_DAILY_COVER_ITEMS: [
                {"cover": "cover.a", "window_sensor": "binary_sensor.b"},
                {"cover": "cover.c", "window_sensor": ""},
            ]
        }
        data[CONF_COVER_ENTITIES] = ["cover.e"]
        schema = cf._cover_item_remove_schema(_make_hass(), data)
        (marker,) = schema.schema
        assert marker.schema == "remove_covers"
        options = schema.schema[marker].config["options"]
        assert [option["value"] for option in options] == ["cover.a", "cover.c", "cover.e"]


class TestConfigFlowCoverItemSteps:
    """async_step_cover_item*: menu, add and remove all return to the cover-item menu."""

    async def test_menu_lists_configured_covers(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        flow._data[CONF_DAILY_COVER_ITEMS] = [{"cover": "cover.a", "window_sensor": "binary_sensor.b"}]
        result = await flow.async_step_cover_items()
        assert result["step_id"] == "cover_items"
        assert result["menu_options"] == ["cover_item_add", "cover_item_pick", "cover_item_remove", "covers_menu"]
        assert "cover.a" in result["description_placeholders"]["covers"]

    async def test_add_shows_form_then_stores_the_cover(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        form = await flow.async_step_cover_item_add()
        assert form["step_id"] == "cover_item_add"

        result = await flow.async_step_cover_item_add(
            {"cover": "cover.chambre", "window_sensor": "binary_sensor.fenetre_chambre"}
        )
        assert result["step_id"] == "cover_items"
        assert flow._data[CONF_DAILY_COVER_ITEMS] == [
            {"cover": "cover.chambre", "window_sensor": "binary_sensor.fenetre_chambre", "my_button": ""}
        ]

    async def test_remove_shows_form_then_drops_the_cover(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        flow._data[CONF_DAILY_COVER_ITEMS] = [{"cover": "cover.chambre", "window_sensor": ""}]
        form = await flow.async_step_cover_item_remove()
        assert form["step_id"] == "cover_item_remove"

        result = await flow.async_step_cover_item_remove({"remove_covers": ["cover.chambre"]})
        assert result["step_id"] == "cover_items"
        assert flow._data[CONF_DAILY_COVER_ITEMS] == []


class TestOptionsFlowCoverItemSteps:
    """The options flow exposes the same individual-cover steps, seeded from the entry."""

    async def test_menu_and_add_round_trip(self):
        flow = _make_options_flow({CONF_DAILY_COVER_ITEMS: [{"cover": "cover.a", "window_sensor": ""}]})
        await flow.async_step_init()

        menu = await flow.async_step_cover_items()
        assert menu["menu_options"] == ["cover_item_add", "cover_item_pick", "cover_item_remove", "covers_menu"]

        result = await flow.async_step_cover_item_add(
            {"cover": "cover.b", "window_sensor": "binary_sensor.b"}
        )
        assert result["step_id"] == "cover_items"
        assert flow._data[CONF_DAILY_COVER_ITEMS] == [
            {"cover": "cover.a", "window_sensor": ""},
            {"cover": "cover.b", "window_sensor": "binary_sensor.b", "my_button": ""},
        ]

    async def test_remove_clears_the_list(self):
        flow = _make_options_flow({CONF_DAILY_COVER_ITEMS: [{"cover": "cover.a", "window_sensor": ""}]})
        await flow.async_step_init()
        result = await flow.async_step_cover_item_remove({"remove_covers": ["cover.a"]})
        assert result["step_id"] == "cover_items"
        assert flow._data[CONF_DAILY_COVER_ITEMS] == []


class TestEditingACover:
    """cover_item_pick then cover_item_edit: change one cover's sensor and My button."""

    def _flow(self) -> cf.HomeShiftConfigFlow:
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        flow._data[CONF_DAILY_COVER_ITEMS] = [
            {"cover": "cover.a", "window_sensor": "binary_sensor.a", "my_button": ""},
            {"cover": "cover.b", "window_sensor": "", "my_button": ""},
        ]
        return flow

    async def test_pick_offers_the_configured_covers(self):
        flow = self._flow()
        form = await flow.async_step_cover_item_pick()
        assert form["step_id"] == "cover_item_pick"
        (selector_,) = _fields(form["data_schema"]).values()
        assert [option["value"] for option in selector_.config["options"]] == ["cover.a", "cover.b"]

    async def test_the_edit_form_is_prefilled(self):
        flow = self._flow()
        form = await flow.async_step_cover_item_pick({CONF_ITEM_COVER: "cover.a"})
        assert form["step_id"] == "cover_item_edit"
        markers = _markers(form["data_schema"])
        assert set(markers) == {"daily", "heat_protection", "window_sensor", "my_button"}
        assert markers["window_sensor"].description == {"suggested_value": "binary_sensor.a"}
        assert markers["my_button"].default is vol.UNDEFINED
        assert markers["daily"].default() is True
        assert markers["heat_protection"].default() is False

    async def test_saving_updates_only_that_cover(self):
        flow = self._flow()
        await flow.async_step_cover_item_pick({CONF_ITEM_COVER: "cover.a"})
        result = await flow.async_step_cover_item_edit({"my_button": "button.my_a"})
        assert result["step_id"] == "cover_items"
        assert flow._data[CONF_DAILY_COVER_ITEMS] == [
            {"cover": "cover.a", "window_sensor": "", "my_button": "button.my_a"},
            {"cover": "cover.b", "window_sensor": "", "my_button": ""},
        ]


# ---------------------------------------------------------------------------
# Optional entity fields must not default to "" (an EntitySelector rejects it)
# ---------------------------------------------------------------------------

class TestEntityFieldsAreNeverEmptyByDefault:
    """An EntitySelector validates its value as an entity id, so a field left
    at default="" renders with "Entity is neither a valid entity ID nor a
    valid UUID" before the user has touched anything.
    """

    def _markers(self, schema) -> dict:
        return _markers(schema)

    def test_add_cover_optional_fields_have_no_default(self):
        markers = self._markers(cf._cover_item_add_schema())
        for key in ("window_sensor", "my_button"):
            assert markers[key].default is vol.UNDEFINED, key

    def test_cover_step_entity_fields_have_no_default_when_unset(self):
        markers = self._markers(cf._covers_schema(_make_hass(), {}))
        for key in ("cover_temp_sensor", "cover_my_button", "cover_weather_entity"):
            assert markers[key].default is vol.UNDEFINED, key

    def test_cover_step_entity_fields_suggest_the_stored_value(self):
        data = {
            "cover_temp_sensor": "sensor.temp",
            "cover_my_button": "button.my",
            "cover_weather_entity": "weather.home",
        }
        markers = self._markers(cf._covers_schema(_make_hass(), data))
        for key, value in data.items():
            assert markers[key].default is vol.UNDEFINED, key
            assert markers[key].description == {"suggested_value": value}, key

    def test_calendar_fields_have_no_default_on_first_setup(self):
        """The very first Calendars form must not open on two error boxes."""
        markers = self._markers(cf._calendars_schema({}))
        for key in (CONF_CALENDAR_ENTITY, CONF_HOLIDAY_CALENDAR):
            assert markers[key].default is vol.UNDEFINED, key
            assert isinstance(markers[key], vol.Required), key

    def test_calendar_fields_suggest_the_stored_value(self):
        data = {CONF_CALENDAR_ENTITY: "calendar.a", CONF_HOLIDAY_CALENDAR: "calendar.b"}
        markers = self._markers(cf._calendars_schema(data))
        assert markers[CONF_CALENDAR_ENTITY].description == {"suggested_value": "calendar.a"}
        assert markers[CONF_HOLIDAY_CALENDAR].description == {"suggested_value": "calendar.b"}


class TestClearingAnOptionalEntityField:
    """A cleared field is absent from the submitted data — it must not silently
    keep its previous value."""

    async def test_cleared_cover_entities_are_stored_as_empty(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        flow._data.update(
            {
                CONF_COVER_TEMP_SENSOR: "sensor.temp",
                "cover_my_button": "button.my",
                "cover_weather_entity": "weather.home",
            }
        )

        # the user cleared all three and submitted
        result = await flow.async_step_covers({CONF_COVER_ENTITIES: ["cover.salon"]})

        assert result["step_id"] == "covers_menu"
        assert flow._data[CONF_COVER_TEMP_SENSOR] == ""
        assert flow._data["cover_my_button"] == ""
        assert flow._data["cover_weather_entity"] == ""
        assert flow._data[CONF_COVER_ENTITIES] == ["cover.salon"]

    async def test_submitted_values_still_win(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        await flow.async_step_covers({CONF_COVER_TEMP_SENSOR: "sensor.new"})
        assert flow._data[CONF_COVER_TEMP_SENSOR] == "sensor.new"

    async def test_add_cover_without_optional_fields_stores_empty_strings(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        await flow.async_step_cover_item_add({CONF_ITEM_COVER: "cover.chambre"})
        assert flow._data[CONF_DAILY_COVER_ITEMS] == [
            {"cover": "cover.chambre", "window_sensor": "", "my_button": ""}
        ]


class TestCloseTimePreview:
    """_close_time_preview: the two candidate closing times shown in the form."""

    def _hass(self, latitude=48.85, longitude=2.35):
        hass = _make_hass()
        hass.data = {}
        hass.config.latitude = latitude
        hass.config.longitude = longitude
        hass.config.time_zone = "Europe/Paris"
        hass.config.elevation = 0
        sun = MagicMock()
        sun.attributes = {"next_setting": "2026-07-01T19:30:00+00:00"}
        hass.states.get.side_effect = lambda eid: sun if eid == "sun.sun" else MagicMock()
        return hass

    def test_the_time_is_rendered_as_hh_mm(self):
        preview = cf._close_time_preview(self._hass(), {})
        assert re.fullmatch(r"\d{2}:\d{2}", preview["close_at_elevation"])

    def test_the_configured_elevation_is_echoed_back(self):
        """The form text names the value the time was computed from."""
        preview = cf._close_time_preview(
            self._hass(), {CONF_DAILY_COVER_CLOSE_ELEVATION: -2.5}
        )
        assert preview["close_elevation"] == "-2.5"

    def test_an_unreachable_elevation_renders_a_placeholder(self):
        """Polar summer: no time to show, but the form must still render."""
        hass = self._hass(latitude=78.2, longitude=15.6)
        with patch("custom_components.homeshift.config_flow.dt_util") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 6, 21, 12, 0, 0)
            preview = cf._close_time_preview(hass, {})
        assert preview["close_at_elevation"] == "--:--"

    def test_a_corrupted_setting_falls_back_to_the_default(self):
        preview = cf._close_time_preview(
            self._hass(), {CONF_DAILY_COVER_CLOSE_ELEVATION: "y"}
        )
        assert preview["close_elevation"] == f"{DEFAULT_DAILY_COVER_CLOSE_ELEVATION:g}"


class TestCloseElevationField:
    """The evening close is configured by one field and one field only."""

    def _marker(self, data):
        schema = cf._daily_cover_schema(_make_hass(), data)
        return _markers(schema)[CONF_DAILY_COVER_CLOSE_ELEVATION]

    def test_the_retired_settings_are_gone_from_the_form(self):
        """The minute offset and the trigger choice no longer exist."""
        schema = cf._daily_cover_schema(_make_hass(), {CONF_DAY_MODE_MAP: DEFAULT_DAY_MODE_MAP})
        field_names = set(_markers(schema))

        assert "daily_cover_close_offset_minutes" not in field_names
        assert "daily_cover_close_mode" not in field_names

    def test_it_defaults_to_the_recommended_value(self):
        assert self._marker({}).default() == DEFAULT_DAILY_COVER_CLOSE_ELEVATION

    def test_the_stored_value_is_preselected(self):
        assert self._marker({CONF_DAILY_COVER_CLOSE_ELEVATION: -4.5}).default() == -4.5

    def test_the_range_covers_every_retired_offset(self):
        """+-120 min around sunset spans roughly +21..-22° at mid latitude."""
        schema = cf._daily_cover_schema(_make_hass(), {})
        config = next(
            validator
            for marker, validator in _fields(schema).items()
            if marker.schema == CONF_DAILY_COVER_CLOSE_ELEVATION
        ).config

        assert config["min"] == CLOSE_ELEVATION_MIN <= -22
        assert config["max"] == CLOSE_ELEVATION_MAX >= 21


class TestDailyCoverScheduleStepShowsThePreview:
    """Both flows hand the estimated closing times to the form description."""

    async def test_config_flow_passes_the_placeholders(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        result = await flow.async_step_daily_cover_schedule()
        assert set(result["description_placeholders"]) >= {
            "close_elevation",
            "close_at_elevation",
            "name_home",
        }

    async def test_options_flow_passes_the_placeholders(self):
        flow = _make_options_flow({CONF_DAY_MODE_MAP: "home:Home"})
        await flow.async_step_init()
        result = await flow.async_step_daily_cover_schedule()
        assert "close_at_elevation" in result["description_placeholders"]

    async def test_the_chosen_elevation_is_stored(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        flow._data[CONF_DAY_MODE_MAP] = "home:Home"
        await flow.async_step_daily_cover_schedule(
            {
                CONF_DAILY_COVER_CLOSE_ELEVATION: -3.5,
                "daily_open_time_home": "08:30",
            }
        )
        assert flow._data[CONF_DAILY_COVER_CLOSE_ELEVATION] == -3.5


def _located_hass(latitude: float, longitude: float, time_zone: str = "Europe/Paris") -> MagicMock:
    """A hass carrying a real location, for the astral-backed helpers."""
    hass = _make_hass()
    hass.data = {}
    hass.config.latitude = latitude
    hass.config.longitude = longitude
    hass.config.time_zone = time_zone
    hass.config.elevation = 0
    return hass


class TestValidateCloseElevation:
    """An elevation outside the sun's yearly range is caught in the form."""

    def _errors(self, hass, elevation):
        return cf._validate_close_elevation(
            hass, {CONF_DAILY_COVER_CLOSE_ELEVATION: elevation}
        )

    def test_every_offered_value_is_valid_at_mid_latitude(self):
        """At 43°N the sun sweeps the whole selector range every day of the year."""
        hass = _located_hass(43.45, 5.47)
        for elevation in (-18, -6, -2, 0, 2, 10):
            assert self._errors(hass, elevation) == {}, elevation

    def test_a_high_positive_value_is_rejected_further_north(self):
        """At 60°N the midwinter sun never climbs to 10°."""
        errors = self._errors(_located_hass(59.9, 10.75, "Europe/Oslo"), 10)

        assert errors == {"base": "elevation_unreachable"}

    def test_the_polar_day_rejects_a_below_horizon_value(self):
        """Above the polar circle the June sun never sets at all."""
        errors = self._errors(_located_hass(78.2, 15.6, "Arctic/Longyearbyen"), -2)

        assert errors == {"base": "elevation_unreachable"}

    def test_a_submission_without_the_field_is_not_validated(self):
        """Another step's input must not be judged on a value it never sent."""
        hass = _located_hass(78.2, 15.6, "Arctic/Longyearbyen")

        assert cf._validate_close_elevation(hass, {"daily_open_time_home": "sunrise"}) == {}


class TestOpenElevationField:
    """The morning opening has its own elevation, validated like the close one."""

    def test_the_field_is_offered_with_the_default(self):
        schema = cf._daily_cover_schema(_make_hass(), {CONF_DAY_MODE_MAP: DEFAULT_DAY_MODE_MAP})
        marker = _markers(schema)[CONF_DAILY_COVER_OPEN_ELEVATION]

        assert marker.default() == DEFAULT_DAILY_COVER_OPEN_ELEVATION

    def test_the_field_shows_the_stored_value(self):
        schema = cf._daily_cover_schema(
            _make_hass(), {CONF_DAY_MODE_MAP: DEFAULT_DAY_MODE_MAP, CONF_DAILY_COVER_OPEN_ELEVATION: 2.5}
        )

        assert _markers(schema)[CONF_DAILY_COVER_OPEN_ELEVATION].default() == 2.5

    def test_every_usual_value_is_valid_at_mid_latitude(self):
        hass = _located_hass(43.45, 5.47)
        for elevation in (-6, -4, -0.5, 0, 2, 10):
            assert cf._validate_open_elevation(hass, {CONF_DAILY_COVER_OPEN_ELEVATION: elevation}) == {}, elevation

    def test_the_polar_day_rejects_a_below_horizon_value(self):
        hass = _located_hass(78.2, 15.6, "Arctic/Longyearbyen")

        errors = cf._validate_open_elevation(hass, {CONF_DAILY_COVER_OPEN_ELEVATION: -0.5})

        assert errors == {"base": "open_elevation_unreachable"}

    def test_a_submission_without_the_field_is_not_validated(self):
        hass = _located_hass(78.2, 15.6, "Arctic/Longyearbyen")

        assert cf._validate_open_elevation(hass, {"daily_open_time_home": "sunrise"}) == {}

    async def test_the_step_rejects_an_unreachable_open_elevation(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _located_hass(59.9, 10.75, "Europe/Oslo")
        flow._data[CONF_DAY_MODE_MAP] = "home:Home"

        result = await flow.async_step_daily_cover_schedule(
            {CONF_DAILY_COVER_CLOSE_ELEVATION: -2.0, CONF_DAILY_COVER_OPEN_ELEVATION: 10.0, "daily_open_time_home": "sunrise"}
        )

        assert result["errors"] == {"base": "open_elevation_unreachable"}
        assert CONF_DAILY_COVER_OPEN_ELEVATION not in flow._data

    async def test_a_valid_open_elevation_is_stored(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _located_hass(43.45, 5.47)
        flow._data[CONF_DAY_MODE_MAP] = "home:Home"

        result = await flow.async_step_daily_cover_schedule(
            {CONF_DAILY_COVER_CLOSE_ELEVATION: -2.0, CONF_DAILY_COVER_OPEN_ELEVATION: 2.0, "daily_open_time_home": "sunrise"}
        )

        assert result["step_id"] == "covers_menu"
        assert flow._data[CONF_DAILY_COVER_OPEN_ELEVATION] == 2.0


class TestDailyCoverScheduleStepRejectsAnUnreachableElevation:
    """Both flows surface the error on the field instead of storing the value."""

    def _polar_hass(self):
        return _located_hass(78.2, 15.6, "Arctic/Longyearbyen")

    def _input(self):
        return {
            CONF_DAILY_COVER_CLOSE_ELEVATION: -2.0,
            "daily_open_time_home": "sunrise",
        }

    async def test_the_form_comes_back_with_the_error(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = self._polar_hass()
        flow._data[CONF_DAY_MODE_MAP] = "home:Home"

        result = await flow.async_step_daily_cover_schedule(self._input())

        assert result["step_id"] == "daily_cover_schedule"
        assert result["errors"] == {"base": "elevation_unreachable"}

    async def test_nothing_is_stored(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = self._polar_hass()
        flow._data[CONF_DAY_MODE_MAP] = "home:Home"

        await flow.async_step_daily_cover_schedule(self._input())

        assert CONF_DAILY_COVER_CLOSE_ELEVATION not in flow._data
        assert CONF_DAILY_COVER_OPEN_TIME_MAP not in flow._data

    async def test_the_rejected_form_still_shows_what_was_typed(self):
        """Re-rendering from the stored data would wipe the whole screen."""
        flow = cf.HomeShiftConfigFlow()
        flow.hass = self._polar_hass()
        flow._data[CONF_DAY_MODE_MAP] = "home:Home"

        result = await flow.async_step_daily_cover_schedule(self._input())

        defaults = {
            name: marker.default()
            for name, marker in _markers(result["data_schema"]).items()
            if marker.default is not vol.UNDEFINED
        }
        assert defaults[CONF_DAILY_COVER_CLOSE_ELEVATION] == -2.0
        assert defaults["daily_open_time_home"] == "sunrise"

    async def test_a_valid_elevation_goes_through(self):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _located_hass(43.45, 5.47)
        flow._data[CONF_DAY_MODE_MAP] = "home:Home"

        result = await flow.async_step_daily_cover_schedule(self._input())

        assert result["step_id"] == "covers_menu"
        assert flow._data[CONF_DAILY_COVER_CLOSE_ELEVATION] == -2.0

    async def test_the_options_flow_validates_too(self):
        flow = _make_options_flow({CONF_DAY_MODE_MAP: "home:Home"})
        flow.hass = self._polar_hass()
        flow.hass.config_entries.async_get_known_entry.return_value = MagicMock(
            data={CONF_DAY_MODE_MAP: "home:Home"}, options={}
        )
        await flow.async_step_init()

        result = await flow.async_step_daily_cover_schedule(self._input())

        assert result["errors"] == {"base": "elevation_unreachable"}

class TestDailyCoverScheduleStepRejectsAnUnreadableOpenTime:
    """An opening time the schedule cannot read would leave the covers shut without a word."""

    async def _submit(self, value: str):
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        flow._data[CONF_DAY_MODE_MAP] = "home:Home, work:Work"
        result = await flow.async_step_daily_cover_schedule(
            {"open_section": {"daily_open_time_home": "sunrise", "daily_open_time_work": value}}
        )
        return flow, result

    @pytest.mark.parametrize("value", ["8h30", "25:00", "08:30 AM", "8", "sunset", ""])
    async def test_it_is_refused_and_shown_again(self, value):
        flow, result = await self._submit(value)

        assert result["step_id"] == "daily_cover_schedule"
        assert result["errors"] == {"base": "invalid_open_time"}
        assert CONF_DAILY_COVER_OPEN_TIME_MAP not in flow._data

    async def test_what_was_typed_is_still_there(self):
        _flow, result = await self._submit("8h30")

        assert _markers(result["data_schema"])["daily_open_time_work"].default() == "8h30"

    @pytest.mark.parametrize("value", ["sunrise", "skip", "Skip", "08:30", "8:30", " 08:30 ", "08:30:15"])
    async def test_what_the_schedule_reads_is_accepted(self, value):
        flow, result = await self._submit(value)

        assert result["step_id"] == "covers_menu"
        assert CONF_DAILY_COVER_OPEN_TIME_MAP in flow._data

    @pytest.mark.parametrize("language", ["en", "fr"])
    def test_the_message_is_translated_in_both_flows(self, language):
        path = Path(cf.__file__).parent / "translations" / f"{language}.json"
        translations = json.loads(path.read_text(encoding="utf-8"))

        assert translations["config"]["error"]["invalid_open_time"]
        assert translations["options"]["error"]["invalid_open_time"]


# ---------------------------------------------------------------------------
# Heat pump auto start/stop
# ---------------------------------------------------------------------------

SALON_SWITCH = "switch.salon_enable_auto_start_stop"


def _heat_pump_input(**overrides) -> dict:
    values = {
        "switch": SALON_SWITCH,
        "threshold_heating": 19,
    }
    values.update(overrides)
    return values


class TestHeatPumpSteps:
    """heat_pumps menu, add, pick/edit and remove."""

    def _flow(self) -> cf.HomeShiftConfigFlow:
        flow = cf.HomeShiftConfigFlow()
        flow.hass = _make_hass()
        return flow

    async def test_the_menu_only_offers_add_until_there_is_one(self):
        flow = self._flow()
        result = await flow.async_step_heat_pumps()
        assert result["menu_options"] == ["heat_pump_add", "menu"]

    async def test_the_add_form_has_one_threshold_per_thermostat_mode(self):
        flow = self._flow()
        form = await flow.async_step_heat_pump_add()
        markers = _markers(form["data_schema"])
        assert set(markers) == {
            "switch",
            "climate",
            "threshold_heating",
            "threshold_cooling",
            "threshold_ventilation",
        }
        assert isinstance(markers["switch"], vol.Required)
        assert isinstance(markers["threshold_heating"], vol.Optional)

    async def test_adding_stores_the_item_and_lists_it(self):
        flow = self._flow()
        result = await flow.async_step_heat_pump_add(_heat_pump_input(threshold_cooling=24.5))
        assert result["step_id"] == "heat_pumps"
        assert flow._data["auto_start_stop_items"] == [
            {
                "switch": SALON_SWITCH,
                "climate": "climate.salon",
                "setpoint_thresholds": {"heating": 19.0, "cooling": 24.5},
            }
        ]
        assert result["menu_options"] == ["heat_pump_add", "heat_pump_pick", "heat_pump_remove", "menu"]
        assert "Heating ≥ 19 °C, Cooling ≤ 24.5 °C" in result["description_placeholders"]["heat_pumps"]

    async def test_an_explicit_climate_wins(self):
        flow = self._flow()
        await flow.async_step_heat_pump_add(_heat_pump_input(climate="climate.other"))
        (item,) = flow._data["auto_start_stop_items"]
        assert item["climate"] == "climate.other"

    async def test_an_empty_mode_is_not_stored(self):
        flow = self._flow()
        await flow.async_step_heat_pump_add(_heat_pump_input(threshold_cooling=None))
        (item,) = flow._data["auto_start_stop_items"]
        assert item["setpoint_thresholds"] == {"heating": 19.0}

    def test_the_summary_lists_each_climate_with_its_thresholds(self):
        data = {
            "auto_start_stop_items": [
                {"switch": SALON_SWITCH, "setpoint_thresholds": {"heating": 19.0, "cooling": 24.0}},
                {"switch": "switch.cave", "setpoint_thresholds": {"heating": 17.5}},
            ]
        }
        names = {SALON_SWITCH: "Salon Enable auto start/stop", "switch.cave": "Cave"}
        assert cf._heat_pumps_summary(data, names.get) == (
            "- **Salon** · Heating ≥ 19 °C, Cooling ≤ 24 °C\n- **Cave** · Heating ≥ 17.5 °C"
        )

    async def test_at_least_one_threshold_is_needed(self):
        flow = self._flow()
        result = await flow.async_step_heat_pump_add(_heat_pump_input(threshold_heating=None))
        assert result["type"] == "form"
        assert result["errors"] == {"threshold_heating": "no_threshold"}
        assert "auto_start_stop_items" not in flow._data

    async def test_a_climate_is_needed_to_read_the_setpoint(self):
        flow = self._flow()
        result = await flow.async_step_heat_pump_add(_heat_pump_input(switch="switch.custom"))
        assert result["type"] == "form"
        assert result["errors"] == {"climate": "no_climate"}
        assert "auto_start_stop_items" not in flow._data
        markers = _markers(result["data_schema"])
        assert markers["threshold_heating"].description == {"suggested_value": 19}

    async def test_editing_prefills_then_updates_in_place(self):
        flow = self._flow()
        await flow.async_step_heat_pump_add(_heat_pump_input())
        form = await flow.async_step_heat_pump_pick({"switch": SALON_SWITCH})
        assert form["step_id"] == "heat_pump_edit"
        markers = _markers(form["data_schema"])
        assert "switch" not in markers
        assert markers["threshold_heating"].description == {"suggested_value": 19.0}

        edit = _heat_pump_input(threshold_heating=20.5, threshold_cooling=25)
        del edit["switch"]
        await flow.async_step_heat_pump_edit(edit)
        (item,) = flow._data["auto_start_stop_items"]
        assert item["setpoint_thresholds"] == {"heating": 20.5, "cooling": 25.0}

    async def test_removing_drops_the_item(self):
        flow = self._flow()
        await flow.async_step_heat_pump_add(_heat_pump_input())
        result = await flow.async_step_heat_pump_remove({"remove_switches": [SALON_SWITCH]})
        assert result["step_id"] == "heat_pumps"
        assert flow._data["auto_start_stop_items"] == []

    async def test_every_placeholder_and_field_is_translated(self):
        flow = self._flow()
        await flow.async_step_heat_pump_add(_heat_pump_input())
        results = {
            "heat_pumps": await flow.async_step_heat_pumps(),
            "heat_pump_add": await flow.async_step_heat_pump_add(),
            "heat_pump_edit": await flow.async_step_heat_pump_pick({"switch": SALON_SWITCH}),
        }
        for step, result in results.items():
            given = set(result["description_placeholders"])
            fields = set(_markers(result["data_schema"])) if result["type"] == "form" else set()
            for lang in ("en", "fr"):
                for category in ("config", "options"):
                    texts = _translations(lang)[category]["step"][step]
                    used = set(re.findall(r"\{(\w+)\}", json_dumps(texts)))
                    assert used <= given, (step, lang, category, used - given)
                    assert fields <= set(texts.get("data", {})), (step, lang, category)
        for lang in ("en", "fr"):
            for category in ("config", "options"):
                errors = _translations(lang)[category]["error"]
                assert {"no_climate", "no_threshold"} <= set(errors)

    async def test_an_added_heat_pump_is_a_pending_change(self):
        flow = _make_options_flow({CONF_CALENDAR_ENTITY: "calendar.a"})
        await flow.async_step_init()
        await flow.async_step_heat_pump_add(_heat_pump_input())
        result = await flow.async_step_menu()
        assert marked(result) == {"changed_heat_pumps"}
        assert result["description_placeholders"]["heat_pump_count"] == "1"


class TestPreviewsAndCurrentValues:
    """What the forms show beside the fields: tomorrow's sunrise opening, a climate's setpoint."""

    def test_sunrise_opening_is_the_rising_sun_at_the_elevation_tomorrow(self):
        hass = _make_hass()
        with (
            patch.object(cf, "sun_time_at_elevation", return_value=time(7, 52)) as mock_at_elevation,
            patch.object(cf.dt_util, "now", return_value=datetime(2026, 11, 7, 15, 0)),
        ):
            preview = cf._open_at_sunrise_preview(hass, {CONF_DAILY_COVER_OPEN_ELEVATION: 2.0})

        assert preview == {"open_elevation": "2", "open_at_sunrise": "07:52"}
        _hass, elevation, on_date = mock_at_elevation.call_args.args
        assert (elevation, on_date) == (2.0, date(2026, 11, 8))
        assert mock_at_elevation.call_args.kwargs == {"rising": True}

    def test_sunrise_opening_is_held_back_to_the_earliest_time(self):
        hass = _make_hass()
        with patch.object(cf, "sun_time_at_elevation", return_value=time(5, 50)):
            preview = cf._open_at_sunrise_preview(hass, {CONF_SUNRISE_EARLIEST: "07:00:00"})

        assert preview == {"open_elevation": f"{DEFAULT_DAILY_COVER_OPEN_ELEVATION:g}", "open_at_sunrise": "07:00"}

    def test_sun_sun_stands_in_when_the_location_cannot_answer(self):
        hass = _make_hass()
        hass.states.get.return_value = _state({"next_rising": "2026-11-07T05:42:00+00:00"})
        with (
            patch.object(cf, "sun_time_at_elevation", return_value=None),
            patch.object(cf.dt_util, "as_local", lambda value: value),
        ):
            assert cf._open_at_sunrise_preview(hass, {CONF_SUNRISE_EARLIEST: "07:00:00"})["open_at_sunrise"] == "07:00"
            assert cf._open_at_sunrise_preview(hass, {CONF_SUNRISE_EARLIEST: "05:00:00"})["open_at_sunrise"] == "05:42"

    def test_sunrise_opening_without_the_sun_entity(self):
        hass = _make_hass()
        hass.states.get.return_value = None
        with patch.object(cf, "sun_time_at_elevation", return_value=None):
            assert cf._open_at_sunrise_preview(hass, {})["open_at_sunrise"] == "--:--"

    def test_the_setpoint_of_the_climate_deduced_from_the_switch(self):
        hass = _make_hass()
        hass.states.get.side_effect = {"climate.salon": _state({"temperature": 17.5})}.get
        assert cf._setpoint_text(hass, None, "switch.salon_enable_auto_start_stop") == "17.5 °C"
        assert cf._setpoint_text(hass, {"climate": "climate.other"}, "switch.salon_enable_auto_start_stop") == "—"
        assert cf._setpoint_text(hass, None, "switch.salon_auto_start_stop_activation") == "17.5 °C"

    async def test_the_edit_form_of_a_climate_shows_its_setpoint(self):
        flow = TestHeatPumpSteps()._flow()
        flow.hass.states.get.side_effect = lambda entity_id: _state(
            {"temperature": 20.5, "friendly_name": "Salon"}
        )
        await flow.async_step_heat_pump_add(_heat_pump_input())
        form = await flow.async_step_heat_pump_pick({"switch": SALON_SWITCH})
        assert form["description_placeholders"]["setpoint"] == "20.5 °C"

    async def test_the_heat_protection_page_names_the_protected_covers(self):
        flow = _make_options_flow({CONF_CALENDAR_ENTITY: "calendar.a", CONF_COVER_ENTITIES: ["cover.a"]})
        flow.hass.states.get.side_effect = lambda entity_id: _state({"friendly_name": "Volet salon"})
        await flow.async_step_init()
        form = await flow.async_step_covers()
        assert form["description_placeholders"]["heat_covers"] == "Volet salon"

    async def test_editing_a_heat_only_cover_keeps_it_out_of_the_daily_list(self):
        flow = _make_options_flow({CONF_CALENDAR_ENTITY: "calendar.a", CONF_COVER_ENTITIES: ["cover.a"]})
        await flow.async_step_init()
        form = await flow.async_step_cover_item_pick({CONF_ITEM_COVER: "cover.a"})
        markers = _markers(form["data_schema"])
        assert (markers["daily"].default(), markers["heat_protection"].default()) == (False, True)
        result = await flow.async_step_cover_item_edit({"daily": False, "heat_protection": False})
        assert result["errors"] == {"base": "no_cover_role"}
