// Drives the labelling UI in headless Chrome/Edge over CDP with real key events. Node 24, no dependencies.
// Usage: node drive.mjs --url URL --phase 1|2|3 --out DIR --total N --user NAME --pass PW [--xss-id ID]
// v10: sign-up must tick #consent-check (Sign Up disabled until then); the page itself obtains the current consent
// version (no endpoint is needed by this driver); admin-created users see #consent-screen (checkbox inside it, then
// #consent-accept) right after login.
// Phase 1 registers a fresh user through the UI; phase 2 logs in again after a server crash; phase 3 is the admin page.
import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const COMMENT = 'Looks fine, "mostly" \u2014 \u0627\u0631\u062f\u0648 \u{1F600}'; // keep in sync with test_system.py
const GUIDE_URL = "https://drive.google.com/file/d/1hQ-PhWt5R2YBbBmjlh5sdpDfMxYGt1ob/view?usp=sharing";
const BROWSERS = [
  process.env.DEVLABEL_BROWSER,
  "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
  "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
].filter(Boolean);

const args = {};
for (let i = 2; i < process.argv.length; i += 2) args[process.argv[i].replace(/^--/, "")] = process.argv[i + 1];
const N = Number(args.total);
for (const k of ["url", "phase", "out", "user", "pass"]) if (!args[k]) die(`missing --${k}`);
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
  await send("Browser.setDownloadBehavior", { behavior: "deny" }).catch(() => {}); // the export click must not drop files in the cwd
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
return{sw:document.documentElement.scrollWidth,iw:innerWidth,btns,panelVisible:!!panel&&!panel.hidden,main:r("#main"),panel:r("#guideline-panel"),guide:r("#guide"),reply:r("#reply")}})()`;

// v3 helpers. Topbar rule: ALL visible direct children of #topbar (display not none, width > 0) are the chips.
const CHIP_HEIGHTS = `(()=>{const t=document.querySelector("#topbar");if(!t)return null;
return [...t.children].filter((e)=>e.id!=="theme-toggle"&&getComputedStyle(e).display!=="none"&&e.getBoundingClientRect().width>0).map((e)=>({id:e.id||e.className||e.tagName,h:e.getBoundingClientRect().height}))})()`;
const FRAME_SAMPLE = `new Promise((res)=>{const ts=[];const t0=performance.now();const f=(t)=>{ts.push(t);if(t-t0<2000)requestAnimationFrame(f);else res(ts)};requestAnimationFrame(f)}).then((ts)=>ts.slice(1).map((t,i)=>t-ts[i]))`;
const median = (a) => { const s2 = [...a].sort((x, y) => x - y); return s2[Math.floor(s2.length / 2)]; };
const pct95 = (a) => { const s2 = [...a].sort((x, y) => x - y); return s2[Math.min(s2.length - 1, Math.ceil(s2.length * 0.95) - 1)]; };
const keyLatencies = [];
const top = (sel) => `${q(sel)}.getBoundingClientRect().top`;

async function guideJump(tag) {
  const quiet = async () => { await ev(`document.activeElement&&document.activeElement.blur();window.scrollTo(0,0)`); await sleep(100); };
  await quiet();
  await press("g");
  await waitFor(`${tag}: #guide near top, toggle says Back, panel shown after g`,
    `(()=>{const t=${top("#guide")};return t>=0&&t<=80&&${textOf("#guideline-toggle")}.includes("Back")&&!${q("#guideline-panel")}.hidden})()`, 3000);
  await press("g");
  await waitFor(`${tag}: #main near top and toggle says Guideline after second g`,
    `(()=>{const t=${top("#main")};return t>=-2&&t<=80&&${textOf("#guideline-toggle")}.includes("Guideline")})()`, 3000);
  assert(await ev(`!${q("#guideline-panel")}.hidden`), `${tag}: guideline panel still not hidden after jumping back`);
  assert(await ev(visible("#guide-back")), `${tag}: #guide-back visible on stacked layout`);
  await press("g");
  await waitFor(`${tag}: jumped to guides again`, `(()=>{const t=${top("#guide")};return t>=0&&t<=80})()`, 3000);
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
    const body=[...document.querySelectorAll("#guide p, #guide li, #guide td, #guide span")].filter((e)=>vis(e)&&own(e)).map((e)=>({s:fs(e),t:e.textContent.trim().slice(0,30)}));
    const head=[...document.querySelectorAll("#guide :is(h1,h2,h3,h4)")].filter(vis).map((e)=>({s:fs(e),t:e.textContent.trim().slice(0,30)}));
    return{body,head,reply:fs(document.querySelector("#reply"))}})()`);
  assert(f.body.length > 0, `${tag}: no guide body text found`);
  const big = f.body.filter((x) => x.s > 13.01), bigH = f.head.filter((x) => x.s > 16.01);
  const loud = [...f.body, ...f.head].filter((x) => x.s >= f.reply);
  assert(!big.length, `${tag}: guide body font-size must be <= 13.01px, offenders ${JSON.stringify(big.slice(0, 5))} (${big.length} of ${f.body.length})`);
  assert(!bigH.length, `${tag}: guide heading font-size must be <= 16.01px, offenders ${JSON.stringify(bigH)}`);
  assert(!loud.length, `${tag}: guide text must be smaller than #reply (${f.reply}px), offenders ${JSON.stringify(loud.slice(0, 5))}`);
}

// wide: the guide panel sits to the RIGHT of #main
function assertBeside(g, tag) {
  assert(g.main && g.panel, `${tag}: #main and #guideline-panel exist`);
  assert(g.panel.l >= g.main.r - 1, `${tag}: guideline panel left edge ${g.panel.l} >= #main right edge ${g.main.r} - 1`);
  assert(g.main.w > g.panel.w, `${tag}: #main (${g.main.w}px) wider than the guide panel (${g.panel.w}px)`);
}

// ---- v7 helpers: auth flow, theme, overlap, contrast ----
const MATRIX = [[360, 780, true, true], [768, 1024, false, false], [1280, 900, false, false], [1366, 768, false, false], [1920, 1080, false, false]];
const FORBIDDEN = /faithful|hallucination|uncertain/i;

// toast showing; `big` true/false/null (null = either); expectText null = any. Returns the toast text.
async function checkToast(tag, big, expectText) {
  await waitFor(`toast for ${tag}`,
    `(()=>{const t=document.querySelector("#toast");return !!t && !t.hidden && t.getClientRects().length>0 && getComputedStyle(t).visibility!=="hidden" && parseFloat(getComputedStyle(t).opacity)>0.5 && ${big === null ? "true" : `t.classList.contains("big")===${big}`} && ${expectText === null ? "true" : `t.textContent.trim()===${JSON.stringify(expectText)}`}})()`, 4000);
  const text = await ev(textOf("#toast"));
  assert(!FORBIDDEN.test(text), `${tag}: toast text must not mention a label word, got ${JSON.stringify(text)}`);
  return text;
}

