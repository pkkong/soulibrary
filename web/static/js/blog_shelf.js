(function () {
    const buttons = Array.from(document.querySelectorAll("[data-blog-shelf]"));
    const script = document.currentScript;
    if (!buttons.length || !script) return;

    // The shelf code is not needed to read the post: fetch it once the page is
    // idle (to show which books are already saved) or on the first tap.
    const sources = [script.dataset.shelfSrc, script.dataset.pickerSrc].filter(Boolean);
    let loading = null;

    function addScript(src) {
        return new Promise((resolve, reject) => {
            const tag = document.createElement("script");
            tag.src = src;
            tag.onload = resolve;
            tag.onerror = reject;
            document.head.appendChild(tag);
        });
    }

    function loadPicker() {
        if (window.SoulibShelfPicker) return Promise.resolve(window.SoulibShelfPicker);
        if (!loading) {
            loading = sources.reduce((chain, src) => chain.then(() => addScript(src)), Promise.resolve())
                .then(() => {
                    if (!window.SoulibShelfPicker) throw new Error("shelf picker unavailable");
                    window.addEventListener("soulib:shelf-changed", syncAll);
                    syncAll();
                    return window.SoulibShelfPicker;
                })
                .catch(error => {
                    loading = null;
                    throw error;
                });
        }
        return loading;
    }

    function bookFor(button) {
        const data = button.dataset;
        return {
            title: data.title || "",
            author: data.author || "",
            publisher: data.publisher || "",
            image_url: data.image || "",
            live_detail_url: data.url || "",
        };
    }

    function cardIndex(button) {
        const link = button.parentElement && button.parentElement.querySelector("a.blog-search-card");
        const analytics = window.SoulibAnalytics;
        return link && analytics && analytics.blogCardIndex ? analytics.blogCardIndex(link) : 0;
    }

    function syncAll() {
        const picker = window.SoulibShelfPicker;
        if (!picker) return;
        buttons.forEach(button => picker.syncTrigger(button, bookFor(button)));
    }

    buttons.forEach(button => {
        button.addEventListener("click", event => {
            event.preventDefault();
            loadPicker()
                .then(picker => picker.open(bookFor(button), {analytics: {book_index: cardIndex(button)}}))
                .catch(() => {
                    // Without the shelf code, the book page still has the same button.
                    const link = button.parentElement && button.parentElement.querySelector("a.blog-search-card");
                    if (link) window.location.href = link.href;
                });
        });
    });

    function whenIdle() {
        const start = () => loadPicker().catch(() => {});
        if ("requestIdleCallback" in window) window.requestIdleCallback(start, { timeout: 3000 });
        else window.setTimeout(start, 1200);
    }

    if (document.readyState === "complete") whenIdle();
    else window.addEventListener("load", whenIdle, { once: true });
})();
