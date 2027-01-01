import { LitElement, html, css, nothing, PropertyValues } from "lit";
import { property, state } from "lit/decorators.js";
import { localize } from "../localize/localize";

/** ha-chauffage's select of the active schedule. */
export const CHAUFFAGE_SCHEDULE_SELECT = "select.chauffage_schedule";
/** ha-chauffage's week card, loaded on every page by the integration. */
export const PROGRAMME_CARD = "chauffage-programme-card";
/** How long to wait for ha-chauffage's card to be defined before saying it is missing. */
const CARD_WAIT_MS = 5000;

/**
 * Content of the card's schedules panel: ha-chauffage's own week card, with
 * its tabs per schedule, the active one marked, and its editing. HomeShift
 * picks the active schedule from the day mode and the thermostat mode; the
 * weeks are drawn and edited by ha-chauffage.
 */
export class HomeShiftSchedulePanel extends LitElement {
  @property({ attribute: false }) public hass!: any;
  /** The thermostats to show; empty: those ha-chauffage schedules. */
  @property({ attribute: false }) public entities: string[] = [];
  /** ha-chauffage's card, once built. */
  @state() private _card?: HTMLElement;
  /** Whether ha-chauffage's card cannot be shown (not loaded, or no thermostat). */
  @state() private _missing = false;
  /** Number of the latest build: an older one is dropped. */
  private _build = 0;

  protected willUpdate(changed: PropertyValues): void {
    if (this.hass && (changed.has("entities") || this._build === 0)) {
      void this._buildCard();
    }
  }

  protected updated(): void {
    const card = this._card as any;
    if (card && card.hass !== this.hass) card.hass = this.hass;
  }

  private async _buildCard(): Promise<void> {
    const build = ++this._build;
    this._card = undefined;
    this._missing = false;
    const defined = await Promise.race([
      customElements.whenDefined(PROGRAMME_CARD).then(() => true),
      new Promise<boolean>((resolve) => setTimeout(() => resolve(false), CARD_WAIT_MS)),
    ]);
    if (build !== this._build) return;
    if (!defined) {
      this._missing = true;
      return;
    }
    const cardClass: any = customElements.get(PROGRAMME_CARD);
    let thermostats = this.entities;
    if (!thermostats.length) {
      // The thermostats ha-chauffage schedules, as its Add card dialog offers them.
      // When it cannot tell, an empty list ends as "cannot be shown" below
      // instead of a panel loading forever.
      try {
        const stub = await cardClass.getStubConfig?.(this.hass);
        thermostats = stub?.thermostats ?? [];
      } catch (err) {
        console.warn("HomeShift: ha-chauffage's card gave no thermostat", err);
      }
    }
    if (build !== this._build) return;
    const card = document.createElement(PROGRAMME_CARD) as any;
    try {
      card.setConfig({ type: `custom:${PROGRAMME_CARD}`, thermostats, show: "all" });
    } catch {
      // No thermostat to show.
      this._missing = true;
      return;
    }
    card.hass = this.hass;
    this._card = card;
  }

  protected render() {
    if (!this.hass) return nothing;
    if (this._missing) {
      return html`<p class="note">
        <ha-icon icon="mdi:information-outline"></ha-icon>
        <span>${localize(this.hass, "schedule.missing")}</span>
      </p>`;
    }
    const active = this.hass.states?.[CHAUFFAGE_SCHEDULE_SELECT]?.state;
    return html`
      ${active
        ? html`<p class="note active">
            <ha-icon icon="mdi:circle-medium"></ha-icon>
            <span>${localize(this.hass, "schedule.note_active", { schedule: active })}</span>
          </p>`
        : nothing}
      <div class="content">
        ${this._card ??
        html`<p class="note">${localize(this.hass, "schedule.loading")}</p>`}
      </div>
    `;
  }

  static styles = css`
    :host {
      display: flex;
      flex-direction: column;
      gap: 12px;
    }
    /* The schedule HomeShift chose. */
    .note {
      display: flex;
      align-items: center;
      gap: 6px;
      margin: 0;
      font-size: 11.5px;
      color: var(--secondary-text-color);
      --mdc-icon-size: 15px;
    }
    .note.active ha-icon {
      color: #ffd24d;
    }
    /* ha-chauffage's card blends into the panel. */
    .content {
      --ha-card-border-width: 0;
      --ha-card-box-shadow: none;
      --ha-card-background: transparent;
    }
  `;
}

if (!customElements.get("homeshift-schedule-panel")) {
  customElements.define("homeshift-schedule-panel", HomeShiftSchedulePanel);
}
