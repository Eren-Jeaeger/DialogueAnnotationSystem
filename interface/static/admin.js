"use strict";

const $ = (id) => document.getElementById(id);

// ── API helper ────────────────────────────────────────────────────────────────
function getToken() {
  return sessionStorage.getItem("devset_jwt") || localStorage.getItem("devset_jwt");
}

function clearToken() {
  sessionStorage.removeItem("devset_jwt");
  localStorage.removeItem("devset_jwt");
}

async function api(method, path, body) {
  const headers = { "Content-Type": "application/json" };
  const token = getToken();
  if (token) headers["Authorization"] = `Bearer ${token}`;
  const r = await fetch(path, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data = {};
  try { data = await r.json(); } catch (_) {}
  return { ok: r.ok, status: r.status, data };
}

// ── Helpers ───────────────────────────────────────────────────────────────────
function fmtDate(iso) {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleString(undefined, {
      month: "short", day: "numeric",
      hour: "2-digit", minute: "2-digit",
    });
  } catch (_) { return iso; }
}

function pill(text, cls) {
  const s = document.createElement("span");
  s.className = "label-pill " + (cls || "");
  s.textContent = text;
  return s;
}

function langBadge(code) {
  const s = document.createElement("span");
  s.className = "lang-code";
  s.textContent = code.toUpperCase();
  return s;
}

// ── State ─────────────────────────────────────────────────────────────────────
let currentUser = null;
let usersData = [];
let totalItems = 0;

// ── Status line ───────────────────────────────────────────────────────────────
function setStatus(text, fail) {
  const el = $("admin-status");
  el.textContent = text;
  el.classList.toggle("fail", !!fail);
}

// ── Modals ────────────────────────────────────────────────────────────────────
let activeModal = null;
let modalOpener = null;

function openModal(overlay, focusEl) {
  modalOpener = document.activeElement;
  activeModal = overlay;
  overlay.hidden = false;
  focusEl.focus();
}

function closeModal() {
  if (!activeModal) return;
  activeModal.hidden = true;
  activeModal = null;
  if (modalOpener && modalOpener.isConnected) modalOpener.focus();
}

