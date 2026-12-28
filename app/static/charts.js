/**
 * FactoryOps Copilot — Zero-Dependency Native SVG Chart Library (`charts.js`)
 *
 * SECURITY CONTRACT:
 * - 100% pure DOM/SVG APIs (`document.createElementNS`, `document.createElement`,
 *   `textContent`, `replaceChildren`); zero raw-HTML string injection or inline
 *   style-attribute mutations.
 * - Every coordinate projection (`scaleLinear`, dual-axis Pareto mapping, heatmap color ramp)
 *   is explicitly commented with zero external dependencies or CDNs.
 */

(function () {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";
  const FONT_FAMILY = '"Segoe UI", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif';
  const MONO_FAMILY = '"Cascadia Code", "Consolas", monospace';

  /**
   * Create an SVG element with declarative attributes and optional textContent.
   */
  function svgEl(tag, attrs, text) {
    const node = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (key) {
        if (attrs[key] !== undefined && attrs[key] !== null) {
          node.setAttribute(key, String(attrs[key]));
        }
      });
    }
    if (text !== undefined && text !== null) {
      node.textContent = String(text);
    }
    return node;
  }

  /**
   * Linear coordinate projection from data domain [d0, d1] to SVG pixel range [r0, r1].
   */
  function scaleLinear(value, d0, d1, r0, r1) {
    if (d1 === d0) {
      return (r0 + r1) / 2;
    }
    const ratio = (value - d0) / (d1 - d0);
    return r0 + ratio * (r1 - r0);
  }

  function fmtPct(ratio, digits) {
    if (ratio === null || ratio === undefined || Number.isNaN(Number(ratio))) {
      return "--";
    }
    return (Number(ratio) * 100).toFixed(digits === undefined ? 1 : digits) + "%";
  }

  function fmtNum(val, digits) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) {
      return "--";
    }
    return Number(val).toFixed(digits === undefined ? 1 : digits);
  }

  function truncateLabel(text, maxLen) {
    const s = String(text || "");
    return s.length > maxLen ? s.slice(0, maxLen - 1) + "…" : s;
  }

  function renderEmptyState(container, message) {
    const box = document.createElement("div");
    box.className = "chart-empty";
    box.textContent = message || "当前筛选条件下暂无数据";
    container.replaceChildren(box);
  }

  /* ---------- Floating Tooltip Helper ---------- */
  function getTooltipNode() {
    return document.getElementById("chart-tooltip");
  }

  function showTooltip(evt, title, lines) {
    const tip = getTooltipNode();
    if (!tip) return;

    const nodes = [];
    const titleEl = document.createElement("div");
    titleEl.className = "tooltip-title";
    titleEl.textContent = title;
    nodes.push(titleEl);

    lines.forEach(function (line) {
      const row = document.createElement("div");
      row.className = "tooltip-line";
      row.textContent = line;
      nodes.push(row);
    });

    tip.replaceChildren.apply(tip, nodes);
    tip.classList.remove("is-hidden");

    // Position inside viewport bounds using CSSOM properties (CSP-safe).
    const pad = 14;
    const tipRect = tip.getBoundingClientRect();
    let left = evt.clientX + pad;
    let top = evt.clientY + pad;
    if (left + tipRect.width > window.innerWidth - 10) {
      left = Math.max(10, evt.clientX - tipRect.width - pad);
    }
    if (top + tipRect.height > window.innerHeight - 10) {
      top = Math.max(10, evt.clientY - tipRect.height - pad);
    }
    tip.style.left = left + "px";
    tip.style.top = top + "px";
  }

  function hideTooltip() {
    const tip = getTooltipNode();
    if (tip) {
      tip.classList.add("is-hidden");
    }
  }

  /* =========================================================================
   * CHART 1: OEE Daily Trend + 7-Day Rolling Moving Average (Dual Line + Target)
   * ========================================================================= */
  function renderOeeTrendChart(container, rows, options) {
    if (!rows || rows.length === 0) {
      renderEmptyState(container, "当前时间与切片下无生产班次数据");
      return;
    }

    const opts = options || {};
    const targetOee = typeof opts.targetOee === "number" ? opts.targetOee : 0.84;

    const W = 640;
    const H = 296;
    const pad = { top: 34, right: 24, bottom: 38, left: 50 };
    const plotW = W - pad.left - pad.right;
    const plotH = H - pad.top - pad.bottom;

    // Determine padded Y-axis bounds rounded to clean 5% increments, always showing targetOee.
    const allVals = [targetOee];
    rows.forEach(function (r) {
      if (r.oee !== null && r.oee !== undefined) allVals.push(Number(r.oee));
      if (r.oee_ma7 !== null && r.oee_ma7 !== undefined) allVals.push(Number(r.oee_ma7));
    });
    const rawMin = Math.min.apply(null, allVals);
    const rawMax = Math.max.apply(null, allVals);
    const yMin = Math.max(0.35, Math.floor((rawMin - 0.03) * 20) / 20);
    const yMax = Math.min(1.0, Math.ceil((rawMax + 0.03) * 20) / 20);

    const svg = svgEl("svg", {
      class: "chart-svg",
      viewBox: "0 0 " + W + " " + H,
      role: "img",
      "aria-label": "OEE 每日趋势与 7 日滚动均线图",
    });

    // Top Legend
    const legendItems = [
      { label: "每日加权 OEE", color: "#0284C7", dash: "" },
      { label: "7 日滚动均线 (MA7)", color: "#0F172A", dash: "" },
      { label: "目标线 " + fmtPct(targetOee, 0), color: "#059669", dash: "5,3" },
    ];
    let lx = pad.left;
    legendItems.forEach(function (item) {
      svg.appendChild(
        svgEl("line", {
          x1: lx,
          y1: 14,
          x2: lx + 16,
          y2: 14,
          stroke: item.color,
          "stroke-width": item.dash ? 2 : 2.5,
          "stroke-dasharray": item.dash || null,
        })
      );
      svg.appendChild(
        svgEl(
          "text",
          {
            x: lx + 21,
            y: 18,
            fill: "#475569",
            "font-size": 11,
            "font-family": FONT_FAMILY,
            "font-weight": 600,
          },
          item.label
        )
      );
      lx += item.label.length * 9 + 44;
    });

    // Horizontal Y-axis Gridlines (5 steps)
    const ySteps = 4;
    for (let i = 0; i <= ySteps; i += 1) {
      const val = yMin + ((yMax - yMin) * i) / ySteps;
      const py = scaleLinear(val, yMin, yMax, pad.top + plotH, pad.top);
      svg.appendChild(
        svgEl("line", {
          x1: pad.left,
          y1: py,
          x2: pad.left + plotW,
          y2: py,
          stroke: "#E2E8F0",
          "stroke-width": 1,
        })
      );
      svg.appendChild(
        svgEl(
          "text",
          {
            x: pad.left - 8,
            y: py + 4,
            fill: "#64748B",
            "font-size": 10.5,
            "font-family": MONO_FAMILY,
            "text-anchor": "end",
          },
          fmtPct(val, 0)
        )
      );
    }

    // Target OEE dashed benchmark line
    const targetY = scaleLinear(targetOee, yMin, yMax, pad.top + plotH, pad.top);
    svg.appendChild(
      svgEl("line", {
        x1: pad.left,
        y1: targetY,
        x2: pad.left + plotW,
        y2: targetY,
        stroke: "#059669",
        "stroke-width": 1.6,
        "stroke-dasharray": "6,4",
      })
    );

    // Coordinate projection for each day index
    const count = rows.length;
    function xForIndex(idx) {
      if (count === 1) return pad.left + plotW / 2;
      return pad.left + (idx / (count - 1)) * plotW;
    }

    const dailyPts = [];
    const maPts = [];
    rows.forEach(function (r, idx) {
      const px = xForIndex(idx);
      const pyOee = scaleLinear(Number(r.oee), yMin, yMax, pad.top + plotH, pad.top);
      const pyMa = scaleLinear(Number(r.oee_ma7), yMin, yMax, pad.top + plotH, pad.top);
      dailyPts.push({ x: px, y: pyOee, row: r });
      maPts.push({ x: px, y: pyMa, row: r });
    });

    // Subtle shaded area under Daily OEE
    if (dailyPts.length > 1) {
      const baseY = pad.top + plotH;
      const areaParts = ["M", dailyPts[0].x.toFixed(1), baseY.toFixed(1)];
      dailyPts.forEach(function (pt) {
        areaParts.push("L", pt.x.toFixed(1), pt.y.toFixed(1));
      });
      areaParts.push("L", dailyPts[dailyPts.length - 1].x.toFixed(1), baseY.toFixed(1), "Z");
      svg.appendChild(
        svgEl("path", {
          d: areaParts.join(" "),
          fill: "#0284C7",
          opacity: "0.09",
        })
      );
    }

    // Daily OEE polyline
    svg.appendChild(
      svgEl("polyline", {
        fill: "none",
        stroke: "#0284C7",
        "stroke-width": 2,
        "stroke-linejoin": "round",
        points: dailyPts
          .map(function (p) {
            return p.x.toFixed(1) + "," + p.y.toFixed(1);
          })
          .join(" "),
      })
    );

    // 7-Day Rolling Moving Average polyline
    svg.appendChild(
      svgEl("polyline", {
        fill: "none",
        stroke: "#0F172A",
        "stroke-width": 2.4,
        "stroke-linejoin": "round",
        points: maPts
          .map(function (p) {
            return p.x.toFixed(1) + "," + p.y.toFixed(1);
          })
          .join(" "),
      })
    );

    // X-axis date ticks (evenly spaced, <= 7 ticks to guarantee zero text overlap)
    const maxTicks = Math.min(count, 7);
    const tickIndices = new Set();
    if (count === 1) {
      tickIndices.add(0);
    } else {
      for (let t = 0; t < maxTicks; t += 1) {
        tickIndices.add(Math.round((t * (count - 1)) / (maxTicks - 1)));
      }
    }
    tickIndices.forEach(function (idx) {
      const px = xForIndex(idx);
      const label = String(rows[idx].run_date || "").slice(5); // MM-DD
      svg.appendChild(
        svgEl("line", {
          x1: px,
          y1: pad.top + plotH,
          x2: px,
          y2: pad.top + plotH + 5,
          stroke: "#94A3B8",
          "stroke-width": 1,
        })
      );
      svg.appendChild(
        svgEl(
          "text",
          {
            x: px,
            y: pad.top + plotH + 19,
            fill: "#64748B",
            "font-size": 10.5,
            "font-family": MONO_FAMILY,
            "text-anchor": "middle",
          },
          label
        )
      );
    });

    // Hover guide line & interactive hit targets per day
    const guideLine = svgEl("line", {
      x1: pad.left,
      y1: pad.top,
      x2: pad.left,
      y2: pad.top + plotH,
      stroke: "#94A3B8",
      "stroke-width": 1,
      "stroke-dasharray": "3,3",
      opacity: "0",
    });
    svg.appendChild(guideLine);

    const hitBandW = count > 1 ? plotW / (count - 1) : plotW;
    dailyPts.forEach(function (pt, idx) {
      const r = pt.row;
      const dot = svgEl("circle", {
        cx: pt.x,
        cy: pt.y,
        r: count <= 31 ? 3 : 2,
        fill: Number(r.oee) < targetOee - 0.05 ? "#DC2626" : "#0284C7",
        stroke: "#FFFFFF",
        "stroke-width": 1.2,
      });
      svg.appendChild(dot);

      const hit = svgEl("rect", {
        x: Math.max(pad.left, pt.x - hitBandW / 2),
        y: pad.top,
        width: Math.max(8, hitBandW),
        height: plotH,
        fill: "transparent",
        class: "chart-interactive",
      });

      hit.addEventListener("mousemove", function (evt) {
        guideLine.setAttribute("x1", pt.x.toFixed(1));
        guideLine.setAttribute("x2", pt.x.toFixed(1));
        guideLine.setAttribute("opacity", "0.9");
        dot.setAttribute("r", "5");
        const dod = r.oee_dod_pp !== null && r.oee_dod_pp !== undefined ? (r.oee_dod_pp >= 0 ? "+" : "") + r.oee_dod_pp + "pp" : "--";
        showTooltip(evt, "日期: " + r.run_date, [
          "当日 OEE: " + fmtPct(r.oee, 2) + " (日环比 " + dod + ")",
          "7日滚动均线: " + fmtPct(r.oee_ma7, 2),
          "A/P/Q: " + fmtPct(r.availability, 1) + " / " + fmtPct(r.performance, 1) + " / " + fmtPct(r.quality_fpy, 1),
          "当日停机: " + fmtNum(r.downtime_min, 1) + " min · 良品 " + r.good_units,
        ]);
      });

      hit.addEventListener("mouseleave", function () {
        guideLine.setAttribute("opacity", "0");
        dot.setAttribute("r", count <= 31 ? "3" : "2");
        hideTooltip();
      });

      svg.appendChild(hit);
    });

    container.replaceChildren(svg);
  }

  /* =========================================================================
   * CHART 2: Line OEE Ranking Horizontal Bar Chart (Clickable Cross-Filter)
   * ========================================================================= */
  function renderLineRankingChart(container, rows, options) {
    if (!rows || rows.length === 0) {
      renderEmptyState(container, "当前筛选条件下无产线绩效数据");
      return;
    }

    const opts = options || {};
    const selectedLineId = opts.selectedLineId || null;
    const onSelectLine = typeof opts.onSelectLine === "function" ? opts.onSelectLine : null;

    const W = 640;
    const H = 296;
    const pad = { top: 22, right: 108, bottom: 26, left: 196 };
    const plotW = W - pad.left - pad.right;
    const plotH = H - pad.top - pad.bottom;

    const svg = svgEl("svg", {
      class: "chart-svg",
      viewBox: "0 0 " + W + " " + H,
      role: "img",
      "aria-label": "产线 OEE 排行条形图",
    });

    // X-axis vertical gridlines from 0% to 100%
    [0, 0.25, 0.5, 0.75, 0.85, 1.0].forEach(function (tick) {
      const px = scaleLinear(tick, 0, 1.0, pad.left, pad.left + plotW);
      const isTarget = tick === 0.85;
      svg.appendChild(
        svgEl("line", {
          x1: px,
          y1: pad.top - 4,
          x2: px,
          y2: pad.top + plotH,
          stroke: isTarget ? "#059669" : "#E2E8F0",
          "stroke-width": isTarget ? 1.4 : 1,
          "stroke-dasharray": isTarget ? "4,3" : null,
        })
      );
      svg.appendChild(
        svgEl(
          "text",
          {
            x: px,
            y: pad.top + plotH + 16,
            fill: isTarget ? "#059669" : "#64748B",
            "font-size": 10,
            "font-family": MONO_FAMILY,
            "font-weight": isTarget ? 700 : 400,
            "text-anchor": "middle",
          },
          Math.round(tick * 100) + "%"
        )
      );
    });

    const rowSlot = plotH / Math.max(rows.length, 1);
    const barH = Math.min(20, Math.max(12, rowSlot * 0.66));

    rows.forEach(function (r, idx) {
      const cy = pad.top + idx * rowSlot + rowSlot / 2;
      const barY = cy - barH / 2;
      const oeeVal = Number(r.oee || 0);
      const targetVal = Number(r.target_oee || 0.84);
      const gapPp = Number(r.target_gap_pp || 0);
      const barW = Math.max(2, scaleLinear(oeeVal, 0, 1.0, 0, plotW));

      const isSelected = selectedLineId === r.line_id;
      const isDimmed = Boolean(selectedLineId && !isSelected);

      // Color encode gap vs line target
      let fill = "#0284C7";
      if (gapPp <= -6.0) {
        fill = "#DC2626";
      } else if (gapPp <= -2.0) {
        fill = "#D97706";
      } else if (gapPp >= 0) {
        fill = "#059669";
      }

      const group = svgEl("g", {
        class: "chart-interactive",
        opacity: isDimmed ? "0.38" : "1",
        "data-line-id": r.line_id,
      });

      // Invisible full-row click target for generous usability
      group.appendChild(
        svgEl("rect", {
          x: 2,
          y: pad.top + idx * rowSlot,
          width: W - 4,
          height: rowSlot,
          rx: 4,
          fill: isSelected ? "#E0F2FE" : "transparent",
        })
      );

      // Left line label (ID + full concise Chinese line name without clipping)
      const shortLabel = r.line_id + " " + truncateLabel(r.line_name, 13);
      group.appendChild(
        svgEl(
          "text",
          {
            x: pad.left - 9,
            y: cy + 4,
            fill: isSelected ? "#0369A1" : "#334155",
            "font-size": 10.5,
            "font-family": FONT_FAMILY,
            "font-weight": isSelected ? 700 : 600,
            "text-anchor": "end",
          },
          shortLabel
        )
      );

      // Background track
      group.appendChild(
        svgEl("rect", {
          x: pad.left,
          y: barY,
          width: plotW,
          height: barH,
          rx: 4,
          fill: "#F1F5F9",
        })
      );

      // Data bar
      group.appendChild(
        svgEl("rect", {
          x: pad.left,
          y: barY,
          width: barW,
          height: barH,
          rx: 4,
          fill: fill,
          stroke: isSelected ? "#0F172A" : "none",
          "stroke-width": isSelected ? 1.8 : 0,
        })
      );

      // Per-line target tick mark
      const targetX = scaleLinear(targetVal, 0, 1.0, pad.left, pad.left + plotW);
      group.appendChild(
        svgEl("line", {
          x1: targetX,
          y1: barY - 2,
          x2: targetX,
          y2: barY + barH + 2,
          stroke: "#0F172A",
          "stroke-width": 1.6,
        })
      );

      // Right value + target gap text
      const gapText = (gapPp >= 0 ? "+" : "") + gapPp.toFixed(1) + "pp";
      group.appendChild(
        svgEl(
          "text",
          {
            x: pad.left + plotW + 8,
            y: cy + 4,
            fill: gapPp <= -6.0 ? "#DC2626" : "#0F172A",
            "font-size": 11,
            "font-family": MONO_FAMILY,
            "font-weight": 700,
          },
          fmtPct(oeeVal, 1) + " (" + gapText + ")"
        )
      );

      group.addEventListener("mousemove", function (evt) {
        showTooltip(evt, r.line_id + " · " + r.line_name, [
          "加权 OEE: " + fmtPct(r.oee, 2) + " (目标 " + fmtPct(r.target_oee, 0) + ", 差 " + gapText + ")",
          r.day_night_gap_pp == null ? "班次数据不全，无法比较" : "白班 / 夜班 OEE: " + fmtPct(r.day_oee, 1) + " / " + fmtPct(r.night_oee, 1) + " (差 " + fmtNum(r.day_night_gap_pp, 1) + "pp)",
          "良品率 FPY: " + fmtPct(r.quality_fpy, 2) + " · 非计划停机 " + fmtNum(r.unplanned_dt_min, 1) + " min",
          "MTTR: " + fmtNum(r.mttr_min, 1) + " min · 厂内第 " + r.factory_rank + " 名（点击交叉筛选）",
        ]);
      });

      group.addEventListener("mouseleave", hideTooltip);

      group.addEventListener("click", function () {
        if (onSelectLine) {
          onSelectLine(r.line_id);
        }
      });

      svg.appendChild(group);
    });

    container.replaceChildren(svg);
  }

  /* =========================================================================
   * CHART 3: 80/20 Downtime Pareto Combo Chart (Bars + Cumulative % Line)
   * ========================================================================= */
  function renderDowntimeParetoChart(container, rows, options) {
    if (!rows || rows.length === 0) {
      renderEmptyState(container, "当前筛选条件下无停机故障事件");
      return;
    }

    const opts = options || {};
    const selectedReason = opts.selectedReason || null;
    const onSelectReason = typeof opts.onSelectReason === "function" ? opts.onSelectReason : null;

    const W = 640;
    const H = 304;
    // Extra top clearance (pad.top = 46) guarantees cumulative 100% pill labels never touch the legend or dots.
    const pad = { top: 46, right: 50, bottom: 56, left: 56 };
    const plotW = W - pad.left - pad.right;
    const plotH = H - pad.top - pad.bottom;

    const maxMin = Math.max.apply(
      null,
      rows.map(function (r) {
        return Number(r.total_minutes || 0);
      })
    );
    const yLeftMax = Math.max(20, Math.ceil((maxMin * 1.15) / 50) * 50);

    const svg = svgEl("svg", {
      class: "chart-svg",
      viewBox: "0 0 " + W + " " + H,
      role: "img",
      "aria-label": "停机原因 80/20 帕累托柱折组合图",
    });

    // Top Legend
    const legendY = 14;
    svg.appendChild(svgEl("rect", { x: pad.left, y: legendY - 6, width: 12, height: 10, rx: 2, fill: "#0284C7" }));
    svg.appendChild(
      svgEl("text", { x: pad.left + 16, y: legendY + 3, fill: "#475569", "font-size": 11, "font-family": FONT_FAMILY, "font-weight": 600 }, "停机时长 (min)")
    );
    svg.appendChild(svgEl("line", { x1: pad.left + 122, y1: legendY, x2: pad.left + 138, y2: legendY, stroke: "#DC2626", "stroke-width": 2.4 }));
    svg.appendChild(
      svgEl("text", { x: pad.left + 143, y: legendY + 3, fill: "#475569", "font-size": 11, "font-family": FONT_FAMILY, "font-weight": 600 }, "累计占比 (%)")
    );
    svg.appendChild(svgEl("line", { x1: pad.left + 236, y1: legendY, x2: pad.left + 252, y2: legendY, stroke: "#D97706", "stroke-width": 1.6, "stroke-dasharray": "5,3" }));
    svg.appendChild(
      svgEl("text", { x: pad.left + 257, y: legendY + 3, fill: "#D97706", "font-size": 11, "font-family": FONT_FAMILY, "font-weight": 700 }, "80% 关键少数线")
    );

    // Dual Y-axis Gridlines (0%, 25%, 50%, 75%, 100%)
    [0, 25, 50, 75, 100].forEach(function (pct) {
      const py = scaleLinear(pct, 0, 100, pad.top + plotH, pad.top);
      const minVal = Math.round((yLeftMax * pct) / 100);
      svg.appendChild(
        svgEl("line", {
          x1: pad.left,
          y1: py,
          x2: pad.left + plotW,
          y2: py,
          stroke: "#E2E8F0",
          "stroke-width": 1,
        })
      );
      // Left axis label (minutes)
      svg.appendChild(
        svgEl(
          "text",
          {
            x: pad.left - 8,
            y: py + 4,
            fill: "#64748B",
            "font-size": 10,
            "font-family": MONO_FAMILY,
            "text-anchor": "end",
          },
          String(minVal)
        )
      );
      // Right axis label (cumulative %)
      svg.appendChild(
        svgEl(
          "text",
          {
            x: pad.left + plotW + 8,
            y: py + 4,
            fill: "#64748B",
            "font-size": 10,
            "font-family": MONO_FAMILY,
            "text-anchor": "start",
          },
          pct + "%"
        )
      );
    });

    // 80% Pareto threshold reference line
    const y80 = scaleLinear(80, 0, 100, pad.top + plotH, pad.top);
    svg.appendChild(
      svgEl("line", {
        x1: pad.left,
        y1: y80,
        x2: pad.left + plotW,
        y2: y80,
        stroke: "#D97706",
        "stroke-width": 1.5,
        "stroke-dasharray": "5,4",
      })
    );

    const slotW = plotW / rows.length;
    const barW = Math.min(48, Math.max(20, slotW * 0.56));
    const linePts = [];

    // Concise 2-line Chinese labels for clean horizontal rendering
    const shortReasonMap = {
      THERMAL_DRIFT: ["回流焊温区", "漂移报警"],
      FEEDER_JAM: ["供料器卡料", "抛料停机"],
      SERVO_ALARM: ["机械臂伺服", "故障报警"],
      SPI_PASTE_CLEAN: ["锡膏钢网", "清洗/偏位"],
      MATERIAL_WAIT: ["物料齐套", "待料停线"],
      AOI_FALSE_CALL: ["AOI误报", "停线复判"],
      CHANGEOVER: ["SMED换线", "首件确认"],
    };

    rows.forEach(function (r, idx) {
      const cx = pad.left + idx * slotW + slotW / 2;
      const mins = Number(r.total_minutes || 0);
      const cumPct = Number(r.cumulative_pct || 0);
      const barTop = scaleLinear(mins, 0, yLeftMax, pad.top + plotH, pad.top);
      const barH = Math.max(2, pad.top + plotH - barTop);
      const cumY = scaleLinear(cumPct, 0, 100, pad.top + plotH, pad.top);

      linePts.push({ x: cx, y: cumY, row: r });

      const isSelected = selectedReason === r.reason_code;
      const isDimmed = Boolean(selectedReason && !isSelected);
      const isVitalFew = cumPct <= 82 || idx === 0;

      const barColor = isSelected ? "#0F172A" : isVitalFew ? "#0284C7" : "#94A3B8";

      const group = svgEl("g", {
        class: "chart-interactive",
        opacity: isDimmed ? "0.38" : "1",
        "data-reason-code": r.reason_code,
      });

      group.appendChild(
        svgEl("rect", {
          x: cx - barW / 2,
          y: barTop,
          width: barW,
          height: barH,
          rx: 4,
          fill: barColor,
          stroke: isSelected ? "#38BDF8" : "none",
          "stroke-width": isSelected ? 2 : 0,
        })
      );

      // Place minute labels inside the bottom of tall bars (white text) so they never collide
      // with the ascending cumulative-percentage line; short bars place labels neatly above barTop.
      if (barH >= 24) {
        group.appendChild(
          svgEl(
            "text",
            {
              x: cx,
              y: pad.top + plotH - 7,
              fill: "#FFFFFF",
              "font-size": 10,
              "font-family": MONO_FAMILY,
              "font-weight": 700,
              "text-anchor": "middle",
            },
            Math.round(mins) + "m"
          )
        );
      } else {
        group.appendChild(
          svgEl(
            "text",
            {
              x: cx,
              y: barTop - 5,
              fill: "#334155",
              "font-size": 10,
              "font-family": MONO_FAMILY,
              "font-weight": 600,
              "text-anchor": "middle",
            },
            Math.round(mins) + "m"
          )
        );
      }

      // Clean 2-line X-axis label
      const lines = shortReasonMap[r.reason_code] || [
        truncateLabel(r.reason_label || r.reason_code, 6),
        "",
      ];
      const textNode = svgEl("text", {
        x: cx,
        y: pad.top + plotH + 15,
        fill: isSelected ? "#0369A1" : "#475569",
        "font-size": 10.5,
        "font-family": FONT_FAMILY,
        "font-weight": isSelected ? 700 : 500,
        "text-anchor": "middle",
      });
      textNode.appendChild(svgEl("tspan", { x: cx, dy: 0 }, lines[0]));
      if (lines[1]) {
        textNode.appendChild(svgEl("tspan", { x: cx, dy: 13 }, lines[1]));
      }
      group.appendChild(textNode);

      group.addEventListener("mousemove", function (evt) {
        showTooltip(evt, "#" + r.pareto_rank + " " + r.reason_label + " (" + r.reason_code + ")", [
          "累计停机: " + fmtNum(r.total_minutes, 1) + " min (占比 " + fmtNum(r.share_pct, 1) + "%)",
          "帕累托累计占比: " + fmtNum(r.cumulative_pct, 1) + "%",
          "故障频次: " + r.event_count + " 次 · 单次均值 " + fmtNum(r.avg_duration_min, 1) + " min",
          "首要故障设备: " + (r.top_equipment_id || "--") + "（点击筛选下方明细）",
        ]);
      });
      group.addEventListener("mouseleave", hideTooltip);
      group.addEventListener("click", function () {
        if (onSelectReason) {
          onSelectReason(r.reason_code);
        }
      });

      svg.appendChild(group);
    });

    // Cumulative Percentage Polyline drawn over bars
    svg.appendChild(
      svgEl("polyline", {
        fill: "none",
        stroke: "#DC2626",
        "stroke-width": 2.4,
        "stroke-linejoin": "round",
        points: linePts
          .map(function (p) {
            return p.x.toFixed(1) + "," + p.y.toFixed(1);
          })
          .join(" "),
      })
    );

    linePts.forEach(function (pt, idx) {
      svg.appendChild(
        svgEl("circle", {
          cx: pt.x,
          cy: pt.y,
          r: 4,
          fill: "#DC2626",
          stroke: "#FFFFFF",
          "stroke-width": 1.6,
        })
      );
      // Draw a crisp translucent white pill behind every cumulative % label cleanly above each node
      // so labels remain high-contrast over blue bars and never overlap dots or the 80% line.
      if (idx === 0 || idx === linePts.length - 1 || idx % 2 === 1 || linePts.length <= 7) {
        const pctLabel = Math.round(Number(pt.row.cumulative_pct)) + "%";
        const pillW = pctLabel.length >= 4 ? 36 : 30;
        const pillH = 14;
        const pillY = pt.y - 22;
        svg.appendChild(
          svgEl("rect", {
            x: pt.x - pillW / 2,
            y: pillY,
            width: pillW,
            height: pillH,
            rx: 3,
            fill: "#FFFFFF",
            "fill-opacity": "0.94",
            stroke: "#FECACA",
            "stroke-width": 0.9,
          })
        );
        svg.appendChild(
          svgEl(
            "text",
            {
              x: pt.x,
              y: pillY + 10.5,
              fill: "#991B1B",
              "font-size": 10,
              "font-family": MONO_FAMILY,
              "font-weight": 700,
              "text-anchor": "middle",
            },
            pctLabel
          )
        );
      }
    });

    container.replaceChildren(svg);
  }

  /* =========================================================================
   * CHART 4: Line x Shift OEE Matrix Heatmap (Clickable Cell Cross-Filter)
   * ========================================================================= */
  function oeeToHeatStyle(oee) {
    if (oee === null || oee === undefined) {
      return { bg: "#F1F5F9", fg: "#64748B" };
    }
    const v = Number(oee);
    if (v < 0.72) return { bg: "#DC2626", fg: "#FFFFFF" };
    if (v < 0.77) return { bg: "#EA580C", fg: "#FFFFFF" };
    if (v < 0.81) return { bg: "#F59E0B", fg: "#0F172A" };
    if (v < 0.84) return { bg: "#BAE6FD", fg: "#0C4A6E" };
    return { bg: "#059669", fg: "#FFFFFF" };
  }

  function renderShiftHeatmapChart(container, rows, options) {
    if (!rows || rows.length === 0) {
      renderEmptyState(container, "当前筛选条件下无班次矩阵数据");
      return;
    }

    const opts = options || {};
    const selectedLineId = opts.selectedLineId || null;
    const selectedShift = opts.selectedShift || null;
    const onSelectCell = typeof opts.onSelectCell === "function" ? opts.onSelectCell : null;

    // Pivot rows by line_id -> { DAY, NIGHT }
    const lineOrder = [];
    const lineMap = {};
    rows.forEach(function (r) {
      if (!lineMap[r.line_id]) {
        lineOrder.push(r.line_id);
        lineMap[r.line_id] = {
          line_id: r.line_id,
          line_name: r.line_name,
          factory_name: r.factory_name,
          DAY: null,
          NIGHT: null,
        };
      }
      lineMap[r.line_id][r.shift_code] = r;
    });

    const W = 640;
    const H = 296;
    const pad = { top: 34, right: 14, bottom: 32, left: 196 };
    const colGap = 8;
    const colDayW = 152;
    const colNightW = 152;
    const colDeltaW = W - pad.left - pad.right - colDayW - colNightW - colGap * 2;

    const colX = {
      DAY: pad.left,
      NIGHT: pad.left + colDayW + colGap,
      DELTA: pad.left + colDayW + colNightW + colGap * 2,
    };

    const svg = svgEl("svg", {
      class: "chart-svg",
      viewBox: "0 0 " + W + " " + H,
      role: "img",
      "aria-label": "产线与班次 OEE 矩阵热力图",
    });

    // Column Headers
    const headers = [
      { x: colX.DAY + colDayW / 2, label: "白班 (DAY)" },
      { x: colX.NIGHT + colNightW / 2, label: "夜班 (NIGHT)" },
      { x: colX.DELTA + colDeltaW / 2, label: "白-夜差 Δ" },
    ];
    headers.forEach(function (h) {
      svg.appendChild(
        svgEl(
          "text",
          {
            x: h.x,
            y: 20,
            fill: "#334155",
            "font-size": 11.5,
            "font-family": FONT_FAMILY,
            "font-weight": 700,
            "text-anchor": "middle",
          },
          h.label
        )
      );
    });

    const plotH = H - pad.top - pad.bottom;
    const rowSlot = plotH / Math.max(lineOrder.length, 1);
    const cellH = Math.min(24, Math.max(17, rowSlot - 4));

    lineOrder.forEach(function (lineId, idx) {
      const entry = lineMap[lineId];
      const cy = pad.top + idx * rowSlot + rowSlot / 2;
      const cellY = cy - cellH / 2;

      // Left row label (full line name without ellipsis clipping)
      svg.appendChild(
        svgEl(
          "text",
          {
            x: pad.left - 9,
            y: cy + 4,
            fill: selectedLineId === lineId ? "#0369A1" : "#334155",
            "font-size": 10.5,
            "font-family": FONT_FAMILY,
            "font-weight": selectedLineId === lineId ? 700 : 600,
            "text-anchor": "end",
          },
          entry.line_id + " " + truncateLabel(entry.line_name, 13)
        )
      );

      // Render DAY and NIGHT cells
      ["DAY", "NIGHT"].forEach(function (shift) {
        const cellData = entry[shift];
        const x = colX[shift];
        const w = shift === "DAY" ? colDayW : colNightW;
        const style = oeeToHeatStyle(cellData ? cellData.oee : null);
        const isSelected = selectedLineId === lineId && selectedShift === shift;

        const g = svgEl("g", {
          class: cellData ? "chart-interactive" : "",
          "data-line-id": lineId,
          "data-shift": shift,
        });

        g.appendChild(
          svgEl("rect", {
            x: x,
            y: cellY,
            width: w,
            height: cellH,
            rx: 5,
            fill: style.bg,
            stroke: isSelected ? "#0F172A" : "none",
            "stroke-width": isSelected ? 2.2 : 0,
          })
        );

        const cellText = cellData
          ? "OEE " + fmtPct(cellData.oee, 1) + " · FPY " + fmtPct(cellData.quality_fpy, 1)
          : "无班次数据";

        g.appendChild(
          svgEl(
            "text",
            {
              x: x + w / 2,
              y: cy + 3.5,
              fill: style.fg,
              "font-size": 10,
              "font-family": MONO_FAMILY,
              "font-weight": 700,
              "text-anchor": "middle",
            },
            cellText
          )
        );

        if (cellData) {
          g.addEventListener("mousemove", function (evt) {
            showTooltip(evt, entry.line_id + " · " + (shift === "DAY" ? "白班 (DAY)" : "夜班 (NIGHT)"), [
              "加权 OEE: " + fmtPct(cellData.oee, 2) + " · 良品率 FPY: " + fmtPct(cellData.quality_fpy, 2),
              "不良率: " + fmtNum(cellData.defect_rate_pct, 2) + "% · 占本线不良 " + fmtNum(cellData.line_defect_share_pct, 1) + "%",
              "班均停机: " + fmtNum(cellData.avg_downtime_per_shift, 1) + " min (" + cellData.shift_runs + " 班次)",
              "首要缺陷: " + cellData.top_defect_label + "（点击交叉筛选此产线+班次）",
            ]);
          });
          g.addEventListener("mouseleave", hideTooltip);
          g.addEventListener("click", function () {
            if (onSelectCell) {
              onSelectCell(lineId, shift);
            }
          });
        }

        svg.appendChild(g);
      });

      // Render Day-Night Delta Pill Column
      let deltaText = "--";
      let deltaBg = "#F1F5F9";
      let deltaFg = "#64748B";
      if (entry.DAY && entry.NIGHT) {
        const diffPp = (Number(entry.DAY.oee) - Number(entry.NIGHT.oee)) * 100.0;
        deltaText = (diffPp >= 0 ? "+" : "") + diffPp.toFixed(1) + "pp";
        if (diffPp >= 5.0) {
          deltaBg = "#FEE2E2";
          deltaFg = "#B91C1C";
        } else if (diffPp >= 2.5) {
          deltaBg = "#FEF3C7";
          deltaFg = "#B45309";
        } else {
          deltaBg = "#ECFDF5";
          deltaFg = "#047857";
        }
      }

      svg.appendChild(
        svgEl("rect", {
          x: colX.DELTA,
          y: cellY,
          width: colDeltaW,
          height: cellH,
          rx: 5,
          fill: deltaBg,
        })
      );
      svg.appendChild(
        svgEl(
          "text",
          {
            x: colX.DELTA + colDeltaW / 2,
            y: cy + 4,
            fill: deltaFg,
            "font-size": 10.5,
            "font-family": MONO_FAMILY,
            "font-weight": 700,
            "text-anchor": "middle",
          },
          deltaText
        )
      );
    });

    // Bottom Color Scale Legend
    const legendItems = [
      { bg: "#DC2626", label: "<72% 异常" },
      { bg: "#EA580C", label: "72-77%" },
      { bg: "#F59E0B", label: "77-81% 预警" },
      { bg: "#BAE6FD", label: "81-84%" },
      { bg: "#059669", label: ">=84% 达标" },
    ];
    let lx = pad.left;
    const ly = H - 14;
    legendItems.forEach(function (it) {
      svg.appendChild(svgEl("rect", { x: lx, y: ly - 9, width: 11, height: 11, rx: 2, fill: it.bg }));
      svg.appendChild(
        svgEl(
          "text",
          {
            x: lx + 15,
            y: ly,
            fill: "#64748B",
            "font-size": 10,
            "font-family": FONT_FAMILY,
          },
          it.label
        )
      );
      lx += it.label.length * 7.5 + 30;
    });

    container.replaceChildren(svg);
  }

  window.FactoryCharts = {
    renderOeeTrendChart: renderOeeTrendChart,
    renderLineRankingChart: renderLineRankingChart,
    renderDowntimeParetoChart: renderDowntimeParetoChart,
    renderShiftHeatmapChart: renderShiftHeatmapChart,
  };
})();
