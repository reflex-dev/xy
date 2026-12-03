import { fmtCategory, fmtNumberSpec, fmtValue } from "./30_ticks";
import { ChartView } from "./50_chartview";

// Plotly's default `hoverdistance`: how far (CSS px, along the hover
// dimension) a series' point may sit from the snapped position and still be
// reported in a unified readout.
const UNIFIED_HOVER_DISTANCE_PX = 20;

// `hover_mode` values (Plotly's `hovermode` spelling; `_figure.py` HOVER_MODES).
const HOVER_CLOSEST = "closest";
const HOVER_X_UNIFIED = "x unified";
const HOVER_Y_UNIFIED = "y unified";

// ChartView tooltip resolution: map a hovered vertex back to its source
// row, denormalize units, and compose the tooltip lines/DOM. Split out of
// 50_chartview.js; augments the prototype so `this.*` is unchanged.

Object.assign(ChartView.prototype, {
  _showTooltip(hit, clientX, clientY) {
    // A single-point readout (keyboard traversal) replaces any unified one:
    // its highlights, spike, and same-position fast path must not linger.
    if (this._unified) {
      this._unified = null;
      this._hideUnifiedSpike();
    }
    const row = this._localRow(hit);
    this._lastRow = row;
    this._setTooltipAnchor(hit, row, clientX, clientY);
    this._renderTooltip(row, clientX, clientY);
    if (this._interactionFlag("hover")) {
      // Existing row/trace/index/view keys stay; the §7.1 structured payload
      // (active/cursor/points) is genuinely additive on the same detail.
      this._dispatchChartEvent("hover", {
        row,
        trace: hit.trace,
        index: hit.index,
        view: this._eventView("hover"),
        ...this._hoverPayload(row, hit, clientX, clientY),
      });
    }
    if (this.comm) {
      // Exact f64 values from the kernel canonical store (§16). The local row
      // (decoded from f32) shows instantly; the exact one replaces it.
      // NOTE: picks use their own sequence — sharing this.seq with view
      // requests made a hover invalidate an in-flight tier_update, freezing
      // the stale tier (found in staff review).
      this._pickSeq = (this._pickSeq || 0) + 1;
      const req: any = { type: "pick", seq: this._pickSeq, trace: hit.trace, index: hit.index };
      // Drilled picks name the subset version they hit against; the kernel
      // returns None instead of translating through the wrong subset (§16/§17).
      const hg = hit.g;
      if (hg && hg.tier === "density" && hg.drill && hg.drill.seq !== undefined) {
        req.drill_seq = hg.drill.seq;
      }
      this.comm.send(req);
    }
  },

  _localRow(hit) {
    // Approximate readout from the resident f32 (used in standalone export and
    // as the instant value before the kernel's exact reply, §37). Only present
    // when CPU copies were retained (renderStandalone); the widget path replaces
    // this with the kernel's exact f64 row (§16).
    const g = hit.g;
    const cpu = g._cpu;
    const row: any = { trace: g.trace.id, index: hit.index };
    if (hit.heatmap && g.heatmap && g._cpuHeatmap) {
      const h = g.heatmap;
      const { row: heatRow, col } = hit.heatmap;
      const rawX = h.xRange[0] + (col + 0.5) * ((h.xRange[1] - h.xRange[0]) / h.w);
      const rawY = h.yRange[0] + (heatRow + 0.5) * ((h.yRange[1] - h.yRange[0]) / h.h);
      const [x, xKind] = this._sourceDisplayValue(g, "x", rawX, "float");
      const [y, yKind] = this._sourceDisplayValue(g, "y", rawY, "float");
      row.x = x;
      row.y = y;
      if (xKind !== undefined) row.x_kind = xKind;
      if (yKind !== undefined) row.y_kind = yKind;
      const norm = g._cpuHeatmap.grid[hit.index];
      row.color_value = this._denormalizeUnit(norm, g.trace.color && g.trace.color.domain);
    } else if ((g._cpuRibbon || g._cpuFunnel) && Array.isArray(g.tooltipRows)) {
      // Semantic rows replace the coordinate readout: ribbon and funnel
      // geometry slots hold internal placement coordinates, and the pick
      // describes the flow/stage, never its placement.
      const semantic = g.tooltipRows[hit.index];
      if (semantic && typeof semantic === "object") Object.assign(row, semantic);
    } else if (g._cpuRect) {
      const r = g._cpuRect;
      const x0 = this._decodeValue(r.x0, r.x0Meta, hit.index);
      const x1 = this._decodeValue(r.x1, r.x1Meta, hit.index);
      const y0 = this._decodeValue(r.y0, r.y0Meta, hit.index);
      const y1 = this._decodeValue(r.y1, r.y1Meta, hit.index);
      // Center/value follows the mark's orientation, matching the kernel's
      // conventional columns (§16): a horizontal bar reads its value from x1
      // and its category center from y — never the x midpoint (half the value).
      const horizontal = g.trace.style && g.trace.style.orientation === "horizontal";
      const [x, xKind] = this._sourceDisplayValue(
        g, "x", horizontal ? x1 : x0 + (x1 - x0) / 2, r.x0Meta.kind,
      );
      const [y, yKind] = this._sourceDisplayValue(
        g, "y", horizontal ? y0 + (y1 - y0) / 2 : y1, r.y1Meta.kind,
      );
      row.x = x;
      row.y = y;
      if (xKind !== undefined) row.x_kind = xKind;
      if (yKind !== undefined) row.y_kind = yKind;
    } else if (cpu) {
      const xMeta = cpu.xMeta || g.xMeta;
      const yMeta = cpu.yMeta || g.yMeta;
      const rawX = this._decodeValue(cpu.x, xMeta, hit.index);
      const rawY = this._decodeValue(cpu.y, yMeta, hit.index);
      const [x, xKind] = this._sourceDisplayValue(g, "x", rawX, xMeta && xMeta.kind);
      const [y, yKind] = this._sourceDisplayValue(g, "y", rawY, yMeta && yMeta.kind);
      row.x = x;
      row.y = y;
      if (xKind !== undefined) row.x_kind = xKind;
      if (yKind !== undefined) row.y_kind = yKind;
      const color = g.trace.color;
      if (cpu.color && color) {
        if (color.mode === "categorical" && Array.isArray(color.categories)) {
          const code = Math.round(cpu.color[hit.index]);
          if (code >= 0 && code < color.categories.length) {
            row.color_category = String(color.categories[code]);
          }
        } else if (color.mode === "continuous") {
          row.color_value = this._denormalizeUnit(cpu.color[hit.index], color.domain);
        }
      }
      const size = g.trace.size;
      if (cpu.size && size && size.mode === "continuous") {
        row.size_value = this._denormalizeUnit(cpu.size[hit.index], size.domain);
      }
    }
    this._applySharedTooltipFields(row);
    return row;
  },

  _sourceDisplayValue(g, channel, value, kind) {
    const axis = channel === "x" ? this._axis(g && g.xAxis) : this._axis(g && g.yAxis);
    if (channel === "x" && axis.kind === "category") {
      return [fmtCategory(value, axis.categories || []), undefined];
    }
    if (channel === "y" && axis.kind === "category") {
      return [fmtCategory(value, axis.categories || []), undefined];
    }
    return [value, kind];
  },

  _sourceValue(g, source, index) {
    if (!g || index < 0) return [undefined, undefined];
    const channel = source.channel;
    if (channel === "x" || channel === "y") {
      const cpu = g._cpu;
      if (!cpu || !cpu[channel]) return [undefined, undefined];
      const meta = channel === "x" ? (cpu.xMeta || g.xMeta) : (cpu.yMeta || g.yMeta);
      const value = this._decodeValue(cpu[channel], meta, index);
      if (!Number.isFinite(value)) return [undefined, undefined];
      return this._sourceDisplayValue(g, channel, value, meta && meta.kind);
    }
    if (channel === "color_value") {
      if (g._cpuHeatmap && g._cpuHeatmap.grid && g.trace.color) {
        return [this._denormalizeUnit(g._cpuHeatmap.grid[index], g.trace.color.domain), undefined];
      }
      if (g._cpu && g._cpu.color && g.trace.color) {
        return [this._denormalizeUnit(g._cpu.color[index], g.trace.color.domain), undefined];
      }
    }
    if (channel === "color_category" && g._cpu && g._cpu.color && g.trace.color) {
      const code = Math.round(g._cpu.color[index]);
      const categories = g.trace.color.categories || [];
      if (code >= 0 && code < categories.length) return [String(categories[code]), undefined];
    }
    if (channel === "size_value" && g._cpu && g._cpu.size && g.trace.size) {
      return [this._denormalizeUnit(g._cpu.size[index], g.trace.size.domain), undefined];
    }
    return [undefined, undefined];
  },

  _applySharedTooltipFields(row) {
    const sources = this.spec.tooltip && this.spec.tooltip.sources;
    if (!sources || typeof sources !== "object" || row.x === undefined) return;
    for (const [field, entries] of Object.entries(sources)) {
      if (!Array.isArray(entries) || row[field] !== undefined) continue;
      const source = entries.find((entry) => entry.trace === row.trace) || entries[0];
      if (!source || !Number.isFinite(Number(source.trace))) continue;
      const g = this.gpuTraces.find((trace) => trace.trace.id === source.trace);
      if (!g) continue;
      let idx = Number.isInteger(row.index) && source.trace === row.trace ? row.index : -1;
      if (
        !g._cpuHeatmap &&
        (idx < 0 || !g._cpu || !g._cpu.x || idx >= g._cpu.x.length)
      ) {
        idx = this._nearestCpuIndex(g, row.x);
      }
      const [value, kind] = this._sourceValue(g, source, idx);
      if (value === undefined) continue;
      row[field] = value;
      if (kind !== undefined) row[`${field}_kind`] = kind;
    }
  },

  _denormalizeUnit(value, domain) {
    const v = Number(value);
    if (!Number.isFinite(v)) return v;
    if (!Array.isArray(domain) || domain.length < 2) return v;
    const lo = Number(domain[0]);
    const hi = Number(domain[1]);
    if (!Number.isFinite(lo) || !Number.isFinite(hi)) return v;
    return lo + v * (hi - lo);
  },

  _defaultTooltipLabel(channel, fallback, labels, aliases) {
    for (const [field, alias] of Object.entries(aliases)) {
      if (alias === channel && typeof labels[field] === "string") {
        return { label: labels[field], customized: true };
      }
    }
    if (typeof labels[fallback] === "string") {
      return { label: labels[fallback], customized: true };
    }
    return { label: fallback, customized: false };
  },

  // The trace's own name, when it has one. The hover row carries `trace` (an
  // id), never the label, so the default readout used to identify a mark only
  // by its coordinates — on a pie that meant "x: 102.6, y: 0.94" for a slice
  // whose whole identity is "Cloudpeak $13B". Every other library leads its
  // tooltip with the series name; so does this one now.
  _tooltipSeriesName(row) {
    const traces = Array.isArray(this.spec.traces) ? this.spec.traces : [];
    const trace = traces.find((t) => t && t.id === row.trace);
    const name = trace && trace.name;
    return typeof name === "string" && name.trim() ? name : null;
  },

  // Under polar the two channels are not x and y, and saying so is actively
  // misleading: "x: 1.5708" on a radar names a spoke the chart labels "power".
  // More than that: the default readout shows VALUES, not angles — on most
  // polar charts the angle is where the layout put the mark, and the cursor
  // is already sitting on it. A numeric angle row is therefore OMITTED by
  // default; an authored spoke label (a radar category) survives because it
  // is a name, not an angle; and an explicit `labels={"x": ...}` opts the
  // angle row back in, formatted through the axis's own text function so
  // degrees keep their sign and radians read as pi-fractions.
  _polarTooltipField(channel, value, kind) {
    if (this.spec?.coords !== "polar") return null;
    const axis = this._axis(channel === "x" ? "x" : "y") || {};
    if (channel === "y") return { label: "r", value: fmtValue(value, kind) };
    // Authored spoke labels first, matched with tolerance. `_axisTickText`
    // compares tick values exactly, but the hovered angle arrives as decoded
    // offset-encoded f32 (§4/§16) while the tick was authored in f64 — so a
    // radar's pi/2 spoke missed its own label by ~1e-7 and fell back to
    // "1.57". The tolerance is relative to the spacing, so it can never reach
    // a neighbouring spoke.
    const values = Array.isArray(axis.tick_values) ? axis.tick_values : null;
    const texts = Array.isArray(axis.tick_labels) ? axis.tick_labels : null;
    if (values && texts) {
      let span = Infinity;
      for (let i = 1; i < values.length; i++) {
        span = Math.min(span, Math.abs(Number(values[i]) - Number(values[i - 1])));
      }
      const tol = Number.isFinite(span) ? span / 8 : 1e-6;
      for (let i = 0; i < values.length && i < texts.length; i++) {
        if (Math.abs(Number(values[i]) - Number(value)) <= tol) {
          return { label: "θ", value: String(texts[i]) };
        }
      }
    }
    const step = this._axisTicks?.("x", 6)?.step ?? 1;
    let text;
    try {
      text = this._axisTickText(axis, value, step);
    } catch {
      text = null;
    }
    return { label: "θ", value: text || fmtValue(value, kind), omit: true };
  },

  // A pie slice or a gauge band is one named wedge: the name IS the datum,
  // and theta/r are how the layout happened to place it — "Direct - 40%"
  // followed by "theta: 72, r: 1" answers a question nobody asked. A trace
  // with MANY wedges (a wind rose, an angular histogram) keeps theta/r,
  // because there each wedge's angle and radius are the data. Explicit
  // `labels=` overrides still win via the customized path below.
  _isNamedSingleWedge(row) {
    return this._namedWedge(row) !== null;
  },

  // A pie slice or a gauge band is ONE named wedge whose datum is its angular
  // width. Returns that trace when the hovered row is such a wedge.
  _namedWedge(row) {
    if (this.spec?.coords !== "polar") return null;
    const traces = Array.isArray(this.spec.traces) ? this.spec.traces : [];
    const trace = traces.find((t) => t && t.id === row.trace);
    if (!trace || typeof trace.name !== "string" || !trace.name.trim()) return null;
    const wedge = trace.kind === "bar" || trace.kind === "column" || trace.bar !== undefined
      || (trace.x0 !== undefined && trace.y0 !== undefined);
    const count = trace.n_marks ?? trace.n_points;
    return wedge && count === 1 ? trace : null;
  },

  // A single wedge's share of the wedges actually drawn. The angular width IS
  // the datum, so the readout that means something is "how much of the whole"
  // — and the whole is the span the wedges cover between them, not the axis
  // range: a gauge's four bands sweep 240 degrees of a full-turn axis, and
  // their shares must add to 100% of the gauge, not 67% of a circle.
  _wedgeSharePercent(trace) {
    const traces = Array.isArray(this.spec.traces) ? this.spec.traces : [];
    let total = 0;
    let own = 0;
    for (const t of traces) {
      const width = Number(t?.bar?.width);
      if (!Number.isFinite(width) || width <= 0) continue;
      const marks = t.n_marks ?? t.n_points;
      if (marks !== 1) return null; // a multi-wedge trace makes "share" undefined
      total += width;
      if (t.id === trace.id) own = width;
    }
    if (!(total > 0) || !(own > 0)) return null;
    return (own / total) * 100;
  },

  _defaultTooltipItems(row, labels = {}, aliases = {}) {
    const items = [];
    if (row.source !== undefined && row.target !== undefined) {
      items.push({ kind: "title", value: `${String(row.source)} → ${String(row.target)}` });
      if (row.value !== undefined) {
        items.push({
          kind: "field",
          label: typeof (labels as any).value === "string" ? (labels as any).value : "Flow",
          value: fmtValue(row.value, row.value_kind),
        });
      }
      return items;
    }
    if (row.node !== undefined) {
      items.push({ kind: "title", value: String(row.node) });
      if (row.value !== undefined) {
        items.push({
          kind: "field",
          label: typeof (labels as any).value === "string" ? (labels as any).value : "Total flow",
          value: fmtValue(row.value, row.value_kind),
        });
      }
      return items;
    }
    const rowTrace = (Array.isArray(this.spec.traces) ? this.spec.traces : [])
      .find((t) => t && t.id === row.trace);
    if (rowTrace && rowTrace.kind === "funnel" && row.stage !== undefined) {
      // A funnel stage's identity is its name and its conversion arithmetic;
      // the geometry slots are layout. The kernel ships a preformatted `*_text`
      // beside each number — it owns `value_format`/`percent_format`, and an
      // em dash where a ratio's denominator was zero — so the tooltip prints
      // those and never invents a format of its own.
      const field = (label, text, numeric) => {
        if (typeof text === "string") {
          // The em dash IS the readout for an undefined ratio (a stage after
          // a zero): dropping the row made the tooltip shape change between
          // stages, which reads as missing data rather than "no meaningful
          // number here".
          items.push({ kind: "field", label, value: text });
          return;
        }
        if (numeric !== undefined && numeric !== null && Number.isFinite(Number(numeric))) {
          items.push({ kind: "field", label, value: fmtValue(numeric) });
        }
      };
      items.push({ kind: "title", value: String(row.stage) });
      field(
        typeof (labels as any).value === "string" ? (labels as any).value : "Value",
        row.value_text,
        row.value,
      );
      // The prior value makes "From previous" checkable rather than asserted;
      // stage 0 has no prior and simply omits the row.
      if (row.prior_text || (row.prior !== undefined && row.prior !== null)) {
        field("From", row.prior_text, row.prior);
      }
      field("Overall", row.share_text, row.share);
      field("From previous", row.conversion_text, row.conversion);
      field("Drop-off", row.dropoff_text, row.dropoff);
      return items;
    }
    const seriesName = this._tooltipSeriesName(row);
    if (seriesName) items.push({ kind: "title", value: seriesName });
    const wedge = this._namedWedge(row);
    if (seriesName && wedge) {
      // The wedge's share is the only number that means anything here: theta
      // is where layout put it and the radius is the ring thickness. Skipped
      // when the name already carries a percentage (pie_chart bakes one in),
      // so a slice never reads "40% ... 40%".
      const share = /\d\s*%/.test(seriesName) ? null : this._wedgeSharePercent(wedge);
      if (share !== null) {
        items.push({ kind: "field", label: "share", value: `${share.toFixed(1)}%` });
      }
      return items;
    }
    if (row.x !== undefined) {
      const polar = this._polarTooltipField("x", row.x, row.x_kind);
      const { label, customized } = this._defaultTooltipLabel("x", "x", labels, aliases);
      // A numeric polar angle only appears when the user asked for the row
      // by naming it (`labels={"x": ...}`); authored spoke labels always show.
      if (!polar || !polar.omit || customized) {
        items.push({
          kind: "field",
          label: polar && !customized ? polar.label : label,
          value: polar ? polar.value : fmtValue(row.x, row.x_kind),
        });
      }
    }
    if (row.y !== undefined) {
      const polar = this._polarTooltipField("y", row.y, row.y_kind);
      const { label, customized } = this._defaultTooltipLabel("y", "y", labels, aliases);
      items.push({
        kind: "field",
        label: polar && !customized ? polar.label : label,
        value: fmtValue(row.y, row.y_kind),
      });
    }
    if (row.color_value !== undefined) {
      const { label } = this._defaultTooltipLabel(
        "color_value", "color", labels, aliases,
      );
      items.push({ kind: "field", label, value: fmtValue(row.color_value) });
    }
    if (row.color_category !== undefined) {
      const { label, customized } = this._defaultTooltipLabel(
        "color_category", "color", labels, aliases,
      );
      items.push(customized
        ? { kind: "field", label, value: String(row.color_category) }
        : { kind: "value", value: String(row.color_category) });
    }
    if (row.size_value !== undefined) {
      const { label } = this._defaultTooltipLabel(
        "size_value", "size", labels, aliases,
      );
      items.push({ kind: "field", label, value: fmtValue(row.size_value) });
    }
    if (!items.length) items.push({ kind: "value", value: `#${row.index}` });
    return items;
  },

  _tooltipLookup(row, field) {
    // "name" is a pseudo-field: the hovered trace's series name. Rows carry
    // only a trace id, but compositions whose category lives in the mark name
    // (a pie slice, a wind-rose band) need the tooltip template to reach it —
    // `xy.tooltip(title="{name}")` is how a pie shows category + value and
    // nothing else.
    if (field === "name") {
      const name = this._tooltipSeriesName(row);
      return name === null ? [undefined, undefined] : [name, undefined];
    }
    const aliases = (this.spec.tooltip && this.spec.tooltip.aliases) || {};
    const key = row[field] !== undefined ? field : aliases[field];
    if (!key || row[key] === undefined) return [undefined, undefined];
    return [row[key], row[`${key}_kind`]];
  },

  _formatTooltipValue(value, kind, format) {
    const formatted = fmtNumberSpec(value, format);
    if (formatted !== null) return formatted;
    return fmtValue(value, kind);
  },

  _tooltipItems(row) {
    const tooltip = this.spec.tooltip || {};
    const labels = tooltip.labels || {};
    const aliases = tooltip.aliases || {};
    if (!tooltip.title && !Array.isArray(tooltip.fields)) {
      return this._defaultTooltipItems(row, labels, aliases);
    }
    const formats = tooltip.format || {};
    const items = [];
    if (typeof tooltip.title === "string") {
      const title = tooltip.title.replace(/\{([^}]+)\}/g, (_, field) => {
        const [value, kind] = this._tooltipLookup(row, field);
        return value === undefined ? "" : this._formatTooltipValue(value, kind, formats[field]);
      });
      if (title) items.push({ kind: "title", value: title });
    }
    if (Array.isArray(tooltip.fields)) {
      for (const field of tooltip.fields) {
        if (typeof field !== "string") continue;
        const [value, kind] = this._tooltipLookup(row, field);
        if (value === undefined) continue;
        items.push({
          kind: "field",
          label: typeof labels[field] === "string" ? labels[field] : field,
          value: this._formatTooltipValue(value, kind, formats[field]),
        });
      }
    }
    return items.length ? items : this._defaultTooltipItems(row, labels, aliases);
  },

  _tooltipLines(items) {
    return items.map((item) => (
      item.kind === "field" || item.kind === "series" ? `${item.label}: ${item.value}` : item.value
    ));
  },

  _renderBuiltinTooltip(items) {
    this.tooltip.textContent = "";
    for (const item of items) {
      const row = document.createElement("div");
      if (item.kind === "title") {
        this._applySlot(row, "tooltip_title");
        row.textContent = item.value;
      } else {
        this._applySlot(row, "tooltip_row");
        if (item.kind === "series") {
          // Unified hover rows identify their series by its paint, like the
          // legend does. The color rides a custom property so `tooltip_swatch`
          // styles can restyle (or replace) the chip without losing it.
          const swatch = document.createElement("span");
          // Series paint first, so an author's `tooltip_swatch` style that
          // sets `--xy-tooltip-swatch-paint` is applied after it and wins.
          if (item.color) swatch.style.setProperty("--xy-tooltip-swatch-paint", item.color);
          this._applySlot(swatch, "tooltip_swatch");
          row.appendChild(swatch);
        }
        if (item.kind === "field" || item.kind === "series") {
          const label = document.createElement("span");
          this._applySlot(label, "tooltip_label");
          label.textContent = item.label;
          row.appendChild(label);
        }
        const value = document.createElement("span");
        this._applySlot(value, "tooltip_value");
        value.textContent = item.value;
        row.appendChild(value);
      }
      this.tooltip.appendChild(row);
    }
  },

  // Anchor in data space so view changes carry the tooltip with its point.
  _setTooltipAnchor(hit, row, clientX, clientY) {
    const g = hit.g;
    if (!g) { this._tooltipAnchor = null; return; }
    const xAxis = g.xAxis || "x";
    const yAxis = g.yAxis || "y";
    let x = row.x;
    let y = row.y;
    if (g._cpuRibbon || g._cpuFunnel || !Number.isFinite(x) || !Number.isFinite(y)) {
      // Sankey rows describe a whole ribbon/node — and a funnel row a whole
      // stage segment — rather than a single data point, so their anchor
      // always follows the pick. Category rows also carry labels instead of
      // numeric coordinates and use the same fallback.
      const rect = this.canvas.getBoundingClientRect();
      [x, y] = this._dataFromCanvas(clientX - rect.left, clientY - rect.top, xAxis, yAxis);
    }
    this._tooltipAnchor = Number.isFinite(x) && Number.isFinite(y)
      ? { xAxis, yAxis, x, y }
      : null;
    // Keyboard traversal can reach an off-screen point; keep its clamped placement.
    if (this._tooltipAnchor && !this._tooltipAnchorPx()) this._tooltipAnchor = null;
  },

  _tooltipAnchorPx() {
    const a = this._tooltipAnchor;
    if (!a) return null;
    const [lx, ly] = this._projectDataPoint(a.xAxis, a.yAxis, a.x, a.y);
    const p = this.plot;
    if (!Number.isFinite(lx) || !Number.isFinite(ly)
        || lx < p.x || lx > p.x + p.w || ly < p.y || ly > p.y + p.h) {
      return null;
    }
    return { lx, ly };
  },

  _hideTooltip() {
    this.tooltip.style.display = "none";
    this._tooltipAnchor = null;
    if (this._unified) {
      this._unified = null;
      this._hideUnifiedSpike();
    }
  },

  // A hidden retained anchor is off-screen and may return after another draw.
  _repositionTooltip() {
    if (!this._tooltipAnchor) return;
    const pos = this._tooltipAnchorPx();
    if (!pos) {
      this.tooltip.style.display = "none";
      if (this._unified) this._hideUnifiedSpike();
      return;
    }
    if (this._unified) {
      // `tooltip(show=False)` keeps the box hidden; the spike still marks x.
      this._positionUnifiedSpike(pos);
      if (this.spec.show_tooltip === false) return;
    }
    this.tooltip.style.display = "block";
    this._placeTooltip(pos.lx, pos.ly, !!this._unified);
  },

  _placeTooltip(lx, ly, flipX = false) {
    const tw = this.tooltip.offsetWidth;
    const th = this.tooltip.offsetHeight;
    const edge = 4;
    const gap = 12;
    const maxLeft = Math.max(edge, this.size.w - tw - edge);
    // A unified readout sits beside its hover line; clamping it back over the
    // line would cover the very points it describes, so it flips sides.
    const left = flipX && lx + gap + tw > this.size.w - edge
      ? Math.max(edge, lx - gap - tw)
      : Math.max(edge, Math.min(lx + gap, maxLeft));
    const below = ly + gap;
    const above = ly - th - gap;
    const top = below + th <= this.size.h - edge ? below : Math.max(edge, above);
    this.tooltip.style.left = left + "px";
    this.tooltip.style.top = top + "px";
  },

  _renderTooltip(row, clientX, clientY, options: any = {}) {
    if (!row || this.spec.show_tooltip === false) {
      this._hideTooltip();
      return;
    }
    const items = this._tooltipItems(row);
    const lines = this._tooltipLines(items);
    if (!this._customTooltip) {
      // textContent/text nodes, not innerHTML: field labels and category
      // values are user data and must never be parsed as markup.
      this._renderBuiltinTooltip(items);
    }
    if (this.a11yLive && options.announce !== false) {
      const prefix = this._a11yKeyboardReadout;
      const detail = lines.join(", ");
      // A funnel is an ordered process, and its keyboard walk should say so:
      // "Stage 2 of 5", not "Point 2 of 5".
      const g = this._hoverTarget && this._hoverTarget.g;
      const noun = g && g.trace && g.trace.kind === "funnel" ? "Stage" : "Point";
      const announcement = prefix
        ? `${noun} ${prefix.flat + 1} of ${prefix.total}. ${detail}`
        : detail;
      if (this.a11yLive.textContent !== announcement) this.a11yLive.textContent = announcement;
    }
    this.tooltip.style.display = "block";
    const pos = this._tooltipAnchorPx();
    if (pos) {
      this._placeTooltip(pos.lx, pos.ly);
    } else if (this._tooltipAnchor) {
      // Keep the content and anchor so zooming back can reveal the tooltip.
      this.tooltip.style.display = "none";
    } else {
      const rect = this.root.getBoundingClientRect();
      this._placeTooltip(clientX - rect.left, clientY - rect.top);
    }
  },
  // -- unified hover (interaction spec §7.1: Plotly `hovermode`) -------------
  //
  // `hover_mode="x unified"` answers "what does every series read at this x?"
  // instead of "which mark is under the cursor?". The cursor only needs to be
  // somewhere over the plot: it snaps to the nearest data position along the
  // hover dimension, every eligible series contributes its point at that
  // position, and one readout lists them under a shared heading, with a spike
  // line marking the snapped position. "y unified" is the transpose.

  _hoverMode() {
    const mode = this.interaction?.hover_mode;
    if (mode !== HOVER_X_UNIFIED && mode !== HOVER_Y_UNIFIED) return HOVER_CLOSEST;
    // Polar has no single "x" to align on; it keeps closest-point hover.
    if (this.spec?.coords === "polar") return HOVER_CLOSEST;
    return mode;
  },

  _hoverUnified() {
    return this._hoverMode() !== HOVER_CLOSEST;
  },

  // Series that answer a unified readout: plain (x, y) marks with a retained
  // CPU column — line, scatter, area, bar/column. Area-shaped geometry with no
  // single value per position (rect marks, ribbons, funnels, heatmaps,
  // segments), density tiers, legend-hidden series, and error bands (a band is
  // its series' uncertainty, not a series) stay out; when nothing answers, the
  // caller falls back to closest-point hover so those charts keep a readout.
  _unifiedHoverable(g) {
    if (!g || !g.trace || g.tier === "density" || g._legendHidden) return false;
    if (g._cpuRibbon || g._cpuFunnel || g._cpuHeatmap || g._cpuRect || g._segmentCpu) return false;
    if (g.heatmap || g.trace.kind === "error_band") return false;
    const cpu = g._cpu;
    return !!(cpu && cpu.x && cpu.y && cpu.x.length && cpu.y.length);
  },

  // Shipped-row count. A legend category filter compacts the drawn buffers
  // and shrinks `g.n` to the drawn count, but snapping speaks shipped rows
  // (`_visMap` selects which are visible), so bound by the full count.
  _unifiedCount(g) {
    const cpu = g._cpu;
    const rows = g._visMap ? (g._fullN ?? cpu.x.length) : (g.n || cpu.x.length);
    return Math.min(cpu.x.length, cpu.y.length, rows);
  },

  // Decoded data value of row `i` on one channel, following an in-flight
  // position transition exactly like the drawn geometry does.
  _unifiedValue(g, dim, i) {
    const cpu = g._cpu;
    const values = cpu[dim];
    const meta = dim === "x" ? (cpu.xMeta || g.xMeta) : (cpu.yMeta || g.yMeta);
    const prev = dim === "x" ? g._transitionPrevXValues : g._transitionPrevYValues;
    const progress = g._transitionPositionProgress;
    const encoded = prev && Number.isFinite(progress)
      ? prev[i] + (values[i] - prev[i]) * progress
      : values[i];
    return encoded / (meta.scale || 1) + meta.offset;
  },

  // Whether a channel is non-decreasing, cached per column identity and
  // length so an append (new arrays or a longer view) re-checks. Sorted
  // columns — every line and time series — snap with a binary search, so a
  // multi-million-row series costs O(log n) per pointermove instead of O(n).
  _unifiedSorted(g, dim, n) {
    const values = g._cpu[dim];
    const cache = g._unifiedSortCache || (g._unifiedSortCache = {});
    const hit = cache[dim];
    if (hit && hit.values === values && hit.n === n) return hit.sorted;
    let sorted = true;
    let prev = -Infinity;
    for (let i = 0; i < n; i++) {
      const v = values[i];
      if (!(v >= prev)) { sorted = false; break; }
      prev = v;
    }
    cache[dim] = { values, n, sorted };
    return sorted;
  },

  // Row whose `dim` coordinate is nearest `value`, measured in axis-coordinate
  // space so log and other monotone scales snap by what the eye sees. With
  // `range` ([lo, hi] in that space), only rows inside it may answer: pass 1
  // uses it to search the visible span, so a point just past the plot edge
  // yields to the same series' neighbor inside the plot.
  _unifiedNearestIndex(g, dim, value, range = null) {
    const axis = this._axis(dim === "x" ? g.xAxis : g.yAxis);
    const target = this._axisCoord(axis, value);
    const n = this._unifiedCount(g);
    if (!n || !Number.isFinite(target)) return -1;
    const coordAt = (i) => this._axisCoord(axis, this._unifiedValue(g, dim, i));
    const inRange = (c) => !range || (c >= range[0] && c <= range[1]);
    const transitioning = Number.isFinite(g._transitionPositionProgress)
      && !!(g._transitionPrevXValues || g._transitionPrevYValues);
    if (!transitioning && !g._visMap && this._unifiedSorted(g, dim, n)) {
      const meta = dim === "x" ? (g._cpu.xMeta || g.xMeta) : (g._cpu.yMeta || g.yMeta);
      const encoded = (value - meta.offset) * (meta.scale || 1);
      const values = g._cpu[dim];
      let lo = 0;
      let hi = n;
      while (lo < hi) {
        const mid = (lo + hi) >>> 1;
        if (values[mid] < encoded) lo = mid + 1;
        else hi = mid;
      }
      // The two rows bracketing the target are the only candidates: on a
      // monotone axis every other row lies beyond one of them, so when both
      // fall outside `range` no row of this series is inside it.
      let best = -1;
      let bestDist = Infinity;
      for (const i of [lo - 1, lo]) {
        if (i < 0 || i >= n) continue;
        const c = coordAt(i);
        if (!inRange(c)) continue;
        const d = Math.abs(c - target);
        if (d < bestDist) { bestDist = d; best = i; }
      }
      return best;
    }
    // Unsorted or category-filtered rows: a linear scan over what is drawn
    // (a filtered category's rows must not answer, interaction spec §10).
    let best = -1;
    let bestDist = Infinity;
    const rows = g._visMap || null;
    const count = rows ? rows.length : n;
    for (let k = 0; k < count; k++) {
      const i = rows ? rows[k] : k;
      if (i >= n) continue;
      const c = coordAt(i);
      if (!inRange(c)) continue;
      const d = Math.abs(c - target);
      if (d < bestDist) { bestDist = d; best = i; }
    }
    return best;
  },

  // Canvas-relative pixel position of row `i`, or null when it cannot draw.
  _unifiedPx(g, i) {
    const x = this._unifiedValue(g, "x", i);
    const y = this._unifiedValue(g, "y", i);
    const [cx, cy] = this._projectDataPoint(g.xAxis || "x", g.yAxis || "y", x, y);
    if (!Number.isFinite(cx) || !Number.isFinite(cy)) return null;
    return [cx - this.plot.x, cy - this.plot.y];
  },

  // Two passes, mirroring Plotly: the series position nearest the cursor
  // along `dim` wins and fixes the hover position; then every series reports
  // its own point nearest that position, kept only within the hover distance
  // (so a series that ends early or samples elsewhere does not report a
  // far-away point as if it were "at" this x).
  _unifiedHits(cssX, cssY, dim) {
    const axisOf = (g) => (dim === "x" ? g.xAxis || "x" : g.yAxis || "y");
    const cursorValue = (g, px) => {
      const [dx, dy] = this._dataFromCanvas(
        dim === "x" ? px : cssX, dim === "y" ? px : cssY, g.xAxis || "x", g.yAxis || "y",
      );
      return dim === "x" ? dx : dy;
    };
    const along = (p) => (dim === "x" ? p[0] : p[1]);
    const cursor = dim === "x" ? cssX : cssY;
    const traces = (this.gpuTraces || []).filter((g) => this._unifiedHoverable(g));
    const extent = dim === "x" ? this.plot.w : this.plot.h;
    let win = null;
    // The visible span along `dim`, in each trace's axis-coordinate space.
    const visibleRange = (g) => {
      const axis = this._axis(axisOf(g));
      const a = this._axisCoord(axis, cursorValue(g, -0.5));
      const b = this._axisCoord(axis, cursorValue(g, extent + 0.5));
      return Number.isFinite(a) && Number.isFinite(b) ? [Math.min(a, b), Math.max(a, b)] : null;
    };
    for (const g of traces) {
      const value = cursorValue(g, cursor);
      if (!Number.isFinite(value)) continue;
      const index = this._unifiedNearestIndex(g, dim, value, visibleRange(g));
      if (index < 0) continue;
      const p = this._unifiedPx(g, index);
      if (!p) continue;
      // A point scrolled past the plot edge cannot be the snapped position,
      // and must not shadow another series' point inside the plot. The range
      // above already excludes such rows; this guards rounding at the edge.
      const at = along(p);
      if (at < -0.5 || at > extent + 0.5) continue;
      const dist = Math.abs(at - cursor);
      if (!win || dist < win.dist) win = { g, index, p, dist };
    }
    if (!win) return null;
    const position = along(win.p);
    const hits = [];
    for (const g of traces) {
      let index = win.index;
      if (g !== win.g) {
        const value = cursorValue(g, position);
        if (!Number.isFinite(value)) continue;
        index = this._unifiedNearestIndex(g, dim, value);
        if (index < 0) continue;
      }
      const p = g === win.g ? win.p : this._unifiedPx(g, index);
      if (!p || Math.abs(along(p) - position) > UNIFIED_HOVER_DISTANCE_PX) continue;
      // `index` is a shipped row (what _localRow and the kernel pick speak);
      // the hover marker addresses the drawn buffer, which a category filter
      // compacts.
      const drawIndex = g._visMap && g._visInv ? g._visInv[index] : index;
      hits.push({ trace: g.trace.id, index, drawIndex, g, synthetic: true, axis: axisOf(g) });
    }
    const winner = hits.find((h) => h.g === win.g) || null;
    return winner ? { dim, position, hits, winner } : null;
  },

  // Returns true when the unified readout handled this pointer position; false
  // lets the caller run closest-point hover (closest mode, or nothing answered).
  _unifiedHover(e, cssX, cssY) {
    const mode = this._hoverMode();
    if (mode === HOVER_CLOSEST) return false;
    const dim = mode === HOVER_Y_UNIFIED ? "y" : "x";
    const found = this._unifiedHits(cssX, cssY, dim);
    if (!found) return false;
    const { hits, winner } = found;
    // The winner is part of the identity: two series can report the same
    // rows while the snapped position (heading, spike, on_hover row) moves
    // from one to the other across their midpoint.
    const key = `${winner.trace}:${winner.index}|`
      + hits.map((h) => `${h.trace}:${h.index}`).join(",");
    this._lastHoverXY = { clientX: e.clientX, clientY: e.clientY };
    const g = winner.g;
    const xAxis = g.xAxis || "x";
    const yAxis = g.yAxis || "y";
    // The readout rides the snapped position along `dim` and follows the
    // cursor across it, so it stays beside the hand without covering points.
    const [cursorX, cursorY] = this._dataFromCanvas(cssX, cssY, xAxis, yAxis);
    const snapped = this._unifiedValue(g, dim, winner.index);
    if (this._unified && this._unified.key === key) {
      if (this._tooltipAnchor) {
        if (dim === "x") this._tooltipAnchor.y = cursorY;
        else this._tooltipAnchor.x = cursorX;
        // Mid-transition the same row moves, so the spike follows it; a
        // settled frame keeps the (possibly exact) snapped coordinate.
        if (Number.isFinite(g._transitionPositionProgress) && Number.isFinite(snapped)) {
          this._tooltipAnchor[dim] = snapped;
        }
        this._repositionTooltip();
      }
      return true;
    }
    if (this._unified || this._hoverId !== -1) this._hideTooltip();
    const rows = hits.map((h) => this._localRow(h));
    const winnerAt = hits.indexOf(winner);
    this._unified = {
      dim, key, hits, rows, winnerAt, pending: 0, pickBase: -1, winnerExact: false,
    };
    this._hoverId = winner.trace * 1e9 + winner.index;
    this._hoverTarget = winner;
    this._lastRow = rows[winnerAt];
    this._tooltipAnchor = dim === "x"
      ? { xAxis, yAxis, x: snapped, y: cursorY }
      : { xAxis, yAxis, x: cursorX, y: snapped };
    if (![this._tooltipAnchor.x, this._tooltipAnchor.y].every(Number.isFinite)) {
      this._tooltipAnchor = null;
    }
    this._renderUnifiedTooltip();
    if (this._interactionFlag("hover")) {
      this._dispatchChartEvent("hover", {
        row: rows[winnerAt],
        trace: winner.trace,
        index: winner.index,
        view: this._eventView("hover"),
        ...this._unifiedHoverPayload(e.clientX, e.clientY, false),
      });
    }
    if (this.comm) {
      // One exact pick per row (§16), on consecutive sequence numbers so each
      // reply finds its row. Only the winner's pick reaches `on_hover`; the
      // others are `silent`, so a Python callback still fires once per hover.
      const base = (this._pickSeq || 0) + 1;
      this._pickSeq = base + hits.length - 1;
      this._unified.pickBase = base;
      this._unified.pending = hits.length;
      hits.forEach((hit, k) => {
        const req: any = { type: "pick", seq: base + k, trace: hit.trace, index: hit.index };
        if (k !== winnerAt) req.silent = true;
        const hg = hit.g;
        if (hg && hg.tier === "density" && hg.drill && hg.drill.seq !== undefined) {
          req.drill_seq = hg.drill.seq;
        }
        this.comm.send(req);
      });
    }
    this._drawKeepPick();
    return true;
  },

  _unifiedItems(state) {
    const tooltip = this.spec.tooltip || {};
    const formats = tooltip.format || {};
    const labels = tooltip.labels || {};
    const sources = tooltip.sources || {};
    const dim = state.dim;
    const other = dim === "x" ? "y" : "x";
    // Keys may name the channel ("y") or the source column bound to it
    // ("revenue"). Several series can bind different columns to the same
    // channel, so a column key applies only to the series whose trace it
    // feeds (`tooltip.sources`), never to every row on that channel.
    const keyFor = (dict, trace, channel) => {
      for (const [field, entries] of Object.entries(sources)) {
        if (typeof dict[field] !== "string" || !Array.isArray(entries)) continue;
        if (entries.some((e) => e && e.trace === trace && e.channel === channel)) {
          return dict[field];
        }
      }
      return typeof dict[channel] === "string" ? dict[channel] : undefined;
    };
    const text = (row, channel) => {
      const value = row[channel];
      if (value === undefined || value === null) return null;
      if (typeof value === "string") return value;
      return this._formatTooltipValue(
        value, row[`${channel}_kind`], keyFor(formats, row.trace, channel),
      );
    };
    const items = [];
    const heading = text(state.rows[state.winnerAt], dim);
    if (heading) items.push({ kind: "title", value: heading });
    const seen = new Set();
    state.rows.forEach((row, k) => {
      const value = text(row, other);
      if (value === null) return;
      const label = this._tooltipSeriesName(row) ?? keyFor(labels, row.trace, other) ?? other;
      const color = this._seriesColorCss(state.hits[k].g);
      // A composed series can emit more than one mark for the same data
      // (a line plus its point markers); one row per visible series.
      const id = `${label}\u0000${value}\u0000${color}`;
      if (seen.has(id)) return;
      seen.add(id);
      items.push({ kind: "series", label, value, color });
    });
    return items;
  },

  _renderUnifiedTooltip(options: any = {}) {
    const state = this._unified;
    if (!state) return;
    if (this.spec.show_tooltip === false) {
      // No box, but the spike and the hover events still describe the x.
      this.tooltip.style.display = "none";
      const pos = this._tooltipAnchorPx();
      if (pos) this._positionUnifiedSpike(pos);
      else this._hideUnifiedSpike();
      return;
    }
    const items = this._unifiedItems(state);
    if (!this._customTooltip) this._renderBuiltinTooltip(items);
    if (this.a11yLive && options.announce !== false) {
      const announcement = this._tooltipLines(items).join(", ");
      if (this.a11yLive.textContent !== announcement) this.a11yLive.textContent = announcement;
    }
    this.tooltip.style.display = "block";
    const pos = this._tooltipAnchorPx();
    if (pos) {
      this._placeTooltip(pos.lx, pos.ly, true);
      this._positionUnifiedSpike(pos);
    } else {
      this.tooltip.style.display = "none";
      this._hideUnifiedSpike();
    }
  },

  // The spike reuses the crosshair line for the hover dimension, so the
  // existing `crosshair_x` / `crosshair_y` slots and `--chart-crosshair` token
  // style it. With `crosshair=True` the other line keeps following the cursor.
  _positionUnifiedSpike(pos) {
    const state = this._unified;
    if (!state) return;
    const line = this._unifiedSpikeLine(state.dim);
    if (!line) return;
    line.style.display = "block";
    if (state.dim === "x") {
      line.style.left = pos.lx + "px";
      line.style.top = this.plot.y + "px";
      line.style.height = this.plot.h + "px";
    } else {
      line.style.left = this.plot.x + "px";
      line.style.top = pos.ly + "px";
      line.style.width = this.plot.w + "px";
    }
  },

  // Every hover reference (unified hits, the closest target, the cached row)
  // names a trace in the current `gpuTraces`. A payload swap or GL rebuild
  // replaces those traces, and drawing a highlight through a retired one reads
  // freed buffers, so the readout is dropped and the next pointer move
  // rebuilds it against the new data (§16: never show a dead index's values).
  // `retired`, when given, narrows the drop to a hover that references one of
  // those traces (an append that rebuilt one trace keeps a hover elsewhere).
  _dropHoverForRebuild(retired = null) {
    const active = !!this._unified || !!this._hoverTarget || this._hoverId >= 0;
    if (!active) return;
    if (retired) {
      const held = this._unified ? this._unified.hits : [this._hoverTarget];
      if (!held.some((hit) => hit && retired.includes(hit.g))) return;
    }
    this._hideTooltip();
    this._hoverId = -1;
    this._hoverTarget = null;
    this._lastRow = null;
    this._pickSeq = (this._pickSeq || 0) + 1;
  },

  // The hover-dimension crosshair line, created on first use so a chart whose
  // interaction spec turns unified hover on after mount still gets its spike.
  _unifiedSpikeLine(dim) {
    if (!this.crosshairX) this._createCrosshairLines();
    return dim === "x" ? this.crosshairX : this.crosshairY;
  },

  _hideUnifiedSpike() {
    if (this._interactionFlag("crosshair")) return; // the cursor owns the lines
    if (this.crosshairX) this.crosshairX.style.display = "none";
    if (this.crosshairY) this.crosshairY.style.display = "none";
  },

  _unifiedHoverPayload(clientX, clientY, exact) {
    const state = this._unified;
    const payload = this._hoverPayload(
      state.rows[state.winnerAt], state.hits[state.winnerAt], clientX, clientY, exact,
    );
    payload.points = state.rows.map((row, k) => {
      const g = state.hits[k].g;
      return {
        trace: (g && g.trace && g.trace.name) || row.trace,
        index: row.index,
        row,
        x_axis: (g && g.xAxis) || "x",
        y_axis: (g && g.yAxis) || "y",
        color: this._seriesColorCss(g),
      };
    });
    payload.hover_mode = state.dim === "x" ? HOVER_X_UNIFIED : HOVER_Y_UNIFIED;
    return payload;
  },

  // Whether a `pick_result` sequence belongs to the live unified readout.
  _unifiedOwnsPick(seq) {
    const state = this._unified;
    return !!state && state.pickBase > 0 && Number.isInteger(seq)
      && seq >= state.pickBase && seq < state.pickBase + state.hits.length;
  },

  // Exact f64 replacement for one row of the unified readout (§16). A null
  // row (a drill swap raced the pick) keeps the instant local value rather
  // than collapsing the whole readout. The reply is matched to its row by
  // sequence slot and trace, not index: the kernel answers with the canonical
  // row index, which differs from the shipped one once NaN rows or an LOD
  // subset were dropped from the shipped copy (interaction.py `resolve_pick`).
  _applyUnifiedPick(msg) {
    const state = this._unified;
    const k = msg.seq - state.pickBase;
    state.pending = Math.max(0, state.pending - 1);
    const local = state.rows[k];
    const exact = msg.row && this._normalizePickRow(msg.row);
    if (exact && local && exact.trace === local.trace) {
      for (const [key, value] of Object.entries(local)) {
        if (exact[key] === undefined) exact[key] = value;
      }
      this._applySharedTooltipFields(exact);
      state.rows[k] = exact;
      if (k === state.winnerAt) {
        state.winnerExact = true;
        this._lastRow = exact;
        const snapped = exact[state.dim];
        if (this._tooltipAnchor && typeof snapped === "number" && Number.isFinite(snapped)) {
          this._tooltipAnchor[state.dim] = snapped;
        }
      }
      this._renderUnifiedTooltip({ announce: false });
    }
    // One exact event once every row answered — only when the winner's own
    // row was refined, so `exact: true` never labels an approximate row (a
    // null winner reply leaves the instant event standing, as closest does).
    if (state.pending === 0 && state.winnerExact && this._interactionFlag("hover")
        && this._lastHoverXY) {
      const xy = this._lastHoverXY;
      const winner = state.hits[state.winnerAt];
      const row = state.rows[state.winnerAt];
      this._dispatchChartEvent("hover", {
        row,
        trace: winner.trace,
        index: row.index,
        exact: true,
        view: this._eventView("hover"),
        ...this._unifiedHoverPayload(xy.clientX, xy.clientY, true),
      });
    }
  },

  // Kernel rows carry raw axis coordinates; a category axis's code becomes its
  // label exactly as _localRow did for the instant readout. Returns null for a
  // trace the client no longer holds (dropped by a data update in flight).
  _normalizePickRow(row) {
    const rowG = this.gpuTraces.find((t) => t.trace.id === row.trace);
    if (!rowG) return null;
    for (const channel of ["x", "y"]) {
      if (typeof row[channel] !== "number") continue;
      const [value, kind] = this._sourceDisplayValue(
        rowG, channel, row[channel], row[`${channel}_kind`],
      );
      row[channel] = value;
      if (kind === undefined) delete row[`${channel}_kind`];
    }
    return row;
  },
});
