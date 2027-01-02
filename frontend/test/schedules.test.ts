import { afterEach, describe, expect, it, vi } from "vitest";
import { HomeShiftCard } from "../src/components/homeshift-card";
import { $, entity, homeshiftStates, makeHass, renderCard } from "./helpers";

afterEach(() => {
  document.body.innerHTML = "";
  vi.useRealTimers();
});

/** States of HomeShift with ha-chauffage running the given schedule. */
function chauffageHass(active = "Travail hiver") {
  const states = homeshiftStates();
  states["select.chauffage_schedule"] = entity("select.chauffage_schedule", active, {
    options: ["Travail hiver", "Travail été"],
    schedule_id: "travail_hiver",
  });
  return makeHass(states);
}

/** Stands in for ha-chauffage's week card, recording what it receives. */
class FakeProgramme extends HTMLElement {
  static stub = vi.fn<(hass: any) => Promise<any>>(async () => ({ thermostats: ["climate.salon", "climate.bureau"], show: "all" }));
  static getStubConfig(hass: any) {
    return FakeProgramme.stub(hass);
  }
  config: any;
  hass: any;
  setConfig(config: any) {
    if (!config.thermostats?.length) throw new Error("thermostats required");
    this.config = config;
  }
}

type Lit = HTMLElement & { updateComplete: Promise<unknown> };

async function settle(card: HomeShiftCard) {
  for (let i = 0; i < 4; i++) {
    await card.updateComplete;
    await new Promise((r) => setTimeout(r, 0));
  }
}

async function render(hass: any, config: Record<string, unknown> = {}) {
  const card = await renderCard(hass, config);
  await settle(card);
  return card;
}

/** Shadow root of the open panel. */
async function open(card: HomeShiftCard) {
  $(card, ".schedules-open")!.click();
  await settle(card);
  const element = $(card, "homeshift-schedule-panel") as Lit;
  await element.updateComplete;
  await settle(card);
  return element.shadowRoot!;
}

describe("schedules panel", () => {
  it("shows a bar naming the day mode and ha-chauffage's schedule, panel closed", async () => {
    const card = await render(chauffageHass());
    const bar = $(card, ".schedules-open")!;
    expect(bar.textContent).toContain("Schedules");
    expect(bar.textContent).toContain("Travail · Travail hiver");
    expect(bar.getAttribute("aria-expanded")).toBe("false");
    expect($(card, ".schedules-panel")).toBeNull();
  });

  it("stays hidden without ha-chauffage", async () => {
    const card = await render(makeHass(homeshiftStates()));
    expect($(card, ".schedules-bar")).toBeNull();
  });

  it("stays hidden with show_schedules: false", async () => {
    const card = await render(chauffageHass(), { show_schedules: false });
    expect($(card, ".schedules-bar")).toBeNull();
  });

  it("follows the schedule ha-chauffage runs", async () => {
    const hass = chauffageHass();
    const card = await render(hass);
    card.hass = { ...hass, states: { ...hass.states, "select.chauffage_schedule": entity("select.chauffage_schedule", "Travail été") } };
    await settle(card);
    expect($(card, ".schedules-open")!.textContent).toContain("Travail · Travail été");
  });

  it("says when ha-chauffage's card is not loaded", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout"] });
    const card = await renderCard(chauffageHass());
    $(card, ".schedules-open")!.click();
    await card.updateComplete;
    const element = $(card, "homeshift-schedule-panel") as Lit;
    await element.updateComplete;
    await vi.advanceTimersByTimeAsync(6000);
    await element.updateComplete;
    expect(element.shadowRoot!.textContent).toContain("ha-chauffage's card cannot be shown");
  });

  it("embeds ha-chauffage's card with the thermostats it schedules", async () => {
    if (!customElements.get("chauffage-programme-card")) {
      customElements.define("chauffage-programme-card", FakeProgramme);
    }
    const hass = chauffageHass();
    const card = await render(hass);
    const root = await open(card);
    expect($(card, ".schedules-close")!.getAttribute("aria-expanded")).toBe("true");
    expect($(card, ".container")!.hasAttribute("inert")).toBe(true);
    expect(root.textContent).toContain("Schedule run by ha-chauffage: Travail hiver");
    const programme = root.querySelector("chauffage-programme-card") as FakeProgramme;
    expect(programme.config).toEqual({
      type: "custom:chauffage-programme-card",
      thermostats: ["climate.salon", "climate.bureau"],
      show: "all",
    });
    expect(programme.hass).toBe(hass);
  });

  it("says so when ha-chauffage's card cannot tell its thermostats", async () => {
    if (!customElements.get("chauffage-programme-card")) {
      customElements.define("chauffage-programme-card", FakeProgramme);
    }
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    FakeProgramme.stub.mockRejectedValueOnce(new Error("not ready"));
    const root = await open(await render(chauffageHass()));
    expect(root.textContent).toContain("ha-chauffage's card cannot be shown");
    expect(root.textContent).not.toContain("Loading");
    expect(warn).toHaveBeenCalledOnce();
    warn.mockRestore();
  });

  it("shows only the thermostats of schedule_entities", async () => {
    if (!customElements.get("chauffage-programme-card")) {
      customElements.define("chauffage-programme-card", FakeProgramme);
    }
    const card = await render(chauffageHass(), { schedule_entities: ["climate.salon"] });
    const root = await open(card);
    const programme = root.querySelector("chauffage-programme-card") as FakeProgramme;
    expect(programme.config.thermostats).toEqual(["climate.salon"]);
  });

  it("closes with the bar or Escape, focus back on the bar", async () => {
    if (!customElements.get("chauffage-programme-card")) {
      customElements.define("chauffage-programme-card", FakeProgramme);
    }
    const card = await render(chauffageHass());
    await open(card);
    $(card, ".schedules-panel")!.dispatchEvent(
      new KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
    );
    await settle(card);
    expect($(card, ".schedules-panel")).toBeNull();
    expect(card.shadowRoot!.activeElement).toBe($(card, ".schedules-open"));

    await open(card);
    $(card, ".schedules-close")!.click();
    await settle(card);
    expect($(card, ".schedules-panel")).toBeNull();
  });
});
