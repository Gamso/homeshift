# Changelog

## 3.1.1

Changes since **3.1.0**.

### 🐛 Fixes

**Covers**
- A cover unavailable at its opening or closing time is no longer forgotten: it moves as soon as it answers, until the evening close for a missed open, and until the next morning for a missed close. Meanwhile, `binary_sensor.homeshift_covers_left_open` lists a cover that could not be closed. See [A cover unavailable at its time](docs/en/covers.md#a-cover-unavailable-at-its-time).
- When one cover fails, only that one is tried again. The others used to get the command again every five minutes, which reopened a cover closed since by hand or against the heat.
- A weather forecast that arrives late no longer closes covers after the evening close, nor closes again a cover reopened by hand.
- An opening time that cannot be read, such as `8h30`, is refused in the options. It used to be saved, and the covers then never opened in that mode.

**Day mode**
- Two mode changes in a row no longer leave the switches of both modes on: the last one wins.
- A switch unavailable when the mode changes is set once it answers, instead of waiting for the next change.
- Restarting Home Assistant during an early switch no longer changes the mode and back. The first restart after this update can still do it once.
- The early switch also works while an event without a mode is running, such as a birthday.
- `sensor.homeshift_next_mode_at` takes the manual override into account, and announces no change during an absence chosen by hand.
- The holiday mode ends at midnight, instead of up to five minutes later.
- The repair about Scheduler schedules acting on a climate disappears once the configuration is fixed, without a restart.

**Card**
- The early switch text no longer gives a wrong start time for a weekend, a day off or an all-day event. `sensor.homeshift_next_mode_at` has a new `event_start` attribute, the real start of an anticipated event.
- The schedules panel no longer stays on "loading" when ha-chauffage's card fails.
- The ventilation animation no longer makes the browser lay the card out on every frame.

## 3.1.0

Changes since **3.0.0**.

### ✨ Features

- **Morning opening by sun elevation.** A day mode set to `sunrise` now opens when the rising sun reaches a **Sun elevation** of your choice (Covers → Opening and closing times), the morning mirror of the evening close. The default, `-0.5°`, is sunrise (one to two minutes earlier), so nothing changes until you set it; **Not before** and the fixed times per mode stay as they are. `sensor.homeshift_cover_open_time` reports the elevation and what gave today's time (`trigger`).

### 🛠️ Development

- The card builds with TypeScript 6.0 (module resolution `bundler`, Node types named in the test config). Dependabot no longer proposes TypeScript 7, whose Go rewrite drops the compiler API typescript-eslint and the rollup plugin rely on.

## 3.0.0

Changes since **2.2.0**.

Requires Home Assistant **2026.11.0** or later and, for the climate schedules, [ha-chauffage](https://github.com/armellarcier/ha-chauffage).

### ⚠️ Upgrade notes

- **Climate schedules move to ha-chauffage.** HomeShift no longer drives [Scheduler](https://github.com/nielsfaber/scheduler-component) schedules by their tags: it activates the ha-chauffage schedule of the day mode and the thermostat mode. Install ha-chauffage, create your schedules there, then fill **Configure → ha-chauffage schedules**. See [Coming from Scheduler](docs/en/schedulers.md#coming-from-scheduler).
- **Scheduler tags are no longer read.** A Scheduler schedule that sets a climate's temperature, preset or HVAC mode is left as it is, and a repair names it: remove it from *Switches per day mode*, then turn it off or delete it in Scheduler.
- **Off pauses ha-chauffage.** The *Off* thermostat mode turns off ha-chauffage's **Control** switches and the climates; leaving it activates the schedule and resumes only the thermostats HomeShift paused.
- **Leave ha-chauffage without activation rules**, or the two would pick the schedule in turn. The options page and the log say so.
- **The *Schedules* page becomes *Switches per day mode*.** It keeps its lists and still turns on the switches of the current day mode and off the others (lights, presence simulation, a Scheduler schedule that only moves the vanes…), without the tags.
- **Card:** the schedules panel now shows ha-chauffage's week card (`chauffage-programme-card`), and `schedule_entities` lists the thermostats to show (it listed Scheduler switches). The Scheduler card is no longer needed.

### ✨ Features

- **ha-chauffage schedules** (options): a table, per day mode, of the ha-chauffage schedule for heating, cooling and ventilation. It is stored by mode key and schedule id, so renaming either keeps it. `homeshift.refresh_schedulers` applies it again.
- The card's status bar shows the active ha-chauffage schedule next to the day mode.

### 🐛 Fixes

**Climates**
- Support the [vtherm_auto_start_stop](https://github.com/jmcollin78/vtherm_auto_start_stop) plugin, which provides the auto start/stop switch since Versatile Thermostat 11. The climate is now found on the switch's device, whatever its id, and the ids `_auto_start_stop_enable`, `_auto_start_stop_activation` and `_auto_start_stop` are recognized as well. Names like "Salon auto-start/stop activation" show as "Salon" in the card and the options.

### 🛠️ Development

- The devcontainer is a complete test instance: it installs ha-chauffage, adds simulated climates (a reversible heat pump with fan and vanes, two heaters) and seeds one ha-chauffage schedule per day mode and season, with a *Chauffage* dashboard view.
- A fresh devcontainer config no longer fails while adding the integrations (`.storage` did not exist yet).
- The devcontainer installs the requirements Home Assistant needs at its first start, so the UI no longer hangs on a missing module (hassil…) when it lists the services.

## 2.2.0

Changes since **2.1.0**.

Requires Home Assistant **2026.11.0** or later.

### ⚠️ Upgrade notes

- **Requires Home Assistant 2026.11.0** or later (it was 2026.9.0).
- **HACS installs a release archive.** Each release now carries a `homeshift.zip` (the integration with its card), which HACS downloads. Nothing to do when updating through HACS.
- **The services stay registered.** `homeshift.*` services no longer disappear while the integration reloads or is not loaded; a call then fails with a clear "HomeShift is not loaded" error.

### 🐛 Fixes

**Calendars and day mode**
- An unmapped event shown by the calendar (a birthday, all day) no longer hides a mapped one running at the same time (remote work): the mapped event sets the day mode.
- Calendar events reported in UTC are read in local time, instead of an hour or two off.
- The next mode and its time are recomputed as soon as the day mode is changed by hand, instead of at the next poll.
- *Display names* refuses an empty name, a name with a comma, and two modes with the same name; such names used to be cut or to drop a mode.

**Covers**
- When the morning open was missed (Home Assistant down, the covers unreachable), it is no longer caught up after the closing time: the covers used to open and close again at night.
- The sunrise opening time is computed from the location for the day being scheduled. It no longer depends on `sun.sun` being loaded at startup, nor turns into tomorrow's sunrise after a mid-day restart.
- The proactive heat close uses today's forecast, picked by its date, instead of the first one in the list.

**Climates and services**
- An auto start/stop switch unavailable at startup, or whose command failed, is set at the next run instead of waiting for the next transition.
- A service refusing its data (`vol.Invalid`) is logged like any other failure instead of making every HomeShift entity unavailable until the next poll.
- Timers and listeners are tied to the integration and stop with it, so nothing runs against an unloaded instance.

**Card**
- Scheduler timeslots set at sunrise or sunset (with an offset) are drawn where the sun is, instead of breaking the timeline.
- Times follow Home Assistant's time zone (or the browser's, as the profile says), and the "now" marker the server's clock.
- Times follow the profile's 12 h or 24 h format and language; the remaining English-only labels are translated.
- A refused action (mode, setting, schedule switch) shows Home Assistant's error toast instead of failing silently. Turning on a schedule no longer turns it on when the other side (heating or cooling) could not be turned off.
- A schedule whose switch is unavailable is shown off, and its switch disabled.
- Two quick clicks on a setting step twice instead of sending the same value twice.
- A name containing `$` is shown as is in the card's texts.

### 🛠️ Improvements

- **Accessibility:** each schedule timeline is described to screen readers, and the day mode tabs work with the keyboard (Home / End).
- The card no longer scans every entity on each Home Assistant update, and retries reading the schedules after a failure.
- Without its card (a development checkout not built), HomeShift runs and logs how to build it, instead of loading a missing script in every dashboard.

### 🔧 Development

- The card bundle is no longer committed. Each GitHub release gets a `homeshift.zip`, built by CI, which HACS installs (`zip_release`).
- Tests run on `pytest-homeassistant` (Home Assistant's own test package, 2026.11.1) instead of the deprecated `pytest-homeassistant-custom-component`, on Python 3.14.
- The coordinator lives in `entry.runtime_data`, the services are registered in `async_setup`, and pyright runs in CI. `validate.sh` is gone.
- The card's styles have their own module, and the timeline helpers have unit tests.

## 2.1.0

Changes since **2.0.0**. This release replaces the 2.1.0 betas (`2.1.0_b2`, `2.1.0_b3`).

Requires Home Assistant **2026.9.0** or later.

### ⚠️ Upgrade notes

- **The card ships with the integration.** HomeShift serves it and loads it on every dashboard, with no dashboard resource to add. If you installed the separate HomeShift card (HACS and its resource), remove it: two cards with the same name conflict.

### ✨ New features

- **A restyled card.** A dark glass look that takes the colour of the thermostat mode (border, header icon, glow and particles: embers when heating, snowflakes when cooling, air streaks in ventilation, a slow breathing glow when off). The animations stop when the system asks for reduced motion. Based on [climate-card-holm](https://github.com/kaaribou/climate-card-holm) by kaaribou.
  - Each thermostat mode has its icon and button; the day mode is a dropdown next to the next mode and its start time.
  - The opening and closing times show roller shutter icons; a tap opens or closes the covers now.
  - Schedules panel: segmented tabs per day mode, hatched timelines for disabled schedules, ticked or crossed switches.
  - No setup: the card finds the HomeShift entities by itself, even renamed ones. The entity pickers are folded in an "Entities (advanced)" section of the editor.
- **Climate auto start/stop** for Versatile Thermostat switches. Each climate gets one setpoint threshold per thermostat mode (heating, cooling, fan), the same whatever the day mode. In heating the climate runs while its setpoint is at or above the threshold; in cooling and fan, while it is at or below. HomeShift reacts as soon as the setpoint changes. A thermostat mode left empty is not driven.
  - The card shows the setpoint against the threshold of each climate (for example "Setpoint 20° · runs from 19°"), in a foldable section where a tap flips a climate by hand.
- **Guided first setup.** Adding HomeShift asks for the calendars, then which mode each kind of day gets. Everything else is set afterwards from Configure.
- **Clearer options dialog.**
  - *Day mode* sets the calendar keywords per mode, one field each, instead of the `Keyword:key` syntax.
  - *Display names* has its own page for the names of the day modes and of the thermostat modes.
  - *Schedules* warns about the scheduler switches that have no thermostat tag.
  - *Covers → Cover list* is a single list: each cover is opened and closed every day 🕒 and/or protected from heat 🌡️.
  - *Opening and closing times* previews tonight's closing and tomorrow's sunrise opening.
  - *Climate auto start/stop* labels each threshold with its thermostat mode and shows the climate's current setpoint.
  - *Save configuration* moves to the top of the menu, with the number of sections changed; ✎ marks the sections changed and not saved yet.

### 🛠️ Improvements

- The card's URL carries a digest of its content, so a CDN or proxy such as Cloudflare no longer serves an outdated bundle.

### 📝 Documentation

- One page per feature, with screenshots, in English and French.
- Version, Home Assistant and licence badges on the home page.

## 2.0.0

Changes since **1.9.0**. This release replaces the 1.10.0 betas (`1.10.0_b`, `1.10.0_b2`, `1.10.0_b3`, `1.10.0_b4`).

Pairs with **HomeShift Card 2.0.0**.

Requires Home Assistant **2026.9.0** or later.

### ⚠️ Upgrade notes

- **The config entry migrates to version 5 automatically.** Schedulers are now stored by mode key (`home`, `work`, ...) instead of display name. This also fixes French instances that never opened *Mode Mapping*: their schedulers were stored under the English names, so none was ever turned on. A stored name that matches no mode is kept and logged.
- **Entity names are translated** and follow the instance language. Entity ids do not change: existing ids are kept, and new installs get the English ids (`select.homeshift_day_mode`, ...) whatever the language.
- **A thermostat mode change now drives climates**, not just scheduler switches (see below). The climates targeted by thermostat-tagged schedulers are switched or turned off when the thermostat mode changes.
- The integration is declared as a `service` (it was `hub`). The documentation link now points to `Gamso/homeshift`.

### ✨ New features

- **The thermostat mode drives the climates.**
  - **Off** turns off every climate a thermostat-tagged scheduler acts on.
  - **Heating / Cooling / Ventilation** switches the climates of that mode's schedulers to `heat` / `cool` / `fan_only` and runs the current slot of the enabled schedulers, so the setpoint applies right away.
  - Climates only driven by another mode's schedulers are turned off.
  - Climates that are already in the right mode, unavailable, or lacking the HVAC mode are left alone.
- **Open / close the covers on demand.**
  - New buttons `button.homeshift_open_covers` and `button.homeshift_close_covers`, and services `homeshift.open_covers` and `homeshift.close_covers`.
  - The close follows the evening close rules: it skips a cover behind an open window and uses the My position button.
  - These manual actions do not cancel the day's scheduled open or close.
- **Temporarily inhibit covers.**
  - `homeshift.inhibit_covers` takes covers out of the automation for a duration, until a date, or until resumed. `homeshift.resume_covers` hands them back.
  - An inhibited cover gets no open, close, window check or heat protection. Inhibiting or resuming never moves it.
  - New `sensor.homeshift_covers_inhibited` lists the inhibited covers and their end.
- **Close a cover once its window is shut.** A new option, *Close as soon as the window is shut* (off by default), lets a cover left up by an open window close when that window shuts during the night.
  - The wait lasts until the next morning open, survives restarts, and catches up on a window shut while Home Assistant was down.
  - A window shut in the daytime never lowers a cover.
- **Reorganized options dialog.**
  - The main menu lists Calendars, Day modes, Schedulers and Covers, each with a summary of its settings.
  - Covers is a sub-menu: Managed covers, Opening and closing times, Heat protection.
  - Unsaved sections are listed, and each form says where *Save* returns.
  - The forms use folded sections and show display names instead of raw keys.
  - Managed covers gain an *Edit a cover* entry.
- **Calendar outage on the card.** An amber banner says since when a calendar cannot be read and which day mode is kept; the day mode select exposes it as `calendar_error`.
- **Diagnostics.** Download them from the integration page for bug reports. They include the configuration, the coordinator data, today's cover schedule, the inhibitions and the covers waiting for their window.

### 🐛 Fixes

**Calendars and day mode**
- When a work or holiday calendar is unavailable or unknown, HomeShift keeps the current mode instead of reading it as "no event". A CalDAV or Google outage no longer switches the day to Work or cancels an absence. The outage is logged once, and so is its end.
- The cover schedule keeps running when a calendar cannot be read.
- A day-mode change that lands before the morning open recomputes today's opening time. Example: a calendar still showing Friday's remote-work event at midnight no longer opens the covers on Saturday at the weekday time.
- A calendar event whose end is already past is ignored, so the midnight switch happens on time.
- The manual override survives a Home Assistant restart.

**Covers**
- Heat protection stays active on *skip* days. It starts at the sunrise-based time when there is no opening time.
- Heat protection sends nothing when every protected cover is already closed, so a My press can no longer raise them.
- The evening close skips covers already lowered by hand and sends one command per cover. A cover that rejects the command no longer blocks the others, and a My button no longer raises a closed cover.
- A failed cover, button or scheduler command is logged and retried at the next poll. Before, the failure made every HomeShift entity unavailable, and a failed proactive close was never retried that day.

**Setup and entities**
- Timers are cancelled when the first setup fails. Before, a failed first setup could leave timers running on an orphaned coordinator.
- Conditional entities (cover time sensors, covers-left-open, heat protection, cover buttons) are removed from the registry once their feature is unconfigured. Before, they stayed behind as unavailable entities.
- The integration's storage files are deleted when the integration is removed.
- Translations: Away display field and selector options (cover action, per-mode opening time) are now translated in English and French.
- The calendar integration is loaded before HomeShift at startup.

### 📝 Documentation

- The README uses the real entity ids (`select.homeshift_day_mode`, ...). This fixes the notification automation example, which never triggered.
- The README documents the behaviors above and the thermostat-to-climate mapping.
- Corrected statements: the scan interval is a fixed 5 minutes, the holiday calendar is required, and the next-mode prediction looks 7 days ahead.

### 🔧 Development

- CI runs hassfest, the HACS action and ruff. Test dependencies are pinned to Home Assistant 2026.9.0.
- New tests run on a real Home Assistant instance: setup, unload, reload, outages, the French flow and entity ids. The test suite now uses native async tests.
- `scripts/init_calendars.py` reads the token from `HA_TOKEN` or a prompt instead of the command line. `starts_ha.sh` checks the SHA-256 of what it downloads.
- Cleanup: the config and options flows share one implementation, and stray files and the unknown `domain` key in `hacs.json` are gone.
