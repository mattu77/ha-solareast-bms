/*
 * SolarEast battery card for Home Assistant.
 * Shows the whole stack, every pack with its cells, and any active alarms.
 *
 *   type: custom:solareast-battery-card
 *   entity: sensor.<battery>_battery_overview   # optional, auto-detected
 *   title: Battery                               # optional
 *   language: pl                                 # optional: en or pl (default: Home Assistant's language)
 *   details: false                               # optional: hide the pack tiles
 *   min_width: 420                               # optional: pixels; narrower than this the card scrolls sideways
 *   max_width: 700                               # optional: pixels or e.g. "60%"; the card stops growing and is centred
 *
 * `custom:solareast-battery-card-light` is the same card with the pack tiles always hidden.
 *   scale: 1.1                                   # optional size factor (default 1.1)
 *
 * Part of ha-solareast-bms, GPL-3.0.
 */
const LEVEL_COLORS = [
  "var(--success-color, #43a047)",
  "var(--warning-color, #ffa600)",
  "var(--deep-orange-color, #ff5722)",
  "var(--error-color, #db4437)",
];
// Texts in English and Polish; the card follows Home Assistant's language (or `language:` in the card).
const I18N = {
  en: {
    title: "Battery", levels: ["No alarm", "1st class alarm", "2nd class alarm", "3rd class alarm"],
    charging: "Charging", discharging: "Discharging", standing: "Standing",
    not_answering: "The battery is not answering.",
    no_entity: "No SolarEast battery overview entity found. Set <code>entity</code> in the card.",
    alarms_loading: "Alarms loading", no_alarms: "No alarms", alarm_count: (n) => `${n} alarm${n === 1 ? "" : "s"}`,
    cell: "Cell", pack: "Pack", estimated: "Estimated",
    disagree: (n) => `The BMS figure and the estimate disagree by ${n} points.`,
    voltage: "Voltage", power: "Power", current: "Current", spread: "Cell spread", temperature: "Temperature", health: "Health · cycles",
    waiting: "Waiting for the per-cell data (about three minutes after start).",
    scale_note: (lo, hi) => `Bars are cell voltages on one shared scale (${lo}–${hi}); the outlined bars are the lowest and highest cell of the stack.`,
    alarms: {},
  },
  pl: {
    title: "Magazyn energii", levels: ["Brak alarmu", "Alarm 1. klasy", "Alarm 2. klasy", "Alarm 3. klasy"],
    charging: "Ładowanie", discharging: "Rozładowanie", standing: "Spoczynek",
    not_answering: "Magazyn energii nie odpowiada.",
    no_entity: "Nie znaleziono encji przeglądu magazynu SolarEast. Ustaw <code>entity</code> w karcie.",
    alarms_loading: "Wczytywanie alarmów", no_alarms: "Brak alarmów",
    alarm_count: (n) => `${n} ${n === 1 ? "alarm" : n % 10 >= 2 && n % 10 <= 4 && (n % 100 < 12 || n % 100 > 14) ? "alarmy" : "alarmów"}`,
    cell: "Ogniwo", pack: "Pakiet", estimated: "Szacowane",
    disagree: (n) => `Wskazanie BMS i szacunek różnią się o ${n} pkt.`,
    voltage: "Napięcie", power: "Moc", current: "Prąd", spread: "Rozrzut ogniw", temperature: "Temperatura", health: "Kondycja · cykle",
    waiting: "Oczekiwanie na dane ogniw (około trzech minut po starcie).",
    scale_note: (lo, hi) => `Słupki to napięcia ogniw we wspólnej skali (${lo}–${hi}); obramowane słupki to najniższe i najwyższe ogniwo magazynu.`,
    alarms: {
      pack_overvoltage: "Za wysokie napięcie magazynu", pack_undervoltage: "Za niskie napięcie magazynu",
      cell_overvoltage: "Za wysokie napięcie ogniwa", cell_undervoltage: "Za niskie napięcie ogniwa",
      cell_overtemperature: "Za wysoka temperatura ogniw", cell_undertemperature: "Za niska temperatura ogniw",
      hardware_overtemperature: "Za wysoka temperatura elektroniki", hardware_undertemperature: "Za niska temperatura elektroniki",
      charge_overcurrent: "Za duży prąd ładowania", discharge_overcurrent: "Za duży prąd rozładowania",
      soc_low: "Niski stan naładowania", cell_voltage_difference: "Różnica napięć ogniw", temperature_difference: "Różnica temperatur",
    },
  },
};
const STATE_ICONS = { charging: "mdi:battery-charging", discharging: "mdi:battery-arrow-down", standing: "mdi:battery" };

