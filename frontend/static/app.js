"use strict";
(() => {
  const EMBEDDED = window.parent !== window;
  const root = document.getElementById("root");
  const params = new URLSearchParams(location.search);
  const store = { get: k => { try { return sessionStorage.getItem(k); } catch { return null; } },
                  set: (k, v) => { try { v === null ? sessionStorage.removeItem(k) : sessionStorage.setItem(k, v); } catch { /* storage blocked */ } } };
  let session = store.get("session"), settings = {}, me = null, view = null, pollId = 0;
  let lang = params.get("lang") || store.get("lang") || (navigator.language || "en").slice(0, 2);
  if (!TEXTS[lang]) lang = "en";
  document.documentElement.lang = lang;
  const t = (key, values = {}) => TEXTS[lang][key].replace(/\{(\w+)\}/g, (_, k) => values[k]);

  // Elements are built with textContent only: data can never become HTML.
  function h(tag, props = {}, ...children) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v === undefined || v === null || v === false) continue;
      if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else if (k in el && !["list", "form"].includes(k)) el[k] = v;
      else el.setAttribute(k, v === true ? "" : v);
    }
    el.append(...children.flat().filter(c => c !== null && c !== undefined && c !== false));
    return el;
  }
  const show = (...nodes) => root.replaceChildren(...nodes);
  const message = text => show(h("div", { className: "center" }, h("p", { className: "muted" }, text)));

  class ApiError extends Error { constructor(text, status) { super(text); this.status = status; } }
  async function api(path, body, method) {
    let response;
    try {
      response = await fetch("/api" + path, {
        method: method || (body ? "POST" : "GET"),
        headers: { ...(body && { "Content-Type": "application/json" }), ...(session && { Authorization: "Bearer " + session }) },
        body: body && JSON.stringify(body),
      });
    } catch { throw new ApiError(t("failed"), 0); }
    const data = await response.json().catch(() => ({}));
    if (response.status === 401 && me) endSession();
    if (!response.ok) throw new ApiError(typeof data.detail === "string" ? data.detail : t("failed"), response.status);
    return data;
  }

  // ---- session
  function endSession() {
    session = null; me = null; pollId++; store.set("session", null);
    if (EMBEDDED) {
      message(t("expired"));
      // The platform may answer with {type: "nl2sql:platform-token", token}
      for (const origin of settings.platform_origins || []) window.parent.postMessage({ type: "nl2sql:session-expired" }, origin);
    } else start();
  }
  async function open(path, body) {
    message(t("preparing"));
    session = (await api(path, body)).session_token;
    store.set("session", session);
    await enter();
  }
  async function enter() {
    me = await api("/me");
    if (me.portal && !me.database) return go("setup");
    if (me.portal && !me.organization_id) return go("admin");
    const wanted = params.get("view");
    go(wanted === "ask" && me.can_ask ? "ask" : "dashboards");
  }
  window.addEventListener("message", e => {
    if (e.data?.type === "nl2sql:platform-token" && settings.platform_origins?.includes(e.origin))
      open("/session", { platform_token: e.data.token }).catch(err => message(err.message));
  });
  async function start() {
    const token = new URLSearchParams(location.hash.slice(1)).get("platform_token");
    if (token) history.replaceState(null, "", location.pathname + location.search);
    try {
      settings = await api("/settings");
      if (token) { session = null; return await open("/session", { platform_token: token }); }
      if (session) return await enter();
    } catch (e) {
      session = null; store.set("session", null);
      if (e.status !== 401 || token) return message(e.message);
    }
    if (settings.needs_admin && !EMBEDDED) return firstAdminPage();
    settings.local_login && !EMBEDDED ? loginPage() : message(t(EMBEDDED ? "expired" : "noAccess"));
  }
  function firstAdminPage() {
    const f = { code: h("input", { required: true, autocomplete: "off" }), full_name: h("input", { autocomplete: "name" }),
      username: h("input", { required: true, minLength: 3, autocomplete: "username" }), password: h("input", { type: "password", required: true, minLength: 10, autocomplete: "new-password" }) };
    const error = h("p", { className: "error", hidden: true, role: "alert" }), button = h("button", { className: "primary" }, t("createAdmin"));
    const form = h("form", { className: "panel login", onsubmit: async e => {
      e.preventDefault(); error.hidden = true; button.disabled = true;
      try {
        session = (await api("/setup/admin", Object.fromEntries(Object.entries(f).map(([k, i]) => [k, i.value])))).session_token;
        store.set("session", session); settings.needs_admin = false; await enter();
      } catch (err) { error.textContent = err.message; error.hidden = false; button.disabled = false; }
    } }, h("h1", {}, t("welcome")), h("p", { className: "muted" }, t("firstAdmin")), h("label", {}, t("setupCode"), f.code, h("span", {}, t("setupCodeHelp"))),
      h("label", {}, t("fullName"), f.full_name), h("label", {}, t("username"), f.username), h("label", {}, t("password") + " (10+)", f.password), error, button);
    show(h("div", { className: "center" }, form)); f.code.focus();
  }
  function loginPage() {
    const user = h("input", { autocomplete: "username", required: true });
    const password = h("input", { type: "password", autocomplete: "current-password", required: true });
    const error = h("p", { className: "error", hidden: true, role: "alert" });
    const button = h("button", { className: "primary" }, t("signIn"));
    show(h("div", { className: "center" }, h("form", { className: "panel login", onsubmit: async e => {
      e.preventDefault(); error.hidden = true; button.disabled = true;
      const form = root.firstChild;
      try { await open("/login", { username: user.value, password: password.value }); }
      catch (err) { show(form); error.textContent = err.message; error.hidden = false; button.disabled = false; password.focus(); }
    } }, h("h1", {}, "Analytics"), h("label", {}, t("username"), user), h("label", {}, t("password"), password), error, button)));
    user.focus();
  }

  // ---- layout
  function go(name) {
    view = name; pollId++;
    const tab = (key, label) => h("button", { "aria-current": view === key ? "page" : null, onclick: () => go(key) }, label);
    const main = h("main");
    const org = me.portal && me.database ? orgSwitcher() : h("span", { className: "org" }, me.organization || t("portalAdmin"));
    show(h("header", { className: "top" }, org,
      h("nav", {}, (me.organization_id || !me.portal) && tab("dashboards", t("dashboards")), me.can_ask && tab("ask", t("ask")), me.admin && (me.database || !me.portal) && tab("admin", t("admin"))),
      h("div", { className: "row who small" }, h("span", { className: "muted" }, me.name),
        h("button", { onclick: () => { lang = lang === "fr" ? "en" : "fr"; store.set("lang", lang); document.documentElement.lang = lang; go(view); },
          "aria-label": lang === "fr" ? "Switch to English" : "Passer en français" }, lang === "fr" ? "EN" : "FR"),
        !EMBEDDED && h("button", { onclick: endSession }, t("signOut")))), main);
    ({ dashboards: dashboardsPage, ask: askPage, admin: adminPage, setup: setupPage })[name](main)
      .catch(e => me && main.replaceChildren(h("p", { className: "error" }, e.message)));
  }

  function orgSwitcher() {
    const select = h("select", { className: "org", "aria-label": t("chooseOrg") }, h("option", { value: "" }, me.organization || t("chooseOrg") + "…"));
    api("/admin/organizations").then(orgs => {
      select.replaceChildren(!me.organization_id ? h("option", { value: "" }, t("chooseOrg") + "…") : "", ...orgs.map(o => h("option", { value: o.id }, o.name)));
      select.value = me.organization_id || "";
    }).catch(() => {});
    select.addEventListener("change", async () => {
      if (!select.value) return;
      const token = session, back = view;
      try { message(t("preparing")); session = (await api("/view", { organization_id: select.value })).session_token; store.set("session", session); me = await api("/me"); go(back === "ask" ? "ask" : "dashboards"); }
      catch (e) { session = token; go("admin"); alert(e.message); }
    });
    return select;
  }

  // ---- embedded Superset dashboard
  async function embed(box, dashboardId) {
    const wait = h("div", { className: "wait" }, t("loading")), mount = h("div", { style: "height:100%" });
    box.replaceChildren(mount, wait);
    const access = () => api(`/dashboards/${dashboardId}/access`, {});
    try {
      let first = await access();
      await supersetEmbeddedSdk.embedDashboard({
        id: first.embedded_uuid, supersetDomain: first.superset_url, mountPoint: mount,
        fetchGuestToken: async () => { const token = (first || await access()).token; first = null; return token; },
        dashboardUiConfig: { hideTitle: true, hideTab: true, hideChartControls: true, filters: { visible: false, expanded: false } },
      });
      wait.remove();
    } catch (e) { wait.replaceChildren(h("p", { className: "error" }, e.message || t("failed"))); }
  }

  // ---- dashboards
  async function dashboardsPage(main, saved = false) {
    if (!me.organization_id) return main.replaceChildren(h("p", { className: "muted" }, t("detachedHelp")));
    main.replaceChildren(h("p", { className: "muted" }, t("loading")));
    const list = await api("/dashboards");
    if (!list.length) return main.replaceChildren(h("p", { className: "muted" }, t("noDashboards")));
    const tabs = h("div", { className: "tabs", role: "tablist" }), info = h("p", { className: "muted" }), box = h("div", { className: "frame full" });
    const manage = h("section", { className: "panel stack", hidden: true });
    async function showManage() {
      const charts = await api("/saved-charts"), error = h("p", { className: "error", hidden: true, role: "alert" });
      const remove = (path, ask) => async e => {
        if (!confirm(ask)) return;
        const button = e.currentTarget; button.disabled = true;
        try { await api(path, undefined, "DELETE"); await dashboardsPage(main, true); }
        catch (err) { error.textContent = err.message; error.hidden = false; button.disabled = false; }
      };
      const mine = list.find(d => d.kind === "saved");
      manage.replaceChildren(h("div", { className: "row" }, h("h2", { style: "margin-right:auto" }, t("mine")),
        h("button", { className: "danger", onclick: remove(`/dashboards/${mine.id}`, t("confirmDeleteAll")) }, t("deleteAll"))),
        ...charts.map(c => h("div", { className: "row" }, h("span", { style: "margin-right:auto" }, c.title),
          h("button", { className: "danger", "aria-label": `${t("remove")} ${c.title}`, onclick: remove(`/questions/${c.question_id}/save`, t("confirmDelete2", { name: c.title })) }, t("remove")))), error);
      manage.hidden = false;
    }
    const open = d => {
      manage.hidden = true;
      if (d.kind === "saved") showManage().catch(() => {});
      [...tabs.children].forEach(b => b.setAttribute("aria-selected", b.value === String(d.id)));
      info.textContent = d.description; info.hidden = !d.description; embed(box, d.id);
    };
    tabs.append(...list.map(d => h("button", { role: "tab", value: String(d.id), onclick: () => open(d) }, d.kind === "saved" ? t("mine") : d.title)));
    main.replaceChildren(h("div", { className: "stack" }, tabs, info, manage, box));
    open((saved && list.find(d => d.kind === "saved")) || list.find(d => String(d.id) === params.get("dashboard")) || list[0]);
  }

  // ---- questions
  const number = v => typeof v === "number" ? v.toLocaleString(lang, { maximumFractionDigits: 2 }) : String(v);
  const words = s => s.replace(/_/g, " ");
  function cell(value, column) {
    if (value === null || value === undefined) return "–";
    if (column.is_date) {
      const d = new Date(value);
      if (!isNaN(d)) return d.toLocaleDateString(lang, { timeZone: "UTC" }) + (/T(?!00:00:00)/.test(value) ? " " + d.toLocaleTimeString(lang, { timeZone: "UTC", timeStyle: "short" }) : "");
    }
    return typeof value === "object" ? JSON.stringify(value) : (column.kind === "number" && !/(^|_)id$/.test(column.name) ? number(value) : String(value));
  }
  async function askPage(main) {
    const input = h("textarea", { placeholder: t("placeholder"), maxLength: 1000, "aria-label": t("ask") });
    const button = h("button", { className: "primary" }, t("run"));
    const result = h("div", { className: "stack" }), list = h("div", { className: "history" });
    let current = null;
    async function refresh() {
      const rows = await api("/questions");
      list.replaceChildren(...(rows.length ? rows.map(q => h("button", { className: "small", "aria-current": q.id === current ? "true" : null, onclick: () => follow(q.id, q.question) }, q.question))
        : [h("p", { className: "muted small" }, t("noHistory"))]));
    }
    async function follow(id, question) {
      const mine = ++pollId; current = id; input.value = question;
      const area = answerArea(result);
      refresh().catch(() => {});
      for (let delay = 700; mine === pollId; delay = Math.min(delay + 200, 2500)) {
        const q = await api("/questions/" + id);
        if (mine !== pollId) return;
        area.update(q);
        if (q.status === "done" || q.status === "failed") return;
        await new Promise(r => setTimeout(r, delay));
      }
    }
    async function submit(e) {
      e?.preventDefault();
      if (input.value.trim().length < 3 || button.disabled) return;
      button.disabled = true;
      const question = input.value.trim();
      try { const { id } = await api("/questions", { question, language: lang }); button.disabled = false; await follow(id, question); }
      catch (err) { if (me) result.replaceChildren(h("p", { className: "error", role: "alert" }, err.message)); }
      finally { button.disabled = false; }
    }
    input.addEventListener("keydown", e => { if (e.key === "Enter" && !e.shiftKey) submit(e); });
    main.replaceChildren(h("div", { className: "ask" },
      h("div", { className: "stack" },
        h("form", { className: "panel stack", onsubmit: submit }, input,
          h("div", { className: "row suggestions" }, button, ...(me.suggestions[lang] || []).map(s => h("button", { type: "button", onclick: () => { input.value = s; input.focus(); } }, s)))), result),
      h("aside", { className: "panel stack" }, h("h2", {}, t("history")), list)));
    input.focus();
    await refresh();
  }
  function answerArea(host) {
    const steps = ["generate", "validate", "execute", "explain", "publish"];
    const top = h("div"), summary = h("div"), chart = h("div"), data = h("div");
    host.replaceChildren(top, summary, chart, data);
    let shownDashboard = null, shownData = false, shownSummary = false;
    function drawChart(q) {
      const error = h("p", { className: "error", hidden: true, role: "alert" }), box = h("div", { className: "frame answer" });
      const change = async (body, control) => {
        control.disabled = true; error.hidden = true;
        try { drawChart(await api(`/questions/${q.id}/chart`, body)); }
        catch (e) { error.textContent = e.message; error.hidden = false; control.disabled = false; }
      };
      const text = h("input", { placeholder: t("customChart"), maxLength: 300, "aria-label": t("customChart"), style: "flex:1 1 220px;width:auto" });
      const apply = h("button", {}, t("apply"));
      const save = h("button", { disabled: q.saved, onclick: async () => {
        save.disabled = true;
        try { await api(`/questions/${q.id}/save`, {}); save.textContent = "✓ " + t("saved"); }
        catch (e) { error.textContent = e.message; error.hidden = false; save.disabled = false; }
      } }, q.saved ? "✓ " + t("saved") : t("save"));
      chart.className = "panel stack";
      chart.replaceChildren(h("div", { className: "row" }, h("h2", { style: "margin-right:auto" }, q.chart.chart_name), save),
        h("div", { className: "tabs" }, ["bar", "line", "area", "pie", "big_number", "table"].map(k => {
          const b = h("button", { "aria-selected": q.chart.chart_type === k ? "true" : null, onclick: () => change({ chart_type: k }, b) }, t(k)); return b; })),
        box, h("form", { className: "row", onsubmit: e => { e.preventDefault(); if (text.value.trim()) change({ request: text.value }, apply); } }, text, apply), error);
      embed(box, q.dashboard_id);
    }
    return { update(q) {
      if (q.status === "failed") return top.replaceChildren(h("p", { className: "error", role: "alert" }, q.error));
      const at = steps.indexOf(q.step);
      if (q.status === "done") top.replaceChildren();
      else top.replaceChildren(h("div", { className: "panel stack" }, h("ol", { className: "steps" }, steps.map((s, i) =>
        h("li", { className: i < at ? "done" : i === at ? "now" : "" }, t(s)))), h("p", { className: "muted small" }, t("wait"))));
      if (q.summary && !shownSummary) {
        shownSummary = true; summary.className = "panel stack";
        const tiles = (q.indicators || []).filter(i => i.kind !== "rows");
        summary.replaceChildren(h("p", { className: "summary" }, q.summary), tiles.length ? h("div", { className: "tiles" }, tiles.map(i =>
          h("div", { className: "tile" }, h("span", { className: "small muted" }, i.kind === "value" ? words(i.column) : `${t(i.kind)} · ${words(i.column)}`),
            h("b", {}, number(i.value)), i.item !== undefined && i.item !== null && h("span", { className: "small" }, cell(i.item, { is_date: /^\d{4}-\d\d-\d\d/.test(i.item) }))))) : "");
      }
      if (q.columns && !shownData) {
        shownData = true; data.className = "panel stack";
        const num = c => c.kind === "number" ? "num" : "";
        data.replaceChildren(h("h2", {}, `${t("data")} (${number(q.row_count)} ${t("rows")})`),
          q.truncated && h("p", { className: "small muted" }, t("limited", { total: number(q.row_count) })) || "",
          q.rows.length < q.row_count ? h("p", { className: "small muted" }, t("partial", { n: q.rows.length, total: number(q.row_count) })) : "",
          q.rows.length ? h("div", { className: "scroll", tabIndex: 0 }, h("table", {}, h("thead", {}, h("tr", {}, q.columns.map(c => h("th", { className: num(c) }, words(c.name))))),
            h("tbody", {}, q.rows.map(r => h("tr", {}, q.columns.map(c => h("td", { className: num(c) }, cell(r[c.name], c)))))))) : h("p", { className: "muted" }, t("empty")),
          h("details", {}, h("summary", {}, t("sql")), h("pre", {}, q.sql)));
      }
      if (q.status === "done" && q.dashboard_id && q.dashboard_id !== shownDashboard && q.row_count) { shownDashboard = q.dashboard_id; drawChart(q); }
    } };
  }

  // ---- installation of the database
  async function setupPage(main) {
    const mine = pollId, base = "/admin/database";
    const later = ms => new Promise(r => setTimeout(r, ms));
    const failure = h("p", { className: "error", hidden: true, role: "alert" });
    const fail = e => { failure.textContent = e.message; failure.hidden = false; failure.scrollIntoView({ block: "center" }); };
    const wrap = (...nodes) => main.replaceChildren(h("div", { className: "stack setup" }, ...nodes, failure));
    const wait = (text, percent, detail) => { failure.hidden = true; wrap(h("section", { className: "panel stack" }, h("h1", {}, t("addData")), h("p", { role: "status" }, text),
      percent === null ? "" : h("progress", { max: 100, value: percent }), h("p", { className: "small muted" }, detail || ""))); };
    async function follow() {
      while (mine === pollId) {
        const s = await api(base), job = s.import;
        if (mine !== pollId) return;
        if (!job && s.active) { me = await api("/me"); return go("admin"); }
        if (!job) return start_(s);
        if (job.state === "review") return review(s);
        if (job.state === "failed") return start_(s, job.error);
        job.state === "activating" ? wait(t("activating"), null) : wait(`${t("loadingData")} · ${job.label}`, job.percent, job.step);
        await later(1200);
      }
    }
    function send(file) {
      failure.hidden = true;
      const request = new XMLHttpRequest();
      request.open("PUT", `/api${base}/file?filename=${encodeURIComponent(file.name)}`);
      request.setRequestHeader("Authorization", "Bearer " + session);
      request.setRequestHeader("Content-Type", "application/octet-stream");
      request.upload.onprogress = e => mine === pollId && wait(t("uploading", { n: Math.floor(100 * e.loaded / e.total) }), 100 * e.loaded / e.total, file.name);
      request.onerror = () => api(base).then(s => { start_(s); fail({ message: t("failed") }); });
      request.onload = () => {
        if (request.status < 300) return follow().catch(fail);
        let text = t("failed"); try { text = JSON.parse(request.responseText).detail || text; } catch { /* not JSON */ }
        api(base).then(s => { start_(s); fail({ message: text }); });
      };
      request.send(file);
    }
    function start_(s, problem) {
      const picker = h("input", { type: "file", accept: ".db,.sqlite,.sqlite3,.db3,.sql,.dump,.backup", hidden: true, onchange: () => picker.files[0] && send(picker.files[0]) });
      const zone = h("div", { className: "drop",
        ondragover: e => { e.preventDefault(); zone.classList.add("over"); }, ondragleave: () => zone.classList.remove("over"),
        ondrop: e => { e.preventDefault(); zone.classList.remove("over"); if (e.dataTransfer.files[0]) send(e.dataTransfer.files[0]); } },
        h("h2", {}, t("dropHere")), h("button", { className: "primary", onclick: () => picker.click() }, t("orChoose")), picker);
      wrap(h("section", { className: "panel stack" }, h("h1", {}, t("addData")), problem ? h("p", { className: "error", role: "alert" }, problem) : "", zone,
        h("p", { className: "small muted" }, t("accepted", { mb: s.max_mb })), h("div", { className: "row" },
          s.active ? h("button", { onclick: () => api(base + "/cancel", {}).then(() => go("admin")).catch(fail) }, t("back"))
            : h("button", { onclick: () => api(base + "/sample", {}).then(follow).catch(fail) }, t("trySample")))));
    }
    function review(s) {
      const p = s.import.proposal, notes = h("textarea", { placeholder: t("notesHelp"), value: review.notes ?? (s.import.vocabulary || []).join("\n") });
      const choices = { single: p.single, organization_name: p.single ? p.organizations[0].name : "", organization_column: p.organization_column,
        shared_tables: Object.keys(p.model.tables || {}), hidden_tables: p.model.excluded_tables, hidden_columns: p.model.excluded_columns.filter(c => !c.startsWith("*")) };
      const update = async changes => { review.notes = notes.value; try { review(await api(base + "/preview", { ...choices, ...changes })); } catch (e) { fail(e); } };
      const toggle = (list, key, on) => on ? [...new Set([...list, key])] : list.filter(x => x !== key);
      const option = (value, title, help, disabled) => h("label", { className: "choice" }, h("input", { type: "radio", name: "whose", checked: p.single === value, disabled, onchange: () => update({ single: value }) }), h("span", {}, h("b", {}, title), h("br"), help));
      const links = { column: () => t("linkColumn"), shared: () => t("linkShared"), single: () => t("linkSingle"), none: () => t("linkNone"), parent: x => t("linkParent", { table: x.through }) };
      const detail = p.single
        ? h("label", {}, t("orgName"), h("input", { value: choices.organization_name, onchange: e => update({ organization_name: e.target.value }) }))
        : h("div", { className: "stack" }, h("label", {}, t("separatedBy"), h("select", { onchange: e => update({ organization_column: e.target.value }) }, p.organization_columns.map(c => h("option", { selected: c === p.organization_column }, c)))),
            p.organization_count ? h("p", {}, t("foundOrgs", { n: p.organization_count }) + " " + p.organizations.slice(0, 8).map(o => o.name).join(", ") + (p.organization_count > 8 ? "…" : "")) : h("p", { className: "error" }, t("noOrgs")));
      const hidden = h("textarea", { value: choices.hidden_columns.join("\n"), onchange: e => update({ hidden_columns: e.target.value.split("\n").map(x => x.trim()).filter(Boolean) }) });
      failure.hidden = true;
      wrap(h("h1", {}, `${t("checkTitle")} · ${s.import.label}`),
        h("section", { className: "panel stack" }, h("h2", {}, t("whose")), option(false, t("several"), t("severalHelp"), !p.organization_columns.length), option(true, t("one"), t("oneHelp")), detail),
        h("section", { className: "panel stack" }, h("h2", {}, `${t("tables")} (${p.tables.length})`), h("div", { className: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, [t("use"), t("table_"), t("rowsCount"), t("link")].map(x => h("th", {}, x)))),
          h("tbody", {}, p.tables.map(x => h("tr", { className: x.hidden || x.link === "none" ? "muted" : "" },
            h("td", {}, h("input", { type: "checkbox", "aria-label": `${t("use")} ${x.key}`, checked: !x.hidden && x.link !== "none", disabled: x.link === "none", onchange: e => update({ hidden_tables: toggle(choices.hidden_tables, x.key, !e.target.checked) }) })),
            h("td", {}, x.key, x.hidden_columns.length ? h("div", { className: "small muted" }, t("hiddenCols", { names: x.hidden_columns.join(", ") })) : ""), h("td", {}, number(x.rows)),
            h("td", {}, links[x.link](x), x.link === "none" || choices.shared_tables.includes(x.key) ? h("label", { className: "check small" }, h("input", { type: "checkbox", checked: choices.shared_tables.includes(x.key), onchange: e => update({ shared_tables: toggle(choices.shared_tables, x.key, e.target.checked) }) }), t("shareIt")) : "")))))),
          h("details", { open: choices.hidden_columns.length > 0 }, h("summary", {}, t("hideColumns")), hidden)),
        h("section", { className: "panel stack" }, h("h2", {}, t("notesTitle")), h("label", {}, t("notesHelp"), notes)),
        s.import.notes?.length ? h("details", { className: "panel" }, h("summary", {}, `${t("remarks")} (${s.import.notes.length})`), h("ul", {}, s.import.notes.map(n => h("li", { className: "small" }, n)))) : "",
        s.active ? h("p", { className: "muted" }, t("replaceWarning")) : "",
        h("div", { className: "row" }, h("button", { className: "primary", onclick: () => api(base + "/confirm", { notes: notes.value.split("\n").map(x => x.trim()).filter(Boolean) }).then(() => { review.notes = undefined; return follow(); }).catch(fail) }, t("confirm")),
          h("button", { onclick: () => api(base + "/cancel", {}).then(follow).catch(fail) }, t("cancel"))));
    }
    const s = await api(base);
    s.import ? await follow() : start_(s);
  }

  // ---- language model
  function assistantPanel() {
    const panel = h("section", { className: "panel stack" });
    const failure = h("p", { className: "error", hidden: true, role: "alert" });
    const gb = n => t("gb", { n: number(n) });
    const send = async (path, model) => {
      failure.hidden = true;
      try { draw(await api("/admin/assistant" + path, { model })); } catch (e) { failure.textContent = e.message; failure.hidden = false; }
    };
    let timer = 0, chosen = null;
    function draw(s) {
      clearTimeout(timer);
      const busy = ["downloading", "testing"].includes(s.job.state), have = Object.fromEntries(s.installed.map(m => [m.name, m.size_gb]));
      const names = [...new Set([...s.catalog.map(m => m.name), ...s.installed.map(m => m.name), s.model])];
      const label = n => { const c = s.catalog.find(m => m.name === n);
        return [n, c && t("level_" + c.level), have[n] ? t("downloaded") : c && t("toDownload", { size: gb(c.download_gb) }), c && t("memory", { size: gb(c.memory_gb) })].filter(Boolean).join(" · "); };
      const select = h("select", { "aria-label": t("model"), disabled: busy, onchange: () => { chosen = select.value; custom.hidden = chosen !== ""; } }, names.map(n => h("option", { value: n }, label(n))), h("option", { value: "" }, t("otherModel")));
      select.value = chosen ?? s.model;
      const custom = h("input", { placeholder: "name:tag", hidden: select.value !== "", "aria-label": t("otherModel") });
      const where = !s.reachable ? t("noServer") : s.gpu_percent === null ? t("idleModel") : s.gpu_percent >= 99 ? t("onGpu") : s.gpu_percent > 0 ? t("partGpu", { n: s.gpu_percent }) : t("onCpu");
      const extra = s.installed.filter(m => m.name !== s.model && m.name !== s.model + ":latest");
      panel.replaceChildren(h("h2", {}, t("assistant")), h("p", {}, h("b", {}, s.model), ` · ${s.ready || !s.reachable ? where : t("notDownloaded")}`),
        busy ? h("div", { className: "stack" }, h("p", { role: "status" }, t(s.job.state === "testing" ? "testingModel" : "downloadingModel", { name: s.job.model, n: s.job.percent })), h("progress", { max: 100, value: s.job.percent })) : "",
        s.job.state === "failed" ? h("p", { className: "error", role: "alert" }, s.job.error) : "",
        h("form", { className: "row", onsubmit: e => { e.preventDefault(); const m = select.value || custom.value.trim(); if (m) { chosen = null; send("/choose", m); } } },
          h("div", { style: "flex:1 1 320px" }, select), custom, h("button", { className: "primary", disabled: busy || !s.reachable }, t(s.job.state === "failed" ? "retry" : "useModel"))),
        h("p", { className: "small muted" }, t("modelHelp")),
        extra.length ? h("details", {}, h("summary", {}, t("otherDownloaded")), extra.map(m => h("div", { className: "row" }, h("span", { style: "margin-right:auto" }, `${m.name} · ${gb(m.size_gb)}`),
          h("button", { className: "danger", disabled: busy, onclick: () => confirm(t("confirmDelete2", { name: m.name })) && send("/remove", m.name) }, t("remove"))))) : "", failure);
      const typing = panel.contains(document.activeElement);
      timer = setTimeout(async () => { if (!panel.isConnected) return; try { const next = await api("/admin/assistant"); if (JSON.stringify(next) !== JSON.stringify(s) && !(typing && !busy)) draw(next); else draw.again(s); } catch { draw.again(s); } }, busy ? 1500 : 10000);
    }
    draw.again = s => { timer = setTimeout(async () => { if (!panel.isConnected) return; try { const next = await api("/admin/assistant"); JSON.stringify(next) !== JSON.stringify(s) ? draw(next) : draw.again(s); } catch { draw.again(s); } }, 10000); };
    api("/admin/assistant").then(draw).catch(e => panel.replaceChildren(h("h2", {}, t("assistant")), h("p", { className: "error" }, e.message)));
    return panel;
  }

  // ---- administration
  async function adminPage(main) {
    const [orgs, users, audit, data] = await Promise.all([api("/admin/organizations"), api("/admin/users"), api("/admin/audit"), me.portal ? api("/admin/database") : null]);
    const error = h("p", { className: "error", hidden: true, role: "alert" });
    const act = (fn, ask) => async e => {
      e.preventDefault?.();
      if (ask && !confirm(ask)) return;
      const b = e.submitter || e.currentTarget; b.disabled = true; error.hidden = true;
      try { await fn(); await adminPage(main); } catch (err) { error.textContent = err.message; error.hidden = false; b.disabled = false; error.scrollIntoView({ block: "center" }); }
    };
    const grid = (heads, rows) => h("div", { className: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, heads.map(x => h("th", {}, x)))), h("tbody", {}, rows.map(r => h("tr", {}, r.map(c => h("td", {}, c)))))));
    const f = { username: h("input", { required: true, minLength: 3, autocomplete: "off" }), password: h("input", { type: "password", required: true, minLength: 10, autocomplete: "new-password" }),
      full_name: h("input"), organization_id: h("select", {}, h("option", { value: "" }, `(${t("wholePortal")})`), orgs.map((o, i) => h("option", { value: o.id, selected: !i }, o.name)), [].map(o => h("option", { value: o.id }, o.name))), role: h("select", {}, h("option", {}, "user"), h("option", {}, "admin")), can_ask: h("input", { type: "checkbox", checked: true }) };
    main.replaceChildren(h("div", { className: "stack" }, error, !me.organization_id && h("p", { className: "muted" }, t("noOrgYet")) || "",
      data ? h("section", { className: "panel row" }, h("div", { style: "margin-right:auto" }, h("h2", {}, t("database")), h("p", {}, data.mode === "external" ? t("external") : `${data.active.label}, ${t("installed", { date: new Date(data.active.installed_at).toLocaleString(lang) })}`)),
        data.mode === "hosted" && h("button", { onclick: () => go("setup") }, t("replace"))) : "",
      me.portal ? assistantPanel() : "",
      h("section", { className: "panel stack" }, h("h2", {}, t("organizations")), grid(["ID", t("name"), t("status"), t("questions"), ""], orgs.map(o => [o.id, o.name, t(o.provisioned_at ? "ready" : "notReady"), t(o.ask_enabled ? "allowed" : "blocked"),
        h("span", { className: "row" }, h("button", { onclick: act(() => api(`/admin/organizations/${o.id}/prepare`, {})) }, t(o.provisioned_at ? "rebuild" : "prepare")),
          o.provisioned_at && h("button", { onclick: act(() => api(`/admin/organizations/${o.id}`, { ask_enabled: !o.ask_enabled }, "PATCH")) }, t(o.ask_enabled ? "block" : "allow")))]))),
      h("section", { className: "panel stack" }, h("h2", {}, t("users")), grid([t("username"), t("fullName"), t("organization"), t("role"), t("questions"), ""], users.map(u => [u.username, u.full_name, u.organization || t(u.role === "admin" ? "wholePortal" : "detached"), u.role, t(u.can_ask ? "allowed" : "blocked"),
        h("button", { className: "danger", onclick: act(() => api(`/admin/users/${u.id}`, undefined, "DELETE"), t("confirmDelete", { name: u.username })) }, t("remove"))])),
        h("form", { className: "form", onsubmit: act(() => api("/admin/users", { username: f.username.value, password: f.password.value, full_name: f.full_name.value, organization_id: f.organization_id.value || null, role: f.role.value, can_ask: f.can_ask.checked })) },
          h("label", {}, t("username"), f.username), h("label", {}, t("password"), f.password), h("label", {}, t("fullName"), f.full_name), h("label", {}, t("organization"), f.organization_id), h("label", {}, t("role"), f.role),
          h("label", { className: "check" }, f.can_ask, t("canAsk")), h("button", { className: "primary" }, t("create")))),
      h("section", { className: "panel stack" }, h("h2", {}, t("audit")), grid([t("date"), t("event"), t("organization"), t("user"), t("details")], audit.map(a => [new Date(a.created_at).toLocaleString(lang), words(a.event), a.organization_id || "", a.user_key || "", h("span", { className: "small", title: JSON.stringify(a.details) }, JSON.stringify(a.details).slice(0, 110))])))));
  }

  start();
})();