async function installHelpers() {
  await ev(`window.__h=(()=>{const cv=document.createElement("canvas").getContext("2d",{willReadFrequently:true});
    const rgba=(c)=>{cv.clearRect(0,0,1,1);cv.fillStyle="#000";cv.fillStyle=c;cv.fillRect(0,0,1,1);const d=cv.getImageData(0,0,1,1).data;return[d[0],d[1],d[2],d[3]/255]};
    const over=(t,b)=>{const a=t[3]+b[3]*(1-t[3]);if(a===0)return[0,0,0,0];return[0,1,2].map((i)=>(t[i]*t[3]+b[i]*b[3]*(1-t[3]))/a).concat(a)};
    // ponytail: background-image (gradients) is ignored, only background-color layers are composited
    const bgOf=(el)=>{const chain=[];for(let e=el;e;e=e.parentElement)chain.push(rgba(getComputedStyle(e).backgroundColor));
      let acc=[0,0,0,0];for(const l of chain.reverse())acc=over(l,acc);
      if(acc[3]<0.99)acc=over(acc,document.documentElement.dataset.theme==="light"?[255,255,255,1]:[0,0,0,1]);return acc};
    const lin=(v)=>{v/=255;return v<=0.03928?v/12.92:Math.pow((v+0.055)/1.055,2.4)};
    const lum=(c)=>0.2126*lin(c[0])+0.7152*lin(c[1])+0.0722*lin(c[2]);
    const ratio=(a,b)=>{const x=lum(a),y=lum(b);return(Math.max(x,y)+0.05)/(Math.min(x,y)+0.05)};
    return{rgba,over,bgOf,lum,ratio}})();true`);
}

const THEME_STATE = `(()=>{const t=document.querySelector("#theme-toggle");return{theme:document.documentElement.dataset.theme,exists:!!t,label:t&&t.getAttribute("aria-label"),pressed:t&&t.getAttribute("aria-pressed"),
  ls:(()=>{try{return localStorage.getItem("devset_theme")}catch(e){return "n/a"}})()}})()`;

async function bodyLum() {
  await installHelpers();
  return ev(`(()=>{const h=window.__h;const c=[document.body,document.documentElement].map((e)=>h.rgba(getComputedStyle(e).backgroundColor)).find((x)=>x[3]>=0.99);return c?h.lum(c):null})()`);
}

async function assertTheme(theme, tag) {
  const s = await ev(THEME_STATE);
  assert(s.exists, `${tag}: #theme-toggle missing`);
  assert(s.theme === theme, `${tag}: data-theme should be ${theme}, got ${s.theme}`);
  assert(s.label === (theme === "dark" ? "Switch to light mode" : "Switch to dark mode"), `${tag}: aria-label wrong for ${theme}: ${s.label}`);
  assert(s.pressed === (theme === "light" ? "true" : "false"), `${tag}: aria-pressed wrong for ${theme}: ${s.pressed}`);
  const l = await bodyLum();
  assert(l !== null, `${tag}: body/html has no opaque background-color`);
  if (theme === "dark") assert(l < 0.05, `${tag}: dark body background luminance ${l} < 0.05`);
  else assert(l > 0.7, `${tag}: light body background luminance ${l} > 0.7`);
}

async function setTheme(theme, tag) {
  const s = await ev(THEME_STATE);
  if (s.theme !== theme) {
    await ev(`window.scrollTo(0,0)`);
    await click("#theme-toggle");
    await waitFor(`${tag}: data-theme becomes ${theme}`, `document.documentElement.dataset.theme===${JSON.stringify(theme)}`, 3000).catch(async (e) => {
      const hit = await ev(`(()=>{const b=document.querySelector("#theme-toggle").getBoundingClientRect();const e=document.elementFromPoint(b.x+b.width/2,b.y+b.height/2);return (e&&(e.closest("#theme-toggle")?"inside #theme-toggle":(e.id||e.getAttribute("class")||e.tagName)+" in "+(e.parentElement&&(e.parentElement.id||e.parentElement.getAttribute("class")))))+" at "+Math.round(b.x)+","+Math.round(b.y)})()`);
      throw new Error(`${e.message} | click target: ${hit} | page errors: ${JSON.stringify(pageErrors)}`);
    });
    await sleep(350); // let colour transitions finish before measuring
    assert((await ev(THEME_STATE)).ls === theme, `${tag}: localStorage devset_theme should be ${theme}`);
  }
  await assertTheme(theme, tag);
}

// #theme-toggle visible, inside the viewport, overlapping no other visible control or text block
async function toggleCheck(tag) {
  await ev(`document.activeElement&&document.activeElement.blur();window.scrollTo(0,0)`);
  const r = await ev(`(()=>{const t=document.querySelector("#theme-toggle");if(!t)return{err:"missing"};
    const vis=(e)=>e.getClientRects().length>0&&getComputedStyle(e).visibility!=="hidden"&&!e.closest("[hidden]");
    if(!vis(t))return{err:"not visible"};const b=t.getBoundingClientRect();
    if(b.left<-0.5||b.top<-0.5||b.right>innerWidth+0.5||b.bottom>innerHeight+0.5)return{err:"outside viewport "+JSON.stringify([b.left,b.top,b.right,b.bottom,innerWidth,innerHeight])};
    const hits=[];for(const e of document.querySelectorAll("button, textarea, input, select, a[href], label, .label-btn, #reply, #topbar > *, #profile-btn")){
      if(e===t||t.contains(e)||e.contains(t)||!vis(e))continue;const o=e.getBoundingClientRect();if(o.width<1||o.height<1)continue;
      const w=Math.min(b.right,o.right)-Math.max(b.left,o.left),h=Math.min(b.bottom,o.bottom)-Math.max(b.top,o.top);
      if(w>1&&h>1)hits.push((e.id?"#"+e.id:e.tagName.toLowerCase()+(e.className&&typeof e.className==="string"?"."+e.className.split(" ")[0]:""))+" "+[o.left,o.top,o.right,o.bottom].map(Math.round))}
    return{err:null,hits,box:[b.left,b.top,b.right,b.bottom].map(Math.round)}})()`);
  assert(!r.err, `${tag}: #theme-toggle ${r.err}`);
  assert(r.hits.length === 0, `${tag}: #theme-toggle ${JSON.stringify(r.box)} overlaps ${JSON.stringify(r.hits)}`);
}

