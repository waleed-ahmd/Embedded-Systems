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

/* Use current inventory, rather than a growing list of past movements, to guide recovery.
 * Pending items still have open loans, so count them through their loans only. */
function faultInstructions(s) {
  const missing = [], extra = [];
  for (const equipment of ["board", "cable"]) {
    const bays = s.bays.filter((bay) => bay.equipment === equipment);
    const present = bays.filter((bay) => bay.present && !bay.pending).length;
    const loans = s.loans.filter((loan) => loan.type === (equipment === "board" ? 0 : 1)).length;
    const difference = bays.length - present - loans;
    const quantity = `${Math.abs(difference)} ${equipment}${Math.abs(difference) === 1 ? "" : "s"}`;
    if (difference > 0) missing.push(quantity);
    if (difference < 0) extra.push(quantity);
  }
  const instructions = [];
  if (missing.length) instructions.push(`Put back ${missing.join(" and ")} taken without checkout.`);
  if (extra.length) instructions.push(`Lift ${extra.join(" and ")} put back without a return session.`);
  if (!instructions.length) return "All items are accounted for. Clear the fault to continue.";
  return `${instructions.join(" ")} Items already on loan can stay out. Then clear the fault.`;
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
  if (s.data_loss_fault) {
    box.append(banner("bad", "Station data lost.",
      " Sensor or event history is incomplete. Keep the station out of service and verify loan records before restarting and reconciling. Inventory counts cannot clear this fault."));
  } else if (s.recovery_pending || s.recovery_error) {
    box.append(banner(s.recovery_error ? "bad" : "info", "Restoring saved loans.",
      s.recovery_error ? ` ${s.recovery_error}` : " Keep equipment in place while the database restores the station."));
  } else if (!s.reconciled && s.sensors_ready) {
    box.append(banner("info", "Set up the station.",
      " Put all four items in the holder and check the loan records, then reconcile.",
      el("button", { class: "btn btn-primary", onclick: (e) => command(e.target, "POST", "/api/reconcile", null,
        "Station reconciled and ready.") }, "Reconcile")));
  } else if (s.fault) {
    box.append(banner("bad", "Check equipment.", ` ${faultInstructions(s)}`,
      el("button", { class: "btn btn-danger", onclick: (e) => command(e.target, "POST", "/api/clear-fault", null,
        "Fault cleared.") }, "Clear fault")));
  }
  const pending = s.bays.filter((b) => b.pending).map((b) => b.name);
  if (pending.length) {
    box.append(banner("pend", "Return waiting for identification:",
      ` ${pending.join(", ")}. Open a return session for the student, then ask them to lift the item and put it back.`));
  }
}

/* Small equipment drawings distinguish board bays from cable bays at a glance. */
function equipmentIcon(equipment) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 80 64");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.7");
  svg.setAttribute("aria-hidden", "true");
  const paths = equipment === "board"
    ? ["M23 7h34v50H23z", "M29 12h22v16H29z", "M30 35h20v14H30z", "M34 57v5h12v-5", "M18 15h5m-5 7h5m-5 7h5m-5 7h5m-5 7h5m34-28h5m-5 7h5m-5 7h5m-5 7h5m-5 7h5", "M32 17h16m-16 5h16"]
    : ["M27 8v12h10V8z", "M30 3v5m4-5v5", "M32 20v8c0 12 27 1 27 15 0 11-27 14-35 3-9-13 12-25 16-11 3 8-7 11-7 18", "M28 53h10v8H28z"];
  for (const d of paths) {
    const path = document.createElementNS(svg.namespaceURI, "path");
    path.setAttribute("d", d);
    path.setAttribute("stroke-linejoin", "round");
    path.setAttribute("stroke-linecap", "round");
    svg.append(path);
  }
  return el("div", { class: "equipment-icon" }, svg);
}

