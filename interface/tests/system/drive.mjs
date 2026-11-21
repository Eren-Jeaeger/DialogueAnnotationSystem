// Drives the labelling UI in headless Chrome/Edge over CDP with real key events. Node 24, no dependencies.
// Usage: node drive.mjs --url URL --phase 1|2 --out DIR --total N [--xss-id ID]
import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const COMMENT = 'Looks fine, "mostly" \u2014 \u0627\u0631\u062f\u0648 \u{1F600}'; // keep in sync with test_system.py
const BROWSERS = [
  process.env.DEVLABEL_BROWSER,
  "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
  "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
].filter(Boolean);

const args = {};
for (let i = 2; i < process.argv.length; i += 2) args[process.argv[i].replace(/^--/, "")] = process.argv[i + 1];
const N = Number(args.total);
for (const k of ["url", "phase", "out"]) if (!args[k]) die(`missing --${k}`);
if (!N) die("missing --total");

function die(msg) { console.error("FAIL: " + msg); process.exit(1); }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

let proc, userData, ws, nextId = 0;
const pending = new Map();
const pageErrors = [];

function cleanup() {
  try { ws?.close(); } catch {}
  if (proc?.pid) {
    if (process.platform === "win32") spawnSync("taskkill", ["/pid", String(proc.pid), "/T", "/F"], { stdio: "ignore" });
    else try { proc.kill("SIGKILL"); } catch {}
  }
  try { fs.rmSync(userData, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 }); } catch {}
}

async function launch() {
  const exe = BROWSERS.find((p) => fs.existsSync(p));
  if (!exe) throw new Error("no Chrome/Edge found in " + BROWSERS.join(", "));
  userData = fs.mkdtempSync(path.join(os.tmpdir(), "devlabel-browser-"));
  proc = spawn(exe, ["--headless=new", "--remote-debugging-port=0", `--user-data-dir=${userData}`,
    "--no-first-run", "--no-default-browser-check", "--remote-allow-origins=*", "--window-size=1280,900",
    "about:blank"], { stdio: "ignore", windowsHide: true });
  const portFile = path.join(userData, "DevToolsActivePort");
  let port;
  for (let t = Date.now(); Date.now() - t < 30000 && !port; await sleep(100)) {
    try { port = fs.readFileSync(portFile, "utf8").split(/\r?\n/)[0].trim() || undefined; } catch {}
  }
  if (!port) throw new Error("browser did not write DevToolsActivePort within 30 s");
  let target;
  for (let t = Date.now(); Date.now() - t < 15000 && !target; await sleep(100)) {
    try {
      const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
      target = list.find((x) => x.type === "page");
    } catch {}
  }
  if (!target) throw new Error("no page target from the browser within 15 s");
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.addEventListener("open", res); ws.addEventListener("error", () => rej(new Error("websocket error"))); });
  ws.addEventListener("message", (ev) => {
    const m = JSON.parse(ev.data);
    if (m.id && pending.has(m.id)) {
      const { res, rej } = pending.get(m.id);
      pending.delete(m.id);
      m.error ? rej(new Error(`${m.error.message}`)) : res(m.result);
    } else if (m.method === "Runtime.exceptionThrown") {
      const d = m.params.exceptionDetails;
      pageErrors.push(d.exception?.description || d.text);
    }
  });
  await send("Page.enable");
  await send("Runtime.enable");
  await send("Page.bringToFront");
  await send("Emulation.setFocusEmulationEnabled", { enabled: true });
  await setViewport(1280, 900, false, false);
}

async function setViewport(width, height, mobile, touch) {
  await send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile });
  await send("Emulation.setTouchEmulationEnabled", touch ? { enabled: true, maxTouchPoints: 1 } : { enabled: false });
  await ev(`new Promise((r)=>requestAnimationFrame(()=>requestAnimationFrame(r)))`).catch(() => {});
  await sleep(250);
}

async function shot(name) {
  fs.mkdirSync(args.out, { recursive: true });
  const r = await send("Page.captureScreenshot", { format: "png" });
  fs.writeFileSync(path.join(args.out, name), Buffer.from(r.data, "base64"));
}

// geometry of the elements the layout checks care about, in viewport coordinates
const GEOM = `(()=>{const r=(s)=>{const e=document.querySelector(s);if(!e)return null;const b=e.getBoundingClientRect();return{l:b.left,r:b.right,t:b.top,b:b.bottom,h:b.height,w:b.width,cx:b.left+b.width/2}};
const btns=[...document.querySelectorAll(".label-btn")].map((e)=>({h:e.getBoundingClientRect().height,w:e.getBoundingClientRect().width,vis:e.getClientRects().length>0&&getComputedStyle(e).visibility!=="hidden"}));
const panel=document.querySelector("#guideline-panel");
return{sw:document.documentElement.scrollWidth,iw:innerWidth,btns,panelVisible:!!panel&&!panel.hidden,main:r("#main"),gl:r("#guide-left"),gr:r("#guide-right"),reply:r("#reply")}})()`;

