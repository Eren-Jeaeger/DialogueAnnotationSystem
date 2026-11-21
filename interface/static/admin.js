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

    // Last active
    const tdLast = document.createElement("td");
    tdLast.className = "td-date";
    tdLast.textContent = fmtDate(u.last_active);
    tr.append(tdLast);

    // Actions
    const tdAction = document.createElement("td");
    tdAction.style.display = "flex";
    tdAction.style.gap = "6px";
    tdAction.style.alignItems = "center";

    // Export button per user
    if (u.labelled > 0) {
      const expBtn = document.createElement("button");
      expBtn.className = "toggle-admin-btn";
      expBtn.textContent = "📥 CSV";
      expBtn.title = `Export labels for ${u.username}`;
      expBtn.addEventListener("click", () => {
        downloadAdminCsv(`/api/admin/export?user_id=${u.id}`, `${u.username}_labels.csv`);
      });
      tdAction.append(expBtn);
    }

    const isSelf = currentUser && currentUser.id === u.id;
    if (isSelf) {
      const note = document.createElement("span");
      note.className = "muted";
      note.textContent = "(you)";
      tdAction.append(note);
    } else {
      const btn = document.createElement("button");
      btn.className = "toggle-admin-btn " + (u.is_admin ? "revoke" : "grant");
      btn.textContent = u.is_admin ? "Revoke Admin" : "Make Admin";
      btn.dataset.uid = u.id;
      btn.dataset.current = u.is_admin ? "true" : "false";
      btn.addEventListener("click", toggleAdmin);
      tdAction.append(btn);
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
      alert("Export failed: HTTP " + res.status);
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
    alert("Download failed: " + err);
  }
}

// ── Export all button ─────────────────────────────────────────────────────────
const expAllBtn = $("export-all-btn");
if (expAllBtn) {
  expAllBtn.addEventListener("click", () => {
    downloadAdminCsv("/api/admin/export", "all_annotators_labels.csv");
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
    await loadData();
  } else {
    alert(r.data.error || "Failed to update admin status");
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