const esc = (v) =>
  String(v).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const num = (v, digits = 0, unit = "") =>
  v === null || v === undefined || Number.isNaN(Number(v)) ? "–" : `${Number(v).toFixed(digits)}${unit}`;
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

function findOverview(hass) {
  return Object.keys(hass.states).find(
    (id) => id.startsWith("sensor.") && hass.states[id].attributes.solareast_overview === true
  );
}

const STYLE = `
  :host { display: block; }
  ha-card { font-size: calc(100% * var(--k)); padding: calc(16px * var(--k)); }
  /* optional minimum width: below it the card scrolls sideways instead of squeezing its contents */
  :host([data-minw]) ha-card { overflow-x: auto; }
  /* optional maximum width: the card stops growing there and is centred in the space it was given */
  :host([data-maxw]) ha-card { box-sizing: border-box; max-width: var(--maxw); margin-left: auto; margin-right: auto; }
  .inner { min-width: var(--minw, 0); }
  .head { display: flex; align-items: center; gap: calc(8px * var(--k)); flex-wrap: wrap; margin-bottom: calc(12px * var(--k)); }
  .title { font-size: 1.25em; font-weight: 500; flex: 1 1 auto; min-width: 0; }
  .chip { display: inline-flex; align-items: center; gap: calc(4px * var(--k)); padding: 2px calc(10px * var(--k)); border-radius: calc(999px * var(--k));
          font-size: 0.85em; line-height: 1.8; white-space: nowrap;
          background: var(--secondary-background-color); color: var(--primary-text-color); }
  .chip ha-icon { --mdc-icon-size: calc(16px * var(--k)); }
  .chip.alarm { color: #fff; font-weight: 500; }
  .top { display: flex; gap: calc(16px * var(--k)); align-items: center; flex-wrap: wrap; }
  .gauge { flex: 1 1 calc(220px * var(--k)); min-width: calc(200px * var(--k)); }
  .shell { position: relative; height: calc(54px * var(--k)); border: 2px solid var(--primary-text-color); border-radius: calc(8px * var(--k));
           margin-right: calc(8px * var(--k)); opacity: 0.95; }
  .shell::after { content: ""; position: absolute; right: -9px; top: calc(16px * var(--k)); width: calc(6px * var(--k)); height: calc(18px * var(--k));
                  background: var(--primary-text-color); border-radius: 0 calc(3px * var(--k)) calc(3px * var(--k)) 0; }
  .fill { position: absolute; left: 2px; top: 2px; bottom: 2px; border-radius: calc(4px * var(--k)); transition: width 0.6s; }
  .marker { position: absolute; top: -5px; bottom: -5px; width: 0; border-left: 2px dashed var(--primary-text-color); }
  .big { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center;
         font-size: 1.5em; font-weight: 600; text-shadow: 0 0 calc(4px * var(--k)) var(--card-background-color, #fff); }
  .legend { display: flex; justify-content: space-between; gap: calc(8px * var(--k)); flex-wrap: wrap; margin-top: calc(6px * var(--k));
            font-size: 0.85em; color: var(--secondary-text-color); }
  .legend b { color: var(--primary-text-color); font-weight: 500; }
  .dash { display: inline-block; width: 0; height: calc(10px * var(--k)); border-left: 2px dashed var(--primary-text-color);
          margin-right: calc(5px * var(--k)); vertical-align: -1px; }
  .swatch { display: inline-block; width: calc(10px * var(--k)); height: calc(10px * var(--k)); border-radius: 2px; margin-right: calc(5px * var(--k)); }
  .stats { flex: 1 1 calc(200px * var(--k)); display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: calc(6px * var(--k)) calc(12px * var(--k)); }
  .stat .k { font-size: 0.8em; color: var(--secondary-text-color); }
  .stat .v { font-size: 1.05em; font-weight: 500; }
  .alarms { margin-top: calc(12px * var(--k)); display: flex; flex-direction: column; gap: calc(4px * var(--k)); }
  .alarmrow { display: flex; align-items: center; gap: calc(8px * var(--k)); padding: calc(6px * var(--k)) calc(10px * var(--k)); border-radius: calc(6px * var(--k));
              border-left: calc(4px * var(--k)) solid; background: var(--secondary-background-color); font-size: 0.92em; }
  .alarmrow .n { flex: 1 1 auto; font-weight: 500; }
  .alarmrow .c { color: var(--secondary-text-color); white-space: nowrap; }
  .packs { margin-top: calc(14px * var(--k)); display: grid; gap: calc(8px * var(--k));
           grid-template-columns: 1fr; } /* one pack per row, always stacked */
  .pack { border: 1px solid var(--divider-color); border-left-width: calc(4px * var(--k)); border-radius: calc(8px * var(--k)); padding: calc(8px * var(--k)) calc(10px * var(--k)); }
  .pack.bad { background: color-mix(in srgb, var(--lvl) 10%, transparent); }
  .packhead { display: flex; align-items: baseline; gap: calc(8px * var(--k)); }
  .packhead .name { font-weight: 600; flex: 1 1 auto; }
  .packhead .pv { font-size: 0.9em; color: var(--secondary-text-color); white-space: nowrap; }
  .packhead ha-icon { --mdc-icon-size: calc(18px * var(--k)); align-self: center; }
  .cells { display: flex; align-items: flex-end; gap: 2px; height: calc(44px * var(--k)); margin: calc(6px * var(--k)) 0 calc(4px * var(--k)); }
  .cell { flex: 1 1 0; min-width: calc(3px * var(--k)); border-radius: 2px 2px 0 0; background: var(--primary-color); opacity: 0.85; }
  .cell.lo, .cell.hi { opacity: 1; outline: 1px solid var(--primary-text-color); outline-offset: -1px; }
  .packfoot { display: flex; justify-content: space-between; gap: calc(8px * var(--k)); font-size: 0.8em;
              color: var(--secondary-text-color); flex-wrap: wrap; }
  .issue { margin-top: calc(4px * var(--k)); font-size: 0.82em; font-weight: 500; }
  .note { margin-top: calc(10px * var(--k)); font-size: 0.8em; color: var(--secondary-text-color); }
  .missing { padding: calc(8px * var(--k)); color: var(--secondary-text-color); }
  [data-entity] { cursor: pointer; border-radius: 4px; }
  .stat[data-entity]:hover, .legend [data-entity]:hover { background: color-mix(in srgb, var(--primary-text-color) 6%, transparent); }
  .cell[data-entity]:hover { opacity: 1; filter: brightness(1.2); }
  [data-entity]:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 1px; }
`;


