// The reader's own order in a real browser: search -> 더 보기 -> 25th book -> save to 내 서재 -> back to the
// same place -> open the saved book again. No library is asked: /api answers come from this file.
//   PYTHON=.venv/bin/python node scripts/search_return_browser_test.mjs [width,width]
// BROWSER_MEMORY=1 runs it with the browser's own back/forward memory on (off by default, the harder case).
// APP_URL uses a running app instead of starting one; CHROME names the browser. Needs Node 22 and Chrome.
import assert from "node:assert/strict";
import {spawn} from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import {fileURLToPath} from "node:url";

const ROOT = path.join(path.dirname(fileURLToPath(import.meta.url)), "..");
const SIZES = {188: 406, 375: 812, 1280: 900}; // 188 is a 375 phone at 200%
const widths = (process.argv[2] || "375,1280,188").split(",").map(Number);
const CHROME = process.env.CHROME || ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "/usr/bin/google-chrome", "/usr/bin/chromium"]
    .find(file => fs.existsSync(file));
assert.ok(CHROME, "Chrome is needed; set CHROME to its path");
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const freePort = () => new Promise(resolve => {
    const server = http.createServer().listen(0, "127.0.0.1", () => { const {port} = server.address(); server.close(() => resolve(port)); });
});
const children = [];
const profile = fs.mkdtempSync(path.join(os.tmpdir(), "soulib-return-"));
function cleanUp() {
    children.forEach(child => child.kill());
    try { fs.rmSync(profile, {recursive: true, force: true, maxRetries: 3}); } catch (_) { /* the browser may still be closing */ }
}

let app = process.env.APP_URL;
if (!app) {
    const port = await freePort();
    children.push(spawn(process.env.PYTHON || "python3", ["-c",
        "import sys; sys.path.insert(0, 'web'); import app_search; app_search.app.run(host='127.0.0.1', port=int(sys.argv[1]), threaded=True)", String(port)],
    {cwd: ROOT, stdio: "ignore"}));
    app = `http://127.0.0.1:${port}`;
}

// ---- 90 made-up books. Every third one is on loan everywhere; 서초 lends the rest by subscription.
const books = query => Array.from({length: 90}, (_, i) => {
    const title = `${query} 이야기 ${i + 1}`, author = `지은이${i + 1}`, publisher = `출판사${i + 1}`;
    const key = `meta:${title.replace(/\s/g, "")}|${author}`;
    const out = i % 3 === 2;
    const libraries = [out ? {code: "mapo", name: "마포", short: "마포", loan: {total: 1, loaned: 1, reserved: 0}}
        : {code: "seocho_subs", name: "서초", short: "서초", service_type: "Subscription"}];
    return {title, author, publisher, group_key: key, live_detail_key: key, libraries, counts: {total: 1},
        live_detail_url: `/live_book?${new URLSearchParams({title, author, publisher, key})}`};
});
let asked = [];
let slowFinal = 0;
const answer = params => {
    const all = books(params.get("query") + (params.get("refine") ? ` ${params.get("refine")}` : ""));
    const lendable = all.filter(book => book.libraries[0].code !== "mapo");
    const list = params.get("loan") ? lendable : all;
    const offset = Number(params.get("offset")), items = list.slice(offset, offset + Number(params.get("limit")));
    return {items, total: all.length, page_size: items.length, loan_total: lendable.length,
        filters: {providers: ["교보"], libraries: ["마포", "서초"]}, meta: {searched_libraries: 2, successful_libraries: 2}};
};
const proxy = http.createServer(async (request, response) => {
    const url = new URL(request.url, "http://localhost");
    if (url.pathname.startsWith("/api/")) {
        asked.push(url.pathname + url.search);
        if (url.pathname !== "/api/live_search") {
            response.writeHead(503, {"Content-Type": "application/json"}).end("{}");
            return;
        }
        const final = answer(url.searchParams);
        if (!url.searchParams.get("stream")) {
            response.writeHead(200, {"Content-Type": "application/json"}).end(JSON.stringify(final));
            return;
        }
        response.writeHead(200, {"Content-Type": "application/x-ndjson"});
        response.write(JSON.stringify({stage: "early", items: final.items.slice(0, 12), pending: [{code: "mapo", name: "마포", short: "마포"}]}) + "\n");
        await sleep(slowFinal);
        response.end(JSON.stringify({stage: "final", ...final}) + "\n");
        return;
    }
    const upstream = http.request(app + request.url, {method: request.method, headers: {...request.headers, host: new URL(app).host}}, answered => {
        response.writeHead(answered.statusCode, answered.headers);
        answered.pipe(response);
    });
    upstream.on("error", () => response.writeHead(502).end());
    request.pipe(upstream);
});
await new Promise(resolve => proxy.listen(0, "127.0.0.1", resolve));
const BASE = `http://127.0.0.1:${proxy.address().port}`;

