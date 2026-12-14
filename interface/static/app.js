"use strict";
const L = window.Logic;
const $ = (id) => document.getElementById(id);
const S = {
  rawItems: [],
  items: [],
  labels: {},
  annotator: null,
  user: null,
  selectedLanguages: [],
  availableLanguages: [],
  activeLanguage: "all",
  inPractice: false,
  practiceDone: 0,
  practiceTotal: 0,
  idx: 0,
  drafts: {},
  timerStart: Date.now(),
  busy: false,
  session: 0,
  authMode: "login",
  consentVersion: null,
  cellLabel: [],
  cellCur: -1,
};

// Token & Session Storage Management
function getToken() {
  return sessionStorage.getItem("devset_jwt") || localStorage.getItem("devset_jwt");
}

function setToken(token, remember) {
  if (remember) {
    localStorage.setItem("devset_jwt", token);
    sessionStorage.removeItem("devset_jwt");
  } else {
    sessionStorage.setItem("devset_jwt", token);
    localStorage.removeItem("devset_jwt");
  }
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
  try {
    data = await r.json();
  } catch (e) {
    /* non-JSON error body */
  }

  // If unauthorized on protected endpoint, clear stale token
  if (r.status === 401 && path !== "/api/auth/login" && path !== "/api/auth/signup") {
    clearToken();
    S.user = null;
    showAuthScreen();
  }

  return { ok: r.ok, status: r.status, data };
}

const curId = () => (S.items[S.idx] ? S.items[S.idx].item_id : "");
const ids = () => S.items.map((i) => i.item_id);

function setStatus(text, fail) {
  $("save-status").textContent = text;
  $("save-status").classList.toggle("fail", !!fail);
  $("save-status").classList.remove("warn");
}

// Supabase may lag behind: keep warning and re-check every 15 s until the server's queue is empty
let pendingPoll = null;
function showSync(synced, pending) {
  const s = L.saveStatus(synced, pending);
  setStatus(s.text);
  $("save-status").classList.toggle("warn", s.cls === "warn");
  if (s.cls === "ok") {
    try { tick($("save-status"), "ok"); } catch (_) {}
    clearInterval(pendingPoll);
    pendingPoll = null;
  } else if (!pendingPoll) {
    pendingPoll = setInterval(async () => {
      const r = await api("GET", "/api/state");
      if (r.ok && pendingSavesCount === 0) showSync(true, r.data.pending);
    }, 15000);
  }
}

function saveDraft() {
  if (S.items.length && S.idx < S.items.length) {
    S.drafts[curId()] = $("comment").value;
  }
}

// Fun layer: toasts and milestone notifications
let toastTimer;
function showToast(msg, big) {
  const t = $("toast");
  clearTimeout(toastTimer);
  t.textContent = msg;
  t.classList.toggle("big", !!big);
  t.hidden = false;
  t.classList.remove("show");
  void t.offsetWidth;
  t.classList.add("show");
  toastTimer = setTimeout(() => {
    t.classList.remove("show");
    t.hidden = true;
  }, 4200);
}

function confetti() {
  const box = $("confetti");
  box.textContent = "";
  const colours = ["#2563eb", "#10b981", "#f59e0b", "#ef4444", "#8b5cf6", "#ec4899", "#06b6d4", "#f97316"];
  for (let i = 0; i < 48; i++) {
    const p = document.createElement("i");
    const a = (Math.PI * 2 * i) / 48 + Math.random() * 0.4;
    const d = 130 + Math.random() * 240;
    p.style.setProperty("--dx", `${Math.cos(a) * d}px`);
    p.style.setProperty("--dy", `${Math.sin(a) * d - 80}px`);
    p.style.setProperty("--rot", `${Math.random() * 720 - 360}deg`);
    p.style.background = colours[i % colours.length];
    box.append(p);
  }
  setTimeout(() => {
    box.textContent = "";
  }, 2400);
}

function celebrate(before, after, total) {
  S.session += after - before;
  if ($("session-chip")) $("session-chip").textContent = `Session: ${S.session}`;
  if ($("profile-session-count")) $("profile-session-count").textContent = S.session;
  const m = L.milestoneCrossed(before, after, total);
  if (m !== null) {
    showToast(L.milestoneMessage(m, total), true);
    confetti();
    return;
  }
  const q = L.quipFor(after);
  if (q) showToast(q, false);
}

function tick(el, cls) {
  el.classList.remove(cls);
  void el.offsetWidth;
  el.classList.add(cls);
}

async function loadGuide() {
  try {
    const r = await fetch("/guideline.html");
    const doc = new DOMParser().parseFromString(await r.text(), "text/html");
    const src = doc.querySelector("section#guide");
    const host = $("guide");
    if (!src || !host) return;
    for (const n of [...host.childNodes]) if (n.id !== "guide-back") n.remove();
    for (const n of src.childNodes) host.append(document.importNode(n, true));
  } catch (e) {
    /* guideline is optional */
  }
}