document.addEventListener("keydown", (e) => {
  if (!activeModal) return;
  if (e.key === "Escape") {
    e.preventDefault();
    closeModal();
  } else if (e.key === "Tab") {
    const f = [...activeModal.querySelectorAll("input:not([disabled]), button:not([disabled])")];
    const first = f[0], last = f[f.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  }
});

for (const [overlay, cancel] of [["user-modal", "um-cancel"], ["lang-modal", "lm-cancel"],
                                 ["pw-modal", "pw-cancel"], ["delete-modal", "dm-cancel"]]) {
  $(cancel).addEventListener("click", closeModal);
  $(overlay).addEventListener("click", (e) => { if (e.target === $(overlay)) closeModal(); });
}

// Run a POST for a modal: disable its submit button, show server errors inline, refresh on success.
async function submitModal(saveBtn, errEl, path, body, successText) {
  errEl.textContent = "";
  saveBtn.disabled = true;
  let r;
  try {
    r = await api("POST", path, body);
  } finally {
    saveBtn.disabled = false;
  }
  if (!r.ok) {
    errEl.textContent = r.data.error || `Request failed (status ${r.status})`;
    return;
  }
  closeModal();
  setStatus(successText(r.data), false);
  await loadData();
}

let langOptions = [];

async function ensureLangOptions() {
  if (langOptions.length) return;
  const r = await api("GET", "/api/languages");
  langOptions = r.ok && r.data.available ? r.data.available : [];
}

function renderLangChecks(container, selected) {
  container.textContent = "";
  for (const lang of langOptions) {
    const label = document.createElement("label");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.value = lang.code;
    box.checked = selected.includes(lang.code);
    const name = document.createElement("span");
    name.textContent = `${lang.code} · ${lang.name}`;
    label.append(box, name);
    container.append(label);
  }
}

const checkedLangs = (container) => [...container.querySelectorAll("input:checked")].map((b) => b.value);

// Add user
$("add-user-btn").addEventListener("click", async () => {
  await ensureLangOptions();
  for (const id of ["um-username", "um-password", "um-password2"]) $(id).value = "";
  $("um-admin").checked = false;
  $("um-error").textContent = "";
  renderLangChecks($("um-langs"), []);
  openModal($("user-modal"), $("um-username"));
});

$("user-modal").addEventListener("submit", (e) => {
  e.preventDefault();
  const username = $("um-username").value.trim();
  const password = $("um-password").value;
  if (!username || !password) {
    $("um-error").textContent = "Username and password are required.";
  } else if (password !== $("um-password2").value) {
    $("um-error").textContent = "The two passwords do not match.";
  } else {
    submitModal($("um-save"), $("um-error"), "/api/admin/users/create",
      { username, password, is_admin: $("um-admin").checked, languages: checkedLangs($("um-langs")) },
      (d) => `Created user ${d.user.username}`);
  }
});

// Languages
let modalUser = null;

async function openLangModal(u) {
  await ensureLangOptions();
  modalUser = u;
  $("lm-user").textContent = u.username;
  $("lm-error").textContent = "";
  renderLangChecks($("lm-langs"), u.languages || []);
  openModal($("lang-modal"), $("lm-langs").querySelector("input") || $("lm-cancel"));
}

$("lang-modal").addEventListener("submit", (e) => {
  e.preventDefault();
  const languages = checkedLangs($("lm-langs"));
  if (!languages.length) {
    $("lm-error").textContent = "Select at least one language.";
    return;
  }
  submitModal($("lm-save"), $("lm-error"), "/api/admin/users/languages",
    { user_id: modalUser.id, languages }, () => `Languages updated for ${modalUser.username}`);
});

// Reset password
function openPasswordModal(u) {
  modalUser = u;
  $("pw-user").textContent = u.username;
  $("pw-new").value = "";
  $("pw-new2").value = "";
  $("pw-error").textContent = "";
  openModal($("pw-modal"), $("pw-new"));
}

$("pw-modal").addEventListener("submit", (e) => {
  e.preventDefault();
  const password = $("pw-new").value;
  if (!password) {
    $("pw-error").textContent = "Enter a new password.";
  } else if (password !== $("pw-new2").value) {
    $("pw-error").textContent = "The two passwords do not match.";
  } else {
    submitModal($("pw-save"), $("pw-error"), "/api/admin/users/password",
      { user_id: modalUser.id, password }, () => `Password changed for ${modalUser.username}`);
  }
});

// Delete
function openDeleteModal(u) {
  modalUser = u;
  $("dm-desc").textContent =
    `Delete ${u.username} and their ${u.labelled || 0} saved label(s)? This cannot be undone.`;
  $("dm-confirm-label").textContent = `Type "${u.username}" to confirm`;
  $("dm-confirm-input").value = "";
  $("dm-delete").disabled = true;
  $("dm-error").textContent = "";
  openModal($("delete-modal"), $("dm-confirm-input"));
}

$("dm-confirm-input").addEventListener("input", () => {
  $("dm-delete").disabled = $("dm-confirm-input").value !== modalUser.username;
});

$("delete-modal").addEventListener("submit", (e) => {
  e.preventDefault();
  if ($("dm-confirm-input").value !== modalUser.username) return;
  submitModal($("dm-delete"), $("dm-error"), "/api/admin/users/delete", { user_id: modalUser.id },
    (d) => `Deleted ${modalUser.username} (${d.deleted_labels} label(s) removed)`);
});

// ── Logout ────────────────────────────────────────────────────────────────────
$("admin-logout-btn").addEventListener("click", () => {
  clearToken();
  window.location.href = "/";
});

// ── Render stats cards ────────────────────────────────────────────────────────
function renderStats() {
  const totalLabelled = usersData.reduce((s, u) => s + (u.labelled || 0), 0);
  const faithful = usersData.reduce((s, u) => s + (u.faithful || 0), 0);
  const halluc = usersData.reduce((s, u) => s + (u.hallucination || 0), 0);
  const uncertain = usersData.reduce((s, u) => s + (u.uncertain || 0), 0);
  const pct = totalItems > 0 ? Math.round((totalLabelled / totalItems) * 100) : 0;

  $("s-users").textContent = usersData.length;
  $("s-items").textContent = totalItems;
  $("s-labelled").textContent = totalLabelled;
  $("s-pct").textContent = pct + "%";
  $("s-faithful").textContent = faithful;
  $("s-halluc").textContent = halluc;
  $("s-uncertain").textContent = uncertain;
}

function actionBtn(text, cls, user, onClick) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = "toggle-admin-btn " + cls;
  b.textContent = text;
  b.dataset.userId = user.id;
  b.addEventListener("click", onClick);
  return b;
}

