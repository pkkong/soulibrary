(function () {
    const STORAGE_KEY = "soulib.libraryPreferences.v1";
    let registry = [];
    const clean = value => typeof value === "string" ? value.trim().slice(0, 100) : "";

    function configure(values) {
        registry = (Array.isArray(values) ? values : []).filter(value => value && typeof value === "object")
            .map(value => ({code: clean(value.code), name: clean(value.name)}))
            .filter(value => value.code && value.name).slice(0, 100);
    }

    function read() {
        try {
            const value = JSON.parse(localStorage.getItem(STORAGE_KEY) || "null");
            if (!value || value.version !== 1 || !Array.isArray(value.libraries) || value.libraries.length > 100) return [];
            return value.libraries.filter(item => item && typeof item === "object")
                .map(item => ({code: clean(item.code), name: clean(item.name)}))
                .filter(item => item.name && (!item.code || /^[a-z0-9_]+$/.test(item.code)));
        } catch (_) { return []; }
    }

    function names() { return [...new Set(read().map(item => item.name))]; }

    function selection(params) {
        if (params.has("libraries")) {
            return [...new Set((params.get("libraries") || "").split(",").map(clean).filter(Boolean)
                .map(value => registry.find(item => item.code === value)?.name || value))];
        }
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
                    return matching.length ? matching : [{code: "", name}];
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
            window.dispatchEvent(new CustomEvent("soulib:library-preferences-changed"));
            return true;
        } catch (_) { return false; }
    }

    function entriesFor(codes) {
        const wanted = new Set(Array.from(codes || []).map(clean).filter(Boolean));
        return registry.filter(item => wanted.has(item.code));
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

    function matches(card) {
        const code = clean(card.dataset.libraryCode);
        const name = clean(card.dataset.libraryName) || clean(card.querySelector(".lib-badge-name")?.textContent);
        return read().some(item => (code && item.code === code) || (name && item.name === name));
    }

    function compareCards(a, b) { return Number(matches(b)) - Number(matches(a)); }

    window.addEventListener("storage", event => {
        if (event.key === STORAGE_KEY || event.key === null) {
            window.dispatchEvent(new CustomEvent("soulib:library-preferences-changed"));
        }
    });
    window.SoulibLibraryPreferences = {configure, read, names, selection, save, options, matches, compareCards,
        add, remove, hasAll, storable};
})();