// v3 helpers. Topbar rule: ALL visible direct children of #topbar (display not none, width > 0) are the chips.
const CHIP_HEIGHTS = `(()=>{const t=document.querySelector("#topbar");if(!t)return null;
return [...t.children].filter((e)=>getComputedStyle(e).display!=="none"&&e.getBoundingClientRect().width>0).map((e)=>({id:e.id||e.className||e.tagName,h:e.getBoundingClientRect().height}))})()`;
const FRAME_SAMPLE = `new Promise((res)=>{const ts=[];const t0=performance.now();const f=(t)=>{ts.push(t);if(t-t0<2000)requestAnimationFrame(f);else res(ts)};requestAnimationFrame(f)}).then((ts)=>ts.slice(1).map((t,i)=>t-ts[i]))`;
const median = (a) => { const s2 = [...a].sort((x, y) => x - y); return s2[Math.floor(s2.length / 2)]; };
const pct95 = (a) => { const s2 = [...a].sort((x, y) => x - y); return s2[Math.min(s2.length - 1, Math.ceil(s2.length * 0.95) - 1)]; };
const keyLatencies = [];
const top = (sel) => `${q(sel)}.getBoundingClientRect().top`;

async function guideJump(tag) {
  const quiet = async () => { await ev(`document.activeElement&&document.activeElement.blur();window.scrollTo(0,0)`); await sleep(100); };
  await quiet();
  await press("g");
  await waitFor(`${tag}: #guide-left near top, toggle says Back, panel shown after g`,
    `(()=>{const t=${top("#guide-left")};return t>=0&&t<=80&&${textOf("#guideline-toggle")}.includes("Back")&&!${q("#guideline-panel")}.hidden})()`, 3000);
  await press("g");
  await waitFor(`${tag}: #main near top and toggle says Guideline after second g`,
    `(()=>{const t=${top("#main")};return t>=-2&&t<=80&&${textOf("#guideline-toggle")}.includes("Guideline")})()`, 3000);
  assert(await ev(`!${q("#guideline-panel")}.hidden`), `${tag}: guideline panel still not hidden after jumping back`);
  assert(await ev(visible("#guide-back")), `${tag}: #guide-back visible on stacked layout`);
  await press("g");
  await waitFor(`${tag}: jumped to guides again`, `(()=>{const t=${top("#guide-left")};return t>=0&&t<=80})()`, 3000);
  await click("#guide-back");
  await waitFor(`${tag}: #main near top after clicking #guide-back`, `(()=>{const t=${top("#main")};return t>=-2&&t<=80})()`, 3000);
  await quiet();
}


// v4 section 1: the centre column fits the viewport. Selector rules (keep in the app):
//   knowledge card = #knowledge.closest("section, .card, .glass"); chat = nearest ancestor of #reply with overflow-y auto|scroll.
const FIT = `(()=>{const R=(e)=>{const b=e.getBoundingClientRect();return{t:b.top,b:b.bottom,h:b.height}};
const named={};const add=(k,e)=>{named[k]=e?R(e):null};
const d=(s)=>document.querySelector(s);
add("#topbar",d("#topbar"));add("knowledge card",d("#knowledge")&&d("#knowledge").closest("section, .card, .glass"));
document.querySelectorAll(".label-btn").forEach((e,i)=>add(".label-btn#"+i,e));
for(const s of ["#comment","#progress-text","#grid","#export-btn","#export-status"])add(s,d(s));
let chat=null,reply=d("#reply");
for(let e=reply&&reply.parentElement;e&&e!==document.body;e=e.parentElement){const o=getComputedStyle(e).overflowY;if(o==="auto"||o==="scroll"){chat=e;break}}
let c=null;if(chat){const b=chat.getBoundingClientRect(),cs=getComputedStyle(chat);c={t:b.top+chat.clientTop,b:b.top+chat.clientTop+chat.clientHeight,ch:chat.clientHeight,sh:chat.scrollHeight,pad:parseFloat(cs.paddingTop)||0}}
const tagEl=chat&&[...chat.querySelectorAll("*")].find((e)=>e.children.length===0&&/reply to judge/i.test(e.textContent));
return{ih:innerHeight,sh:document.documentElement.scrollHeight,named,reply:reply?R(reply):null,chat:c,tag:tagEl?R(tagEl):null}})()`;