function scrollReply() {
  const reply = $("reply");
  let chat = null;
  for (let e = reply.parentElement; e && e !== document.body; e = e.parentElement) {
    const o = getComputedStyle(e).overflowY;
    if (o === "auto" || o === "scroll") {
      chat = e;
      break;
    }
  }
  if (!chat || chat.clientHeight === 0) return;
  const tag = chat.querySelector(".reply-box .tag");
  const r = reply.getBoundingClientRect(),
    c = chat.getBoundingClientRect();
  const full = tag ? { top: Math.min(tag.getBoundingClientRect().top, r.top), bottom: r.bottom } : r;
  const top = c.top + chat.clientTop,
    bottom = top + chat.clientHeight;
  const pad = parseFloat(getComputedStyle(chat).paddingTop) || 0;
  if (full.bottom - full.top <= chat.clientHeight) {
    if (full.bottom > bottom) chat.scrollTop += full.bottom - bottom;
    else if (full.top < top) chat.scrollTop += full.top - top;
  } else chat.scrollTop += r.top - top - pad;
}

const FIT_MQ = window.matchMedia("(min-width: 1200px) and (min-height: 720px)");
const CHAT_FS_MIN = 12,
  CHAT_FS_MAX = 18;
function fitChat() {
  const chat = document.querySelector(".chat");
  if (!chat || !FIT_MQ.matches || $("item-screen").hidden) {
    if (chat) chat.style.removeProperty("--chat-fs");
    return;
  }
  const fits = (fs) => {
    chat.style.setProperty("--chat-fs", fs + "px");
    return chat.scrollHeight <= chat.clientHeight + 1;
  };
  if (fits(CHAT_FS_MAX)) return;
  let lo = CHAT_FS_MIN,
    hi = CHAT_FS_MAX;
  for (let i = 0; i < 6; i++) {
    const mid = (lo + hi) / 2;
    if (fits(mid)) lo = mid;
    else hi = mid;
  }
  while (!fits(lo) && lo > CHAT_FS_MIN) lo = Math.max(CHAT_FS_MIN, lo - 0.25);
}
function scrollReplySoon() {
  fitChat();
  scrollReply();
  requestAnimationFrame(() => {
    fitChat();
    scrollReply();
  });
}
window.addEventListener("resize", scrollReplySoon);

function goTo(i) {
  if (i < 0 || i >= S.items.length) return;
  saveDraft();
  S.idx = i;
  S.timerStart = Date.now();
  setStatus("");
  render();
  try {
    tick($("stage"), "swap");
  } catch (e) {
    /* cosmetic */
  }
}

