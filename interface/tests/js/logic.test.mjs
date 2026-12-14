import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const L = createRequire(import.meta.url)("../../static/logic.js");
const ids = ["a", "b", "c", "d"];

test("CLASSES lists the three labels in key order", () => {
  assert.deepEqual([...L.CLASSES], ["faithful", "hallucination", "uncertain"]);
});

test("nextUnlabelled returns the next unlabelled index after the current one", () => {
  assert.equal(L.nextUnlabelled(ids, { a: {}, c: {} }, 0), 1);
  assert.equal(L.nextUnlabelled(ids, {}, 1), 2);
});

test("nextUnlabelled skips labelled items", () => {
  assert.equal(L.nextUnlabelled(ids, { b: {}, c: {} }, 0), 3);
});

test("nextUnlabelled wraps around past the end", () => {
  assert.equal(L.nextUnlabelled(ids, { c: {}, d: {} }, 2), 0);
  assert.equal(L.nextUnlabelled(ids, { b: {} }, 3), 0);
});

test("nextUnlabelled never picks the current item while another is unlabelled", () => {
  assert.equal(L.nextUnlabelled(ids, { b: {}, c: {}, d: {} }, 1), 0);
  assert.equal(L.nextUnlabelled(ids, {}, 2), 3);
});

test("nextUnlabelled returns the current index when it is the only unlabelled item", () => {
  assert.equal(L.nextUnlabelled(ids, { a: {}, b: {}, d: {} }, 2), 2);
});

test("nextUnlabelled returns -1 when everything is labelled", () => {
  assert.equal(L.nextUnlabelled(ids, { a: {}, b: {}, c: {}, d: {} }, 1), -1);
  assert.equal(L.nextUnlabelled([], {}, 0), -1);
});

test("historyTurns of an empty string is an empty list", () => {
  assert.deepEqual(L.historyTurns(""), []);
});

test("historyTurns with one turn is a single User turn", () => {
  assert.deepEqual(L.historyTurns("hi"), [{ role: "User", text: "hi" }]);
});

test("historyTurns with three turns is User, Bot, User in original order", () => {
  assert.deepEqual(L.historyTurns("a\nb\nc"), [
    { role: "User", text: "a" }, { role: "Bot", text: "b" }, { role: "User", text: "c" }]);
});

test("historyTurns with two turns is Bot, User (roles counted from the end)", () => {
  assert.deepEqual(L.historyTurns("a\nb"), [{ role: "Bot", text: "a" }, { role: "User", text: "b" }]);
});

test("historyTurns with four turns alternates back to Bot at the start", () => {
  assert.deepEqual(L.historyTurns("a\nb\nc\nd").map((t) => t.role), ["Bot", "User", "Bot", "User"]);
});

test("keyAction maps 1/2/3 to the three labels", () => {
  assert.deepEqual(L.keyAction("1"), { type: "label", label: "faithful" });
  assert.deepEqual(L.keyAction("2"), { type: "label", label: "hallucination" });
  assert.deepEqual(L.keyAction("3"), { type: "label", label: "uncertain" });
});

test("keyAction maps arrows and Escape", () => {
  assert.deepEqual(L.keyAction("ArrowLeft"), { type: "prev" });
  assert.deepEqual(L.keyAction("ArrowRight"), { type: "next" });
  assert.deepEqual(L.keyAction("Escape"), { type: "escape" });
});

test("keyAction letters work in lower and upper case", () => {
  for (const [k, type] of [["u", "nextUnlabelled"], ["c", "comment"], ["g", "guideline"]]) {
    assert.deepEqual(L.keyAction(k), { type });
    assert.deepEqual(L.keyAction(k.toUpperCase()), { type });
  }
});

test("keyAction returns null for unknown keys", () => {
  for (const k of ["4", "0", "x", "Enter", " ", "", "ArrowUp", "11", undefined]) {
    assert.equal(L.keyAction(k), null, String(k));
  }
});

test("progress counts labelled ids and floors the percentage", () => {
  assert.deepEqual(L.progress(ids, { a: {} }), { done: 1, total: 4, percent: 25 });
  assert.deepEqual(L.progress(["a", "b", "c"], { a: {} }), { done: 1, total: 3, percent: 33 });
  assert.deepEqual(L.progress(ids, { a: {}, b: {}, c: {}, d: {} }), { done: 4, total: 4, percent: 100 });
  assert.deepEqual(L.progress(ids, {}), { done: 0, total: 4, percent: 0 });
});

test("progress with no items is 0 / 0 / 0 percent", () => {
  assert.deepEqual(L.progress([], {}), { done: 0, total: 0, percent: 0 });
});

