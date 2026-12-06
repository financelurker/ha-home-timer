// Home Timer: dashboard cards (loaded on every dashboard by the integration, see panel/__init__.py).
//
//   type: custom:home-timer-station-card   entity: sensor.kitchen_hob_1  (or device: <id>)
//   type: custom:home-timer-area-card      entity: sensor.kitchen_timers (or device: <id>)
//
// Both read the entities' attributes and act through Home Timer's actions; nothing of their
// own is stored. One grid of equal buttons, two per row: start (presets / quick timers,
// Custom), control (Pause/Resume, Stop, +1 min, +5 min) and ringing (Stop, +1 min = ring again
// later). Undo (the restore action) is offered for a few seconds on the screen that stopped,
// replaced or acknowledged a timer.

import { LitElement, html, css, nothing } from "./vendor/lit.js";
import { formatDuration, parseDuration, translator } from "./helpers.js";

const DOMAIN = "home_timer";
const SHOWN_PRESETS = 5; // more presets fold behind "More"
const COMPOSE_TIMEOUT = 30; // seconds without a tap until "Custom" closes by itself
const UNDO_SECONDS = 6;
const NARROW = 200; // px: Pause and Stop show only their icon

// the card editors' labels: static, so the texts are loaded once, in Home Assistant's language
let editorT = null;
translator(document.querySelector("home-assistant")?.hass?.language || navigator.language).then((t) => (editorT = t));
const editorLabel = (schema) => (editorT ? editorT(`card.editor_${schema.name}`) : schema.name);

// ------------------------------------------------------------------ helpers

const now = () => Date.now();
const secondsUntil = (iso) => (iso ? (Date.parse(iso) - now()) / 1000 : null);
const secondsSince = (iso) => (iso ? (now() - Date.parse(iso)) / 1000 : null);
const hms = (seconds) => {
  const s = Math.max(0, Math.round(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}` : `${m}:${String(s % 60).padStart(2, "0")}`;
};
// overtime: "+1:20"; from an hour on "+1 h 05" (no seconds)
const overtime = (seconds) => {
  const s = Math.max(0, Math.round(seconds));
  if (s < 3600) return `+${hms(s)}`;
  return `+${Math.floor(s / 3600)} h ${String(Math.floor((s % 3600) / 60)).padStart(2, "0")}`;
};
// a range from an hour on: "0:55–1:10 h"
const rangeHours = (low, high) => {
  const hm = (m) => `${Math.floor(Math.round(m) / 60)}:${String(Math.round(m) % 60).padStart(2, "0")}`;
  return `${hm(low)}–${hm(high)} h`;
};
// a cycle's length: "45 min", "1:12 h"
const longDuration = (seconds) => {
  const m = Math.max(0, Math.round(seconds / 60));
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)}:${String(m % 60).padStart(2, "0")} h`;
};
const asDuration = (seconds) => hms(Math.max(1, Math.round(seconds))).padStart(7, "0:"); // "H:MM:SS" for the actions

// the card's entity: given directly, or the device's (Overview Plus device rules pass `device: $device`)
function resolveEntity(hass, config, key) {
  if (config.entity) return config.entity;
  if (!config.device || !hass?.entities) return undefined;
  return Object.values(hass.entities).find(
    (e) => e.device_id === config.device && e.platform === DOMAIN && e.translation_key === key,
  )?.entity_id;
}

// one tone, again every two seconds while something rings (only after the page was touched once)
class Bell {
  constructor() {
    this.ctx = null;
    this.timer = null;
    this.unlock = () => {
      try {
        this.ctx ??= new AudioContext();
        this.ctx.resume();
      } catch {
        /* no audio */
      }
    };
    window.addEventListener("pointerdown", this.unlock, { once: true, capture: true });
  }
  set ringing(on) {
    if (on && !this.timer) {
      this.beep();
      this.timer = setInterval(() => this.beep(), 2000);
    } else if (!on && this.timer) {
      clearInterval(this.timer);
      this.timer = null;
    }
  }
  beep() {
    const ctx = this.ctx;
    if (!ctx || ctx.state !== "running") return;
    for (const [at, freq] of [[0, 880], [0.25, 880], [0.5, 1175]]) {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.0001, ctx.currentTime + at);
      gain.gain.exponentialRampToValueAtTime(0.3, ctx.currentTime + at + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + at + 0.2);
      osc.connect(gain).connect(ctx.destination);
      osc.start(ctx.currentTime + at);
      osc.stop(ctx.currentTime + at + 0.22);
    }
  }
  stop() {
    this.ringing = false;
    window.removeEventListener("pointerdown", this.unlock, { capture: true });
    this.ctx?.close().catch(() => {});
    this.ctx = null;
  }
}

// ------------------------------------------------------------------ base card

class HomeTimerCardBase extends LitElement {
  static properties = {
    hass: { attribute: false },
    _config: { state: true },
    _t: { state: true },
    _compose: { state: true }, // {seconds, typing, text, error, touched} while "Custom" is open
    _toast: { state: true }, // {text, undo?}
    _more: { state: true },
    _narrow: { state: true },
    _tick: { state: true },
  };

  setConfig(config) {
    if (!config || (!config.entity && !config.device)) throw new Error("entity (or device) is required");
    this._config = config;
  }

  connectedCallback() {
    super.connectedCallback();
    this._interval = setInterval(() => {
      this._tick = now();
      this._checkComposeTimeout();
    }, 1000);
    this._resize = new ResizeObserver(([e]) => (this._narrow = e.contentRect.width < NARROW));
    this._resize.observe(this);
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    clearInterval(this._interval);
    this._resize?.disconnect();
    this._bell?.stop();
    this._bell = null;
  }

