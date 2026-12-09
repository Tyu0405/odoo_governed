"use strict";

(function () {
  // ---------- state ----------
  var CSRF = "";
  var OVERVIEW = null;
  var AUDIT = { decision: "", rows: [], counts: {}, total: 0 };
  var KEYS = { scope: "active", items: [] };
  var CREDS = { items: [] };
  var EGRESS = null;
  var POLICY = null;

  // ---------- helpers ----------
  function $(id) { return document.getElementById(id); }

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }

  function toast(msg, isErr) {
    var t = el("div", "toast" + (isErr ? " err" : ""), msg);
    $("toast-region").appendChild(t);
    setTimeout(function () { t.remove(); }, 4200);
  }

  function fmtTs(ts) {
    if (!ts) return "—";
    var d = new Date(ts);
    if (isNaN(d.getTime())) return String(ts);
    return d.toISOString().replace("T", " ").slice(0, 19) + "Z";
  }

  function pillFor(decision) {
    var cls = "pill-neutral";
    if (decision === "ALLOW") cls = "pill-positive";
    else if (decision === "DENY") cls = "pill-warning";
    else if (decision === "KILL_SWITCH_BLOCKED") cls = "pill-negative";
    return el("span", "pill " + cls, decision);
  }

  function api(path, opts) {
    opts = opts || {};
    var headers = { "content-type": "application/json" };
    if (opts.method && opts.method !== "GET") headers["x-ogov-csrf"] = CSRF;
    return fetch(path, {
      method: opts.method || "GET",
      credentials: "same-origin",
      headers: headers,
      body: opts.body ? JSON.stringify(opts.body) : undefined,
    }).then(function (resp) {
      if (resp.status === 401) {
        window.location.assign("/admin/login");
        throw { handled: true };
      }
      if (resp.status === 429) throw { status: 429, message: "Rate limited — thu lai sau." };
      var ctype = resp.headers.get("content-type") || "";
      if (ctype.indexOf("application/json") !== 0) {
        return resp.blob().then(function (b) {
          return { blob: b, filename: filenameFrom(resp), manifest: resp.headers.get("x-export-manifest") };
        });
      }
      return resp.json().then(function (j) {
        if (!resp.ok || j.ok === false) {
          var msg = (j.error && j.error.message) || ("HTTP " + resp.status);
          var code = (j.error && j.error.code) || "";
          throw { status: resp.status, code: code, message: msg };
        }
        return j;
      });
    });
  }

  function filenameFrom(resp) {
    var cd = resp.headers.get("content-disposition") || "";
    var m = cd.match(/filename="?([^";]+)"?/);
    return m ? m[1] : "export.bin";
  }

  function downloadBlob(blob, filename) {
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 5000);
  }

  // ---------- modal ----------
  function openModal(build) {
    var backdrop = $("modal-backdrop");
    var box = $("modal-box");
    box.innerHTML = "";
    build(box);
    backdrop.classList.add("is-open");
    var first = box.querySelector("input,select,textarea,button");
    if (first) first.focus();
    return box;
  }

  function closeModal() {
    $("modal-backdrop").classList.remove("is-open");
    $("modal-box").innerHTML = "";
  }

  function modalActions(box, onCancel) {
    var row = el("div", "modal-actions");
    var cancel = el("button", "btn", "Cancel");
    cancel.type = "button";
    cancel.addEventListener("click", function () { closeModal(); if (onCancel) onCancel(); });
    row.appendChild(cancel);
    box.appendChild(row);
    return row;
  }

  function askReason(opts) {
    // opts: {title, sub, warn, presets[], confirmLabel, danger}
    return new Promise(function (resolve) {
      var done = false;
      function finish(v) { if (!done) { done = true; closeModal(); resolve(v); } }
      openModal(function (box) {
        box.appendChild(el("h2", null, opts.title));
        box.setAttribute("aria-label", opts.title);
        box.appendChild(el("p", "modal-sub", opts.sub || ""));
        if (opts.warn) box.appendChild(el("div", "alert-warn", opts.warn));
        var fld = el("div", "field");
        fld.appendChild(el("label", "field-label", "Reason (required, written to audit log)"));
        var input = el("input", "input");
        input.id = "reason-input";
        input.placeholder = "vd. incident INC-1234 — block writes while investigating";
        fld.appendChild(input);
        if (opts.presets && opts.presets.length) {
          var pr = el("div", "preset-row");
          opts.presets.forEach(function (p) {
            var b = el("button", "preset", p);
            b.type = "button";
            b.addEventListener("click", function () { input.value = p; input.focus(); });
            pr.appendChild(b);
          });
          fld.appendChild(pr);
        }
        box.appendChild(fld);
        var actions = modalActions(box, function () { finish(null); });
        var ok = el("button", "btn " + (opts.danger ? "btn-danger-solid" : "btn-primary"), opts.confirmLabel || "Confirm");
        ok.type = "button";
        ok.addEventListener("click", function () {
          var v = input.value.trim();
          if (v.length < 5) { input.focus(); toast("Reason toi thieu 5 ky tu", true); return; }
          finish(v);
        });
        actions.appendChild(ok);
        input.addEventListener("keydown", function (e) { if (e.key === "Enter") ok.click(); });
      });
      function onEsc(e) { if (e.key === "Escape") { document.removeEventListener("keydown", onEsc); finish(null); } }
      document.addEventListener("keydown", onEsc);
    });
  }

  // ---------- drawer ----------
  function openDrawer() {
    $("drawer").classList.add("is-open");
    $("drawer").setAttribute("aria-hidden", "false");
    $("drawer-overlay").classList.add("is-open");
  }
  function closeDrawer() {
    $("drawer").classList.remove("is-open");
    $("drawer").setAttribute("aria-hidden", "true");
    $("drawer-overlay").classList.remove("is-open");
  }

  function showAuditDetail(row) {
    $("drawer-trace").textContent = row.trace_id || "—";
    var pills = $("drawer-pills");
    pills.innerHTML = "";
    pills.appendChild(pillFor(row.policy_decision || "—"));
    pills.appendChild(el("span", "pill pill-neutral", row.tool_tier || "—"));
    pills.appendChild(el("span", "pill pill-neutral", row.status || "—"));
    var body = $("drawer-body");
    body.innerHTML = "";
    var dl = el("dl");
    [
      ["Timestamp (UTC)", fmtTs(row.timestamp_utc)],
      ["Env", row.env],
      ["Caller", (row.caller_id || "—") + " (" + (row.caller_role || "—") + ")"],
      ["Tool", row.tool_name],
      ["Decision", row.policy_decision],
      ["Deny reason", row.deny_reason],
      ["Status", row.status],
      ["Error code", row.error_code],
      ["Odoo model", row.odoo_model],
      ["Odoo record", row.odoo_record_id],
      ["Egress provider", row.egress_provider],
      ["Latency", row.latency_ms != null ? row.latency_ms + " ms" : "—"],
      ["Input sha256", row.input_sha256],
    ].forEach(function (kv) {
      dl.appendChild(el("dt", null, kv[0]));
      dl.appendChild(el("dd", null, kv[1] == null || kv[1] === "" ? "—" : kv[1]));
    });
    body.appendChild(dl);
    body.appendChild(el("h3", "sub-title", "sanitized_args"));
    body.appendChild(el("div", "raised-box", JSON.stringify(row.sanitized_args || {}, null, 2)));
    openDrawer();
  }

  // ---------- navigation ----------
  var SCREENS = ["overview", "audit", "keys", "egress"];
  function switchScreen(name) {
    SCREENS.forEach(function (s) {
      var active = s === name;
      $("screen-" + s).classList.toggle("is-active", active);
      var nav = $("nav-" + s);
      nav.classList.toggle("is-active", active);
      nav.setAttribute("aria-selected", active ? "true" : "false");
    });
    closeNavDrawer();
    if (name === "audit") loadAudit();
    if (name === "keys") { loadKeys(); loadCredentials(); }
    if (name === "egress") loadEgress();
  }

  function initNav() {
    SCREENS.forEach(function (s) {
      $("nav-" + s).addEventListener("click", function () { switchScreen(s); });
    });
    $("menu-btn").addEventListener("click", function () {
      var sb = $("sidebar");
      var open = !sb.classList.contains("is-open");
      sb.classList.toggle("is-open", open);
      $("nav-overlay").classList.toggle("is-open", open);
      $("menu-btn").setAttribute("aria-expanded", open ? "true" : "false");
    });
    $("nav-overlay").addEventListener("click", closeNavDrawer);
    $("logout-btn").addEventListener("click", function () {
      api("/admin/api/logout", { method: "POST" })
        .catch(function () {})
        .then(function () { window.location.assign("/admin/login"); });
    });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") { closeDrawer(); closeNavDrawer(); }
    });
    $("drawer-close").addEventListener("click", closeDrawer);
    $("drawer-overlay").addEventListener("click", closeDrawer);
  }

  function closeNavDrawer() {
    $("sidebar").classList.remove("is-open");
    $("nav-overlay").classList.remove("is-open");
    $("menu-btn").setAttribute("aria-expanded", "false");
  }

  // ---------- chrome (env pill / conns / ks pill) ----------
  function renderChrome(d) {
    var env = $("env-pill");
    env.className = "env-pill " + (d.env === "prod" ? "env-prod" : "env-sandbox");
    env.textContent = "";
    env.appendChild(document.createTextNode(d.env === "prod" ? "PRODUCTION" : d.env.toUpperCase()));
    if (d.prod_lock) {
      var lock = el("span", "env-lock", "LOCKED");
      env.appendChild(document.createTextNode(" "));
      env.appendChild(lock);
    }

    setConn("conn-odoo", d.checks.odoo, d.checks.odoo ? "connected" : "unreachable");
    setConn("conn-db", d.checks.db, d.checks.db ? "connected" : "unreachable");
    var orc = d.checks.openrouter || "";
    $("conn-or-label").textContent = "OpenRouter ZDR: " + orc;
    $("conn-or").className = "conn " + (orc.indexOf("blocked") === 0 ? "conn-warn" : "conn-ok");

    var active = d.kill_switch.active || [];
    var pill = $("ks-pill");
    pill.className = "ks-pill";
    if (active.indexOf("FULL_SHUTDOWN") >= 0) {
      pill.classList.add("ks-down");
      $("ks-pill-label").textContent = "FULL SHUTDOWN";
    } else if (active.indexOf("GLOBAL_READ_ONLY") >= 0) {
      pill.classList.add("ks-warn");
      $("ks-pill-label").textContent = "Gate: READ-ONLY";
    } else if (active.length) {
      pill.classList.add("ks-warn");
      $("ks-pill-label").textContent = "Gate: " + active.length + " flag(s)";
    } else {
      $("ks-pill-label").textContent = "Gate: Normal";
    }
    $("nav-ks-dot").hidden = active.length === 0;
    pill.onclick = function () { switchScreen("overview"); };

    $("session-fp").textContent = "key_sha256: " + (d.admin_key_fp || "—");
    $("healthz-note").textContent = "/healthz: " + (d.handshake_ok ? "ok" : "degraded");
  }

  function setConn(id, ok, label) {
    var c = $(id);
    c.className = "conn " + (ok ? "conn-ok" : "conn-bad");
    var lbl = c.querySelector(".conn-label");
    if (lbl && id !== "conn-or") lbl.textContent = lbl.textContent.split(" ·")[0];
    c.title = label;
  }

  // ---------- Overview ----------
  function renderOverview(d) {
    OVERVIEW = d;
    renderChrome(d);

    $("overview-lede").textContent =
      "env=" + d.env + (d.prod_lock ? " · PROD_LOCK" : "") +
      " · expected db: " + (d.expected_odoo_db || "—");

    $("hs-value").textContent = d.handshake_ok ? "Verified" : "Degraded";
    $("hs-sub").textContent = "env=" + d.env + " matches expected";
    $("ck-odoo").textContent = d.checks.odoo ? "Connected" : "Unreachable";
    $("ck-odoo-sub").textContent = d.checks.odoo ? "handshake ok" : "check adapter";
    $("ck-db").textContent = d.checks.db ? "Connected" : "Down";
    var orState = (d.checks.openrouter || "").indexOf("blocked") === 0 ? "Blocked (local_only)" : "ZDR ready";
    $("ck-egress").textContent = orState;
    $("ck-egress-sub").textContent = "policy + extractor live below";

    var s = d.stats_24h;
    setKpi("kpi-total", s.total);
    setKpi("kpi-allow", s.allow);
    $("kpi-allow-pct").textContent = s.total ? Math.round((s.allow / s.total) * 100) + "% of calls" : "";
    setKpi("kpi-deny", s.deny);
    setKpi("kpi-ksb", s.kill_switch_blocked);
    var cnt = $("nav-audit-count");
    if (s.deny + s.kill_switch_blocked > 0) {
      cnt.hidden = false;
      cnt.textContent = String(s.deny + s.kill_switch_blocked);
    } else cnt.hidden = true;

    renderKillSwitch(d);
    renderTools(d);
    renderChart(d.hourly_series || []);
    renderRecentBlocks(d.recent_blocked || []);
    renderResetSlot(d);
  }

  function setKpi(id, v) {
    var n = $(id);
    n.textContent = String(v);
    n.classList.toggle("zero", v === 0);
  }

  function flagMap(d) {
    var m = {};
    (d.kill_switch.flags || []).forEach(function (f) { m[f.flag_key] = f; });
    return m;
  }

  function ksLevelRow(opts) {
    // {name, desc, meta, on, toggleFn}
    var head = el("div", "ks-level-head");
    head.appendChild(el("span", "ks-name", opts.name));
    var sp = el("span", "spacer"); sp.style.marginLeft = "auto";
    head.appendChild(sp);
    var t = el("button", "toggle");
    t.type = "button";
    t.setAttribute("role", "switch");
    t.setAttribute("aria-checked", opts.on ? "true" : "false");
    t.setAttribute("aria-label", opts.name);
    t.addEventListener("click", function () { opts.toggleFn(!opts.on); });
    head.appendChild(t);
    var wrap = el("div");
    wrap.appendChild(head);
    wrap.appendChild(el("p", "ks-desc", opts.desc));
    if (opts.meta) wrap.appendChild(el("div", "ks-meta", opts.meta));
    return wrap;
  }

  function renderKillSwitch(d) {
    var flags = flagMap(d);
    var l1 = flags["GLOBAL_READ_ONLY"] || {};
    var l3 = flags["FULL_SHUTDOWN"] || {};

    var l1box = $("ks-l1");
    l1box.innerHTML = "";
    l1box.appendChild(ksLevelRow({
      name: "L1 · GLOBAL_READ_ONLY",
      desc: "Block moi tool Tier-1 (draft write). Tier-0 read van chay binh thuong.",
      meta: l1.is_enabled ? "ON · " + (l1.reason || "") + " · by " + (l1.updated_by || "—") + " · " + fmtTs(l1.updated_at) : "OFF",
      on: !!l1.is_enabled,
      toggleFn: function (on) { ksToggle("GLOBAL_READ_ONLY", on); },
    }));

    var l3box = $("ks-l3");
    l3box.innerHTML = "";
    l3box.appendChild(ksLevelRow({
      name: "L3 · FULL_SHUTDOWN",
      desc: "Chan TOAN BO tool (ca Tier-0). Chi /healthz va Admin Console con song. Dung khi su co nghiem trong.",
      meta: l3.is_enabled ? "ON · " + (l3.reason || "") + " · by " + (l3.updated_by || "—") + " · " + fmtTs(l3.updated_at) : "OFF",
      on: !!l3.is_enabled,
      toggleFn: function (on) { ksToggle("FULL_SHUTDOWN", on, true); },
    }));
  }

  function renderTools(d) {
    var l2box = $("ks-l2");
    l2box.innerHTML = "";
    l2box.appendChild(el("div", "ks-level-head"))
      .appendChild(el("span", "ks-name", "L2 · TOOL_DISABLE per tool"));
    l2box.appendChild(el("p", "ks-desc",
      "Chan rieng tung tool ngay lap tuc (vd. chan odoo.draft_create khi nghi leak write)."));

    var filter = el("input", "input tool-filter");
    filter.type = "search";
    filter.placeholder = "Filter tools…";
    filter.setAttribute("aria-label", "Filter tools");
    l2box.appendChild(filter);

    var groups = el("div", "tool-groups");
    l2box.appendChild(groups);

    function paint() {
      groups.innerHTML = "";
      var q = (filter.value || "").toLowerCase();
      var tiers = { tier0_read: [], tier1_draft: [] };
      d.tools.forEach(function (t) {
        if (q && t.name.toLowerCase().indexOf(q) < 0) return;
        (tiers[t.tier] || tiers.tier0_read).push(t);
      });
      [["tier0_read", "Tier 0 — read-only"], ["tier1_draft", "Tier 1 — draft write"]].forEach(function (g) {
        var list = tiers[g[0]];
        if (!list.length) return;
        var box = el("div", "tool-group");
        var gh = el("div", "tool-group-head");
        gh.appendChild(document.createTextNode(g[1]));
        var off = list.filter(function (t) { return t.disabled; }).length;
        if (off) gh.appendChild(el("span", "cnt", off + " disabled"));
        box.appendChild(gh);
        list.forEach(function (t) {
          var row = el("div", "tool-row" + (t.disabled ? " off" : ""));
          row.appendChild(el("span", "tool-name", t.name));
          var sp = el("span", "spacer"); sp.style.marginLeft = "auto";
          row.appendChild(sp);
          if (t.disabled) row.appendChild(el("span", "pill pill-negative", "DISABLED"));
          var tg = el("button", "toggle");
          tg.type = "button";
          tg.setAttribute("role", "switch");
          tg.setAttribute("aria-checked", t.disabled ? "true" : "false");
          tg.setAttribute("aria-label", "Disable " + t.name);
          tg.addEventListener("click", function () {
            toolToggle(t.name, !t.disabled);
          });
          row.appendChild(tg);
          box.appendChild(row);
        });
        groups.appendChild(box);
      });
      if (!groups.children.length) groups.appendChild(el("div", "empty-note", "No tool matches filter."));
    }
    filter.addEventListener("input", paint);
    paint();
  }

  function ksToggle(flagKey, on, isL3) {
    askReason({
      title: (on ? "Enable " : "Disable ") + flagKey,
      sub: "Flag " + flagKey + " se " + (on ? "bat" : "tat") + " cho env hien tai. Ap dung <= 5s.",
      warn: isL3 && on ? "FULL_SHUTDOWN chan toan bo tool call. Chi Admin Console con hoat dong." : null,
      danger: isL3 && on,
      confirmLabel: on ? "Enable" : "Disable",
      presets: on ? ["INCIDENT - dang dieu tra", "MAINTENANCE - bao tri dinh ky", "SECURITY - nghi ngo ro ri du lieu"]
                  : ["RESOLVED - su co da xu ly", "Maintenance complete"],
    }).then(function (reason) {
      if (reason == null) return;
      api("/admin/api/killswitch", {
        method: "POST",
        body: { flag_key: flagKey, is_enabled: on, reason: reason },
      }).then(function () {
        toast(flagKey + " -> " + (on ? "ON" : "OFF"));
        return loadOverview();
      }).catch(function (e) { toast(e.message || "Loi killswitch", true); });
    });
  }

  function toolToggle(toolName, disable) {
    ksToggle("TOOL_DISABLE:" + toolName, disable);
  }

  function renderChart(series) {
    var svg = $("chart-slot").querySelector("svg");
    while (svg.firstChild) svg.removeChild(svg.firstChild);
    var NS = "http://www.w3.org/2000/svg";
    var W = 340, H = 160, padB = 18, padT = 8;
    var now = new Date();
    now.setMinutes(0, 0, 0);
    var buckets = {};
    series.forEach(function (b) {
      var key = String(b.hour).slice(0, 13);
      buckets[key] = b;
    });
    var data = [];
    for (var i = 23; i >= 0; i--) {
      var t = new Date(now.getTime() - i * 3600 * 1000);
      var k = t.toISOString().slice(0, 13);
      var b = buckets[k] || { allow: 0, blocked: 0 };
      data.push({ hour: t, allow: b.allow, blocked: b.blocked });
    }
    var max = 1;
    data.forEach(function (d) { max = Math.max(max, d.allow + d.blocked); });
    var bw = (W - 8) / 24;
    data.forEach(function (d, i) {
      var x = 4 + i * bw;
      var aH = Math.round(((H - padB - padT) * d.allow) / max);
      var bH = Math.round(((H - padB - padT) * d.blocked) / max);
      var r1 = document.createElementNS(NS, "rect");
      r1.setAttribute("x", x); r1.setAttribute("width", bw - 3);
      r1.setAttribute("y", H - padB - aH); r1.setAttribute("height", aH);
      r1.setAttribute("fill", "#1b6c80"); r1.setAttribute("rx", "2");
      svg.appendChild(r1);
      var r2 = document.createElementNS(NS, "rect");
      r2.setAttribute("x", x); r2.setAttribute("width", bw - 3);
      r2.setAttribute("y", H - padB - aH - bH); r2.setAttribute("height", bH);
      r2.setAttribute("fill", "#c4242a"); r2.setAttribute("rx", "2");
      svg.appendChild(r2);
      if (i % 6 === 0) {
        var tx = document.createElementNS(NS, "text");
        tx.setAttribute("x", x); tx.setAttribute("y", H - 4);
        tx.setAttribute("font-size", "9"); tx.setAttribute("fill", "#646b73");
        tx.textContent = ("0" + d.hour.getUTCHours()).slice(-2) + ":00";
        svg.appendChild(tx);
      }
    });
    var zero = document.createElementNS(NS, "line");
    zero.setAttribute("x1", 0); zero.setAttribute("x2", W);
    zero.setAttribute("y1", H - padB); zero.setAttribute("y2", H - padB);
    zero.setAttribute("stroke", "#e4e8ec");
    svg.appendChild(zero);
  }

  function renderRecentBlocks(rows) {
    var box = $("recent-blocks");
    box.innerHTML = "";
    if (!rows.length) {
      box.appendChild(el("div", "empty-note", "Khong co event bi chan trong 24h."));
      return;
    }
    rows.forEach(function (r) {
      var b = el("button", "block-row");
      b.type = "button";
      b.appendChild(pillFor(r.policy_decision));
      b.appendChild(el("span", null, r.tool_name || "—"));
      var sp = el("span"); sp.style.marginLeft = "auto";
      sp.className = "tid";
      sp.textContent = fmtTs(r.timestamp_utc).slice(11);
      b.appendChild(sp);
      b.addEventListener("click", function () { showAuditDetail(r); });
      box.appendChild(b);
    });
  }

  function renderResetSlot(d) {
    var slot = $("reset-slot");
    slot.innerHTML = "";
    if (d.env === "sandbox" && !d.prod_lock) {
      var b = el("button", "btn btn-danger", "Reset Sandbox");
      b.type = "button";
      b.addEventListener("click", function () {
        askReason({
          title: "Reset demo sandbox?",
          sub: "Chay lai demo reset: xoa du lieu demo va seed lai. Chi cho phep khi APP_ENV=sandbox.",
          warn: "Thao tac nay xoa du lieu demo hien tai tren Odoo sandbox.",
          danger: true,
          confirmLabel: "Reset",
          presets: ["DEMO_RESET - chuan bi demo moi"],
        }).then(function (reason) {
          if (reason == null) return;
          api("/admin/api/sandbox/reset", { method: "POST", body: { reason: reason } })
            .then(function () { toast("Sandbox da reset"); return loadOverview(); })
            .catch(function (e) { toast(e.message || "Reset that bai", true); });
        });
      });
      slot.appendChild(b);
    }
  }

  function loadOverview() {
    return api("/admin/api/overview").then(function (j) {
      renderOverview(j.data);
    }).catch(function (e) {
      if (!e.handled) toast(e.message || "Khong tai duoc overview", true);
    });
  }

  // ---------- Audit ----------
  function auditQuery() {
    var p = new URLSearchParams();
    var h = $("audit-range").value;
    var to = new Date();
    var from = new Date(to.getTime() - parseInt(h, 10) * 3600 * 1000);
    p.set("from", from.toISOString());
    p.set("to", to.toISOString());
    if (AUDIT.decision) p.set("decision", AUDIT.decision);
    var q = $("audit-q").value.trim();
    if (q) p.set("q", q);
    var role = $("audit-role").value;
    if (role) p.set("caller_role", role);
    var tool = $("audit-tool").value;
    if (tool) p.set("tool_name", tool);
    p.set("limit", "200");
    return p.toString();
  }

  function loadAudit() {
    var tbody = $("audit-tbody");
    tbody.innerHTML = "";
    for (var i = 0; i < 4; i++) tbody.appendChild(el("tr", "skel-row"));
    api("/admin/api/audit-logs?" + auditQuery()).then(function (j) {
      AUDIT.rows = j.data.rows || [];
      AUDIT.counts = j.data.counts || {};
      AUDIT.total = j.data.total || 0;
      paintAuditTable();
      paintAuditCounts();
    }).catch(function (e) {
      if (!e.handled) toast(e.message || "Khong tai duoc audit log", true);
      tbody.innerHTML = "";
    });
  }

  function paintAuditCounts() {
    var c = AUDIT.counts;
    $("cnt-all").textContent = "(" + AUDIT.total + ")";
    $("cnt-allow").textContent = "(" + (c.ALLOW || 0) + ")";
    $("cnt-deny").textContent = "(" + (c.DENY || 0) + ")";
    $("cnt-ksb").textContent = "(" + (c.KILL_SWITCH_BLOCKED || 0) + ")";
    $("audit-count").textContent = AUDIT.rows.length + " / " + AUDIT.total + " events";
  }

  function paintAuditTable() {
    var tbody = $("audit-tbody");
    tbody.innerHTML = "";
    $("audit-empty").hidden = AUDIT.rows.length > 0;
    AUDIT.rows.forEach(function (r) {
      var tr = el("tr");
      tr.tabIndex = 0;
      var tdTs = el("td", "num", fmtTs(r.timestamp_utc));
      tr.appendChild(tdTs);
      var tdTid = el("td");
      tdTid.appendChild(el("span", "mono", (r.trace_id || "").slice(0, 12)));
      var copy = el("button", "copy-btn", "copy");
      copy.type = "button";
      copy.addEventListener("click", function (e) {
        e.stopPropagation();
        if (navigator.clipboard) navigator.clipboard.writeText(r.trace_id || "");
        toast("trace_id copied");
      });
      tdTid.appendChild(copy);
      tr.appendChild(tdTid);
      var tdCaller = el("td");
      tdCaller.appendChild(el("div", null, r.caller_id || "—"));
      tdCaller.appendChild(el("div", "cell-sub", r.caller_role || ""));
      tr.appendChild(tdCaller);
      var tdTool = el("td");
      tdTool.appendChild(el("div", "mono", r.tool_name || "—"));
      tdTool.appendChild(el("div", "cell-sub", r.tool_tier || ""));
      tr.appendChild(tdTool);
      var tdDec = el("td");
      tdDec.appendChild(pillFor(r.policy_decision || "—"));
      tr.appendChild(tdDec);
      var tdOut = el("td");
      tdOut.appendChild(el("div", null, r.status || "—"));
      tdOut.appendChild(el("div", "cell-sub", r.odoo_model || r.deny_reason || ""));
      tr.appendChild(tdOut);
      tr.appendChild(el("td", "num-r", r.latency_ms != null ? r.latency_ms + " ms" : "—"));
      tr.addEventListener("click", function () {
        tbody.querySelectorAll("tr").forEach(function (x) { x.classList.remove("is-selected"); });
        tr.classList.add("is-selected");
        showAuditDetail(r);
      });
      tr.addEventListener("keydown", function (e) { if (e.key === "Enter") showAuditDetail(r); });
      tbody.appendChild(tr);
    });
  }

  function initAudit() {
    $("audit-tabs").addEventListener("click", function (e) {
      var t = e.target.closest(".tab");
      if (!t) return;
      $("audit-tabs").querySelectorAll(".tab").forEach(function (x) {
        x.setAttribute("aria-selected", x === t ? "true" : "false");
      });
      AUDIT.decision = t.dataset.decision;
      loadAudit();
    });
    var deb;
    function onFilter() {
      clearTimeout(deb);
      deb = setTimeout(loadAudit, 250);
      var dirty = $("audit-q").value || $("audit-role").value || $("audit-tool").value;
      $("audit-reset").hidden = !dirty;
    }
    $("audit-q").addEventListener("input", onFilter);
    $("audit-role").addEventListener("change", onFilter);
    $("audit-tool").addEventListener("change", onFilter);
    $("audit-range").addEventListener("change", onFilter);
    $("audit-reset").addEventListener("click", function () {
      $("audit-q").value = "";
      $("audit-role").value = "";
      $("audit-tool").value = "";
      $("audit-range").value = "24";
      $("audit-reset").hidden = true;
      loadAudit();
    });
    $("export-btn").addEventListener("click", function () {
      openModal(function (box) {
        box.appendChild(el("h2", null, "Export audit archive"));
        box.appendChild(el("p", "modal-sub", "JSONL.gz + manifest sha256 — cold archive 90 ngay."));
        var f1 = el("div", "field");
        f1.appendChild(el("label", "field-label", "From (UTC ISO)"));
        var fromIn = el("input", "input mono");
        fromIn.value = new Date(Date.now() - 24 * 3600 * 1000).toISOString().slice(0, 19) + "Z";
        f1.appendChild(fromIn);
        box.appendChild(f1);
        var f2 = el("div", "field");
        f2.appendChild(el("label", "field-label", "To (UTC ISO)"));
        var toIn = el("input", "input mono");
        toIn.value = new Date().toISOString().slice(0, 19) + "Z";
        f2.appendChild(toIn);
        box.appendChild(f2);
        var actions = modalActions(box);
        var ok = el("button", "btn btn-primary", "Export");
        ok.type = "button";
        ok.addEventListener("click", function () {
          ok.disabled = true;
          api("/admin/api/audit-logs/export", {
            method: "POST",
            body: { from: fromIn.value, to: toIn.value },
          }).then(function (res) {
            downloadBlob(res.blob, res.filename);
            var rows = "?";
            try { rows = JSON.parse(res.manifest || "{}").row_count; } catch (_) {}
            toast("Exported " + rows + " rows");
            closeModal();
          }).catch(function (e) {
            ok.disabled = false;
            toast(e.message || "Export failed", true);
          });
        });
        actions.appendChild(ok);
      });
    });
  }

  // ---------- Keys ----------
  function loadKeys() {
    var tbody = $("keys-tbody");
    tbody.innerHTML = "";
    tbody.appendChild(el("tr", "skel-row"));
    api("/admin/api/keys").then(function (j) {
      KEYS.items = j.data.keys || [];
      paintKeys();
    }).catch(function (e) {
      if (!e.handled) toast(e.message || "Khong tai duoc keys", true);
      tbody.innerHTML = "";
    });
  }

  function paintKeys() {
    var tbody = $("keys-tbody");
    tbody.innerHTML = "";
    var q = ($("keys-q").value || "").toLowerCase();
    var list = KEYS.items.filter(function (k) {
      var status = k.is_active && !k.is_expired ? "active" : "revoked";
      if (KEYS.scope === "active" && status !== "active") return false;
      if (KEYS.scope === "revoked" && status === "active") return false;
      if (q && (k.caller_id || "").toLowerCase().indexOf(q) < 0 &&
          (k.caller_role || "").toLowerCase().indexOf(q) < 0) return false;
      return true;
    });
    $("keys-count").textContent = list.length + " / " + KEYS.items.length + " keys";
    $("keys-empty").hidden = list.length > 0;
    list.forEach(function (k) {
      var tr = el("tr");
      var status = !k.is_active ? "REVOKED" : k.is_expired ? "EXPIRED" : "ACTIVE";
      tr.appendChild(el("td", null, k.caller_id));
      tr.appendChild(el("td", null, k.caller_role));
      tr.appendChild(el("td", "mono", "ogk_…" + (k.key_sha256_prefix || "")));
      tr.appendChild(el("td", "num", fmtTs(k.created_at)));
      tr.appendChild(el("td", "num", k.expires_at ? fmtTs(k.expires_at) : "never"));
      var tdS = el("td");
      tdS.appendChild(el("span",
        "pill " + (status === "ACTIVE" ? "pill-positive" : status === "EXPIRED" ? "pill-warning" : "pill-negative"),
        status));
      tr.appendChild(tdS);
      var tdA = el("td");
      if (status === "ACTIVE") {
        var rb = el("button", "btn-link", "Revoke");
        rb.type = "button";
        rb.addEventListener("click", function (e) {
          e.stopPropagation();
          revokeKey(k);
        });
        tdA.appendChild(rb);
      }
      tr.appendChild(tdA);
      tbody.appendChild(tr);
    });
  }

  function revokeKey(k) {
    askReason({
      title: "Revoke key for " + k.caller_id + "?",
      sub: "Key ogk_…" + (k.key_sha256_prefix || "") + " se bi vo hieu ngay. Khong the hoan tac.",
      danger: true,
      confirmLabel: "Revoke",
      presets: ["ROTATE - xoay key dinh ky", "LEAK - nghi ngo lo key", "OFFBOARD - nguoi dung roi team"],
    }).then(function (reason) {
      if (reason == null) return;
      api("/admin/api/keys/" + k.key_id + "/revoke", { method: "POST", body: { reason: reason } })
        .then(function () { toast("Key revoked"); loadKeys(); })
        .catch(function (e) { toast(e.message || "Revoke failed", true); });
    });
  }

  function createKeyModal() {
    var roles = POLICY && POLICY.roles ? Object.keys(POLICY.roles) : ["admin", "finance", "sales", "auditor"];
    openModal(function (box) {
      box.appendChild(el("h2", null, "Create scoped API key"));
      box.appendChild(el("p", "modal-sub", "Plaintext key hien DUNG 1 LAN sau khi tao. Chi hash duoc luu."));
      var f1 = el("div", "field");
      f1.appendChild(el("label", "field-label", "Caller ID (slug, vd. cursor-sales-hn)"));
      var cid = el("input", "input mono");
      cid.placeholder = "cursor-sales-hn";
      f1.appendChild(cid);
      box.appendChild(f1);
      var f2 = el("div", "field");
      f2.appendChild(el("label", "field-label", "Caller role"));
      var roleSel = el("select", "select");
      roles.forEach(function (r) { roleSel.appendChild(el("option", null, r)).value = r; });
      f2.appendChild(roleSel);
      box.appendChild(f2);
      var f3 = el("div", "field");
      f3.appendChild(el("label", "field-label", "Expiry"));
      var expSel = el("select", "select");
      [["", "Never (not recommended)"], ["30", "30 days"], ["90", "90 days"], ["365", "365 days"]]
        .forEach(function (o) {
          var op = el("option", null, o[1]);
          op.value = o[0];
          expSel.appendChild(op);
        });
      expSel.value = "90";
      f3.appendChild(expSel);
      box.appendChild(f3);

      var preview = el("div", "raised-box", "Chon role de xem quyen…");
      box.appendChild(el("h3", "sub-title", "Policy preview (live)"));
      box.appendChild(preview);

      function paintPreview() {
        var role = roleSel.value;
        var p = POLICY && POLICY.roles ? POLICY.roles[role] : null;
        if (!p) { preview.textContent = "role " + role + ": khong co policy (se bi chan moi tool)"; return; }
        preview.textContent =
          "ALLOW tools:\n  " + (p.allow.join("\n  ") || "(none)") +
          "\nDENY tools:\n  " + (p.deny.join("\n  ") || "(none)") +
          "\nfield_redactions: " + JSON.stringify(p.field_redactions || {});
      }
      roleSel.addEventListener("change", paintPreview);
      paintPreview();

      var actions = modalActions(box);
      var ok = el("button", "btn btn-primary", "Create key");
      ok.type = "button";
      ok.addEventListener("click", function () {
        var body = { caller_id: cid.value.trim(), caller_role: roleSel.value };
        if (expSel.value) {
          body.expires_at = new Date(Date.now() + parseInt(expSel.value, 10) * 86400 * 1000).toISOString();
        }
        ok.disabled = true;
        api("/admin/api/keys", { method: "POST", body: body })
          .then(function (j) { showCreatedKey(j.data); })
          .catch(function (e) {
            ok.disabled = false;
            toast(e.message || "Create failed", true);
          });
      });
      actions.appendChild(ok);
    });
  }

  function showCreatedKey(k) {
    openModal(function (box) {
      box.appendChild(el("h2", null, "Key created — copy now"));
      box.appendChild(el("div", "alert-warn",
        "Day la LAN DUY NHAT plaintext key duoc hien thi. He thong chi luu SHA-256 hash."));
      var dl = el("dl");
      [["Caller", k.caller_id + " (" + k.caller_role + ")"],
       ["Expires", k.expires_at ? fmtTs(k.expires_at) : "never"],
       ["Key sha256", (k.key_sha256 || "").slice(0, 24) + "…"]].forEach(function (kv) {
        dl.appendChild(el("dt", null, kv[0]));
        dl.appendChild(el("dd", null, kv[1]));
      });
      box.appendChild(dl);
      var row = el("div", "key-reveal");
      var inp = el("input", "input");
      inp.readOnly = true;
      inp.value = k.plaintext_key || "";
      inp.setAttribute("aria-label", "Plaintext API key");
      row.appendChild(inp);
      var copyBtn = el("button", "btn", "Copy");
      copyBtn.type = "button";
      copyBtn.addEventListener("click", function () {
        inp.select();
        if (navigator.clipboard) navigator.clipboard.writeText(inp.value);
        toast("Key copied");
      });
      row.appendChild(copyBtn);
      box.appendChild(row);
      var chk = el("div", "check-row");
      chk.style.marginTop = "12px";
      var cb = el("input");
      cb.type = "checkbox";
      cb.id = "saved-key";
      var lbl = el("label", null, "Toi da luu key nay vao noi an toan");
      lbl.setAttribute("for", "saved-key");
      chk.appendChild(cb);
      chk.appendChild(lbl);
      box.appendChild(chk);
      var actions = el("div", "modal-actions");
      var done = el("button", "btn btn-primary", "Done");
      done.type = "button";
      done.disabled = true;
      cb.addEventListener("change", function () { done.disabled = !cb.checked; });
      done.addEventListener("click", function () { closeModal(); loadKeys(); });
      actions.appendChild(done);
      box.appendChild(actions);
    });
  }

  function initKeys() {
    $("keys-tabs").addEventListener("click", function (e) {
      var t = e.target.closest(".tab");
      if (!t) return;
      $("keys-tabs").querySelectorAll(".tab").forEach(function (x) {
        x.setAttribute("aria-selected", x === t ? "true" : "false");
      });
      KEYS.scope = t.dataset.scope;
      paintKeys();
    });
    $("keys-q").addEventListener("input", paintKeys);
    $("create-key-btn").addEventListener("click", createKeyModal);
    initCredentials();
  }

  // ---------- User Odoo Credentials (pf_*) ----------
  function loadCredentials() {
    var tbody = $("creds-tbody");
    tbody.innerHTML = "";
    tbody.appendChild(el("tr", "skel-row"));
    api("/admin/api/credentials").then(function (j) {
      CREDS.items = j.data.credentials || [];
      paintCredentials();
    }).catch(function (e) {
      if (!e.handled) toast(e.message || "Khong tai duoc credentials", true);
      tbody.innerHTML = "";
      $("creds-note").textContent = "Credential store unavailable: " + (e.message || "");
    });
  }

  function paintCredentials() {
    var tbody = $("creds-tbody");
    tbody.innerHTML = "";
    $("creds-empty").hidden = CREDS.items.length > 0;
    var note = $("creds-note");
    note.innerHTML = "";
    note.appendChild(el("div", "kv")).appendChild(el("span", "k",
      CREDS.items.length + " credential(s) — key luu gcm1.*, khong bao gio hien lai plaintext"));
    CREDS.items.forEach(function (c) {
      var tr = el("tr");
      var kid = el("td");
      kid.appendChild(el("span", "mono", (c.scoped_key_id || "").slice(0, 8) + "…"));
      tr.appendChild(kid);
      tr.appendChild(el("td", null, c.odoo_login));
      tr.appendChild(el("td", "num-r", String(c.odoo_uid)));
      tr.appendChild(el("td", "mono", c.api_key_masked || "—"));
      tr.appendChild(el("td", "num", fmtTs(c.expires_at)));
      var tdS = el("td");
      tdS.appendChild(el("span",
        "pill " + (c.is_expired ? "pill-warning" : "pill-positive"),
        c.is_expired ? "EXPIRED" : "ACTIVE"));
      tr.appendChild(tdS);
      var tdA = el("td");
      var rb = el("button", "btn-link", "Revoke");
      rb.type = "button";
      rb.addEventListener("click", function () { revokeCredential(c); });
      tdA.appendChild(rb);
      tr.appendChild(tdA);
      tbody.appendChild(tr);
    });
  }

  function revokeCredential(c) {
    askReason({
      title: "Revoke Odoo credential?",
      sub: "Scoped key " + (c.scoped_key_id || "").slice(0, 8) + "… (" + c.odoo_login +
        ") se mat quyen pf_* ngay lap tuc. Gan lai bat cu luc nao.",
      danger: true,
      confirmLabel: "Revoke",
      presets: ["OFFBOARD - nguoi dung roi team", "LEAK - nghi ngo lo key", "ROTATE - xoay key dinh ky"],
    }).then(function (reason) {
      if (reason == null) return;
      api("/admin/api/credentials/" + c.scoped_key_id + "/revoke", {
        method: "POST",
        body: { reason: reason },
      }).then(function () { toast("Credential revoked"); loadCredentials(); })
        .catch(function (e) { toast(e.message || "Revoke failed", true); });
    });
  }

  function attachCredentialModal() {
    var activeKeys = KEYS.items.filter(function (k) { return k.is_active && !k.is_expired; });
    openModal(function (box) {
      box.appendChild(el("h2", null, "Attach Odoo credential"));
      box.appendChild(el("p", "modal-sub",
        "API key Odoo (Preferences > Security) duoc ma hoa AES-256-GCM, write-only. " +
        "Moi loi goi pf_* se verify uid that khop odoo_uid."));
      var f1 = el("div", "field");
      f1.appendChild(el("label", "field-label", "Scoped key (chi key dang active)"));
      var keySel = el("select", "select");
      activeKeys.forEach(function (k) {
        var o = el("option", null, k.caller_id + " (" + k.caller_role + ") ogk_…" + k.key_sha256_prefix);
        o.value = k.key_id;
        keySel.appendChild(o);
      });
      f1.appendChild(keySel);
      box.appendChild(f1);
      var f2 = el("div", "field");
      f2.appendChild(el("label", "field-label", "Odoo login (email user)"));
      var loginIn = el("input", "input mono");
      loginIn.placeholder = "user@example.com";
      f2.appendChild(loginIn);
      box.appendChild(f2);
      var f3 = el("div", "field");
      f3.appendChild(el("label", "field-label", "Odoo UID (integer)"));
      var uidIn = el("input", "input mono");
      uidIn.placeholder = "42";
      f3.appendChild(uidIn);
      box.appendChild(f3);
      var f4 = el("div", "field");
      f4.appendChild(el("label", "field-label", "Odoo API key (write-only)"));
      var keyIn = el("input", "input input-pw");
      keyIn.type = "password";
      keyIn.setAttribute("autocomplete", "new-password");
      keyIn.setAttribute("spellcheck", "false");
      keyIn.placeholder = "API key tu Preferences > Security";
      f4.appendChild(keyIn);
      box.appendChild(f4);
      var f5 = el("div", "field");
      f5.appendChild(el("label", "field-label", "Credential expiry (BAT BUOC - key khong han bi tu choi)"));
      var expSel = el("select", "select");
      [["30", "30 days"], ["90", "90 days"], ["180", "180 days"], ["365", "365 days"]]
        .forEach(function (o) {
          var op = el("option", null, o[1]);
          op.value = o[0];
          expSel.appendChild(op);
        });
      expSel.value = "90";
      f5.appendChild(expSel);
      box.appendChild(f5);
      if (!activeKeys.length) {
        box.appendChild(el("div", "alert-warn",
          "Khong co scoped key active nao — tao key o muc tren truoc."));
      }
      var actions = modalActions(box);
      var ok = el("button", "btn btn-primary", "Attach");
      ok.type = "button";
      ok.disabled = !activeKeys.length;
      ok.addEventListener("click", function () {
        var uid = parseInt(uidIn.value.trim(), 10);
        if (!loginIn.value.trim() || !uid || uid <= 0 || !keyIn.value.trim()) {
          toast("Nhap day du login / uid > 0 / api key", true);
          return;
        }
        ok.disabled = true;
        api("/admin/api/credentials", {
          method: "PUT",
          body: {
            scoped_key_id: keySel.value,
            odoo_login: loginIn.value.trim(),
            odoo_uid: uid,
            odoo_api_key: keyIn.value.trim(),
            expires_at: new Date(Date.now() + parseInt(expSel.value, 10) * 86400 * 1000).toISOString(),
          },
        }).then(function () {
          closeModal();
          toast("Credential attached (encrypted)");
          loadCredentials();
        }).catch(function (e) {
          ok.disabled = false;
          toast(e.message || "Attach failed", true);
        });
      });
      actions.appendChild(ok);
    });
  }

  function initCredentials() {
    $("attach-cred-btn").addEventListener("click", attachCredentialModal);
  }

  // ---------- Egress ----------
  function loadEgress() {
    api("/admin/api/egress-config").then(function (j) {
      EGRESS = j.data;
      paintEgress();
    }).catch(function (e) {
      if (!e.handled) toast(e.message || "Khong tai duoc egress config", true);
    });
  }

  function paintEgress() {
    var c = EGRESS;
    var isLocal = c.data_egress_policy === "local_only";
    $("pol-local").checked = isLocal;
    $("pol-zdr").checked = !isLocal;
    $("rc-local").classList.toggle("is-on", isLocal);
    $("rc-zdr").classList.toggle("is-on", !isLocal);
    $("local-only-note").hidden = !isLocal;

    var sb = $("egress-summary");
    sb.innerHTML = "";
    [["Effective policy", c.data_egress_policy],
     ["Extract model", c.extractor_model || "—"],
     ["ZDR", "provider.zdr=true · data_collection=deny"],
     ["Source", c.updated_by === "env" ? "env vars" : "admin console"],
     ["Updated", fmtTs(c.updated_at)]].forEach(function (kv) {
      var row = el("div", "kv");
      row.appendChild(el("span", "k", kv[0]));
      row.appendChild(el("span", null, kv[1] == null ? "—" : kv[1]));
      sb.appendChild(row);
    });

    var sel = $("model-select");
    var known = false;
    for (var i = 0; i < sel.options.length; i++) {
      if (sel.options[i].value === c.extractor_model) { known = true; break; }
    }
    if (known) { sel.value = c.extractor_model; $("model-custom").hidden = true; }
    else if (c.extractor_model) { sel.value = "__custom__"; $("model-custom").hidden = false; $("model-custom").value = c.extractor_model; }

    $("or-key-masked").textContent = c.openrouter_key_masked || "not set";
    $("or-key-storage").textContent = c.master_key_set
      ? "AES-256-GCM via ADMIN_MASTER_KEY"
      : "ADMIN_MASTER_KEY NOT SET — write rejected (fail-closed)";
    $("or-key-updated").textContent = fmtTs(c.openrouter_key_updated_at);
    $("zdr-result").textContent = "";
    $("zdr-result").className = "zdr-result";
  }

  function currentModel() {
    var sel = $("model-select");
    return sel.value === "__custom__" ? $("model-custom").value.trim() : sel.value;
  }

  function saveEgress(extra) {
    var body = {
      data_egress_policy: $("pol-zdr").checked ? "cloud_zdr" : "local_only",
      extractor_model: currentModel() || (EGRESS && EGRESS.extractor_model) || "",
    };
    if (extra) Object.assign(body, extra);
    return api("/admin/api/egress-config", { method: "PUT", body: body })
      .then(function (j) { EGRESS = j.data; paintEgress(); return j; });
  }

  function initEgress() {
    ["pol-local", "pol-zdr"].forEach(function (id) {
      $(id).addEventListener("change", function () {
        $("rc-local").classList.toggle("is-on", $("pol-local").checked);
        $("rc-zdr").classList.toggle("is-on", $("pol-zdr").checked);
      });
    });
    $("model-select").addEventListener("change", function () {
      $("model-custom").hidden = $("model-select").value !== "__custom__";
    });
    $("save-policy-btn").addEventListener("click", function () {
      saveEgress()
        .then(function () { toast("Egress policy saved"); return loadOverview(); })
        .catch(function (e) { toast(e.message || "Save failed", true); });
    });
    $("save-key-btn").addEventListener("click", function () {
      var key = $("or-key-input").value.trim();
      if (!key) { toast("Nhap key moi truoc", true); return; }
      saveEgress({ openrouter_api_key: key })
        .then(function () {
          $("or-key-input").value = "";
          toast("Key saved (encrypted)");
        })
        .catch(function (e) { toast(e.message || "Save failed", true); });
    });
    $("test-zdr-btn").addEventListener("click", function () {
      var out = $("zdr-result");
      out.className = "zdr-result";
      out.textContent = "Testing ZDR connection…";
      api("/admin/api/egress-config/test-zdr", { method: "POST", body: {} })
        .then(function (j) {
          var r = j.data;
          if (r.ok) {
            out.classList.add("ok");
            out.textContent = "ZDR OK · " + r.model + " · " + (r.latency_ms != null ? r.latency_ms + " ms" : "") +
              " · provider.zdr=true, data_collection=deny";
          } else {
            out.classList.add("err");
            out.textContent = "ZDR failed: " + (r.error || "unknown");
          }
        })
        .catch(function (e) {
          out.classList.add("err");
          out.textContent = "ZDR failed: " + (e.message || "error");
        });
    });
  }

  // ---------- audit tool filter options ----------
  function fillToolFilter() {
    if (!OVERVIEW) return;
    var sel = $("audit-tool");
    if (sel.options.length > 1) return;
    (OVERVIEW.tools || []).forEach(function (t) {
      var o = el("option", null, t.name);
      o.value = t.name;
      sel.appendChild(o);
    });
  }

  // ---------- boot ----------
  function boot() {
    initNav();
    initAudit();
    initKeys();
    initEgress();
    api("/admin/api/session").then(function (j) {
      CSRF = j.csrf;
      $("session-fp").textContent = "key_sha256: " + (j.key_fp || "—");
      return Promise.all([loadOverview(), api("/admin/api/policy")]);
    }).then(function (res) {
      if (res && res[1]) POLICY = res[1].data;
      fillToolFilter();
    }).catch(function (e) {
      if (!e.handled) toast(e.message || "Init failed", true);
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