function render() {
  if (!S.items.length) {
    $("item-pos").textContent = "0 / 0";
    $("item-id").textContent = "-";
    $("knowledge").textContent = "No items matching selected languages.";
    $("reply").textContent = "";
    return;
  }
  const item = S.items[S.idx];
  const lab = S.labels[item.item_id];
  const p = L.progress(ids(), S.labels);

  $("item-pos").textContent = `${S.idx + 1} / ${S.items.length}`;
  $("item-id").textContent = item.item_id;
  $("item-id").title = item.item_id;
  if ($("practice-banner")) {
    $("practice-banner").hidden = !S.inPractice;
    if (S.inPractice && $("practice-banner-text")) {
      $("practice-banner-text").textContent =
        `Practice Phase (Compulsory): ${S.practiceDone} / ${S.practiceTotal} completed — Complete all ${S.practiceTotal} practice dialogues to unlock the main set.`;
    }
  }
  if ($("item-lang")) {
    $("item-lang").textContent = item.language ? item.language.toUpperCase() : "";
  }
  $("knowledge").textContent = item.knowledge;
  $("reply").textContent = item.reply;
  $("current-label").textContent = lab ? lab.label : "unlabelled";
  $("current-label").dataset.label = lab ? lab.label : "";

  // Render conversation history
  const hist = $("history");
  hist.textContent = "";
  for (const t of L.historyTurns(item.history)) {
    const row = document.createElement("div");
    row.className = "turn " + (t.role === "User" ? "user" : "bot");
    const av = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    av.setAttribute("class", "avatar");
    av.setAttribute("aria-hidden", "true");
    const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    use.setAttribute("href", t.role === "User" ? "#i-user" : "#i-bot");
    av.append(use);
    const bubble = document.createElement("div");
    bubble.className = "bubble";
    const role = document.createElement("span");
    role.className = "role";
    role.textContent = t.role;
    const text = document.createElement("span");
    text.className = "text";
    text.textContent = t.text;
    bubble.append(role, text);
    row.append(av, bubble);
    hist.append(row);
  }

  for (const b of document.querySelectorAll(".label-btn")) {
    b.classList.toggle("on", !!lab && lab.label === b.dataset.label);
  }

  const draft = S.drafts[item.item_id];
  $("comment").value = draft !== undefined ? draft : lab ? lab.comment : "";
  $("progress-text").textContent = `${p.done} / ${p.total}`;
  $("progress-fill").style.width = p.percent + "%";

  // Navigation grid
  const grid = $("grid");
  if (grid.children.length !== S.items.length) {
    grid.textContent = "";
    S.cellLabel = [];
    S.cellCur = -1;
    S.items.forEach((it, i) => {
      const c = document.createElement("button");
      c.type = "button";
      c.className = "cell";
      c.dataset.index = i;
      c.title = `${i + 1}: ${it.item_id} [${it.language || ""}]`;
      c.addEventListener("click", () => goTo(i));
      grid.append(c);
    });
  }

  S.items.forEach((it, i) => {
    const l = S.labels[it.item_id];
    const v = l ? l.label : "";
    if (S.cellLabel[i] !== v) {
      S.cellLabel[i] = v;
      grid.children[i].dataset.label = v;
    }
  });

  if (S.cellCur !== S.idx) {
    if (S.cellCur >= 0 && S.cellCur < grid.children.length) {
      grid.children[S.cellCur].classList.remove("current");
    }
    if (S.idx >= 0 && S.idx < grid.children.length) {
      grid.children[S.idx].classList.add("current");
      S.cellCur = S.idx;
    }
  }

  if (S.user) {
    if ($("username-display")) $("username-display").textContent = S.user.username;
    if ($("profile-avatar-initial")) {
      const initial = (S.user.username || "U").charAt(0).toUpperCase();
      $("profile-avatar-initial").textContent = initial;
    }
  }

  const isFirst = S.idx <= 0;
  const isLast = !S.items.length || S.idx >= S.items.length - 1;
  const p1 = $("prev-btn"); if (p1) p1.disabled = isFirst;
  const p2 = $("action-prev-btn"); if (p2) p2.disabled = isFirst;
  const n1 = $("next-btn"); if (n1) n1.disabled = isLast;
  const n2 = $("action-next-btn"); if (n2) n2.disabled = isLast;

  scrollReplySoon();
}

let pendingSavesCount = 0;

function save(label, delta, advance) {
  if (!S.items.length) return false;
  const id = curId();
  const comment = $("comment").value;

  // 1. Optimistic instant local update
  const wasInPractice = S.inPractice;
  const before = L.progress(ids(), S.labels).done;
  const prevTime = S.labels[id] ? (S.labels[id].time_spent || 0) : 0;
  const optimisticRecord = {
    label,
    comment,
    time_spent: Math.round((prevTime + delta) * 10) / 10,
    timestamp: new Date().toISOString()
  };
  S.labels[id] = optimisticRecord;
  delete S.drafts[id];
  S.timerStart = Date.now();

  const scoped = L.filterItemsByActiveLanguage(S.rawItems, S.activeLanguage, S.selectedLanguages);
  const gated = L.gatePracticePhase(scoped, S.labels);
  if (wasInPractice && !gated.inPractice) {
    applyLanguageFilter();
    const nextMain = L.nextUnlabelled(ids(), S.labels, -1);
    goTo(nextMain >= 0 ? nextMain : 0);
    S.session += 1;
    if ($("session-chip")) $("session-chip").textContent = `Session: ${S.session}`;
    if ($("profile-session-count")) $("profile-session-count").textContent = S.session;
    try {
      showToast(`Practice complete (${gated.practiceTotal}/${gated.practiceTotal})! Main dialogues unlocked.`, true);
      confetti();
    } catch (e) {
      /* cosmetic */
    }
  } else {
    S.practiceDone = gated.practiceDone;
    S.practiceTotal = gated.practiceTotal;
    // 2. Immediately advance to next item (0ms latency, zero lag!)
    const next = advance ? L.nextUnlabelled(ids(), S.labels, S.idx) : -1;
    if (next >= 0) goTo(next);
    else render();

    // 3. Celebrate milestones / quips immediately
    try {
      const p = L.progress(ids(), S.labels);
      if (p.done > before) celebrate(before, p.done, p.total);
    } catch (e) {
      /* cosmetic */
    }
  }

  // 4. Send background save in parallel without blocking user interaction
  pendingSavesCount++;
  setStatus(pendingSavesCount > 1 ? `saving (${pendingSavesCount})...` : "saving...");
  dispatchBackgroundSave(id, label, comment, delta);
  return true;
}