  willUpdate(changed) {
    // the bell follows the `sound` option (also when it is changed in the editor)
    if (this._config?.sound && !this._bell && this.isConnected) this._bell = new Bell();
    if (!this._config?.sound && this._bell) {
      this._bell.stop();
      this._bell = null;
    }
    if (changed.has("hass") && this.hass && !this._tPromise) {
      this._tPromise = translator(this.hass.locale?.language || this.hass.language).then((t) => (this._t = t));
    }
  }

  get connected() {
    return this.hass?.connected !== false;
  }

  t(key, vars) {
    return this._t ? this._t(`card.${key}`, vars) : "";
  }

  clock(iso) {
    if (!iso) return "";
    return new Date(iso).toLocaleTimeString(this.hass?.locale?.language || undefined, { hour: "2-digit", minute: "2-digit" });
  }

  // Undo: a timer stopped, replaced or acknowledged in the last minute comes back as it was
  restore(entityId, timerId) {
    return this.call("restore", entityId, { timer_id: timerId });
  }

  // resolves true when the action worked; a failure shows its message instead
  call(service, entityId, data = {}) {
    return this.hass.callService(DOMAIN, service, data, { entity_id: entityId }).then(
      () => true,
      (err) => {
        this.toast(err?.message || String(err));
        return false;
      },
    );
  }

  toast(text, undo) {
    clearTimeout(this._toastTimer);
    this._toast = { text, undo };
    this._toastTimer = setTimeout(() => (this._toast = null), UNDO_SECONDS * 1000);
  }

  undo() {
    const fn = this._toast?.undo;
    this._toast = null;
    fn?.();
  }

  // ---- Custom: compose a time, then start
  openCompose() {
    this._compose = { seconds: 0, touched: now() };
  }
  closeCompose() {
    this._compose = null;
  }
  composeAdd(seconds) {
    const c = this._compose;
    const base = c.typing ? parseDuration(c.text) ?? 0 : c.seconds; // typed "12", then +1 → 13 min
    this._compose = { ...c, seconds: Math.max(0, base + seconds), typing: false, error: false, touched: now() };
  }
  _checkComposeTimeout() {
    const c = this._compose;
    if (c && now() - c.touched > COMPOSE_TIMEOUT * 1000) this._compose = null;
  }
  composeStart(start) {
    const c = this._compose;
    let seconds = c.seconds;
    if (c.typing) seconds = parseDuration(c.text) ?? 0;
    if (seconds <= 0) {
      this._compose = { ...c, error: true, touched: now() };
      return;
    }
    this._compose = null;
    start(seconds);
  }

  // ---- building blocks
  btn(label, icon, onClick, cls = "", aria) {
    const iconOnly = !label;
    return html`<button
      class="k ${cls}"
      ?disabled=${!this.connected}
      aria-label=${aria || label || nothing}
      @click=${onClick}
    >
      ${icon ? html`<ha-icon .icon=${icon}></ha-icon>` : nothing}${iconOnly ? nothing : html`<span>${label}</span>`}
    </button>`;
  }

  // Pause/Resume, Stop, +1 min, +5 min
  controls({ paused, onPause, onResume, onStop, onAdd }) {
    const narrow = this._narrow;
    return html`<div class="row">
        ${paused
          ? this.btn(narrow ? "" : this.t("resume"), "mdi:play", onResume, "", this.t("resume"))
          : this.btn(narrow ? "" : this.t("pause"), "mdi:pause", onPause, "", this.t("pause"))}
        ${this.btn(narrow ? "" : this.t("stop"), "mdi:stop", onStop, "", this.t("stop"))}
      </div>
      <div class="row">
        ${this.btn(this.t("plus_min", { n: 1 }), null, () => onAdd(60))} ${this.btn(this.t("plus_min", { n: 5 }), null, () => onAdd(300))}
      </div>`;
  }

  ringingBar({ onStop, onSnooze, stopLabel }) {
    return html`<div class="row one">${this.btn(stopLabel || this.t("stop"), "mdi:stop", onStop, "stop")}</div>
      ${onSnooze ? html`<div class="row one">${this.btn(this.t("ring_later"), null, onSnooze)}</div>` : nothing}`;
  }

  composePanel(onStart) {
    const c = this._compose;
    const seconds = c.typing ? parseDuration(c.text) ?? 0 : c.seconds;
    return html`<div class="dial">
        ${c.typing
          ? html`<input
              class="big typed"
              inputmode="decimal"
              .value=${c.text ?? ""}
              aria-label=${this.t("custom_timer")}
              @input=${(e) => (this._compose = { ...this._compose, text: e.target.value, error: false, touched: now() })}
              @keydown=${(e) => e.key === "Enter" && this.composeStart(onStart)}
            />`
          : html`<button class="big plain" @click=${() => (this._compose = { ...c, typing: true, text: c.seconds ? String(Math.round(c.seconds / 60)) : "", touched: now() })}>
              ${hms(seconds)}
            </button>`}
        <div class="hint">${c.typing ? this.t("type_minutes") : this.t("type_hint")}</div>
      </div>
      <div class="row">
        ${this.btn(this.t("minus_min", { n: 1 }), null, () => this.composeAdd(-60))} ${this.btn(this.t("plus_min", { n: 1 }), null, () => this.composeAdd(60))}
        ${this.btn(this.t("plus_min", { n: 5 }), null, () => this.composeAdd(300))} ${this.btn(this.t("plus_min", { n: 10 }), null, () => this.composeAdd(600))}
      </div>
      ${c.error ? html`<div class="err">${this.t("add_time_first")}</div>` : nothing}
      ${now() - c.touched > (COMPOSE_TIMEOUT - 10) * 1000
        ? html`<div class="hint">${this.t("closes_in", { s: Math.max(0, Math.ceil(COMPOSE_TIMEOUT - (now() - c.touched) / 1000)) })}</div>`
        : nothing}
      <div class="row">
        ${this.btn(this.t("cancel"), null, () => this.closeCompose())} ${this.btn(this.t("start"), "mdi:play", () => this.composeStart(onStart), "go")}
      </div>`;
  }