// `min_width` / `max_width` card options: a number of pixels or any CSS length (e.g. "60%").
function applyWidths(card, min, max) {
  const css = (value) => (value === undefined || value === null || value === "" ? "" : /^[0-9.]+$/.test(String(value)) ? `${value}px` : String(value));
  for (const [name, attr, value] of [["--minw", "data-minw", css(min)], ["--maxw", "data-maxw", css(max)]]) {
    if (value) {
      card.style.setProperty(name, value);
      card.setAttribute(attr, "");
    } else {
      card.style.removeProperty(name);
      card.removeAttribute(attr);
    }
  }
}

class SolarEastBatteryCard extends HTMLElement {
  static getStubConfig(hass) {
    return { entity: (hass && findOverview(hass)) || "" };
  }

  setConfig(config) {
    this._config = config || {};
    this._last = null;
    if (this._hass) this._render();
  }

  set hass(hass) {
    this._hass = hass;
    const id = this._entityId();
    const st = id ? hass.states[id] : undefined;
    if (st === this._last) return; // state objects are replaced only when they change
    this._last = st;
    this._render();
  }

  getCardSize() {
    if (this._config && this._config.details === false) return 4;
    const packs = this._last && this._last.attributes.packs ? this._last.attributes.packs.length : 5;
    return 4 + Math.ceil(packs / 2) * 2;
  }