async function fitCheck(tag) {
  const f = await ev(FIT);
  const bad = [];
  if (f.sh > f.ih + 1) bad.push(`page scrolls: scrollHeight ${f.sh} > innerHeight ${f.ih} + 1`);
  for (const [k, r] of Object.entries(f.named)) {
    if (!r) bad.push(`${k} missing`);
    else if (r.t < -0.5 || r.b > f.ih + 0.5) bad.push(`${k} outside viewport: top ${r.t.toFixed(1)} bottom ${r.b.toFixed(1)} innerHeight ${f.ih}`);
  }
  if (!f.chat) bad.push("no scrollable chat container (overflow-y auto|scroll ancestor of #reply) found");
  else if (f.reply) {
    const { reply: r, chat: c } = f;
    if (r.h <= c.ch) { if (r.t < c.t - 1 || r.b > c.b + 1) bad.push(`reply (${r.h.toFixed(1)}px) fits chat but is not inside it: reply ${r.t.toFixed(1)}..${r.b.toFixed(1)}, chat ${c.t.toFixed(1)}..${c.b.toFixed(1)}`); }
    else if (Math.abs(r.t - c.t) > 2 + c.pad) bad.push(`reply (${r.h.toFixed(1)}px) taller than chat ${c.ch}px but top ${r.t.toFixed(1)} is not at chat top ${c.t.toFixed(1)} (pad ${c.pad})`);
    // the reply is what gets labelled: on laptop heights and up it must be readable whole, with its tag
    if (f.ih >= 768 && r.h > c.ch) bad.push(`reply (${r.h.toFixed(1)}px) does not fit the chat (${c.ch}px) at innerHeight ${f.ih}`);
    if (f.ih >= 768 && c.ch < 0.35 * f.ih) bad.push(`chat visible height ${c.ch}px < 35% of innerHeight ${f.ih}`);
    if (!f.tag) bad.push(`no "Reply to judge" tag inside the chat`);
    else if (f.tag.t < c.t - 1 || f.tag.b > c.b + 1) bad.push(`"Reply to judge" tag ${f.tag.t.toFixed(1)}..${f.tag.b.toFixed(1)} not inside chat ${c.t.toFixed(1)}..${c.b.toFixed(1)}`);
  }
  assert(bad.length === 0, `${tag}: centre column does not fit: ${bad.join("; ")} | ${JSON.stringify(f)}`);
}

// v4 section 2: quiet guides
async function fontCheck(tag) {
  const f = await ev(`(()=>{const own=(e)=>[...e.childNodes].some((n)=>n.nodeType===3&&n.textContent.trim());
    const vis=(e)=>e.getClientRects().length>0&&getComputedStyle(e).visibility!=="hidden"&&!e.closest("#guide-back");
    const fs=(e)=>parseFloat(getComputedStyle(e).fontSize);
    const body=[...document.querySelectorAll("#guide-left p, #guide-left li, #guide-left td, #guide-left span, #guide-right p, #guide-right li, #guide-right td, #guide-right span")].filter((e)=>vis(e)&&own(e)).map((e)=>({s:fs(e),t:e.textContent.trim().slice(0,30)}));
    const head=[...document.querySelectorAll("#guide-left :is(h1,h2,h3,h4), #guide-right :is(h1,h2,h3,h4)")].filter(vis).map((e)=>({s:fs(e),t:e.textContent.trim().slice(0,30)}));
    return{body,head,reply:fs(document.querySelector("#reply"))}})()`);
  assert(f.body.length > 0, `${tag}: no guide body text found`);
  const big = f.body.filter((x) => x.s > 13.01), bigH = f.head.filter((x) => x.s > 16.01);
  const loud = [...f.body, ...f.head].filter((x) => x.s >= f.reply);
  assert(!big.length, `${tag}: guide body font-size must be <= 13.01px, offenders ${JSON.stringify(big.slice(0, 5))} (${big.length} of ${f.body.length})`);
  assert(!bigH.length, `${tag}: guide heading font-size must be <= 16.01px, offenders ${JSON.stringify(bigH)}`);
  assert(!loud.length, `${tag}: guide text must be smaller than #reply (${f.reply}px), offenders ${JSON.stringify(loud.slice(0, 5))}`);
}

function assertBeside(g, tag) {
  assert(g.main && g.gl && g.gr, `${tag}: #main, #guide-left and #guide-right exist`);
  assert(g.gl.r <= g.main.l + 1, `${tag}: guide-left right edge ${g.gl.r} <= console left ${g.main.l} + 1`);
  assert(g.gr.l >= g.main.r - 1, `${tag}: guide-right left edge ${g.gr.l} >= console right ${g.main.r} - 1`);
}

async function checkToast(m) {
  await waitFor(`toast showing milestone ${m}`,
    `(()=>{const t=document.querySelector("#toast");return !!t && !t.hidden && t.getClientRects().length>0 && getComputedStyle(t).visibility!=="hidden" && parseFloat(getComputedStyle(t).opacity)>0.5 && t.textContent.trim()===window.Logic.milestoneMessage(${m},${N})})()`, 4000);
}

