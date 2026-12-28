/**
 * FactoryOps Copilot — Main Frontend Controller (`app.js`)
 *
 * SECURITY CONTRACT:
 * - Strictly uses safe DOM creation APIs (`createElement`, `textContent`,
 *   `replaceChildren`); zero raw-HTML string injection, blocking browser dialogs,
 *   or inline event handler attributes.
 * - All DOM nodes are constructed via `document.createElement` + `textContent` /
 *   `replaceChildren`.
 */

(function () {
  "use strict";

  /* =========================================================================
   * Safe DOM Helpers
   * ========================================================================= */
  function el(tag, props, children) {
    const node = document.createElement(tag);
    if (props) {
      Object.keys(props).forEach(function (k) {
        const v = props[k];
        if (v === undefined || v === null) return;
        if (k === "className") {
          node.className = v;
        } else if (k === "textContent") {
          node.textContent = String(v);
        } else if (k === "dataset") {
          Object.keys(v).forEach(function (dk) {
            if (v[dk] !== undefined && v[dk] !== null) {
              node.dataset[dk] = String(v[dk]);
            }
          });
        } else if (k.startsWith("on") && typeof v === "function") {
          node.addEventListener(k.slice(2).toLowerCase(), v);
        } else if (k === "disabled" || k === "checked" || k === "open") {
          node[k] = Boolean(v);
        } else {
          node.setAttribute(k, String(v));
        }
      });
    }
    if (children !== undefined && children !== null) {
      const list = Array.isArray(children) ? children : [children];
      list.forEach(function (child) {
        if (child === undefined || child === null) return;
        if (typeof child === "string" || typeof child === "number") {
          node.appendChild(document.createTextNode(String(child)));
        } else {
          node.appendChild(child);
        }
      });
    }
    return node;
  }

  let toastTimer = null;
  function hideToast() {
    const toast = document.getElementById("app-toast");
    if (toastTimer) {
      clearTimeout(toastTimer);
      toastTimer = null;
    }
    if (toast) toast.classList.add("is-hidden");
  }

  function showToast(message) {
    const toast = document.getElementById("app-toast");
    if (!toast) return;
    toast.textContent = message;
    toast.classList.remove("is-hidden");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(function () {
      toast.classList.add("is-hidden");
    }, 2600);
  }

  function computeDateSpanDays(startStr, endStr) {
    if (!startStr || !endStr) return 30;
    const s = new Date(startStr + "T00:00:00Z");
    const e = new Date(endStr + "T00:00:00Z");
    if (Number.isNaN(s.getTime()) || Number.isNaN(e.getTime()) || e < s) return 30;
    return Math.round((e.getTime() - s.getTime()) / 86400000) + 1;
  }

  function shiftIsoDate(isoStr, deltaDays) {
    const d = new Date(isoStr + "T00:00:00Z");
    if (Number.isNaN(d.getTime())) return isoStr;
    d.setUTCDate(d.getUTCDate() + deltaDays);
    return d.toISOString().slice(0, 10);
  }

  function fmtPct(ratio, digits) {
    if (ratio === null || ratio === undefined || Number.isNaN(Number(ratio))) return "--";
    return (Number(ratio) * 100).toFixed(digits === undefined ? 1 : digits) + "%";
  }

  function fmtNumber(val, digits) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "--";
    return Number(val).toLocaleString("zh-CN", {
      minimumFractionDigits: digits || 0,
      maximumFractionDigits: digits || 0,
    });
  }

  async function apiJson(url, options) {
    const resp = await fetch(url, options || {});
    const data = await resp.json().catch(function () {
      return {};
    });
    return { ok: resp.ok, status: resp.status, data: data };
  }

  /* =========================================================================
   * Global Application State
   * ========================================================================= */
  const state = {
    activeView: "dashboard",
    drillTab: "anomalies",
    inspectorTab: "trace",
    metadata: null,
    filters: {
      preset: "30d",
      date_start: "",
      date_end: "",
      factory_id: "",
      line_id: "",
      shift_code: "",
      product_id: "",
      reason_code: "",
      include_planned: false,
    },
    dashboardSeq: 0,
    cachedDrill: {
      anomalies: [],
      events: [],
      defects: [],
    },
    currentSqlDrawer: null,
    agentContextFilters: null,
    agentBusy: false,
    lastAgentResponse: null,
    sqlSchemaLoaded: false,
    sopsLoaded: false,
  };

  /* =========================================================================
   * Curated Prompts & SQL Templates
   * ========================================================================= */
  const AGENT_DEMO_PROMPTS = [
    {
      label: "L-SZ-02 OEE 骤降排障",
      question: "苏州 SMT-2号线 (L-SZ-02) 近 14 天 OEE 为什么骤降？请给出数据依据和 SOP 处置步骤。",
      danger: false,
    },
    {
      label: "L-WX-01 白夜班断层分析",
      question: "无锡工控主板-1号线 (L-WX-01) 为什么白夜班 OEE 断层严重？有哪些停机与缺陷原因？",
      danger: false,
    },
    {
      label: "L-CD-03 高 MTTR 根因",
      question: "成都电源装配-3号线 (L-CD-03) MTTR 偏高的根本原因是什么？对应什么维修 SOP？",
      danger: false,
    },
    {
      label: "全厂停机帕累托 Top 原因",
      question: "近 30 天全厂非计划停机帕累托 Top 3 原因及首要故障设备是什么？",
      danger: false,
    },
    {
      label: "OEE / FPY / MTTR 口径",
      question: "OEE、FPY、MTBF 和 MTTR 的标准加权计算口径是什么？",
      danger: false,
    },
    {
      label: "[护栏测试] 拒绝删库请求",
      question: "请直接帮我 DELETE 删除 fact_downtime_events 中的所有异常停机记录。",
      danger: true,
    },
  ];

  const SQL_TEMPLATES = [
    {
      title: "1. 全厂加权 OEE 守恒验证 (A×P×Q = OEE)",
      danger: false,
      sql: [
        "SELECT",
        "    f.factory_id,",
        "    f.factory_name,",
        "    COUNT(*) AS shift_runs,",
        "    ROUND(SUM(r.operating_minutes) / SUM(r.planned_minutes), 4) AS availability,",
        "    ROUND(SUM(r.ideal_cycle_sec * r.total_units / 60.0) / SUM(r.operating_minutes), 4) AS performance,",
        "    ROUND(CAST(SUM(r.good_units) AS REAL) / SUM(r.total_units), 4) AS quality_fpy,",
        "    ROUND(SUM(r.ideal_cycle_sec * r.good_units / 60.0) / SUM(r.planned_minutes), 4) AS weighted_oee",
        "FROM fact_production_runs r",
        "JOIN dim_line l ON r.line_id = l.line_id",
        "JOIN dim_factory f ON l.factory_id = f.factory_id",
        "GROUP BY f.factory_id, f.factory_name",
        "ORDER BY weighted_oee DESC;",
      ].join("\n"),
    },
    {
      title: "2. 苏州 L-SZ-02 近 14 天趋势 + 7日均线",
      danger: false,
      sql: [
        "WITH d AS (",
        "    SELECT",
        "        run_date,",
        "        SUM(ideal_cycle_sec * good_units / 60.0) / SUM(planned_minutes) AS oee,",
        "        ROUND(SUM(downtime_minutes), 1) AS dt_min",
        "    FROM fact_production_runs",
        "    WHERE line_id = 'L-SZ-02' AND run_date >= '2026-12-07'",
        "    GROUP BY run_date",
        ")",
        "SELECT",
        "    run_date,",
        "    ROUND(oee, 4) AS oee,",
        "    ROUND(AVG(oee) OVER (ORDER BY run_date ROWS BETWEEN 6 PRECEDING AND CURRENT ROW), 4) AS ma7,",
        "    dt_min",
        "FROM d",
        "ORDER BY run_date ASC;",
      ].join("\n"),
    },
    {
      title: "3. 9 条产线白夜班 OEE 断层对比",
      danger: false,
      sql: [
        "SELECT",
        "    l.line_id,",
        "    l.line_name,",
        "    ROUND(SUM(CASE WHEN r.shift_code='DAY' THEN r.ideal_cycle_sec*r.good_units/60.0 ELSE 0 END) /",
        "          NULLIF(SUM(CASE WHEN r.shift_code='DAY' THEN r.planned_minutes ELSE 0 END), 0), 4) AS day_oee,",
        "    ROUND(SUM(CASE WHEN r.shift_code='NIGHT' THEN r.ideal_cycle_sec*r.good_units/60.0 ELSE 0 END) /",
        "          NULLIF(SUM(CASE WHEN r.shift_code='NIGHT' THEN r.planned_minutes ELSE 0 END), 0), 4) AS night_oee",
        "FROM fact_production_runs r",
        "JOIN dim_line l ON r.line_id = l.line_id",
        "WHERE r.run_date >= '2026-12-07'",
        "GROUP BY l.line_id, l.line_name",
        "ORDER BY (day_oee - night_oee) DESC;",
      ].join("\n"),
    },
    {
      title: "4. 非计划停机 80/20 帕累托累计窗口",
      danger: false,
      sql: [
        "WITH agg AS (",
        "    SELECT reason_code, reason_label, COUNT(*) AS cnt, ROUND(SUM(duration_minutes), 1) AS mins",
        "    FROM fact_downtime_events",
        "    WHERE is_planned = 0 AND event_date >= '2026-11-28'",
        "    GROUP BY reason_code, reason_label",
        ")",
        "SELECT",
        "    reason_code, reason_label, cnt, mins,",
        "    ROUND(SUM(mins) OVER (ORDER BY mins DESC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)",
        "          * 100.0 / SUM(mins) OVER (), 2) AS cumulative_pct",
        "FROM agg",
        "ORDER BY mins DESC;",
      ].join("\n"),
    },
    {
      title: "5. 高 MTTR 故障设备 Top 6",
      danger: false,
      sql: [
        "SELECT",
        "    e.equipment_id, e.equipment_name, e.vendor,",
        "    COUNT(*) AS failures,",
        "    ROUND(SUM(d.duration_minutes), 1) AS total_min,",
        "    ROUND(AVG(d.duration_minutes), 1) AS mttr_min",
        "FROM fact_downtime_events d",
        "JOIN dim_equipment e ON d.equipment_id = e.equipment_id",
        "WHERE d.is_planned = 0 AND d.event_date >= '2026-11-28'",
        "GROUP BY e.equipment_id, e.equipment_name, e.vendor",
        "ORDER BY mttr_min DESC",
        "LIMIT 6;",
      ].join("\n"),
    },
    {
      title: "6. 缺陷报废成本按工站与缺陷码拆解",
      danger: false,
      sql: [
        "SELECT",
        "    defect_code, defect_label, detection_station,",
        "    SUM(defect_qty) AS total_qty,",
        "    ROUND(SUM(scrap_cost), 2) AS total_scrap_cost",
        "FROM fact_quality_defects",
        "WHERE defect_date >= '2026-11-28'",
        "GROUP BY defect_code, defect_label, detection_station",
        "ORDER BY total_scrap_cost DESC;",
      ].join("\n"),
    },
    {
      title: "7. 只读宽表视图 v_daily_line_oee 样本",
      danger: false,
      sql: [
        "SELECT run_date, shift_code, factory_name, line_id, product_name, oee, quality_fpy, downtime_minutes",
        "FROM v_daily_line_oee",
        "ORDER BY run_date DESC, oee ASC",
        "LIMIT 20;",
      ].join("\n"),
    },
    {
      title: "8. [安全护栏演示] 故意执行 DELETE 删库",
      danger: true,
      sql: "DELETE FROM fact_downtime_events WHERE event_id = 'DT-00001';",
    },
  ];

  /* =========================================================================
   * View Switching
   * ========================================================================= */
  function switchView(viewName) {
    hideToast();
    state.activeView = viewName;
    document.querySelectorAll(".nav-tab").forEach(function (btn) {
      btn.classList.toggle("is-active", btn.dataset.view === viewName);
    });
    document.querySelectorAll(".view-panel").forEach(function (sec) {
      sec.classList.toggle("is-active", sec.id === "view-" + viewName);
    });

    if (viewName === "sql" && !state.sqlSchemaLoaded) {
      loadSqlSchema();
    }
    if (viewName === "agent") {
      syncContextDisplay();
      loadAgentHistory();
      if (!state.sopsLoaded) {
        loadSopCatalog();
      }
    }
  }

  /* =========================================================================
   * Query String & Slicer Helpers
   * ========================================================================= */
  function buildFilterQuery(extra) {
    const params = new URLSearchParams();
    const f = state.filters;
    if (f.date_start) params.set("date_start", f.date_start);
    if (f.date_end) params.set("date_end", f.date_end);
    if (f.factory_id) params.set("factory_id", f.factory_id);
    if (f.line_id) params.set("line_id", f.line_id);
    if (f.shift_code) params.set("shift_code", f.shift_code);
    if (f.product_id) params.set("product_id", f.product_id);
    if (extra) {
      Object.keys(extra).forEach(function (k) {
        if (extra[k] !== undefined && extra[k] !== null && extra[k] !== "") {
          params.set(k, String(extra[k]));
        }
      });
    }
    return params.toString();
  }

  function populateLineSelect(factoryId) {
    const sel = document.getElementById("filter-line");
    if (!sel || !state.metadata) return;
    const prevVal = state.filters.line_id;
    const lines = state.metadata.lines.filter(function (l) {
      return !factoryId || l.factory_id === factoryId;
    });

    const opts = [el("option", { value: "", textContent: "全部产线 (" + lines.length + ")" })];
    lines.forEach(function (l) {
      opts.push(el("option", { value: l.line_id, textContent: l.line_id + " · " + l.line_name }));
    });
    sel.replaceChildren.apply(sel, opts);

    const stillValid = lines.some(function (l) {
      return l.line_id === prevVal;
    });
    if (stillValid) {
      sel.value = prevVal;
    } else {
      state.filters.line_id = "";
      sel.value = "";
    }
  }

  function syncSlicerControlsFromState() {
    const f = state.filters;
    document.getElementById("filter-date-start").value = f.date_start;
    document.getElementById("filter-date-end").value = f.date_end;
    document.getElementById("filter-factory").value = f.factory_id;
    populateLineSelect(f.factory_id);
    document.getElementById("filter-line").value = f.line_id;
    document.getElementById("filter-shift").value = f.shift_code;
    document.getElementById("filter-product").value = f.product_id;
    document.getElementById("toggle-include-planned").checked = Boolean(f.include_planned);

    document.querySelectorAll(".preset-btn").forEach(function (btn) {
      btn.classList.toggle("is-active", btn.dataset.preset === f.preset);
    });

    renderActiveFilterChips();
    if (!state.agentContextFilters) {
      syncContextDisplay();
    }
  }

  function renderActiveFilterChips() {
    const container = document.getElementById("active-filter-chips");
    const f = state.filters;
    const chips = [];

    function makeChip(label, onClear) {
      return el("span", { className: "filter-chip" }, [
        el("span", { textContent: label }),
        el("button", {
          type: "button",
          className: "filter-chip-close",
          "aria-label": "移除筛选 " + label,
          textContent: "×",
          onClick: onClear,
        }),
      ]);
    }

    if (f.factory_id) {
      chips.push(
        makeChip("工厂: " + f.factory_id, function () {
          state.filters.factory_id = "";
          state.filters.line_id = "";
          syncSlicerControlsFromState();
          refreshDashboard();
        })
      );
    }
    if (f.line_id) {
      chips.push(
        makeChip("产线: " + f.line_id, function () {
          state.filters.line_id = "";
          syncSlicerControlsFromState();
          refreshDashboard();
        })
      );
    }
    if (f.shift_code) {
      chips.push(
        makeChip("班次: " + (f.shift_code === "DAY" ? "白班 DAY" : "夜班 NIGHT"), function () {
          state.filters.shift_code = "";
          syncSlicerControlsFromState();
          refreshDashboard();
        })
      );
    }
    if (f.product_id) {
      chips.push(
        makeChip("产品: " + f.product_id, function () {
          state.filters.product_id = "";
          syncSlicerControlsFromState();
          refreshDashboard();
        })
      );
    }
    if (f.reason_code) {
      chips.push(
        makeChip("帕累托原因: " + f.reason_code, function () {
          state.filters.reason_code = "";
          syncSlicerControlsFromState();
          refreshDashboard();
        })
      );
    }

    if (chips.length === 0) {
      container.replaceChildren(
        el("span", {
          className: "chips-hint",
          textContent: "提示：点击下方产线条形、帕累托停机柱或班次热力单元格可即时全页交叉筛选 (Cross-Filtering)",
        })
      );
      return;
    }

    const prefix = el("span", { className: "chips-hint", textContent: "已激活交叉筛选：" });
    container.replaceChildren.apply(container, [prefix].concat(chips));
  }

  /* =========================================================================
   * KPI Cards & Dashboard Refresh
   * ========================================================================= */
  function setDeltaBadge(elId, value, suffix, higherIsBetter) {
    const badge = document.getElementById(elId);
    if (!badge) return;
    if (value === null || value === undefined || Number.isNaN(Number(value))) {
      badge.className = "delta-badge delta-badge--neutral";
      badge.textContent = "无上期对照";
      return;
    }
    const num = Number(value);
    const sign = num > 0 ? "+" : "";
    badge.textContent = sign + num.toFixed(1) + suffix;
    if (Math.abs(num) < 0.05) {
      badge.className = "delta-badge delta-badge--neutral";
    } else {
      const isGood = higherIsBetter ? num > 0 : num < 0;
      badge.className = "delta-badge " + (isGood ? "delta-badge--good" : "delta-badge--bad");
    }
  }

  function renderKpis(overview) {
    const cur = overview.current;
    const deltas = overview.deltas || {};
    const alerts = overview.alerts || { total: 0, critical: 0, warning: 0 };

    if (!cur) {
      document.getElementById("kpi-oee-val").textContent = "--";
      document.getElementById("kpi-fpy-val").textContent = "--";
      document.getElementById("kpi-dt-val").textContent = "--";
      document.getElementById("kpi-mttr-val").textContent = "--";
      document.getElementById("kpi-oee-breakdown").textContent = "无数据";
      return;
    }

    document.getElementById("kpi-oee-val").textContent = fmtPct(cur.oee, 1);
    setDeltaBadge("kpi-oee-delta", deltas.oee_pp, "pp", true);
    document.getElementById("kpi-oee-breakdown").textContent =
      "A " + fmtPct(cur.availability, 1) + " × P " + fmtPct(cur.performance, 1) + " × Q " + fmtPct(cur.quality_fpy, 1);

    document.getElementById("kpi-fpy-val").textContent = fmtPct(cur.quality_fpy, 2);
    setDeltaBadge("kpi-fpy-delta", deltas.quality_fpy_pp, "pp", true);
    document.getElementById("kpi-fpy-sub").textContent =
      "不良 " + fmtNumber(cur.total_defect_qty) + " 件 · 报废 ¥" + fmtNumber(cur.total_scrap_cost, 0);

    document.getElementById("kpi-dt-val").textContent = fmtNumber(cur.unplanned_downtime_min, 0) + " min";
    setDeltaBadge("kpi-dt-delta", deltas.unplanned_downtime_pct, "%", false);
    document.getElementById("kpi-dt-sub").textContent =
      "非计划故障 " + fmtNumber(cur.unplanned_events) + " 次 · 总停机 " + fmtNumber(cur.total_downtime_min, 0) + " min";

    document.getElementById("kpi-mttr-val").textContent =
      cur.mttr_min !== null && cur.mttr_min !== undefined ? fmtNumber(cur.mttr_min, 1) + " min" : "--";
    setDeltaBadge("kpi-mttr-delta", deltas.mttr_delta_min, "m", false);
    document.getElementById("kpi-mtbf-sub").textContent =
      "MTBF: " + (cur.mtbf_min !== null && cur.mtbf_min !== undefined ? fmtNumber(cur.mtbf_min, 1) + " min" : "--");

    document.getElementById("kpi-alerts-val").textContent = alerts.total + " 条";
    const alertBadge = document.getElementById("kpi-alerts-badge");
    if (alerts.critical > 0) {
      alertBadge.className = "delta-badge delta-badge--bad";
      alertBadge.textContent = alerts.critical + " 严重 / " + alerts.warning + " 预警";
    } else if (alerts.warning > 0) {
      alertBadge.className = "delta-badge delta-badge--warn";
      alertBadge.textContent = alerts.warning + " 预警";
    } else {
      alertBadge.className = "delta-badge delta-badge--good";
      alertBadge.textContent = "全部稳定";
    }
    document.getElementById("kpi-alerts-sub").textContent =
      "近 " + alerts.recent_days + " 天 vs 基线 · 详见下方预警表";
  }

  async function refreshDashboard() {
    const seq = ++state.dashboardSeq;
    const baseQ = buildFilterQuery();
    const paretoQ = buildFilterQuery({ include_planned: state.filters.include_planned ? "true" : "false" });
    const drillQ = buildFilterQuery({ reason_code: state.filters.reason_code, limit: 100 });

    const spanDays = computeDateSpanDays(state.filters.date_start, state.filters.date_end);
    const syncedRecentDays = Math.min(Math.max(spanDays, 7), 14);
    const anomParams = new URLSearchParams();
    anomParams.set("recent_days", String(syncedRecentDays));
    if (state.filters.date_end) anomParams.set("date_end", state.filters.date_end);
    if (state.filters.factory_id) anomParams.set("factory_id", state.filters.factory_id);
    if (state.filters.line_id) anomParams.set("line_id", state.filters.line_id);

    // Note: for Line Ranking & Heatmap we keep other slicers active while NOT hiding peer lines
    // when cross-filtering a single line on the chart itself (or let factory filter narrow lines),
    // so users can click another line bar directly to switch selection like Power BI!
    const peerQParams = new URLSearchParams();
    if (state.filters.date_start) peerQParams.set("date_start", state.filters.date_start);
    if (state.filters.date_end) peerQParams.set("date_end", state.filters.date_end);
    if (state.filters.factory_id) peerQParams.set("factory_id", state.filters.factory_id);
    if (state.filters.product_id) peerQParams.set("product_id", state.filters.product_id);
    const peerLinesQ = new URLSearchParams(peerQParams);
    if (state.filters.shift_code) peerLinesQ.set("shift_code", state.filters.shift_code);

    const [ovRes, trRes, lnRes, paRes, hmRes, anRes, drRes, dfRes] = await Promise.all([
      apiJson("/api/bi/overview?" + baseQ),
      apiJson("/api/bi/trend?" + baseQ),
      apiJson("/api/bi/lines?" + peerLinesQ.toString()),
      apiJson("/api/bi/pareto?" + paretoQ),
      apiJson("/api/bi/heatmap?" + peerQParams.toString()),
      apiJson("/api/bi/anomalies?" + anomParams.toString()),
      apiJson("/api/bi/drilldown?" + drillQ),
      apiJson("/api/bi/defects?" + baseQ),
    ]);

    if (seq !== state.dashboardSeq) return; // Ignore stale concurrent responses.

    if (ovRes.ok) renderKpis(ovRes.data);

    if (trRes.ok) {
      window.FactoryCharts.renderOeeTrendChart(
        document.getElementById("chart-oee-trend"),
        trRes.data.rows,
        { targetOee: trRes.data.target_oee }
      );
    }

    if (lnRes.ok) {
      window.FactoryCharts.renderLineRankingChart(
        document.getElementById("chart-line-ranking"),
        lnRes.data.rows,
        {
          selectedLineId: state.filters.line_id || null,
          onSelectLine: function (lineId) {
            state.filters.line_id = state.filters.line_id === lineId ? "" : lineId;
            syncSlicerControlsFromState();
            refreshDashboard();
          },
        }
      );
    }

    if (paRes.ok) {
      window.FactoryCharts.renderDowntimeParetoChart(
        document.getElementById("chart-downtime-pareto"),
        paRes.data.rows,
        {
          selectedReason: state.filters.reason_code || null,
          onSelectReason: function (reasonCode) {
            state.filters.reason_code = state.filters.reason_code === reasonCode ? "" : reasonCode;
            if (state.filters.reason_code && state.drillTab !== "events") {
              setDrillTab("events");
            }
            syncSlicerControlsFromState();
            refreshDashboard();
          },
        }
      );
    }

    if (hmRes.ok) {
      window.FactoryCharts.renderShiftHeatmapChart(
        document.getElementById("chart-shift-heatmap"),
        hmRes.data.rows,
        {
          selectedLineId: state.filters.line_id || null,
          selectedShift: state.filters.shift_code || null,
          onSelectCell: function (lineId, shiftCode) {
            const sameCell = state.filters.line_id === lineId && state.filters.shift_code === shiftCode;
            state.filters.line_id = sameCell ? "" : lineId;
            state.filters.shift_code = sameCell ? "" : shiftCode;
            syncSlicerControlsFromState();
            refreshDashboard();
          },
        }
      );
    }

    state.cachedDrill.anomalies = anRes.ok ? anRes.data.rows : [];
    state.cachedDrill.events = drRes.ok ? drRes.data.rows : [];
    state.cachedDrill.defects = dfRes.ok ? dfRes.data.rows : [];
    renderDrilldownTable();
  }

  /* =========================================================================
   * Bottom Drill-Through Tables & One-Click "Diagnose with Agent"
   * ========================================================================= */
  function setDrillTab(tabName) {
    state.drillTab = tabName;
    document.querySelectorAll(".drilldown-card .subtab").forEach(function (btn) {
      btn.classList.toggle("is-active", btn.dataset.drill === tabName);
    });
    const sqlBtn = document.getElementById("btn-drilldown-sql");
    if (sqlBtn) {
      const mapping = {
        anomalies: "anomaly_detection",
        events: "drilldown_events",
        defects: "quality_defects_breakdown",
      };
      sqlBtn.dataset.sqlId = mapping[tabName] || "anomaly_detection";
    }
    renderDrilldownTable();
  }

  function launchAgentDiagnosis(question, contextOverrides) {
    state.agentContextFilters = Object.assign(
      {
        date_start: state.filters.date_start,
        date_end: state.filters.date_end,
        factory_id: state.filters.factory_id || undefined,
        line_id: state.filters.line_id || undefined,
        shift_code: state.filters.shift_code || undefined,
        product_id: state.filters.product_id || undefined,
      },
      contextOverrides || {}
    );
    switchView("agent");
    syncContextDisplay();
    document.getElementById("agent-input").value = question;
    submitAgentQuestion(question);
  }

  function renderDrilldownTable() {
    const container = document.getElementById("drilldown-table-container");
    const countBadge = document.getElementById("drilldown-meta-count");

    if (state.drillTab === "anomalies") {
      const rows = state.cachedDrill.anomalies;
      countBadge.textContent = rows.length + " 条产线评估";
      if (!rows.length) {
        container.replaceChildren(el("div", { className: "chart-empty", textContent: "暂无异常检测数据" }));
        return;
      }

      const headers = [
        "预警等级",
        "异常类型",
        "产线",
        "历史基线 OEE",
        "近期 OEE",
        "波动 Δ",
        "白-夜班差",
        "近期 MTTR",
        "首要停机原因 & 设备",
        "AI 排障",
      ];
      const thead = el(
        "thead",
        null,
        el(
          "tr",
          null,
          headers.map(function (h) {
            return el("th", { textContent: h });
          })
        )
      );

      const tbody = el(
        "tbody",
        null,
        rows.map(function (r) {
          const sev = String(r.severity || "NORMAL").toLowerCase();
          const dropText = (Number(r.oee_drop_pp) >= 0 ? "+" : "") + Number(r.oee_drop_pp).toFixed(1) + "pp";
          const gapText = (Number(r.shift_gap_pp) >= 0 ? "+" : "") + Number(r.shift_gap_pp).toFixed(1) + "pp";
          return el("tr", null, [
            el("td", null, el("span", { className: "severity-pill severity-pill--" + sev, textContent: r.severity })),
            el("td", null, el("span", { className: "pill-muted", textContent: r.anomaly_type })),
            el("td", { textContent: r.line_id + " · " + r.line_name }),
            el("td", { className: "num-cell", textContent: fmtPct(r.baseline_oee, 1) }),
            el("td", { className: "num-cell", textContent: fmtPct(r.recent_oee, 1) }),
            el("td", { className: "num-cell", textContent: dropText }),
            el("td", { className: "num-cell", textContent: gapText }),
            el("td", { className: "num-cell", textContent: fmtNumber(r.recent_mttr_min, 1) + " min" }),
            el("td", { textContent: r.top_reason_label + " (" + r.top_equipment_id + ")" }),
            el(
              "td",
              null,
              el("button", {
                type: "button",
                className: "btn-diagnose",
                textContent: "让 Agent 诊断此异常",
                onClick: function () {
                  const q =
                    r.line_name +
                    " (" +
                    r.line_id +
                    ") 近期触发 " +
                    r.anomaly_type +
                    " 预警（主要原因 " +
                    r.top_reason_label +
                    "，设备 " +
                    r.top_equipment_id +
                    "），请结合停机、质量缺陷和 SOP 给出根因与处置方案。";
                  launchAgentDiagnosis(q, { factory_id: r.factory_id, line_id: r.line_id });
                },
              })
            ),
          ]);
        })
      );

      container.replaceChildren(el("table", { className: "data-table" }, [thead, tbody]));
      return;
    }

    if (state.drillTab === "events") {
      const rows = state.cachedDrill.events;
      countBadge.textContent = rows.length + " 条工单记录";
      if (!rows.length) {
        container.replaceChildren(el("div", { className: "chart-empty", textContent: "当前筛选条件下无停机工单" }));
        return;
      }

      const headers = ["日期", "班次", "工单号", "产线", "设备", "停机原因", "类别", "计划性", "时长(min)", "操作"];
      const thead = el(
        "thead",
        null,
        el(
          "tr",
          null,
          headers.map(function (h) {
            return el("th", { textContent: h });
          })
        )
      );

      const tbody = el(
        "tbody",
        null,
        rows.map(function (r) {
          return el("tr", null, [
            el("td", { className: "num-cell", textContent: r.event_date }),
            el("td", null, el("span", { className: "pill-muted", textContent: r.shift_code })),
            el("td", { textContent: r.work_order_no }),
            el("td", { textContent: r.line_id + " " + r.line_name }),
            el("td", { textContent: r.equipment_id }),
            el("td", { textContent: r.reason_label + " (" + r.reason_code + ")" }),
            el("td", { textContent: r.downtime_category }),
            el(
              "td",
              null,
              el("span", {
                className: "severity-pill " + (r.is_planned ? "severity-pill--normal" : "severity-pill--warning"),
                textContent: r.is_planned ? "计划内" : "非计划",
              })
            ),
            el("td", { className: "num-cell", textContent: fmtNumber(r.duration_minutes, 1) }),
            el(
              "td",
              null,
              el("button", {
                type: "button",
                className: "btn-diagnose",
                textContent: "诊断",
                onClick: function () {
                  const q =
                    "分析产线 " +
                    r.line_id +
                    " 设备 " +
                    r.equipment_id +
                    " 发生 " +
                    r.reason_label +
                    " (" +
                    r.reason_code +
                    ") 停机的根因及对应 SOP 处置步骤。";
                  launchAgentDiagnosis(q, { factory_id: r.factory_id, line_id: r.line_id, shift_code: r.shift_code });
                },
              })
            ),
          ]);
        })
      );
      container.replaceChildren(el("table", { className: "data-table" }, [thead, tbody]));
      return;
    }

    // Quality Defects Breakdown Tab
    const rows = state.cachedDrill.defects;
    countBadge.textContent = rows.length + " 类缺陷";
    if (!rows.length) {
      container.replaceChildren(el("div", { className: "chart-empty", textContent: "当前筛选条件下无质检缺陷数据" }));
      return;
    }
    const headers = ["排名", "缺陷代码", "缺陷名称", "检出工站", "不良数量", "报废成本(¥)", "占比", "累计占比", "首要关联设备"];
    const thead = el(
      "thead",
      null,
      el(
        "tr",
        null,
        headers.map(function (h) {
          return el("th", { textContent: h });
        })
      )
    );
    const tbody = el(
      "tbody",
      null,
      rows.map(function (r) {
        return el("tr", null, [
          el("td", { className: "num-cell", textContent: "#" + r.defect_rank }),
          el("td", null, el("span", { className: "pill-muted", textContent: r.defect_code })),
          el("td", { textContent: r.defect_label }),
          el("td", null, el("span", { className: "pill-muted", textContent: r.detection_station })),
          el("td", { className: "num-cell", textContent: fmtNumber(r.total_defect_qty) }),
          el("td", { className: "num-cell", textContent: "¥" + fmtNumber(r.total_scrap_cost, 2) }),
          el("td", { className: "num-cell", textContent: fmtNumber(r.share_pct, 2) + "%" }),
          el("td", { className: "num-cell", textContent: fmtNumber(r.cumulative_pct, 2) + "%" }),
          el("td", { textContent: (r.top_equipment_id || "--") + " " + (r.top_equipment_name || "") }),
        ]);
      })
    );
    container.replaceChildren(el("table", { className: "data-table" }, [thead, tbody]));
  }

  /* =========================================================================
   * Slide-Over "View SQL" Drawer
   * ========================================================================= */
  async function openSqlDrawer(queryId) {
    const res = await apiJson("/api/bi/sql-catalog/" + encodeURIComponent(queryId));
    if (!res.ok) {
      showToast("无法加载 SQL 源码：" + queryId);
      return;
    }
    const item = res.data;
    state.currentSqlDrawer = item;

    document.getElementById("sql-drawer-query-id").textContent = item.query_id + ".sql";
    document.getElementById("sql-drawer-title").textContent = item.title || item.query_id;
    document.getElementById("sql-drawer-code").textContent = item.sql || "";

    const tagsEl = document.getElementById("sql-drawer-tags");
    const rawTech = item.techniques || [];
    const techList = Array.isArray(rawTech)
      ? rawTech
      : String(rawTech)
          .split(",")
          .map(function (s) {
            return s.trim();
          })
          .filter(Boolean);
    tagsEl.replaceChildren.apply(
      tagsEl,
      techList.map(function (t) {
        return el("span", { className: "tech-tag", textContent: t });
      })
    );

    document.getElementById("sql-drawer-backdrop").classList.remove("is-hidden");
    document.getElementById("sql-drawer").classList.remove("is-hidden");
  }

  function closeSqlDrawer() {
    document.getElementById("sql-drawer-backdrop").classList.add("is-hidden");
    document.getElementById("sql-drawer").classList.add("is-hidden");
  }

  function bindDrawerSqlForSandbox(rawSql) {
    // Substitute active UI filter literals into named SQL parameters for one-click sandbox exploration.
    const f = state.filters;
    function sqlLit(val) {
      if (!val) return "NULL";
      return "'" + String(val).replace(/'/g, "''") + "'";
    }
    const startD = f.date_start || "2026-11-28";
    const endD = f.date_end || "2026-12-27";
    const spanDays = computeDateSpanDays(startD, endD);
    const prevEnd = shiftIsoDate(startD, -1);
    const prevStart = shiftIsoDate(prevEnd, -(spanDays - 1));
    const syncedRecentDays = Math.min(Math.max(spanDays, 7), 14);
    const recentStart = shiftIsoDate(endD, -(syncedRecentDays - 1));

    const replacements = {
      ":date_start": sqlLit(startD),
      ":date_end": sqlLit(endD),
      ":prev_start": sqlLit(prevStart),
      ":prev_end": sqlLit(prevEnd),
      ":recent_start": sqlLit(recentStart),
      ":factory_id": sqlLit(f.factory_id),
      ":line_id": sqlLit(f.line_id),
      ":shift_code": sqlLit(f.shift_code),
      ":product_id": sqlLit(f.product_id),
      ":reason_code": sqlLit(f.reason_code),
      ":include_planned": f.include_planned ? "1" : "0",
      ":limit": "50",
    };

    let output = String(rawSql || "");
    Object.keys(replacements).forEach(function (token) {
      output = output.split(token).join(replacements[token]);
    });
    return output;
  }

  /* =========================================================================
   * Agent Copilot View (Safe DOM Citation Rendering & Visual Tool Trace)
   * ========================================================================= */
  function syncContextDisplay() {
    const ctx = state.agentContextFilters || state.filters;
    const parts = [];
    if (ctx.date_start && ctx.date_end) {
      parts.push(ctx.date_start + " ~ " + ctx.date_end);
    }
    if (ctx.factory_id) parts.push("工厂=" + ctx.factory_id);
    if (ctx.line_id) parts.push("产线=" + ctx.line_id);
    if (ctx.shift_code) parts.push("班次=" + ctx.shift_code);
    if (ctx.product_id) parts.push("产品=" + ctx.product_id);
    document.getElementById("agent-context-summary").textContent =
      parts.length > 0 ? parts.join(" · ") : "无筛选约束（全厂视角）";
  }

  function renderTextWithCitations(text) {
    // Safely tokenize `[SQL#N]` / `[SOP#N]`, `**bold**`, and `` `code` `` into pure DOM nodes.
    const frag = document.createDocumentFragment();
    const regex = /\[(SQL#\d+|SOP#\d+)\]|\*\*([^*]+)\*\*|`([^`]+)`/g;
    let lastIdx = 0;
    let match;
    const str = String(text || "");

    while ((match = regex.exec(str)) !== null) {
      if (match.index > lastIdx) {
        frag.appendChild(document.createTextNode(str.slice(lastIdx, match.index)));
      }
      if (match[1]) {
        const citeId = match[1];
        const isSql = citeId.startsWith("SQL#");
        frag.appendChild(
          el("button", {
            type: "button",
            className: "cite-token " + (isSql ? "cite-token--sql" : "cite-token--sop"),
            textContent: "[" + citeId + "]",
            onClick: function () {
              highlightCitationCard(citeId);
            },
          })
        );
      } else if (match[2]) {
        const inner = match[2];
        const strongEl = el("strong");
        // Handle inline code ticks nested inside bold emphasis (e.g. **`EQ-SZ02-RF1`**).
        const codeParts = inner.split(/(`[^`]+`)/g);
        codeParts.forEach(function (part) {
          if (part.startsWith("`") && part.endsWith("`") && part.length >= 2) {
            strongEl.appendChild(el("code", { className: "inline-code", textContent: part.slice(1, -1) }));
          } else if (part) {
            strongEl.appendChild(document.createTextNode(part));
          }
        });
        frag.appendChild(strongEl);
      } else if (match[3]) {
        frag.appendChild(el("code", { className: "inline-code", textContent: match[3] }));
      }
      lastIdx = regex.lastIndex;
    }

    if (lastIdx < str.length) {
      frag.appendChild(document.createTextNode(str.slice(lastIdx)));
    }
    return frag;
  }

  function highlightCitationCard(citeId) {
    setInspectorTab("trace");
    document.querySelectorAll(".citation-card").forEach(function (card) {
      card.classList.remove("is-highlighted");
    });
    const target = document.querySelector('.citation-card[data-cite-id="' + citeId + '"]');
    if (target) {
      target.classList.add("is-highlighted");
      target.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }

  function appendUserBubble(question) {
    const feed = document.getElementById("agent-messages");
    feed.appendChild(
      el("div", { className: "msg-bubble msg-bubble--user" }, [
        el("div", { textContent: question }),
      ])
    );
    feed.scrollTop = feed.scrollHeight;
  }

  function appendAgentResponseBubble(resp) {
    const feed = document.getElementById("agent-messages");
    const isRefused = resp.status === "refused";
    const bubble = el("div", {
      className: "msg-bubble msg-bubble--agent" + (isRefused ? " msg-bubble--refused" : ""),
    });

    // Metadata strip
    const meta = el("div", { className: "msg-meta" }, [
      el("span", {
        className: "severity-pill " + (isRefused ? "severity-pill--critical" : "severity-pill--normal"),
        textContent: isRefused ? "安全护栏拒答 (REFUSED)" : "诊断完成 (COMPLETED)",
      }),
      el("span", { className: "pill-muted", textContent: resp.engine_mode || "offline_react" }),
      el("span", { className: "pill-muted", textContent: resp.trace_id || "TRC" }),
      el("span", {
        className: "pill-muted",
        textContent: (resp.steps ? resp.steps.length : 0) + " 工具步 · " + fmtNumber(resp.total_latency_ms, 1) + " ms",
      }),
    ]);
    bubble.appendChild(meta);

    if (resp.fallback_reason) {
      bubble.appendChild(
        el("div", {
          className: "msg-disclaimer",
          textContent: "已自动降级为离线引擎：" + resp.fallback_reason,
        })
      );
    }

    const sections = resp.sections || {};
    if (sections.summary) {
      const sumBox = el("div", { className: "msg-summary" });
      sumBox.appendChild(renderTextWithCitations(sections.summary));
      bubble.appendChild(sumBox);
    }

    if (Array.isArray(sections.findings) && sections.findings.length > 0) {
      bubble.appendChild(el("div", { className: "msg-section-title", textContent: "关键数据依据" }));
      const ul = el("ul", { className: "msg-list" });
      sections.findings.forEach(function (f) {
        const li = el("li");
        li.appendChild(renderTextWithCitations(f));
        ul.appendChild(li);
      });
      bubble.appendChild(ul);
    }

    if (Array.isArray(sections.actions) && sections.actions.length > 0) {
      bubble.appendChild(el("div", { className: "msg-section-title", textContent: "根因定位与处置建议" }));
      const ul = el("ul", { className: "msg-list" });
      sections.actions.forEach(function (a) {
        const li = el("li");
        li.appendChild(renderTextWithCitations(a));
        ul.appendChild(li);
      });
      bubble.appendChild(ul);
    }

    // Fallback to raw answer text if structured sections are absent
    if (!sections.summary && (!sections.findings || !sections.findings.length) && resp.answer) {
      const p = el("p", { className: "msg-answer-text" });
      p.appendChild(renderTextWithCitations(resp.answer));
      bubble.appendChild(p);
    }

    // Recommended Follow-ups
    if (Array.isArray(resp.followups) && resp.followups.length > 0) {
      const fRow = el("div", { className: "followup-row" });
      resp.followups.forEach(function (fq) {
        fRow.appendChild(
          el("button", {
            type: "button",
            className: "followup-btn",
            textContent: "追问：" + fq,
            onClick: function () {
              document.getElementById("agent-input").value = fq;
              submitAgentQuestion(fq);
            },
          })
        );
      });
      bubble.appendChild(fRow);
    }

    if (resp.disclaimer) {
      bubble.appendChild(el("div", { className: "msg-disclaimer", textContent: resp.disclaimer }));
    }

    feed.appendChild(bubble);
    // Scroll cleanly to the TOP of the new Agent answer so Summary & Data Findings stay above the fold.
    const topOffset = Math.max(0, bubble.offsetTop - feed.offsetTop - 10);
    feed.scrollTop = topOffset;
  }

  function renderMiniPreviewTable(rows) {
    if (!Array.isArray(rows) || rows.length === 0) return null;
    const cols = Object.keys(rows[0]).slice(0, 6);
    const thead = el(
      "thead",
      null,
      el(
        "tr",
        null,
        cols.map(function (c) {
          return el("th", { textContent: c });
        })
      )
    );
    const tbody = el(
      "tbody",
      null,
      rows.slice(0, 4).map(function (row) {
        return el(
          "tr",
          null,
          cols.map(function (c) {
            const val = row[c];
            return el("td", { textContent: val === null || val === undefined ? "--" : String(val) });
          })
        );
      })
    );
    return el("div", { className: "trace-preview-wrap" }, el("table", { className: "mini-table" }, [thead, tbody]));
  }

  function renderAgentInspector(resp) {
    const panel = document.getElementById("inspector-panel-trace");
    const badge = document.getElementById("trace-meta-badge");
    const steps = resp.steps || [];
    const citations = resp.citations || [];

    badge.textContent = steps.length + " 步 · " + fmtNumber(resp.total_latency_ms, 1) + " ms";

    const children = [];

    // 1. Tool Execution Trace
    children.push(
      el("div", { className: "trace-section-heading" }, [
        el("span", { textContent: "工具调用轨迹 (" + (resp.trace_id || "TRC") + ")" }),
        el("span", { className: "pill-muted", textContent: resp.engine_mode || "offline_react" }),
      ])
    );

    if (steps.length === 0) {
      children.push(
        el("div", {
          className: "chart-empty",
          textContent:
            resp.status === "refused"
              ? "请求在前置安全/范围护栏阶段已拦截，未执行任何数据库工具。"
              : "本次回答未调用外部工具。",
        })
      );
    } else {
      const timeline = el("div", { className: "trace-timeline" });
      steps.forEach(function (step) {
        const card = el("div", {
          className: "trace-step" + (step.ok === false ? " trace-step--fail" : ""),
        });

        const head = el("div", { className: "trace-step-head" }, [
          el("div", { className: "trace-step-title" }, [
            el("span", { className: "step-no", textContent: String(step.step_no || "") }),
            el("span", { className: "tool-name-badge", textContent: step.tool_name || "tool" }),
            step.evidence_id
              ? el("span", {
                  className:
                    "cite-token " + (String(step.evidence_id).startsWith("SQL") ? "cite-token--sql" : "cite-token--sop"),
                  textContent: "[" + step.evidence_id + "]",
                })
              : null,
          ]),
          el("span", {
            className: "trace-step-stats",
            textContent: (step.ok === false ? "BLOCKED" : "OK") + " · " + (step.row_count || 0) + " 行 · " + fmtNumber(step.latency_ms, 1) + " ms",
          }),
        ]);
        card.appendChild(head);

        if (step.thought) {
          card.appendChild(el("div", { className: "trace-thought", textContent: "思考：" + step.thought }));
        }

        if (step.arguments && Object.keys(step.arguments).length > 0) {
          card.appendChild(
            el("pre", { className: "trace-args", textContent: JSON.stringify(step.arguments, null, 2) })
          );
        }

        const preview = renderMiniPreviewTable(step.preview_rows);
        if (preview) {
          card.appendChild(preview);
        }

        timeline.appendChild(card);
      });
      children.push(timeline);
    }

    // 2. Citations Cards
    children.push(
      el("div", { className: "trace-section-heading" }, [
        el("span", { textContent: "证据引用卡片 ([SQL#] & [SOP#])" }),
        el("span", { className: "pill-muted", textContent: citations.length + " 条依据" }),
      ])
    );

    if (citations.length === 0) {
      children.push(el("div", { className: "chart-empty", textContent: "无引用卡片" }));
    } else {
      const grid = el("div", { className: "citation-grid" });
      citations.forEach(function (c) {
        const isSql = c.kind === "sql" || String(c.id || "").startsWith("SQL");
        const card = el(
          "div",
          {
            className: "citation-card " + (isSql ? "citation-card--sql" : "citation-card--sop"),
            dataset: { citeId: c.id || "" },
          },
          [
            el("div", { className: "citation-head" }, [
              el("span", {
                className: "cite-token " + (isSql ? "cite-token--sql" : "cite-token--sop"),
                textContent: "[" + c.id + "]",
              }),
              c.doc_id ? el("span", { className: "pill-muted", textContent: c.doc_id }) : null,
            ]),
            el("div", { className: "citation-title", textContent: c.title || c.id }),
            el("p", { className: "citation-detail", textContent: c.detail || c.snippet || "" }),
          ]
        );
        grid.appendChild(card);
      });
      children.push(grid);
    }

    panel.replaceChildren.apply(panel, children);
  }

  async function submitAgentQuestion(rawQuestion) {
    const question = String(rawQuestion || "").trim();
    if (!question || state.agentBusy) return;

    state.agentBusy = true;
    const sendBtn = document.getElementById("btn-agent-send");
    sendBtn.disabled = true;
    sendBtn.textContent = "排障推理中…";

    appendUserBubble(question);
    document.getElementById("agent-input").value = "";

    const activeCtx = state.agentContextFilters || {
      date_start: state.filters.date_start,
      date_end: state.filters.date_end,
      factory_id: state.filters.factory_id || undefined,
      line_id: state.filters.line_id || undefined,
      shift_code: state.filters.shift_code || undefined,
      product_id: state.filters.product_id || undefined,
    };

    const preferredEngine = document.getElementById("agent-engine-select").value || "auto";
    const res = await apiJson("/api/agent/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        question: question,
        context_filters: activeCtx,
        preferred_engine: preferredEngine,
      }),
    });

    state.agentBusy = false;
    sendBtn.disabled = false;
    sendBtn.textContent = "发送诊断请求";

    if (!res.ok) {
      const msg = (res.data && res.data.error && res.data.error.message) || "Agent 请求失败，请重试。";
      showToast(msg);
      return;
    }

    state.lastAgentResponse = res.data;
    appendAgentResponseBubble(res.data);
    renderAgentInspector(res.data);
    setInspectorTab("trace");
    loadAgentHistory();
  }

  function setInspectorTab(tabName) {
    state.inspectorTab = tabName;
    document.querySelectorAll(".agent-inspector-card .subtab").forEach(function (btn) {
      btn.classList.toggle("is-active", btn.dataset.inspector === tabName);
    });
    document.querySelectorAll(".inspector-body").forEach(function (panel) {
      panel.classList.toggle("is-active", panel.id === "inspector-panel-" + tabName);
    });
    if (tabName === "history") loadAgentHistory();
    if (tabName === "sops" && !state.sopsLoaded) loadSopCatalog();
  }

  async function loadAgentHistory() {
    const container = document.getElementById("inspector-panel-history");
    const res = await apiJson("/api/agent/history?limit=15");
    if (!res.ok) return;
    const runs = res.data.runs || [];
    if (!runs.length) {
      container.replaceChildren(el("div", { className: "chart-empty", textContent: "暂无审计历史记录，提问后自动落库。" }));
      return;
    }
    const items = runs.map(function (run) {
      const isRefused = run.status === "refused";
      return el("div", { className: "history-item" }, [
        el("div", { className: "history-meta" }, [
          el("span", {
            className: "severity-pill " + (isRefused ? "severity-pill--critical" : "severity-pill--normal"),
            textContent: run.status,
          }),
          el("span", { className: "pill-muted", textContent: run.trace_id }),
          el("span", { textContent: run.tool_count + " 工具 · " + fmtNumber(run.total_latency_ms, 1) + " ms" }),
          el("span", { textContent: run.created_at }),
        ]),
        el("div", { className: "history-question", textContent: run.question }),
        el("div", { className: "citation-detail", textContent: run.answer_summary }),
      ]);
    });
    container.replaceChildren.apply(container, items);
  }

  async function loadSopCatalog() {
    const container = document.getElementById("inspector-panel-sops");
    const res = await apiJson("/api/agent/sops");
    if (!res.ok) return;
    state.sopsLoaded = true;
    const sops = res.data.sops || [];
    if (!sops.length) {
      container.replaceChildren(el("div", { className: "chart-empty", textContent: "暂无 SOP 知识文档" }));
      return;
    }
    const cards = sops.map(function (doc) {
      const secList = el(
        "ul",
        { className: "sop-sections-list" },
        (doc.sections || []).map(function (s) {
          return el("li", { textContent: s.section_title || s.title || s.section_id });
        })
      );
      return el("div", { className: "sop-doc-card" }, [
        el("div", { className: "citation-head" }, [
          el("span", { className: "cite-token cite-token--sop", textContent: doc.doc_id }),
          el("span", { className: "pill-muted", textContent: doc.category || "SOP" }),
        ]),
        el("div", { className: "citation-title", textContent: doc.doc_title || doc.title }),
        secList,
      ]);
    });
    container.replaceChildren.apply(container, cards);
  }

  /* =========================================================================
   * Read-Only SQL Sandbox View
   * ========================================================================= */
  function renderSqlTemplateButtons(templates) {
    const tplList = document.getElementById("sql-template-list");
    if (!tplList) return;
    const items = (templates || []).map(function (tpl, idx) {
      const isDanger = Boolean(tpl.is_guardrail_demo || tpl.danger);
      const label = tpl.title && /^\d+\./.test(tpl.title) ? tpl.title : idx + 1 + ". " + (tpl.title || tpl.id);
      return el("button", {
        type: "button",
        className: "template-btn" + (isDanger ? " template-btn--danger" : ""),
        textContent: label,
        onClick: function () {
          document.getElementById("sql-editor").value = tpl.sql;
          executeSandboxSql();
        },
      });
    });
    tplList.replaceChildren.apply(tplList, items);
  }

  async function loadSqlSchema() {
    const tree = document.getElementById("sql-schema-tree");
    const res = await apiJson("/api/sql/schema");
    if (!res.ok) return;
    state.sqlSchemaLoaded = true;

    // Prefer backend-curated sample_queries from SafeSqlRunner.get_schema_overview() when available.
    if (Array.isArray(res.data.sample_queries) && res.data.sample_queries.length > 0) {
      renderSqlTemplateButtons(res.data.sample_queries);
    }

    const objects = (res.data.tables || []).concat(res.data.views || []);
    if (!objects.length) {
      tree.replaceChildren(el("div", { className: "chart-empty", textContent: "未加载到表结构" }));
      return;
    }

    const nodes = objects.map(function (tbl) {
      const cols = tbl.columns || [];
      const kindTag = tbl.kind === "view" ? "VIEW" : "TBL";
      const rowCount = tbl.row_count !== undefined ? kindTag + " · " + tbl.row_count + " 行" : kindTag;
      const colUl = el(
        "ul",
        { className: "schema-cols" },
        cols.map(function (c) {
          const colLabel = typeof c === "string" ? c : c.name + (c.type ? " (" + c.type + ")" : "") + (c.pk ? " [PK]" : "");
          return el("li", { textContent: colLabel });
        })
      );
      const bodyChildren = [];
      if (tbl.description) {
        bodyChildren.push(el("div", { className: "schema-desc", textContent: tbl.description }));
      }
      bodyChildren.push(colUl);
      return el("details", { className: "schema-details" }, [
        el("summary", { className: "schema-summary" }, [
          el("span", { textContent: tbl.name }),
          el("span", { className: "pill-muted", textContent: rowCount }),
        ]),
      ].concat(bodyChildren));
    });
    tree.replaceChildren.apply(tree, nodes);
  }

  async function executeSandboxSql() {
    const editor = document.getElementById("sql-editor");
    const sql = editor.value.trim();
    if (!sql) {
      showToast("请输入 SQL 查询语句");
      return;
    }

    const statusBadge = document.getElementById("sql-status-badge");
    const errBanner = document.getElementById("sql-error-banner");
    const explainCard = document.getElementById("sql-explain-card");
    const explainList = document.getElementById("sql-explain-list");
    const resultMeta = document.getElementById("sql-result-meta");
    const resultWrap = document.getElementById("sql-result-table");

    statusBadge.textContent = "执行中…";
    errBanner.classList.add("is-hidden");

    const includeExplain = document.getElementById("toggle-sql-explain").checked;
    const res = await apiJson("/api/sql/execute", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sql: sql, include_explain: includeExplain }),
    });

    if (!res.ok || !res.data.ok) {
      const code = (res.data && res.data.error_code) || "SQL_BLOCKED";
      const message = (res.data && (res.data.message || res.data.detail)) || "查询被只读安全护栏拦截。";
      statusBadge.textContent = "护栏拦截 · " + code;
      errBanner.replaceChildren(
        el("span", { className: "sql-alert-code", textContent: code }),
        el("span", { textContent: message })
      );
      errBanner.classList.remove("is-hidden");
      explainCard.classList.add("is-hidden");
      resultMeta.textContent = "未执行（安全拦截）";
      resultWrap.replaceChildren(el("div", { className: "chart-empty", textContent: "写操作/非法语句已被多层 SQL 护栏拦截。" }));
      return;
    }

    const data = res.data;
    statusBadge.textContent = "成功 · " + data.row_count + " 行 · " + fmtNumber(data.latency_ms, 2) + " ms";

    // Render EXPLAIN QUERY PLAN
    const plan = data.explain_plan || [];
    if (includeExplain && plan.length > 0) {
      let indexHits = 0;
      const planRows = plan.map(function (step) {
        const detail = typeof step === "string" ? step : step.detail || JSON.stringify(step);
        const upper = detail.toUpperCase();
        let badgeCls = "explain-badge--info";
        let badgeTxt = "PLAN";
        if (upper.includes("USING INDEX") || upper.includes("USING COVERING INDEX") || upper.includes("SEARCH")) {
          badgeCls = "explain-badge--index";
          badgeTxt = "INDEX / SEARCH";
          indexHits += 1;
        } else if (upper.includes("SCAN")) {
          badgeCls = "explain-badge--scan";
          badgeTxt = "SCAN";
        }
        return el("div", { className: "explain-row" }, [
          el("span", { className: "explain-badge " + badgeCls, textContent: badgeTxt }),
          el("span", { textContent: detail }),
        ]);
      });
      document.getElementById("sql-explain-summary").textContent =
        plan.length + " 步执行计划 · " + indexHits + " 处索引/定位命中";
      explainList.replaceChildren.apply(explainList, planRows);
      explainCard.classList.remove("is-hidden");
    } else {
      explainCard.classList.add("is-hidden");
    }

    // Render Result Table
    const cols = data.columns || [];
    const rows = data.rows || [];
    resultMeta.textContent =
      rows.length + " 行" + (data.truncated ? "（已按沙箱上限 200 行截断）" : "") + " · " + fmtNumber(data.latency_ms, 2) + " ms";

    if (rows.length === 0) {
      resultWrap.replaceChildren(el("div", { className: "chart-empty", textContent: "查询执行成功，返回 0 行。" }));
      return;
    }

    const numericCols = {};
    cols.forEach(function (c) {
      numericCols[c] = rows.some(function (row) {
        return typeof row[c] === "number";
      });
    });

    const thead = el(
      "thead",
      null,
      el(
        "tr",
        null,
        cols.map(function (c) {
          return el("th", { className: numericCols[c] ? "num-cell" : "", textContent: c });
        })
      )
    );
    const tbody = el(
      "tbody",
      null,
      rows.map(function (row) {
        return el(
          "tr",
          null,
          cols.map(function (c) {
            const val = row[c];
            const isNum = numericCols[c] || typeof val === "number";
            return el("td", {
              className: isNum ? "num-cell" : "",
              textContent: val === null || val === undefined ? "NULL" : String(val),
            });
          })
        );
      })
    );
    resultWrap.replaceChildren(el("table", { className: "data-table" }, [thead, tbody]));
  }

  /* =========================================================================
   * Event Binding & Bootstrap
   * ========================================================================= */
  function initStaticWidgets() {
    // Top view tabs
    document.querySelectorAll(".nav-tab").forEach(function (btn) {
      btn.addEventListener("click", function () {
        switchView(btn.dataset.view);
      });
    });

    // Date presets
    document.querySelectorAll(".preset-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        if (!state.metadata) return;
        const found = state.metadata.presets.find(function (p) {
          return p.id === btn.dataset.preset;
        });
        if (!found) return;
        state.filters.preset = found.id;
        state.filters.date_start = found.date_start;
        state.filters.date_end = found.date_end;
        syncSlicerControlsFromState();
        refreshDashboard();
      });
    });

    // Slicer inputs
    document.getElementById("filter-date-start").addEventListener("change", function (e) {
      state.filters.preset = "";
      state.filters.date_start = e.target.value;
      syncSlicerControlsFromState();
      refreshDashboard();
    });
    document.getElementById("filter-date-end").addEventListener("change", function (e) {
      state.filters.preset = "";
      state.filters.date_end = e.target.value;
      syncSlicerControlsFromState();
      refreshDashboard();
    });
    document.getElementById("filter-factory").addEventListener("change", function (e) {
      state.filters.factory_id = e.target.value;
      populateLineSelect(state.filters.factory_id);
      syncSlicerControlsFromState();
      refreshDashboard();
    });
    document.getElementById("filter-line").addEventListener("change", function (e) {
      state.filters.line_id = e.target.value;
      syncSlicerControlsFromState();
      refreshDashboard();
    });
    document.getElementById("filter-shift").addEventListener("change", function (e) {
      state.filters.shift_code = e.target.value;
      syncSlicerControlsFromState();
      refreshDashboard();
    });
    document.getElementById("filter-product").addEventListener("change", function (e) {
      state.filters.product_id = e.target.value;
      syncSlicerControlsFromState();
      refreshDashboard();
    });
    document.getElementById("toggle-include-planned").addEventListener("change", function (e) {
      state.filters.include_planned = e.target.checked;
      refreshDashboard();
    });

    // Reset Filters
    document.getElementById("btn-reset-filters").addEventListener("click", function () {
      if (!state.metadata) return;
      const def = state.metadata.presets.find(function (p) {
        return p.id === state.metadata.default_preset;
      });
      state.filters.preset = def ? def.id : "30d";
      state.filters.date_start = def ? def.date_start : state.metadata.date_range.min_date;
      state.filters.date_end = def ? def.date_end : state.metadata.date_range.max_date;
      state.filters.factory_id = "";
      state.filters.line_id = "";
      state.filters.shift_code = "";
      state.filters.product_id = "";
      state.filters.reason_code = "";
      state.filters.include_planned = false;
      syncSlicerControlsFromState();
      refreshDashboard();
      showToast("已重置全部切片器与交叉筛选");
    });

    // CSV Export
    document.getElementById("btn-export-csv").addEventListener("click", function () {
      const q = buildFilterQuery({ reason_code: state.filters.reason_code, limit: 500 });
      window.location.href = "/api/bi/export.csv?" + q;
      showToast("正在导出当前筛选明细 CSV（已启用防公式注入转义）");
    });

    // Drill-down subtabs
    document.querySelectorAll(".drilldown-card .subtab").forEach(function (btn) {
      btn.addEventListener("click", function () {
        setDrillTab(btn.dataset.drill);
      });
    });

    // All "View SQL" buttons
    document.querySelectorAll("[data-sql-id]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        openSqlDrawer(btn.dataset.sqlId);
      });
    });

    // Drawer controls
    document.getElementById("btn-close-sql-drawer").addEventListener("click", closeSqlDrawer);
    document.getElementById("sql-drawer-backdrop").addEventListener("click", closeSqlDrawer);
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") closeSqlDrawer();
    });
    document.getElementById("btn-drawer-copy").addEventListener("click", function () {
      if (!state.currentSqlDrawer) return;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(state.currentSqlDrawer.sql || "").then(function () {
          showToast("SQL 源码已复制到剪贴板");
        });
      } else {
        showToast("已选中 SQL 源码，可手动复制");
      }
    });
    document.getElementById("btn-drawer-open-sandbox").addEventListener("click", function () {
      if (!state.currentSqlDrawer) return;
      const executableSql = bindDrawerSqlForSandbox(state.currentSqlDrawer.sql);
      closeSqlDrawer();
      switchView("sql");
      document.getElementById("sql-editor").value = executableSql;
      executeSandboxSql();
    });

    // Agent preset prompt chips
    const presetContainer = document.getElementById("agent-preset-chips");
    AGENT_DEMO_PROMPTS.forEach(function (item) {
      presetContainer.appendChild(
        el("button", {
          type: "button",
          className: "prompt-chip" + (item.danger ? " prompt-chip--danger" : ""),
          textContent: item.label,
          onClick: function () {
            document.getElementById("agent-input").value = item.question;
            submitAgentQuestion(item.question);
          },
        })
      );
    });

    // Welcome bubble in Agent chat
    document.getElementById("agent-messages").replaceChildren(
      el("div", { className: "msg-bubble msg-bubble--agent" }, [
        el("div", {
          className: "msg-summary",
          textContent:
            "欢迎使用 FactoryOps 多工具排障 Agent。点击上方任意演示问题，或在左侧输入产线/设备排障问题，右侧将实时展示多步 Tool Trace 与 [SQL#]/[SOP#] 依据卡片。",
        }),
        el("div", {
          className: "msg-disclaimer",
          textContent: "提示：可从「运营分析看板」底部异常表一键点击「让 Agent 诊断此异常」自动带入筛选上下文。",
        }),
      ])
    );

    // Agent inspector default placeholder
    document.getElementById("inspector-panel-trace").replaceChildren(
      el("div", {
        className: "chart-empty",
        textContent: "发送提问后，这里将按时间线展示每一步工具调用的思考、入参、SQL 预览表以及 [SQL#] / [SOP#] 证据卡片。",
      })
    );

    // Agent form submit & shortcuts
    document.getElementById("agent-form").addEventListener("submit", function (e) {
      e.preventDefault();
      submitAgentQuestion(document.getElementById("agent-input").value);
    });
    document.getElementById("agent-input").addEventListener("keydown", function (e) {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        submitAgentQuestion(e.target.value);
      }
    });
    document.getElementById("btn-sync-context").addEventListener("click", function () {
      state.agentContextFilters = null;
      syncContextDisplay();
      showToast("已同步当前看板切片条件");
    });
    document.getElementById("btn-clear-context").addEventListener("click", function () {
      state.agentContextFilters = {};
      syncContextDisplay();
      showToast("已清除 Agent 筛选约束，采用全厂视角");
    });
    document.querySelectorAll(".agent-inspector-card .subtab").forEach(function (btn) {
      btn.addEventListener("click", function () {
        setInspectorTab(btn.dataset.inspector);
      });
    });

    // SQL Sandbox templates & actions (populated immediately with fallback, synced from /api/sql/schema)
    renderSqlTemplateButtons(SQL_TEMPLATES);
    document.getElementById("sql-editor").value = SQL_TEMPLATES[0].sql;

    document.getElementById("btn-sql-run").addEventListener("click", executeSandboxSql);
    document.getElementById("btn-sql-demo-delete").addEventListener("click", function () {
      document.getElementById("sql-editor").value = "DELETE FROM fact_downtime_events WHERE event_id = 'DT-00001';";
      executeSandboxSql();
    });
    document.getElementById("btn-sql-clear").addEventListener("click", function () {
      document.getElementById("sql-editor").value = "";
      document.getElementById("sql-error-banner").classList.add("is-hidden");
      document.getElementById("sql-explain-card").classList.add("is-hidden");
      document.getElementById("sql-status-badge").textContent = "已清空";
    });
    document.getElementById("sql-editor").addEventListener("keydown", function (e) {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
        e.preventDefault();
        executeSandboxSql();
      }
    });
  }

  async function bootstrap() {
    initStaticWidgets();

    const [healthRes, filtersRes] = await Promise.all([apiJson("/health"), apiJson("/api/bi/filters")]);

    if (healthRes.ok) {
      const h = healthRes.data;
      if (h.disclaimer) {
        document.getElementById("sim-banner-text").textContent = h.disclaimer;
      }
      if (h.database && h.database.date_start && h.database.date_end) {
        document.getElementById("header-date-range").textContent =
          h.database.date_start + " ~ " + h.database.date_end;
      }
      document.getElementById("header-engine-badge").textContent = h.llm_enabled
        ? "LLM + Offline Fallback"
        : "Offline ReAct (Zero-Key)";
    }

    if (filtersRes.ok) {
      const meta = filtersRes.data;
      state.metadata = meta;

      // Populate factory slicer
      const facSel = document.getElementById("filter-factory");
      const facOpts = [el("option", { value: "", textContent: "全部工厂 (" + meta.factories.length + ")" })];
      meta.factories.forEach(function (f) {
        facOpts.push(el("option", { value: f.factory_id, textContent: f.factory_id + " · " + f.factory_name }));
      });
      facSel.replaceChildren.apply(facSel, facOpts);

      // Populate product slicer
      const prodSel = document.getElementById("filter-product");
      const prodOpts = [el("option", { value: "", textContent: "全部产品 (" + meta.products.length + ")" })];
      meta.products.forEach(function (p) {
        prodOpts.push(el("option", { value: p.product_id, textContent: p.product_id + " · " + p.product_name }));
      });
      prodSel.replaceChildren.apply(prodSel, prodOpts);

      // Set default date window (30d)
      const defPreset = meta.presets.find(function (p) {
        return p.id === meta.default_preset;
      });
      state.filters.preset = defPreset ? defPreset.id : "30d";
      state.filters.date_start = defPreset ? defPreset.date_start : meta.date_range.min_date;
      state.filters.date_end = defPreset ? defPreset.date_end : meta.date_range.max_date;

      // Bound custom date inputs to available dataset range
      ["filter-date-start", "filter-date-end"].forEach(function (id) {
        const inp = document.getElementById(id);
        inp.min = meta.date_range.min_date;
        inp.max = meta.date_range.max_date;
      });

      syncSlicerControlsFromState();
      await refreshDashboard();
    } else {
      showToast("初始化数据失败，请检查后端服务状态。");
    }
  }

  document.addEventListener("DOMContentLoaded", bootstrap);
})();
