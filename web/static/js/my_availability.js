/*
 * 2-5 "내 도서관에서 지금 빌릴 수 있음": one line under a search card, asked
 * only of the reader's saved libraries that hold the book, after the search
 * has finished. Five texts only: "<도서관> 대출 가능", "<도서관> 바로 읽기",
 * "<도서관> 대출 중 · 대기 N명", "<도서관> 대출 중 · 대기 없음", or nothing.
 */
(function () {
    const MAX_REQUESTS = 30;      // status requests per search
    const CONCURRENCY = 3;        // books asked at the same time
    const REUSE_MS = 120000;      // same book + library, same as the server's reuse
    const STORE_KEY = "soulib.myAvailability.v1";
    // Libraries search cards do not ask (the detail page still asks every library).
    // Add a code here if a library's status check becomes too slow to show on cards.
    const SKIP_CARD_STATUS = new Set([]);

    function text(value) {
        return String(value == null ? "" : value).trim();
    }

    function label(lib) {
        return text(lib.short) || text(lib.name) || text(lib.code);
    }

    // One library, however many ways it lends: seocho and seocho_subs are one place
    // (same rule as SoulibLibraryPreferences.placeOf and the book page).
    function placeOf(code) {
        return text(code).replace(/_(owned|subs)$/, "");
    }

    // A saved entry with a code matches every code of that library: 서초 saved also
    // makes 서초 구독형's copy "내 도서관". Old name-only entries match by name.
    function isSaved(lib, saved) {
        const place = placeOf(lib && lib.code);
        const names = [text(lib && lib.short), text(lib && lib.name)].filter(Boolean);
        return saved.some(item => (text(item.code) ? place && placeOf(item.code) === place : names.includes(text(item.name))));
    }

    // The book's copies at the reader's saved libraries, one per library.
    function savedHoldings(book, saved) {
        const seen = new Set();
        return (Array.isArray(book && book.libraries) ? book.libraries : []).filter(lib => {
            if (!lib || !isSaved(lib, saved)) return false;
            const id = text(lib.code) || label(lib);
            if (seen.has(id)) return false;
            seen.add(id);
            return true;
        });
    }

    // Saved libraries counted by library: 강북 소장 and 구독 are 1.
    function savedLibraryCount(saved) {
        return new Set((Array.isArray(saved) ? saved : []).map(item => placeOf(item && item.code) || `name:${text(item && item.name)}`)
            .filter(id => id && id !== "name:")).size;
    }

    function createChecker(options = {}) {
        const status = options.status || window.SoulibLibraryStatus;
        const fetchJson = options.fetchJson || (url => fetch(url).then(res => {
            if (!res.ok) throw new Error("status_fetch_failed");
            return res.json();
        }));
        const now = options.now || (() => Date.now());
        const storage = options.storage === undefined ? safeSessionStorage() : options.storage;
        const maxRequests = options.maxRequests || MAX_REQUESTS;
        const concurrency = options.concurrency || CONCURRENCY;
        const answers = new Map();   // url -> {at, result}
        const inFlight = new Map();  // url -> promise
        let budget = maxRequests;
        let generation = 0;
        let active = 0;
        let queue = [];
        let requests = 0;

        loadStored();

        function safeSessionStorage() {
            try { return window.sessionStorage; } catch (_) { return null; }
        }

        function loadStored() {
            if (!storage) return;
            try {
                const stored = JSON.parse(storage.getItem(STORE_KEY) || "{}");
                Object.entries(stored || {}).forEach(([url, entry]) => {
                    if (entry && now() - Number(entry.at) < REUSE_MS) answers.set(url, entry);
                });
            } catch (_) { /* nothing reused */ }
        }

        function store() {
            if (!storage) return;
            try {
                const fresh = {};
                answers.forEach((entry, url) => { if (now() - entry.at < REUSE_MS) fresh[url] = entry; });
                storage.setItem(STORE_KEY, JSON.stringify(fresh));
            } catch (_) { /* reuse stays in memory */ }
        }

        // Answer for one library, or null when it could not be read.
        async function ask(url) {
            const reused = answers.get(url);
            if (reused && now() - reused.at < REUSE_MS) return reused.result;
            if (inFlight.has(url)) return inFlight.get(url);
            if (budget <= 0) return undefined;  // over the cap: not asked
            budget -= 1;
            requests += 1;
            const pending = fetchJson(url).then(data => {
                const result = status.availability(data && data.status);
                if (result) {
                    answers.set(url, {at: now(), result: {available: result.available, reserved: result.reserved,
                        ...(result.subscription ? {subscription: true} : {})}});
                    store();
                }
                return result;
            }).catch(() => null).finally(() => inFlight.delete(url));
            inFlight.set(url, pending);
            return pending;
        }

        async function decide(book, saved) {
            const holdings = savedHoldings(book, saved);
            if (!holdings.length) return null;
            const subscription = holdings.find(lib => status.isSubscription(lib));
            if (subscription) return {kind: "read", text: `${label(subscription)} 바로 읽기`};
            let answered = 0;
            let minWait = null;
            let minWaitLib = null;
            for (const lib of holdings) {
                if (!status.supported(lib) || SKIP_CARD_STATUS.has(text(lib.code))) continue;
                const result = await ask(status.url(lib, book.title));
                if (result === undefined) return null;
                if (!result) continue;
                answered += 1;
                // 서울도서관·교육청 '전자책(구독형)' reads now, like a subscription library.
                if (result.subscription) return {kind: "read", text: `${label(lib)} 바로 읽기`};
                if (result.available) return {kind: "loan", text: `${label(lib)} 대출 가능`};
                if (minWait === null || result.reserved < minWait) {
                    minWait = result.reserved;
                    minWaitLib = lib;
                }
            }
            // "대출 중" only when every saved library holding the book answered.
            if (answered !== holdings.length) return null;
            // Named after the saved library with the shortest wait: "마포 대출 중 · 대기 2명".
            return {kind: "wait", text: `${label(minWaitLib)} 대출 중 · ${minWait > 0 ? `대기 ${minWait}명` : "대기 없음"}`};
        }

        function pump() {
            while (active < concurrency && queue.length) {
                const job = queue.shift();
                if (job.generation !== generation) continue;
                active += 1;
                decide(job.book, job.saved).catch(() => null).then(result => {
                    active -= 1;
                    if (job.generation === generation) job.done(result);
                    pump();
                });
            }
        }

        return {
            // A new search: fresh budget, queued books dropped, late answers ignored.
            reset() {
                generation += 1;
                budget = maxRequests;
                queue = [];
                requests = 0;
            },
            check(book, saved, done) {
                queue.push({book, saved, done, generation});
                pump();
            },
            requestCount: () => requests,
        };
    }

    window.SoulibMyAvailability = {createChecker, savedHoldings, savedLibraryCount, SKIP_CARD_STATUS, MAX_REQUESTS, CONCURRENCY, REUSE_MS};
})();
