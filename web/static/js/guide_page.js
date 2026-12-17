// District guide page (/libraries/<key>): '내 도서관으로 저장' and the daily loan marks.
(function () {
    const prefs = window.SoulibLibraryPreferences;
    const status = window.SoulibLibraryStatus;
    const LIVE_CONCURRENCY = 3;
    const LIVE_MAX_REQUESTS = 12;
    const REUSE_MS = 120000;  // the same book is not asked again within two minutes
    const REUSE_KEY = "soulib.guideStatus.v1";
    const BOOKMARK = '<svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 4h12v16l-6-4-6 4z"></path></svg>';
    const CHECK = '<svg class="guide-save-check" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"></path></svg>';

    function track(name, params) {
        if (window.SoulibAnalytics) window.SoulibAnalytics.track(name, params);
    }

    // ---- 내 도서관으로 저장 ----
    // Adds this page's library codes to the saved list (never replaces it) and
    // stays on the page: the search box right below is the next step.
    // 가나다순, the same order as the search page's 내 도서관 row.
    function savedNames() {
        return [...new Set(prefs.read().map(item => item.name).filter(Boolean))].sort((a, b) => a.localeCompare(b, "ko"));
    }

    function drawSave(holder, justSaved) {
        const codes = (holder.dataset.codes || "").split(",").filter(Boolean);
        const key = holder.dataset.guideKey || "";
        holder.replaceChildren();
        if (prefs.hasAll(codes)) {
            const row = document.createElement("div");
            row.className = "guide-save-done";
            const label = document.createElement("span");
            label.className = "guide-save-label";
            label.innerHTML = `${CHECK}<span>내 도서관에 저장됨</span>`;
            const remove = document.createElement("button");
            remove.type = "button";
            remove.className = "guide-save-remove";
            remove.textContent = "빼기";
            remove.addEventListener("click", () => {
                if (!prefs.remove(codes)) return;
                track("my_library_save", {source: "guide_page", library: key, action: "remove", count: prefs.read().length});
                drawSave(holder, false);
                holder.querySelector("button")?.focus();
            });
            row.append(label, remove);
            holder.append(row);
            if (justSaved) {
                const note = document.createElement("p");
                note.className = "guide-save-note";
                note.setAttribute("role", "status");
                note.textContent = `검색 결과에 ${savedNames().join("·")} 대출 상태가 먼저 표시됩니다.`;
                holder.append(note);
            }
            return;
        }
        const button = document.createElement("button");
        button.type = "button";
        button.className = "guide-save-button";
        button.innerHTML = `${BOOKMARK}<span>내 도서관으로 저장</span>`;
        button.addEventListener("click", () => {
            if (!prefs.add(codes)) return;
            track("my_library_save", {source: "guide_page", library: key, action: "add", count: prefs.read().length});
            drawSave(holder, true);
            holder.querySelector(".guide-save-remove")?.focus();
        });
        holder.append(button);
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
            if (!holder.contains(document.activeElement)) drawSave(holder, !!holder.querySelector(".guide-save-note"));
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

    startSave();
    startClicks();
    if (document.querySelector(".guide-books.has-marks")) {
        if ("requestIdleCallback" in window) window.requestIdleCallback(startLive, {timeout: 1500});
        else window.setTimeout(startLive, 300);
    }

    window.SoulibGuidePage = {drawSave, show, ask};
})();
