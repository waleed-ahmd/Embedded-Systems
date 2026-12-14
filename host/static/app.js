/*
 * LabDock RT dashboard page.
 *
 * Live data arrives over one WebSocket (/ws): a "hello" snapshot on connect, then
 * "status" (each station STATUS), "event" (each logged event), "link" and "log".
 * Commands go out as small JSON POSTs to /api/...; the reply says what the station
 * answered. The page never decides a loan happened: the station's events do.
 */
"use strict";

const state = {
  status: null,        // latest station STATUS (with names added by the server)
  statusAt: 0,         // performance.now() when it arrived, for local countdowns
  link: { state: "connecting", detail: "" },
  loans: [],           // database rows: active + unknown
  events: [],
  selected: null,      // the student chosen at the desk
  sessionTotal: 60,    // longest session_left_s seen, for the progress bar
  serverUp: false,
};

const $ = (id) => document.getElementById(id);

/* Build DOM safely: text always goes in as textContent, never as HTML. */
function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === false || value == null) continue;
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child == null || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function fmtDuration(seconds) {
  seconds = Math.max(0, Math.round(seconds));
  if (seconds < 60) return `${seconds} s`;
  const h = Math.floor(seconds / 3600), m = Math.floor((seconds % 3600) / 60), s = seconds % 60;
  if (h) return m ? `${h} h ${String(m).padStart(2, "0")} min` : `${h} h`;
  return s ? `${m} min ${String(s).padStart(2, "0")} s` : `${m} min`;
}

function fmtTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  const today = new Date().toDateString() === d.toDateString();
  return today ? d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })
               : d.toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

/* Seconds since the latest STATUS, so countdowns move between updates. */
function sinceStatus() {
  return state.status ? (performance.now() - state.statusAt) / 1000 : 0;
}

let toastTimer;
function toast(message, kind = "") {
  const t = $("toast");
  t.textContent = message;
  t.className = `toast ${kind}`;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, kind === "bad" || kind === "warn" ? 7000 : 4000);
}

