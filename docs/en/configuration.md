# Configuration

[← Documentation](../../README.md#documentation) · [Français](../fr/configuration.md)

Adding HomeShift asks for two things only: the calendars, then which mode each kind of day gets. Everything else is set afterwards from **Settings → Devices & Services → HomeShift → Configure**, and can be changed at any time.

![The HomeShift options menu](../images/options/en/01-menu.png)

Each entry of the menu shows a summary of its settings. Saving a page brings you back to the menu, and **✎** marks the entries changed and not saved yet. **Nothing is stored until Save configuration**, which moves to the top of the menu with the number of sections changed as soon as there is one: closing the dialog with ✕ drops the changes.

Each page of the dialog is described, with its screenshot, on the page of the feature it configures:

| Menu entry | What it sets | Documented in |
| --- | --- | --- |
| **Calendars** | The work and holiday calendars | [Day modes → Calendars](day-modes.md#calendars) |
| **Day mode** | Which mode each kind of day gets, and the calendar keywords of each mode | [Day modes → Mode rules](day-modes.md#mode-rules) |
| **ha-chauffage schedules** | The ha-chauffage schedule of each day mode and thermostat mode | [Schedules](schedulers.md#schedules-per-day-mode) |
| **Switches per day mode** | The switches turned on in each day mode | [Schedules → Switches per day mode](schedulers.md#switches-per-day-mode) |
| **Covers → Cover list** | The covers, each opened and closed every day and/or protected from heat | [Covers → The covers](covers.md#the-covers) |
| **Covers → Opening and closing times** | When the covers open and close | [Covers → Daily schedule](covers.md#daily-schedule) |
| **Covers → Heat protection** | When the covers marked for it close against the heat | [Covers → Heat protection](covers.md#heat-protection) |
| **Climate auto start/stop** | The auto start/stop switches and a setpoint threshold per thermostat mode | [Climate auto start/stop](climates.md#adding-a-climate) |
| **Display names** | The names of the day modes and of the thermostat modes | [Day modes → Mode names](day-modes.md#mode-names) |

The override duration and the early switch are not in this dialog: see [Day modes](day-modes.md#settings).