  // Custom opens the composer (it starts nothing yet): always alone in the last row, full width
  customRow() {
    return html`<div class="row one">${this.btn(this.t("custom"), "mdi:clock-plus-outline", () => this.openCompose(), "ghost")}</div>`;
  }

  toastView() {
    const t = this._toast;
    if (!t) return nothing;
    return html`<div class="toast" role="status">
      <span>${t.text}</span>${t.undo ? html`<button class="undo" @click=${() => this.undo()}>${this.t("undo")}</button>` : nothing}
    </div>`;
  }

  header(icon, name, status, cls) {
    return html`<div class="hd">
      <ha-icon .icon=${icon}></ha-icon><span class="name">${name}</span>${status ? html`<span class="st ${cls || ""}">${status}</span>` : nothing}
    </div>`;
  }

  missing(entityId) {
    return html`<ha-card><div class="cd"><div class="err">${this.t("not_found", { entity: entityId || this._config.device || "" })}</div></div></ha-card>`;
  }

  getCardSize() {
    return 4;
  }

  getGridOptions() {
    return { columns: 12, min_columns: 6, rows: "auto" };
  }

  static styles = css`
    :host {
      display: block;
      --ht-run: var(--warning-color, #f4a00e);
      --ht-ring: var(--error-color, #db4437);
      --ht-fill: color-mix(in srgb, var(--primary-text-color) 7%, transparent);
    }
    ha-card {
      height: 100%;
      overflow: hidden;
    }
    ha-card.run {
      border-color: color-mix(in srgb, var(--ht-run) 60%, transparent);
    }
    ha-card.ring {
      background: color-mix(in srgb, var(--ht-ring) 16%, var(--ha-card-background, var(--card-background-color)));
      border-color: var(--ht-ring);
    }
    ha-card.offline {
      opacity: 0.6;
    }
    .cd {
      padding: 14px;
      display: flex;
      flex-direction: column;
      gap: 10px;
    }
    .hd {
      display: flex;
      align-items: center;
      gap: 8px;
      font-size: 15px;
      font-weight: 500;
      min-width: 0;
    }
    .hd ha-icon {
      --mdc-icon-size: 22px;
      color: var(--secondary-text-color);
    }
    .name {
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .st {
      margin-left: auto;
      font-size: 12px;
      font-weight: 400;
      padding: 2px 9px;
      border-radius: 999px;
      background: var(--ht-fill);
      color: var(--secondary-text-color);
      white-space: nowrap;
    }
    .st.run {
      background: color-mix(in srgb, var(--ht-run) 20%, transparent);
      color: var(--primary-text-color);
    }
    .st.ring {
      background: var(--ht-ring);
      color: var(--text-primary-color, #fff);
    }
    .big {
      font-size: 34px;
      font-weight: 500;
      line-height: 1.05;
      font-variant-numeric: tabular-nums;
      display: flex;
      align-items: center;
      gap: 6px;
    }
    .big ha-icon {
      --mdc-icon-size: 28px;
    }
    .ring .big,
    .ring .sub {
      color: var(--ht-ring);
    }
    .dim {
      color: var(--disabled-text-color, var(--secondary-text-color));
    }
    .sub {
      font-size: 13px;
      color: var(--secondary-text-color);
      margin-top: 2px;
    }
    .bar {
      height: 4px;
      background: var(--ht-fill);
      border-radius: 2px;
      overflow: hidden;
      display: flex;
      justify-content: flex-end; /* what is left stays at the right end: the bar drains from the left */
    }
    .bar i {
      display: block;
      height: 4px;
      background: var(--ht-run);
      transition: width 1s linear;
    }
    .bar {
      position: relative;
    }
    .bar.est i {
      background: repeating-linear-gradient(270deg, var(--ht-run) 0 8px, transparent 8px 12px); /* anchored right: steady while it drains */
    }
    .bar.est.dim i {
      background: repeating-linear-gradient(270deg, var(--disabled-text-color, var(--secondary-text-color)) 0 8px, transparent 8px 12px);
    }
    .bar.dim u {
      border-color: var(--disabled-text-color, var(--secondary-text-color));
    }
    .bar u {
      position: absolute;
      right: 0;
      top: 0;
      bottom: 0;
      border: 1px solid var(--ht-run);
      border-radius: 2px;
      box-sizing: border-box;
    }
    .bar.dim i {
      background: var(--disabled-text-color, var(--secondary-text-color));
    }
    .row {
      display: grid;
      gap: 8px;
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
    .row.one {
      grid-template-columns: 1fr;
    }
    .k {
      height: 40px;
      border: none;
      border-radius: 10px;
      background: var(--ht-fill);
      color: var(--primary-text-color);
      font: inherit;
      font-size: 14px;
      display: flex;
      align-items: center;
      justify-content: center;
      gap: 6px;
      padding: 0 8px;
      cursor: pointer;
      min-width: 0;
    }
    .k span {
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .k ha-icon {
      --mdc-icon-size: 20px;
      flex: none;
    }
    .k:hover {
      background: color-mix(in srgb, var(--primary-text-color) 12%, transparent);
    }
    .k:disabled {
      cursor: default;
      color: var(--disabled-text-color, var(--secondary-text-color));
    }
    .k.ghost {
      background: transparent;
      outline: 1px dashed var(--divider-color);
      outline-offset: -1px;
    }
    .k.go {
      background: var(--primary-color);
      color: var(--text-primary-color, #fff);
    }
    .k.stop {
      background: var(--ht-ring);
      color: var(--text-primary-color, #fff);
    }
    .k.on {
      background: color-mix(in srgb, var(--ht-run) 22%, transparent);
    }
    .k.ringq {
      background: color-mix(in srgb, var(--ht-ring) 18%, transparent);
      color: var(--ht-ring);
    }
    .dial {
      text-align: center;
      padding: 8px 0 6px;
      border-radius: 10px;
      background: var(--ht-fill);
    }
    .dial .big {
      justify-content: center;
    }
    .plain {
      background: none;
      border: none;
      color: inherit;
      font: inherit;
      font-size: 34px;
      font-weight: 500;
      cursor: text;
      width: 100%;
    }
    input.typed {
      width: 6ch;
      text-align: center;
      margin: 0 auto;
      background: transparent;
      border: none;
      border-bottom: 2px solid var(--primary-color);
      color: inherit;
      font: inherit;
      font-size: 34px;
      font-weight: 500;
      outline: none;
      display: block;
    }
    .hint {
      font-size: 12px;
      color: var(--secondary-text-color);
      text-align: center;
    }
    .err {
      font-size: 13px;
      color: var(--ht-ring);
      text-align: center;
    }
    .note {
      font-size: 12px;
      color: var(--secondary-text-color);
      border-top: 1px solid var(--divider-color);
      padding-top: 8px;
    }
    .toast {
      font-size: 13px;
      background: var(--primary-text-color);
      color: var(--card-background-color, #fff);
      border-radius: 10px;
      padding: 8px 10px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
    }
    .undo {
      background: none;
      border: none;
      color: inherit;
      font: inherit;
      font-weight: 500;
      cursor: pointer;
      padding: 0 2px;
    }
    .r {
      display: flex;
      align-items: center;
      gap: 8px;
      font-size: 14px;
      padding: 0 10px;
      height: 40px;
      border-radius: 10px;
      border: none;
      font: inherit;
      color: inherit;
      cursor: pointer;
      width: 100%;
      text-align: left;
      background: var(--ht-fill);
    }
    .r ha-icon {
      --mdc-icon-size: 20px;
      flex: none;
    }
    .r.run {
      background: color-mix(in srgb, var(--ht-run) 20%, transparent);
    }
    .r.ring {
      background: var(--ht-ring);
      color: var(--text-primary-color, #fff);
    }
    .r.pause {
      color: var(--secondary-text-color);
    }
    .r.sel {
      outline: 2px solid var(--primary-color);
      outline-offset: -2px;
    }
    .r .t {
      margin-left: auto;
      font-weight: 500;
      font-variant-numeric: tabular-nums;
    }
    .r .nm {
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .phases {
      position: relative;
      height: 16px;
      margin-top: 4px;
    }
    .phases span {
      position: absolute;
      top: 0;
      font-size: 11px;
      color: var(--secondary-text-color);
      text-align: center;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .phases span.past {
      text-decoration: line-through;
      opacity: 0.6;
    }
    .phases span.on {
      color: var(--primary-text-color);
      font-weight: 500;
    }
    .sep {
      border-top: 1px solid var(--divider-color);
    }
    .empty {
      font-size: 14px;
      color: var(--secondary-text-color);
    }
  `;
}