function send(method, params = {}) {
  return new Promise((res, rej) => {
    const id = ++nextId;
    pending.set(id, { res, rej });
    ws.send(JSON.stringify({ id, method, params }));
  });
}

async function ev(expression) {
  const r = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) throw new Error(`page JS error in ${expression}: ${r.exceptionDetails.exception?.description || r.exceptionDetails.text}`);
  return r.result.value;
}

const q = (sel) => `document.querySelector(${JSON.stringify(sel)})`;
const textOf = (sel) => `(${q(sel)}?.textContent ?? "").trim()`;
const visible = (sel) => `(()=>{const e=${q(sel)};return !!e && !e.hidden && e.getClientRects().length>0 && getComputedStyle(e).visibility!=="hidden"})()`;

async function snapshot() {
  try {
    return await ev(`JSON.stringify({pos:${textOf("#item-pos")},progress:${textOf("#progress-text")},status:${textOf("#save-status")},export:${textOf("#export-status")},annotatorVisible:${visible("#annotator-screen")},itemVisible:${visible("#item-screen")}})`);
  } catch (e) { return "(snapshot failed: " + e.message + ")"; }
}

async function waitFor(desc, expression, timeoutMs = 20000) {
  const t0 = Date.now();
  let last;
  while (Date.now() - t0 < timeoutMs) {
    try { last = await ev(expression); if (last) return last; } catch (e) { last = e.message; } // navigation may reset the context
    await sleep(40);
  }
  throw new Error(`timed out after ${timeoutMs} ms waiting for ${desc}; last value ${JSON.stringify(last)}; page ${await snapshot()}`);
}

const SPECIAL = { ArrowLeft: ["ArrowLeft", 37], ArrowRight: ["ArrowRight", 39], Escape: ["Escape", 27] };
async function press(key) {
  let code, vk, text;
  if (SPECIAL[key]) [code, vk] = SPECIAL[key];
  else if (/^[a-z]$/i.test(key)) { code = "Key" + key.toUpperCase(); vk = key.toUpperCase().charCodeAt(0); text = key; }
  else { code = "Digit" + key; vk = key.charCodeAt(0); text = key; }
  const base = { key, code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk };
  await send("Input.dispatchKeyEvent", { type: "keyDown", ...base, ...(text ? { text, unmodifiedText: text } : {}) });
  await send("Input.dispatchKeyEvent", { type: "keyUp", ...base });
}

async function click(sel) {
  const pt = await ev(`(()=>{const e=${q(sel)};if(!e)return null;e.scrollIntoView({block:"center"});const b=e.getBoundingClientRect();return{x:b.x+b.width/2,y:b.y+b.height/2}})()`);
  if (!pt) throw new Error("cannot click, no element " + sel);
  await send("Input.dispatchMouseEvent", { type: "mouseMoved", x: pt.x, y: pt.y });
  await send("Input.dispatchMouseEvent", { type: "mousePressed", x: pt.x, y: pt.y, button: "left", clickCount: 1 });
  await send("Input.dispatchMouseEvent", { type: "mouseReleased", x: pt.x, y: pt.y, button: "left", clickCount: 1 });
}

function assert(cond, msg) { if (!cond) throw new Error("assertion failed: " + msg); }

async function open() {
  await send("Page.navigate", { url: args.url });
  await waitFor("page load", `document.readyState==="complete" && ${q("#item-screen")}!==null`);
}

async function labelNext(key, doneAfter, timings) {
  const t0 = Date.now();
  await press(key);
  await waitFor(`progress "${doneAfter} / ${N}" after pressing ${key}`, `${textOf("#progress-text")}===${JSON.stringify(`${doneAfter} / ${N}`)}`);
  if (timings) timings.push(Date.now() - t0);
  await waitFor(`save-status "saved" after pressing ${key}`, `${textOf("#save-status")}.includes("saved")`);
}