function renderBays() {
  const s = state.status;
  for (const [id, equipment] of [["bays-boards", "board"], ["bays-cables", "cable"]]) {
    const row = $(id);
    row.replaceChildren();
    const bays = s ? s.bays.filter((b) => b.equipment === equipment) : [];
    for (const bay of bays) {
      let cls = "bay", label = "Empty", who = "";
      if (bay.pending) { cls += " pending"; label = "Return pending"; who = "Waiting for ID"; }
      else if (bay.present) { cls += " in"; label = "In bay"; }
      else { cls += " out"; label = "Empty"; }
      if (bay.attention) cls += " attn";
      row.append(el("div", { class: cls },
        bay.attention ? el("span", { class: "bay-flag" }, "CHECK") : null,
        el("div", { class: "bay-name" }, bay.name),
        equipmentIcon(equipment),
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
  $("desk-title").textContent = open ? "Session in progress" : "Who’s at the desk?";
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
    const ready = state.serverUp && s && s.reconciled && !s.fault && !s.recovery_pending && !s.recovery_error && state.link.state === "up";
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
      el("td", {}, row.name || `Borrower ${row.borrower_ref}`,
        row.student_number ? el("span", { class: "student-id" }, `ID ${row.student_number}`) : null),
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

function renderSettings() {
  if (!state.status) return;
  const input = $("duration-input");
  if (document.activeElement !== input && !input.dataset.touched) input.value = state.status.loan_duration_s;
}

function render() {
  renderTop();
  renderBanners();
  renderBays();
  renderDesk();
  renderLoans();
  renderSettings();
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

function selectStudent(student) {
  state.selected = student;
  $("student-name").value = student.name;
  $("student-number").value = student.student_number;
  document.querySelector(".student-directory").open = false;
  renderDesk();
}

let searchTimer;
let searchVersion = 0;
async function search() {
  const version = ++searchVersion;
  const q = $("student-search").value;
  const list = await api("GET", `/api/students?q=${encodeURIComponent(q)}`).catch(() => []);
  if (version !== searchVersion) return;
  $("student-results").replaceChildren(...list.map((st) => el("li", {}, el("button", {
    type: "button",
    class: `student-option${state.selected && state.selected.id === st.id ? " active" : ""}`,
    onclick: () => selectStudent(st),
  }, el("span", {}, st.name, el("span", { class: "student-id" }, `ID ${st.student_number}`)),
     st.active_loans ? el("span", { class: "tag" }, `${st.active_loans} out`) : null))));
  if (!list.length) $("student-results").append(el("li", { class: "muted" }, "No students found. Enter their details above."));
}

$("student-search").addEventListener("input", () => {
  ++searchVersion;
  clearTimeout(searchTimer);
  searchTimer = setTimeout(search, 150);
});

// Editing either field requires confirmation again before lending to that student.
for (const id of ["student-name", "student-number"]) {
  $(id).addEventListener("input", () => { state.selected = null; renderDesk(); });
}

$("new-student-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = e.target;
  const nameInput = form.elements.namedItem("name");
  const numberInput = form.elements.namedItem("student_number");
  const name = nameInput.value.trim();
  const number = numberInput.value.trim();
  if (!name || !number) {
    toast("Enter both the student’s full name and student ID.", "warn");
    return;
  }
  const button = form.querySelector("button[type=submit]");
  button.disabled = true;
  nameInput.readOnly = numberInput.readOnly = true;
  try {
    const matches = await api("GET", `/api/students?q=${encodeURIComponent(number)}`);
    let student = matches.find((st) => st.student_number === number);
    if (student) {
      const normalize = (value) => value.trim().replace(/\s+/g, " ").toLocaleLowerCase();
      if (normalize(student.name) !== normalize(name)) {
        toast("That student ID belongs to a different name. Check the ID card or select the saved record.", "warn");
        return;
      }
    } else {
      student = await api("POST", "/api/students", { name, student_number: number });
    }
    selectStudent(student);
    toast(`${student.name} confirmed. Choose checkout or return.`, "ok");
    search();
  } catch { /* api() shows the error; no student is selected. */ }
  finally {
    button.disabled = false;
    nameInput.readOnly = numberInput.readOnly = false;
  }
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

const LOAN_EVENTS = new Set(["checkout", "return", "overdue", "repair", "station_restarted", "loan_resolved", "recovered"]);

function connect() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onmessage = (msg) => {
    const m = JSON.parse(msg.data);
    if (m.type === "hello") {
      state.serverUp = true;
      state.link = m.link;
      state.loans = m.loans;
      state.events = m.events;
      state.status = m.status || null;
      state.statusAt = performance.now();
      renderEvents();
    } else if (m.type === "status") {
      state.status = m.status;
      state.statusAt = performance.now();
    } else if (m.type === "link") {
      state.link = m.link;
      if (m.link.state !== "up") state.status = null;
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
    state.status = null;
    render();
    setTimeout(connect, 2000);
  };
}

setInterval(() => { renderTop(); renderDesk(); renderLoans(); }, 500);
connect();
search();