test("clampDelta turns negative, NaN and missing values into 0", () => {
  assert.equal(L.clampDelta(-5), 0);
  assert.equal(L.clampDelta(NaN), 0);
  assert.equal(L.clampDelta(undefined), 0);
});

test("clampDelta caps at 3600", () => {
  assert.equal(L.clampDelta(5000), 3600);
  assert.equal(L.clampDelta(3600.04), 3600);
  assert.equal(L.clampDelta(Infinity), 3600);
  assert.equal(L.clampDelta(3600), 3600);
});

test("clampDelta rounds to one decimal", () => {
  assert.equal(L.clampDelta(1.26), 1.3);
  assert.equal(L.clampDelta(1.24), 1.2);
  assert.equal(L.clampDelta(0), 0);
  assert.equal(L.clampDelta(12), 12);
});

// ---- v2: milestones and quips ----
const BANNED = ["faithful", "hallucinat", "uncertain", "correct", "wrong", "right answer"];
const neutral = (s, where) => {
  assert.equal(typeof s, "string", where);
  assert.ok(s.trim().length > 0, where + " is empty");
  for (const b of BANNED) assert.ok(!s.toLowerCase().includes(b), `${where} contains "${b}": ${s}`);
};

test("MILESTONES is the fixed list", () => {
  assert.deepEqual([...L.MILESTONES], [10, 25, 50, 100, 150, 200]);
});

test("milestoneCrossed fires at every threshold when total is 200", () => {
  for (const m of L.MILESTONES) {
    assert.equal(L.milestoneCrossed(m - 1, m, 200), m, `at ${m}`);
    assert.equal(L.milestoneCrossed(m, m + 1, 200), null, `just past ${m}`);
  }
});

test("milestoneCrossed is null between thresholds", () => {
  for (const [b, a] of [[0, 1], [1, 2], [9, 9], [10, 11], [11, 12], [24, 24], [26, 27], [51, 52], [101, 102], [199, 199]]) {
    assert.equal(L.milestoneCrossed(b, a, 200), null, `${b}->${a}`);
  }
});

test("milestoneCrossed returns the largest milestone on a jump", () => {
  assert.equal(L.milestoneCrossed(0, 30, 200), 25);
  assert.equal(L.milestoneCrossed(0, 200, 200), 200);
  assert.equal(L.milestoneCrossed(5, 60, 200), 50);
  assert.equal(L.milestoneCrossed(9, 100, 200), 100);
  assert.equal(L.milestoneCrossed(49, 150, 200), 150);
});

test("milestoneCrossed ignores relabels and backwards moves", () => {
  for (const m of [0, 10, 25, 50, 100, 200]) assert.equal(L.milestoneCrossed(m, m, 200), null);
  assert.equal(L.milestoneCrossed(10, 9, 200), null);
  assert.equal(L.milestoneCrossed(200, 0, 200), null);
});

test("milestoneCrossed counts total as a milestone and ignores milestones above total", () => {
  assert.equal(L.milestoneCrossed(9, 10, 10), 10);
  assert.equal(L.milestoneCrossed(8, 9, 10), null);
  assert.equal(L.milestoneCrossed(24, 25, 30), 25);
  assert.equal(L.milestoneCrossed(29, 30, 30), 30);
  assert.equal(L.milestoneCrossed(25, 29, 30), null);
  assert.equal(L.milestoneCrossed(9, 10, 30), 10);
  assert.equal(L.milestoneCrossed(0, 30, 30), 30);
  assert.equal(L.milestoneCrossed(36, 37, 37), 37);
  assert.equal(L.milestoneCrossed(0, 5, 5), 5);
});

test("MILESTONE_MSGS has a neutral message for every milestone and for done", () => {
  for (const m of L.MILESTONES) neutral(L.MILESTONE_MSGS[m], `MILESTONE_MSGS[${m}]`);
  neutral(L.MILESTONE_MSGS.done, "MILESTONE_MSGS.done");
  for (const v of Object.values(L.MILESTONE_MSGS)) neutral(v, "MILESTONE_MSGS value");
});

test("milestoneMessage picks done for total, else the milestone text, else a generic one", () => {
  assert.equal(L.milestoneMessage(200, 200), L.MILESTONE_MSGS.done);
  assert.equal(L.milestoneMessage(37, 37), L.MILESTONE_MSGS.done);
  assert.equal(L.milestoneMessage(10, 200), L.MILESTONE_MSGS[10]);
  assert.equal(L.milestoneMessage(100, 200), L.MILESTONE_MSGS[100]);
  neutral(L.milestoneMessage(37, 200), "generic");
  for (const t of [200, 37]) for (const m of [...L.MILESTONES, t]) neutral(L.milestoneMessage(m, t), `milestoneMessage(${m},${t})`);
});