async function phase1() {
  await open();
  await waitFor("annotator screen visible", visible("#annotator-screen"));
  await setViewport(360, 740, true, false);
  await shot("id-360.png");
  await setViewport(1280, 900, false, false);
  await shot("id-wide.png");
  await ev(`${q("#annotator-input")}.focus()`);
  await send("Input.insertText", { text: "A1" });
  await click("#annotator-submit");
  await waitFor("item screen visible", visible("#item-screen"));
  await waitFor(`#item-pos "1 / ${N}"`, `${textOf("#item-pos")}===${JSON.stringify(`1 / ${N}`)}`);

  const frames = await ev(FRAME_SAMPLE);
  const fMed = median(frames), fP95 = pct95(frames);
  console.log(`frame time at 1280x900 over 2 s: n=${frames.length} median=${fMed.toFixed(1)} ms p95=${fP95.toFixed(1)} ms`);
  assert(fMed <= 20, `frame interval median ${fMed} ms <= 20`);
  assert(fP95 <= 50, `frame interval p95 ${fP95} ms <= 50`);
  // headless frame times miss GPU cost (v2 passed them yet lagged), so also check the causes directly
  const cost = await ev(`(()=>{const blurred=[...document.querySelectorAll("#item-screen, #item-screen *")]
    .filter((e)=>{const s=getComputedStyle(e);return (s.backdropFilter||s.webkitBackdropFilter||"none")!=="none"}).length;
    const infinite=document.getAnimations().filter((a)=>a.effect&&a.effect.getTiming().iterations===Infinity).length;
    return{blurred,infinite}})()`);
  console.log(`item screen: ${cost.blurred} backdrop-filter elements, ${cost.infinite} infinite animations`);
  assert(cost.blurred === 0, `no backdrop-filter on the item screen, found ${cost.blurred}`);
  assert(cost.infinite <= 3, `at most 3 infinite animations on the item screen, found ${cost.infinite}`);

  await fitCheck("phase 1 1280x900");

  const g0 = await ev(GEOM);
  assert(g0.panelVisible, "guideline panel is visible by default");
  for (const sel of ["#guide-left", "#guide-right"]) {
    await waitFor(`${sel} has text`, `${textOf(sel)}.length>0`);
    assert(await ev(visible(sel)), `${sel} visible on first load`);
  }
  const g1 = await ev(GEOM);
  assertBeside(g1, "1280 wide");
  assert(Math.abs(g1.main.cx - g1.iw / 2) <= 2, `console centred: centre ${g1.main.cx}, viewport ${g1.iw}`);

  // chat sides, on an item with at least 2 history turns (walk right, then back before labelling)
  let moved = 0;
  while ((await ev(`document.querySelectorAll("#history .turn").length`)) < 2 && moved < 20) {
    const before = await ev(textOf("#item-pos"));
    await press("ArrowRight");
    await waitFor("position moved right", `${textOf("#item-pos")}!==${JSON.stringify(before)}`);
    moved++;
  }
  const chat = await ev(`(()=>{const cx=(e)=>{const b=e.getBoundingClientRect();return b.left+b.width/2};
    const turns=[...document.querySelectorAll("#history .turn")];
    const side=(re)=>turns.filter((t)=>re.test(t.querySelector(".role").textContent.trim())).map(cx);
    return{n:turns.length,user:side(/^user/i),bot:side(/^bot/i),reply:cx(document.querySelector("#reply")),main:cx(document.querySelector("#main"))}})()`);
  assert(chat.n >= 2 && chat.user.length >= 1 && chat.bot.length >= 1, `an item with user and bot turns exists, got ${JSON.stringify(chat)}`);
  assert(Math.min(...chat.user) > Math.max(...chat.bot), `User bubbles right of Bot bubbles: ${JSON.stringify(chat)}`);
  assert(chat.reply < chat.main, `#reply centre ${chat.reply} left of console centre ${chat.main}`);
  for (let i = 0; i < moved; i++) {
    const before = await ev(textOf("#item-pos"));
    await press("ArrowLeft");
    await waitFor("position moved back", `${textOf("#item-pos")}!==${JSON.stringify(before)}`);
  }
  await waitFor(`back on #item-pos "1 / ${N}"`, `${textOf("#item-pos")}===${JSON.stringify(`1 / ${N}`)}`);

  await press("g");
  await waitFor("guideline panel hidden after g", `${q("#guideline-panel")}.hidden`);
  assert(!(await ev(visible("#guide-left"))) && !(await ev(visible("#guide-right"))), "both guide asides hidden after g");
  await press("g");
  await waitFor("guideline panel shown after second g", `!${q("#guideline-panel")}.hidden`);
  assert((await ev(visible("#guide-left"))) && (await ev(visible("#guide-right"))), "both guide asides visible after second g");

  await press("c");
  await waitFor("comment focused after c", `document.activeElement===${q("#comment")}`);
  await send("Input.insertText", { text: COMMENT });
  await press("Escape");
  await waitFor("comment blurred after Escape", `document.activeElement!==${q("#comment")}`);
  assert(await ev(`${q("#comment")}.value`) === COMMENT, "comment text kept in the box after Escape");

  const firstId = await ev(textOf("#item-id"));
  await press("1");
  await waitFor(`#item-pos "2 / ${N}" after first label`, `${textOf("#item-pos")}===${JSON.stringify(`2 / ${N}`)}`);
  await waitFor('save-status "saved"', `${textOf("#save-status")}.includes("saved")`);
  const saved = await ev(`fetch("/api/state").then(r=>r.json()).then(s=>s.labels[${JSON.stringify(firstId)}])`);
  assert(saved && saved.label === "faithful" && saved.comment === COMMENT, `server stored first label with comment, got ${JSON.stringify(saved)}`);

  const keys = ["1", "2", "3"];
  for (let done = 1; done < 50; done++) {
    await labelNext(keys[done % 3], done + 1, keyLatencies);
    if ([10, 25, 50].includes(done + 1)) await checkToast(done + 1);
  }
  await shot("item-wide.png");
  const lMed = median(keyLatencies);
  console.log(`keypress to progress latency over ${keyLatencies.length} presses: median=${lMed} ms max=${Math.max(...keyLatencies)} ms`);
  assert(lMed <= 400, `keypress latency median ${lMed} ms <= 400`);

  const posBefore = await ev(textOf("#item-pos"));
  await press("ArrowLeft");
  await waitFor("position moved back after ArrowLeft", `${textOf("#item-pos")}!==${JSON.stringify(posBefore)}`);
  const n = (s) => Number(s.split(" / ")[0]);
  assert(n(await ev(textOf("#item-pos"))) === n(posBefore) - 1, "ArrowLeft goes exactly one item back");

  if (args["xss-id"]) {
    const idx = await ev(`fetch("/api/state").then(r=>r.json()).then(s=>s.items.findIndex(i=>i.item_id===${JSON.stringify(args["xss-id"])}))`);
    assert(idx >= 0, "xss item exists in sheet");
    await click(`#grid .cell[data-index="${idx}"]`);
    await waitFor("xss item shown", `${textOf("#item-id")}===${JSON.stringify(args["xss-id"])}`);
    assert(await ev(`${q("#knowledge")}.textContent.includes("<b>x</b><script>")`), "markup shown as literal text in #knowledge");
    assert(await ev(`document.querySelectorAll("#knowledge b, #knowledge script").length`) === 0, "no b/script elements created from item text");
  }

  await send("Page.reload");
  await waitFor("item screen after reload", `document.readyState==="complete" && ${visible("#item-screen")}`);
  assert(!(await ev(visible("#annotator-screen"))), "annotator screen must not show after reload");
  await waitFor(`progress "50 / ${N}" after reload`, `${textOf("#progress-text")}===${JSON.stringify(`50 / ${N}`)}`);
  await waitFor(`${N} grid cells`, `document.querySelectorAll("#grid .cell").length===${N}`);
  const labelled = await ev(`[...document.querySelectorAll("#grid .cell")].filter(c=>c.dataset.label).length`);
  assert(labelled === 50, `50 grid cells carry a data-label after reload, got ${labelled}`);
}