// ------------------------------------------------------------------ station card

class HomeTimerStationCard extends HomeTimerCardBase {
  setConfig(config) {
    super.setConfig(config);
    this._areaCard?.setConfig(config); // the area card it shows for an area's device
  }

  static getStubConfig(hass) {
    const entity = Object.values(hass.entities || {}).find((e) => e.platform === DOMAIN && e.translation_key === "station");
    return { entity: entity?.entity_id || "" };
  }

  static getConfigForm() {
    return {
      schema: [
        { name: "entity", required: true, selector: { entity: { filter: { integration: DOMAIN, domain: "sensor" } } } },
        { name: "name", selector: { text: {} } },
        { name: "sound", selector: { boolean: {} } },
      ],
      computeLabel: editorLabel,
    };
  }

  willUpdate(changed) {
    super.willUpdate(changed);
    if (!changed.has("hass") || !this.hass) return;
    const st = this.hass.states[resolveEntity(this.hass, this._config, "station")];
    const status = st?.state;
    // ringing wins over a composed time; a start by power closes it too
    if (this._compose && this._lastStatus && status !== this._lastStatus && status !== "idle") {
      this._compose = null;
      if (status === "active" && this._lastStatus === "idle") this.toast(this.t("custom_closed", { name: st.attributes.timer_name }));
    }
    // "Snoozed" lasts while the snoozed timer runs on; it ends when the timer does
    if (this._snoozedId && st?.attributes.timer_id !== this._snoozedId) this._snoozedId = null;
    this._lastStatus = status;
    if (this._bell) this._bell.ringing = status === "ringing";
  }