async function api(method, path, body) {
  try {
    const res = await fetch(path, {
      method,
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const detail = Array.isArray(data.detail) ? data.detail.map((d) => d.msg).join("; ") : data.detail;
      throw new Error(detail || `HTTP ${res.status}`);
    }
    return data;
  } catch (err) {
    toast(err.message || "The dashboard server isn't responding.", "bad");
    throw err;
  }
}

/* Run a station command from a button, then report the station's answer. */
async function command(button, method, path, body, okMessage) {
  if (button) button.disabled = true;
  try {
    const r = await api(method, path, body);
    if (r.ok) toast(okMessage || r.message, "ok");
    else toast(r.message, r.unknown ? "warn" : "bad");
    return r;
  } catch {
    return null;
  } finally {
    if (button) button.disabled = false;
    render();
  }
}

/* ---------------- rendering ---------------- */

function renderTop() {
  const pill = $("link-pill");
  const s = state.status;
  const ls = state.serverUp ? state.link.state : "server";
  const text = { up: "Station connected", down: "Station not responding", reopening: "Station unplugged",
                 connecting: "Connecting…", server: "Dashboard offline" }[ls] || ls;
  pill.className = `pill ${ls === "up" ? "pill-up" : ls === "connecting" ? "pill-wait" : "pill-down"}`;
  $("link-text").textContent = text;
  pill.title = state.link.detail || "";
  $("meta-uptime").textContent = s ? `Station up ${fmtDuration(s.t_ms / 1000 + sinceStatus())}` : "";
  $("meta-duration").textContent = s ? `New loans: ${fmtDuration(s.loan_duration_s)}` : "";
  const lost = $("meta-lost");
  lost.hidden = !(s && s.lost_events);
  if (s && s.lost_events) lost.textContent = `${s.lost_events} lost event(s)`;
}

function banner(kind, title, text, action) {
  return el("div", { class: `banner banner-${kind}` },
    el("div", { class: "grow" }, el("strong", {}, title), text), action || null);
}

/* The station flags every bay on a fault, so name the cause from the event log:
 * the unexpected moves since the last time the station was known to be in order. */
function faultCauses() {
  const causes = [];
  for (const e of state.events) {
    if (["fault_cleared", "reconciled", "station_restarted"].includes(e.kind)) break;
    if (e.kind === "unexpected_removal" || e.kind === "unexpected_return") {
      const cause = e.text.split(":")[0];
      causes.push(cause.charAt(0).toUpperCase() + cause.slice(1));
    }
  }
  return causes.reverse();
}

function renderBanners() {
  const box = $("banners");
  box.replaceChildren();
  const s = state.status;
  if (!state.serverUp) {
    box.append(banner("bad", "Dashboard server offline.",
      "Restart host/app.py. The station keeps lending and timing loans on its own meanwhile."));
    return;
  }
  if (state.link.state !== "up") {
    box.append(banner("warn", "Station not connected.",
      ` ${state.link.detail || ""} The station keeps working on its own; this page catches up when it reconnects.`));
  }
  if (!s) return;
  if (!s.sensors_ready) box.append(banner("warn", "Sensors starting.", " Waiting for the first stable switch readings."));
  if (s.fault) {
    const causes = faultCauses();
    box.append(banner("bad", "Check the holder.",
      ` ${causes.length ? `${causes.join("; ")}.` : "Something moved that the station didn't expect."}`
      + " New checkouts are blocked; loans and due times keep running. Put the holder right, then clear the fault.",
      el("button", { class: "btn btn-danger", onclick: (e) => command(e.target, "POST", "/api/clear-fault", null,
        "Fault cleared.") }, "I've checked it: clear fault")));
  } else if (!s.reconciled && s.sensors_ready) {
    box.append(banner("info", "Station not reconciled.",
      " After a restart, put all four items in the holder, check the loan records, then reconcile.",
      el("button", { class: "btn btn-primary", onclick: (e) => command(e.target, "POST", "/api/reconcile", null,
        "Station reconciled and ready.") }, "Reconcile")));
  }
  const pending = s.bays.filter((b) => b.pending).map((b) => b.name);
  if (pending.length) {
    box.append(banner("pend", "Return waiting for identification:",
      ` ${pending.join(", ")}. Open a return session for the student, then ask them to lift the item and put it back.`));
  }
}

/* Which student a bay's item went to: the newest active loan taken from that bay. */
function loanFromBay(bayName) {
  return state.loans.find((l) => l.state === "active" && l.out_bay === bayName);
}

function renderBays() {
  const s = state.status;
  for (const [id, equipment] of [["bays-boards", "board"], ["bays-cables", "cable"]]) {
    const row = $(id);
    row.replaceChildren();
    const bays = s ? s.bays.filter((b) => b.equipment === equipment) : [];
    for (const bay of bays) {
      const loan = !bay.present && loanFromBay(bay.name);
      let cls = "bay", label = "Empty", who = "";
      if (bay.pending) { cls += " pending"; label = "Return pending"; who = "Waiting for ID"; }
      else if (bay.present) { cls += " in"; label = "In bay"; }
      else if (loan) { cls += " out"; label = "On loan"; who = loan.name || `borrower ${loan.borrower_ref}`; }
      else { cls += " out"; label = "Empty"; }
      if (bay.attention) cls += " attn";
      row.append(el("div", { class: cls },
        bay.attention ? el("span", { class: "bay-flag" }, "CHECK") : null,
        el("div", { class: "bay-name" }, bay.name),
        el("div", { class: "bay-state" }, label),
        el("div", { class: "bay-who" }, who)));
    }
    if (!s) row.append(el("div", { class: "muted" }, "Waiting for the station…"));
  }
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  $("free-counts").textContent = s ? `Free: ${plural(s.boards_free, "board")} · ${plural(s.cables_free, "cable")}` : "";
}

function renderDesk() {
  const s = state.status;
  const open = s && s.mode !== 0;
  $("session-view").hidden = !open;
  $("student-view").hidden = open;
  $("desk-title").textContent = open ? "Session open" : "Desk";
  if (open) {
    const left = Math.max(0, s.left_s - sinceStatus());
    state.sessionTotal = Math.max(state.sessionTotal, s.left_s);
    $("session-kind").textContent = s.mode === 1 ? "Checkout" : "Return";
    $("session-who").textContent = s.borrower_name || `Borrower ${s.borrower}`;
    $("session-left").textContent = Math.ceil(left);
    $("session-bar-fill").style.width = `${(100 * left) / state.sessionTotal}%`;
    $("session-help").textContent = s.mode === 1
      ? "Ask the student to take their items now. Each one lifted becomes a loan. Press Finish when they're done."
      : "Ask the student to put their items in any empty bay of the right type. Press Finish when they're done.";
  } else {
    state.sessionTotal = 60;
  }
  const student = state.selected;
  $("selected-student").hidden = !student;
  if (student) {
    const out = state.loans.filter((l) => l.state === "active" && l.student_id === student.id).length;
    $("selected-name").textContent = student.name;
    $("selected-meta").textContent = `Student no. ${student.student_number} · ${out ? `${out} item(s) out` : "nothing out"}`;
    const ready = s && s.reconciled && !s.fault && state.link.state === "up";
    $("checkout-btn").disabled = !ready || (s.boards_free + s.cables_free === 0);
    $("return-btn").disabled = !ready || !out;
  }
}

function timeLeftCell(row) {
  const live = state.status && state.status.loans.find(
    (l) => l.loan_id === row.device_loan_id && l.borrower === row.borrower_ref);
  if (live) {
    const left = live.left_s - sinceStatus();
    if (live.overdue || left <= 0) return el("span", { class: "badge badge-bad" }, "Overdue");
    return el("span", { class: left < 60 ? "left-bad" : "" }, fmtDuration(left));
  }
  return el("span", { class: "muted" }, row.overdue ? "Overdue" : "—");
}

function renderLoans() {
  const body = $("loans-body");
  body.replaceChildren();
  const active = state.loans.filter((l) => l.state === "active");
  for (const row of active) {
    const live = state.status && state.status.loans.find((l) => l.loan_id === row.device_loan_id);
    const overdue = row.overdue || (live && live.overdue);
    body.append(el("tr", { class: overdue ? "overdue" : "" },
      el("td", {}, row.name || `borrower ${row.borrower_ref}`),
      el("td", {}, row.equipment === "board" ? "Board" : "Cable"),
      el("td", {}, row.out_bay || el("span", { class: "muted", title: row.note || "" }, "not seen")),
      el("td", {}, fmtTime(row.checked_out_at)),
      el("td", {}, timeLeftCell(row))));
  }
  $("loans-empty").hidden = active.length > 0;
  $("loan-count").textContent = active.length ? `${active.length} item(s)` : "";

  const unknown = state.loans.filter((l) => l.state === "unknown");
  const box = $("unknown-loans");
  box.replaceChildren();
  if (unknown.length) {
    box.append(el("div", { class: "unknown-box" },
      el("h3", {}, "Needs checking: the station restarted while these were out"),
      el("p", { class: "muted" }, "The station has forgotten them. Check the holder, then settle each one."),
      unknown.map((row) => el("div", { class: "unknown-row" },
        el("span", {}, `${row.name || `borrower ${row.borrower_ref}`} · ${row.equipment} · out since ${fmtTime(row.checked_out_at)}`),
        el("button", { class: "btn btn-small", onclick: () => settle(row) }, "Settle")))));
  }
}

const EVENT_CLASS = {
  unexpected_removal: "ev-bad", unexpected_return: "ev-bad", overdue: "ev-bad", station_restarted: "ev-bad",
  return_pending: "ev-pend", checkout: "ev-ok", return: "ev-ok", fault_cleared: "ev-ok", reconciled: "ev-ok",
  link: "ev-sys", ta: "ev-sys", repair: "ev-pend",
};

function eventItem(e, fresh) {
  return el("li", { class: fresh ? "fresh" : "" },
    el("time", {}, fmtTime(e.at)), el("span", { class: EVENT_CLASS[e.kind] || "" }, e.text));
}

function renderEvents() {
  $("events").replaceChildren(...state.events.slice(0, 150).map((e) => eventItem(e, false)));
}

function renderSim() {
  const box = $("sim-bays");
  box.replaceChildren();
  if (!state.status) return;
  for (const bay of state.status.bays) {
    box.append(el("button", {
      class: "btn btn-small",
      title: bay.present ? "Lift this item" : "Put an item back",
      onclick: (e) => command(e.target, "POST", "/api/sim", { bay: bay.name, present: !bay.present },
        `${bay.name} ${bay.present ? "lifted" : "replaced"}.`),
    }, `${bay.name} ${bay.present ? "↑ lift" : "↓ replace"}`));
  }
  const input = $("duration-input");
  if (document.activeElement !== input && !input.dataset.touched) input.value = state.status.loan_duration_s;
}

function render() {
  renderTop();
  renderBanners();
  renderBays();
  renderDesk();
  renderLoans();
  renderSim();
}

/* ---------------- data ---------------- */

async function refreshLoans() {
  try {
    const [active, unknown] = await Promise.all([api("GET", "/api/loans?state=active"),
                                                  api("GET", "/api/loans?state=unknown")]);
    state.loans = active.concat(unknown);
    render();
  } catch { /* toast already shown */ }
}

async function refreshHistory() {
  const rows = await api("GET", "/api/loans").catch(() => []);
  const result = (r) => {
    if (r.state === "active") return el("span", { class: "badge badge-out" }, "Out");
    if (r.state === "unknown") return el("span", { class: "badge badge-bad" }, "Unknown");
    if (r.state === "resolved") return el("span", { class: "badge badge-muted", title: r.note }, "Settled by hand");
    return r.late ? el("span", { class: "badge badge-bad" }, "Returned late")
                  : el("span", { class: "badge badge-ok", title: r.note || "" }, "Returned");
  };
  $("history-body").replaceChildren(...rows.map((r) => el("tr", {},
    el("td", {}, r.name || `borrower ${r.borrower_ref}`),
    el("td", {}, `${r.equipment}${r.out_bay ? ` (${r.out_bay})` : ""}`),
    el("td", {}, fmtTime(r.checked_out_at)),
    el("td", {}, r.returned_at ? `${fmtTime(r.returned_at)}${r.return_bay ? ` → ${r.return_bay}` : ""}` : "—"),
    el("td", {}, result(r)))));
}

async function settle(row) {
  const note = prompt(`Settle ${row.name || "this"} ${row.equipment} loan. What did you find?`,
                      "Item checked and back in the holder");
  if (!note) return;
  await api("POST", `/api/loans/${row.id}/resolve`, { note }).then(() => toast("Loan settled.", "ok")).catch(() => {});
  refreshLoans();
}

/* ---------------- students ---------------- */

let searchTimer;
async function search() {
  const q = $("student-search").value;
  const list = await api("GET", `/api/students?q=${encodeURIComponent(q)}`).catch(() => []);
  $("student-results").replaceChildren(...list.map((st) => el("li", {
    class: state.selected && state.selected.id === st.id ? "active" : "",
    onclick: () => { state.selected = st; search(); render(); },
  }, el("span", {}, st.name, " ", el("span", { class: "muted" }, st.student_number)),
     st.active_loans ? el("span", { class: "tag" }, `${st.active_loans} out`) : null)));
  if (!list.length) $("student-results").append(el("li", { class: "muted" }, "No match. Register them below."));
}

$("student-search").addEventListener("input", () => { clearTimeout(searchTimer); searchTimer = setTimeout(search, 150); });

$("new-student-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = e.target;
  try {
    const st = await api("POST", "/api/students", {
      name: form.name.value, student_number: form.student_number.value });
    toast(`Registered ${st.name}.`, "ok");
    form.reset();
    form.closest("details").open = false;
    state.selected = st;
    $("student-search").value = st.name;
    search();
    render();
  } catch { /* toast shown */ }
});

