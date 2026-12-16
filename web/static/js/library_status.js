/*
 * Library loan-status helpers shared outside the detail page (my shelf).
 * Mirrors live_search_routes._status_kind / STATUS_REQUIRED_FIELDS and the
 * detail page's statusUrl(); keep them in step (scripts/frontend_regression_test.cjs).
 */
(function () {
    const REQUIRED = {
        kyobo: ["code", "brcd"],
        dobong: ["brcd"],
        yes24: ["code", "goods_id"],
        bookcube: ["code", "content_id"],
        gangnam: ["content_id"],
        eunpyeong: ["content_id"],
        seoul: ["content_id"],
        sen: ["code", "content_id"],
    };

    function text(value) {
        return String(value == null ? "" : value).trim();
    }

    function kind(lib) {
        const platform = text(lib && lib.platform_code);
        const code = text(lib && lib.code);
        if (platform === "Kyobo_New") return "kyobo";
        if (platform === "Kyobo" || code === "dobong") return "dobong";
        if (platform === "YES24") return "yes24";
        if (platform === "Bookcube") return "bookcube";
        if (code === "gangnam" || platform === "Gangnam") return "gangnam";
        if (code === "eunpyeong" || platform === "Eunpyeong") return "eunpyeong";
        if (code === "seoul" || platform === "SeoulLibrary") return "seoul";
        if (code === "sen_owned" || code === "sen_subs" || platform === "SeoulEducation") return "sen";
        return "";
    }

    function isSubscription(lib) {
        return text(lib && lib.service_type) === "Subscription";
    }

    function supported(lib) {
        if (!lib || isSubscription(lib)) return false;
        const fields = REQUIRED[kind(lib)];
        return Boolean(fields && fields.every(field => text(lib[field])));
    }

    function url(lib, title) {
        if (!supported(lib)) return "";
        const k = kind(lib);
        const p = (values) => new URLSearchParams(values).toString();
        if (k === "kyobo") {
            return `/api/kyobo_status?${p({library_code: text(lib.code), brcd: text(lib.brcd),
                ctts_dvsn_code: text(lib.ctts_dvsn_code), ctgr_id: text(lib.ctgr_id), sntn_auth_code: text(lib.sntn_auth_code)})}`;
        }
        if (k === "dobong") {
            return `/api/dobong_status?${p({brcd: text(lib.brcd), product_cd: text(lib.product_cd), category_id: text(lib.category_id)})}`;
        }
        if (k === "yes24") return `/api/yes24_status?${p({library_code: text(lib.code), goods_id: text(lib.goods_id), title: text(title)})}`;
        if (k === "bookcube") return `/api/bookcube_status?${p({library_code: text(lib.code), content_id: text(lib.content_id)})}`;
        if (k === "gangnam") {
            return `/api/gangnam_status?${p({library_code: text(lib.code), content_id: text(lib.content_id), title: text(title)})}`;
        }
        if (k === "eunpyeong") return `/api/eunpyeong_status?${p({content_id: text(lib.content_id)})}`;
        if (k === "seoul") return `/api/seoul_status?${p({content_id: text(lib.content_id)})}`;
        if (k === "sen") return `/api/sen_status?${p({library_code: text(lib.code), content_id: text(lib.content_id)})}`;
        return "";
    }

    // Same rule as the detail page: a free copy with nobody waiting can be borrowed now.
    function availability(status) {
        // 구독형 자료 (서울도서관 '전자책(구독형)'): copies are not a limit, it reads now.
        if (status && status.subscription === true) return {available: true, free: 1, total: 1, reserved: 0, subscription: true};
        const loaned = Number(status && status.loaned || 0);
        const total = Number(status && (status.total ?? status.owned) || 0);
        const reserved = Number(status && status.reserved || 0);
        if (!Number.isFinite(total) || total <= 0) return null;
        // More out than held is not a plain owned-copy count: unknown, never "out".
        if (loaned > total) return null;
        return {available: total > loaned && reserved === 0, free: Math.max(total - loaned, 0), total, reserved};
    }

    // Fields needed to ask a library for a book's status later. Anything else
    // from the search answer is dropped to keep stored shelves small.
    const KEEP = ["code", "platform_code", "service_type", "short",
        "brcd", "ctts_dvsn_code", "ctgr_id", "sntn_auth_code", "goods_id", "content_id", "product_cd", "category_id"];

    function compact(libraries) {
        if (!Array.isArray(libraries)) return [];
        const seen = new Set();
        const out = [];
        libraries.forEach(lib => {
            if (!lib || typeof lib !== "object" || out.length >= 40) return;
            const entry = {};
            KEEP.forEach(field => {
                const value = text(lib[field]).slice(0, 120);
                if (value) entry[field] = value;
            });
            if (!entry.code) return;
            const id = `${entry.code}|${entry.brcd || entry.goods_id || entry.content_id || ""}`;
            if (seen.has(id)) return;
            seen.add(id);
            out.push(entry);
        });
        return out;
    }

    window.SoulibLibraryStatus = {availability, compact, isSubscription, kind, supported, url};
})();
