(function () {
    const STORAGE_KEY = "soulib.libraryPreferences.v1";
    // Taken out of the service on 12-21: no official notice says who may join and how.
    // Lists and shelves saved before then still name them; every reader skips them here.
    const RETIRED = new Map([["songpa_bookmuseum", "송파 책박물관"], ["seodaemun_sam", "서대문 sam"]]);
    let registry = [];
    const clean = value => typeof value === "string" ? value.trim().slice(0, 100) : "";

    function isRetired(value) {
        return RETIRED.has(value) || [...RETIRED.values()].includes(value);
    }

    function configure(values) {
        registry = (Array.isArray(values) ? values : []).filter(value => value && typeof value === "object")
            .map(value => ({code: clean(value.code), name: clean(value.name), kind: value.kind === "subs" ? "subs" : "owned"}))
            .filter(value => value.code && value.name).slice(0, 100);
    }

    function read() {
        try {
            const value = JSON.parse(localStorage.getItem(STORAGE_KEY) || "null");
            if (!value || value.version !== 1 || !Array.isArray(value.libraries) || value.libraries.length > 100) return [];
            return value.libraries.filter(item => item && typeof item === "object")
                .map(item => ({code: clean(item.code), name: clean(item.name)}))
                .filter(item => item.name && (!item.code || /^[a-z0-9_]+$/.test(item.code)))
                .filter(item => !isRetired(item.code || item.name));
        } catch (_) { return []; }
    }

    function names() { return [...new Set(read().map(item => item.name))]; }

    // Library codes. An older link's name (libraries=강북) means every library
    // of that name (강북 소장 and 구독); an unknown value is kept as it is.
    function codesFor(values) {
        return [...new Set(Array.from(values || []).map(clean).filter(value => value && !isRetired(value)).flatMap(value => {
            if (registry.some(item => item.code === value)) return [value];
            const named = registry.filter(item => item.name === value).map(item => item.code);
            return named.length ? named : [value];
        }))];
    }

    function selection(params) {
        if (params.has("libraries")) return codesFor((params.get("libraries") || "").split(","));
        // 2026-12-17: the saved list is "my libraries" for display (card line,
        // detail group), not the search scope. Without libraries= in the link a
        // search always covers every library.
        return [];
    }

    function save(values, remember) {
        const selected = [...new Set(Array.from(values || []).map(clean).filter(Boolean))];
        try {
            if (!remember || !selected.length) localStorage.removeItem(STORAGE_KEY);
            else {
                const libraries = selected.flatMap(name => {
                    const matching = registry.filter(item => item.name === name || item.code === name);
                    return matching.length ? matching.map(item => ({code: item.code, name: item.name})) : [{code: "", name}];
                });
                localStorage.setItem(STORAGE_KEY, JSON.stringify({version: 1, libraries}));
            }
            window.dispatchEvent(new CustomEvent("soulib:library-preferences-changed"));
            return true;
        } catch (_) { return false; }
    }

    // Guide pages add or take out one place without touching the rest of the
    // saved list (save() replaces the whole list). Same storage, same entries
    // {code, name} with the registry's names, so search and 2-5 read them as before.
    function write(libraries) {
        try {
            if (!libraries.length) localStorage.removeItem(STORAGE_KEY);
            else localStorage.setItem(STORAGE_KEY, JSON.stringify({version: 1, libraries: libraries.slice(0, 100)}));
        } catch (_) { return false; }
        // Told after the save: a listener's own error never turns a saved list into "not saved".
        try { window.dispatchEvent(new CustomEvent("soulib:library-preferences-changed")); } catch (_) { /* saved anyway */ }
        return true;
    }

    // One row per place (가나다순) with its 소장 and 구독 codes, for the
    // filter's library tab and the 내 도서관 sheet.
    function rows() {
        const byName = new Map();
        registry.forEach(item => {
            if (!byName.has(item.name)) byName.set(item.name, {name: item.name, owned: "", subs: ""});
            const row = byName.get(item.name);
            if (!row[item.kind]) row[item.kind] = item.code;
        });
        return [...byName.values()].sort((a, b) => a.name.localeCompare(b.name, "ko"));
    }

    function nameOf(code) {
        return registry.find(item => item.code === code)?.name || code;
    }

    // The saved list's codes; an old name-only entry stands for every code of that name.
    function savedCodes() {
        return codesFor(read().map(item => item.code || item.name));
    }

    // 내 도서관 sheet: the checked codes become the whole list (empty clears it).
    function replace(codes) {
        return write(entriesFor(codes));
    }

    function entriesFor(codes) {
        const wanted = new Set(Array.from(codes || []).map(clean).filter(Boolean));
        // Stored entries stay {code, name}, as every saved list so far.
        return registry.filter(item => wanted.has(item.code)).map(item => ({code: item.code, name: item.name}));
    }

    function savedEntry(saved, entry) {
        return saved.some(item => item.code === entry.code || (!item.code && item.name === entry.name));
    }

    function hasAll(codes) {
        const entries = entriesFor(codes);
        const saved = read();
        return entries.length > 0 && entries.every(entry => savedEntry(saved, entry));
    }

    function add(codes) {
        const saved = read();
        return write(saved.concat(entriesFor(codes).filter(entry => !savedEntry(saved, entry))));
    }

    function remove(codes) {
        const entries = entriesFor(codes);
        const gone = new Set(entries.map(entry => entry.code));
        const goneNames = new Set(entries.map(entry => entry.name));
        return write(read().filter(item => (item.code ? !gone.has(item.code) : !goneNames.has(item.name))));
    }

    function storable() {
        try {
            const probe = `${STORAGE_KEY}.probe`;
            localStorage.setItem(probe, "1");
            localStorage.removeItem(probe);
            return true;
        } catch (_) { return false; }
    }

    function options(current, selected) {
        return [...new Set([...registry.map(item => item.name), ...(current || []),
            ...Array.from(selected || []), ...names()].map(clean).filter(Boolean))].sort((a, b) => a.localeCompare(b, "ko"));
    }

    // One library, however many ways it lends: seocho and seocho_subs, gangdong_owned and
    // gangdong_subs are one place (12-18 CEO: "한 도서관은 한 줄").
    function placeOf(code) {
        return clean(code).replace(/_(owned|subs)$/, "");
    }

    // A saved entry with a code matches every code of the same library (서초 saved also
    // marks 서초 구독형); only an old entry without a code matches by name.
    function matches(card) {
        const place = placeOf(card.dataset.libraryCode);
        const name = clean(card.dataset.libraryName) || clean(card.querySelector(".lib-badge-name")?.textContent);
        return read().some(item => (item.code ? place && placeOf(item.code) === place : name && item.name === name));
    }

    function compareCards(a, b) { return Number(matches(b)) - Number(matches(a)); }

    window.addEventListener("storage", event => {
        if (event.key === STORAGE_KEY || event.key === null) {
            window.dispatchEvent(new CustomEvent("soulib:library-preferences-changed"));
        }
    });
    window.SoulibLibraryPreferences = {configure, read, names, selection, save, options, matches, compareCards,
        add, remove, hasAll, storable, rows, nameOf, codesFor, savedCodes, replace, placeOf, isRetired};
})();
