// Library guide pages: '내 도서관으로 저장' and the daily loan marks (/libraries/<key>),
// the comparison list's sort tabs and fold (/libraries).
(function () {
    const prefs = window.SoulibLibraryPreferences;
    const status = window.SoulibLibraryStatus;
    const LIVE_CONCURRENCY = 3;
    const LIVE_MAX_REQUESTS = 12;
    const REUSE_MS = 120000;  // the same book is not asked again within two minutes
    const REUSE_KEY = "soulib.guideStatus.v1";
    const BOOKMARK = '<svg class="guide-save-mark" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 4h12v16l-6-4-6 4z"></path></svg>';
    const BOOKMARK_FILLED = '<svg class="guide-save-mark" viewBox="0 0 24 24" width="18" height="18" fill="currentColor" stroke="currentColor" stroke-width="2" stroke-linejoin="round" aria-hidden="true"><path d="M6 4h12v16l-6-4-6 4z"></path></svg>';

    function track(name, params) {
        if (window.SoulibAnalytics) window.SoulibAnalytics.track(name, params);
    }

    // ---- 내 도서관으로 저장 ----
    // One round button beside the title: '저장' (empty bookmark) adds this page's library codes
    // to the saved list (never replaces it); '저장됨' (filled pine bookmark) takes them out again.
    // Screen readers hear '내 도서관으로 저장' / '내 도서관에 저장됨' and the pressed state.
    // 가나다순, the same order as the search page's 내 도서관 row.
    function savedNames() {
        return [...new Set(prefs.read().map(item => item.name).filter(Boolean))].sort((a, b) => a.localeCompare(b, "ko"));
    }

    function drawSave(holder, justSaved) {
        const codes = (holder.dataset.codes || "").split(",").filter(Boolean);
        const key = holder.dataset.guideKey || "";
        const noteHolder = document.getElementById("guide-save-note");
        const saved = prefs.hasAll(codes);
        holder.replaceChildren();
        if (noteHolder) noteHolder.replaceChildren();
        const button = document.createElement("button");
        button.type = "button";
        button.className = saved ? "guide-save-button is-saved" : "guide-save-button";
        button.setAttribute("aria-pressed", saved ? "true" : "false");
        button.innerHTML = saved
            ? `${BOOKMARK_FILLED}<span><span class="sr-only">내 도서관에 </span>저장됨</span>`
            : `${BOOKMARK}<span><span class="sr-only">내 도서관으로 </span>저장</span>`;
        button.addEventListener("click", () => {
            if (saved) {
                if (!prefs.remove(codes)) return;
                track("my_library_save", {source: "guide_page", library: key, action: "remove", count: prefs.read().length});
                drawSave(holder, false);
            } else {
                if (!prefs.add(codes)) return;
                track("my_library_save", {source: "guide_page", library: key, action: "add", count: prefs.read().length});
                drawSave(holder, true);
            }
            holder.querySelector("button")?.focus();
        });
        holder.append(button);
        if (saved && justSaved) {
            const note = document.createElement("p");
            note.className = "guide-save-note";
            note.setAttribute("role", "status");
            note.textContent = `검색 결과에 ${savedNames().join("·")} 대출 상태가 먼저 나와요.`;
            (noteHolder || holder).append(note);
        }
    }

    function startSave() {
        const holder = document.getElementById("guide-save");
        if (!holder || !prefs) return;
        if (!prefs.storable()) {
            // Private mode and the like: no button, no failure notice.
            holder.remove();
            return;
        }
        holder.classList.add("is-ready");
        drawSave(holder, false);
        // Saved or removed in another tab or on the search page: show the current state.
        window.addEventListener("soulib:library-preferences-changed", () => {
            const note = document.getElementById("guide-save-note") || holder;
            if (!holder.contains(document.activeElement)) drawSave(holder, !!note.querySelector(".guide-save-note"));
        });
    }

    // ---- Loan marks of the front books, asked again once the page opens ----
    function reused() {
        try {
            const stored = JSON.parse(sessionStorage.getItem(REUSE_KEY) || "{}");
            return stored && typeof stored === "object" ? stored : {};
        } catch (_) { return {}; }
    }

    function remember(url, result) {
        try {
            const stored = reused();
            const now = Date.now();
            Object.keys(stored).forEach(key => { if (!(now - stored[key].at < REUSE_MS)) delete stored[key]; });
            stored[url] = {at: now, result};
            sessionStorage.setItem(REUSE_KEY, JSON.stringify(stored));
        } catch (_) { /* memory only */ }
    }

    async function ask(url) {
        const previous = reused()[url];
        if (previous && Date.now() - previous.at < REUSE_MS) return previous.result;
        const response = await fetch(url, {headers: {Accept: "application/json"}});
        if (!response.ok) return null;
        const data = await response.json();
        const result = status.availability(data && data.status);
        const kept = result ? {available: !!result.available} : null;
        if (kept) remember(url, kept);
        return kept;
    }

    function show(mark, result) {
        const link = mark.closest("a");
        if (!result) return;  // failed or no answer: the daily mark stays
        if (result.available) {
            // Still (or again) lendable: the words stay '대출 가능', only the tag says it was asked.
            mark.textContent = "대출 가능";
            mark.classList.remove("is-loaned");
            link.dataset.tag = "live_available";
        } else {
            mark.textContent = "대출 중";
            mark.classList.add("is-loaned");
            link.dataset.tag = "loaned";
        }
    }

    function startLive() {
        if (!status) return;
        const marks = [...document.querySelectorAll(".guide-books .guide-book-mark[data-status-lib]")];
        const jobs = [];
        for (const mark of marks) {
            let lib = null;
            try { lib = JSON.parse(mark.dataset.statusLib); } catch (_) { lib = null; }
            if (!lib || !status.supported(lib)) continue;
            const url = status.url(lib, lib.title || mark.closest("a").querySelector(".seo-book-related-title")?.textContent || "");
            if (url) jobs.push({mark, url});
        }
        let asked = 0;
        const next = async () => {
            while (jobs.length && asked < LIVE_MAX_REQUESTS) {
                const job = jobs.shift();
                asked += 1;
                try { show(job.mark, await ask(job.url)); } catch (_) { /* keep the daily mark */ }
            }
        };
        for (let i = 0; i < LIVE_CONCURRENCY; i += 1) next();
    }

    function startClicks() {
        const key = document.getElementById("guide-save")?.dataset.guideKey || "";
        document.querySelectorAll(".guide-books a[data-guide-book]").forEach(link => {
            link.addEventListener("click", () => {
                track("guide_book_click", {library: key, book_index: Number(link.dataset.guideBook), tag: link.dataset.tag});
            });
        });
    }

    // ---- /libraries: 정렬 탭과 '27곳 모두 보기' ----
    // The server draws the list in 많이 빌리는 순; the tabs only reorder the same rows (no request).
    // Rows without a number go last in the two number orders. Ten rows show until '모두 보기'.
    const FOLD_ROWS = 10;
    function sortRows(rows, by) {
        const name = (a, b) => a.dataset.name.localeCompare(b.dataset.name, "ko");
        const num = (row, field) => Number(row.dataset[field]);
        return [...rows].sort((a, b) => {
            if (by === "name") return name(a, b);
            const first = by === "days" ? "days" : "count";
            const second = by === "days" ? "count" : "days";
            return (num(b, first) - num(a, first)) || (num(b, second) - num(a, second)) || name(a, b);
        });
    }

    function startCompare() {
        const list = document.querySelector("[data-guide-compare]");
        const tabs = document.querySelector("[data-guide-sort]");
        const more = document.querySelector("[data-guide-more]");
        if (!list) return;
        let open = false;
        const fold = () => {
            [...list.children].forEach((row, index) => { row.hidden = !open && index >= FOLD_ROWS; });
            if (more) more.hidden = open || list.children.length <= FOLD_ROWS;
        };
        if (tabs) {
            tabs.hidden = false;
            // Tabs wider than the screen (200% zoom) scroll sideways; a fade on the right says so.
            const edge = () => {
                tabs.classList.toggle("is-overflowing", tabs.scrollWidth > tabs.clientWidth + 1);
                tabs.classList.toggle("is-at-end", tabs.scrollLeft + tabs.clientWidth >= tabs.scrollWidth - 1);
            };
            tabs.addEventListener("scroll", edge, {passive: true});
            window.addEventListener("resize", edge);
            edge();
            tabs.querySelectorAll("button[data-sort]").forEach(button => {
                button.addEventListener("click", () => {
                    tabs.querySelectorAll("button[data-sort]").forEach(other => {
                        const on = other === button;
                        other.classList.toggle("is-active", on);
                        other.setAttribute("aria-pressed", on ? "true" : "false");
                    });
                    list.append(...sortRows(list.children, button.dataset.sort));
                    fold();
                });
            });
        }
        if (more) {
            more.addEventListener("click", () => {
                open = true;
                fold();
                list.children[FOLD_ROWS]?.querySelector("a")?.focus();
            });
        }
        fold();
    }

    startSave();
    startClicks();
    startCompare();
    if (document.querySelector(".guide-books.has-marks")) {
        if ("requestIdleCallback" in window) window.requestIdleCallback(startLive, {timeout: 1500});
        else window.setTimeout(startLive, 300);
    }

    window.SoulibGuidePage = {drawSave, show, ask, sortRows};
})();