test("QUIPS has at least 8 neutral, distinct strings", () => {
  assert.ok(Array.isArray(L.QUIPS) && L.QUIPS.length >= 8);
  for (const q of L.QUIPS) neutral(q, "quip");
  assert.equal(new Set(L.QUIPS).size, L.QUIPS.length);
});

test("quipFor is null at 0, negatives and off-cadence counts", () => {
  for (const d of [0, -15, 1, 14, 16, 29, 31, 44]) assert.equal(L.quipFor(d), null, String(d));
});

test("quipFor is null on milestone counts even when divisible by 15", () => {
  assert.equal(L.quipFor(150), null);
  for (const m of L.MILESTONES) assert.equal(L.quipFor(m), null, String(m));
});

test("quipFor picks QUIPS[(done/15) % length] every 15 saves", () => {
  for (const d of [15, 30, 45, 60, 75, 90, 105, 120, 135, 165, 180, 195]) {
    assert.equal(L.quipFor(d), L.QUIPS[(d / 15) % L.QUIPS.length], String(d));
  }
});

test("quipFor is deterministic", () => {
  for (const d of [15, 30, 45, 60]) assert.equal(L.quipFor(d), L.quipFor(d));
});

test("filterItemsByLanguages filters matching language codes", () => {
  const items = [
    { item_id: "1", language: "en" },
    { item_id: "2", language: "es" },
    { item_id: "3", language: "fr" },
  ];
  assert.deepEqual(L.filterItemsByLanguages(items, ["en"]), [{ item_id: "1", language: "en" }]);
  assert.deepEqual(L.filterItemsByLanguages(items, ["es", "fr"]), [
    { item_id: "2", language: "es" },
    { item_id: "3", language: "fr" },
  ]);
  // Fallback to all items if none match or empty list
  assert.deepEqual(L.filterItemsByLanguages(items, []), items);
  assert.deepEqual(L.filterItemsByLanguages(items, ["de"]), items);
});

test("filterItemsByActiveLanguage switches specific language or all", () => {
  const items = [
    { item_id: "1", language: "en" },
    { item_id: "2", language: "es" },
    { item_id: "3", language: "es" },
    { item_id: "4", language: "fr" },
  ];
  // 'en' specifically
  assert.deepEqual(L.filterItemsByActiveLanguage(items, "en", ["en", "es"]), [
    { item_id: "1", language: "en" },
  ]);
  // 'es' specifically
  assert.deepEqual(L.filterItemsByActiveLanguage(items, "es", ["en", "es"]), [
    { item_id: "2", language: "es" },
    { item_id: "3", language: "es" },
  ]);
  // 'all' uses selectedLanguages
  assert.deepEqual(L.filterItemsByActiveLanguage(items, "all", ["en", "es"]), [
    { item_id: "1", language: "en" },
    { item_id: "2", language: "es" },
    { item_id: "3", language: "es" },
  ]);
});

// ---- v7: theme helpers ----
test("normalTheme returns light only for the exact string light", () => {
  assert.equal(L.normalTheme("light"), "light");
  assert.equal(L.normalTheme("dark"), "dark");
});

test("normalTheme falls back to dark for null, undefined, wrong case and garbage", () => {
  for (const v of [null, undefined, "LIGHT", "Light", "", " light", "blue", 5, {}, []]) {
    assert.equal(L.normalTheme(v), "dark", String(v));
  }
});

test("nextTheme flips light to dark and dark to light", () => {
  assert.equal(L.nextTheme("light"), "dark");
  assert.equal(L.nextTheme("dark"), "light");
});

test("nextTheme treats unknown input as dark and so returns light", () => {
  for (const v of [null, undefined, "LIGHT", "garbage"]) assert.equal(L.nextTheme(v), "light", String(v));
});

test("nextTheme applied twice returns the normalised starting theme", () => {
  for (const v of ["light", "dark", null, "x"]) assert.equal(L.nextTheme(L.nextTheme(v)), L.normalTheme(v));
});

// ---- v7: fun layer unchanged ----
test("fun layer exports MILESTONES, MILESTONE_MSGS, QUIPS and the three helpers", () => {
  assert.deepEqual([...L.MILESTONES], [10, 25, 50, 100, 150, 200]);
  assert.equal(typeof L.milestoneCrossed, "function");
  assert.equal(typeof L.milestoneMessage, "function");
  assert.equal(typeof L.quipFor, "function");
  assert.ok(Array.isArray(L.QUIPS) && L.QUIPS.length > 0);
  for (const m of L.MILESTONES) assert.equal(typeof L.MILESTONE_MSGS[m], "string");
});