// any visible text with contrast < 4.5 against its effective background colour
async function contrastCheck(tag) {
  await installHelpers();
  const c = await ev(`(()=>{const h=window.__h;const bad=[];let n=0;const seen=new Set();const w=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);
    for(let nd;(nd=w.nextNode());){if(!nd.textContent.trim())continue;const e=nd.parentElement;if(!e||seen.has(e))continue;seen.add(e);
      if(e.closest("script,style,svg,option,#app-loading,#backdrop,#toast,#confetti,[hidden]")||e.disabled)continue;
      const cs=getComputedStyle(e);if(cs.visibility==="hidden"||cs.display==="none"||!e.getClientRects().length)continue;
      const r=e.getBoundingClientRect();if(r.width<2||r.height<2)continue;
      let op=1;for(let a=e;a;a=a.parentElement)op*=parseFloat(getComputedStyle(a).opacity);if(op<0.5)continue;
      const bg=h.bgOf(e),fg=h.over(h.rgba(cs.color),bg),cr=h.ratio(fg,bg);n++;
      if(cr<4.5)bad.push((e.id?"#"+e.id:e.tagName.toLowerCase()+(e.className&&typeof e.className==="string"?"."+e.className.split(" ")[0]:""))+" "+JSON.stringify(nd.textContent.trim().slice(0,24))+" fg rgb("+fg.slice(0,3).map(Math.round)+") bg rgb("+bg.slice(0,3).map(Math.round)+") ratio "+cr.toFixed(2))}
    return{n,bad}})()`);
  assert(c.n > 0, `${tag}: contrast sample found no visible text`);
  assert(c.bad.length === 0, `${tag}: ${c.bad.length} of ${c.n} text nodes below 4.5:1: ${JSON.stringify(c.bad.slice(0, 8))}`);
}

// both themes: toggle overlap + screenshot at every matrix size, contrast at 1280x900; ends in dark at 1280x900
async function themedSweep(screen) {
  for (const theme of ["dark", "light"]) {
    await setTheme(theme, screen);
    for (const [w, h, mobile, touch] of MATRIX) {
      await setViewport(w, h, mobile, touch);
      await ev(`window.scrollTo(0,0)`);
      await shot(`${screen}-${theme}-${w}x${h}.png`);
      await toggleCheck(`${screen} ${theme} ${w}x${h}`);
      if (w === 1280) await contrastCheck(`${screen} ${theme} ${w}x${h}`);
    }
  }
  await setViewport(1280, 900, false, false);
  await setTheme("dark", screen);
}

// narrow: press G, screenshot the guide scrolled into view, press G to come back
async function guideShots() {
  for (const theme of ["dark", "light"]) {
    await setTheme(theme, "guide");
    for (const [w, h, mobile, touch] of MATRIX.slice(0, 2)) {
      await setViewport(w, h, mobile, touch);
      await ev(`document.activeElement&&document.activeElement.blur();window.scrollTo(0,0)`);
      await press("g");
      await waitFor(`guide in view at ${w}x${h}`, `(()=>{const t=${top("#guide")};return t>=0&&t<=80})()`, 3000);
      await sleep(400);
      await shot(`guide-${theme}-${w}x${h}.png`);
      await press("g");
      await waitFor(`back at #main at ${w}x${h}`, `(()=>{const t=${top("#main")};return t>=-2&&t<=80})()`, 3000);
    }
  }
  await setViewport(1280, 900, false, false);
  await setTheme("dark", "guide");
}

async function typeInto(sel, text) {
  await ev(`(()=>{const e=${q(sel)};e.focus();e.select&&e.select()})()`);
  await send("Input.insertText", { text });
}

async function splashGone() {
  await waitFor("splash gone", `(()=>{const s=document.getElementById("app-loading");return !s||s.classList.contains("hidden")||getComputedStyle(s).display==="none"})()`, 8000);
  await sleep(500);
}

async function openAuth() {
  await open();
  await splashGone();
  await waitFor("auth screen visible", visible("#auth-screen"));
}

async function submitAuth(signup) {
  if (signup) {
    await click("#tab-signup");
    await waitFor("sign-up mode", `${textOf("#auth-submit")}==="Sign Up"`, 3000);
    await v10SignupConsent(args.user, args.pass);
  }
  await typeInto("#auth-username", args.user);
  await typeInto("#auth-password", args.pass);
  await click("#auth-remember");
  await click("#auth-submit");
}

// v10: the sign-up form shows the consent text above a required checkbox; Sign Up stays disabled until it is ticked
async function v10SignupConsent(user, pass) {
  assert(await ev(`!!${q("#consent-check")}`), "v10: sign-up form has #consent-check");
  assert(await ev(visible("#consent-check")), "v10: #consent-check visible in sign-up mode");
  assert(await ev(`${q("#auth-submit")}.disabled===true`), "v10: Sign Up disabled until #consent-check is ticked");
  assert(await ev(`document.body.innerText.includes("Consent to take part")`), "v10: consent text shown on sign-up");
  assert(await ev(`!/DRAFT:/.test(document.body.innerText)`), "v10: no draft notice on sign-up");
  await typeInto("#auth-username", user);
  await typeInto("#auth-password", pass);
  assert(await ev(`${q("#auth-submit")}.disabled===true`), "v10: Sign Up still disabled with credentials but no consent");
  await click("#consent-check");
  await waitFor("v10: Sign Up enabled after ticking consent", `${q("#auth-submit")}.disabled===false`, 3000);
  await click("#consent-check");
  await waitFor("v10: Sign Up disabled again after unticking consent", `${q("#auth-submit")}.disabled===true`, 3000);
  await click("#consent-check");
  await waitFor("v10: Sign Up enabled after ticking consent again", `${q("#auth-submit")}.disabled===false`, 3000);
}

// v10: log in as someone else through the UI (clears the stored token first)
async function v10LoginAs(user, pass) {
  await ev(`(()=>{for(const st of [sessionStorage,localStorage])st.removeItem("devset_jwt")})()`);
  await open();
  await splashGone();
  await waitFor("v10: auth screen visible", visible("#auth-screen"));
  await typeInto("#auth-username", user);
  await typeInto("#auth-password", pass);
  await click("#auth-submit");
}

async function chooseEnglish() {
  await waitFor("profile (language) screen", visible("#profile-screen"));
  await waitFor("language grid filled", `document.querySelectorAll("#lang-grid input[type=checkbox]").length>0`);
  await ev(`(()=>{const l=${q('#lang-grid input[value="en"]')}.closest("label");l.id="lang-en-label"})()`);
  if (!(await ev(`${q('#lang-grid input[value="en"]')}.checked`))) await click("#lang-en-label");
  await waitFor("English ticked, 1 selected", `${q('#lang-grid input[value="en"]')}.checked && ${textOf("#lang-selected-summary")}.startsWith("1 ")`, 3000);
}

async function gotoItems(tag) {
  await waitFor(`${tag}: item screen visible`, visible("#item-screen"), 20000);
  await waitFor(`${tag}: #item-pos present`, `/ ${N}$/.test(${textOf("#item-pos")})`);
}

