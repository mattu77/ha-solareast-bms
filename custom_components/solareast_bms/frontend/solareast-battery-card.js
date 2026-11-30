/*
 * SolarEast battery card for Home Assistant.
 * Shows the whole stack, every pack with its cells, and any active alarms.
 *
 *   type: custom:solareast-battery-card
 *   entity: sensor.<battery>_battery_overview   # optional, auto-detected
 *   title: Battery                               # optional
 *
 * Part of ha-solareast-bms, GPL-3.0.
 */
const LEVEL_COLORS = [
  "var(--success-color, #43a047)",
  "var(--warning-color, #ffa600)",
  "var(--deep-orange-color, #ff5722)",
  "var(--error-color, #db4437)",
];
const LEVEL_NAMES = ["No alarm", "1st class alarm", "2nd class alarm", "3rd class alarm"];
const STATE_LABELS = { charging: "Charging", discharging: "Discharging", standing: "Standing" };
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
  ha-card { padding: 16px; }
  .head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 12px; }
  .title { font-size: 1.25em; font-weight: 500; flex: 1 1 auto; min-width: 0; }
  .chip { display: inline-flex; align-items: center; gap: 4px; padding: 2px 10px; border-radius: 999px;
          font-size: 0.85em; line-height: 1.8; white-space: nowrap;
          background: var(--secondary-background-color); color: var(--primary-text-color); }
  .chip ha-icon { --mdc-icon-size: 16px; }
  .chip.alarm { color: #fff; font-weight: 500; }
  .top { display: flex; gap: 16px; align-items: center; flex-wrap: wrap; }
  .gauge { flex: 1 1 220px; min-width: 200px; }
  .shell { position: relative; height: 54px; border: 2px solid var(--primary-text-color); border-radius: 8px;
           margin-right: 8px; opacity: 0.95; }
  .shell::after { content: ""; position: absolute; right: -9px; top: 16px; width: 6px; height: 18px;
                  background: var(--primary-text-color); border-radius: 0 3px 3px 0; }
  .fill { position: absolute; left: 2px; top: 2px; bottom: 2px; border-radius: 4px; transition: width 0.6s; }
  .marker { position: absolute; top: -5px; bottom: -5px; width: 0; border-left: 2px dashed var(--primary-text-color); }
  .big { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center;
         font-size: 1.5em; font-weight: 600; text-shadow: 0 0 4px var(--card-background-color, #fff); }
  .legend { display: flex; justify-content: space-between; gap: 8px; flex-wrap: wrap; margin-top: 6px;
            font-size: 0.85em; color: var(--secondary-text-color); }
  .legend b { color: var(--primary-text-color); font-weight: 500; }
  .dash { display: inline-block; width: 0; height: 10px; border-left: 2px dashed var(--primary-text-color);
          margin-right: 5px; vertical-align: -1px; }
  .swatch { display: inline-block; width: 10px; height: 10px; border-radius: 2px; margin-right: 5px; }
  .stats { flex: 1 1 200px; display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px 12px; }
  .stat .k { font-size: 0.8em; color: var(--secondary-text-color); }
  .stat .v { font-size: 1.05em; font-weight: 500; }
  .alarms { margin-top: 12px; display: flex; flex-direction: column; gap: 4px; }
  .alarmrow { display: flex; align-items: center; gap: 8px; padding: 6px 10px; border-radius: 6px;
              border-left: 4px solid; background: var(--secondary-background-color); font-size: 0.92em; }
  .alarmrow .n { flex: 1 1 auto; font-weight: 500; }
  .alarmrow .c { color: var(--secondary-text-color); white-space: nowrap; }
  .packs { margin-top: 14px; display: grid; gap: 8px;
           grid-template-columns: repeat(auto-fill, minmax(230px, 1fr)); }
  .pack { border: 1px solid var(--divider-color); border-left-width: 4px; border-radius: 8px; padding: 8px 10px; }
  .pack.bad { background: color-mix(in srgb, var(--lvl) 10%, transparent); }
  .packhead { display: flex; align-items: baseline; gap: 8px; }
  .packhead .name { font-weight: 600; flex: 1 1 auto; }
  .packhead .pv { font-size: 0.9em; color: var(--secondary-text-color); white-space: nowrap; }
  .packhead ha-icon { --mdc-icon-size: 18px; align-self: center; }
  .cells { display: flex; align-items: flex-end; gap: 2px; height: 44px; margin: 6px 0 4px; }
  .cell { flex: 1 1 0; min-width: 3px; border-radius: 2px 2px 0 0; background: var(--primary-color); opacity: 0.85; }
  .cell.lo, .cell.hi { opacity: 1; outline: 1px solid var(--primary-text-color); outline-offset: -1px; }
  .packfoot { display: flex; justify-content: space-between; gap: 8px; font-size: 0.8em;
              color: var(--secondary-text-color); flex-wrap: wrap; }
  .issue { margin-top: 4px; font-size: 0.82em; font-weight: 500; }
  .note { margin-top: 10px; font-size: 0.8em; color: var(--secondary-text-color); }
  .missing { padding: 8px; color: var(--secondary-text-color); }
`;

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
    const packs = this._last && this._last.attributes.packs ? this._last.attributes.packs.length : 5;
    return 4 + Math.ceil(packs / 2) * 2;
  }

  _entityId() {
    return (this._config && this._config.entity) || (this._hass && findOverview(this._hass));
  }

  _render() {
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    const hass = this._hass;
    const id = this._entityId();
    const st = id && hass ? hass.states[id] : undefined;
    const title = esc((this._config && this._config.title) || "Battery");
    if (!st || st.state === "unavailable" || !st.attributes.solareast_overview) {
      this.shadowRoot.innerHTML = `<style>${STYLE}</style><ha-card><div class="head"><div class="title">${title}</div></div>
        <div class="missing">${
          st ? "The battery is not answering." : "No SolarEast battery overview entity found. Set <code>entity</code> in the card."
        }</div></ha-card>`;
      return;
    }
    const a = st.attributes;
    const packs = Array.isArray(a.packs) ? a.packs : [];
    const alarms = Array.isArray(a.alarms) ? a.alarms : [];
    const worst = Math.max(0, ...alarms.map((x) => x.level), ...packs.map((p) => p.level || 0));
    const state = a.battery_state || st.state;

    const est = a.soc_estimated;
    const bms = a.soc;
    const shown = est !== null && est !== undefined ? est : bms;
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

    // Current limits; a limit of zero means the BMS is blocking that direction.
    const limitStat = (label, v) =>
      v === null || v === undefined ? ""
      : `<div class="stat" title="Read from the BMS configuration area; not yet confirmed to follow the live limit."><div class="k">${label}</div>
           <div class="v"${Number(v) <= 0 ? ` style="color:${LEVEL_COLORS[3]}"` : ""}>${num(v, 0, " A")}${Number(v) <= 0 ? " · blocked" : ""}</div></div>`;

    const alarmChip = !a.alarms_known
      ? `<span class="chip"><ha-icon icon="mdi:timer-sand"></ha-icon>Alarms loading</span>`
      : worst
      ? `<span class="chip alarm" style="background:${LEVEL_COLORS[worst]}"><ha-icon icon="mdi:alert"></ha-icon>${
          alarms.length || 1
        } alarm${(alarms.length || 1) === 1 ? "" : "s"}</span>`
      : `<span class="chip"><ha-icon icon="mdi:check-circle" style="color:${LEVEL_COLORS[0]}"></ha-icon>No alarms</span>`;

    const alarmRows = alarms
      .map(
        (x) => `<div class="alarmrow" style="border-color:${LEVEL_COLORS[x.level]}">
          <ha-icon icon="mdi:alert" style="color:${LEVEL_COLORS[x.level]}"></ha-icon>
          <span class="n">${esc(x.name)}</span>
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
            return `<div class="cell${cls}" style="height:${h.toFixed(1)}%;${color}" title="Cell ${n}: ${num(v, 3, " V")}${cl ? " – " + LEVEL_NAMES[cl] : ""}"></div>`;
          })
          .join("");
        const temps = p.temps || [];
        const tText = temps.length ? `${num(Math.min(...temps), 1)}–${num(Math.max(...temps), 1, " °C")}` : "–";
        const issues = (p.issues || [])
          .map((i) => `<div class="issue" style="color:${LEVEL_COLORS[i.level]}">${esc(i.name)} · ${LEVEL_NAMES[i.level]}</div>`)
          .join("");
        return `<div class="pack${level ? " bad" : ""}" style="--lvl:${LEVEL_COLORS[level]};border-left-color:${LEVEL_COLORS[level]}">
          <div class="packhead">
            <span class="name">Pack ${esc(p.pack)}</span>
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
      <ha-card>
        <div class="head">
          <div class="title">${title}</div>
          <span class="chip"><ha-icon icon="${STATE_ICONS[state] || "mdi:battery"}"></ha-icon>${esc(STATE_LABELS[state] || state)}</span>
          ${alarmChip}
        </div>
        <div class="top">
          <div class="gauge">
            <div class="shell">
              <div class="fill" style="width:calc(${clamp(shown || 0, 0, 100)}% - 4px);background:${fillColor}"></div>
              ${bms === null || bms === undefined ? "" : `<div class="marker" style="left:${clamp(bms, 0, 100)}%"></div>`}
              <div class="big">${num(shown, 0, " %")}</div>
            </div>
            <div class="legend">
              <span><span class="swatch" style="background:${fillColor}"></span>Estimated <b>${num(est, 0, " %")}</b></span>
              <span><span class="dash"></span>BMS <b>${num(bms, 0, " %")}</b></span>
            </div>
            ${differs ? `<div class="note">The BMS figure and the voltage-based estimate disagree by ${num(Math.abs(est - bms), 0)} points.</div>` : ""}
          </div>
          <div class="stats">
            <div class="stat"><div class="k">Voltage</div><div class="v">${num(a.pack_voltage, 1, " V")}</div></div>
            <div class="stat"><div class="k">Power</div><div class="v">${a.power === null || a.power === undefined ? "–" : num(a.power / 1000, 2, " kW")}</div></div>
            <div class="stat"><div class="k">Current</div><div class="v">${num(a.current, 1, " A")}</div></div>
            <div class="stat"><div class="k">Cell spread</div><div class="v">${num(a.cell_voltage_delta, 0, " mV")}</div></div>
            <div class="stat"><div class="k">Temperature</div><div class="v">${num(a.temp_min, 1)}–${num(a.temp_max, 1, " °C")}</div></div>
            <div class="stat"><div class="k">Health · cycles</div><div class="v">${num(a.soh, 0, " %")} · ${num(a.cycles, 0)}</div></div>
            ${limitStat("Charge limit", a.charge_current_limit)}
            ${limitStat("Discharge limit", a.discharge_current_limit)}
          </div>
        </div>
        ${alarmRows ? `<div class="alarms">${alarmRows}</div>` : ""}
        ${packs.length ? `<div class="packs">${packHtml}</div>` : `<div class="note">Waiting for the per-cell data (about three minutes after start).</div>`}
        ${packs.length ? `<div class="note">Bars are cell voltages on one shared scale (${num(base, 3)}–${num(base + span, 3, " V")}); the outlined bars are the lowest and highest cell of the stack.</div>` : ""}
      </ha-card>`;
  }
}

if (!customElements.get("solareast-battery-card")) {
  customElements.define("solareast-battery-card", SolarEastBatteryCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "solareast-battery-card",
    name: "SolarEast battery",
    description: "Whole battery, each pack with its cells, and active alarms.",
    preview: true,
  });
}