test("milestone and quip messages never mention a label", () => {
  const all = [...Object.values(L.MILESTONE_MSGS), ...L.QUIPS].join(" ").toLowerCase();
  for (const w of ["faithful", "hallucination", "uncertain"]) assert.ok(!all.includes(w), w);
});

test("quipFor is deterministic and returns a string from QUIPS", () => {
  assert.equal(L.quipFor(15), L.quipFor(15));
  assert.ok(L.QUIPS.includes(L.quipFor(15)));
});

// ---- v9: save status wording ----
test("saveStatus says Saved only when the server confirmed the write", () => {
  assert.deepEqual(L.saveStatus(true, 0), { text: "saved", cls: "ok" });
});

test("saveStatus warns with the pending count when Supabase has not got it yet", () => {
  assert.deepEqual(L.saveStatus(false, 1), { text: "Not saved to server yet, retrying (1)", cls: "warn" });
  assert.deepEqual(L.saveStatus(false, 4), { text: "Not saved to server yet, retrying (4)", cls: "warn" });
});

test("saveStatus warns when an older label is still queued even if this one synced", () => {
  assert.deepEqual(L.saveStatus(true, 2), { text: "Not saved to server yet, retrying (2)", cls: "warn" });
});

test("saveStatus treats a missing pending count as zero", () => {
  assert.deepEqual(L.saveStatus(true, undefined), { text: "saved", cls: "ok" });
});

// ---- v9: one language rule for screen and server ----
test("plain English covers every English sheet (en_dev and en_pilot)", () => {
  const items = [{ item_id: "d", language: "en_dev" }, { item_id: "p", language: "en_pilot" }, { item_id: "u", language: "ur" }];
  assert.deepEqual(L.filterItemsByLanguages(items, ["en"]).map((i) => i.item_id), ["d", "p"]);
  assert.deepEqual(L.filterItemsByLanguages(items, ["en_pilot"]).map((i) => i.item_id), ["p"]);
});

test("languageMatches: exact code or code_sheet, nothing looser", () => {
  assert.equal(L.languageMatches("en_dev", "en"), true);
  assert.equal(L.languageMatches("en", "en"), true);
  assert.equal(L.languageMatches("en_dev", "en_dev"), true);
  assert.equal(L.languageMatches("en_dev", "en_pilot"), false);
  assert.equal(L.languageMatches("ne", "en"), false);
  assert.equal(L.languageMatches("eng", "en"), false);
});

// ---- compulsory practice phase gating ----
test("gatePracticePhase locks main items until every practice item is labelled", () => {
  const items = [
    { item_id: "FD-UR-PRACTICE-1", language: "ur", is_practice: true },
    { item_id: "FD-UR-PRACTICE-2", language: "ur", is_practice: true },
    { item_id: "FD-UR-10", language: "ur", is_practice: false },
    { item_id: "FD-UR-11", language: "ur", is_practice: false },
  ];
  const g0 = L.gatePracticePhase(items, {});
  assert.equal(g0.inPractice, true);
  assert.equal(g0.practiceDone, 0);
  assert.equal(g0.practiceTotal, 2);
  assert.deepEqual(g0.items.map((i) => i.item_id), ["FD-UR-PRACTICE-1", "FD-UR-PRACTICE-2"]);

  const g1 = L.gatePracticePhase(items, { "FD-UR-PRACTICE-1": { label: "faithful" } });
  assert.equal(g1.inPractice, true);
  assert.equal(g1.practiceDone, 1);
  assert.deepEqual(g1.items.map((i) => i.item_id), ["FD-UR-PRACTICE-1", "FD-UR-PRACTICE-2"]);

  const g2 = L.gatePracticePhase(items, {
    "FD-UR-PRACTICE-1": { label: "faithful" },
    "FD-UR-PRACTICE-2": { label: "uncertain" },
  });
  assert.equal(g2.inPractice, false);
  assert.equal(g2.practiceDone, 2);
  assert.deepEqual(g2.items.map((i) => i.item_id), ["FD-UR-10", "FD-UR-11"]);
});

test("gatePracticePhase passes through unchanged when no practice items exist", () => {
  const items = [{ item_id: "D1", language: "en_dev" }, { item_id: "D2", language: "en_dev" }];
  const g = L.gatePracticePhase(items, {});
  assert.equal(g.inPractice, false);
  assert.equal(g.practiceTotal, 0);
  assert.deepEqual(g.items, items);
});