// v7 static checks on the item screen
async function staticChecks(tag) {
  const tags = await ev(`document.querySelectorAll(".tag-chip, #comment-tags, .hint-pill").length`);
  assert(tags === 0, `${tag}: quick tags / tiebreaker hint removed, found ${tags} of .tag-chip/#comment-tags/.hint-pill`);
  await waitFor(`${tag}: guide loaded with full-guide links`, `document.querySelectorAll("#guide a.full-guide-link").length>=2`, 5000);
  const l = await ev(`({links:[...document.querySelectorAll("a.full-guide-link")].map((a)=>({h:a.getAttribute("href"),t:a.getAttribute("target"),r:a.getAttribute("rel")})),
    other:document.querySelectorAll("#guide a:not(.full-guide-link)").length,
    old:document.querySelectorAll("#guide-left, #guide-right").length, sections:document.querySelectorAll("#guide").length})`);
  assert(l.links.every((a) => a.h === GUIDE_URL && a.t === "_blank" && a.r === "noopener noreferrer"), `${tag}: every a.full-guide-link needs the Drive href, target _blank, rel "noopener noreferrer", got ${JSON.stringify(l.links)}`);
  assert(l.other === 0 && l.old === 0 && l.sections === 1, `${tag}: no other guide links, no #guide-left/#guide-right, exactly one #guide: ${JSON.stringify(l)}`);
}

// wide layout: panel right of #main, no page scroll either way, guide scrolls internally
async function wideGuideCheck(tag) {
  const g = await ev(GEOM);
  assertBeside(g, tag);
  assert(g.sw <= g.iw, `${tag}: no horizontal scroll (scrollWidth ${g.sw} > innerWidth ${g.iw})`);
  const s = await ev(`(()=>{const d=document.documentElement;const gd=document.querySelector("#guide"),p=document.querySelector("#guideline-panel");
    const sc=[gd,p].filter(Boolean).find((e)=>/auto|scroll/.test(getComputedStyle(e).overflowY));
    return{sh:d.scrollHeight,ih:innerHeight,scroller:sc?sc.id:null,over:sc?sc.scrollHeight>sc.clientHeight+1:false,gh:gd.getBoundingClientRect().height}})()`);
  assert(s.sh <= s.ih + 1, `${tag}: no vertical page scroll (scrollHeight ${s.sh} > innerHeight ${s.ih})`);
  assert(s.scroller, `${tag}: #guide or #guideline-panel must have overflow-y auto|scroll (guide scrolls internally)`);
  if (s.ih <= 900) assert(s.over, `${tag}: guide content should overflow its own scroller at innerHeight ${s.ih}: ${JSON.stringify(s)}`);
}

// narrow layout: panel BELOW #main, no horizontal scroll
async function narrowGuideCheck(tag) {
  const g = await ev(GEOM);
  assert(g.sw <= g.iw, `${tag}: no horizontal scroll (scrollWidth ${g.sw} > innerWidth ${g.iw})`);
  assert(g.main && g.panel && g.panel.t >= g.main.b - 1, `${tag}: guide panel below #main (panel top ${g.panel?.t}, main bottom ${g.main?.b})`);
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
    return await ev(`JSON.stringify({pos:${textOf("#item-pos")},progress:${textOf("#progress-text")},status:${textOf("#save-status")},export:${textOf("#export-status")},authVisible:${visible("#auth-screen")},itemVisible:${visible("#item-screen")}})`);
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
  const pt = await ev(`(()=>{const e=${q(sel)};if(!e)return null;e.scrollIntoView({block:"center",behavior:"instant"});const b=e.getBoundingClientRect();return{x:b.x+b.width/2,y:b.y+b.height/2}})()`);
  if (!pt) throw new Error("cannot click, no element " + sel);
  await send("Input.dispatchMouseEvent", { type: "mouseMoved", x: pt.x, y: pt.y });
  await send("Input.dispatchMouseEvent", { type: "mousePressed", x: pt.x, y: pt.y, button: "left", clickCount: 1 });
  await send("Input.dispatchMouseEvent", { type: "mouseReleased", x: pt.x, y: pt.y, button: "left", clickCount: 1 });
}

