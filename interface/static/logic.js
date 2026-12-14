// Pure helpers shared by the page and the Node tests. No DOM access.
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.Logic = api;
})(typeof window !== "undefined" ? window : this, function () {
  const CLASSES = ["faithful", "hallucination", "uncertain"];

  function nextUnlabelled(ids, labels, fromIndex) {
    for (let k = 1; k <= ids.length; k++) {
      const i = (fromIndex + k) % ids.length;
      if (!(ids[i] in labels)) return i;
    }
    return -1;
  }

  function historyTurns(history) {
    if (history === "") return [];
    const parts = history.split("\n");
    return parts.map((text, i) => ({ role: (parts.length - 1 - i) % 2 === 0 ? "User" : "Bot", text }));
  }

  function keyAction(key) {
    if (key === "1" || key === "2" || key === "3") return { type: "label", label: CLASSES[Number(key) - 1] };
    const k = typeof key === "string" ? key.toLowerCase() : "";
    const map = { arrowleft: "prev", arrowright: "next", u: "nextUnlabelled", c: "comment", g: "guideline", escape: "escape" };
    return Object.prototype.hasOwnProperty.call(map, k) ? { type: map[k] } : null;
  }

  function progress(ids, labels) {
    const done = ids.filter((id) => id in labels).length;
    const total = ids.length;
    return { done, total, percent: total ? Math.floor((100 * done) / total) : 0 };
  }

  function clampDelta(seconds) {
    if (typeof seconds !== "number" || Number.isNaN(seconds) || seconds < 0) return 0;
    return Math.min(3600, Math.round(seconds * 10) / 10);
  }

  const MILESTONES = [10, 25, 50, 100, 150, 200];
  // Messages are about effort and time only: never a label, never a "good answer" (would bias the labeller).
  const MILESTONE_MSGS = {
    10: "10 down. Warm-up complete.",
    25: "25 items done. A quarter of the way to 100, and you are in a groove.",
    50: "50 items. Time to stretch your shoulders and sip some water.",
    100: "100 items done. Halfway through a full set of 200, nicely paced.",
    150: "150 items. The finish line is getting closer.",
    200: "200 items. A full double-century of careful reading.",
    done: "All items done. Time to export and take a well-earned break.",
  };
  const QUIPS = [
    "Careful reading beats fast reading. Take your time.",
    "Quick stretch? Your neck will thank you.",
    "Fun fact: blinking less while reading screens dries your eyes. Blink on purpose.",
    "Steady pace. No rush, no pressure.",
    "A sip of water now is a gift to your future self.",
    "Look at something far away for 20 seconds to rest your eyes.",
    "Every item you finish is one less to do. Simple maths.",
    "Your attention is the most valuable tool in this project.",
    "Tip: a short walk resets your focus better than another coffee.",
  ];

  function milestoneCrossed(before, after, total) {
    let best = null;
    for (const m of [...MILESTONES, total]) {
      if (m <= total && before < m && m <= after && (best === null || m > best)) best = m;
    }
    return best;
  }

  function milestoneMessage(m, total) {
    if (m === total) return MILESTONE_MSGS.done;
    if (Object.prototype.hasOwnProperty.call(MILESTONE_MSGS, m) && m !== "done") return MILESTONE_MSGS[m];
    return "Another milestone reached. Keep going at your own pace.";
  }

  function quipFor(done) {
    if (!(done > 0) || done % 15 !== 0 || MILESTONES.includes(done)) return null;
    return QUIPS[(done / 15) % QUIPS.length];
  }

  // "saved" only once the server confirmed it AND nothing of this user is still queued for Supabase
  function saveStatus(synced, pending) {
    const n = pending > 0 ? pending : 0;
    if (synced && n === 0) return { text: "saved", cls: "ok" };
    return { text: `Not saved to server yet, retrying (${Math.max(n, 1)})`, cls: "warn" };
  }

  // a chosen code covers items of that language and its sheets: "en" -> en, en_dev, en_pilot.
  // app.py language_matches() is the same rule (export must count what the screen shows).
  function languageMatches(itemLanguage, code) {
    const lang = String(itemLanguage || "").toLowerCase().trim();
    const c = String(code || "").toLowerCase().trim();
    return !!c && (lang === c || lang.startsWith(c + "_"));
  }

  function filterItemsByLanguages(items, languages) {
    if (!languages || !Array.isArray(languages) || languages.length === 0) return items;
    const filtered = items.filter((it) => it && languages.some((c) => languageMatches(it.language, c)));
    return filtered.length > 0 ? filtered : items;
  }

  function filterItemsByActiveLanguage(items, activeLanguage, selectedLanguages) {
    if (!items || !items.length) return [];
    if (!activeLanguage || activeLanguage === "all") {
      return filterItemsByLanguages(items, selectedLanguages);
    }
    return items.filter((it) => it && languageMatches(it.language, activeLanguage));
  }

  // Compulsory practice gate: if any practice items exist in scope and are not all labelled,
  // only the practice items are returned; once all practice items are done, main items unlock.
  function gatePracticePhase(items, labels) {
    const list = Array.isArray(items) ? items : [];
    const lab = labels || {};
    const practice = list.filter((it) => it && it.is_practice);
    if (!practice.length) {
      return { inPractice: false, items: list, practiceDone: 0, practiceTotal: 0 };
    }
    const practiceDone = practice.filter((it) => it.item_id in lab).length;
    if (practiceDone < practice.length) {
      return { inPractice: true, items: practice, practiceDone, practiceTotal: practice.length };
    }
    const main = list.filter((it) => it && !it.is_practice);
    return {
      inPractice: false,
      items: main.length ? main : list,
      practiceDone,
      practiceTotal: practice.length,
    };
  }

  function normalTheme(v) {
    return v === "light" ? "light" : "dark";
  }

  function nextTheme(t) {
    return normalTheme(t) === "light" ? "dark" : "light";
  }

  return { normalTheme, nextTheme, CLASSES, nextUnlabelled, historyTurns, keyAction, progress, clampDelta, MILESTONES, MILESTONE_MSGS, QUIPS, milestoneCrossed, milestoneMessage, quipFor, saveStatus, languageMatches, filterItemsByLanguages, filterItemsByActiveLanguage, gatePracticePhase };
});