// ---- the browser
const debugPort = await freePort();
// The browser may bring a page back whole (its own memory) or load it again; the list must be right both ways.
const REMEMBERS = process.env.BROWSER_MEMORY === "1";
children.push(spawn(CHROME, ["--headless=new", ...(REMEMBERS ? [] : ["--disable-features=BackForwardCache"]), `--remote-debugging-port=${debugPort}`, `--user-data-dir=${profile}`, "--hide-scrollbars",
    "--no-first-run", "--no-default-browser-check", ...(process.env.CI ? ["--no-sandbox"] : []), "about:blank"], {stdio: "ignore"}));
async function until(check, what, limit = 20000) {
    const end = Date.now() + limit;
    for (;;) {
        let value = null;
        try { value = await check(); } catch (_) { /* between two pages */ }
        if (value) return value;
        if (Date.now() > end) throw new Error(`waited too long for ${what}`);
        await sleep(60);
    }
}
const version = await until(async () => (await fetch(`http://127.0.0.1:${debugPort}/json/version`)).json(), "Chrome");
await until(async () => (await fetch(`${app}/robots.txt`)).ok, "the app", 40000);
const socket = new WebSocket(version.webSocketDebuggerUrl);
await new Promise(resolve => socket.addEventListener("open", resolve, {once: true}));
let lastId = 0;
const waiting = new Map();
socket.addEventListener("message", event => {
    const message = JSON.parse(event.data);
    const promise = waiting.get(message.id);
    if (!promise) return;
    waiting.delete(message.id);
    if (message.error) promise.reject(new Error(message.error.message));
    else promise.resolve(message.result);
});
const send = (method, params = {}, sessionId) => new Promise((resolve, reject) => {
    waiting.set(++lastId, {resolve, reject});
    socket.send(JSON.stringify({id: lastId, method, params, sessionId}));
});
let sessionId;
const run = async code => {
    const {result, exceptionDetails} = await send("Runtime.evaluate", {expression: code, awaitPromise: true, returnByValue: true}, sessionId);
    if (exceptionDetails) throw new Error(exceptionDetails.exception?.description || exceptionDetails.text);
    return result.value;
};
const open = async address => { await send("Page.navigate", {url: BASE + address}, sessionId); await sleep(150); };
const CARDS = "[...document.querySelectorAll('#results .js-book-card')]";
const state = () => run(`(() => { const cards = ${CARDS}; const seen = cards.filter(card => !card.hidden);
    const lead = seen.find(card => card.getBoundingClientRect().bottom > 0);
    return {keys: cards.map(card => card.dataset.groupKey), shown: seen.length, y: Math.round(scrollY),
        lead: lead && lead.dataset.groupKey, top: lead && Math.round(lead.getBoundingClientRect().top), status: document.getElementById("status").innerText,
        lines: seen.map(card => card.querySelector(".meta-avail").textContent), url: location.pathname + location.search,
        input: document.getElementById("query").value, loan: document.getElementById("loan-toggle").checked,
        refine: document.getElementById("refine-toggle").checked, more: getComputedStyle(document.getElementById("load-more")).display !== "none"}; })()`);
const ready = (count, what) => until(async () => {
    const now = await state();
    return location(now) && now.shown >= count && now.status.includes("권") && now;
}, what);
const location = now => now.url.startsWith("/search");
const showCard = index => run(`${CARDS}.filter(card => !card.hidden)[${index}].scrollIntoView({block: "center", behavior: "instant"})`);
const pressCard = async index => {
    const title = await run(`(() => { const card = ${CARDS}.filter(card => !card.hidden)[${index}]; const title = card.querySelector(".title").textContent; card.click(); return title; })()`);
    await until(() => run(`window.location.pathname === "/live_book" && document.readyState === "complete"`), "the book page");
    return title;
};
const closeBook = () => run(`document.querySelector(".detail-icon-btn").click()`);
const browserBack = () => run("history.back()");
const same = (before, after, what) => {
    for (const name of ["keys", "shown", "lead", "url", "status", "lines", "input", "loan", "refine", "more"]) {
        assert.deepEqual(after[name], before[name], `${what}: ${name}`);
    }
    assert.ok(Math.abs(after.top - before.top) <= 2, `${what}: the first card on screen sits at ${after.top}, not ${before.top}`);
};
async function comeBack(before, how, what) {
    asked = [];
    await how();
    await ready(before.shown, what);
    await sleep(500); // later layout or a late request would show here
    const after = await state();
    same(before, after, what);
    assert.deepEqual(asked, [], `${what}: coming back asks no library`);
}

