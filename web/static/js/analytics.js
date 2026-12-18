(function () {
    const MEASUREMENT_ID = "G-WS1N5XY56P";
    const OPT_OUT_KEY = "soulib.analytics.optOut";
    const PRODUCTION_HOSTS = new Set(["soulib.kr", "www.soulib.kr"]);
    const EVENTS = new Set(["search_start", "search_result", "search_error", "detail_open", "library_outbound", "library_outbound_aux", "shelf_save", "report_success", "blog_book_click", "blog_book_click_aux", "my_library_available", "my_library_available_click", "loan_filter", "my_library_save", "guide_book_click", "nav_tab_click", "more_item_click", "notice_action_click", "not_held_notice_view", "not_held_author_click"]);
    const NAV_TABS = new Set(["home", "shelf", "search", "libraries", "more"]);
    const MORE_ITEMS = new Set(["how_to", "libraries", "blog", "books", "reports"]);
    const NOTICE_ACTIONS = new Set(["set_library", "change_library", "show_all", "retry", "clear_filter", "show_on_loan"]);
    const FIELDS = new Set(["title_author", "title", "author", "publisher"]);
    const ERRORS = new Set(["http", "api", "network", "invalid_response", "unknown"]);
    let initialized = false;
    let memoryOptOut = false;

    function isPrivatePath(path) {
        const section = path.split("/")[1] || "";
        return /^(?:ops|admin|api)$/i.test(section) || /(?:^|[_-])admin(?:[_.-]|$)/i.test(section);
    }

    function pageType(path) {
        if (path === "/") return "home";
        if (/^\/search\/?$/.test(path)) return "search";
        if (/^\/books(?:\/|$)/.test(path)) return "book_page";
        if (/^\/libraries(?:\/|$)/.test(path)) return "library_guide";
        if (/^\/(?:live_book|book)(?:\/|$)/.test(path)) return "detail";
        if (/^\/my-shelf\/?$/.test(path)) return "shelf";
        if (/^\/shelf(?:\/|$)/.test(path)) return "shared_shelf";
        if (/^\/reports\/?$/.test(path)) return "reports";
        if (/^\/more\/?$/.test(path)) return "more";
        if (/^\/blog(?:\/|$)/.test(path)) return "blog";
        return "guide";
    }

    function safePath(path) {
        const type = pageType(path);
        if (type === "blog") return /^\/blog(?:\/[a-z0-9-]+)?\/?$/.test(path) ? path : "/blog";
        if (type === "book_page") return /^\/books(?:\/[^/?#]+)?\/?$/.test(path) ? path : "/books";
        if (type === "library_guide") return /^\/libraries(?:\/[a-z0-9_-]+)?\/?$/.test(path) ? path : "/libraries";
        if (new Set(["/ebook-search", "/digital-library-search", "/seoul-ebook-library-search"]).has(path)) return path;
        return {home: "/", search: "/search", detail: "/live_book", shelf: "/my-shelf", shared_shelf: "/shelf/shared", reports: "/reports", more: "/more", guide: "/"}[type];
    }

    function referrerUrl() {
        try { return document.referrer ? new URL(document.referrer) : null; }
        catch (_) { return null; }
    }

    function optedOut() {
        try { return memoryOptOut || localStorage.getItem(OPT_OUT_KEY) === "1"; }
        catch (_) { return memoryOptOut; }
    }

    function enabled() {
        const referrer = referrerUrl();
        return PRODUCTION_HOSTS.has(window.location.hostname) && !isPrivatePath(window.location.pathname) &&
            !(referrer && PRODUCTION_HOSTS.has(referrer.hostname) && isPrivatePath(referrer.pathname)) && !optedOut();
    }

    function pageParams() {
        const referrer = referrerUrl();
        let safeReferrer = "";
        if (referrer && /^https?:$/.test(referrer.protocol)) {
            safeReferrer = PRODUCTION_HOSTS.has(referrer.hostname)
                ? `https://www.soulib.kr${safePath(referrer.pathname)}` : referrer.origin;
        }
        const type = pageType(window.location.pathname);
        return {page_location: `https://www.soulib.kr${safePath(window.location.pathname)}`,
            page_referrer: safeReferrer, page_title: `Soulib ${type}`, page_type: type};
    }

    function number(value) {
        const parsed = Number(value);
        return Number.isFinite(parsed) ? Math.max(0, Math.round(parsed)) : 0;
    }

    // Grouped for GA reports: 0-1s, 1-2s, 2-3s, 3-4s, 4-6s, 6s+; "none" when no time came.
    function firstResultBucket(value) {
        if (value === undefined || value === null || value === "" || !Number.isFinite(Number(value))) return "none";
        const ms = number(value);
        if (ms < 1000) return "0-1s";
        if (ms < 2000) return "1-2s";
        if (ms < 3000) return "2-3s";
        if (ms < 4000) return "3-4s";
        if (ms < 6000) return "4-6s";
        return "6s+";
    }

    function eventParams(name, params) {
        const clean = pageParams();
        if (name.startsWith("search_")) {
            clean.search_term = String(params.search_term || "").trim().slice(0, 200);
            clean.field = FIELDS.has(params.field) ? params.field : "title_author";
            clean.provider_count = number(params.provider_count);
            clean.library_count = number(params.library_count);
            if (name !== "search_start") clean.duration_ms = number(params.duration_ms);
            if (name === "search_result") {
                clean.result_count = number(params.result_count);
                clean.partial = !!params.partial;
                clean.failed_library_count = number(params.failed_library_count);
                // Failures this time, without the known-unreachable libraries counted above.
                clean.real_failed_library_count = number(params.real_failed_library_count);
                // Time to the first books on screen; no search text or titles.
                clean.first_result_ms = number(params.first_result_ms);
                clean.first_result_bucket = firstResultBucket(params.first_result_ms);
                clean.streamed = !!params.streamed;
            }
            if (name === "search_error") clean.error_type = ERRORS.has(params.error_type) ? params.error_type : "unknown";
        } else if (name === "library_outbound" || name === "library_outbound_aux") {
            clean.provider = new Set(["교보", "YES24", "기타"]).has(params.provider) ? params.provider : "기타";
            // The book page's main borrow button says so; library row clicks send no source, as before.
            if (params.source === "borrow_button") clean.source = "borrow_button";
        } else if (name === "shelf_save") {
            clean.list_count = number(params.list_count);
            // Position of the blog card it was saved from (1 = first card in the post).
            if (params.book_index) clean.book_index = number(params.book_index);
        }
        else if (name === "report_success") clean.success = true;
        else if (name === "nav_tab_click") {
            // Bottom menu: which tab, from which kind of page. No search words or full address.
            clean.tab = NAV_TABS.has(params.tab) ? params.tab : "home";
            clean.from_page = clean.page_type;
        }
        else if (name === "more_item_click") {
            clean.more_item = MORE_ITEMS.has(params.more_item) ? params.more_item : "how_to";
            clean.from_page = clean.page_type;
        }
        else if (name === "notice_action_click") {
            // Notice-box text button (정하기, 바꾸기, 전체 보기, 다시 검색, 필터 해제, 대출 중 N권 보기): action and page kind only.
            clean.action = NOTICE_ACTIONS.has(params.action) ? params.action : "retry";
            clean.from_page = clean.page_type;
        }
        else if (name === "not_held_notice_view" || name === "not_held_author_click") {
            // Note for a famous book no Seoul e-library holds: the list's book id only, no search words.
            clean.book_id = /^[a-z0-9_]{2,40}$/.test(String(params.book_id || "")) ? params.book_id : "unknown";
            clean.from_page = clean.page_type;
        }
        else if (name === "my_library_available") {
            // Once per search: cards that said a saved library can lend ("loan") or read by subscription ("read").
            clean.available_count = number(params.available_count);
            clean.loan_count = number(params.loan_count);
            clean.read_count = number(params.read_count);
            clean.library_count = number(params.library_count);
        }
        else if (name === "loan_filter") {
            // "대출 가능만" switch: no search words or library names.
            clean.state = params.state === "on" ? "on" : "off";
            clean.shown = number(params.shown);
            clean.hidden = number(params.hidden);
            clean.during_search = !!params.during_search;
        }
        else if (name === "my_library_save") {
            // 내 도서관 change: guide page button (add/remove one place) or the search
            // row's sheet (set the whole list); count = libraries saved after it. No names.
            clean.source = params.source === "search_row" ? "search_row" : "guide_page";
            if (clean.source === "guide_page") clean.library = /^[a-z_]{2,30}$/.test(String(params.library || "")) ? params.library : "";
            clean.action = clean.source === "search_row" ? "set" : (params.action === "remove" ? "remove" : "add");
            clean.count = Math.min(number(params.count), 100);
        }
        else if (name === "guide_book_click") {
            // Guide page book list: position (1-24) and the mark it carried. No titles.
            clean.library = /^[a-z_]{2,30}$/.test(String(params.library || "")) ? params.library : "";
            clean.book_index = Math.min(number(params.book_index), 99);
            clean.tag = new Set(["morning_available", "live_available", "loaned", "none"]).has(params.tag) ? params.tag : "none";
        }
        else if (name === "my_library_available_click") {
            clean.kind = params.kind === "read" ? "read" : "loan";
            clean.library_count = number(params.library_count);
        }
        else if (name === "blog_book_click" || name === "blog_book_click_aux") {
            clean.destination = params.destination === "book_page" ? "book_page" : "search";
            clean.book_title = String(params.book_title || "").trim().slice(0, 100);
            clean.book_index = number(params.book_index);
        }
        return clean;
    }

    function track(name, params = {}) {
        try {
            if (!initialized || !enabled() || !EVENTS.has(name)) return false;
            window.gtag("event", name, eventParams(name, params));
            return true;
        } catch (_) { return false; }
    }

    function init() {
        if (initialized || !enabled()) return;
        window["ga-disable-" + MEASUREMENT_ID] = false;
        window.dataLayer = window.dataLayer || [];
        window.gtag = window.gtag || function () { window.dataLayer.push(arguments); };
        const safe = pageParams();
        // GA stream enhanced measurement is disabled; use these explicit,
        // sanitized pageviews and events, including generic shared-shelf paths.
        window.gtag("js", new Date());
        window.gtag("set", safe);
        window.gtag("config", MEASUREMENT_ID, {...safe, send_page_view: false});
        window.gtag("event", "page_view", safe);
        initialized = true;
        const script = document.createElement("script");
        script.async = true;
        script.src = `https://www.googletagmanager.com/gtag/js?id=${MEASUREMENT_ID}`;
        document.head.appendChild(script);
    }

    function setOptOut(value = true) {
        memoryOptOut = !!value;
        try {
            if (memoryOptOut) localStorage.setItem(OPT_OUT_KEY, "1");
            else localStorage.removeItem(OPT_OUT_KEY);
        } catch (_) {}
        window["ga-disable-" + MEASUREMENT_ID] = !enabled();
        if (!memoryOptOut) init();
        return memoryOptOut;
    }

    window.SoulibAnalytics = {track, setOptOut, isEnabled: enabled, blogCardIndex};
    window.addEventListener("storage", event => {
        if (event.key === OPT_OUT_KEY) window["ga-disable-" + MEASUREMENT_ID] = !enabled();
    });
    try { init(); } catch (_) {}
    document.addEventListener("DOMContentLoaded", () => {
        if (pageType(window.location.pathname) === "detail" && document.querySelector("[data-detail-cover]")) track("detail_open");
    });
    // 글 안에서 몇 번째 책 카드인지(1부터). 본문 순서대로 센다.
    function blogCardIndex(card) {
        return Array.from(document.querySelectorAll("a.blog-search-card")).indexOf(card) + 1;
    }
    // A middle-button click opens the link in a new tab without a click event.
    // It is recorded under its own "_aux" name so the existing counts keep their meaning.
    function onLinkActivate(event, suffix) {
        // Bottom menu tabs and 더보기 rows (design phase 2): plain clicks only.
        const navLink = suffix === "" && event.target.closest && event.target.closest(".bottom-nav a[data-nav-tab]");
        if (navLink) {
            track("nav_tab_click", {tab: navLink.dataset.navTab});
            return;
        }
        const moreLink = suffix === "" && event.target.closest && event.target.closest("a[data-more-item]");
        if (moreLink) {
            track("more_item_click", {more_item: moreLink.dataset.moreItem});
            return;
        }
        // 블로그 글의 책 카드 → 책 페이지/검색으로 넘어간 클릭. 책 제목은 공개 글에 실린 정보다.
        const card = event.target.closest && event.target.closest("a.blog-search-card");
        if (card && !event.defaultPrevented) {
            const href = card.getAttribute("href") || "";
            track("blog_book_click" + suffix, {
                destination: href.startsWith("/books/") ? "book_page" : "search",
                book_title: card.dataset.searchTitle || "",
                book_index: blogCardIndex(card),
            });
            return;
        }
        const link = event.target.closest && event.target.closest("a[data-analytics-provider]");
        if (!link || event.defaultPrevented) return;
        try {
            const url = new URL(link.href, window.location.href);
            if (/^https?:$/.test(url.protocol) && url.origin !== window.location.origin) {
                const params = {provider: link.dataset.analyticsProvider};
                if (link.dataset.analyticsSource) params.source = link.dataset.analyticsSource;
                track("library_outbound" + suffix, params);
            }
        } catch (_) {}
    }
    document.addEventListener("click", event => onLinkActivate(event, ""));
    document.addEventListener("auxclick", event => {
        if (event.button === 1) onLinkActivate(event, "_aux");
    });
})();