// ── Render user table ─────────────────────────────────────────────────────────
function renderTable() {
  const tbody = $("users-tbody");
  tbody.textContent = "";

  if (!usersData.length) {
    $("table-empty").hidden = false;
    return;
  }
  $("table-empty").hidden = true;

  for (const u of usersData) {
    const tr = document.createElement("tr");

    // Username
    const tdName = document.createElement("td");
    tdName.className = "td-username";
    tdName.textContent = u.username;
    tr.append(tdName);

    // Role badge
    const tdRole = document.createElement("td");
    const badge = document.createElement("span");
    badge.className = "role-badge " + (u.is_admin ? "admin" : "annotator");
    badge.textContent = u.is_admin ? "Admin" : "Annotator";
    tdRole.append(badge);
    tr.append(tdRole);

    // Languages
    const tdLangs = document.createElement("td");
    tdLangs.className = "td-langs";
    if (u.languages && u.languages.length) {
      u.languages.forEach((l) => tdLangs.append(langBadge(l)));
    } else {
      tdLangs.append(pill("none", "muted-pill"));
    }
    tr.append(tdLangs);

    // Labelled count
    const tdTotal = document.createElement("td");
    tdTotal.className = "td-count";
    tdTotal.textContent = u.labelled || 0;
    tr.append(tdTotal);

    // Faithful
    const tdF = document.createElement("td");
    tdF.className = "td-count";
    if (u.faithful) { tdF.append(pill(u.faithful, "pill-faithful")); }
    else { tdF.textContent = "—"; }
    tr.append(tdF);

    // Hallucination
    const tdH = document.createElement("td");
    tdH.className = "td-count";
    if (u.hallucination) { tdH.append(pill(u.hallucination, "pill-halluc")); }
    else { tdH.textContent = "—"; }
    tr.append(tdH);

    // Uncertain
    const tdU = document.createElement("td");
    tdU.className = "td-count";
    if (u.uncertain) { tdU.append(pill(u.uncertain, "pill-uncertain")); }
    else { tdU.textContent = "—"; }
    tr.append(tdU);

    // Consent
    const tdConsent = document.createElement("td");
    tdConsent.className = "td-date";
    tdConsent.textContent = u.consent_version ? fmtDate(u.consented_at) : "missing";
    tr.append(tdConsent);

    // Last active
    const tdLast = document.createElement("td");
    tdLast.className = "td-date";
    tdLast.textContent = fmtDate(u.last_active);
    tr.append(tdLast);

    // Actions
    const tdAction = document.createElement("td");
    const actions = document.createElement("div");
    actions.className = "row-actions";
    tdAction.append(actions);

    // Export button per user
    if (u.labelled > 0) {
      const expBtn = document.createElement("button");
      expBtn.className = "toggle-admin-btn";
      expBtn.textContent = "📥 CSV";
      expBtn.title = `Export labels for ${u.username}`;
      expBtn.addEventListener("click", () => {
        downloadAdminCsv(`/api/admin/export?user_id=${u.id}`, `${u.username}_labels.csv`);
      });
      actions.append(expBtn);
    }

    actions.append(
      actionBtn("Languages", "act-langs", u, () => openLangModal(u)),
      actionBtn("Reset password", "act-password", u, () => openPasswordModal(u)),
    );

    const isSelf = currentUser && currentUser.id === u.id;
    if (isSelf) {
      const note = document.createElement("span");
      note.className = "muted";
      note.textContent = "(you)";
      actions.append(note);
    } else {
      const btn = document.createElement("button");
      btn.className = "toggle-admin-btn " + (u.is_admin ? "revoke" : "grant");
      btn.textContent = u.is_admin ? "Revoke Admin" : "Make Admin";
      btn.dataset.uid = u.id;
      btn.dataset.current = u.is_admin ? "true" : "false";
      btn.addEventListener("click", toggleAdmin);
      actions.append(btn, actionBtn("Delete", "act-delete danger", u, () => openDeleteModal(u)));
    }
    tr.append(tdAction);

    tbody.append(tr);
  }
}

// ── Download CSV Helper ───────────────────────────────────────────────────────
async function downloadAdminCsv(url, filename) {
  const token = getToken();
  const headers = token ? { Authorization: `Bearer ${token}` } : {};
  try {
    const res = await fetch(url, { headers });
    if (!res.ok) {
      setStatus("Export failed: HTTP " + res.status, true);
      return;
    }
    const blob = await res.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(a.href);
  } catch (err) {
    setStatus("Download failed: " + err, true);
  }
}