async function dispatchBackgroundSave(id, label, comment, delta, retries = 2) {
  try {
    const r = await api("POST", "/api/label", { item_id: id, label, comment, delta });
    if (!r.ok) throw new Error(r.data.error || "HTTP " + r.status);

    const rec = r.data.record;
    if (rec) {
      // Reconcile with verified server record
      S.labels[id] = {
        label: rec.label,
        comment: rec.comment,
        time_spent: rec.time_spent,
        timestamp: rec.timestamp
      };
    }

    pendingSavesCount = Math.max(0, pendingSavesCount - 1);
    if (pendingSavesCount === 0) {
      showSync(r.data.synced !== false, r.data.pending);
    } else {
      setStatus(`saving (${pendingSavesCount})...`);
    }
  } catch (e) {
    if (retries > 0) {
      setTimeout(() => dispatchBackgroundSave(id, label, comment, delta, retries - 1), 1000);
    } else {
      pendingSavesCount = Math.max(0, pendingSavesCount - 1);
      setStatus("save failed – retrying", true);
      setTimeout(() => dispatchBackgroundSave(id, label, comment, delta, 0), 3000);
    }
  }
}

function labelCurrent(label) {
  return save(label, L.clampDelta((Date.now() - S.timerStart) / 1000), true);
}

function leaveComment() {
  const ta = $("comment");
  ta.blur();
  const lab = S.labels[curId()];
  if (lab && ta.value !== lab.comment) save(lab.label, 0, false);
}

function onKey(e) {
  if (e.ctrlKey || e.metaKey || e.altKey || $("item-screen").hidden) return;
  const typing = e.target.matches && e.target.matches("input, textarea");
  const a = L.keyAction(e.key);
  if (!a || (typing && a.type !== "escape")) return;
  if (a.type === "label") {
    try {
      const b = document.querySelector(`.label-btn[data-label="${a.label}"]`);
      if (b) tick(b, "flash");
    } catch (err) {
      /* cosmetic */
    }
    labelCurrent(a.label);
  } else if (a.type === "prev") {
    if (S.idx > 0) goTo(S.idx - 1);
  } else if (a.type === "next") {
    if (S.idx < S.items.length - 1) goTo(S.idx + 1);
  } else if (a.type === "nextUnlabelled") {
    const n = L.nextUnlabelled(ids(), S.labels, S.idx);
    if (n >= 0 && n !== S.idx) goTo(n);
  } else if (a.type === "comment") {
    e.preventDefault();
    $("comment").focus();
  } else if (a.type === "guideline") {
    toggleGuideline();
  } else if (a.type === "escape") {
    leaveComment();
  }
}

const STACKED_MQ = window.matchMedia("(max-width: 1199.98px)");
const REDUCED_MQ = window.matchMedia("(prefers-reduced-motion: reduce)");
let atGuide = false;

function setGuideState(on) {
  atGuide = on;
  $("guideline-toggle").textContent = on ? "Back to item (G)" : "Guideline (G)";
}

function toggleGuideline() {
  const panel = $("guideline-panel");
  if (!STACKED_MQ.matches) {
    panel.hidden = !panel.hidden;
    setGuideState(false);
    return;
  }
  panel.hidden = false;
  const behavior = REDUCED_MQ.matches ? "auto" : "smooth";
  $(atGuide ? "main" : "guide").scrollIntoView({ behavior, block: "start" });
  setGuideState(!atGuide);
}