  render() {
    if (!this.hass || !this._config || !this._t) return nothing;
    const entityId = resolveEntity(this.hass, this._config, "station");
    const st = entityId && this.hass.states[entityId];
    if (!st && this._config.device && resolveEntity(this.hass, this._config, "timers")) {
      // the area's Home Timer device (one Overview Plus rule for all of Home Timer's devices): the area card
      if (!this._areaCard) {
        this._areaCard = document.createElement("home-timer-area-card");
        this._areaCard.setConfig(this._config);
      }
      this._areaCard.hass = this.hass;
      return this._areaCard;
    }
    if (!st) return this.missing(entityId);
    const a = st.attributes;
    const name = this._config.name || a.friendly_name || entityId;
    const icon = this._config.icon || a.icon || (a.by_power ? "mdi:flash" : "mdi:stove");
    const offline = !this.connected || st.state === "unavailable";
    const status = offline ? "offline" : st.state;
    if (a.by_washdata) return this.renderWashData(entityId, st, name, this._config.icon || a.icon || "mdi:washing-machine", status);
    const powerDone = a.by_power === "until_off";
    if (powerDone) return this.renderPower(entityId, st, name, icon, status);

    let body;
    let cls = "";
    if (status === "offline") {
      body = this.renderOffline(name, icon, a);
      cls = "offline";
    } else if (status === "ringing") {
      cls = "ring";
      body = html`${this.header(icon, name, this.t("ringing"), "ring")}
        <div>
          <div class="big"><ha-icon icon="mdi:bell-ring"></ha-icon>${overtime(secondsSince(a.finished_at))}</div>
          <div class="sub">${this.t("done", { name: a.timer_name })} · ${this.clock(a.finished_at)}</div>
        </div>
        ${this.ringingBar({
          onStop: () => this.acknowledge(entityId, a),
          onSnooze: () => {
            this._snoozedId = a.timer_id;
            this.call("add_time", entityId, { timer_id: a.timer_id, duration: asDuration(60) });
          },
        })}`;
    } else if (status === "active" || status === "paused") {
      cls = status === "active" ? "run" : "";
      const paused = status === "paused";
      const left = paused ? a.remaining : secondsUntil(a.ends_at);
      const share = a.duration ? Math.min(100, Math.max(0, (100 * left) / a.duration)) : 0; // what is left
      const snoozed = this._snoozedId === a.timer_id && !paused;
      const label = paused ? this.t("paused") : snoozed ? this.t("snoozed") : this.t("running");
      const sub = paused
        ? `${a.timer_name} · ${this.t("paused_lc")}`
        : snoozed
          ? `${a.timer_name} · ${this.t("rings_again", { time: this.clock(a.ends_at) })}`
          : `${a.timer_name} · ${this.t("ends", { time: this.clock(a.ends_at) })}`;
      body = html`${this.header(icon, name, label, paused ? "" : "run")}
        ${this._compose
          ? this.composePanel((s) => this.startCustom(entityId, a, s))
          : html`<div>
                <div class="big ${paused ? "dim" : ""}">${hms(left)}</div>
                <div class="sub">${sub}</div>
              </div>
              ${this.bar(share, { paused })}
              ${this.controls({
                paused,
                onPause: () => this.call("pause", entityId, { timer_id: a.timer_id }),
                onResume: () => this.call("resume", entityId, { timer_id: a.timer_id }),
                onStop: () => this.stop(entityId, a),
                onAdd: (s) => this.call("add_time", entityId, { timer_id: a.timer_id, duration: asDuration(s) }),
              })}`}`;
    } else {
      body = html`${this.header(icon, name, this._compose ? this.t("custom_timer") : this.t("ready"))}
        ${this._compose ? this.composePanel((s) => this.startCustom(entityId, a, s)) : this.startGrid(entityId, a)}`;
    }
    return html`<ha-card class=${cls}><div class="cd">${body}${this.toastView()}</div></ha-card>`;
  }

  renderOffline(name, icon, a) {
    const left = a.ends_at ? secondsUntil(a.ends_at) : a.remaining;
    return html`${this.header(icon, name, this.t("reconnecting"))}
      <div>
        <div class="big dim">${left != null ? hms(left) : "–"}</div>
        <div class="sub">${this.t("last_known")}${a.timer_name ? ` · ${a.timer_name}` : ""}</div>
      </div>`;
  }

  startGrid(entityId, a) {
    if (a.manual_controls === false) return html`<div class="empty">${this.t("no_timer")}</div>`;
    const presets = a.presets || [];
    const many = presets.length > SHOWN_PRESETS + 1 && !this._more;
    const shown = many ? presets.slice(0, SHOWN_PRESETS) : presets;
    return html`${presets.length
        ? html`<div class="row">
            ${shown.map((p) => this.btn(p, null, () => this.call("start", entityId, { preset: p })))}
            ${many ? this.btn(this.t("more", { count: presets.length - SHOWN_PRESETS }), "mdi:dots-horizontal", () => (this._more = true)) : nothing}
          </div>`
        : nothing}
      ${this.customRow()}`;
  }

  startCustom(entityId, a, seconds) {
    const previous = a.timer_id ? { id: a.timer_id, name: a.timer_name } : null;
    this.call("start", entityId, { name: this.t("custom_timer"), duration: asDuration(seconds) }).then((ok) => {
      if (ok && previous) this.toast(this.t("replaced", { name: previous.name }), () => this.restore(entityId, previous.id));
    });
  }

  stop(entityId, a) {
    this.call("cancel", entityId, { timer_id: a.timer_id }).then((ok) =>
      ok &&
      this.toast(this.t("stopped", { name: a.timer_name }), () => this.restore(entityId, a.timer_id)),
    );
  }

  acknowledge(entityId, a, name) {
    this.call("acknowledge", entityId, { timer_id: a.timer_id }).then((ok) =>
      ok &&
      this.toast(this.t("stopped", { name: name || a.timer_name }), () => this.restore(entityId, a.timer_id)),
    );
  }