// v5: the whole conversation (history + reply) reads at once, no scrolling inside the chat, on every item.
const CHAT_STATE = `(()=>{let c=null;for(let e=document.querySelector("#reply").parentElement;e&&e!==document.body;e=e.parentElement){const o=getComputedStyle(e).overflowY;if(o==="auto"||o==="scroll"){c=e;break}}
  const fs=(s)=>parseFloat(getComputedStyle(document.querySelector(s)).fontSize);
  const turns=[...document.querySelectorAll("#history .turn .text")].map((e)=>parseFloat(getComputedStyle(e).fontSize));
  const src=document.querySelector("#knowledge").closest("section, .card, .glass");const srcFits=[src,...src.querySelectorAll("*")].every((e)=>e.scrollHeight<=e.clientHeight+1||getComputedStyle(e).overflowY==="visible");
  return{pos:document.querySelector("#item-pos").textContent.trim(),fits:!!c&&c.scrollHeight<=c.clientHeight+1&&srcFits,srcFits,sh:c?c.scrollHeight:-1,ch:c?c.clientHeight:-1,
    reply:fs("#reply"),minTurn:turns.length?Math.min(...turns):99}})()`;

// v6: natural chat look (user feedback: bubbles "too squished together")
const CHAT_NATURAL = `(()=>{const bad=[];const reply=document.querySelector("#reply");
  let c=null;for(let e=reply.parentElement;e&&e!==document.body;e=e.parentElement){const o=getComputedStyle(e).overflowY;if(o==="auto"||o==="scroll"){c=e;break}}
  const cw=c.clientWidth;const box=reply.closest(".reply-box")||reply.parentElement;
  const bubbles=[...document.querySelectorAll("#history .turn .bubble"),box];
  const fs=parseFloat(getComputedStyle(reply).fontSize);
  bubbles.forEach((b,i)=>{const r=b.getBoundingClientRect(),cs=getComputedStyle(b);
    if(parseFloat(cs.paddingTop)<6||parseFloat(cs.paddingBottom)<6)bad.push("bubble "+i+" vertical padding < 6px");
    if(parseFloat(cs.paddingLeft)<10||parseFloat(cs.paddingRight)<10)bad.push("bubble "+i+" horizontal padding < 10px");
    if(r.width>0.85*cw+1)bad.push("bubble "+i+" width "+r.width.toFixed(0)+" > 85% of chat "+cw);
    if(i>0){const p=bubbles[i-1].getBoundingClientRect();const gap=r.top-p.bottom;const need=Math.max(6,0.4*fs);if(gap<need-0.5)bad.push("gap before bubble "+i+" is "+gap.toFixed(1)+"px < "+need.toFixed(1))}});
  document.querySelectorAll("#history .turn .role").forEach((e,i)=>{const r=e.getBoundingClientRect();if(r.width>1&&r.height>1&&getComputedStyle(e).visibility!=="hidden")bad.push("role label "+i+" is visible (side shows who speaks)")});
  return{bad}})()`;