  _entityId() {
    return (this._config && this._config.entity) || (this._hass && findOverview(this._hass));
  }

  _render() {
    if (!this.shadowRoot) {
      this.attachShadow({ mode: "open" });
      // a figure with an entity of its own opens that entity's more-info dialog (history)
      const open = (ev) => {
        const target = ev.target.closest && ev.target.closest("[data-entity]");
        if (!target || (ev.type === "keydown" && ev.key !== "Enter" && ev.key !== " ")) return;
        ev.preventDefault();
        this.dispatchEvent(new CustomEvent("hass-more-info", { detail: { entityId: target.dataset.entity }, bubbles: true, composed: true }));
      };
      this.shadowRoot.addEventListener("click", open);
      this.shadowRoot.addEventListener("keydown", open);
    }
    const hass = this._hass;
    const id = this._entityId();
    const st = id && hass ? hass.states[id] : undefined;
    const lang = String((this._config && this._config.language) || (hass && hass.locale && hass.locale.language) || (hass && hass.language) || "en").slice(0, 2);
    const T = I18N[lang] || I18N.en;
    const LEVEL_NAMES = T.levels;
    const details = !(this._config && this._config.details === false); // false: gauge and figures only
    const alarmName = (x) => T.alarms[x.key] || x.name; // the integration supplies the English name
    const title = esc((this._config && this._config.title) || T.title);
    const scale = clamp(Number((this._config && this._config.scale) || 1.1) || 1.1, 0.5, 3);
    this.style.setProperty("--k", String(scale));
    applyWidths(this, this._config && this._config.min_width, this._config && this._config.max_width);
    if (!st || st.state === "unavailable" || !st.attributes.solareast_overview) {
      this.shadowRoot.innerHTML = `<style>${STYLE}</style><ha-card><div class="head"><div class="title">${title}</div></div>
        <div class="missing">${
          st ? T.not_answering : T.no_entity
        }</div></ha-card>`;
      return;
    }
    const a = st.attributes;
    // attributes that open an entity's history when clicked (only entities that have a state)
    const ents = a.entities || {};
    const link = (key) => {
      const eid = ents[key];
      return eid && hass.states[eid] ? ` data-entity="${esc(eid)}" tabindex="0" role="button"` : "";
    };
    const packs = Array.isArray(a.packs) ? a.packs : [];
    const alarms = Array.isArray(a.alarms) ? a.alarms : [];
    const worst = Math.max(0, ...alarms.map((x) => x.level), ...packs.map((p) => p.level || 0));
    const state = a.battery_state || st.state;

    const est = a.soc_estimated;
    const bms = a.soc;
    // The bar shows the BMS figure; the dashed line marks the estimate (energy counted from the last full charge).
    const shown = bms !== null && bms !== undefined ? bms : est;
    const fillColor =
      shown === null || shown === undefined ? "var(--disabled-color, #999)"
      : shown <= 10 ? LEVEL_COLORS[3] : shown <= 20 ? LEVEL_COLORS[1] : LEVEL_COLORS[0];
    const differs = est !== null && est !== undefined && bms !== null && bms !== undefined && Math.abs(est - bms) >= 15;

    // Common scale for all cell bars so packs can be compared with each other.
    const all = packs.flatMap((p) => p.cells || []);
    const lo = all.length ? Math.min(...all) : 0;
    const hi = all.length ? Math.max(...all) : 1;
    const pad = Math.max(0.005, (hi - lo) * 0.25);
    const base = lo - pad;
    const span = hi + pad - base;

    // Each cell is coloured by its own voltage against the BMS's cell limits.
    const limits = a.cell_limits || {};
    const cellLevel = (v) => {
      let level = 0;
      (limits.under || []).forEach((t, i) => { if (v <= t) level = Math.max(level, i + 1); });
      (limits.over || []).forEach((t, i) => { if (v >= t) level = Math.max(level, i + 1); });
      return level;
    };

    const alarmChip = !a.alarms_known
      ? `<span class="chip"><ha-icon icon="mdi:timer-sand"></ha-icon>${T.alarms_loading}</span>`
      : worst
      ? `<span class="chip alarm" style="background:${LEVEL_COLORS[worst]}"><ha-icon icon="mdi:alert"></ha-icon>${T.alarm_count(alarms.length || 1)}</span>`
      : `<span class="chip"><ha-icon icon="mdi:check-circle" style="color:${LEVEL_COLORS[0]}"></ha-icon>${T.no_alarms}</span>`;

    const alarmRows = alarms
      .map(
        (x) => `<div class="alarmrow" style="border-color:${LEVEL_COLORS[x.level]}">
          <ha-icon icon="mdi:alert" style="color:${LEVEL_COLORS[x.level]}"></ha-icon>
          <span class="n">${esc(alarmName(x))}</span>
          <span class="c">${x.value === null || x.value === undefined ? "" : esc(x.value) + " " + esc(x.unit || "")}</span>
          <span class="c">${LEVEL_NAMES[x.level]}</span></div>`
      )
      .join("");

    const packHtml = packs
      .map((p) => {
        const cells = p.cells || [];
        const level = p.level || 0;
        const bars = cells
          .map((v, i) => {
            const n = (p.first_cell || 1) + i;
            const cls = v === lo ? " lo" : v === hi ? " hi" : "";
            const h = clamp(((v - base) / span) * 100, 4, 100);
            const cl = cellLevel(v);
            const color = cl ? `background:${LEVEL_COLORS[cl]};opacity:1;` : "";
            return `<div class="cell${cls}"${link(`cell_${n}`)} style="height:${h.toFixed(1)}%;${color}" title="${T.cell} ${n}: ${num(v, 3, " V")}${cl ? " – " + LEVEL_NAMES[cl] : ""}"></div>`;
          })
          .join("");
        const temps = p.temps || [];
        const tText = temps.length ? `${num(Math.min(...temps), 1)}–${num(Math.max(...temps), 1, " °C")}` : "–";
        const issues = (p.issues || [])
          .map((i) => `<div class="issue" style="color:${LEVEL_COLORS[i.level]}">${esc(alarmName(i))} · ${LEVEL_NAMES[i.level]}</div>`)
          .join("");
        return `<div class="pack${level ? " bad" : ""}" style="--lvl:${LEVEL_COLORS[level]};border-left-color:${LEVEL_COLORS[level]}">
          <div class="packhead">
            <span class="name">${T.pack} ${esc(p.pack)}</span>
            <span class="pv">${num(p.voltage, 1, " V")}${p.soc === null || p.soc === undefined ? "" : " · " + num(p.soc, 0, " %")}</span>
            ${level ? `<ha-icon icon="mdi:alert" style="color:${LEVEL_COLORS[level]}"></ha-icon>` : ""}
          </div>
          <div class="cells">${bars}</div>
          <div class="packfoot">
            <span>${num(p.cell_min, 3)}–${num(p.cell_max, 3, " V")} · Δ ${num((p.cell_max - p.cell_min) * 1000, 0, " mV")}</span>
            <span>${tText}</span>
          </div>${issues}</div>`;
      })
      .join("");

    this.shadowRoot.innerHTML = `<style>${STYLE}</style>
      <ha-card><div class="inner">
        <div class="head">
          <div class="title">${title}</div>
          <span class="chip"><ha-icon icon="${STATE_ICONS[state] || "mdi:battery"}"></ha-icon>${esc(T[state] || state)}</span>
          ${alarmChip}
        </div>
        <div class="top">
          <div class="gauge">
            <div class="shell"${link("soc")}>
              <div class="fill" style="width:calc(${clamp(shown || 0, 0, 100)}% - 4px);background:${fillColor}"></div>
              ${est === null || est === undefined ? "" : `<div class="marker" style="left:${clamp(est, 0, 100)}%"></div>`}
              <div class="big">${num(shown, 0, " %")}</div>
            </div>
            <div class="legend">
              <span${link("soc")}><span class="swatch" style="background:${fillColor}"></span>BMS <b>${num(bms, 0, " %")}</b></span>
              <span${link("soc_estimated")}><span class="dash"></span>${T.estimated} <b>${num(est, 0, " %")}</b></span>
            </div>
            ${differs ? `<div class="note">${T.disagree(num(Math.abs(est - bms), 0))}</div>` : ""}
          </div>
          <div class="stats">
            <div class="stat"${link("pack_voltage")}><div class="k">${T.voltage}</div><div class="v">${num(a.pack_voltage, 1, " V")}</div></div>
            <div class="stat"${link("power")}><div class="k">${T.power}</div><div class="v">${a.power === null || a.power === undefined ? "–" : num(a.power / 1000, 2, " kW")}</div></div>
            <div class="stat"${link("current")}><div class="k">${T.current}</div><div class="v">${num(a.current, 1, " A")}</div></div>
            <div class="stat"${link("cell_voltage_delta")}><div class="k">${T.spread}</div><div class="v">${num(a.cell_voltage_delta, 0, " mV")}</div></div>
            <div class="stat"${link("temp_max")}><div class="k">${T.temperature}</div><div class="v">${num(a.temp_min, 1)}–${num(a.temp_max, 1, " °C")}</div></div>
            <div class="stat"${link("soh")}><div class="k">${T.health}</div><div class="v">${num(a.soh, 0, " %")} · ${num(a.cycles, 0)}</div></div>
          </div>
        </div>
        ${alarmRows ? `<div class="alarms">${alarmRows}</div>` : ""}
        ${!details ? "" : packs.length ? `<div class="packs">${packHtml}</div>` : `<div class="note">${T.waiting}</div>`}
        ${details && packs.length ? `<div class="note">${T.scale_note(num(base, 3), num(base + span, 3, " V"))}</div>` : ""}
      </div></ha-card>`;
  }
}

// Light version: the gauge and figures only, without the pack tiles.
class SolarEastBatteryCardLight extends SolarEastBatteryCard {
  setConfig(config) {
    super.setConfig({ ...(config || {}), details: false });
  }
}

if (!customElements.get("solareast-battery-card")) {
  customElements.define("solareast-battery-card", SolarEastBatteryCard);
  customElements.define("solareast-battery-card-light", SolarEastBatteryCardLight);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "solareast-battery-card",
    name: "SolarEast battery",
    description: "Whole battery, each pack with its cells, and active alarms.",
    preview: true,
  });
  window.customCards.push({
    type: "solareast-battery-card-light",
    name: "SolarEast battery (light)",
    description: "Battery gauge, figures and alarms only, without the pack tiles.",
    preview: true,
  });
}