  // a power station that rings when its appliance is done: no presets, one estimate
  renderPower(entityId, st, name, icon, status) {
    const a = st.attributes;
    const watts = a.power_sensor ? this.hass.states[a.power_sensor] : undefined;
    const power = watts && !Number.isNaN(Number(watts.state)) ? `${Math.round(Number(watts.state))} W` : "";
    let body;
    let cls = "";
    if (status === "offline") {
      cls = "offline";
      body = this.renderOffline(name, icon, a);
    } else if (status === "ringing") {
      cls = "ring";
      body = html`${this.header(icon, name, this.t("ringing"), "ring")}
        <div>
          <div class="big"><ha-icon icon="mdi:bell-ring"></ha-icon>${overtime(secondsSince(a.finished_at))}</div>
          <div class="sub">${this.t("done", { name: a.timer_name || name })} · ${this.clock(a.finished_at)}</div>
        </div>
        ${this.ringingBar({ onStop: () => this.acknowledge(entityId, a, a.timer_name || name) })}`;
    } else if (status === "active") {
      cls = "run";
      const elapsed = secondsSince(a.started_at) ?? 0;
      const left = a.usual_duration ? a.usual_duration - elapsed : null;
      const estimate = left == null ? hms(elapsed) : left > 60 ? `~${Math.ceil(left / 60)} min` : left > 0 ? "~1 min" : this.t("any_moment");
      const sub = left == null ? [this.t("running_lc"), power] : [this.t("usually"), this.t("running_for", { time: hms(elapsed) }), power];
      // while it learns (fewer marked runs than suggestions need): mark the real end
      const doneButton = a.learning ? this.deviceEntity(entityId, "button", "done_now") : undefined;
      body = html`${this.header(icon, name, this.t("running"), "run")}
        <div>
          <div class="big">${estimate}</div>
          <div class="sub">${sub.filter(Boolean).join(" · ")}</div>
        </div>
        ${left != null ? this.bar(Math.min(100, Math.max(0, (100 * left) / a.usual_duration)), { estimate: true }) : nothing}
        <div class="row ${doneButton ? "" : "one"}">
          ${doneButton
            ? a.marked_now
              ? this.btn(this.t("marked"), "mdi:flag-checkered", () => this.hass.callService("button", "press", {}, { entity_id: doneButton }), "on")
              : this.btn(this.t("its_done"), "mdi:flag-outline", () => this.hass.callService("button", "press", {}, { entity_id: doneButton }))
            : nothing}
          ${this.btn(this.t("dont_ring"), "mdi:bell-off-outline", () =>
            this.call("cancel", entityId, { timer_id: a.timer_id }).then((ok) => ok && this.toast(this.t("wont_ring"), () => this.restore(entityId, a.timer_id))),
          )}
        </div>
        ${doneButton ? html`<div class="note">${this.t("learning", { count: a.marked_runs ?? 0, total: a.marks_needed ?? 3 })}</div>` : nothing}`;
    } else if (a.running) {
      body = html`${this.header(icon, name, this.t("running"))}
        <div>
          <div class="big dim">–</div>
          <div class="sub">${[this.t("wont_ring_this_time"), power].filter(Boolean).join(" · ")}</div>
        </div>`;
    } else {
      body = html`${this.header(icon, name, this.t("off"))}
        <div>
          <div class="big dim">–</div>
          <div class="sub">${a.last_run ? this.t("last_run", { time: hms(a.last_run) }) : this.t("no_runs")}</div>
        </div>
        <div class="note">${this.t("rings_when_done")}</div>`;
    }
    return html`<ha-card class=${cls}><div class="cd">${body}${this.toastView()}</div></ha-card>`;
  }

  // a station following WashData: WashData's time left, program, phase and progress
  renderWashData(entityId, st, name, icon, status) {
    const a = st.attributes;
    const wd = a.washdata_state;
    const power = a.power != null ? `${Math.round(a.power)} W` : "";
    const lastLine = a.last_run
      ? this.t("wd_last", { program: a.last_program || this.t("wd_cycle"), time: longDuration(a.last_run), when: this.when(a.last_at) })
      : this.t("no_runs");
    let body;
    let cls = "";
    if (status === "offline" || (wd == null && a.running)) {
      cls = "offline";
      body = html`${this.header(icon, name, this.t("wd_unavailable"))}
        <div>
          <div class="big dim">${this.washdataLeft(a) ?? "–"}</div>
          <div class="sub">${[this.t("last_known"), a.program, a.phase].filter(Boolean).join(" · ")}</div>
        </div>`;
    } else if (status === "ringing") {
      cls = "ring";
      body = html`${this.header(icon, name, this.t("ringing"), "ring")}
        <div>
          <div class="big"><ha-icon icon="mdi:bell-ring"></ha-icon>${overtime(secondsSince(a.finished_at))}</div>
          <div class="sub">${this.t("done", { name: a.last_program || a.program || name })} · ${this.clock(a.finished_at)}</div>
        </div>
        ${this.ringingBar({ onStop: () => this.acknowledge(entityId, a, a.last_program || a.program || name) })}`;
    } else if (a.running) {
      const paused = wd === "paused" || wd === "user_paused";
      const ours = status === "active";
      const elapsed = secondsSince(a.started_at) ?? 0;
      let big;
      const left = this.washdataLeft(a);
      if (left != null) big = left; // WashData's estimate, steadied: "~12 min" or "~3–15 min"
      else if (!a.program && a.usual_duration && elapsed > 600) big = `~${longDuration(Math.max(60, a.usual_duration - elapsed))}`;
      else big = hms(elapsed);
      const program = a.program || (a.remaining_min == null && elapsed <= 600 ? this.t("wd_detecting") : this.t("wd_unknown_program"));
      const sub = paused
        ? [a.program, this.t("wd_paused_at_machine")]
        : [program, a.phase, !a.program && a.usual_duration && elapsed > 600 ? this.t("usually") : null, power];
      cls = ours && !paused ? "run" : "";
      body = html`${this.header(icon, name, paused ? this.t("paused") : this.t("running"), paused ? "" : "run")}
        <div>
          <div class="big ${paused || !ours ? "dim" : ""}">${ours ? big : "–"}</div>
          <div class="sub">${ours ? sub.filter(Boolean).join(" · ") : [this.t("wont_ring_this_time"), power].filter(Boolean).join(" · ")}</div>
        </div>
        ${ours ? this.washdataBar(a, paused) : nothing}
        ${ours
          ? html`<div class="row one">${this.btn(this.t("dont_ring"), "mdi:bell-off-outline", () =>
              this.call("cancel", entityId, { timer_id: a.timer_id }).then((ok) => ok && this.toast(this.t("wont_ring"), () => this.restore(entityId, a.timer_id))),
            )}</div>`
          : nothing}`;
    } else {
      body = html`${this.header(icon, name, this.t("off"))}
        <div>
          <div class="big dim">–</div>
          <div class="sub">${lastLine}</div>
        </div>
        <div class="note">${a.on_done === "show" ? this.t("wd_shows_end") : this.t("wd_rings_when_done")}</div>`;
    }
    return html`<ha-card class=${cls}><div class="cd">${body}${this.toastView()}</div></ha-card>`;
  }