async function chatSweep(w, h) {
  await setViewport(w, h, false, false);
  await ev(`document.activeElement&&document.activeElement.blur();window.scrollTo(0,0)`);
  await click(`#grid .cell[data-index="0"]`);
  await waitFor(`item 1 at ${w}x${h}`, `${textOf("#item-pos")}===${JSON.stringify(`1 / ${N}`)}`);
  let smallest = 99;
  for (let i = 1; i <= N; i++) {
    const want = `${i} / ${N}`;
    if (i > 1) { await press("ArrowRight"); await waitFor(`#item-pos ${want}`, `${textOf("#item-pos")}===${JSON.stringify(want)}`); }
    // fitting may run on the next frame: allow a short settle
    await waitFor(`chat fits on item ${want} at ${w}x${h}`, `(()=>{const s=${CHAT_STATE};return s.fits&&s.pos===${JSON.stringify(want)}})()`, 1500)
      .catch(async (e) => { throw new Error(`${e.message} | state ${JSON.stringify(await ev(CHAT_STATE))}`); });
    const s = await ev(CHAT_STATE);
    assert(s.reply >= 12 && s.minTurn >= 12, `item ${want}: chat text stays readable (reply ${s.reply}px, smallest turn ${s.minTurn}px >= 12)`);
    const nat = await ev(CHAT_NATURAL);
    assert(nat.bad.length === 0, `item ${want}: chat should look like a natural chat: ${nat.bad.join("; ")}`);
    smallest = Math.min(smallest, s.reply);
  }
  console.log(`chat sweep ${w}x${h}: all ${N} items fit without chat scroll; smallest reply font ${smallest}px`);
}