// DEVLABEL_SOFT=1 (debug aid): record failed assertions and keep going, so one run lists every failing check
const softFails = [];
function assert(cond, msg) {
  if (cond) return;
  if (process.env.DEVLABEL_SOFT === "1") { softFails.push(msg); console.error("SOFT FAIL: " + msg); return; }
  throw new Error("assertion failed: " + msg);
}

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
  await openAuth();
  assert((await ev(THEME_STATE)).theme === "dark", "default theme is dark on first visit");
  await themedSweep("auth");

  await submitAuth(true);
  await chooseEnglish();
  await themedSweep("language");
  await click("#lang-submit");
  await gotoItems("after registering");
  await waitFor(`#item-pos "1 / ${N}"`, `${textOf("#item-pos")}===${JSON.stringify(`1 / ${N}`)}`);
  assert(!(await ev(visible("#auth-screen"))), "auth screen hidden once logged in");

  const frames = await ev(FRAME_SAMPLE);
  const fMed = median(frames), fP95 = pct95(frames);
  console.log(`frame time at 1280x900 over 2 s: n=${frames.length} median=${fMed.toFixed(1)} ms p95=${fP95.toFixed(1)} ms`);
  assert(fMed <= 20, `frame interval median ${fMed} ms <= 20`);
  assert(fP95 <= 50, `frame interval p95 ${fP95} ms <= 50`);
  // headless frame times miss GPU cost, so also check the causes directly
  const cost = await ev(`(()=>{const blurred=[...document.querySelectorAll("#item-screen, #item-screen *")]
    .filter((e)=>{const s=getComputedStyle(e);return (s.backdropFilter||s.webkitBackdropFilter||"none")!=="none"}).length;
    const infinite=document.getAnimations().filter((a)=>a.effect&&a.effect.getTiming().iterations===Infinity).length;
    return{blurred,infinite}})()`);
  console.log(`item screen: ${cost.blurred} backdrop-filter elements, ${cost.infinite} infinite animations`);
  assert(cost.blurred === 0, `no backdrop-filter on the item screen, found ${cost.blurred}`);
  assert(cost.infinite <= 3, `at most 3 infinite animations on the item screen, found ${cost.infinite}`);

  await fitCheck("phase 1 1280x900");
  await staticChecks("phase 1");
  await wideGuideCheck("phase 1 1280x900");
  assert(await ev(visible("#guide")), "#guide visible by default on wide");
  assert(!(await ev(visible("#guide-back"))), "#guide-back hidden on wide");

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
  assert(chat.reply < chat.main, `#reply centre ${chat.reply} left of #main centre ${chat.main}`);
  for (let i = 0; i < moved; i++) {
    const before = await ev(textOf("#item-pos"));
    await press("ArrowLeft");
    await waitFor("position moved back", `${textOf("#item-pos")}!==${JSON.stringify(before)}`);
  }
  await waitFor(`back on #item-pos "1 / ${N}"`, `${textOf("#item-pos")}===${JSON.stringify(`1 / ${N}`)}`);

  // G on the wide layout hides and shows the panel; the page must still not scroll
  await press("g");
  await waitFor("guideline panel hidden after g", `${q("#guideline-panel")}.hidden`);
  assert(!(await ev(visible("#guide"))), "#guide hidden after g");
  assert((await ev(`document.documentElement.scrollHeight<=innerHeight+1&&document.documentElement.scrollWidth<=innerWidth`)), "no page scroll with the guide hidden");
  await press("g");
  await waitFor("guideline panel shown after second g", `!${q("#guideline-panel")}.hidden`);
  assert(await ev(visible("#guide")), "#guide visible after second g");

  await press("c");
  await waitFor("comment focused after c", `document.activeElement===${q("#comment")}`);
  await send("Input.insertText", { text: COMMENT });
  await press("Escape");
  await waitFor("comment blurred after Escape", `document.activeElement!==${q("#comment")}`);
  assert(await ev(`${q("#comment")}.value`) === COMMENT, "comment text kept in the box after Escape");

  // theme switch keeps the item and the typed-but-unsaved comment, and survives a reload
  const posNow = await ev(textOf("#item-pos"));
  await setTheme("light", "item");
  assert((await ev(textOf("#item-pos"))) === posNow, "theme switch keeps the current item");
  assert((await ev(`${q("#comment")}.value`)) === COMMENT, "theme switch keeps the unsaved comment");
  await send("Page.reload");
  await waitFor("item screen after reload", `document.readyState==="complete" && ${visible("#item-screen")}`);
  assert((await ev(THEME_STATE)).theme === "light", "light theme survives a reload (localStorage)");
  await assertTheme("light", "after reload");
  await waitFor(`#item-pos "1 / ${N}" after reload`, `${textOf("#item-pos")}===${JSON.stringify(`1 / ${N}`)}`);
  await press("c");
  await send("Input.insertText", { text: COMMENT }); // the reload dropped the draft; retype it
  await press("Escape");
  await setTheme("dark", "item");
  assert((await ev(`${q("#comment")}.value`)) === COMMENT, "comment still there after switching back to dark");

  const firstId = await ev(textOf("#item-id"));
  await press("1");
  await waitFor(`#item-pos "2 / ${N}" after first label`, `${textOf("#item-pos")}===${JSON.stringify(`2 / ${N}`)}`);
  await waitFor('save-status "saved"', `${textOf("#save-status")}.includes("saved")`);
  const saved = await ev(`fetch("/api/state",{headers:{Authorization:"Bearer "+(sessionStorage.getItem("devset_jwt")||localStorage.getItem("devset_jwt"))}}).then(r=>r.json()).then(s=>s.labels[${JSON.stringify(firstId)}])`);
  assert(saved && saved.label === "faithful" && saved.comment === COMMENT, `server stored first label with comment, got ${JSON.stringify(saved)}`);

  // fun layer: milestone 10 = big toast + confetti, 15 = quip, 25 and 50 = big milestone; never a label word
  const keys = ["1", "2", "3"];
  for (let done = 1; done < 50; done++) {
    await labelNext(keys[done % 3], done + 1, keyLatencies);
    const count = done + 1;
    if (count === 10) {
      await checkToast("milestone 10", true, await ev(`window.Logic.milestoneMessage(10,${N})`));
      assert((await ev(`document.querySelectorAll("#confetti > *").length`)) > 0, "confetti pieces appear on milestone 10");
    } else if (count === 15) {
      const t = await checkToast("quip at 15", false, null);
      assert(await ev(`window.Logic.QUIPS.includes(${JSON.stringify(t)})`), `toast at 15 should be one of QUIPS, got ${JSON.stringify(t)}`);
    } else if ([25, 50].includes(count)) await checkToast(`milestone ${count}`, true, await ev(`window.Logic.milestoneMessage(${count},${N})`));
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
    const idx = await ev(`document.querySelectorAll("#grid .cell").length&&fetch("/api/state",{headers:{Authorization:"Bearer "+(sessionStorage.getItem("devset_jwt")||localStorage.getItem("devset_jwt"))}}).then(r=>r.json()).then(s=>s.items.findIndex(i=>i.item_id===${JSON.stringify(args["xss-id"])}))`);
    assert(idx >= 0, "xss item exists in sheet");
    await click(`#grid .cell[data-index="${idx}"]`);
    await waitFor("xss item shown", `${textOf("#item-id")}===${JSON.stringify(args["xss-id"])}`);
    assert(await ev(`${q("#knowledge")}.textContent.includes("<b>x</b><script>")`), "markup shown as literal text in #knowledge");
    assert(await ev(`document.querySelectorAll("#knowledge b, #knowledge script").length`) === 0, "no b/script elements created from item text");
  }

  await send("Page.reload");
  await waitFor("item screen after reload", `document.readyState==="complete" && ${visible("#item-screen")}`);
  assert(!(await ev(visible("#auth-screen"))), "auth screen must not show after reload");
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

// ---- v8: colour zones in the browser ----
const V8_SECTIONS = ["g-intro", "g-labels", "g-decide", "g-unsupported", "g-faithful-risky", "g-halluc-harmless", "g-comment"];
const V8_COLOURS = `(()=>{const h=window.__h;
  const bg=(sel)=>{const e=document.querySelector(sel);return e?h.bgOf(e).slice(0,3).map(Math.round):null};
  const secs={};for(const c of ${JSON.stringify(V8_SECTIONS)}){const n=document.querySelectorAll("#guide .g-sec."+c);const e=n[0];
    secs[c]={count:n.length,key:e?[h.bgOf(e).slice(0,3).map(Math.round).join(","),getComputedStyle(e).borderLeftColor,getComputedStyle(e).borderTopColor].join("|"):null}}
  return{zones:{source:bg(".source"),user:bg(".turn.user .bubble"),bot:bg(".turn.bot .bubble"),reply:bg(".reply-box"),
    faithful:bg('.label-btn[data-label="faithful"]'),hallucination:bg('.label-btn[data-label="hallucination"]'),uncertain:bg('.label-btn[data-label="uncertain"]')},secs}})()`;

function v8Lab(c) {
  const lin = c.map((x) => { x /= 255; return x <= 0.04045 ? x / 12.92 : Math.pow((x + 0.055) / 1.055, 2.4); });
  const X = (0.4124564 * lin[0] + 0.3575761 * lin[1] + 0.1804375 * lin[2]) / 0.95047;
  const Y = 0.2126729 * lin[0] + 0.7151522 * lin[1] + 0.0721750 * lin[2];
  const Z = (0.0193339 * lin[0] + 0.1191920 * lin[1] + 0.9503041 * lin[2]) / 1.08883;
  const f = (v) => (v > 216 / 24389 ? Math.cbrt(v) : (24389 / 27 * v + 16) / 116);
  return [116 * f(Y) - 16, 500 * (f(X) - f(Y)), 200 * (f(Y) - f(Z))];
}
const v8DeltaE = (a, b) => Math.hypot(...v8Lab(a).map((x, i) => x - v8Lab(b)[i]));