// ── Export all button ─────────────────────────────────────────────────────────
const expAllBtn = $("export-all-btn");
if (expAllBtn) {
  expAllBtn.addEventListener("click", () => {
    downloadAdminCsv("/api/admin/export", "all_annotators_labels.csv");
  });
}
// pipeline-ready sheets: the pipeline imports dev_en.csv and pilot_en.csv separately
for (const sheet of ["dev_en", "pilot_en"]) {
  const btn = $(sheet === "dev_en" ? "export-dev-btn" : "export-pilot-btn");
  if (btn) btn.addEventListener("click", () => downloadAdminCsv(`/api/admin/export?sheet=${sheet}`, `${sheet}.csv`));
}
if ($("export-sheet-btn")) {
  $("export-sheet-btn").addEventListener("click", () => {
    const sel = $("export-sheet-select");
    const sheet = sel ? sel.value : "";
    if (sheet) downloadAdminCsv(`/api/admin/export?sheet=${encodeURIComponent(sheet)}`, `${sheet}.csv`);
  });
}

// ── Toggle admin ──────────────────────────────────────────────────────────────
async function toggleAdmin(e) {
  const btn = e.currentTarget;
  const uid = parseInt(btn.dataset.uid, 10);
  const makeAdmin = btn.dataset.current === "false";
  btn.disabled = true;
  btn.textContent = "Saving…";

  const r = await api("POST", "/api/admin/set_admin", { user_id: uid, is_admin: makeAdmin });
  if (r.ok) {
    setStatus(makeAdmin ? "Admin access granted" : "Admin access removed", false);
    await loadData();
  } else {
    setStatus(r.data.error || "Failed to update admin status", true);
    btn.disabled = false;
    btn.textContent = makeAdmin ? "Make Admin" : "Revoke Admin";
  }
}

// ── Load data from API ────────────────────────────────────────────────────────
async function loadData() {
  const r = await api("GET", "/api/admin/users");
  if (!r.ok) {
    $("admin-loading").hidden = true;
    $("admin-error").hidden = false;
    $("admin-error").textContent = r.data.error || "Failed to load admin data (status " + r.status + ")";
    if (r.status === 403) {
      $("admin-error").textContent = "Access denied — admin privileges required.";
    }
    return;
  }
  usersData = r.data.users || [];
  totalItems = r.data.total_items || 0;
  const sheets = r.data.sheets || [];
  if ($("export-dev-btn")) $("export-dev-btn").hidden = !sheets.includes("dev_en");
  if ($("export-pilot-btn")) $("export-pilot-btn").hidden = !sheets.includes("pilot_en");
  const sheetWrap = $("export-sheet-wrap");
  const sheetSel = $("export-sheet-select");
  if (sheetWrap && sheetSel) {
    const extraSheets = sheets.filter((s) => s !== "dev_en" && s !== "pilot_en");
    sheetSel.textContent = "";
    extraSheets.forEach((s) => {
      const opt = document.createElement("option");
      opt.value = s;
      opt.textContent = `${s}.csv`;
      sheetSel.append(opt);
    });
    sheetWrap.hidden = extraSheets.length === 0;
  }
  renderStats();
  renderTable();

  $("admin-loading").hidden = true;
  $("admin-error").hidden = true;
  $("admin-main").hidden = false;
}

// ── Refresh button ────────────────────────────────────────────────────────────
$("refresh-btn").addEventListener("click", async () => {
  $("refresh-btn").disabled = true;
  $("refresh-btn").textContent = "Loading…";
  await loadData();
  $("refresh-btn").disabled = false;
  $("refresh-btn").textContent = "↻ Refresh";
});

// ── Init ──────────────────────────────────────────────────────────────────────
async function init() {
  const token = getToken();
  if (!token) {
    window.location.href = "/";
    return;
  }

  // Verify token and check admin
  const me = await api("GET", "/api/auth/me");
  if (!me.ok || !me.data.user) {
    clearToken();
    window.location.href = "/";
    return;
  }

  currentUser = me.data.user;
  $("admin-user-chip").textContent = "👤 " + currentUser.username;

  if (!currentUser.is_admin) {
    $("admin-loading").hidden = true;
    $("admin-error").hidden = false;
    $("admin-error").textContent = "Access denied — you need admin privileges to view this page.";
    return;
  }

  await loadData();
}

init();

// Light/dark toggle. The initial theme is set by an inline script in <head>.
(function () {
  const btn = document.getElementById("theme-toggle");
  if (!btn) return;
  const root = document.documentElement;
  const paint = () => {
    const light = window.Logic.normalTheme(root.dataset.theme) === "light";
    btn.setAttribute("aria-label", light ? "Switch to dark mode" : "Switch to light mode");
    btn.setAttribute("aria-pressed", light ? "true" : "false");
  };
  btn.addEventListener("click", () => {
    root.dataset.theme = window.Logic.nextTheme(root.dataset.theme);
    try {
      localStorage.setItem("devset_theme", root.dataset.theme);
    } catch (e) {
      /* storage blocked: the theme still applies for this page view */
    }
    paint();
  });
  paint();
})();