async function phase2() {
  await open();
  await waitFor("item screen visible (resume)", visible("#item-screen"));
  assert(!(await ev(visible("#annotator-screen"))), "annotator screen must not show after server restart");
  await waitFor(`progress "50 / ${N}" after restart`, `${textOf("#progress-text")}===${JSON.stringify(`50 / ${N}`)}`);

  for (const [w, h, mobile, touch] of [[360, 740, true, true], [768, 1024, false, false], [1280, 720, false, false], [1366, 768, false, false], [1920, 1080, false, false], [1280, 900, false, false]]) {
    await setViewport(w, h, mobile, touch);
    const g = await ev(GEOM);
    const tag = `${w}x${h}`;
    assert(g.sw <= g.iw, `${tag}: no horizontal scroll (scrollWidth ${g.sw} > innerWidth ${g.iw})`);
    assert(g.btns.length === 3 && g.btns.every((b) => b.vis), `${tag}: all three label buttons visible, got ${JSON.stringify(g.btns)}`);
    if (w <= 768) assert(g.btns.every((b) => b.h >= 44), `${tag}: label buttons >= 44px tall, got ${JSON.stringify(g.btns)}`);
    assert(g.reply && g.reply.r <= g.iw, `${tag}: #reply right edge ${g.reply?.r} within viewport ${g.iw}`);
    assert(g.panelVisible, `${tag}: guideline panel visible by default`);
    if (w >= 1280) {
      assertBeside(g, tag);
      const gl = g.main.l - g.gl.r, gr = g.gr.l - g.main.r;
      assert(gl >= 31 && gr >= 31 && Math.abs(gl - gr) <= 1, `${tag}: gaps between guides and console must be >= 31 and equal +-1, left ${gl} right ${gr}`);
      await fitCheck(tag);
      await fontCheck(tag);
      if (w === 1366) await shot("item-1366x768.png");
    }
    else assert(g.gl.t >= g.main.b - 1 && g.gr.t >= g.main.b - 1, `${tag}: guide asides below the console (tops ${g.gl.t}, ${g.gr.t}; console bottom ${g.main.b})`);
    if (w === 360 || w === 768) await shot(`item-${w}.png`);

    // v3 symmetry, equal sizes, topbar chips
    const chips = await ev(CHIP_HEIGHTS);
    assert(chips && chips.length >= 4, `${tag}: topbar has visible chips, got ${JSON.stringify(chips)}`);
    const hs = chips.map((c) => c.h);
    assert(Math.max(...hs) - Math.min(...hs) <= 1, `${tag}: topbar children equal height +-1, got ${JSON.stringify(chips)}`);
    const bh = g.btns.map((b) => b.h), bw = g.btns.map((b) => b.w);
    assert(Math.max(...bh) - Math.min(...bh) <= 1, `${tag}: label buttons equal height +-1, got ${JSON.stringify(g.btns)}`);
    if (w === 360) assert(bw.every((x) => x >= 0.9 * g.main.w), `${tag}: label buttons >= 90% of #main width ${g.main.w}, got ${JSON.stringify(bw)}`);
    else assert(Math.max(...bw) - Math.min(...bw) <= 1, `${tag}: label buttons equal width +-1, got ${JSON.stringify(g.btns)}`);
    if (w >= 1280) {
      assert(Math.abs(g.gl.w - g.gr.w) <= 1, `${tag}: guide widths equal +-1 (${g.gl.w}, ${g.gr.w})`);
      const gapL = g.main.l - g.gl.r, gapR = g.gr.l - g.main.r;
      assert(Math.abs(gapL - gapR) <= 1, `${tag}: gaps equal +-1 (${gapL}, ${gapR})`);
      const ratio = g.main.w / g.gl.w;
      assert(Math.abs(ratio - 1.618) <= 0.08, `${tag}: main/guide width ratio ${ratio} within 1.618 +- 0.08`);
      assert(Math.abs(g.main.cx - g.iw / 2) <= 2, `${tag}: console centre ${g.main.cx} within 2 px of viewport centre ${g.iw / 2}`);
      assert(!(await ev(visible("#guide-back"))), `${tag}: #guide-back not visible on wide layout`);
    }
    if (w === 360 || w === 768) await guideJump(tag);
  }
  await chatSweep(1366, 768);
  await setViewport(1280, 900, false, false);
  await ev(`document.activeElement&&document.activeElement.blur();window.scrollTo(0,0)`);
  if (await ev(`${q("#guideline-panel")}.hidden`)) await press("g");
  await waitFor("guideline panel visible again at 1280", `!${q("#guideline-panel")}.hidden`, 3000);

  await click("#export-btn");
  await waitFor(`export refused with missing count ${N - 50}`, `${textOf("#export-status")}.includes(${JSON.stringify(String(N - 50))})`);

  // one real tap on a phone-sized screen
  await setViewport(360, 740, true, true);
  if ((await ev(textOf("#current-label"))) !== "unlabelled") {
    await press("u");
    await waitFor("an unlabelled item after pressing u", `${textOf("#current-label")}==="unlabelled"`);
  }
  const doneOf = async () => Number((await ev(textOf("#progress-text"))).split(" / ")[0]);
  const beforeTap = await doneOf();
  const pt = await ev(`(()=>{const e=${q('.label-btn[data-label="faithful"]')};e.scrollIntoView({block:"center"});const b=e.getBoundingClientRect();return{x:b.x+b.width/2,y:b.y+b.height/2}})()`);
  await send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x: pt.x, y: pt.y }] });
  await send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
  await waitFor(`progress ${beforeTap + 1} / ${N} after tap`, `${textOf("#progress-text")}===${JSON.stringify(`${beforeTap + 1} / ${N}`)}`);
  await waitFor('save-status "saved" after tap', `${textOf("#save-status")}.includes("saved")`);
  await setViewport(1280, 900, false, false);

  const keys = ["1", "2", "3"];
  for (let done = await doneOf(); done < N; done++) {
    if ((await ev(textOf("#current-label"))) !== "unlabelled") {
      await press("u");
      await waitFor("an unlabelled item after pressing u", `${textOf("#current-label")}==="unlabelled"`);
    }
    await labelNext(keys[done % 3], done + 1);
  }

  await click("#export-btn");
  await waitFor("export path in #export-status", `${textOf("#export-status")}.includes("dev_en.csv")`);
  await shot("screenshot.png");
}

try {
  await launch();
  await (args.phase === "1" ? phase1() : args.phase === "2" ? phase2() : Promise.reject(new Error("--phase must be 1 or 2")));
  if (pageErrors.length) throw new Error("uncaught page exceptions: " + pageErrors.join(" | "));
  console.log(`OK phase ${args.phase}`);
  cleanup();
  process.exit(0);
} catch (e) {
  console.error("FAIL: " + (e?.message || e));
  cleanup();
  process.exit(1);
}