// no word of the reply is split across lines (overflow-wrap:anywhere next to the floated tag broke "Rep|ly")
const V8_SPLIT_WORDS = `(()=>{const n=[...document.querySelector("#reply").childNodes].find((c)=>c.nodeType===3);if(!n)return[];
  const out=[];const re=/\\S+/g;let m;while((m=re.exec(n.data))){const r=document.createRange();r.setStart(n,m.index);r.setEnd(n,m.index+m[0].length);
  const tops=new Set([...r.getClientRects()].filter((x)=>x.width>0).map((x)=>Math.round(x.top)));if(tops.size>1)out.push(m[0]);}return out})()`;

async function v8ColourCheck(tag) {
  const split = await ev(V8_SPLIT_WORDS);
  assert(!split.length, `${tag}: reply words split across lines: ${JSON.stringify(split)}`);
  // resting buttons need an unlabelled item; the bot-bubble zone needs an item with a bot history turn
  await ev(`document.activeElement&&document.activeElement.blur()`); // arrows must reach the app, not a focused field
  // item order is shuffled per user and the chat sweep may leave us on the last item, so scan left, then right
  const v8Wanted = `${textOf("#current-label")}==="unlabelled"&&!!document.querySelector(".turn.bot .bubble")`;
  scan: for (const key of ["ArrowLeft", "ArrowRight"]) {
    for (let i = 0; i < 200; i++) {
      if (await ev(v8Wanted)) break scan;
      await press(key);
      await sleep(60);
    }
  }
  assert(await ev(`!!document.querySelector(".turn.bot .bubble")`), `${tag}: found no unlabelled item with a bot turn`);
  await send("Input.dispatchMouseEvent", { type: "mouseMoved", x: 1, y: 1 });
  await ev(`document.activeElement&&document.activeElement.blur()`);
  await sleep(350); // let hover/transition settle
  await installHelpers();
  const r = await ev(V8_COLOURS);
  for (const [k, v] of Object.entries(r.zones)) assert(v, `${tag}: zone element missing for ${k} (needs a user and a bot bubble in the chat)`);
  const names = Object.keys(r.zones);
  for (let i = 0; i < names.length; i++) for (let j = i + 1; j < names.length; j++) {
    const a = r.zones[names[i]], b = r.zones[names[j]];
    if (!a || !b) continue;
    const d = v8DeltaE(a, b);
    assert(d >= 6, `${tag}: background of ${names[i]} rgb(${a}) vs ${names[j]} rgb(${b}) dE ${d.toFixed(1)} < 6`);
  }
  for (const c of V8_SECTIONS) assert(r.secs[c].count === 1, `${tag}: #guide .g-sec.${c} should exist once, found ${r.secs[c].count}`);
  const distinct = new Set(Object.values(r.secs).map((s) => s.key)).size;
  assert(distinct >= 5, `${tag}: guide section backgrounds/borders need >= 5 distinct, got ${distinct}: ${JSON.stringify(r.secs)}`);
}

async function v8ThemedColours() {
  await setViewport(1366, 768, false, false);
  for (const theme of ["dark", "light"]) {
    await setTheme(theme, "v8 colours");
    await v8ColourCheck(`v8 ${theme} 1366x768`);
  }
  await setTheme("dark", "v8 colours");
}

async function loginAgain() {
  await openAuth();
  await submitAuth(false);
  await gotoItems("after login");
}

async function phase2() {
  await loginAgain();
  assert(!(await ev(visible("#auth-screen"))), "auth screen must not show after login");
  await waitFor(`progress "50 / ${N}" after restart`, `${textOf("#progress-text")}===${JSON.stringify(`50 / ${N}`)}`);
  assert((await ev(THEME_STATE)).theme === "dark", "fresh browser profile starts in dark");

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
      await wideGuideCheck(tag);
      await fitCheck(tag);
      await fontCheck(tag);
      assert(!(await ev(visible("#guide-back"))), `${tag}: #guide-back not visible on wide layout`);
    } else await narrowGuideCheck(tag);

    const chips = await ev(CHIP_HEIGHTS);
    assert(chips && chips.length >= 4, `${tag}: topbar has visible chips, got ${JSON.stringify(chips)}`);
    const hs = chips.map((c) => c.h);
    assert(Math.max(...hs) - Math.min(...hs) <= 1, `${tag}: topbar children equal height +-1, got ${JSON.stringify(chips)}`);
    const clipped = await ev(`(()=>{const tb=document.querySelector("#topbar").getBoundingClientRect();
      return [...document.querySelectorAll("#topbar > *")].filter((e)=>e.getClientRects().length).map((e)=>{const r=e.getBoundingClientRect();
        return{id:e.id||e.className,l:r.left,r:r.right,t:r.top,b:r.bottom}}).filter((r)=>r.l<tb.left-1||r.r>tb.right+1||r.t<tb.top-1||r.b>tb.bottom+1||r.r>innerWidth)})()`);
    assert(!clipped.length, `${tag}: every topbar control (incl. Guideline button) fully inside the topbar, clipped: ${JSON.stringify(clipped)}`);
    const bh = g.btns.map((b) => b.h), bw = g.btns.map((b) => b.w);
    assert(Math.max(...bh) - Math.min(...bh) <= 1, `${tag}: label buttons equal height +-1, got ${JSON.stringify(g.btns)}`);
    if (w === 360) assert(bw.every((x) => x >= 0.9 * g.main.w), `${tag}: label buttons >= 90% of #main width ${g.main.w}, got ${JSON.stringify(bw)}`);
    else assert(Math.max(...bw) - Math.min(...bw) <= 1, `${tag}: label buttons equal width +-1, got ${JSON.stringify(g.btns)}`);
    if (w === 360 || w === 768) await guideJump(tag);
  }

  // v7: toggle placement, screenshots and contrast in both themes on the item screen, then the narrow guide
  await themedSweep("item");
  await guideShots();

  // the fit/chat sweep at 1366x768 in both themes (all N items)
  await setTheme("dark", "chat sweep");
  await chatSweep(1366, 768);
  await setTheme("light", "chat sweep");
  await chatSweep(1366, 768);
  await setTheme("dark", "chat sweep");
  await v8ThemedColours();

  await setViewport(1280, 900, false, false);
  await ev(`document.activeElement&&document.activeElement.blur();window.scrollTo(0,0)`);
  if (await ev(`${q("#guideline-panel")}.hidden`)) await press("g");
  await waitFor("guideline panel visible again at 1280", `!${q("#guideline-panel")}.hidden`, 3000);

  // partial export: refused with the missing count, then the confirm modal appears; Escape closes it
  await click("#export-btn");
  await waitFor(`export refused with missing count ${N - 50}`, `${textOf("#export-status")}.includes(${JSON.stringify(String(N - 50))})`);
  await waitFor("export confirm modal shown", `!${q("#export-modal")}.hidden`, 3000);
  await press("Escape");
  await waitFor("export confirm modal closed", `${q("#export-modal")}.hidden`, 3000);

  // one real tap on a phone-sized screen
  await setViewport(360, 740, true, true);
  if ((await ev(textOf("#current-label"))) !== "unlabelled") {
    await press("u");
    await waitFor("an unlabelled item after pressing u", `${textOf("#current-label")}==="unlabelled"`);
  }
  const doneOf = async () => Number((await ev(textOf("#progress-text"))).split(" / ")[0]);
  const beforeTap = await doneOf();
  const pt = await ev(`(()=>{const e=${q('.label-btn[data-label="faithful"]')};e.scrollIntoView({block:"center",behavior:"instant"});const b=e.getBoundingClientRect();return{x:b.x+b.width/2,y:b.y+b.height/2}})()`);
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
  await waitFor("export done in #export-status", `${textOf("#export-status")}.includes(${JSON.stringify(`Exported ${N} rows`)})`);
  await shot("screenshot.png");
}