async function journey(width) {
    const {browserContextId} = await send("Target.createBrowserContext");
    const {targetId} = await send("Target.createTarget", {url: "about:blank", browserContextId});
    ({sessionId} = await send("Target.attachToTarget", {targetId, flatten: true}));
    await send("Page.enable", {}, sessionId);
    await send("Emulation.setDeviceMetricsOverride", {width, height: SIZES[width] || 812, deviceScaleFactor: 1, mobile: width < 700}, sessionId);
    await open("/robots.txt");
    await run(`localStorage.setItem("soulib.analytics.optOut", "1");
        localStorage.setItem("soulib.libraryPreferences.v1", JSON.stringify({version: 1, libraries: [{code: "seocho_subs", name: "서초"}]}))`);
    slowFinal = 0;

    // 1. more, the 25th book, close; then the browser's own back
    await open("/search?q=한강");
    await ready(20, "the first page");
    await run(`document.getElementById("load-more").click()`);
    await ready(40, "더 보기");
    await showCard(24);
    await sleep(500);
    let before = await state();
    assert.ok(before.y > 500, "the 25th book is well down the page");
    let title = await pressCard(24);
    assert.equal(title, "한강 이야기 25");
    await comeBack(before, closeBook, `${width} close`);
    await pressCard(24);
    await comeBack(before, browserBack, `${width} browser back`);

    // 2. save it from the book page, come back, open it again from 내 서재
    await pressCard(24);
    await run(`document.querySelector("[data-detail-shelf]").click()`);
    await until(() => run(`!!document.querySelector("[data-shelf-picker-list]")`), "the shelf sheet");
    await run(`document.querySelector("[data-shelf-picker-list]").click(); window.SoulibShelfPicker.close()`);
    await comeBack(before, closeBook, `${width} after saving`);
    assert.ok(await run(`${CARDS}[24].querySelector(".js-shelf-add").classList.contains("is-saved")`), "the card shows the book as saved");
    assert.equal(await run(`document.querySelectorAll("#results .is-saved").length`), 1, "only that book is saved");
    await open("/my-shelf");
    const saved = await until(() => run(`(() => { const shelf = window.SoulibShelf; const state = JSON.parse(localStorage.getItem("soulib.myShelf.v1"));
        const books = Object.values(state.books); return shelf && books.length === 1 && books[0]; })()`), "the shelf");
    assert.deepEqual([saved.title, saved.author, saved.publisher], [title, "지은이25", "출판사25"]);
    await open(saved.live_detail_url);
    await until(() => run(`document.readyState === "complete" && document.body.innerText.includes(${JSON.stringify(title)})`), "the saved book");
    // The list is still there two pages further back.
    await run("history.go(-2)");
    await ready(40, "back from 내 서재");
    await sleep(400);
    same(before, await state(), `${width} back past 내 서재`);

    // 3. a new search starts at the top, and does not take the old place along
    await run(`document.getElementById("query").value = "바다"; search()`);
    const fresh = await until(async () => { const now = await state(); return now.status.includes("바다") && now.shown === 20 && now; }, "a new search");
    assert.ok(fresh.keys.every(key => key.includes("바다")) && fresh.y < 200, `a new search starts at the top (${fresh.y})`);
    await open("/search?q=한강");
    const again = await ready(20, "the same words typed again");
    assert.deepEqual([again.shown, again.y], [20, 0], "typing the same words again is a new search");
    assert.ok(asked.some(url => url.startsWith("/api/live_search")), "and it asks the libraries");

    // 4. 대출 가능만 and 결과 내 재검색
    await open("/search?q=한강&loan=1");
    await ready(20, "대출 가능만");
    await until(async () => (await state()).more, "더 보기 with 대출 가능만");
    await run(`document.getElementById("load-more").click()`);
    await ready(40, "more with 대출 가능만");
    await showCard(24);
    await sleep(500);
    before = await state();
    await pressCard(24);
    await comeBack(before, closeBook, `${width} 대출 가능만`);
    await open("/search?q=한강");
    await ready(20, "before 재검색");
    await run(`document.getElementById("refine-toggle").click(); document.getElementById("query").value = "소설"; runTopSearch()`);
    await until(async () => (await state()).status.includes("소설"), "재검색");
    await showCard(15);
    await sleep(500);
    before = await state();
    await pressCard(15);
    await comeBack(before, closeBook, `${width} 재검색`);

    // 5. left before every library had answered: the cards stay, the rest is filled in once
    slowFinal = 2500;
    await open("/search?q=강");
    await until(async () => (await state()).shown === 12, "the early answer");
    await showCard(8);
    await sleep(300);
    before = await state();
    await pressCard(8);
    asked = [];
    await closeBook();
    await until(async () => (await state()).shown === 12, "the early cards again");
    const early = await state();
    assert.equal(early.lead, before.lead, `${width} left early: the place is kept`);
    const full = await ready(20, "the full answer");
    assert.equal(new Set(full.keys).size, full.keys.length, "no book twice");
    assert.deepEqual(full.keys.slice(0, 12), before.keys, "early cards keep their order");
    assert.equal(full.lead, before.lead, `${width} left early: the place stays when the answer is in`);
    assert.equal(asked.filter(url => url.startsWith("/api/live_search")).length, 1, "an unfinished search is asked once more, not more often");
    await send("Target.disposeBrowserContext", {browserContextId});
    console.log(`search return journey ${width}${REMEMBERS ? " (browser memory on)" : ""}: ok`);
}

let failed = null;
try {
    for (const width of widths) await journey(width);
} catch (error) {
    failed = error;
}
socket.close();
proxy.closeAllConnections();
proxy.close();
cleanUp();
if (failed) {
    console.error(failed);
    process.exit(1);
}
process.exit(0);