  // WashData's minutes left now: [low, high] (the low end counts down here too, between updates)
  washdataRange(a) {
    if (a.remaining_min == null) return null;
    const counted = a.remaining_min_at ? Math.max(0, (now() - Date.parse(a.remaining_min_at)) / 60000) : 0;
    const low = Math.max(0, a.remaining_min - counted);
    const high = Math.max(low, a.remaining_max ?? low);
    return high - low <= Math.max(2, 0.1 * high) ? [low, low] : [low, high];
  }

  washdataLeft(a) {
    const range = this.washdataRange(a);
    if (!range) return null;
    const [low, high] = range;
    if (low === high) return `~${longDuration(low * 60)}`;
    return high >= 60 ? `~${rangeHours(low, high)}` : `~${Math.round(low)}–${Math.round(high)} min`;
  }

  // WashData's cycle: what is left as a draining, dashed bar (an estimate) – up to WashData's own
  // value as an outline while it is a range – and the program's phases under it
  washdataBar(a, paused) {
    const range = this.washdataRange(a);
    const elapsed = (secondsSince(a.started_at) ?? 0) / 60;
    const total = Math.max(a.total_minutes || 0, range ? elapsed + range[1] : 0);
    const pct = (m) => (total ? Math.min(100, Math.max(0, (100 * m) / total)) : 0);
    const phases = a.phases; // drawn in WashData's phase editor, from its program sensor
    let labels = nothing;
    if (phases?.length) {
      // as WashData places them: minutes into the program, over its length (or the usual one)
      const span = Math.max(...phases.map((p) => p.end), total || (a.usual_duration ? a.usual_duration / 60 : 0));
      labels = html`<div class="phases">${phases.map((p) => {
        const cls = p.name === a.phase ? "on" : p.end <= elapsed ? "past" : "";
        return html`<span class=${cls} style="left:${(100 * p.start) / span}%;width:${(100 * (p.end - p.start)) / span}%">${p.name}</span>`;
      })}</div>`;
    }
    if (!range) return labels === nothing ? nothing : html`<div>${labels}</div>`; // no estimate yet: no bar
    return html`<div>${this.bar(pct(range[0]), { paused, estimate: true, upTo: range[1] > range[0] ? pct(range[1]) : null })}${labels}</div>`;
  }

  // a countdown bar: filled is what is left, draining from the left; dashed: an estimate
  bar(share, { paused = false, estimate = false, upTo = null } = {}) {
    return html`<div class="bar ${paused ? "dim" : ""} ${estimate ? "est" : ""}">
      ${upTo != null ? html`<u style="width:${upTo}%"></u>` : nothing}<i style="width:${share}%"></i>
    </div>`;
  }

  when(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    const today = new Date().toDateString() === d.toDateString();
    return today ? this.clock(iso) : d.toLocaleDateString(this.hass?.locale?.language || undefined, { day: "numeric", month: "short" });
  }

  deviceEntity(entityId, domain, key) {
    const device = this.hass.entities?.[entityId]?.device_id;
    if (!device) return undefined;
    return Object.values(this.hass.entities).find(
      (e) => e.device_id === device && e.platform === DOMAIN && e.translation_key === key && e.entity_id.startsWith(`${domain}.`),
    )?.entity_id;
  }
}

// ------------------------------------------------------------------ area card

class HomeTimerAreaCard extends HomeTimerCardBase {
  static properties = { ...HomeTimerCardBase.properties, _selected: { state: true } };

  static getStubConfig(hass) {
    const entity = Object.values(hass.entities || {}).find((e) => e.platform === DOMAIN && e.translation_key === "timers");
    return { entity: entity?.entity_id || "" };
  }

  static getConfigForm() {
    return {
      schema: [
        { name: "entity", required: true, selector: { entity: { filter: { integration: DOMAIN, domain: "sensor" } } } },
        { name: "name", selector: { text: {} } },
        { name: "sound", selector: { boolean: {} } },
      ],
      computeLabel: (s) => editorLabel(s.name === "entity" ? { name: "area" } : s),
    };
  }

  // the area's own timers: those of stations have their station card
  timers(a) {
    const order = { ringing: 0, active: 1, paused: 2 };
    const left = (t) => (t.status === "active" && t.ends_at ? secondsUntil(t.ends_at) : t.remaining ?? Infinity);
    return (a.timers || []).filter((t) => !t.station).sort((x, y) => order[x.status] - order[y.status] || left(x) - left(y));
  }

  willUpdate(changed) {
    super.willUpdate(changed);
    if (!changed.has("hass") || !this.hass) return;
    const st = this.hass.states[resolveEntity(this.hass, this._config, "timers")];
    const ringing = (st?.attributes.timers || []).some((t) => !t.station && t.status === "ringing");
    if (this._bell) this._bell.ringing = ringing;
  }