// admin page (the user was made admin by the test before this phase): theme toggle exists, flips, does not overlap
async function phase3() {
  await openAuth();
  await submitAuth(false);
  await gotoItems("admin user login");
  await send("Page.navigate", { url: new URL("admin", args.url).href });
  await waitFor("admin page loaded", `document.readyState==="complete" && !!document.querySelector("#admin-main") && !document.querySelector("#admin-main").hidden`, 20000);
  assert((await ev(THEME_STATE)).exists, "admin page has #theme-toggle");
  assert((await ev(THEME_STATE)).theme === "dark", "admin page starts in dark");
  await themedSweep("admin");
  await v10Admin();
}

// v10: admin user management through the real modals
const V10_USER = "v10newbie", V10_PW = "pw-first1", V10_PW2 = "pw-reset9";
const v10Row = (name) => `[...document.querySelectorAll("#users-tbody tr")].find((tr)=>(tr.querySelector(".td-username")?.textContent||"").trim()===${JSON.stringify(name)})`;
const v10Api = (path, user, pass) => `fetch(${JSON.stringify(path)},{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({username:${JSON.stringify(user)},password:${JSON.stringify(pass)}})}).then((r)=>r.status)`;

// tags the action button of a row so click() can reach it
async function v10ClickAct(name, cls) {
  const ok = await ev(`(()=>{document.querySelectorAll("[data-v10]").forEach((e)=>e.removeAttribute("data-v10"));const tr=${v10Row(name)};const b=tr&&tr.querySelector(${JSON.stringify("." + cls)});if(!b)return false;b.setAttribute("data-v10","1");return true})()`);
  assert(ok, `v10: row ${name} has a .${cls} button`);
  await click('[data-v10="1"]');
}