function downloadCsvBlob(csvText, filename) {
  const blob = new Blob([csvText], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename || "labels.csv";
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

function showExportConfirmationModal({ completed, total, missing }) {
  return new Promise((resolve) => {
    const modal = $("export-modal");
    if (!modal) {
      resolve(window.confirm(`You have completed ${completed} of ${total} labels. Download CSV now?`));
      return;
    }

    const compEl = $("export-modal-completed");
    const totEl = $("export-modal-total");
    const remEl = $("export-modal-remaining");
    const btnCountEl = $("export-modal-btn-count");
    const fillEl = $("export-modal-progress-fill");
    const btnConfirm = $("export-modal-confirm");
    const btnCancel = $("export-modal-cancel");

    if (compEl) compEl.textContent = completed;
    if (totEl) totEl.textContent = total;
    if (remEl) remEl.textContent = missing;
    if (btnCountEl) btnCountEl.textContent = completed;
    if (fillEl) {
      const pct = total > 0 ? Math.min(100, Math.max(0, Math.round((completed / total) * 100))) : 0;
      fillEl.style.width = `${pct}%`;
    }

    modal.hidden = false;

    function cleanup(result) {
      modal.hidden = true;
      window.removeEventListener("keydown", onKeyDown);
      modal.removeEventListener("click", onBackdrop);
      if (btnConfirm) btnConfirm.removeEventListener("click", onConfirm);
      if (btnCancel) btnCancel.removeEventListener("click", onCancel);
      resolve(result);
    }

    function onConfirm() { cleanup(true); }
    function onCancel() { cleanup(false); }
    function onBackdrop(e) {
      if (e.target === modal) cleanup(false);
    }
    function onKeyDown(e) {
      if (e.key === "Escape") {
        e.preventDefault();
        cleanup(false);
      } else if (e.key === "Enter") {
        e.preventDefault();
        cleanup(true);
      }
    }

    if (btnConfirm) btnConfirm.addEventListener("click", onConfirm);
    if (btnCancel) btnCancel.addEventListener("click", onCancel);
    modal.addEventListener("click", onBackdrop);
    window.addEventListener("keydown", onKeyDown);

    if (btnConfirm) btnConfirm.focus();
  });
}

async function exportNow() {
  const st = $("export-status");
  st.textContent = "Exporting...";
  try {
    const r = await api("POST", "/api/export", { allow_partial: false });
    if (r.ok) {
      st.textContent = `Exported ${r.data.rows} rows`;
      if (r.data.csv) {
        downloadCsvBlob(r.data.csv, r.data.filename);
        showToast(`Exported ${r.data.rows} labels to ${r.data.filename}!`, true);
        try { confetti(); } catch (_) {}
      }
      return;
    }

    if (r.status === 409) {
      const missing = r.data.missing || 0;
      const total = r.data.total || (S.items ? S.items.length : 200);
      const completed = r.data.completed !== undefined ? r.data.completed : Object.keys(S.labels).length;
      st.textContent = `${missing} item(s) still unlabelled (missing: ${missing})`;

      if (completed > 0) {
        const userWantsPartial = await showExportConfirmationModal({ completed, total, missing });
        if (userWantsPartial) {
          st.textContent = "Exporting completed labels...";
          const partialR = await api("POST", "/api/export", { allow_partial: true });
          if (partialR.ok && partialR.data.csv) {
            downloadCsvBlob(partialR.data.csv, partialR.data.filename);
            st.textContent = `Downloaded ${partialR.data.rows} completed rows (${missing} remaining)`;
            showToast(`Downloaded ${partialR.data.rows} completed labels!`, false);
          } else {
            st.textContent = partialR.data.error || "partial export failed";
            showToast("Failed to download CSV: " + (partialR.data.error || "server error"), false);
          }
        } else {
          showToast(`${missing} items remaining to complete full dataset.`, false);
        }
      } else {
        showToast("No items labelled yet. Label at least one item before exporting.", false);
      }
      return;
    }

    st.textContent = `${r.data.error || "export failed"}`;
    showToast("Export failed: " + (r.data.error || "unknown error"), false);
  } catch (e) {
    st.textContent = "export failed: server not reachable";
    showToast("Export failed: server not reachable", false);
  }
  st.title = st.textContent;
}

// ---- Screens & Browser History Navigation ----
function showAuthScreen(push = true) {
  $("consent-screen").hidden = true;
  $("auth-screen").hidden = false;
  $("profile-screen").hidden = true;
  $("item-screen").hidden = true;
  $("auth-error").textContent = "";
  $("auth-username").focus();
  if (push && window.location.hash !== "#/login") {
    history.replaceState({ screen: "auth" }, "", "#/login");
  }
}

function showItems(push = true) {
  $("consent-screen").hidden = true;
  $("auth-screen").hidden = true;
  $("profile-screen").hidden = true;
  $("item-screen").hidden = false;
  const n = L.nextUnlabelled(ids(), S.labels, -1);
  S.idx = n >= 0 ? n : 0;
  S.timerStart = Date.now();
  render();
  if (push) {
    if (window.location.hash === "#/profile") {
      history.pushState({ screen: "items" }, "", "#/workspace");
    } else if (window.location.hash !== "#/workspace") {
      history.replaceState({ screen: "items" }, "", "#/workspace");
    }
  }
}

async function loadState() {
  const r = await api("GET", "/api/state");
  if (r.status === 503) {
    // never show an empty workspace for a storage outage: it would invite relabelling
    setStatus(r.data.error || "storage unavailable, try again", true);
    showToast("Can't reach the label storage right now. Please reload in a minute; nothing is lost.", false);
    return;
  }
  S.rawItems = r.data.items || [];
  S.labels = r.data.labels || {};
  S.annotator = r.data.annotator_id;
  applyLanguageFilter();
  const n = L.nextUnlabelled(ids(), S.labels, -1);
  S.idx = n >= 0 ? n : 0;
  S.timerStart = Date.now();
  render();
  if (r.data.pending > 0) showSync(true, r.data.pending);
}

function applyLanguageFilter() {
  const scoped = L.filterItemsByActiveLanguage(S.rawItems, S.activeLanguage, S.selectedLanguages);
  const gated = L.gatePracticePhase(scoped, S.labels);
  S.items = gated.items;
  S.inPractice = gated.inPractice;
  S.practiceDone = gated.practiceDone;
  S.practiceTotal = gated.practiceTotal;
  $("grid").textContent = "";
  S.cellLabel = [];
  S.cellCur = -1;
  renderLangTabs();
}

function renderLangTabs() {
  const bar = $("lang-switch-bar");
  const container = $("lang-tabs");
  if (!bar || !container) return;
  if (!S.selectedLanguages || S.selectedLanguages.length <= 1) {
    bar.hidden = true;
    return;
  }
  bar.hidden = false;
  container.textContent = "";

  // Count items per chosen language with the same rule as the filter ("en" also counts en_dev/en_pilot)
  const counts = {};
  for (const code of S.selectedLanguages) {
    const c = code.toLowerCase();
    counts[c] = S.rawItems.filter((it) => L.languageMatches(it.language, c)).length;
  }

  const totalSelected = S.rawItems.filter((it) =>
    S.selectedLanguages.some((x) => L.languageMatches(it.language, x))
  ).length;

  // "All" tab
  const allBtn = document.createElement("button");
  allBtn.type = "button";
  allBtn.className = "lang-tab" + (S.activeLanguage === "all" ? " active" : "");
  allBtn.append("All ");
  const allCountSpan = document.createElement("span");
  allCountSpan.className = "count";
  allCountSpan.textContent = totalSelected;
  allBtn.append(allCountSpan);
  allBtn.addEventListener("click", () => switchActiveLanguage("all"));
  container.append(allBtn);

  // Per-language tabs
  S.selectedLanguages.forEach((code) => {
    const c = code.toLowerCase();
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "lang-tab" + (S.activeLanguage === c ? " active" : "");
    btn.append(`${code.toUpperCase()} `);
    const countSpan = document.createElement("span");
    countSpan.className = "count";
    countSpan.textContent = counts[c] || 0;
    btn.append(countSpan);
    btn.addEventListener("click", () => switchActiveLanguage(c));
    container.append(btn);
  });
}

function switchActiveLanguage(code) {
  S.activeLanguage = code;
  applyLanguageFilter();
  const n = L.nextUnlabelled(ids(), S.labels, -1);
  S.idx = n >= 0 ? n : 0;
  S.timerStart = Date.now();
  render();
}

// ---- Authentication UI & Handlers ----
function setAuthMode(mode) {
  S.authMode = mode;
  $("tab-login").classList.toggle("active", mode === "login");
  $("tab-signup").classList.toggle("active", mode === "signup");
  $("tab-login").setAttribute("aria-selected", mode === "login");
  $("tab-signup").setAttribute("aria-selected", mode === "signup");
  $("auth-submit").textContent = mode === "login" ? "Log In" : "Sign Up";
  $("signup-consent").hidden = mode !== "signup";
  updateAuthSubmit();
  $("auth-switch-prompt").textContent = mode === "login" ? "Don't have an account?" : "Already have an account?";
  $("auth-switch-btn").textContent = mode === "login" ? "Sign up here" : "Log in here";
  $("auth-error").textContent = "";
}

// Sign Up stays disabled until the consent box is ticked; Log In is never gated.
function updateAuthSubmit() {
  $("auth-submit").disabled = S.authMode === "signup" && !$("consent-check").checked;
}
$("consent-check").addEventListener("change", updateAuthSubmit);

// ---- Consent text (one file the team replaces: /consent.html) ----
async function loadConsent() {
  try {
    const [page, ver] = await Promise.all([fetch("/consent.html"), api("GET", "/api/consent")]);
    const doc = new DOMParser().parseFromString(await page.text(), "text/html");
    const section = doc.getElementById("consent");
    if (!section || !ver.ok) throw new Error("consent unavailable");
    S.consentVersion = ver.data.consent_version;
    const agree = section.querySelector("#consent-agree");  // checkbox wording lives in the same file
    if (agree) for (const el of document.querySelectorAll(".consent-label span")) el.textContent = agree.textContent;
    for (const id of ["consent-text", "consent-screen-text"]) {
      $(id).textContent = "";
      $(id).append(document.importNode(section, true));
    }
  } catch (e) {
    $("auth-error").textContent = "Could not load the consent text. Please reload the page.";
  }
}

const needsConsent = () => !!S.user && S.user.consent_version !== S.consentVersion;

const consentCheck = $("consent-screen-check");

function showConsentScreen() {
  for (const id of ["auth-screen", "profile-screen", "item-screen"]) $(id).hidden = true;
  consentCheck.checked = false;
  $("consent-accept").disabled = true;
  $("consent-error").textContent = "";
  $("consent-screen").hidden = false;
  consentCheck.focus();
}

consentCheck.addEventListener("change", () => {
  $("consent-accept").disabled = !consentCheck.checked;
});

$("consent-accept").addEventListener("click", async () => {
  $("consent-accept").disabled = true;
  const r = await api("POST", "/api/auth/consent", { consent: true, consent_version: S.consentVersion });
  if (!r.ok) {
    $("consent-error").textContent = r.data.error || "Could not save your consent. Please try again.";
    $("consent-accept").disabled = !consentCheck.checked;
    return;
  }
  S.user.consent_version = S.consentVersion;
  await enterApp();
});

$("consent-logout").addEventListener("click", () => {
  clearToken();
  S.user = null;
  showAuthScreen(true);
});

// After login/signup/consent: pick languages first if none, else go to the workspace.
async function enterApp() {
  if (!S.selectedLanguages.length) {
    await openProfileScreen(true);
  } else {
    await loadState();
    showItems(true);
  }
}

$("tab-login").addEventListener("click", () => setAuthMode("login"));
$("tab-signup").addEventListener("click", () => setAuthMode("signup"));
$("auth-switch-btn").addEventListener("click", () => setAuthMode(S.authMode === "login" ? "signup" : "login"));

$("auth-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("auth-error").textContent = "";
  const username = $("auth-username").value.trim();
  const password = $("auth-password").value;
  const remember = $("auth-remember") ? $("auth-remember").checked : false;
  const signup = S.authMode === "signup";
  if (signup && !$("consent-check").checked) return;
  const endpoint = signup ? "/api/auth/signup" : "/api/auth/login";

  // Show spinner on button immediately so the UI feels responsive
  const submitBtn = $("auth-submit");
  const originalText = submitBtn.textContent;
  submitBtn.classList.add("loading");
  submitBtn.disabled = true;

  let r;
  try {
    r = await api("POST", endpoint, signup
      ? { username, password, consent: true, consent_version: S.consentVersion }
      : { username, password });
  } finally {
    submitBtn.classList.remove("loading");
    submitBtn.textContent = originalText;
    updateAuthSubmit();
  }

  if (!r.ok) {
    $("auth-error").textContent = r.data.error || "Authentication failed";
    return;
  }

  setToken(r.data.token, remember);
  S.user = r.data.user;
  S.selectedLanguages = S.user.languages || [];

  if (needsConsent()) showConsentScreen();
  else await enterApp();
});

// ---- Profile Screen & Language Management Handlers ----
async function openProfileScreen(push = true) {
  $("consent-screen").hidden = true;
  $("auth-screen").hidden = true;
  $("item-screen").hidden = true;
  $("profile-screen").hidden = false;
  $("lang-error").textContent = "";

  if (push && window.location.hash !== "#/profile") {
    history.pushState({ screen: "profile" }, "", "#/profile");
  }

  if (S.user) {
    const uname = S.user.username || "User";
    const initial = uname.charAt(0).toUpperCase();
    if ($("profile-large-avatar")) $("profile-large-avatar").textContent = initial;
    if ($("profile-avatar-initial")) $("profile-avatar-initial").textContent = initial;
    if ($("profile-username-heading")) $("profile-username-heading").textContent = uname;
    if ($("profile-role-badge")) $("profile-role-badge").textContent = S.user.role === "admin" ? "Admin" : "Annotator";
    if ($("profile-id-badge")) $("profile-id-badge").textContent = `ID: ${S.annotator || S.user.id || "-"}`;
    if ($("profile-admin-link-wrapper")) {
      $("profile-admin-link-wrapper").hidden = S.user.role !== "admin";
    }
  }

  // Session and progress statistics
  if ($("profile-session-count")) $("profile-session-count").textContent = S.session;
  const allIds = S.rawItems.length ? S.rawItems.map((i) => i.item_id) : ids();
  const totalDone = L.progress(allIds, S.labels).done;
  if ($("profile-total-count")) $("profile-total-count").textContent = totalDone;
  if ($("profile-langs-count")) $("profile-langs-count").textContent = S.selectedLanguages.length;

  // If user has no languages selected (e.g. brand new user), hide back button so they pick languages first
  if ($("profile-back-btn")) {
    $("profile-back-btn").hidden = !S.selectedLanguages.length;
  }

  // Load available languages from API if not yet cached
  if (!S.availableLanguages.length) {
    const r = await api("GET", "/api/languages");
    S.availableLanguages = r.ok && r.data.available ? r.data.available : [];
  }

  const container = $("lang-grid");
  container.textContent = "";

  S.availableLanguages.forEach((lang) => {
    const label = document.createElement("label");
    label.className = "lang-item";

    const chk = document.createElement("input");
    chk.type = "checkbox";
    chk.value = lang.code;
    chk.checked = S.selectedLanguages.includes(lang.code);
    chk.addEventListener("change", updateLangSummary);

    const codeBadge = document.createElement("span");
    codeBadge.className = "lang-code";
    codeBadge.textContent = lang.code;

    const nameSpan = document.createElement("span");
    nameSpan.className = "lang-name";
    nameSpan.textContent = lang.name;

    label.append(chk, codeBadge, nameSpan);
    container.append(label);
  });

  updateLangSummary();
}

function updateLangSummary() {
  const selected = getCheckedLanguages();
  $("lang-selected-summary").textContent = `${selected.length} selected`;
}

function getCheckedLanguages() {
  return [...$("lang-grid").querySelectorAll("input[type=checkbox]:checked")].map((el) => el.value);
}

$("lang-select-all").addEventListener("click", () => {
  $("lang-grid").querySelectorAll("input[type=checkbox]").forEach((c) => (c.checked = true));
  updateLangSummary();
});

$("lang-clear-all").addEventListener("click", () => {
  $("lang-grid").querySelectorAll("input[type=checkbox]").forEach((c) => (c.checked = false));
  updateLangSummary();
});

$("lang-submit").addEventListener("click", async () => {
  const langs = getCheckedLanguages();
  if (!langs.length) {
    $("lang-error").textContent = "Please select at least one language to proceed.";
    return;
  }
  $("lang-error").textContent = "";

  const r = await api("POST", "/api/user/languages", { languages: langs });
  if (!r.ok) {
    $("lang-error").textContent = r.data.error || "Failed to save language preferences";
    return;
  }

  S.selectedLanguages = r.data.languages;
  if (S.user) S.user.languages = r.data.languages;

  await loadState();
  showToast("Language preferences saved!", false);
  showItems(true);
});

// Profile screen navigation
if ($("profile-btn")) {
  $("profile-btn").addEventListener("click", () => openProfileScreen(true));
}
if ($("profile-back-btn")) {
  $("profile-back-btn").addEventListener("click", () => {
    if (window.location.hash === "#/profile" && history.length > 1) {
      history.back();
    } else {
      showItems(true);
    }
  });
}

// Browser Back / Return navigation handler
window.addEventListener("popstate", () => {
  const hash = window.location.hash;
  if (!S.user) {
    showAuthScreen(false);
    return;
  }
  if (hash === "#/profile") {
    openProfileScreen(false);
  } else {
    // When returning from profile, show items without extra history push
    showItems(false);
  }
});

// Logout
$("logout-btn").addEventListener("click", () => {
  clearToken();
  S.user = null;
  S.selectedLanguages = [];
  showAuthScreen(true);
});

// Other event listeners
for (const b of document.querySelectorAll(".label-btn")) {
  b.addEventListener("click", () => labelCurrent(b.dataset.label));
}
$("comment").addEventListener("input", saveDraft);
$("guideline-toggle").addEventListener("click", toggleGuideline);
$("guide-back").addEventListener("click", () => {
  if (atGuide) toggleGuideline();
  else {
    setGuideState(true);
    toggleGuideline();
  }
});
STACKED_MQ.addEventListener("change", () => {
  setGuideState(false);
  if (STACKED_MQ.matches) $("guideline-panel").hidden = false;
});
function navPrev() {
  if (S.idx > 0) goTo(S.idx - 1);
}
function navNext() {
  if (S.idx < S.items.length - 1) goTo(S.idx + 1);
}
if ($("prev-btn")) $("prev-btn").addEventListener("click", navPrev);
if ($("action-prev-btn")) $("action-prev-btn").addEventListener("click", navPrev);
if ($("next-btn")) $("next-btn").addEventListener("click", navNext);
if ($("action-next-btn")) $("action-next-btn").addEventListener("click", navNext);

$("export-btn").addEventListener("click", exportNow);
document.addEventListener("keydown", onKey);

// Dismiss the loading splash screen (fade it out)
function hideSplash() {
  const splash = document.getElementById("app-loading");
  if (splash) {
    splash.classList.add("hidden");
    // remove from DOM after transition so it doesn't block clicks
    splash.addEventListener("transitionend", () => splash.remove(), { once: true });
  }
}

// Initial application startup
async function init() {
  loadGuide();
  await loadConsent();
  const token = getToken();
  if (!token) {
    hideSplash();
    showAuthScreen(false);
    return;
  }

  const r = await api("GET", "/api/auth/me");
  if (!r.ok || !r.data.user) {
    clearToken();
    hideSplash();
    showAuthScreen(false);
    return;
  }

  S.user = r.data.user;
  S.selectedLanguages = S.user.languages || [];

  if (needsConsent()) {
    hideSplash();
    showConsentScreen();
  } else if (!S.selectedLanguages.length) {
    // User logged in but has not picked languages yet
    hideSplash();
    await openProfileScreen(true);
  } else if (window.location.hash === "#/profile") {
    await loadState();
    hideSplash();
    await openProfileScreen(false);
  } else {
    // Load state before hiding splash so workspace is fully populated upon reveal
    await loadState();
    hideSplash();
    showItems(false);
  }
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
