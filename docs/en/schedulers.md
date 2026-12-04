# Schedules

[← Documentation](../../README.md#documentation) · [Français](../fr/schedulers.md)

HomeShift schedules the climates with [ha-chauffage](https://github.com/armellarcier/ha-chauffage): from the [day mode](day-modes.md) and the thermostat mode, it picks which ha-chauffage schedule runs, without any automation to write. ha-chauffage holds the weeks, applies the slots, handles the changes made by hand, and draws the weeks on the [card](card.md#schedules).

HomeShift can also turn on and off any switch by day mode: lights, presence simulation, a Scheduler schedule… (see [Switches per day mode](#switches-per-day-mode)).

## ha-chauffage in short

In ha-chauffage, a **schedule** holds a week for each thermostat, and one schedule runs at a time for the whole house. Each slot asks for a preset (*Comfort*, *Eco*…) and, on an air conditioner, an HVAC mode (*Heat*, *Cool*, *Off*…), the fan and the vanes. Install it from HACS, add the **Chauffage** integration, then tick the thermostats it schedules in its panel. Its [documentation](https://github.com/armellarcier/ha-chauffage#readme) tells the rest.

Create one schedule per situation, for instance *Home winter*, *Home summer*, *Work winter*, *Work summer*… A summer schedule puts the air conditioner's slots in *Cool*, and the heaters' slots in *Off*.

## Schedules per day mode

Under **Configure → ha-chauffage schedules**, pick for each day mode the ha-chauffage schedule of each thermostat mode:

| Day mode | Heating | Cooling | Ventilation |
| --- | --- | --- | --- |
| Home | *Home winter* | *Home summer* | |
| Work | *Work winter* | *Work summer* | |
| Remote | *Remote winter* | *Remote summer* | |
| Away | *Away winter* | *Away summer* | |

When the day mode or the thermostat mode changes, HomeShift activates the schedule of that cell (`chauffage.activate_schedule`). An empty cell keeps the active schedule. The table is stored by mode **key** and by schedule **stable id**: renaming a mode or a schedule keeps it.

`homeshift.refresh_schedulers` applies the table again on demand.

### Activation rules

ha-chauffage can also change schedule by itself, with its **activation rules** (EDF Tempo, a calendar…). HomeShift already reads your calendars: leave ha-chauffage without rules, or the two would pick the schedule in turn. The page says so when ha-chauffage has rules, and HomeShift logs a warning.

## Thermostat mode

`select.homeshift_thermostat_mode` (`Off`, `Heating`, `Cooling`, `Ventilation` by default) picks the column of the table.

**Off** has no column: there is nothing to schedule. HomeShift **pauses** every thermostat ha-chauffage schedules (its **Control** switch off), then turns its climate off. ha-chauffage keeps the weeks. Leaving **Off**, HomeShift activates the schedule of the new mode, then resumes the thermostats it paused: ha-chauffage puts each one on its slot at once. A thermostat you paused yourself in ha-chauffage stays paused.

## Switches per day mode

Under **Configure → Switches per day mode**, assign switches to each day mode. When the day mode changes:

- the switches of the **current mode** are turned **on**,
- the switches of **every other mode** are turned **off**.

The assignments are stored by mode **key** (`home`, `work`, ...). A switch that does not respond is reported in the log and does not stop the others.

A Scheduler schedule that sets a climate's temperature, preset or HVAC mode is **left alone**: ha-chauffage schedules the climates, and the two would fight. The page names such schedules, and a repair lists them. A Scheduler schedule that only moves the vanes or the fan is still switched.

## Coming from Scheduler

Up to 2.2, HomeShift switched the [Scheduler](https://github.com/nielsfaber/scheduler-component) schedules, recognised by their tags. From 3.0:

1. Install ha-chauffage, and create one schedule per day mode and season. Recreate there the weeks of your Scheduler schedules: a preset per slot, and on an air conditioner its HVAC mode and its vanes (*More settings* in a slot).
2. Under **Configure → ha-chauffage schedules**, fill the table.
3. Under **Configure → Switches per day mode**, remove the Scheduler schedules that drive a climate (the repair names them), then turn them off or delete them in Scheduler.

The tags are no longer read. Until step 3, HomeShift leaves those schedules as they are: one left on keeps running.