async function v10Admin() {
  await setViewport(1280, 900, false, false);
  await ev(`window.scrollTo(0,0)`);

  // the logged-in admin's own row offers neither Delete nor the admin toggle
  assert(await ev(`!!${v10Row(args.user)}`), "v10: admin sees own row");
  assert(await ev(`!${v10Row(args.user)}.querySelector(".act-delete")`), "v10: own row has no Delete button");
  assert(await ev(`!!${v10Row(args.user)}.querySelector(".act-password")`), "v10: own row still has Reset password");

  // add user: mismatched passwords are caught client side, shown inline in the modal
  await click("#add-user-btn");
  await waitFor("v10: add-user modal visible", visible("#user-modal"), 3000);
  assert(await ev(`${q("#user-modal")}.contains(document.activeElement)`), "v10: focus moves into the add-user modal");
  await typeInto("#um-username", V10_USER);
  await typeInto("#um-password", V10_PW);
  await typeInto("#um-password2", "does-not-match");
  await click("#um-save");
  await waitFor("v10: mismatch error shown in #um-error", `${textOf("#um-error")}.length>0`, 3000);
  assert(await ev(visible("#user-modal")), "v10: modal stays open on a mismatch");
  await typeInto("#um-password2", V10_PW);
  assert(await ev(`${q("#um-langs")}.querySelectorAll("input[type=checkbox]").length>3`), "v10: #um-langs lists language checkboxes");
  await ev(`(()=>{const c=${q('#um-langs input[value="en_dev"]')};(c.closest("label")||c).id="v10-lang-en"})()`);
  await click("#v10-lang-en");
  await ev(`window.scrollTo(0,0)`);
  for (const theme of ["dark", "light"]) {
    // the modal overlay covers #theme-toggle, so flip the theme with a scripted click (mouse clicks would hit the overlay)
    if ((await ev(THEME_STATE)).theme !== theme) await ev(`${q("#theme-toggle")}.click()`);
    await waitFor(`v10: data-theme is ${theme} behind the modal`, `document.documentElement.dataset.theme===${JSON.stringify(theme)}`, 3000);
    await sleep(350);
    assert(await ev(visible("#user-modal")), `v10: add-user modal still open in ${theme}`);
    await shot(`admin-modal-${theme}-1280x900.png`);
    await contrastCheck(`v10 add-user modal ${theme}`);
  }
  await ev(`${q("#theme-toggle")}.click()`);
  await waitFor("v10: back to dark behind the modal", `document.documentElement.dataset.theme==="dark"`, 3000);
  await click("#um-save");
  await waitFor("v10: add-user modal closes after saving", `${q("#user-modal")}.hidden`, 8000);
  await waitFor("v10: new user row appears", `!!${v10Row(V10_USER)}`, 8000);
  assert(await ev(`/\\S/.test(${textOf("#admin-status")})`), "v10: #admin-status reports the result");
  assert(await ev(`${v10Row(V10_USER)}.textContent.includes("EN_DEV")`), "v10: new user row shows the chosen language");
  assert(await ev(`/missing/i.test(${v10Row(V10_USER)}.textContent)`), "v10: admin-created user shows consent as missing");
  assert(await ev(`!/missing/i.test(${v10Row(args.user)}.textContent)`), "v10: the signed-up admin shows a consent date");

  // duplicate username: server error shown inline, modal stays open
  await click("#add-user-btn");
  await waitFor("v10: add-user modal visible (dup)", visible("#user-modal"), 3000);
  await typeInto("#um-username", V10_USER);
  await typeInto("#um-password", V10_PW);
  await typeInto("#um-password2", V10_PW);
  await click("#um-save");
  await waitFor("v10: duplicate username error in #um-error", `${textOf("#um-error")}.length>0`, 8000);
  assert(await ev(visible("#user-modal")), "v10: modal stays open on a server error");
  // at 360px the page does not scroll sideways with the modal open; Escape closes it
  await setViewport(360, 780, true, true);
  const g = await ev(`({sw:document.documentElement.scrollWidth,iw:innerWidth})`);
  assert(g.sw <= g.iw, `v10: 360px with modal open: no horizontal page scroll (${g.sw} > ${g.iw})`);
  await shot("admin-modal-dark-360x780.png");
  await press("Escape");
  await waitFor("v10: Escape closes the add-user modal", `${q("#user-modal")}.hidden`, 3000);
  const g2 = await ev(`({sw:document.documentElement.scrollWidth,iw:innerWidth})`);
  assert(g2.sw <= g2.iw, `v10: 360px admin page: no horizontal page scroll (${g2.sw} > ${g2.iw})`);
  await setViewport(1280, 900, false, false);

  // languages
  await v10ClickAct(V10_USER, "act-langs");
  await waitFor("v10: languages modal visible", visible("#lang-modal"), 3000);
  assert(await ev(`${q('#lm-langs input[value="en_dev"]')}.checked`), "v10: languages modal pre-ticked from the row");
  await ev(`[...${q("#lm-langs")}.querySelectorAll("input[type=checkbox]:checked")].forEach((c)=>c.click());${q('#lm-langs input[value="de"]')}.click()`);
  await click("#lm-save");
  await waitFor("v10: languages modal closes", `${q("#lang-modal")}.hidden`, 8000);
  await waitFor("v10: row now shows DE only", `(()=>{const r=${v10Row(V10_USER)};return !!r&&r.textContent.includes("DE")&&!r.textContent.includes("EN_DEV")})()`, 8000);

  // make another user an admin, check it survives a refresh (saved server side), then revoke it again
  const v10AdminBtn = (name) => `(${v10Row(name)}?.querySelector(".grant, .revoke")?.textContent||"").trim()`;
  assert((await ev(v10AdminBtn(V10_USER))) === "Make Admin", "v10: other users' rows offer Make Admin");
  await v10ClickAct(V10_USER, "grant");
  await waitFor("v10: button flips to Revoke Admin", `${v10AdminBtn(V10_USER)}==="Revoke Admin"`, 8000);
  await click("#refresh-btn");
  await waitFor("v10: still an admin after refresh", `${v10AdminBtn(V10_USER)}==="Revoke Admin"`, 8000);
  await v10ClickAct(V10_USER, "revoke");
  await waitFor("v10: button flips back to Make Admin", `${v10AdminBtn(V10_USER)}==="Make Admin"`, 8000);
  await click("#refresh-btn");
  await waitFor("v10: no longer an admin after refresh", `${v10AdminBtn(V10_USER)}==="Make Admin"`, 8000);

  // password reset
  await v10ClickAct(V10_USER, "act-password");
  await waitFor("v10: password modal visible", visible("#pw-modal"), 3000);
  await typeInto("#pw-new", V10_PW2);
  await typeInto("#pw-new2", "nope-nope");
  await click("#pw-save");
  await waitFor("v10: password mismatch error in #pw-error", `${textOf("#pw-error")}.length>0`, 3000);
  await typeInto("#pw-new2", V10_PW2);
  await click("#pw-save");
  await waitFor("v10: password modal closes", `${q("#pw-modal")}.hidden`, 8000);
  assert((await ev(v10Api("/api/auth/login", V10_USER, V10_PW))) === 401, "v10: old password no longer logs in");
  assert((await ev(v10Api("/api/auth/login", V10_USER, V10_PW2))) === 200, "v10: new password logs in");

  // consent screen for the admin-created user (fresh login through the UI), then back to the admin
  await v10LoginAs(V10_USER, V10_PW2);
  await waitFor("v10: #consent-screen right after first login", visible("#consent-screen"), 15000);
  assert(!(await ev(visible("#item-screen"))), "v10: item screen hidden while consent is missing");
  assert(!(await ev(visible("#profile-screen"))), "v10: language screen hidden while consent is missing");
  assert(await ev(`${q("#consent-screen")}.innerText.includes("Consent to take part")`), "v10: consent screen shows the text");
  await ev(`${q("#consent-screen input[type=checkbox]")}.id="v10-consent-box"`);
  await click("#v10-consent-box");
  await waitFor("v10: #consent-accept enabled after ticking the box", `${q("#consent-accept")}.disabled===false`, 3000);
  await click("#consent-accept");
  await waitFor("v10: consent saved (no error shown)", `!${textOf("#consent-error")}`, 3000).catch(async () => { throw new Error("consent error: " + (await ev(textOf("#consent-error")))); });
  await waitFor("v10: consent screen closes after accepting", `!(${visible("#consent-screen")})`, 8000);
  await v10LoginAs(args.user, args.pass);
  await gotoItems("v10 admin re-login");
  await send("Page.navigate", { url: new URL("admin", args.url).href });
  await waitFor("v10: admin page loaded again", `document.readyState==="complete" && !!document.querySelector("#admin-main") && !document.querySelector("#admin-main").hidden && !!${v10Row(V10_USER)}`, 20000);
  assert(await ev(`!/missing/i.test(${v10Row(V10_USER)}.textContent)`), "v10: consent column updated after accepting");

  // delete: needs the username typed
  await v10ClickAct(V10_USER, "act-delete");
  await waitFor("v10: delete modal visible", visible("#delete-modal"), 3000);
  assert(await ev(`${q("#delete-modal")}.innerText.includes(${JSON.stringify(V10_USER)})`), "v10: delete modal names the user");
  assert(await ev(`${q("#dm-delete")}.disabled===true`), "v10: Delete disabled before typing the username");
  await typeInto("#dm-confirm-input", "wrong-name");
  assert(await ev(`${q("#dm-delete")}.disabled===true`), "v10: Delete disabled for a wrong username");
  await typeInto("#dm-confirm-input", V10_USER);
  await waitFor("v10: Delete enabled for the exact username", `${q("#dm-delete")}.disabled===false`, 3000);
  await click("#dm-delete");
  await waitFor("v10: delete modal closes", `${q("#delete-modal")}.hidden`, 8000);
  await waitFor("v10: deleted row is gone", `!${v10Row(V10_USER)}`, 8000);
  assert((await ev(v10Api("/api/auth/login", V10_USER, V10_PW2))) === 401, "v10: deleted user can no longer log in");
}
try {
  await launch();
  await (args.phase === "1" ? phase1() : args.phase === "2" ? phase2() : args.phase === "3" ? phase3() : Promise.reject(new Error("--phase must be 1, 2 or 3")));
  if (softFails.length) throw new Error(`${softFails.length} soft failures, first: ${softFails[0]}`);
  if (pageErrors.length) throw new Error("uncaught page exceptions: " + pageErrors.join(" | "));
  console.log(`OK phase ${args.phase}`);
  cleanup();
  process.exit(0);
} catch (e) {
  console.error("FAIL: " + (e?.message || e));
  cleanup();
  process.exit(1);
}