$("checkout-btn").addEventListener("click", (e) => state.selected && command(e.target, "POST", "/api/checkout",
  { student_id: state.selected.id }, `Checkout open for ${state.selected.name}: they can take their items now.`));
$("return-btn").addEventListener("click", (e) => state.selected && command(e.target, "POST", "/api/return",
  { student_id: state.selected.id }, `Return open for ${state.selected.name}: they can put their items back.`));
$("finish-btn").addEventListener("click", (e) => command(e.target, "POST", "/api/finish", null, "Session finished."));
$("reconcile-btn").addEventListener("click", (e) => command(e.target, "POST", "/api/reconcile", null,
  "Station reconciled and ready."));

$("duration-input").addEventListener("input", (e) => { e.target.dataset.touched = "1"; });
$("duration-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = $("duration-input");
  const r = await command(e.submitter, "POST", "/api/loan-duration", { seconds: Number(input.value) },
    `New loans will last ${fmtDuration(Number(input.value))}.`);
  if (r && r.ok) delete input.dataset.touched;
});
document.querySelectorAll(".chip").forEach((chip) => chip.addEventListener("click", () => {
  $("duration-input").value = chip.dataset.seconds;
  $("duration-input").dataset.touched = "1";
}));

document.querySelectorAll(".tab").forEach((tab) => tab.addEventListener("click", () => {
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t === tab));
  document.querySelectorAll(".tab-panel").forEach((p) => { p.hidden = p.id !== `tab-${tab.dataset.tab}`; });
  if (tab.dataset.tab === "history") refreshHistory();
}));

/* ---------------- live updates ---------------- */

const LOAN_EVENTS = new Set(["checkout", "return", "overdue", "repair", "station_restarted", "loan_resolved"]);

function connect() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onmessage = (msg) => {
    const m = JSON.parse(msg.data);
    if (m.type === "hello") {
      state.serverUp = true;
      state.link = m.link;
      state.loans = m.loans;
      state.events = m.events;
      if (m.status) { state.status = m.status; state.statusAt = performance.now(); }
      renderEvents();
    } else if (m.type === "status") {
      state.status = m.status;
      state.statusAt = performance.now();
    } else if (m.type === "link") {
      state.link = m.link;
    } else if (m.type === "event") {
      state.events.unshift(m.event);
      state.events.length = Math.min(state.events.length, 300);
      $("events").prepend(eventItem(m.event, true));
      if (LOAN_EVENTS.has(m.event.kind)) refreshLoans();
    } else if (m.type === "log") {
      console.info("link:", m.text);
    }
    render();
  };
  ws.onclose = () => {
    state.serverUp = false;
    render();
    setTimeout(connect, 2000);
  };
}

setInterval(() => { renderTop(); renderDesk(); renderLoans(); }, 500);
connect();
search();
