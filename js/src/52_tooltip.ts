import {
  defaultTimeFormat, fmtCategory, fmtNumberSpec, fmtTimeSpec, fmtValue, isTimeFormat,
} from "./30_ticks";
import { ChartView } from "./50_chartview";

// ChartView tooltip resolution: map a hovered vertex back to its source
// row, denormalize units, and compose the tooltip lines/DOM. Split out of
// 50_chartview.js; augments the prototype so `this.*` is unchanged.

// Row keys that are channels rather than source columns. A value found under
// one of these is already positional; anything else reached the row as a copied
// source column and resolves its channel through `aliases`.
const TOOLTIP_CHANNELS = new Set([
  "x", "y", "color_value", "color_category", "size_value",
]);

// Short names the docs give these channels in `labels=`/`format=`.
const TOOLTIP_CHANNEL_ALIASES = {
  color_value: "color",
  color_category: "color",
  size_value: "size",
};

Object.assign(ChartView.prototype, {
  _showTooltip(hit, clientX, clientY) {
    this._clearBandHover();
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

  // A wind rose reports each band's count, but its drawn radius includes
  // all the bands below it. Other marks report the coordinate directly.
  _windRoseBase(g, index) {
    if (g.trace.style?.role !== "wind-rose") return 0;
    return g._cpu.value0
      ? this._decodeValue(g._cpu.value0, g.value0Meta, index)
      : (g.value0Const ?? 0);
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
      const rawY = this._decodeValue(cpu.y, yMeta, hit.index) - this._windRoseBase(g, hit.index);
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
    // Text columns the tooltip names that no channel carries (`row_text`,
    // interaction spec §11). Strings only — rendered with textContent.
    const text = this._markTrace(hit)?.row_text;
    if (text && typeof text === "object") {
      for (const [name, values] of Object.entries(text)) {
        if (row[name] !== undefined || !Array.isArray(values)) continue;
        const value = values[hit.index];
        if (typeof value === "string") row[name] = value;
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

  // Where `row` sits in the arrays this client holds. A row built here
  // carries that as `index`; an exact row from the kernel carries the
  // canonical index instead, which differs once NaN rows were dropped before
  // shipping (§19), so the reply handler records the index it was asked at.
  _shippedIndex(row) {
    const at = this._shippedIndexOf && this._shippedIndexOf.get(row);
    return at === undefined ? row.index : at;
  },

  _applySharedTooltipFields(row) {
    const localIndex = this._shippedIndex(row);
    const sources = this.spec.tooltip && this.spec.tooltip.sources;
    if (!sources || typeof sources !== "object" || row.x === undefined) return;
    for (const [field, entries] of Object.entries(sources)) {
      if (!Array.isArray(entries) || row[field] !== undefined) continue;
      const source = entries.find((entry) => entry.trace === row.trace) || entries[0];
      if (!source || !Number.isFinite(Number(source.trace))) continue;
      const g = this.gpuTraces.find((trace) => trace.trace.id === source.trace);
      if (!g) continue;
      if (source.trace === row.trace && row[source.channel] !== undefined) {
        row[field] = row[source.channel];
        if (row[`${source.channel}_kind`] !== undefined) row[`${field}_kind`] = row[`${source.channel}_kind`];
        continue;
      }
      let idx = Number.isInteger(localIndex) && source.trace === row.trace && g.tier !== "decimated"
        ? localIndex : -1;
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

  // The authored column name that names this trace's `channel`. `format=` and
  // `labels=` are keyed by the user's column names; rows are keyed by channel.
  // `sources` carries the per-TRACE mapping, so two series binding different
  // columns to y keep their own formats — the figure-level `aliases` map
  // cannot tell them apart.
  _tooltipFieldFor(traceId, channel) {
    const sources = (this.spec.tooltip && this.spec.tooltip.sources) || {};
    for (const [field, entries] of Object.entries(sources)) {
      if (!Array.isArray(entries)) continue;
      if (entries.some((e) => e && e.trace === traceId && e.channel === channel)) return field;
    }
    return null;
  },

  // The channel a field is bound to ON THIS TRACE. `aliases` is figure-level
  // and `setdefault`-built, so it keeps only the FIRST binding: a column used
  // as x by one trace and y by another resolved to the wrong axis on the
  // second, and with it the wrong channel-keyed format, the wrong axis format
  // and the wrong visible span. `sources` carries the per-trace truth;
  // `aliases` stays the fallback for fields it does not list.
  _tooltipChannelFor(traceId, field) {
    const sources = (this.spec.tooltip && this.spec.tooltip.sources) || {};
    const entries = sources[field];
    if (!Array.isArray(entries)) return null;
    const match = entries.find((e) => e && e.trace === traceId);
    return (match && match.channel) || null;
  },

  // `format=` for a listed field: the author's own key wins, then the channel
  // it is bound to, so `format={"x": ...}` and `format={"time": ...}` are both
  // honored however the field was named in `fields=`/`title=`.
  _tooltipFormatFor(formats, field, channel, traceId) {
    if (field !== undefined && formats[field] !== undefined) return formats[field];
    return this._tooltipChannelFormat(formats, channel, traceId);
  },

  // `format=` for a value known only by its channel. The channel key wins when
  // the author used one (`format={"x": ...}`), then the column name bound to
  // that channel — without this, `format={"time": ...}` was accepted, shipped,
  // and then ignored by every path that looks a value up by channel.
  _tooltipChannelFormat(formats, channel, traceId) {
    if (formats[channel] !== undefined) return formats[channel];
    // The short channel names `labels=` documents for direct array channels
    // ("color", "size") name the same value here, so the two maps stay one
    // vocabulary.
    const short = TOOLTIP_CHANNEL_ALIASES[channel];
    if (short !== undefined && formats[short] !== undefined) return formats[short];
    const field = this._tooltipFieldFor(traceId, channel);
    return field === null ? undefined : formats[field];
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

  _defaultTooltipItems(row, labels = {}, aliases = {}, formats = {}) {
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
      // A polar angle reads as its authored spoke label ("North"), not as the
      // radians behind it, so the polar text stays the default. An explicit
      // `format=` is an instruction about THIS channel, though, and overrides
      // it — otherwise `format={"x": ...}` was accepted and silently dropped.
      const polarFormat = polar
        ? this._tooltipChannelFormat(formats, "x", row.trace)
        : undefined;
      // A numeric polar angle only appears when the user asked for the row
      // by naming it (`labels={"x": ...}`); authored spoke labels always show.
      if (!polar || !polar.omit || customized) {
        items.push({
          kind: "field",
          label: polar && !customized ? polar.label : label,
          value: polar && polarFormat === undefined ? polar.value : this._formatTooltipValue(
            row.x, row.x_kind,
            polar ? polarFormat : this._tooltipChannelFormat(formats, "x", row.trace),
            { channel: "x", row },
          ),
        });
      }
    }
    if (row.y !== undefined) {
      const polar = this._polarTooltipField("y", row.y, row.y_kind);
      const { label, customized } = this._defaultTooltipLabel("y", "y", labels, aliases);
      items.push({
        kind: "field",
        label: polar && !customized ? polar.label : label,
        value: this._formatTooltipValue(
          row.y, row.y_kind,
          this._tooltipChannelFormat(formats, "y", row.trace), { channel: "y", row },
        ),
      });
    }
    if (row.color_value !== undefined) {
      const { label } = this._defaultTooltipLabel(
        "color_value", "color", labels, aliases,
      );
      items.push({
        kind: "field",
        label,
        value: this._formatTooltipValue(
          row.color_value, undefined,
          this._tooltipChannelFormat(formats, "color_value", row.trace),
        ),
      });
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
      items.push({
        kind: "field",
        label,
        value: this._formatTooltipValue(
          row.size_value, undefined,
          this._tooltipChannelFormat(formats, "size_value", row.trace),
        ),
      });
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
      return name === null ? [undefined, undefined] : [name, undefined, undefined, row.trace];
    }
    const aliases = (this.spec.tooltip && this.spec.tooltip.aliases) || {};
    const key = row[field] !== undefined ? field : aliases[field];
    if (!key || row[key] === undefined) return [undefined, undefined];
    // Third element: the CHANNEL behind the value, which is the only route
    // back to the axis that says how to format it. Not the key that found the
    // value: `_applySharedTooltipFields` copies a source column onto the row
    // under its own name, so the key is usually the column ("time"), while the
    // axis is reachable only through the channel it is bound to ("x").
    // A field this trace does not bind was copied from another series by
    // `_applySharedTooltipFields` (same rule: first source entry). Its format
    // and time-axis settings belong to THAT series: resolving them through
    // this row's trace gave e.g. a copied margin the hovered revenue's `$`
    // format. The fourth element names the supplying trace.
    const entries = (this.spec.tooltip && this.spec.tooltip.sources || {})[field];
    const copied = key === field && !TOOLTIP_CHANNELS.has(key) && Array.isArray(entries)
      && !entries.some((e) => e && e.trace === row.trace) && entries[0];
    if (copied) return [row[key], row[`${key}_kind`], copied.channel || null, copied.trace];
    const channel = (TOOLTIP_CHANNELS.has(key) ? key : null)
      || this._tooltipChannelFor(row.trace, field)
      || aliases[field]
      || null;
    return [row[key], row[`${key}_kind`], channel, row.trace];
  },

  // Format context for a looked-up field: the supplying trace's gpu trace
  // when the value was copied from another series, else the given one.
  _tooltipFieldContext(row, channel, sourceTrace, g = undefined) {
    if (sourceTrace !== undefined && sourceTrace !== row.trace) {
      const source = this.gpuTraces.find((t) => t.trace.id === sourceTrace);
      if (source) {
        // The hovered row's index addresses ITS trace. The copied value was
        // sampled at the supplier's nearest point to row.x
        // (`_applySharedTooltipFields`), so the sampling gap that sets the
        // default time precision is measured there, not at a foreign index.
        const index = this._nearestCpuIndex(source, row.x);
        return { channel, g: source, row: { ...row, trace: sourceTrace, index } };
      }
    }
    return g ? { channel, g, row } : { channel, row };
  },

  // The axis a tooltip field reads its scale from: the hovered trace's own x
  // or y axis, so a secondary or named axis formats by its own `format=` and
  // its own visible range. Channels that are not positions (colour, size) have
  // no axis and resolve to null.
  _tooltipValueAxis(context) {
    const channel = context && context.channel;
    if (channel !== "x" && channel !== "y") return null;
    const g = this._tooltipContextTrace(context);
    return this._axis(channel === "x" ? (g && g.xAxis) : (g && g.yAxis));
  },

  // The gpu trace a tooltip value came from: named outright by a band item,
  // else looked up from the row's trace id.
  _tooltipContextTrace(context) {
    return context.g || (context.row
      ? this.gpuTraces.find((t) => t.trace.id === context.row.trace)
      : null);
  },

  // How finely the hovered series is actually sampled, in ms, so the default
  // pattern can keep that precision (`defaultTimeFormat`). The gap to the
  // hovered point's own neighbours is what decides whether its tooltip reads
  // differently from theirs, and it is O(1); a row with no index to hand falls
  // back to the column's mean spacing, which is exact for a regular series.
  _tooltipTimeResolution(context) {
    const channel = context.channel;
    const g = this._tooltipContextTrace(context);
    const cpu = g && g._cpu;
    const column = cpu && (channel === "x" ? cpu.x : cpu.y);
    if (!column || column.length < 2) return null;
    const meta = channel === "x" ? cpu.xMeta || g.xMeta : cpu.yMeta || g.yMeta;
    const at = (i) => this._decodeValue(column, meta, i);
    const shipped = context.row ? this._shippedIndex(context.row) : -1;
    const idx = Number.isInteger(shipped) ? shipped : -1;
    if (idx >= 0 && idx < column.length) {
      // The nearest DISTINCT neighbour on each side: a repeated timestamp is
      // a zero gap, and falling back to the column mean for it printed two
      // timestamps 500 ms apart as the same second. Steps double past a run
      // of repeats, then a binary search finds where the run ends, so a run
      // of any length costs O(log run) reads.
      const here = at(idx);
      const n = column.length;
      const differs = (j) => Math.abs(at(j) - here) > 0;
      const distinct = (step) => {
        if (channel !== "x" || !["line", "area"].includes(g.trace.kind)) {
          for (let j = idx + step; j >= 0 && j < n; j += step) {
            const gap = Math.abs(at(j) - here);
            if (Number.isFinite(gap) && gap > 0) return gap;
          }
          return Infinity;
        }
        let same = idx;
        let span = 1;
        let next = idx + step;
        while (next >= 0 && next < n && !differs(next)) {
          same = next;
          span *= 2;
          next = idx + step * span;
        }
        if (next < 0 || next >= n) {
          next = step > 0 ? n - 1 : 0;
          if (next === same || !differs(next)) return Infinity;
        }
        while (Math.abs(next - same) > 1) {
          const mid = same + Math.trunc((next - same) / 2);
          if (differs(mid)) next = mid;
          else same = mid;
        }
        return Math.abs(at(next) - here);
      };
      const gap = Math.min(distinct(-1), distinct(1));
      if (Number.isFinite(gap)) return gap;
    }
    // No index to hand (a band title names a slot, not a row): the mean
    // spacing, which is the exact gap for the regular series this matters for.
    const total = Math.abs(at(column.length - 1) - at(0));
    return total > 0 ? total / (column.length - 1) : null;
  },

  // strftime pattern for a time-kinded tooltip value with no authored
  // `format=`: the axis's own `format=` first, so the tooltip and the tick
  // labels under it read the same, then the default resolved from the span in
  // view and the series' own sampling (§7.4).
  _tooltipTimeFormat(context) {
    const axis = this._tooltipValueAxis(context);
    if (!axis) return null;
    if (isTimeFormat(axis.format)) return axis.format;
    const [lo, hi] = this._axisRange(axis.id);
    return defaultTimeFormat(Math.abs(hi - lo), this._tooltipTimeResolution(context));
  },

  // One grammar for every tooltip value: a strftime `format=` on a time value,
  // else the numeric spec, else the kind's plain text. A time value with no
  // strftime format still resolves one from its axis (`_tooltipTimeFormat`),
  // which is why `context` travels with every call — without it a table-backed
  // datetime fell through to the raw ISO string no `format=` could reach.
  _formatTooltipValue(value, kind, format, context?) {
    if (kind === "time_ms") {
      // An authored `format=` always wins, whichever grammar it is written in:
      // a strftime pattern resolves here, a numeric spec falls through to the
      // number path below (`format={"time": ",.0f"}` means epoch milliseconds,
      // as a number). Only a value with nothing authored on it inherits the
      // axis/span default.
      const spec = isTimeFormat(format) ? format
        : typeof format === "string" ? null
          : this._tooltipTimeFormat(context);
      const text = spec === null || spec === undefined ? null : fmtTimeSpec(value, spec);
      if (text !== null) return text;
    }
    const formatted = fmtNumberSpec(value, format);
    if (formatted !== null) return formatted;
    return fmtValue(value, kind);
  },

  // `{field}` placeholders in an authored title/footer template.
  _tooltipTemplate(template, row, formats) {
    return template.replace(/\{([^}]+)\}/g, (_, field) => {
      const [value, kind, channel, src] = this._tooltipLookup(row, field);
      return value === undefined ? "" : this._formatTooltipValue(
        value, kind, this._tooltipFormatFor(formats, field, channel, src),
        this._tooltipFieldContext(row, channel, src),
      );
    });
  },

  _tooltipItems(row) {
    const items = this._tooltipBodyItems(row);
    const tooltip = this.spec.tooltip || {};
    if (typeof tooltip.footer === "string") {
      const footer = this._tooltipTemplate(tooltip.footer, row, tooltip.format || {});
      if (footer) items.push({ kind: "footer", value: footer });
    }
    return items;
  },

  _tooltipBodyItems(row) {
    const tooltip = this.spec.tooltip || {};
    const labels = tooltip.labels || {};
    const aliases = tooltip.aliases || {};
    const formats = tooltip.format || {};
    if (!tooltip.title && !Array.isArray(tooltip.fields)) {
      return this._defaultTooltipItems(row, labels, aliases, formats);
    }
    const items = [];
    if (typeof tooltip.title === "string") {
      const title = this._tooltipTemplate(tooltip.title, row, formats);
      if (title) items.push({ kind: "title", value: title });
    }
    if (Array.isArray(tooltip.fields)) {
      for (const field of tooltip.fields) {
        if (typeof field !== "string") continue;
        const [value, kind, channel, src] = this._tooltipLookup(row, field);
        if (value === undefined) continue;
        items.push({
          kind: "field",
          label: typeof labels[field] === "string" ? labels[field] : field,
          value: this._formatTooltipValue(
            value, kind, this._tooltipFormatFor(formats, field, channel, src),
            this._tooltipFieldContext(row, channel, src),
          ),
        });
      }
    }
    return items.length ? items : this._defaultTooltipItems(row, labels, aliases, formats);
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
      } else if (item.kind === "footer") {
        this._applySlot(row, "tooltip_footer");
        row.textContent = item.value;
      } else {
        this._applySlot(row, "tooltip_row");
        if (item.kind === "field" || item.kind === "series") {
          const label = document.createElement("span");
          this._applySlot(label, "tooltip_label");
          label.textContent = item.label;
          // A band row names a series; painting the name in the series
          // colour is the swatch (renderer-owned state, inline like hover).
          if (item.kind === "series" && item.color) label.style.color = item.color;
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
    const yBase = this._windRoseBase(g, hit.index);
    let x = row.x;
    let y = yBase ? row.y + yBase : row.y;
    if (g._cpuRibbon || g._cpuFunnel || !Number.isFinite(x) || !Number.isFinite(y)) {
      // Sankey rows describe a whole ribbon/node — and a funnel row a whole
      // stage segment — rather than a single data point, so their anchor
      // always follows the pick. Category rows also carry labels instead of
      // numeric coordinates and use the same fallback.
      const rect = this.canvas.getBoundingClientRect();
      [x, y] = this._dataFromCanvas(clientX - rect.left, clientY - rect.top, xAxis, yAxis);
    }
    this._tooltipAnchor = Number.isFinite(x) && Number.isFinite(y)
      ? { xAxis, yAxis, x, y, yBase }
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
    this._clearBandHover();
  },

  // -- shared-axis bands (interaction spec §7.3) ------------------------------

  _clearBandHover() {
    // Outstanding band picks are being abandoned. Their seqs were drawn from
    // `_pickSeq`, and the last one still equals it, so a reply arriving after
    // this would pass the single-pick guard and render as an ordinary point
    // readout. Advance past them.
    if (this._bandPicks && this._bandPicks.size) this._pickSeq = (this._pickSeq || 0) + 1;
    this._bandKey = null;
    this._hoverTargets = null;
    this._bandRows = null;
    this._bandCursor = null;
    this._bandTitleValue = undefined;
    if (this._bandPicks) this._bandPicks.clear();
    this._hideTooltipCursor();
  },

  _ensureTooltipCursor() {
    if (this._tooltipCursor) return this._tooltipCursor;
    const el = document.createElement("div");
    el.style.cssText = "position:absolute;display:none;pointer-events:none;z-index:3;";
    this._applySlot(el, "tooltip_cursor");
    this.root.appendChild(el);
    this._tooltipCursor = el;
    return el;
  },

  // The cursor is anchored in data space like a point tooltip: reprojected on
  // every draw, hidden when its coordinate leaves the plot.
  _positionTooltipCursor() {
    const a = this._bandCursor;
    if (!a) { this._hideTooltipCursor(); return; }
    const el = this._ensureTooltipCursor();
    const [lx, ly] = this._projectDataPoint(a.xAxis, a.yAxis, a.x, a.y);
    const p = this.plot;
    let pos = a.dim === "x" ? lx : ly;
    const lo = a.dim === "x" ? p.x : p.y;
    const hi = a.dim === "x" ? p.x + p.w : p.y + p.h;
    if (!Number.isFinite(pos)) { el.style.display = "none"; return; }
    // A bar joins the band while ANY part of its footprint overlaps the plot
    // (`_bandCandidate`), so a bar clipped by the edge can be selected with its
    // category centre outside. The band is real and the pointer is on it, so
    // mark the part that IS visible rather than dropping the cursor and
    // leaving the tooltip with nothing locating it. A point band's footprint
    // is its own coordinate, so this never moves it.
    // Projected through the axes as they are NOW, not as they were at hover:
    // the band survives a pan or zoom, and a stale pixel span clamped the
    // cursor onto a stretch the bar had already left. Each slot is projected
    // through ITS OWN axes before the union, because a band can hold series on
    // different ones and their data values do not share a number line.
    const edge = (v, xAxis, yAxis) => {
      const [ex, ey] = this._projectDataPoint(
        xAxis, yAxis, a.dim === "x" ? v : a.x, a.dim === "x" ? a.y : v,
      );
      return a.dim === "x" ? ex : ey;
    };
    let spanLo = Infinity;
    let spanHi = -Infinity;
    for (const s of a.spans || []) {
      let e0, e1;
      if (s.g?.trace.bar && (s.g.orientation === 1 ? "y" : "x") === a.dim) {
        // Read the current shader footprint on every frame, including the
        // final frame after transition buffers are released.
        const [x, y] = this._cpuPointValue(s.g, s.index);
        const span = this._barSpanAcross(s.g, s.index, a.dim, x, y);
        if (!span) continue;
        const origin = a.dim === "x" ? p.x : p.y;
        [e0, e1] = span.map((v) => v + origin);
      } else {
        e0 = edge(s.lo, s.xAxis, s.yAxis);
        e1 = edge(s.hi, s.xAxis, s.yAxis);
      }
      if (!Number.isFinite(e0) || !Number.isFinite(e1)) continue;
      spanLo = Math.min(spanLo, e0, e1);
      spanHi = Math.max(spanHi, e0, e1);
    }
    if (
      Number.isFinite(spanLo) && Number.isFinite(spanHi) && spanHi > spanLo
      && spanHi >= lo && spanLo <= hi
    ) {
      pos = Math.min(Math.max(pos, Math.max(spanLo, lo)), Math.min(spanHi, hi));
    }
    if (pos < lo || pos > hi) { el.style.display = "none"; return; }
    el.style.display = "block";
    if (a.dim === "x") {
      el.style.left = `${pos}px`;
      el.style.top = `${p.y}px`;
      el.style.width = "1px";
      el.style.height = `${p.h}px`;
    } else {
      el.style.left = `${p.x}px`;
      el.style.top = `${pos}px`;
      el.style.width = `${p.w}px`;
      el.style.height = "1px";
    }
  },

  _hideTooltipCursor() {
    if (this._tooltipCursor) this._tooltipCursor.style.display = "none";
  },

  // One title for the band coordinate (or the authored template against the
  // anchor series' row), then one row per series: its name in its colour and
  // its value along the other axis — or the authored fields minus the band
  // field — through the same format grammar as a point tooltip.
  _bandTooltipItems(rows, hits) {
    const tooltip = this.spec.tooltip || {};
    const formats = tooltip.format || {};
    const along = this._tooltipBandMode() || "x";
    const across = along === "x" ? "y" : "x";
    const first = rows[0];
    const items: any[] = [];
    let title;
    if (typeof tooltip.title === "string") {
      title = tooltip.title.replace(/\{([^}]+)\}/g, (_, field) => {
        const [value, kind, channel, src] = this._tooltipLookup(first, field);
        return value === undefined ? "" : this._formatTooltipValue(
          value, kind, this._tooltipFormatFor(formats, field, channel, src),
          this._tooltipFieldContext(first, channel, src),
        );
      });
    } else if (this._bandTitleValue !== undefined && this._bandTitleValue !== null) {
      // A bar band is titled by its category centre, not the anchor slot; the
      // centre is an axis coordinate, so it takes the same label lookup as a
      // row value.
      const [value, kind] = this._sourceDisplayValue(
        hits[0] && hits[0].g, along, this._bandTitleValue, first[`${along}_kind`],
      );
      title = this._formatTooltipValue(
        value, kind, this._tooltipChannelFormat(formats, along, first.trace),
        { channel: along, g: hits[0] && hits[0].g, row: first },
      );
    } else if (first[along] !== undefined) {
      title = this._formatTooltipValue(
        first[along], first[`${along}_kind`],
        this._tooltipChannelFormat(formats, along, first.trace),
        { channel: along, g: hits[0] && hits[0].g, row: first },
      );
    }
    if (title) items.push({ kind: "title", value: title });
    // `fields=["x"]` in `mode="x"` asks for the band coordinate and nothing
    // else, which the title already carries — so the rows are names alone.
    // Filtering first and then testing `.length` read that as "no fields
    // configured" and fell back to the default `across` value, silently
    // ignoring the selection. An authored EMPTY list still means unset, as it
    // does in nearest mode.
    const authored = Array.isArray(tooltip.fields)
      ? tooltip.fields.filter((f) => typeof f === "string")
      : null;
    const fields = authored && authored.length
      ? authored.filter((f) => f !== along)
      : null;
    rows.forEach((row, i) => {
      const g = hits[i] && hits[i].g;
      const name = this._tooltipSeriesName(row) || `series ${i + 1}`;
      let value;
      if (fields) {
        value = fields
          .map((f) => {
            const [v, k, channel, src] = this._tooltipLookup(row, f);
            return v === undefined ? null : this._formatTooltipValue(
              v, k, this._tooltipFormatFor(formats, f, channel, src),
              this._tooltipFieldContext(row, channel, src, g),
            );
          })
          .filter((v) => v !== null)
          .join("  ");
      } else {
        const v = row[across];
        value = v === undefined ? ""
          : this._formatTooltipValue(
            v, row[`${across}_kind`],
            this._tooltipChannelFormat(formats, across, row.trace),
            { channel: across, g, row },
          );
      }
      items.push({ kind: "series", label: name, value, color: this._seriesColorCss(g) });
    });
    if (typeof tooltip.footer === "string") {
      const footer = this._tooltipTemplate(tooltip.footer, first, formats);
      if (footer) items.push({ kind: "footer", value: footer });
    }
    return items;
  },

  // The band tooltip follows the pointer (§7.3): a band has several points,
  // and the cursor line already marks where it is.
  _renderBandTooltip(clientX, clientY, options: any = {}) {
    const rows = this._bandRows;
    const hits = this._hoverTargets;
    if (!rows || !rows.length || !hits) {
      this._hideTooltip();
      return;
    }
    // `show=False` drops the tooltip ELEMENT, not the band (§7.3): the hover
    // event, the kernel picks and the active dots all still run, which is how
    // `_hoverBand` already treats it. Clearing the band from here instead —
    // this method is also called when an exact reply lands — dropped the
    // remaining `_bandPicks` while their replies were in flight. Those replies
    // then missed the band map, and the last of them still matched `_pickSeq`,
    // so it fell into the single-pick handler and dispatched an `exact: true`
    // hover carrying one series where the band promises all of them.
    if (this.spec.show_tooltip === false) {
      this.tooltip.style.display = "none";
      return;
    }
    const items = this._bandTooltipItems(rows, hits);
    if (!this._customTooltip) this._renderBuiltinTooltip(items);
    if (this.a11yLive && options.announce !== false) {
      const announcement = this._tooltipLines(items).join(", ");
      if (this.a11yLive.textContent !== announcement) this.a11yLive.textContent = announcement;
    }
    this.tooltip.style.display = "block";
    const rect = this.root.getBoundingClientRect();
    this._placeTooltip(clientX - rect.left, clientY - rect.top);
  },

  _dispatchBandHover(clientX, clientY, exact) {
    if (!this._interactionFlag("hover")) return;
    const rows = this._bandRows;
    const hits = this._hoverTargets;
    if (!rows || !hits || !rows.length) return;
    const points = hits.map((h, i) => this._hoverPoint(rows[i], h));
    this._dispatchChartEvent("hover", {
      row: rows[0],
      trace: hits[0].trace,
      index: rows[0].index,
      ...(exact ? { exact: true } : {}),
      view: this._eventView("hover"),
      ...this._hoverPayload(rows[0], hits[0], clientX, clientY, exact, points),
    });
  },

  // One exact pick per series in the band; replies are matched by seq to
  // their row (`_applyBandPickResult`), never to the single-pick `_pickSeq`.
  // All but the first are `silent`, so Python's `on_hover` fires once per
  // band, with the row `xy:hover` also names as primary (§7.3).
  _requestBandPicks() {
    if (!this.comm || !this._hoverTargets) return;
    if (!this._bandPicks) this._bandPicks = new Map();
    this._bandPicks.clear();
    this._hoverTargets.forEach((h, i) => {
      // A failed re-snap must never address a canonical row by an M4 index.
      if (h.g.tier === "decimated" && !h.pickAlong) return;
      this._pickSeq = (this._pickSeq || 0) + 1;
      this._bandPicks.set(this._pickSeq, i);
      this.comm.send({
        type: "pick", seq: this._pickSeq, trace: h.trace, index: h.index,
        ...(h.pickAlong ? { along: h.pickAlong, value: h.pickValue } : {}),
        ...(i > 0 ? { silent: true } : {}),
      });
    });
  },

  _applyBandPickResult(msg) {
    const slot = this._bandPicks.get(msg.seq);
    this._bandPicks.delete(msg.seq);
    const rows = this._bandRows;
    if (!rows || slot === undefined || slot >= rows.length) return;
    // Exact or nothing (§16), as in nearest mode: a reply the kernel could not
    // resolve, or one whose trace has since gone, means the band no longer
    // describes the data it was built from. Returning silently left its rows
    // and cursor on screen describing points that are not there.
    const rowG = msg.row && this.gpuTraces.find((t) => t.trace.id === msg.row.trace);
    if (!msg.row || !rowG) {
      this._hideTooltip();
      return;
    }
    // A reply is only allowed to replace the row it was requested for: its
    // `seq` names the slot, and the series must still be the one that slot
    // holds. Row indices are not compared. The request carries the shipped
    // index and the kernel answers with the canonical one, which differs once
    // NaN rows were dropped (interaction.py `pick`), so comparing them
    // discarded every valid reply on such a series: the band never turned
    // exact and never dispatched its `exact: true` hover.
    const target = this._hoverTargets && this._hoverTargets[slot];
    if (!target || msg.row.trace !== target.trace) return;
    if (target.pickAlong) {
      // Keep the sampled index for local hit identity; exact rows and dots
      // use canonical coordinates, which need not be among the M4 vertices.
      target.exactPoint = { x: msg.row.x, y: msg.row.y };
    }
    for (const channel of ["x", "y"]) {
      if (typeof msg.row[channel] !== "number") continue;
      const [value, kind] = this._sourceDisplayValue(
        rowG, channel, msg.row[channel], msg.row[`${channel}_kind`],
      );
      msg.row[channel] = value;
      if (kind === undefined) delete msg.row[`${channel}_kind`];
    }
    const local = rows[slot];
    if (!this._shippedIndexOf) this._shippedIndexOf = new WeakMap();
    this._shippedIndexOf.set(msg.row, target.index);
    this._applySharedTooltipFields(msg.row);
    if (local && local.trace === msg.row.trace) {
      for (const [key, value] of Object.entries(local)) {
        if (msg.row[key] === undefined) msg.row[key] = value;
      }
    }
    rows[slot] = msg.row;
    if (target.pickAlong) this._drawKeepPick();
    // The primary row mirrors the single-pick path's `_lastRow` contract.
    if (slot === 0) this._lastRow = rows[0];
    const xy = this._lastHoverXY;
    if (!xy) return;
    this._renderBandTooltip(xy.clientX, xy.clientY, { announce: false });
    if (this._bandPicks.size === 0) this._dispatchBandHover(xy.clientX, xy.clientY, true);
  },

  // A hidden retained anchor is off-screen and may return after another draw.
  _repositionTooltip() {
    if (!this._tooltipAnchor) return;
    const pos = this._tooltipAnchorPx();
    if (!pos) {
      this.tooltip.style.display = "none";
      return;
    }
    this.tooltip.style.display = "block";
    this._placeTooltip(pos.lx, pos.ly);
  },

  _placeTooltip(lx, ly) {
    const tw = this.tooltip.offsetWidth;
    const th = this.tooltip.offsetHeight;
    const edge = 4;
    const gap = 12;
    const maxLeft = Math.max(edge, this.size.w - tw - edge);
    const left = Math.max(edge, Math.min(lx + gap, maxLeft));
    const below = ly + gap;
    const above = ly - th - gap;
    const top = below + th <= this.size.h - edge ? below : Math.max(edge, above);
    this.tooltip.style.left = left + "px";
    this.tooltip.style.top = top + "px";
  },

  _renderTooltip(row, clientX, clientY, options: any = {}) {
    if (!row) {
      this._hideTooltip();
      return;
    }
    const hidden = this.spec.show_tooltip === false;
    const items = this._tooltipItems(row);
    const lines = this._tooltipLines(items);
    if (!this._customTooltip && !hidden) {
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
      const kind = g && g.trace && g.trace.kind;
      const noun = kind === "funnel" ? "Stage"
        : kind === "bar" || kind === "column" ? "Bar" : "Point";
      // An authored `aria_label` names the mark instead of the tooltip text
      // (interaction spec §11); a link says so, since Enter follows it.
      const named = this._markAriaLabel(this._hoverTarget) || detail;
      const spoken = this._markHref(this._hoverTarget) ? `${named}. Link` : named;
      const announcement = prefix
        ? `${noun} ${prefix.flat + 1} of ${prefix.total}. ${spoken}`
        : spoken;
      if (this.a11yLive.textContent !== announcement) this.a11yLive.textContent = announcement;
    }
    // `show=False` hides the visual tooltip only: the live region above still
    // names the focused mark (and its link), or keyboard users would walk
    // linked bars in silence (interaction spec §11.4).
    if (hidden) {
      // Also drops the anchor, so a later draw cannot re-show it.
      this._hideTooltip();
      return;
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
});