  render() {
    if (!this.hass || !this._config || !this._t) return nothing;
    const entityId = resolveEntity(this.hass, this._config, "timers");
    const st = entityId && this.hass.states[entityId];
    if (!st) return this.missing(entityId);
    const a = st.attributes;
    const offline = !this.connected || st.state === "unavailable";
    const timers = this.timers(a);
    const ringing = timers.filter((t) => t.status === "ringing");
    const reg = this.hass.entities?.[entityId];
    const areaId = reg?.area_id || this.hass.devices?.[reg?.device_id]?.area_id;
    const name = this._config.name || this.hass.areas?.[areaId]?.name || this.t("timers");
    const status = offline ? this.t("reconnecting") : ringing.length ? this.t("ringing_count", { count: ringing.length }) : "";
    // selected: the tapped row; one timer alone is selected by itself; a single ringing one opens its bar
    const ids = new Set(timers.map((x) => x.id));
    let selected = ids.has(this._selected) ? this._selected : null;
    if (!selected && timers.length === 1) selected = timers[0].id;
    if (!selected && ringing.length === 1) selected = ringing[0].id;

    const rows = [];
    let stopAllShown = false;
    for (const tm of timers) {
      rows.push(this.row(tm, tm.id === selected && !(ringing.length > 1 && tm.status === "ringing" && this._selected !== tm.id)));
      if (tm.id === selected && (ringing.length < 2 || tm.status !== "ringing" || this._selected === tm.id)) {
        rows.push(this.rowControls(entityId, tm));
      }
      if (ringing.length > 1 && tm === ringing[ringing.length - 1] && !stopAllShown) {
        stopAllShown = true;
        rows.push(
          this.ringingBar({
            stopLabel: this.t("stop_all", { count: ringing.length }),
            onStop: () => ringing.forEach((r) => this.call("acknowledge", entityId, { timer_id: r.id })),
          }),
        );
      }
    }
    const body = offline
      ? html`${this.header("mdi:alarm", name, status)}${timers.map((tm) => this.row(tm, false, true))}`
      : html`${this.header("mdi:alarm", name, status, ringing.length ? "ring" : "")}
          ${this._compose
            ? this.composePanel((s) => this.call("start", entityId, { name: this.t("custom_timer"), duration: asDuration(s) }))
            : html`${timers.length ? rows : html`<div class="empty">${this.t("no_timer")}</div>`}
                <div class="sep"></div>
                ${this.quickGrid(entityId, a, timers)}`}`;
    return html`<ha-card class=${offline ? "offline" : ""}><div class="cd">${body}${this.toastView()}</div></ha-card>`;
  }

  row(tm, selected, inert = false) {
    const cls = { ringing: "ring", active: "run", paused: "pause" }[tm.status] || "";
    const icon = { ringing: "mdi:bell-ring", active: "mdi:timer-sand", paused: "mdi:pause" }[tm.status];
    const time =
      tm.status === "ringing"
        ? overtime(secondsSince(tm.finished_at))
        : tm.status === "active"
          ? hms(secondsUntil(tm.ends_at))
          : hms(tm.remaining ?? 0);
    return html`<button
      class="r ${cls} ${selected ? "sel" : ""}"
      ?disabled=${inert}
      aria-expanded=${selected ? "true" : "false"}
      @click=${() => (this._selected = this._selected === tm.id ? "" : tm.id)}
    >
      <ha-icon .icon=${icon}></ha-icon><span class="nm">${tm.name}</span><span class="t">${time}</span>
    </button>`;
  }

  rowControls(entityId, tm) {
    if (tm.status === "ringing") {
      return this.ringingBar({
        onStop: () =>
          this.call("acknowledge", entityId, { timer_id: tm.id }).then((ok) => ok && this.toast(this.t("stopped", { name: tm.name }), () => this.restore(entityId, tm.id))),
        onSnooze: () => this.call("add_time", entityId, { timer_id: tm.id, duration: asDuration(60) }),
      });
    }
    return this.controls({
      paused: tm.status === "paused",
      onPause: () => this.call("pause", entityId, { timer_id: tm.id }),
      onResume: () => this.call("resume", entityId, { timer_id: tm.id }),
      onStop: () =>
        this.call("cancel", entityId, { timer_id: tm.id }).then((ok) => ok && this.toast(this.t("stopped", { name: tm.name }), () => this.restore(entityId, tm.id))),
      onAdd: (s) => this.call("add_time", entityId, { timer_id: tm.id, duration: asDuration(s) }),
    });
  }

  quickGrid(entityId, a, timers) {
    const quick = a.quick_timers || [];
    const buttons = quick.map((q) => {
        const run = timers.find((tm) => tm.preset === q || tm.name === q);
        if (!run) return this.btn(q, null, () => this.call("start", entityId, { preset: q }));
        const label =
          run.status === "ringing"
            ? `${q} ${overtime(secondsSince(run.finished_at))}`
            : `${q} ${run.status === "active" ? hms(secondsUntil(run.ends_at)) : hms(run.remaining ?? 0)}`;
        return this.btn(label, null, () => (this._selected = run.id), run.status === "ringing" ? "ringq" : "on");
      });
    return html`${quick.length ? html`<div class="row">${buttons}</div>` : nothing}${this.customRow()}`;
  }
}

customElements.get("home-timer-station-card") || customElements.define("home-timer-station-card", HomeTimerStationCard);
customElements.get("home-timer-area-card") || customElements.define("home-timer-area-card", HomeTimerAreaCard);

window.customCards = window.customCards || [];
for (const [type, name, description] of [
  ["home-timer-station-card", "Home Timer station", "A station's timer: presets, custom time, pause, stop, ringing."],
  ["home-timer-area-card", "Home Timer area", "An area's timers without a station, its quick timers and a custom time."],
]) {
  if (!window.customCards.some((c) => c.type === type)) {
    window.customCards.push({ type, name, description, preview: true, documentationURL: "https://github.com/financelurker/ha-home-timer/blob/main/docs/cards.md" });
  }
}
